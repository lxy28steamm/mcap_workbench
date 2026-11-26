$ErrorActionPreference = "Stop"
$TaskName = "MCAP Local Agent"

$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($Task) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Write-Host "MCAP Agent 自启动任务已移除。Agent 程序、虚拟环境和 web_data 均已保留。" -ForegroundColor Green
