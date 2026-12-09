#Requires -Version 5.1
<#
.SYNOPSIS
Creates the local NazaTekh code-signing certificate for development builds.

Run this as the normal desktop user, not elevated. The private key is created
in Cert:\CurrentUser\My and the public certificate is exported next to this
script. This certificate is self-signed, so other PCs must trust the exported
.cer before they can install the MSIX. For public distribution use a real
code-signing certificate from a public CA.
#>
[CmdletBinding()]
param(
    [string]$Subject = 'CN=NazaTekh LTD',
    [string]$CerPath = (Join-Path $PSScriptRoot 'NazaTekh-Local.cer'),
    [switch]$TrustCurrentUser
)

$ErrorActionPreference = 'Stop'

$cert = New-SelfSignedCertificate `
    -Type CodeSigningCert `
    -Subject $Subject `
    -CertStoreLocation Cert:\CurrentUser\My `
    -KeyExportPolicy Exportable `
    -NotAfter (Get-Date).AddYears(3)

Export-Certificate -Cert $cert -FilePath $CerPath -Force | Out-Null

if ($TrustCurrentUser) {
    & certutil.exe -user -addstore TrustedPeople $CerPath | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "certutil failed for CurrentUser\TrustedPeople (exit $LASTEXITCODE)."
    }

    & certutil.exe -user -addstore Root $CerPath | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "certutil failed for CurrentUser\Root (exit $LASTEXITCODE)."
    }
}

Write-Host 'Created local code-signing certificate:'
$cert | Format-List Subject, Thumbprint, NotAfter
Write-Host "Exported public certificate: $CerPath"
Write-Host ''
Write-Host 'Build and sign:'
Write-Host "  .\build-context-menu.ps1 -Publisher `"$Subject`" -CertThumbprint $($cert.Thumbprint)"
