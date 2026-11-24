# Runs every automated test suite.
#   addon + transport: FreeCAD 1.1's own Python (FreeCAD importable), headless
#   mcp:               the MCP server's uv environment with a fake FreeCAD bridge
# First run creates .venv-fc from FreeCAD's bundled python and installs pytest into it.
param([string]$FreeCADBin = "$env:LOCALAPPDATA\Programs\FreeCAD 1.1\bin")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv-fc\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "Creating .venv-fc from $FreeCADBin\python.exe"
    uv venv -q --python "$FreeCADBin\python.exe" .venv-fc
    uv pip install -q --python $py pytest
    Set-Content -Encoding ascii (Join-Path $root ".venv-fc\Lib\site-packages\freecad_bin.pth") $FreeCADBin
}

Write-Host "`n== Addon + transport tests (FreeCAD headless) ==" -ForegroundColor Cyan
& $py -m pytest tests/addon tests/transport -q
$a = $LASTEXITCODE

Write-Host "`n== MCP server tests (fake bridge) ==" -ForegroundColor Cyan
uv run -q --directory mcp_server pytest ../tests/mcp -q
$m = $LASTEXITCODE

if ($a -ne 0 -or $m -ne 0) { Write-Host "`nSome tests FAILED" -ForegroundColor Red; exit 1 }
Write-Host "`nAll test suites passed" -ForegroundColor Green
