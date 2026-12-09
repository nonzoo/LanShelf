#Requires -Version 5.1
<#
.SYNOPSIS
Registers the signed LanShelf sparse MSIX for the current user.

This script is called by the Inno Setup installer after LanShelf.exe,
LanShelfShell.dll and the signed MSIX have been copied into the install
folder. It is intentionally non-fatal: if package registration fails, the
legacy HKCU context menu installed by `LanShelf.exe --install-menu` still
works under "Show more options".
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Msix,
    [Parameter(Mandatory)][string]$ExternalLocation,
    [string]$PackageName = 'NazaTekh.LanShelf.ContextMenu'
)

$ErrorActionPreference = 'Stop'
$logPath = Join-Path $env:LOCALAPPDATA 'LanShelf\context-menu-install.log'

if ([Environment]::OSVersion.Version.Build -lt 22000) {
    New-Item -ItemType Directory -Path (Split-Path $logPath) -Force | Out-Null
    "SKIPPED $(Get-Date -Format o): Windows 11 is required for the primary context menu. The legacy menu is installed." |
        Set-Content -Path $logPath -Encoding UTF8
    exit 0
}

try {
    $existing = Get-AppxPackage -Name $PackageName -ErrorAction SilentlyContinue
    if ($existing) {
        Remove-AppxPackage -Package $existing.PackageFullName -ErrorAction Stop
    }
    Add-AppxPackage -Path $Msix -ExternalLocation $ExternalLocation -ErrorAction Stop

    New-Item -ItemType Directory -Path (Split-Path $logPath) -Force | Out-Null
    "OK $(Get-Date -Format o)`nPackage: $PackageName`nMSIX: $Msix`nExternal: $ExternalLocation" |
        Set-Content -Path $logPath -Encoding UTF8
    exit 0
}
catch {
    New-Item -ItemType Directory -Path (Split-Path $logPath) -Force | Out-Null
    "FAILED $(Get-Date -Format o)`n$($_.Exception.Message)" |
        Set-Content -Path $logPath -Encoding UTF8
    Write-Warning "Could not register the Windows 11 context-menu package. See $logPath. The legacy Explorer menu is still available."
    exit 1
}
