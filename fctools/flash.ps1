<#
.SYNOPSIS
  Safely flash a Rotorflight firmware .hex to an STM32 flight controller,
  keeping the settings (config) sector intact.

.DESCRIPTION
  dfu-util 0.11 does NOT accept Intel HEX, and flashing the whole raw .bin
  would erase the settings sector.  This script therefore:
    1. backs up the complete flash (read-only)
    2. converts the .hex to a raw binary with objcopy
    3. splits it around the settings sector
    4. flashes the two pieces at their real addresses (no ":leave" yet)
    5. reads the whole flash back and compares it byte-for-byte
  The controller is left in DFU mode; replug USB to boot the new firmware.

.PARAMETER Hex
  Firmware .hex to flash.

.PARAMETER Base
  Flash base address. Default 0x08000000.

.PARAMETER FlashSize
  Total flash size in bytes. Default 0x80000 (512 KB, STM32F722).

.PARAMETER ConfigStart
  Settings sector start. Default 0x08004000 (STM32F722 sector 1).

.PARAMETER ConfigLength
  Settings sector length. Default 0x4000 (16 KB).

.PARAMETER Dfu
  dfu-util.exe. Default: every build under the checkout's downloads\, the toolchain
  dir and PATH, ranked by host architecture and validated by running it; the one
  that actually enumerates the device is used.

.PARAMETER Objcopy
  arm-none-eabi-objcopy.exe. Default: auto-detect under %USERPROFILE%\.dsh\toolchains,
  then the checkout's downloads\.

.PARAMETER Work
  Scratch and backup directory. Default: <repo>\obj\flashwork when the checkout is
  found, otherwise flashwork\ next to the hex.

.PARAMETER SkipVerify
  Skip the read-back comparison (faster, not recommended).

.PARAMETER DryRun
  Resolve the tools, convert the hex and print the piece plan, then exit without
  touching the controller. Use it to check discovery before a real flash.

.EXAMPLE
  .\flash.ps1 -Hex C:\project\rotorflight-firmware\obj\rotorflight_4.6.0_STM32F7X2.hex
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Hex,
    [string]$Base = '0x08000000',
    [uint32]$FlashSize = 0x80000,
    [string]$ConfigStart = '0x08004000',
    [uint32]$ConfigLength = 0x4000,
    [string]$CustomDefaultsStart = '0x08002800',
    [string]$Dfu,
    [string]$Objcopy,
    [string]$Work,
    [switch]$SkipVerify,
    [switch]$NoLeave,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
