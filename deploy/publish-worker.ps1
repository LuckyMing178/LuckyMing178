# 重新部署 Cloudflare Worker，并把 /api 反代指向当前隧道地址
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File D:\Projects\opencode-web-chat\deploy\publish-worker.ps1
#   powershell -ExecutionPolicy Bypass -File ...\publish-worker.ps1 -Upstream https://xxx.trycloudflare.com
#
# 什么时候需要跑：
#   - 第一次部署
#   - 隧道重启、地址变了（start-public.ps1 每次启动都会换地址）
#   - 改了 web/ 里的页面或 src/worker.ts

param(
  [string]$Upstream = "",
  [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$UrlFile = Join-Path $env:TEMP "opencode-web-chat\public-url.txt"

if (-not $Upstream) {
  if (Test-Path $UrlFile) {
    $Upstream = (Get-Content $UrlFile -Raw).Trim()
  }
}
if (-not $Upstream) {
  Write-Host "找不到隧道地址：请先运行 deploy\start-public.ps1，或用 -Upstream 指定。" -ForegroundColor Red
  exit 1
}
if ($Upstream -notmatch '^https://') {
  Write-Host "隧道地址格式不对：$Upstream" -ForegroundColor Red
  exit 1
}

Write-Host "上游地址：$Upstream" -ForegroundColor Cyan
Write-Host "正在构建并部署 Worker..." -ForegroundColor Cyan

Push-Location $Root
try {
  $env:OCW_UPSTREAM = $Upstream
  # 注意：本机 PowerShell 执行策略禁止 cf.ps1，必须用 cf.cmd
  & cf.cmd deploy
  if ($LASTEXITCODE -ne 0) {
    Write-Host "部署失败，退出码 $LASTEXITCODE" -ForegroundColor Red
    exit $LASTEXITCODE
  }
} finally {
  Pop-Location
}

Write-Host ""
Write-Host "部署完成。地址：https://flat-frog-e78f.1563454109.workers.dev" -ForegroundColor Green
Write-Host "自检（不需要口令）：https://flat-frog-e78f.1563454109.workers.dev/__ocw" -ForegroundColor Green
