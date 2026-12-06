# Forwarder.  The flash implementation lives in exactly one place - the
# user-level build skill - so this documented path (AK700/README.md, AGENTS.md)
# and the skill can never drift apart again.
#
#   .\flash.ps1 -Hex ..\obj\rotorflight_4.7.0_STM32F7X2.hex
#   .\flash.ps1 -Hex ..\AK700\firmware\<build>.hex -DryRun     # tools + plan only
#
# Everything the target script accepts is passed through unchanged:
# -Hex (required), -Base, -FlashSize, -ConfigStart, -ConfigLength,
# -CustomDefaultsStart, -Dfu, -Objcopy, -Work, -SkipVerify, -NoLeave, -DryRun.
# Use -? for the full help of the real script.
#
# Why a forwarder instead of a copy: two 18 KB copies that both look authoritative
# is how the 2026-12-06 dfu-util discovery bug survived - the fixes went into the
# skill copy while this path still pointed at the old one.  The archived original
# is downloads\_archive\flash.ps1.pre-20261206.bak.
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest
)

$impl = Join-Path $env:USERPROFILE '.workbuddy\skills\rotorflight-firmware-build\scripts\flash.ps1'
if (-not (Test-Path $impl)) {
    Write-Host "ERROR: flash implementation not found: $impl" -ForegroundColor Red
    Write-Host 'Install or restore the rotorflight-firmware-build skill, then retry.' -ForegroundColor Red
    Write-Host 'The tracked mirror in fctools\ can be copied back into place.' -ForegroundColor Red
    exit 1
}

# The live copy cannot live in the checkout: on this host only a few directories
# allow local script execution, and the repo root is not one of them.  So the
# skill copy runs and fctools\ holds the tracked mirror - which means they can
# drift.  Compare on every run so drift is loud instead of silent.
#
# Compare normalised content, not raw bytes: git stores these files with eol=lf
# (see .gitattributes) while the live copy is CRLF, so a byte hash would report
# drift on every fresh checkout.
function Get-NormalizedHash([string]$path) {
    $text = [System.IO.File]::ReadAllText($path)
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($text -replace "`r`n", "`n"))
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash($bytes)) }
    finally { $sha.Dispose() }
}

$mirror = Join-Path (Split-Path $PSScriptRoot -Parent) 'fctools\flash.ps1'
if (Test-Path $mirror) {
    if ((Get-NormalizedHash $impl) -ne (Get-NormalizedHash $mirror)) {
        Write-Host 'WARNING: mirror drift - fctools\flash.ps1 is not the code that just ran.' -ForegroundColor Yellow
        Write-Host "  live  : $impl" -ForegroundColor Yellow
        Write-Host "  mirror: $mirror" -ForegroundColor Yellow
        Write-Host '  sync  : Copy-Item fctools\flash.ps1 <the live path> -Force   (or the reverse, whichever is newer)' -ForegroundColor Yellow
    }
}

if (-not $Rest -or ($Rest -contains '-?') -or ($Rest -contains '-Help')) {
    & $impl -?
    exit 0
}

# An array splat (& $impl @Rest) passes the elements as positional VALUES, so
# "-Hex <path> -DryRun" would bind "-Hex" to $Hex and "-DryRun" to $FlashSize.
# Rebuild a name/value map instead and splat that.
$ht = @{}
$i = 0
while ($i -lt $Rest.Count) {
    $a = $Rest[$i]
    if ($a -like '-*') {
        $name = $a.Substring(1)
        if (($i + 1) -lt $Rest.Count -and $Rest[$i + 1] -notlike '-*') {
            $ht[$name] = $Rest[$i + 1]
            $i += 2
        }
        else {
            $ht[$name] = $true
            $i++
        }
    }
    else { $i++ }
}

& $impl @ht
exit $LASTEXITCODE
