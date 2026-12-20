# Lint, type-check and test the core engine and the companion panel.  Usage:  powershell -ExecutionPolicy Bypass -File scripts\check.ps1
$ErrorActionPreference = "Stop"
$py = Join-Path $env:USERPROFILE ".trading-companion\venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run scripts\setup.ps1 first." }

Push-Location (Join-Path $PSScriptRoot "..\core")
try {
    & $py -m ruff check app tests packaging;      if ($LASTEXITCODE) { throw "ruff failed" }
    & $py -m ruff format --check app tests packaging; if ($LASTEXITCODE) { throw "ruff format failed" }
    & $py -m mypy;                      if ($LASTEXITCODE) { throw "mypy failed" }
    & $py -m pytest -q;                 if ($LASTEXITCODE) { throw "tests failed" }
} finally { Pop-Location }

$desktop = Join-Path $PSScriptRoot "..\desktop"
if (Test-Path (Join-Path $desktop "node_modules")) {
    Push-Location $desktop
    try {
        npx tsc -p tsconfig.json --noEmit; if ($LASTEXITCODE) { throw "panel type-check failed" }
        npx vitest run;                    if ($LASTEXITCODE) { throw "panel tests failed" }
    } finally { Pop-Location }
} else {
    Write-Host "Panel skipped (run 'npm install' in desktop\ first)."
}
Write-Host "All checks passed."
