#Requires -Version 5.1
<#
.SYNOPSIS
Removes the per-user LanShelf context-menu package.
#>
[CmdletBinding()]
param(
    [string]$PackageName = 'NazaTekh.LanShelf.ContextMenu'
)

$ErrorActionPreference = 'Stop'
$package = Get-AppxPackage -Name $PackageName -ErrorAction SilentlyContinue
if ($package) {
    Remove-AppxPackage -Package $package.PackageFullName -ErrorAction Stop
}
