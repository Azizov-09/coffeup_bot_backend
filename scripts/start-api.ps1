$ErrorActionPreference = 'Stop'
$backendRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $backendRoot
if ((Get-Location).Path -ne $backendRoot) { throw 'Backend working directory required' }
$pythonPath = Join-Path $backendRoot '.venv\Scripts\python.exe'
$api = Start-Process -FilePath $pythonPath -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000','--no-proxy-headers' -WorkingDirectory $backendRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $backendRoot 'api.stdout.log') -RedirectStandardError (Join-Path $backendRoot 'api.stderr.log')
$api.Id | Set-Content -LiteralPath (Join-Path $backendRoot 'api.pid')
Write-Output "Backend API started, PID $($api.Id); http://127.0.0.1:8000/docs"
