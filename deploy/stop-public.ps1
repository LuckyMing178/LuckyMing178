<#
  停止公网模式：关掉 cloudflared 隧道 + 停掉监听在公网端口的网页服务。
  不会动本机 28686 上的正常实例（按进程名二次确认）。
#>
param([int]$Port = 28687)

$ErrorActionPreference = "SilentlyContinue"

# 先结束守护脚本（否则它会在隧道被杀后 5 秒自动重连）
# 排除自身与祖先进程，避免调用方命令行里恰好含 start-public.ps1 时误杀自己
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
  Write-Host "已结束公网守护脚本：pid=$($pp.ProcessId)"
}

$tunnels = Get-Process cloudflared
if ($tunnels) {
  $tunnels | Stop-Process -Force
  Write-Host "已停止 cloudflared 隧道（$($tunnels.Count) 个进程）。"
} else {
  Write-Host "没有正在运行的 cloudflared。"
}

$conn = Get-NetTCPConnection -LocalPort $Port -State Listen
if ($conn) {
  foreach ($c in $conn) {
    $p = Get-Process -Id $c.OwningProcess
    if ($p -and ($p.ProcessName -like "python*" -or $p.ProcessName -like "OpenCodeWebChat*")) {
      Stop-Process -Id $p.Id -Force
      Write-Host "已停止端口 $Port 上的服务：pid=$($p.Id) $($p.ProcessName)"
    } else {
      Write-Host "端口 $Port 被非本程序进程占用（$($p.ProcessName)），未处理。"
    }
  }
} else {
  Write-Host "端口 $Port 未被监听。"
}
