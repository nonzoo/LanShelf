[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$SkipInstaller,
    [string]$SigningThumbprint,
    [string]$Publisher = "CN=NazaTekh LTD"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Dist = Join-Path $Root "dist"
$Work = Join-Path $Root ".build\pyinstaller"
$Icon = Join-Path $Root "assets\lanshelf.ico"
$Spec = Join-Path $Root "build\LanShelf.spec"
$ContextMenu = Join-Path $Root "build\context-menu\build-context-menu.ps1"

function Invoke-Python {
    param([string[]]$Arguments)
    & py -3.14 @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Python failed with exit code $LASTEXITCODE."
    }
}

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw "Python launcher 'py' not found. Install Python 3.14."
}
Invoke-Python @("--version")

if (-not $SkipTests) {
    Write-Host "Running tests..."
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "tests\run.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "Tests failed."
    }
}

Write-Host "Generating icon..."
Invoke-Python @((Join-Path $Root "build\make_icon.py"))
if (-not (Test-Path $Icon)) {
    throw "Icon missing: $Icon"
}

Write-Host "Checking build tools..."
try {
    Invoke-Python @("-c", "import PyInstaller")
} catch {
    throw "PyInstaller is not installed. Run: py -3.14 -m pip install -r requirements-build.txt"
}

$Iscc = $null
if (-not $SkipInstaller) {
    $Candidates = @(
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )
    $Iscc = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $Iscc) {
        $IsccCommand = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($IsccCommand) {
            $Iscc = $IsccCommand.Source
        }
    }
    if (-not $Iscc) {
        throw "Inno Setup 6 not found. Install it or run with -SkipInstaller."
    }
}

if (Test-Path $Dist) {
    Remove-Item -LiteralPath $Dist -Recurse -Force
}
if (Test-Path $Work) {
    Remove-Item -LiteralPath $Work -Recurse -Force
}

Write-Host "Building app..."
Invoke-Python @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--distpath", $Dist,
    "--workpath", $Work,
    $Spec
)

$Exe = Join-Path $Dist "LanShelf\LanShelf.exe"
if (-not (Test-Path $Exe)) {
    throw "PyInstaller did not produce $Exe"
}

if (-not $SkipInstaller) {
    if (-not (Test-Path $ContextMenu)) {
        throw "Context-menu build script not found: $ContextMenu"
    }
    Write-Host "Generating context-menu assets..."
    Invoke-Python @((Join-Path $Root "build\context-menu\make-msix-assets.py"))
    Write-Host "Building context menu package..."
    if ($SigningThumbprint) {
        & $ContextMenu -Publisher $Publisher -CertThumbprint $SigningThumbprint
    } else {
        & $ContextMenu -NoSign
        Write-Warning "Context-menu DLL and MSIX are unsigned. The Windows 11 primary menu will not appear; the installer falls back to the legacy HKCU verbs."
    }

    Write-Host "Building installer..."
    & $Iscc (Join-Path $Root "build\LanShelf.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup failed."
    }
}

Write-Host ""
Write-Host "Artifacts:"
Write-Host "  $Exe"
Get-ChildItem -Path $Dist -Filter "LanShelf-*-setup.exe" -ErrorAction SilentlyContinue |
    ForEach-Object { Write-Host "  $($_.FullName)" }