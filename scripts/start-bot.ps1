$ErrorActionPreference = 'Stop'
$backendRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $backendRoot
$pythonPath = Join-Path $backendRoot '.venv\Scripts\python.exe'
$pidPath = Join-Path $backendRoot 'bot.pid'
if (Test-Path -LiteralPath $pidPath) {
    $savedPid = (Get-Content -LiteralPath $pidPath -Raw).Trim()
    if ($savedPid -match '^\d+$') {
        $existingBot = Get-Process -Id ([int]$savedPid) -ErrorAction SilentlyContinue
        if ($existingBot -and $existingBot.ProcessName -eq 'python' -and $existingBot.Path -eq $pythonPath) {
            Write-Output "Backend bot is already running, PID $savedPid"
            exit 0
        }
    }
}
$botProcess = Start-Process -FilePath $pythonPath -ArgumentList '-m','app.bot' -WorkingDirectory $backendRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $backendRoot 'bot.stdout.log') -RedirectStandardError (Join-Path $backendRoot 'bot.stderr.log')
$botProcess.Id | Set-Content -LiteralPath $pidPath
if ($botProcess.WaitForExit(3000)) { throw 'Bot startup failed; inspect backend/bot.stderr.log' }
Write-Output "Backend bot started, PID $($botProcess.Id)"