function Info($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Fail($m) { Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }
function Addr($s) { return [Convert]::ToUInt32($s, 16) }

# dfu-util prints its "Invalid DFU suffix signature" note on stderr.  With
# $ErrorActionPreference = 'Stop' PowerShell turns that into a terminating
# NativeCommandError and aborts the script half way through a flash.  Run it with
# Continue and judge success from the output instead.
function Invoke-Captured([string]$exe, [string[]]$exeArgs) {
    $eap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { return (& $exe @exeArgs 2>&1 | Out-String) }
    finally { $ErrorActionPreference = $eap }
}

function Invoke-Dfu([string[]]$DfuArgs) {
    return (Invoke-Captured $Dfu $DfuArgs)
}

if (-not (Test-Path $Hex)) { Fail "hex not found: $Hex" }
$Hex = (Resolve-Path $Hex).Path

# --- locate the checkout ----------------------------------------------------
# The hex is not always at <repo>\obj\.  Archived builds live in
# AK700\firmware\, and a hex copied to a temp dir is a normal case too.  Deriving
# the repo root as "two levels above the hex" therefore resolved to <repo>\AK700\
# and every tool search below it came back empty, which surfaced as the
# misleading "dfu-util.exe not found".  Walk up instead and take the first
# directory that really is this checkout.
#
# Only strong markers count: "has a downloads folder" alone matches
# C:\Users\<name> (Windows' own Downloads, case-insensitively) and sent the work
# directory into %TEMP% during testing.
function Find-RepoRoot([string]$start) {
    if (-not $start -or -not (Test-Path $start)) { return $null }
    $d = $start
    while ($d) {
        $isCheckout = (Test-Path (Join-Path $d 'Makefile')) -and (Test-Path (Join-Path $d 'src\main'))
        $hasGitAndTools = (Test-Path (Join-Path $d '.git')) -and (Test-Path (Join-Path $d 'downloads'))
        if ($isCheckout -or $hasGitAndTools) { return $d }
        $p = Split-Path $d -Parent
        if (-not $p -or $p -eq $d) { break }
        $d = $p
    }
    return $null
}

$repo = $null
foreach ($seed in @((Split-Path $Hex -Parent), $PSScriptRoot, (Get-Location).Path)) {
    $repo = Find-RepoRoot $seed
    if ($repo) { break }
}

if (-not $Work) {
    if ($repo -and (Test-Path (Join-Path $repo 'obj'))) { $Work = Join-Path $repo 'obj\flashwork' }
    else { $Work = Join-Path (Split-Path $Hex -Parent) 'flashwork' }
}
$work = $Work
New-Item -ItemType Directory -Path $work -Force | Out-Null
if ($repo) { Info "repo: $repo" } else { Info 'repo: not found - searching the hex directory, the script directory and the current directory' }
Info "work dir: $work"

# --- locate tools -----------------------------------------------------------
# Two things make a naive Get-ChildItem -Recurse -Filter pick the wrong binary:
# the official archive ships win32 and win64 side by side, and the win32 build
# starts fine under WOW64 but cannot enumerate the device (dfu-util -l prints
# nothing).  So rank by host architecture, validate that the binary runs at all,
# and let the enumeration probe in step 1 have the last word.
$searchRoots = New-Object 'System.Collections.Generic.List[string]'
function Add-SearchRoot([string]$p) {
    if (-not $p -or -not (Test-Path $p)) { return }
    $f = (Resolve-Path $p).Path
    if (-not $searchRoots.Contains($f)) { [void]$searchRoots.Add($f) }
}
Add-SearchRoot (Join-Path $env:USERPROFILE '.dsh\toolchains')
Add-SearchRoot (Join-Path $env:USERPROFILE '.dsh')
if ($repo) { Add-SearchRoot (Join-Path $repo 'downloads') }
$probe = Split-Path $Hex -Parent
while ($probe) {
    Add-SearchRoot (Join-Path $probe 'downloads')
    $up = Split-Path $probe -Parent
    if (-not $up -or $up -eq $probe) { break }
    $probe = $up
}
Add-SearchRoot (Join-Path (Get-Location).Path 'downloads')

function Get-ToolFiles([string]$pattern, [string[]]$names) {
    $out = New-Object 'System.Collections.Generic.List[object]'
    $seen = @{}
    foreach ($root in $searchRoots) {
        Get-ChildItem $root -Recurse -File -Filter $pattern -ErrorAction SilentlyContinue | ForEach-Object {
            if ($names -notcontains $_.Name) { return }
            if ($seen.ContainsKey($_.FullName)) { return }
            $seen[$_.FullName] = $true
            [void]$out.Add($_)
        }
    }
    return $out
}

# "Runs" means it produced a version banner: a wrong-architecture or
# missing-DLL binary fails here instead of half way through a flash.
function Test-ToolRuns([string]$exe) {
    if (-not (Test-Path $exe)) { return $false }
    $eap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $exe --version 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) { return $false }
        return ($out -match 'dfu-util|GNU objcopy|GNU binutils')
    }
    catch { return $false }
    finally { $ErrorActionPreference = $eap }
}

$hostArch = 'win32'
if ($env:PROCESSOR_ARCHITECTURE -match '64') { $hostArch = 'win64' }

