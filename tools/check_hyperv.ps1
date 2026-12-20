# Read-only host prerequisites for two disposable test guests.
[CmdletBinding()]
param(
    [ValidateRange(256, 65536)][int]$GuestMiB = 1024,
    [ValidateRange(0, 65536)][int]$ReserveMiB = 2048,
    [string]$GuestImage,
    [ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ApprovedSha256
)
$ErrorActionPreference = 'Stop'
if ([bool]$GuestImage -ne [bool]$ApprovedSha256) {
    throw 'Supply both GuestImage and ApprovedSha256.'
}
$system = Get-CimInstance Win32_OperatingSystem
$features = Get-CimInstance Win32_OptionalFeature -Filter "Name LIKE 'Microsoft-Hyper-V%'"
$enabled = @($features | Where-Object InstallState -eq 1 | Select-Object -ExpandProperty Name)
$service = Get-Service vmms -ErrorAction SilentlyContinue
$available = [math]::Floor($system.FreePhysicalMemory / 1024)
$needed = 2 * $GuestMiB + $ReserveMiB
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
$checks = [ordered]@{
    hyperv = $enabled -contains 'Microsoft-Hyper-V'
    management = $enabled -contains 'Microsoft-Hyper-V-Management-PowerShell'
    vmms = $service.Status -eq 'Running'
    memory = $available -ge $needed
    managementAccess = $false
}
$queryError = $null
if ($checks.management -and $checks.vmms) {
    try {
        Get-VMHost -ErrorAction Stop | Out-Null
        $checks.managementAccess = $true
    } catch {
        # Keep host names out of the machine-readable report.
        $queryError = $_.Exception.GetType().Name
    }
}
$blocked = @($checks.Keys | Where-Object { -not $checks[$_] })
$imageStatus = 'not_supplied'
if ($GuestImage) {
    $imageStatus = 'missing'
    if (Test-Path -LiteralPath $GuestImage -PathType Leaf) {
        $digest = (Get-FileHash -LiteralPath $GuestImage -Algorithm SHA256).Hash
        $imageStatus = if ($digest -eq $ApprovedSha256) { 'matched' } else { 'mismatch' }
    }
}
[ordered]@{
    checks = $checks
    elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    hypervAdmin = $principal.IsInRole([Security.Principal.SecurityIdentifier]::new('S-1-5-32-578'))
    managementError = $queryError
    guestImage = $imageStatus
    availableMiB = $available
    plannedMiB = $needed
    blocked = $blocked
    readyForGuestSetup = $blocked.Count -eq 0
} | ConvertTo-Json
if ($blocked.Count -or ($GuestImage -and $imageStatus -ne 'matched')) { exit 2 }
