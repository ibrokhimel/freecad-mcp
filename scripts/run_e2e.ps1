# End-to-end check: starts a fresh FreeCAD GUI with the test hook enabled, runs demo/e2e_demo.py
# through the real MCP server, then closes FreeCAD. Requires the addon to be installed
# (scripts/install_addon.ps1). Output: docs/e2e-transcript.md, docs/screenshots/, demo/output/.
param([string]$FreeCADBin = "$env:LOCALAPPDATA\Programs\FreeCAD 1.1\bin")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$disc = Join-Path $env:APPDATA "FreeCAD\aibridge.json"

if (Get-Process freecad -ErrorAction SilentlyContinue) {
    Write-Host "Close FreeCAD first (the test needs a fresh instance with the test hook enabled)." -ForegroundColor Yellow
    exit 2
}
Remove-Item $disc -ErrorAction SilentlyContinue
$out = Join-Path $root "demo\output"
New-Item -ItemType Directory -Force $out | Out-Null

$env:AIBRIDGE_TEST_HOOKS = "1"
$env:AIBRIDGE_OUTPUT_DIR = $out
$env:E2E_FRAMES = "1"
$fc = Start-Process -FilePath (Join-Path $FreeCADBin "freecad.exe") -PassThru
try {
    $deadline = (Get-Date).AddSeconds(60)
    while (-not (Test-Path $disc)) {
        if ((Get-Date) -gt $deadline) { throw "FreeCAD did not start the AI Bridge within 60 s" }
        Start-Sleep -Milliseconds 500
    }
    Start-Sleep -Seconds 2   # let the GUI finish laying out the 3D view
    Push-Location (Join-Path $root "mcp_server")
    uv run -q python ..\demo\e2e_demo.py
    $code = $LASTEXITCODE
    Pop-Location
} finally {
    Remove-Item Env:AIBRIDGE_TEST_HOOKS, Env:AIBRIDGE_OUTPUT_DIR, Env:E2E_FRAMES -ErrorAction SilentlyContinue
    if (-not $fc.HasExited) { Stop-Process -Id $fc.Id -Force }
}
exit $code
