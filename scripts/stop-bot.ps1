$ErrorActionPreference = 'Stop'
$backendRoot = Split-Path -Parent $PSScriptRoot
$pidPath = Join-Path $backendRoot 'bot.pid'
if (-not (Test-Path -LiteralPath $pidPath)) { Write-Output 'No saved bot process'; exit 0 }
$savedBotId = [int](Get-Content -LiteralPath $pidPath -Raw).Trim()
$botProcess = Get-Process -Id $savedBotId -ErrorAction SilentlyContinue
if (-not $botProcess) { Write-Output 'Bot is already stopped'; exit 0 }
if ($botProcess.Path -ne (Join-Path $backendRoot '.venv\Scripts\python.exe')) { throw 'Unexpected process path; refusing to stop it' }
& taskkill.exe /PID $savedBotId /T /F
if ($LASTEXITCODE -ne 0) { throw 'Bot could not be stopped' }
Write-Output 'Local backend bot stopped'
