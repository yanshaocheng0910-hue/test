param([ValidateSet('open', 'start', 'status')][string]$Action = 'open')
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'scripts\workbench_service.py') $Action
exit $LASTEXITCODE
