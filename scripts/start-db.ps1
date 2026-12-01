$ErrorActionPreference = 'Stop'
$backendRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $backendRoot
if ((Get-Location).Path -ne $backendRoot) { throw 'Backend working directory required' }
$clusterPath = Join-Path $backendRoot '.postgres\data'
if ((Resolve-Path -LiteralPath $clusterPath).Path -ne (Join-Path $backendRoot '.postgres\data')) { throw 'Unexpected cluster path' }
$binPath = Join-Path $backendRoot '.postgres\distribution18.7\pgsql\bin'
& (Join-Path $binPath 'pg_isready.exe') -h 127.0.0.1 -p 55432
if ($LASTEXITCODE -eq 0) { Write-Output 'Backend database is already running'; exit 0 }
$ctl = Start-Process -FilePath (Join-Path $binPath 'pg_ctl.exe') -ArgumentList '-D', $clusterPath, '-l', (Join-Path $backendRoot '.postgres\server.log'), '-o', '"-p 55432 -h 127.0.0.1"', 'start' -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $backendRoot '.postgres\ctl.stdout.log') -RedirectStandardError (Join-Path $backendRoot '.postgres\ctl.stderr.log')
if (-not $ctl.WaitForExit(15000)) { throw 'Database startup timed out; inspect .postgres logs' }
if ($ctl.ExitCode -ne 0) { throw 'Database startup failed; inspect .postgres logs' }
Write-Output 'Backend database started on 127.0.0.1:55432'
