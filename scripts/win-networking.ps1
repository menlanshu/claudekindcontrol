<#
.SYNOPSIS
  Make the cck bridge running inside WSL2 reachable from the Kindle.

.DESCRIPTION
  A server bound inside WSL2 is behind a NAT and is not reachable from the
  LAN by default. Mirrored networking mode removes that NAT entirely, which
  is why it is preferred over port forwarding: there is no per-boot WSL IP to
  chase.

  Two firewall layers apply on Windows 11 22H2 and later with WSL 2.0.9+:
  the Hyper-V firewall (which governs WSL traffic and is on by default) and
  Windows Defender Firewall. Both need a rule.

  Run from an elevated PowerShell:
      powershell -ExecutionPolicy Bypass -File scripts\win-networking.ps1
#>
[CmdletBinding()]
param(
    [int]$Port = 8377,
    [string]$Profile = "Private"
)

$ErrorActionPreference = "Stop"
# The fixed VMCreatorId Microsoft assigns to WSL.
$WslVmCreatorId = '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
$RuleName = "CCKindleBridge"

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    (New-Object Security.Principal.WindowsPrincipal $identity).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    Write-Error "Run this in an elevated PowerShell (Run as administrator)."
}

# --- 1. mirrored networking -------------------------------------------------
$wslConfig = Join-Path $env:USERPROFILE ".wslconfig"
$needsRestart = $false

if (Test-Path $wslConfig) { $content = Get-Content $wslConfig -Raw } else { $content = "" }

if ($content -match "networkingMode\s*=\s*mirrored") {
    Write-Host "[ok]   .wslconfig already sets networkingMode=mirrored"
} else {
    Write-Host "[edit] enabling mirrored networking in $wslConfig"
    if ($content) { Copy-Item $wslConfig "$wslConfig.bak" -Force }
    if ($content -notmatch "(?m)^\s*\[wsl2\]") { $content += "`r`n[wsl2]`r`n" }
    $content = $content -replace "(?m)^\s*\[wsl2\]\s*$", @"
[wsl2]
networkingMode=mirrored
dnsTunneling=true
firewall=true
"@
    Set-Content -Path $wslConfig -Value $content -Encoding ASCII
    $needsRestart = $true
}

# --- 2. firewall ------------------------------------------------------------
try {
    Get-NetFirewallHyperVRule -Name $RuleName -ErrorAction Stop | Out-Null
    Write-Host "[ok]   Hyper-V firewall rule already present"
} catch {
    Write-Host "[add]  Hyper-V firewall rule for TCP $Port"
    New-NetFirewallHyperVRule -Name $RuleName -DisplayName "Claude Kindle Bridge" `
        -Direction Inbound -VMCreatorId $WslVmCreatorId -Protocol TCP `
        -LocalPorts $Port -Action Allow | Out-Null
}

if (Get-NetFirewallRule -DisplayName "Claude Kindle Bridge" -ErrorAction SilentlyContinue) {
    Write-Host "[ok]   Defender firewall rule already present"
} else {
    Write-Host "[add]  Defender firewall rule for TCP $Port ($Profile profile)"
    New-NetFirewallRule -DisplayName "Claude Kindle Bridge" -Direction Inbound `
        -Protocol TCP -LocalPort $Port -Profile $Profile -Action Allow | Out-Null
}

# --- 3. what to do next -----------------------------------------------------
Write-Host ""
if ($needsRestart) {
    Write-Host "Run 'wsl --shutdown', reopen your distro, then start cckd." -ForegroundColor Yellow
} else {
    Write-Host "Networking is ready. Start cckd inside WSL:  ./bin/cckd"
}

$ip = (Get-NetIPAddress -AddressFamily IPv4 |
       Where-Object { $_.IPAddress -notlike "127.*" -and $_.PrefixOrigin -ne "WellKnown" } |
       Select-Object -First 1).IPAddress
Write-Host ""
Write-Host "The Kindle should point at:  http://${ip}:${Port}/?k=<token>"
Write-Host "Get the full URL with the token by running in WSL:  ./bin/cckd --print-url"
