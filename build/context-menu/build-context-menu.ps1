#Requires -Version 5.1
<#
.SYNOPSIS
Builds, optionally signs, and optionally installs the LanShelf Windows 11
File Explorer context-menu package.

.PARAMETER Publisher
Package publisher. Must match the signing certificate subject exactly.
The local value is "CN=NazaTekh LTD". A public CA certificate must carry the
same subject.

.PARAMETER Version
Four-part MSIX version. Must match the app version.

.PARAMETER CertThumbprint
Thumbprint of a code-signing certificate in Cert:\CurrentUser\My.

.PARAMETER CertPfx
Path to a PFX file. Use with -CertPassword.

.PARAMETER NoSign
Build the MSIX without signing. Useful for inspecting the package; do not
install it with -Install.

.PARAMETER DevRegister
Register the loose package for development. This requires Developer Mode
and copies LanShelfShell.dll plus the icon assets to -InstallDir.
The DLL must be signed with a certificate trusted by the current user for
the command to appear in the Windows 11 primary context menu.

.PARAMETER Install
Install the signed MSIX for the current user with Add-AppxPackage.

.PARAMETER Uninstall
Remove the per-user package registration and exit.

.EXAMPLE
.\build-context-menu.ps1 -NoSign

.EXAMPLE
.\build-context-menu.ps1 -CertThumbprint 1234... -Install

.EXAMPLE
.\build-context-menu.ps1 -Publisher "CN=NazaTekh LTD" -CertPfx .\NazaTekh.pfx -CertPassword secret -Install
#>
[CmdletBinding()]
param(
    [string]$Publisher = 'CN=NazaTekh LTD',
    [string]$Version = '2.1.0.0',
    [string]$CertThumbprint,
    [string]$CertPfx,
    [string]$CertPassword,
    [switch]$NoSign,
    [switch]$DevRegister,
    [switch]$Install,
    [switch]$Uninstall,
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\LanShelf')
)

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$RepoRoot = Split-Path -Parent (Split-Path -Parent $Here)
$Out = Join-Path $RepoRoot 'dist\context-menu'
$Stage = Join-Path $Out 'stage'
$PackageName = 'NazaTekh.LanShelf.ContextMenu'
$MsixPath = Join-Path $Out 'LanShelf.ContextMenu.msix'

function Find-SdkTool {
    param([Parameter(Mandatory)][string]$Name)

    $roots = @(
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin",
        "${env:ProgramFiles}\Windows Kits\10\bin"
    )
    foreach ($root in $roots) {
        if (-not (Test-Path $root)) { continue }
        $candidate = Get-ChildItem $root -Directory -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            ForEach-Object { Join-Path $_.FullName "x64\$Name" } |
            Where-Object { Test-Path $_ } |
            Select-Object -First 1
        if ($candidate) { return $candidate }
    }
    throw "$Name was not found. Install the Windows 10/11 SDK."
}

function Remove-LanShelfPackage {
    $package = Get-AppxPackage -Name $PackageName -ErrorAction SilentlyContinue
    if ($package) {
        Remove-AppxPackage -Package $package.PackageFullName -ErrorAction Stop
    }
}

function Copy-ExternalFiles {
    if (-not (Test-Path (Join-Path $InstallDir 'LanShelf.exe'))) {
        throw "LanShelf.exe was not found in $InstallDir. Build or install LanShelf first."
    }
    Copy-Item (Join-Path $Out 'LanShelfShell.dll') $InstallDir -Force
    $assetDir = Join-Path $InstallDir 'Assets'
    New-Item -ItemType Directory -Path $assetDir -Force | Out-Null

    # A sparse package resolves its declared logo paths against the external
    # install location. If these PNGs are missing there, Windows draws a blank
    # taskbar icon for the package-hosted LanShelf process.
    Copy-Item (Join-Path $Here 'Assets\*') $assetDir -Force
}

if ($Uninstall) {
    Remove-LanShelfPackage
    Write-Host "Removed $PackageName."
    return
}