function Get-DfuScore($f) {
    $score = 500
    if ($f.FullName -match ('\\' + [regex]::Escape($hostArch) + '\\')) { $score = 1000 }
    elseif ($f.FullName -match '\\win(32|64)\\') { $score = 0 }
    if ($f.Name -eq 'dfu-util-static.exe') { $score += 100 }
    $score -= $f.FullName.Split('\').Count
    return $score
}

$dfuCandidates = New-Object 'System.Collections.Generic.List[string]'
# Last known good build, so a later run from an unrelated directory (a hex in
# %TEMP%, the script started from elsewhere) still resolves.  It is re-tested on
# every run and never trusted blindly.
$cacheFile = Join-Path $PSScriptRoot '.dfu-util.path'
if ($Dfu) {
    if (-not (Test-ToolRuns $Dfu)) { Fail "dfu-util does not run: $Dfu" }
    [void]$dfuCandidates.Add($Dfu)
    Info "dfu-util (explicit): $Dfu"
}
else {
    $ranked = Get-ToolFiles 'dfu-util*.exe' @('dfu-util.exe', 'dfu-util-static.exe') |
              Sort-Object -Property @{ Expression = { Get-DfuScore $_ } } -Descending
    foreach ($f in $ranked) {
        if (Test-ToolRuns $f.FullName) { [void]$dfuCandidates.Add($f.FullName) }
        else { Info "skipping $($f.FullName) (does not run)" }
    }
    if ($dfuCandidates.Count -eq 0 -and (Test-Path $cacheFile)) {
        $cached = Get-Content $cacheFile -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cached -and (Test-ToolRuns $cached)) {
            [void]$dfuCandidates.Add($cached)
            Info "dfu-util from cache: $cached"
        }
    }
    if ($dfuCandidates.Count -eq 0) {
        $hint = ($searchRoots | ForEach-Object { "`n    $_" }) -join ''
        $where = 'the checkout was not found from the hex path, the script path or the current directory'
        if ($repo) { $where = "checkout: $repo" }
        Fail ("dfu-util.exe not found. Searched:$hint`n  ($where)`n  Run the script from the checkout, or pass -Dfu <path>, or unpack the archive into <repo>\downloads\dfu-util\")
    }
    try { Set-Content -Path $cacheFile -Value $dfuCandidates[0] -Encoding ASCII -ErrorAction Stop }
    catch { }
    Info "dfu-util builds found: $($dfuCandidates.Count), best $($dfuCandidates[0])"
}

if (-not $Objcopy) {
    $ranked = Get-ToolFiles 'arm-none-eabi-objcopy.exe' @('arm-none-eabi-objcopy.exe')
    foreach ($f in $ranked) {
        if (Test-ToolRuns $f.FullName) { $Objcopy = $f.FullName; break }
    }
}
if (-not $Objcopy -or -not (Test-Path $Objcopy)) { Fail 'arm-none-eabi-objcopy.exe not found (pass -Objcopy)' }
Info "objcopy: $Objcopy"

$baseU = Addr $Base
$cfgStartU = Addr $ConfigStart
$cfgEndU = $cfgStartU + $ConfigLength
$cfgOff = [int]($cfgStartU - $baseU)
$p2Off = [int]($cfgEndU - $baseU)

# --- hex -> bin (no device access, so it runs before the DFU check) ----------
$bin = Join-Path $work 'firmware.bin'
Info 'converting hex -> bin'
& $Objcopy -I ihex -O binary $Hex $bin
if (-not (Test-Path $bin)) { Fail 'objcopy failed' }
$bytes = [System.IO.File]::ReadAllBytes($bin)
Info ("firmware.bin = {0} bytes (ends at 0x{1:X8})" -f $bytes.Length, ($baseU + $bytes.Length))

# objcopy fills every gap with 0x00. The board custom-defaults blob lives between
# the vector table and the settings sector and is NOT part of the firmware image,
# so writing that zero fill over it erases the board defaults (the firmware then
# reports "NO CUSTOM DEFAULTS FOUND" and `defaults` falls back to compiled values).
# Restore that span from the backup we just took.
$customOff = [int]((Addr $CustomDefaultsStart) - $baseU)

# $restoreFrom is the whole-flash backup (or $null in a dry run, where nothing is
# written anyway).
function Split-Image([byte[]]$img, [byte[]]$restoreFrom) {
    $out = @()
    if ($img.Length -le $cfgOff) {
        # whole image is below the settings sector
        $out += @{ Addr = $baseU; Data = $img; Leave = $true }
        return , $out
    }
    # code both below and inside the settings span: only the lower part is ours
    $p1 = New-Object byte[] $cfgOff
    [Array]::Copy($img, 0, $p1, 0, $cfgOff)
    if ($restoreFrom -and $customOff -gt 0 -and $customOff -lt $cfgOff -and $restoreFrom.Length -ge $cfgOff) {
        [Array]::Copy($restoreFrom, $customOff, $p1, $customOff, $cfgOff - $customOff)
        Info 'custom defaults preserved from the backup'
    }
    if ($img.Length -le $p2Off) {
        $out += @{ Addr = $baseU; Data = $p1; Leave = $true }
        return , $out
    }
    $p2 = New-Object byte[] ($img.Length - $p2Off)
    [Array]::Copy($img, $p2Off, $p2, 0, $p2.Length)
    $out += @{ Addr = $baseU; Data = $p1; Leave = $false }
    $out += @{ Addr = $cfgEndU; Data = $p2; Leave = $false }
    return , $out
}

if ($DryRun) {
    $plan = Split-Image $bytes $null
    Write-Host ''
    Info 'DRY RUN - the controller was not touched'
    Info "hex      : $Hex"
    Info "dfu-util : $($dfuCandidates[0])"
    Info "objcopy  : $Objcopy"
    Info "work dir : $work"
    $k = 0
    foreach ($p in $plan) {
        $k++
        $s = ('0x{0:X8}' -f $p.Addr)
        if ($p.Leave) { $s = $s + ':leave' }
        Info ("piece{0}   : {1} bytes @ {2}" -f $k, $p.Data.Length, $s)
    }
    if ($plan.Count -gt 1) {
        Info ("settings : 0x{0:X8}-0x{1:X8} ({2} B) left untouched" -f $cfgStartU, ($cfgEndU - 1), $ConfigLength)
    }
    exit 0
}

# --- 1. DFU present? --------------------------------------------------------
# A build that runs is not necessarily a build that can see the device: the win32
# dfu-util starts fine under WOW64 and then lists nothing.  So the winner is the
# first candidate that actually enumerates, not the highest-ranked one.
Info 'checking DFU device'
$Dfu = $null
$list = ''
foreach ($cand in $dfuCandidates) {
    $out = Invoke-Captured $cand @('-l')
    if ($out -match 'Found DFU') { $Dfu = $cand; $list = $out; break }
    if (-not $list) { $list = $out }
}
if (-not $Dfu) {
    if ($dfuCandidates.Count -gt 1) { Info "none of the $($dfuCandidates.Count) dfu-util builds enumerated a device" }
    # dfu-util -l prints its banner even when it sees nothing; only the lines that
    # say something about the device are worth showing.
    $diag = ($list -split "`r?`n") | Where-Object { $_ -match 'Found DFU|Cannot open|LIBUSB|unable|rror' }
    if ($diag) { Write-Host ($diag -join "`n") -ForegroundColor DarkGray }
    Fail 'no DFU device. Put the FC in DFU mode first (CLI: dfu, or hold BOOT while plugging USB)'
}
if ($Dfu -ne $dfuCandidates[0]) { Info "using $Dfu (the better-ranked build did not enumerate the device)" }
Info "dfu-util: $Dfu"

# --- 2. full backup ---------------------------------------------------------
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$backup = Join-Path $work "backup_$stamp.bin"
Info "backing up $FlashSize bytes -> $backup"
Invoke-Dfu @('-a','0','-d','0483:df11','-s',("0x{0:X}:0x{1:X}" -f $baseU, $FlashSize),'-U',$backup) | Out-Null
if (-not (Test-Path $backup) -or (Get-Item $backup).Length -ne $FlashSize) { Fail 'backup failed or wrong size' }
$backupBytes = [System.IO.File]::ReadAllBytes($backup)
Info "backup OK ($((Get-Item $backup).Length) bytes)"

# --- 3. split around the settings sector ------------------------------------
$pieces = Split-Image $bytes $backupBytes

# --- 4. flash ---------------------------------------------------------------
$i = 0
foreach ($p in $pieces) {
    $i++
    $f = Join-Path $work ("piece$i.bin")
    [System.IO.File]::WriteAllBytes($f, $p.Data)
    $s = ("0x{0:X8}" -f $p.Addr)
    if ($p.Leave) { $s = $s + ':leave' }
    Info "flashing piece$i ($($p.Data.Length) bytes @ $s)"
    $out = Invoke-Dfu @('-a','0','-d','0483:df11','-s',$s,'-D',$f)
    if ($out -notmatch 'File downloaded successfully') { Write-Host $out; Fail "flash piece$i failed" }
    Info "piece$i OK"
}

# --- 5. read back and verify ------------------------------------------------
if (-not $SkipVerify) {
    $verify = Join-Path $work 'verify.bin'
    # Remove the previous read-back first: if this one fails, a stale file would
    # otherwise be compared and produce a bogus "settings sector changed" error.
    Remove-Item $verify -Force -ErrorAction SilentlyContinue
    Info 'reading the flash back for verification'
    $readOut = Invoke-Dfu @('-a','0','-d','0483:df11','-s',("0x{0:X}:0x{1:X}" -f $baseU, $FlashSize),'-U',$verify)
    if (-not (Test-Path $verify) -or (Get-Item $verify).Length -ne $FlashSize) {
        Write-Host $readOut
        Fail 'read-back failed (no fresh verify.bin)'
    }
    $v = [System.IO.File]::ReadAllBytes($verify)

    function DiffRange([byte[]]$a, [int]$ao, [byte[]]$b, [int]$bo, [int]$len) {
        $d = 0; $first = -1
        for ($k = 0; $k -lt $len; $k++) {
            if ($a[$ao + $k] -ne $b[$bo + $k]) { $d++; if ($first -lt 0) { $first = $k } }
        }
        return @($d, $first)
    }

    # settings sector: must be identical to the backup
    $b = [System.IO.File]::ReadAllBytes($backup)
    $r = DiffRange $v $cfgOff $b $cfgOff $ConfigLength
    if ($r[0] -ne 0) { Fail ("settings sector changed ({0} bytes differ, first at +0x{1:X})" -f $r[0], $r[1]) }
    Info "settings sector verified: identical to the backup (0/$($ConfigLength) bytes differ)"

    # flashed regions: must match the pieces
    $p1len = $pieces[0].Data.Length
    $r = DiffRange $v 0 $pieces[0].Data 0 $p1len
    if ($r[0] -ne 0) { Fail ("lower image differs ({0} bytes, first at +0x{1:X})" -f $r[0], $r[1]) }
    Info "lower image verified: $p1len bytes identical"
    if ($pieces.Count -gt 1) {
        $p2len = $pieces[1].Data.Length
        $r = DiffRange $v $p2Off $pieces[1].Data 0 $p2len
        if ($r[0] -ne 0) { Fail ("main image differs ({0} bytes, first at +0x{1:X})" -f $r[0], $r[1]) }
        Info "main image verified: $p2len bytes identical"
    }
}

Write-Host ''
Info "DONE. backup: $backup"
if (-not $NoLeave) {
    # The STM32 ROM bootloader has no DFU_DETACH, so `dfu-util -e` cannot reboot
    # it. A download that carries the leave flag does. piece1 was just verified to
    # be identical to what is on the chip, so re-sending it is safe - the only
    # effect is the leave request that boots the new firmware.
    Info 'leaving DFU so the new firmware boots'
    $leaveArgs = @('-a','0','-d','0483:df11','-s',("0x{0:X}:leave" -f $pieces[0].Addr),'-D',(Join-Path $work 'piece1.bin'))
    Invoke-Dfu $leaveArgs | Out-Null
    $deadline = (Get-Date).AddSeconds(30)
    $booted = $false
    while ((Get-Date) -lt $deadline) {
        $dev = Get-PnpDevice -Class Ports -ErrorAction SilentlyContinue |
               Where-Object { $_.Status -eq 'OK' -and $_.InstanceId -match 'VID_0483&PID_5740' }
        if ($dev) {
            $booted = $true
            Info ('controller booted: ' + ($dev | Select-Object -First 1).FriendlyName)
            break
        }
        Start-Sleep -Milliseconds 800
    }
    if (-not $booted) { Info 'controller did not re-enumerate yet - replug USB if it stays silent' }
}
else {
    Info 'The controller is still in DFU mode: replug USB to boot the new firmware.'
}
