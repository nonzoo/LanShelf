#Requires -Version 5.1
<#
.SYNOPSIS
Imports the LanShelf public certificate into the machine trust stores.

This helper is run elevated by the installer only when the user agrees to
trust the self-signed LanShelf certificate. It is not used for a publicly
trusted CA certificate, because Windows already trusts that chain.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$CerPath
)

$ErrorActionPreference = 'Stop'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'This helper must run elevated.'
}

$resolved = (Resolve-Path -LiteralPath $CerPath).Path

& certutil.exe -addstore -f TrustedPeople $resolved | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "certutil failed for LocalMachine\TrustedPeople (exit $LASTEXITCODE)."
}

& certutil.exe -addstore -f Root $resolved | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "certutil failed for LocalMachine\Root (exit $LASTEXITCODE)."
}
