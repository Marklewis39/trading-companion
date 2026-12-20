# Server (VPS) mode: start the trading core whenever this Windows user signs in, and again if it stops (T25).
#
# A scheduled task at sign-in, not a Windows service: services run in a separate, invisible session, where they cannot
# reach the MetaTrader 5 window. See docs/VPS.md for the full set-up.
# Usage:  powershell -ExecutionPolicy Bypass -File vps-autostart.ps1 [-Core <path to app-core.exe>] [-Remove]
param([string]$Core = (Join-Path $env:LOCALAPPDATA "Trading Companion\core\app-core.exe"), [switch]$Remove)
$ErrorActionPreference = "Stop"
$name = "Trading Companion core"

if ($Remove) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    Write-Host "Removed. The core no longer starts by itself."
    return
}
if (-not (Test-Path $Core)) { throw "app-core.exe not found at $Core. Install Trading Companion first, or pass -Core." }

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $Core -Argument "--headless" -WorkingDirectory (Split-Path $Core)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$who = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $who -Force | Out-Null
Start-ScheduledTask -TaskName $name
Write-Host "Done. The core is running and starts whenever $user signs in. Log: $env:USERPROFILE\.trading-companion\logs\core.log"
