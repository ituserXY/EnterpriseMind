param([switch]$Demo,[int]$Port=8765)
$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
function Invoke-Checked {
    & $args[0] @($args | Select-Object -Skip 1)
    if ($LASTEXITCODE -ne 0) { throw 'Command failed' }
}
if (!(Test-Path .venv/Scripts/python.exe)) { Invoke-Checked python -m venv .venv }
$py='.venv/Scripts/python.exe'
Invoke-Checked $py -m pip install -r requirements.txt
Invoke-Checked $py scripts/download_model.py
Invoke-Checked npm.cmd --prefix frontend ci
Invoke-Checked npm.cmd --prefix frontend run build
Invoke-Checked $py -m backend.app.setup
if ($Demo) { Invoke-Checked $py -m backend.app.demo }
Write-Host "http://127.0.0.1:$Port   Local credentials: data/first-login.txt"
Invoke-Checked $py -m uvicorn backend.app.main:app --host 127.0.0.1 --port $Port
