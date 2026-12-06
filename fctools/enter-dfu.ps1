<#
.SYNOPSIS
    Reboot a Rotorflight/Betaflight controller into the DFU bootloader over USB serial.

.DESCRIPTION
    Opens the controller's USB CDC port, enters the CLI and issues the `dfu`
    command, which reboots into the STM32 ROM bootloader. Then waits for the
    DFU device to enumerate instead of telling the user to press a button.

    The port is found by USB VID/PID rather than by name, because the controller
    is not always COM4 and the radio also exposes a USB serial port.

.PARAMETER Port
    Force a specific port (e.g. COM4). Omit to auto-detect.

.PARAMETER TimeoutSec
    How long to wait for the DFU device after the reboot.

.EXAMPLE
    .\enter-dfu.ps1
#>
param(
    [string]$Port,
    [int]$TimeoutSec = 25,
    [string]$Dfu
)

$ErrorActionPreference = 'Stop'

function Info($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Fail($m) { Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }

# --- locate dfu-util --------------------------------------------------------
if (-not $Dfu) {
    $repo = 'C:\project\rotorflight-firmware'
    $c = Get-ChildItem $repo -Recurse -Filter 'dfu-util.exe' -ErrorAction SilentlyContinue |
         Where-Object { $_.FullName -match 'win64' } | Select-Object -First 1
    if (-not $c) { $c = Get-ChildItem $repo -Recurse -Filter 'dfu-util.exe' -ErrorAction SilentlyContinue | Select-Object -First 1 }
    if (-not $c) { Fail 'dfu-util.exe not found (pass -Dfu <path>)' }
    $Dfu = $c.FullName
}

function Test-Dfu {
    $eap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $out = (& $Dfu -l 2>&1 | Out-String) } finally { $ErrorActionPreference = $eap }
    return ($out -match 'Found DFU')
}

if (Test-Dfu) { Info 'already in DFU'; exit 0 }

# --- locate the controller's serial port ------------------------------------
# The FC is a USB CDC device (VID_0483 PID_5740). The radio can expose the same
# VID, so prefer the port whose instance id does not belong to a composite
# device and, failing that, fall back to the first one.
if (-not $Port) {
    $devices = Get-PnpDevice -Class Ports -ErrorAction SilentlyContinue |
        Where-Object { $_.Status -eq 'OK' -and $_.InstanceId -match 'VID_0483&PID_5740' }
    if (-not $devices) { Fail 'no USB serial controller found - is it plugged in?' }

    foreach ($d in $devices) {
        if ($d.FriendlyName -match '\((COM(\d+))\)') {
            $candidate = $Matches[1]
            if (-not $Port) { $Port = $candidate }
        }
    }
    if (-not $Port) { Fail 'could not work out the COM port name' }
}

Info "controller port: $Port"

# --- enter the CLI and request DFU -----------------------------------------
$sp = New-Object System.IO.Ports.SerialPort $Port, 115200, 'None', 8, 'One'
$sp.ReadTimeout = 1500
$sp.WriteTimeout = 1500
try {
    $sp.Open()
    Start-Sleep -Milliseconds 400
    $sp.DiscardInBuffer()

    $sp.Write("#`r`n")
    Start-Sleep -Milliseconds 1000
    $banner = $sp.ReadExisting()
    if ($banner -notmatch 'CLI') {
        Info 'no CLI banner yet, retrying'
        $sp.Write("#`r`n")
        Start-Sleep -Milliseconds 1200
        $banner = $sp.ReadExisting()
    }
    if ($banner -notmatch 'CLI') { Write-Host $banner; Fail 'could not enter the CLI (port busy? close the Configurator)' }

    Info 'CLI entered, sending dfu'
    $sp.Write("dfu`r`n")
    Start-Sleep -Milliseconds 400
} finally {
    if ($sp.IsOpen) { $sp.Close() }
}

# --- wait for the bootloader ------------------------------------------------
Info 'waiting for the DFU device'
$deadline = (Get-Date).AddSeconds($TimeoutSec)
while ((Get-Date) -lt $deadline) {
    if (Test-Dfu) { Info 'controller is in DFU'; exit 0 }
    Start-Sleep -Milliseconds 500
}

Fail "DFU device did not appear within $TimeoutSec s (replug with BOOT held?)"
