<#
.SYNOPSIS
  Build the OpenSkydive MSI for Windows x64: the client and the bundled brain.

.DESCRIPTION
  1. cargo build --locked --release of openskydive-windows.
  2. A standalone CPython (python-build-standalone "install_only" archive for
     x86_64-pc-windows-msvc), checked against the SHA-256 you pass.
  3. The brain installed into it from this checkout with its exactly pinned
     dependencies, wheels only (pip --only-binary=:all:).
  4. WiX Toolset 5 (pinned) builds out\OpenSkydive-<version>-x64.msi.

  It builds a file. It does not sign, upload or publish anything.
  Not run on a real machine yet (see ..\README.md).

.EXAMPLE
  pwsh clients/windows/packaging/build-msi.ps1 -PythonUrl <archive URL> -PythonSha256 <hex>
#>
param(
  [Parameter(Mandatory = $true)] [string] $PythonUrl,
  [Parameter(Mandatory = $true)] [ValidatePattern('^[0-9a-fA-F]{64}$')] [string] $PythonSha256,
  [string] $Version = "0.1.0",
  [string] $WixVersion = "5.0.2"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Here = $PSScriptRoot
$Root = (Resolve-Path (Join-Path $Here "..\..\..")).Path
$Out = Join-Path $Here "out"
$Stage = Join-Path $Out "stage"

if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force -Path (Join-Path $Stage "bin"), (Join-Path $Stage "brain") | Out-Null

Write-Host "1/4 client (release)"
# No build-machine paths in the binary: panic locations name the checkout
# and the cargo registry (which holds the user name); map both to neutral names.
$CargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $HOME ".cargo" }
$env:RUSTFLAGS = "--remap-path-prefix=$Root=openskydive --remap-path-prefix=$CargoHome=cargo"
cargo build --locked --release --manifest-path (Join-Path $Root "clients\Cargo.toml") -p openskydive-windows --bin openskydive-windows
if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }
Remove-Item Env:RUSTFLAGS
Copy-Item (Join-Path $Root "clients\target\release\openskydive-windows.exe") (Join-Path $Stage "bin")

Write-Host "2/4 standalone Python, checked"
$Archive = Join-Path $Out "python.tar.gz"
Invoke-WebRequest -Uri $PythonUrl -OutFile $Archive -UseBasicParsing
$Actual = (Get-FileHash -Algorithm SHA256 $Archive).Hash
if ($Actual -ne $PythonSha256.ToUpperInvariant()) { throw "Python archive SHA-256 is $Actual, expected $PythonSha256" }
tar -xzf $Archive -C (Join-Path $Stage "brain")
if ($LASTEXITCODE -ne 0) { throw "cannot extract the Python archive" }
$Python = Join-Path $Stage "brain\python\python.exe"
if (-not (Test-Path $Python)) { throw "the archive has no python\python.exe (use an install_only build)" }

Write-Host "3/4 brain and its pinned dependencies (wheels only)"
$PyDir = Join-Path $Stage "brain\python"
& $Python -I -m pip install --disable-pip-version-check --no-cache-dir --no-compile --no-warn-script-location --only-binary=:all: $Root
if ($LASTEXITCODE -ne 0) { throw "pip install of the brain failed" }
# Strip this machine's paths, as the macOS DMG build does:
# - direct_url.json records the checkout this was installed from (file:///...);
# - console-script launchers in Scripts\ embed the build-time python.exe path
#   (the brain runs as `python.exe -m openskydive.cli`, pip as `python -m pip`);
# - byte-code is compiled once here with the stage folder stripped (-s) and a
#   neutral prefix (-p), and unchecked-hash so it stays valid wherever it lands.
Get-ChildItem -Path (Join-Path $PyDir "Lib\site-packages") -Recurse -Filter "direct_url.json" | Remove-Item -Force
$Scripts = Join-Path $PyDir "Scripts"
if (Test-Path $Scripts) { Remove-Item -Recurse -Force $Scripts }
Get-ChildItem -Path $PyDir -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
& $Python -I -m compileall -q -j 0 --invalidation-mode unchecked-hash -s $PyDir -p "brain\python" (Join-Path $PyDir "Lib")
if ($LASTEXITCODE -ne 0) { throw "compileall failed" }
& $Python -I -B -c "import openskydive, sys; print('brain', openskydive.__name__, sys.version)"
if ($LASTEXITCODE -ne 0) { throw "the bundled brain does not import" }
Copy-Item (Join-Path $Here "openskydive-brain.cmd") $Stage
Copy-Item (Join-Path $Root "LICENSE") (Join-Path $Stage "LICENSE.txt")

# Nothing in the package may name the checkout, the stage folder or the cargo
# home (the build user's profile): fail the build if any file does.
$Needles = @($Root, $Stage, $CargoHome) | ForEach-Object { $_; $_.Replace('\', '/') } | Select-Object -Unique
$Hits = Get-ChildItem -Path $Stage -Recurse -File | Select-String -SimpleMatch -Pattern $Needles -List
if ($Hits) {
  $Hits | ForEach-Object { Write-Host "build path in: $($_.Path)" }
  throw "build-machine paths left in the package (see above)"
}

Write-Host "4/4 MSI (WiX $WixVersion)"
$Tools = Join-Path $Out "tools"
if (-not (Test-Path (Join-Path $Tools "wix.exe"))) {
  dotnet tool install --tool-path $Tools wix --version $WixVersion
  if ($LASTEXITCODE -ne 0) { throw "cannot install WiX $WixVersion" }
}
$Msi = Join-Path $Out "OpenSkydive-$Version-x64.msi"
& (Join-Path $Tools "wix.exe") build (Join-Path $Here "OpenSkydive.wxs") -arch x64 -d "Version=$Version" -d "StageDir=$Stage" -o $Msi
if ($LASTEXITCODE -ne 0) { throw "wix build failed" }

$Hash = (Get-FileHash -Algorithm SHA256 $Msi).Hash
Write-Host "built $Msi"
Write-Host "sha256 $Hash"
Write-Host "Not signed and not published. Install for a test with: msiexec /i `"$Msi`""
