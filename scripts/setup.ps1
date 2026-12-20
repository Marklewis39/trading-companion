# Creates the Python environment for the core engine.
# The virtual environment lives OUTSIDE OneDrive (thousands of small files would otherwise sync), in
# %USERPROFILE%\.trading-companion: not %LOCALAPPDATA%, which packaged apps see as a private per-app copy.
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 [-WithMt5] [-WithCrypto] [-WithData]
param([switch]$WithMt5, [switch]$WithCrypto, [switch]$WithData)
$ErrorActionPreference = "Stop"

$venv = Join-Path $env:USERPROFILE ".trading-companion\venv"
if (-not (Test-Path $venv)) {
    Write-Host "Creating virtual environment at $venv"
    python -m venv $venv
}
$py = Join-Path $venv "Scripts\python.exe"
& $py -m pip install --upgrade pip | Out-Null

$extras = @("dev", "api", "notify")  # the app itself needs api; notify = phone alerts
if ($WithMt5)    { $extras += "mt5" }
if ($WithCrypto) { $extras += "crypto" }
if ($WithData)   { $extras += "data"; $extras += "fast"; $extras += "ml" }  # fast = numba indicators; ml = T27 models
$spec = "core[" + ($extras -join ",") + "]"

Push-Location (Join-Path $PSScriptRoot "..")
try { & $py -m pip install -e $spec; if ($LASTEXITCODE) { throw "pip install failed" } } finally { Pop-Location }
Write-Host "Done. Python: $py"
