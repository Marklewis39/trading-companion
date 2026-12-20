# Builds the Windows installer (T25): the Python core is packed into one folder with PyInstaller, then Tauri wraps the
# window and that folder into one setup file that needs no Python, Node or Rust on the PC it is installed on.
# Build files go to %USERPROFILE%\.trading-companion\build, outside OneDrive.
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\build.ps1 [-CoreOnly] [-SkipCore]
param([switch]$CoreOnly, [switch]$SkipCore)
$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$data = Join-Path $env:USERPROFILE ".trading-companion"
$py = Join-Path $data "venv\Scripts\python.exe"
$out = Join-Path $data "build"
$core = Join-Path $out "dist\app-core"
if (-not (Test-Path $py)) { throw "Run scripts\setup.ps1 -WithMt5 -WithCrypto -WithData first." }
New-Item -ItemType Directory -Force $out | Out-Null

if (-not $SkipCore) {
    & $py -m pip install -q "pyinstaller>=6.10"; if ($LASTEXITCODE) { throw "could not install PyInstaller" }

    Push-Location (Join-Path $root "desktop")
    try {
        npm run build; if ($LASTEXITCODE) { throw "panel build failed" }
        npm run build:extension; if ($LASTEXITCODE) { throw "extension build failed" }
    } finally { Pop-Location }

    Push-Location (Join-Path $root "core")
    try {
        $env:TC_BUILD_INFO = Join-Path $out "build.json"
        & $py -c "import json,sys; from app.version import VERSION; from app.lab.backtest.engine import code_version; open(sys.argv[1],'w').write(json.dumps({'version':VERSION,'code':code_version()}))" $env:TC_BUILD_INFO
        if ($LASTEXITCODE) { throw "could not write build.json" }
        & $py -m PyInstaller packaging\app-core.spec --noconfirm --log-level WARN --distpath (Join-Path $out "dist") --workpath (Join-Path $out "work")
        if ($LASTEXITCODE) { throw "packing the core failed" }
    } finally { Pop-Location }
}

# The packed core must pass its own check before it goes into an installer.
$env:TC_HOME = Join-Path $out "check-home"
try { & (Join-Path $core "app-core.exe") --selftest; if ($LASTEXITCODE) { throw "the packed core failed its system check" } }
finally { Remove-Item Env:TC_HOME }
if ($CoreOnly) { Write-Host "Core: $core"; return }

# The packed core is added here and not in tauri.conf.json, so that development builds work without it.
$extra = Join-Path $out "tauri.bundle.json"
$ext = Join-Path $root "desktop\dist-extension"  # T24: the user loads this folder into Chrome or Edge
$json = @{ bundle = @{ resources = @{ ($core.Replace("\", "/") + "/") = "core/"; ($ext.Replace("\", "/") + "/") = "extension/" } } } | ConvertTo-Json -Depth 5
[IO.File]::WriteAllText($extra, $json)  # no byte-order mark: Tauri refuses one
$env:CARGO_TARGET_DIR = Join-Path $data "cargo-target"
$env:PATH = (Join-Path $env:USERPROFILE ".cargo\bin") + ";" + $env:PATH
Push-Location (Join-Path $root "desktop")
try { npx tauri build --config $extra; if ($LASTEXITCODE) { throw "building the installer failed" } } finally { Pop-Location }

Get-ChildItem (Join-Path $env:CARGO_TARGET_DIR "release\bundle\nsis\*-setup.exe") | ForEach-Object {
    "{0}  {1:N0} MB  SHA-256 {2}" -f $_.FullName, ($_.Length / 1MB), (Get-FileHash $_.FullName).Hash
}
