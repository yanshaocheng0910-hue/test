$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe') (Join-Path $PSScriptRoot 'scripts\local_testnet_credentials.py')
