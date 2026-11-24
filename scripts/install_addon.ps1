<#
.SYNOPSIS
  Install (or uninstall) the AI Bridge FreeCAD addon by linking it into FreeCAD's user Mod folder.

.DESCRIPTION
  Creates a directory junction  <Mod>\AIBridge  ->  <repo>\addon\AIBridge, so edits in the repo
  are picked up on the next FreeCAD start (no copying). Safe to run repeatedly.
  The Mod folder is asked from FreeCAD itself (App.getUserAppDataDir()) and falls back to
  %APPDATA%\FreeCAD\v1-1\Mod (FreeCAD 1.1).

.EXAMPLE
  .\scripts\install_addon.ps1
  .\scripts\install_addon.ps1 -Uninstall
  .\scripts\install_addon.ps1 -ModDir C:\temp\Mod      # install somewhere else (tests)
#>
[CmdletBinding()]
param(
    [string]$ModDir,
    [string]$FreeCADCmd = "$env:LOCALAPPDATA\Programs\FreeCAD 1.1\bin\freecadcmd.exe",
    [switch]$Uninstall,
    [switch]$Force
)
$ErrorActionPreference = 'Stop'

$Source = (Resolve-Path (Join-Path $PSScriptRoot '..\addon\AIBridge')).Path

function Get-ModDir {
    if ($ModDir) { return $ModDir }
    if (Test-Path $FreeCADCmd) {
        try {
            $out = & $FreeCADCmd -c "import FreeCAD;print('AIBRIDGE_USERDIR=' + FreeCAD.getUserAppDataDir())" 2>$null
            $line = $out | Where-Object { $_ -like 'AIBRIDGE_USERDIR=*' } | Select-Object -First 1
            if ($line) { return (Join-Path $line.Substring('AIBRIDGE_USERDIR='.Length) 'Mod') }
        } catch { }
    }
    Write-Warning "Could not ask FreeCAD for its user folder; assuming FreeCAD 1.1 defaults."
    return (Join-Path $env:APPDATA 'FreeCAD\v1-1\Mod')
}

function Get-LinkTarget([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.LinkType -in @('Junction', 'SymbolicLink')) { return [string]($item.Target | Select-Object -First 1) }
    return $null
}

function Remove-Link([string]$Path) {
    # Directory.Delete without recursion removes only the junction, never the repo files behind it.
    [System.IO.Directory]::Delete($Path, $false)
}

$Mod = Get-ModDir
$Link = Join-Path $Mod 'AIBridge'

if ($Uninstall) {
    if (-not (Test-Path -LiteralPath $Link)) { Write-Host "Not installed: $Link does not exist."; exit 0 }
    if (-not (Get-LinkTarget $Link)) {
        Write-Error "$Link is a real folder, not a link created by this script. Remove it by hand if you are sure."
    }
    Remove-Link $Link
    Write-Host "Uninstalled: removed link $Link (repository files untouched)."
    Write-Host "Optional: remove the 'AI Bridge' toolbar via Tools > Customize > Toolbars > Global."
    exit 0
}

New-Item -ItemType Directory -Force -Path $Mod | Out-Null
if (Test-Path -LiteralPath $Link) {
    $target = Get-LinkTarget $Link
    if ($target -and ((Resolve-Path -LiteralPath $target).Path.TrimEnd('\') -eq $Source.TrimEnd('\'))) {
        Write-Host "Already installed: $Link -> $Source"
        exit 0
    }
    if ($target) {
        Write-Host "Replacing old link ($Link -> $target)."
        Remove-Link $Link
    } elseif ($Force) {
        # Outside Mod\, otherwise FreeCAD would load the backup as a second addon.
        $backup = Join-Path (Split-Path $Mod -Parent) "AIBridge.bak-$(Get-Date -Format yyyyMMddHHmmss)"
        Write-Host "Moving existing folder to $backup"
        Move-Item -LiteralPath $Link -Destination $backup
    } else {
        Write-Error "$Link already exists and is a real folder (maybe a copied install). Re-run with -Force to move it aside."
    }
}
New-Item -ItemType Junction -Path $Link -Target $Source | Out-Null
Write-Host "Installed: $Link -> $Source"
Write-Host "Restart FreeCAD; the 'AI Bridge' toolbar and AI Activity panel appear on start-up."
