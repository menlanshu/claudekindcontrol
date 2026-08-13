<#
.SYNOPSIS
  Fallback for NAT-mode WSL2: forward a Windows port into the WSL VM.

.DESCRIPTION
  Only needed when mirrored networking is unavailable (Windows 10, or an
  older Windows 11). The WSL VM gets a new IP on every boot, so this has to
  re-run each time -- pass -Install to register it as a logon task that does
  that for you.

  Run from an elevated PowerShell:
      powershell -ExecutionPolicy Bypass -File scripts\win-portproxy.ps1
      powershell -ExecutionPolicy Bypass -File scripts\win-portproxy.ps1 -Install
#>
[CmdletBinding()]
param(
    [int]$Port = 8377,
    [switch]$Install,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

if ($Remove) {
    netsh interface portproxy delete v4tov4 listenport=$Port listenaddress=0.0.0.0
    Unregister-ScheduledTask -TaskName "CCKindlePortProxy" -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "removed port proxy and logon task"
    exit 0
}

$wslIp = (wsl hostname -I).Trim().Split(" ")[0]
if (-not $wslIp) { Write-Error "Could not determine the WSL IP. Is the distro running?" }

Write-Host "forwarding 0.0.0.0:$Port -> ${wslIp}:$Port"
# Delete first: the old entry points at the previous boot's WSL IP.
netsh interface portproxy delete v4tov4 listenport=$Port listenaddress=0.0.0.0 2>$null | Out-Null
netsh interface portproxy add v4tov4 listenport=$Port listenaddress=0.0.0.0 `
    connectport=$Port connectaddress=$wslIp

if (-not (Get-NetFirewallRule -DisplayName "Claude Kindle Bridge" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName "Claude Kindle Bridge" -Direction Inbound `
        -Protocol TCP -LocalPort $Port -Profile Private -Action Allow | Out-Null
    Write-Host "added Defender firewall rule for TCP $Port"
}

if ($Install) {
    $script = $MyInvocation.MyCommand.Path
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`" -Port $Port"
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest
    Register-ScheduledTask -TaskName "CCKindlePortProxy" -Action $action -Trigger $trigger `
        -Principal $principal -Force | Out-Null
    Write-Host "registered logon task 'CCKindlePortProxy' to refresh this on every boot"
}

netsh interface portproxy show v4tov4
