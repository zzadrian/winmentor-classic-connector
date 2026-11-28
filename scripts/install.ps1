# Prepare a versioned environment. Does not register a task/service or alter WinMENTOR.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Wheel,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$Sha256,
    [Parameter(Mandatory=$true)][string]$ReleaseDirectory
)
$ErrorActionPreference = 'Stop'
$wheelPath = (Resolve-Path -LiteralPath $Wheel).Path
$pythonPath = (Resolve-Path -LiteralPath $Python).Path
if ([IO.Path]::GetExtension($wheelPath) -ne '.whl') { throw 'Expected a wheel' }
if ((Get-FileHash -LiteralPath $wheelPath -Algorithm SHA256).Hash -ne $Sha256) { throw 'Wheel hash mismatch' }
if (Test-Path -LiteralPath $ReleaseDirectory) { throw 'Use a new release directory' }
& $pythonPath -m venv $ReleaseDirectory
if ($LASTEXITCODE -ne 0) { throw 'Creating the environment failed' }
$releasePython = Join-Path $ReleaseDirectory 'Scripts\python.exe'
& $releasePython -m pip install --disable-pip-version-check $wheelPath
if ($LASTEXITCODE -ne 0) { throw 'Installing the wheel failed; this release is not active' }
& $releasePython -I -m winmentor_connector --version
if ($LASTEXITCODE -ne 0) { throw 'Release check failed' }
Write-Output 'Release prepared. Configure and test it before starting the connector.'
