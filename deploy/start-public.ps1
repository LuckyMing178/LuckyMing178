<#
  一键把本机「OpenCode 网页版」通过 Cloudflare 临时隧道开到外网（免域名）。
  原理：cloudflared 从本机主动连 Cloudflare，生成一个 https://xxx.trycloudflare.com 地址，
        外面访问这个地址 → Cloudflare → 你本机的 127.0.0.1:<Port>。路由器不用开任何端口。

  用法（在本目录或任意位置）：
    powershell -ExecutionPolicy Bypass -File D:\Projects\opencode-web-chat\deploy\start-public.ps1
    powershell -ExecutionPolicy Bypass -File .\start-public.ps1 -Port 28687 -NoBrowser

  说明：
    - 公网模式会启用 HTTP Basic 登录：用户名随便填，密码在本目录 .public-pass.txt；
    - 每次重启脚本地址都会变（临时隧道特性），当前地址也会写到 %TEMP%\opencode-web-chat\public-url.txt；
    - 关掉本窗口 = 停隧道；网页服务仍在后台，可用 stop-public.ps1 一并停掉。
#>
param(
  [int]$Port = 28687,
  [string]$Password = "",
  [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$passFile = Join-Path $PSScriptRoot ".public-pass.txt"
$logDir = Join-Path $env:TEMP "opencode-web-chat"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$srvOut = Join-Path $logDir "public-server.log"
$srvErr = Join-Path $logDir "public-server.err.log"
$cfLog = Join-Path $logDir "cloudflared.log"
$urlFile = Join-Path $logDir "public-url.txt"

# 独立 OpenCode 实例（公网入口使用自己的会话库，和本机 28686 完全隔离）
$ocPort = 28688
$ocDir = Join-Path $env:LOCALAPPDATA "opencode-web-chat\public-oc"
$ocData = Join-Path $ocDir "data"
$ocState = Join-Path $ocDir "state"
$ocPidFile = Join-Path $ocDir "serve.pid"
$ocPwFile = Join-Path $ocDir "serve-pass.txt"
$ocLog = Join-Path $ocDir "serve.log"
$ocErr = Join-Path $ocDir "serve.err.log"

function New-RandomPassword {
  $chars = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
  $sb = New-Object System.Text.StringBuilder
  for ($i = 0; $i -lt 28; $i++) { [void]$sb.Append($chars[(Get-Random -Maximum $chars.Length)]) }
  return $sb.ToString()
}

function Test-PortListening([int]$p) {
  return [bool](Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue)
}

function Get-BasicHeader([string]$pw) {
  $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("me:$pw"))
  return @{ Authorization = "Basic $b64" }
}

function Test-Health([int]$p, [string]$pw) {
  try {
    $r = Invoke-WebRequest -Uri "http://127.0.0.1:$p/api/health" -Headers (Get-BasicHeader $pw) `
      -UseBasicParsing -TimeoutSec 3
    return ($r.StatusCode -eq 200)
  } catch { return $false }
}

function Find-Cloudflared {
  $c = Get-Command cloudflared -ErrorAction SilentlyContinue
  if ($c) { return $c.Source }
  $pf86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
  $candidates = @(
    (Join-Path $env:ProgramFiles "cloudflared\cloudflared.exe"),
    (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\cloudflared.exe"),
    (Join-Path $env:LOCALAPPDATA "cloudflared\cloudflared.exe")
  )
  if ($pf86) { $candidates += (Join-Path $pf86 "cloudflared\cloudflared.exe") }
  foreach ($p in $candidates) { if ($p -and (Test-Path $p)) { return $p } }
  return $null
}

# ---------- 1. 口令 ----------
if (-not $Password) {
  if (Test-Path $passFile) { $Password = (Get-Content $passFile -Raw).Trim() }
  if (-not $Password) { $Password = New-RandomPassword }
}
# 统一落盘，方便随时查看（文件仅本机可读目录）
Set-Content -Path $passFile -Value $Password -Encoding ASCII

# ---------- 2. cloudflared ----------
$cf = Find-Cloudflared
if (-not $cf) {
  Write-Host "未找到 cloudflared，尝试用 winget 安装（约 50MB，需联网）..." -ForegroundColor Yellow
  $wg = Get-Command winget -ErrorAction SilentlyContinue
  if (-not $wg) {
    throw "系统没有 winget。请手动安装 cloudflared 后重试：https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
  }
  & winget install --id Cloudflare.cloudflared -e --silent `
      --accept-source-agreements --accept-package-agreements | Out-Host
  Start-Sleep -Seconds 2
  $cf = Find-Cloudflared
}
if (-not $cf) {
  throw "cloudflared 安装失败。手动装好后重跑本脚本，或改用 Tailscale Funnel。"
}
Write-Host "cloudflared：$cf"

# ---------- 3. 网页服务 ----------
# ---------- 2.5 独立 OpenCode 实例 ----------
# 公网入口连自己的 OpenCode 服务（独立数据目录），看不到本机会话库，反之亦然。
function Find-Opencode {
  $cands = @(
    (Join-Path $env:APPDATA "npm\node_modules\@opencode\cli\bin\opencode.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\opencode\opencode.exe")
  )
  foreach ($p in $cands) { if ($p -and (Test-Path $p)) { return $p } }
  $c = Get-Command opencode -ErrorAction SilentlyContinue
  if ($c -and $c.Source -notlike '*.ps1') { return $c.Source }
  return $null
}

function Sync-OcCredentials {
  # 从本机主库复制登录凭据与模型目录（只读方式打开主库，不影响正在运行的实例）
  $mainDb = Join-Path $env:USERPROFILE ".local\share\opencode\opencode.db"
  $isoDb = Join-Path $ocData "opencode\opencode.db"
  if (-not (Test-Path $mainDb) -or -not (Test-Path $isoDb)) { return }
  $py = Get-Command python -ErrorAction SilentlyContinue
  if (-not $py) {
    Write-Host "未找到 python，跳过凭据同步（独立实例可能没有可用模型）。" -ForegroundColor Yellow
    return
  }
  $code = @'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
s = sqlite3.connect("file:%s?mode=ro" % src, uri=True)
d = sqlite3.connect(dst)
for t in ("credential", "kv"):
    try:
        cols = [c[1] for c in s.execute("pragma table_info(%s)" % t)]
        dcols = [c[1] for c in d.execute("pragma table_info(%s)" % t)]
    except Exception:
        continue
    use = [c for c in cols if c in dcols]
    if not use:
        continue
    rows = s.execute("select %s from %s" % (",".join(use), t)).fetchall()
    q = "insert or replace into %s (%s) values (%s)" % (t, ",".join(use), ",".join("?" * len(use)))
    d.executemany(q, rows)
d.commit(); d.close(); s.close()
'@
  $tmp = Join-Path $ocDir "sync-credentials.py"
  Set-Content -Path $tmp -Value $code -Encoding ASCII
  & $py.Source $tmp $mainDb $isoDb | Out-Host
}

function Start-IsolatedOc {
  if (Get-NetTCPConnection -LocalPort $ocPort -State Listen -ErrorAction SilentlyContinue) {
    if (Test-Path $ocPwFile) { return (Get-Content $ocPwFile -Raw).Trim() }
    return ""
  }
  $exe = Find-Opencode
  if (-not $exe) { throw "未找到 opencode 可执行文件，无法启动独立实例。" }
  New-Item -ItemType Directory -Force -Path $ocData, $ocState | Out-Null
  $isoDb = Join-Path $ocData "opencode\opencode.db"
  $env:XDG_DATA_HOME = $ocData
  $env:XDG_STATE_HOME = $ocState
  if (-not (Test-Path $isoDb)) {
    # 首次运行：先启动一次生成数据库结构，再停掉做凭据同步
    $boot = Start-Process -FilePath $exe -ArgumentList @("serve", "--hostname", "127.0.0.1", "--port", "$ocPort") `
      -PassThru -WindowStyle Hidden -RedirectStandardOutput $ocLog -RedirectStandardError $ocErr
    for ($i = 0; $i -lt 60; $i++) {
      Start-Sleep -Milliseconds 500
      if (Test-Path $isoDb) { Start-Sleep -Seconds 2; break }
      if ($boot.HasExited) { break }
    }
    if (-not $boot.HasExited) { Stop-Process -Id $boot.Id -Force }
    Start-Sleep -Seconds 1
  }
  Sync-OcCredentials
  $ocProc = Start-Process -FilePath $exe -ArgumentList @("serve", "--hostname", "127.0.0.1", "--port", "$ocPort", "--print-logs") `
    -PassThru -WindowStyle Hidden -RedirectStandardOutput $ocLog -RedirectStandardError $ocErr
  Set-Content -Path $ocPidFile -Value $ocProc.Id -Encoding ASCII
  $pw = ""
  for ($i = 0; $i -lt 120; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-Path $ocLog) {
      $m = Select-String -Path $ocLog -Pattern 'server password\s+(\S+)' | Select-Object -Last 1
      if ($m) { $pw = $m.Matches[0].Groups[1].Value; break }
    }
    if ($ocProc.HasExited) { break }
  }
  if (-not $pw) { throw "独立 OpenCode 实例启动失败，日志：$ocLog / $ocErr" }
  Set-Content -Path $ocPwFile -Value $pw -Encoding ASCII
  return $pw
}

$ocPassword = Start-IsolatedOc
$env:OWC_OC_URL = "http://127.0.0.1:$ocPort"
$env:OWC_OC_PASSWORD = $ocPassword
Write-Host "独立 OpenCode 实例：http://127.0.0.1:$ocPort（数据目录 $ocDir）"
Write-Host ""

$startedHere = $false
if (Test-PortListening $Port) {
  if (-not (Test-Health $Port $Password)) {
    throw "端口 $Port 已被占用，且用本机口令验证不通过。请先运行 deploy\stop-public.ps1，或换一个 -Port。"
  }
  Write-Host "端口 $Port 已有公网模式服务在跑，直接复用。" -ForegroundColor Yellow
} else {
  $py = Get-Command python -ErrorAction SilentlyContinue
  if ($py) {
    $srv = Start-Process -FilePath $py.Source `
      -ArgumentList @("server.py", "--no-browser", "--port=$Port", "--pass=$Password") `
      -WorkingDirectory $root -PassThru -WindowStyle Hidden `
      -RedirectStandardOutput $srvOut -RedirectStandardError $srvErr
  } else {
    $exe = Join-Path $root "OpenCodeWebChat.exe"
    if (-not (Test-Path $exe)) { throw "既没有 python 也没有 OpenCodeWebChat.exe，无法启动网页服务。" }
    $srv = Start-Process -FilePath $exe `
      -ArgumentList @("--no-browser", "--port=$Port", "--pass=$Password") `
      -WorkingDirectory $root -PassThru -WindowStyle Hidden
  }
  $startedHere = $true
  $ok = $false
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if ($srv.HasExited) { break }
    if (Test-Health $Port $Password) { $ok = $true; break }
  }
  if (-not $ok) {
    if ($srv -and -not $srv.HasExited) { Stop-Process -Id $srv.Id -Force }
    throw "网页服务启动失败。看日志：$srvOut / $srvErr"
  }
  # 安全兜底：确认无口令访问会被拒绝（防止旧版 exe 忽略 --pass 裸奔到公网）
  try {
    $bare = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 3
    if ($bare.StatusCode -eq 200) {
      if ($srv -and -not $srv.HasExited) { Stop-Process -Id $srv.Id -Force }
      throw "该服务未启用口令鉴权（可能是旧版 exe）。请改用源码启动或重新打包 exe，勿对外网开放。"
    }
  } catch [System.Net.WebException] {
    # 401 会抛异常，属正常
  }
}

Write-Host "网页服务：http://127.0.0.1:$Port/ （仅本机，外网经隧道访问）"
Write-Host "登录口令：$Password"
Write-Host ""

# ---------- 4. 隧道（断了自动重连，地址会变） ----------
function Start-Tunnel {
  if (Test-Path $cfLog) { Remove-Item $cfLog -Force -ErrorAction SilentlyContinue }
  $cfArgs = @("tunnel", "--url", "http://127.0.0.1:$Port", "--no-autoupdate",
              "--logfile", $cfLog, "--loglevel", "info")
  $proc = Start-Process -FilePath $cf -ArgumentList $cfArgs -PassThru -WindowStyle Hidden
  $url = $null
  for ($i = 0; $i -lt 80; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-Path $cfLog) {
      $txt = Get-Content $cfLog -Raw -ErrorAction SilentlyContinue
      if ($txt -match 'https://[a-z0-9-]+\.trycloudflare\.com') {
        $url = $Matches[0]
        break
      }
    }
    if ($proc.HasExited) { break }
  }
  return @{ Proc = $proc; Url = $url }
}

try {
  while ($true) {
    $t = Start-Tunnel
    if (-not $t.Url) {
      Write-Host "隧道未拿到地址，10 秒后重试。日志：$cfLog" -ForegroundColor Red
      Start-Sleep -Seconds 10
      continue
    }
    Set-Content -Path $urlFile -Value $t.Url -Encoding ASCII
    Write-Host "=====================================================" -ForegroundColor Green
    Write-Host " 公网地址：$($t.Url)" -ForegroundColor Green
    Write-Host " 用户名  ：随便填" -ForegroundColor Green
    Write-Host " 密  码  ：$Password" -ForegroundColor Green
    Write-Host "=====================================================" -ForegroundColor Green
    Write-Host "地址已存入：$urlFile"
    if (-not $NoBrowser) { Start-Process $t.Url | Out-Null }
    Write-Host "按 Ctrl+C 停隧道（网页服务仍在后台；要一起停请运行 stop-public.ps1）。"
    Wait-Process -Id $t.Proc.Id
    if (-not (Test-Health $Port $Password)) {
      Write-Host "网页服务已停止，结束公网模式。" -ForegroundColor Yellow
      break
    }
    Write-Host "隧道已断开，5 秒后重连（地址会变）..." -ForegroundColor Yellow
    Start-Sleep -Seconds 5
  }
} finally {
  # 正常退出（Ctrl+C）只停隧道；网页服务保留，便于 stop-public.ps1 统一清理
}