if (-not (Test-Path (Join-Path $Here 'LanShelfShell.cpp'))) {
    throw "Run this script from the context-menu source folder."
}
if (-not (Test-Path (Join-Path $Here 'Assets\LanShelf.ico'))) {
    throw "Missing Assets\LanShelf.ico."
}
foreach ($asset in 'Square44x44Logo.png', 'Square150x150Logo.png', 'StoreLogo.png') {
    if (-not (Test-Path (Join-Path $Here "Assets\$asset"))) {
        throw "Missing Assets\$asset. Run make-msix-assets.py."
    }
}

New-Item -ItemType Directory -Path $Out -Force | Out-Null

# ---------------------------------------------------------------------------
# Compile the 64-bit shell extension.
# ---------------------------------------------------------------------------
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vsPath = $null
if (Test-Path $vswhere) {
    $vsPath = & $vswhere -latest -products * `
        -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 `
        -property installationPath
}
if (-not $vsPath) {
    $vsPath = 'C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools'
}
$vcvars = Join-Path $vsPath 'VC\Auxiliary\Build\vcvars64.bat'
if (-not (Test-Path $vcvars)) {
    throw "vcvars64.bat was not found under $vsPath. Install the MSVC x64 build tools."
}

$compileCmd = Join-Path $Out 'compile-context-menu.cmd'
@"
@echo off
call "$vcvars" >nul
if errorlevel 1 exit /b 1
cl /nologo /std:c++17 /EHsc /O2 /MT /DUNICODE /D_UNICODE /DWIN32_LEAN_AND_MEAN /DNOMINMAX /D_WINDOWS /D_USRDLL /c "$Here\LanShelfShell.cpp" /Fo:"$Out\LanShelfShell.obj"
if errorlevel 1 exit /b 1
link /nologo /DLL /DEF:"$Here\LanShelfShell.def" /OUT:"$Out\LanShelfShell.dll" "$Out\LanShelfShell.obj" ole32.lib oleaut32.lib shell32.lib shlwapi.lib advapi32.lib user32.lib uuid.lib
"@ | Set-Content -Encoding ASCII $compileCmd

