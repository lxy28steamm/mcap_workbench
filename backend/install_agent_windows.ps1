$ErrorActionPreference = "Stop"
$AgentDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TaskName = "MCAP Local Agent"
Set-Location -LiteralPath $AgentDir

$Launcher = Get-Command py -ErrorAction SilentlyContinue
if ($Launcher) {
    $PythonExe = "py"
    $PythonArgs = @("-3")
} else {
    $Launcher = Get-Command python -ErrorAction SilentlyContinue
    if (-not $Launcher) {
        throw "未找到 Python 3.10～3.13 64 位。请安装 Python，并勾选 Add Python to PATH。"
    }
    $PythonExe = "python"
    $PythonArgs = @()
}

if ((-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) -or
    (-not (Get-Command ffprobe -ErrorAction SilentlyContinue))) {
    throw "未找到 ffmpeg 或 ffprobe。请安装完整 FFmpeg，并将其 bin 目录加入 PATH。"
}

if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
    Write-Host "正在创建 Python 虚拟环境..."
    & $PythonExe @PythonArgs -m venv ".venv"
}

Write-Host "正在安装 Agent 依赖..."
& ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r "requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "Python 依赖安装失败。" }

$VenvPython = (Resolve-Path -LiteralPath ".venv\Scripts\python.exe").Path
$Action = New-ScheduledTaskAction `
    -Execute $VenvPython `
    -Argument '-m uvicorn backend:app --host 127.0.0.1 --port 8765' `
    -WorkingDirectory $AgentDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "MCAP local data processing service on 127.0.0.1:8765" `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Host "正在检查 Agent..."
$Healthy = $false
for ($Index = 0; $Index -lt 30; $Index++) {
    Start-Sleep -Seconds 1
    try {
        $Response = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 2
        if ($Response) {
            $Healthy = $true
            break
        }
    } catch {}
}

if (-not $Healthy) {
    throw "Agent 已注册，但健康检查失败。请运行“任务计划程序”，查看任务“$TaskName”的状态。"
}

Write-Host ""
Write-Host "安装完成。以后登录 Windows 后 Agent 会自动运行，无需打开终端。" -ForegroundColor Green
Write-Host "健康检查：http://127.0.0.1:8765/api/health"
Write-Host "工作台：https://mcap-web-sandy.vercel.app"
Start-Process "http://127.0.0.1:8765/api/health"
