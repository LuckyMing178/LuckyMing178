<#
  停止公网模式：关掉 cloudflared 隧道 + 停止公网端口的网页服务 + 独立 OpenCode 实例
  不会动本机 28686 上的桌面实例。
#>
param([int]$Port = 28687, [int]$OcPort = 28688)

$ErrorActionPreference = "SilentlyContinue"

# 先结束启动脚本本身（否则隧道会被它 5 秒后自动重启）
# 排除当前进程链，避免把正在执行本命令的会话当成 start-public.ps1 误杀自己
$exclude = @($PID)
$cur = $PID
for ($i = 0; $i -lt 6; $i++) {
  $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$cur" -ErrorAction SilentlyContinue
  if (-not $proc -or -not $proc.ParentProcessId) { break }
  $cur = [int]$proc.ParentProcessId
  $exclude += $cur
}
$parents = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
  Where-Object { $_.CommandLine -like '*-File*start-public.ps1*' -and $exclude -notcontains $_.ProcessId }
foreach ($pp in $parents) {
  Stop-Process -Id $pp.ProcessId -Force
  Write-Host "已结束启动脚本（pid=$($pp.ProcessId)）"
}

$tunnels = Get-Process cloudflared
if ($tunnels) {
  $tunnels | Stop-Process -Force
  Write-Host "已停止 cloudflared 隧道（$($tunnels.Count) 个进程）"
} else {
  Write-Host "没有运行中的 cloudflared。"
}

function Stop-PortListener([int]$P, [string[]]$Names, [string]$Label) {
  $conn = Get-NetTCPConnection -LocalPort $P -State Listen
  if (-not $conn) { Write-Host "$Label（端口 $P）未在监听"; return }
  foreach ($c in $conn) {
    $p = Get-Process -Id $c.OwningProcess
    if ($p -and ($Names | Where-Object { $p.ProcessName -like $_ })) {
      Stop-Process -Id $p.Id -Force
      Write-Host "已停止$Label（pid=$($p.Id) $($p.ProcessName)，端口 $P）"
    } else {
      Write-Host "端口 $P 不是$Label占用（$($p.ProcessName)），未处理"
    }
  }
}

Stop-PortListener $Port @("python*", "OpenCodeWebChat*") "网页服务"
Stop-PortListener $OcPort @("opencode*") "独立 OpenCode 实例"

# 清掉独立实例的运行时文件
$ocDir = Join-Path $env:LOCALAPPDATA "opencode-web-chat\public-oc"
foreach ($f in @("serve.pid", "serve-pass.txt")) {
  $p = Join-Path $ocDir $f
  if (Test-Path $p) { Remove-Item $p -Force }
}
