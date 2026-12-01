# Implements: AD-069, AD-071, AD-074
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^\d+\.\d+\.\d+([-.][0-9A-Za-z.]+)?$')]
    [string]$Version
)

$ErrorActionPreference = 'Stop'

$buildRoot = 'build\release\windows'
$distRoot = "$buildRoot\dist"
$releaseRoot = 'release'

# The spec reads the version from the installed package; the installer's name
# must say the same.
$installed = python -c "from importlib.metadata import version; print(version('ibkr-to-xero'))"
if ($installed -ne $Version) {
    throw "Asked to build $Version, but the installed ibkr-to-xero is $installed. Reinstall it."
}

Remove-Item -Recurse -Force $buildRoot -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $distRoot, $releaseRoot | Out-Null

# One folder, both programs over one _internal: packaging\ibkr-to-xero.spec.
python -m PyInstaller --noconfirm --clean `
    --workpath "$buildRoot\work" `
    --distpath $distRoot `
    packaging\ibkr-to-xero.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

# Inno Setup 7 where it installs itself, else 6, which GitHub's runners have.
$iscc = @(
    (Join-Path $env:ProgramFiles 'Inno Setup 7\ISCC.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe')
) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $iscc) {
    throw 'Inno Setup was not found. Install it, then rerun this script.'
}

& $iscc "/DMyAppVersion=$Version" packaging\windows\installer.iss
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup failed with exit code $LASTEXITCODE."
}