Write-Host "Compiling LanShelfShell.dll..."
& cmd.exe /d /c "`"$compileCmd`""
if ($LASTEXITCODE -ne 0) {
    throw "Compilation failed with exit code $LASTEXITCODE."
}

# ---------------------------------------------------------------------------
# Stage the sparse package: manifest plus package logos only.
# LanShelf.exe and LanShelfShell.dll stay in the external location.
# ---------------------------------------------------------------------------
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $Stage 'Assets') -Force | Out-Null
Copy-Item (Join-Path $Here 'AppxManifest.xml') (Join-Path $Stage 'AppxManifest.xml')
Copy-Item (Join-Path $Here 'Assets\*.png') (Join-Path $Stage 'Assets')

[xml]$manifest = Get-Content (Join-Path $Stage 'AppxManifest.xml') -Raw
$manifest.Package.Identity.Publisher = $Publisher
$manifest.Package.Identity.Version = $Version
$manifest.Save((Join-Path $Stage 'AppxManifest.xml'))

$makeAppx = Find-SdkTool 'makeappx.exe'
Write-Host "Packing $MsixPath..."
& $makeAppx pack /o /nv /d $Stage /p $MsixPath
if ($LASTEXITCODE -ne 0) {
    throw "MakeAppx failed with exit code $LASTEXITCODE."
}

# ---------------------------------------------------------------------------
# Sign the DLL and the package.
#
# The DLL signature is what makes the command appear in the Windows 11
# primary context menu. The package signature is what lets a normal,
# non-Developer-Mode machine install the sparse package with -Path.
# ---------------------------------------------------------------------------
if (-not $NoSign) {
    if (-not $CertThumbprint -and -not $CertPfx) {
        throw "Specify -CertThumbprint or -CertPfx, or pass -NoSign to skip signing."
    }
    $signTool = Find-SdkTool 'signtool.exe'
    $signBaseArguments = @(
        'sign', '/fd', 'SHA256',
        '/tr', 'http://timestamp.digicert.com', '/td', 'SHA256'
    )
    if ($CertPfx) {
        if (-not $CertPassword) {
            throw "-CertPassword is required with -CertPfx."
        }
        $signBaseArguments += @('/f', (Resolve-Path $CertPfx).Path, '/p', $CertPassword)
    } else {
        $signBaseArguments += @('/sha1', $CertThumbprint)
    }

    Write-Host "Signing $(Join-Path $Out 'LanShelfShell.dll')..."
    $dllArguments = $signBaseArguments + @((Join-Path $Out 'LanShelfShell.dll'))
    & $signTool @dllArguments
    if ($LASTEXITCODE -ne 0) {
        throw "SignTool failed while signing the DLL (exit $LASTEXITCODE)."
    }

    Write-Host "Signing $MsixPath..."
    $msixArguments = $signBaseArguments + @($MsixPath)
    & $signTool @msixArguments
    if ($LASTEXITCODE -ne 0) {
        throw "SignTool failed while signing the MSIX (exit $LASTEXITCODE)."
    }
}

New-Item -ItemType Directory -Path (Join-Path $Out 'Assets') -Force | Out-Null
# Include the PNGs here as well: the installer copies this folder into the
# external install location, where the shell resolves the package logos.
Copy-Item (Join-Path $Here 'Assets\*') (Join-Path $Out 'Assets') -Force
Copy-Item (Join-Path $Here 'register-context-menu.ps1') $Out -Force
Copy-Item (Join-Path $Here 'unregister-context-menu.ps1') $Out -Force

# The trust helper and public certificate are only shipped for the local
# self-signed build. A public CA build must not trigger the trust prompt.
$localCer = Join-Path $Here 'NazaTekh-Local.cer'
$shipLocalCert = $false
if ((-not $NoSign) -and (-not $CertPfx) -and $CertThumbprint -and (Test-Path $localCer)) {
    $localPublic = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $localCer
    $shipLocalCert = ($localPublic.Thumbprint -eq $CertThumbprint)
}

if ($shipLocalCert) {
    Copy-Item $localCer $Out -Force
    Copy-Item (Join-Path $Here 'trust-certificate.ps1') $Out -Force
} else {
    Remove-Item (Join-Path $Out 'NazaTekh-Local.cer') -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $Out 'trust-certificate.ps1') -Force -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------------------
# Install.
# ---------------------------------------------------------------------------
if ($DevRegister) {
    if ($NoSign) {
        Write-Warning 'The DLL is not signed. The command will probably not appear in the Windows 11 primary context menu.'
    }
    Copy-ExternalFiles
    Remove-LanShelfPackage
    Write-Host "Registering development package from $Stage..."
    try {
        Add-AppxPackage -Register (Join-Path $Stage 'AppxManifest.xml') `
            -ExternalLocation $InstallDir -ErrorAction Stop
    } catch {
        throw "Development registration failed. Enable Windows Developer Mode and trust the signing certificate in the current user's Root and TrustedPeople stores. $($_.Exception.Message)"
    }
    Write-Host 'Development-mode registration requires Windows Developer Mode.'
    Write-Host 'The DLL must be signed with a certificate trusted by the current user.'
}

if ($Install) {
    if ($NoSign) {
        throw 'An unsigned MSIX cannot be installed on a normal Windows 11 machine. Sign it first.'
    }
    Copy-ExternalFiles
    Remove-LanShelfPackage
    Write-Host "Installing $MsixPath..."
    try {
        Add-AppxPackage -Path $MsixPath -ExternalLocation $InstallDir -ErrorAction Stop
    } catch {
        throw "Package installation failed. A self-signed MSIX needs one-time machine trust in LocalMachine\TrustedPeople and LocalMachine\Root; a public CA code-signing certificate needs no extra step. $($_.Exception.Message)"
    }
}

Write-Host ''
Write-Host 'Artifacts:'
Write-Host "  $MsixPath"
Write-Host "  $(Join-Path $Out 'LanShelfShell.dll')"
Write-Host ''
Write-Host 'Install (signed package):'
Write-Host "  Add-AppxPackage -Path `"$MsixPath`" -ExternalLocation `"$InstallDir`""
