<#
.SYNOPSIS
  Launch FreeCAD with the AI Bridge addon (optionally on another port, optionally opening a file).

.EXAMPLE
  .\scripts\start_freecad.ps1
  .\scripts\start_freecad.ps1 -Port 9891 -File demo\plate.FCStd
#>
[CmdletBinding()]
param(
    [int]$Port,
    [string]$File,
    [string]$FreeCADExe = "$env:LOCALAPPDATA\Programs\FreeCAD 1.1\bin\freecad.exe"
)
$ErrorActionPreference = 'Stop'

if (-not (Test-Path $FreeCADExe)) {
    $cmd = Get-Command freecad.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { Write-Error "FreeCAD not found at '$FreeCADExe'. Pass -FreeCADExe <path to freecad.exe>." }
    $FreeCADExe = $cmd.Source
}

$mod = Join-Path $env:APPDATA 'FreeCAD\v1-1\Mod\AIBridge'
if (-not (Test-Path $mod)) {
    Write-Warning "AI Bridge does not look installed ($mod missing). Run .\scripts\install_addon.ps1 first."
}

if ($Port) { $env:AIBRIDGE_PORT = "$Port" }  # inherited by FreeCAD; the MCP server needs the same value
$argsList = @()
if ($File) { $argsList += "`"$((Resolve-Path $File).Path)`"" }

$proc = if ($argsList) { Start-Process -FilePath $FreeCADExe -ArgumentList $argsList -PassThru }
        else { Start-Process -FilePath $FreeCADExe -PassThru }
$shownPort = if ($Port) { $Port } elseif ($env:AIBRIDGE_PORT) { $env:AIBRIDGE_PORT } else { 9890 }
Write-Host "FreeCAD started (pid $($proc.Id)). AI Bridge will listen on 127.0.0.1:$shownPort."
