# Only after the Windows laboratory checks. Runs as the current user: at logon in the
# interactive session, or with -WithoutLogon at startup in session 0 (S4U, no stored password).
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Config,
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_-]{1,64}$')][string]$TaskName,
    [switch]$WithoutLogon
)
$ErrorActionPreference = 'Stop'
$pythonPath = (Resolve-Path -LiteralPath $Python).Path
$configPath = (Resolve-Path -LiteralPath $Config).Path
if ($pythonPath.Contains('"') -or $configPath.Contains('"')) { throw 'Invalid path' }
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { throw 'Task already exists' }
& $pythonPath -I -m winmentor_connector --config $configPath check-config
if ($LASTEXITCODE -ne 0) { throw 'Invalid connector configuration' }
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$arguments = '-I -m winmentor_connector --config "' + $configPath + '" serve'
$action = New-ScheduledTaskAction -Execute $pythonPath -Argument $arguments
if ($WithoutLogon) {
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
} else {
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
}
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Write-Output 'Task registered; it has not been started by this script.'
