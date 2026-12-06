<#
.SYNOPSIS
  Verify that the flight controller's settings sector still matches a backup.

.DESCRIPTION
  Reads the settings (config) sector over DFU and compares it byte-for-byte
  with the same sector inside a full-flash dump.  Use it after any flash to
  prove the parameters were not touched.

.PARAMETER Backup
  A full-flash .bin dump (e.g. what flash.ps1 saved before flashing).

.PARAMETER Base
  Flash base address. Default 0x08000000.

.PARAMETER ConfigStart
  Settings sector start. Default 0x08004000 (STM32F722 sector 1).

.PARAMETER ConfigLength
  Settings sector length. Default 0x4000 (16 KB).

.PARAMETER Dfu
  dfu-util.exe. Default: auto-detect under <repo>/downloads/dfu-util/.

.EXAMPLE
  .\verify-config.ps1 -Backup .\obj\flashwork\backup_20261103_110000.bin
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Backup,
    [string]$Base = '0x08000000',
    [string]$ConfigStart = '0x08004000',
    [uint32]$ConfigLength = 0x4000,
    [string]$Dfu
)

$ErrorActionPreference = 'Stop'
function Info($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Fail($m) { Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }

if (-not (Test-Path $Backup)) { Fail "backup not found: $Backup" }
$Backup = (Resolve-Path $Backup).Path

# dfu-util: first reuse the build flash.ps1 resolved and validated (it ranks by
# host architecture, checks that the binary starts, and probes which one really
# enumerates - see its locate-tools block), then fall back to the archive under
# the checkout.  Keeping the ranking in one place is deliberate: the win32 build
# in that archive does not start at all (0xC0000135, missing mingw runtime).
if (-not $Dfu) {
    $cache = Join-Path $PSScriptRoot '.dfu-util.path'
    if (Test-Path $cache) {
        $cached = Get-Content $cache -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cached -and (Test-Path $cached)) { $Dfu = $cached }
    }
}

if (-not $Dfu) {
    $repo = Split-Path (Split-Path $Backup)
    $all = Get-ChildItem (Join-Path $repo 'downloads\dfu-util') -Recurse -Filter 'dfu-util.exe' -ErrorAction SilentlyContinue
    $c = $all | Where-Object { $_.FullName -match 'win64' } | Select-Object -First 1
    if (-not $c) { $c = $all | Select-Object -First 1 }
    if ($c) { $Dfu = $c.FullName }
}
if (-not $Dfu -or -not (Test-Path $Dfu)) { Fail 'dfu-util.exe not found (pass -Dfu, or run flash.ps1 once to record one)' }
Info "dfu-util: $Dfu"

$baseU = [Convert]::ToUInt32($Base, 16)
$cfgStartU = [Convert]::ToUInt32($ConfigStart, 16)
$cfgOff = [int]($cfgStartU - $baseU)

$list = & $Dfu -l 2>&1 | Out-String
if ($list -notmatch 'Found DFU') { Fail 'no DFU device (put the FC in DFU mode)' }

$tmp = Join-Path $env:TEMP ('cfgread_' + (Get-Date -Format 'HHmmss') + '.bin')
Info "reading $ConfigLength bytes from $ConfigStart"
& $Dfu -a 0 -d 0483:df11 -s ("0x{0:X}:0x{1:X}" -f $cfgStartU, $ConfigLength) -U $tmp 2>&1 | Out-Null
if (-not (Test-Path $tmp) -or (Get-Item $tmp).Length -ne $ConfigLength) { Fail 'read failed' }

$b = [System.IO.File]::ReadAllBytes($Backup)
$r = [System.IO.File]::ReadAllBytes($tmp)
Remove-Item $tmp -Force

$diff = 0; $first = -1
for ($i = 0; $i -lt $ConfigLength; $i++) {
    if ($b[$cfgOff + $i] -ne $r[$i]) { $diff++; if ($first -lt 0) { $first = $i } }
}

if ($diff -eq 0) {
    Info "settings sector IDENTICAL to the backup ($ConfigLength bytes, 0 differ)"
    exit 0
}

Write-Host "settings sector DIFFERS: $diff / $ConfigLength bytes" -ForegroundColor Yellow
Write-Host ("first difference at flash 0x{0:X}  backup={1:X2}  controller={2:X2}" -f ($cfgStartU + $first), $b[$cfgOff + $first], $r[$first])
for ($i = $first; $i -lt $ConfigLength; $i++) {
    if ($b[$cfgOff + $i] -ne $r[$i]) {
        Write-Host ("  +0x{0:X4}  {1:X2} -> {2:X2}" -f $i, $b[$cfgOff + $i], $r[$i])
    }
}
exit 1
