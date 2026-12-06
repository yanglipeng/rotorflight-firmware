# Download the two toolchains Rotorflight needs on Windows, through a GitHub mirror.
#
#   .\get-toolchain.ps1                 # -> %USERPROFILE%\.dsh\toolchains
#   .\get-toolchain.ps1 -Dest D:\tools  # custom location
#
# Nothing is installed system-wide; the build script points PATH at these
# directories. Re-running is a no-op when both toolchains are already present.

param(
    [string] $Dest = (Join-Path $env:USERPROFILE '.dsh\toolchains')
)

$ErrorActionPreference = 'Stop'

# GitHub is only reachable through this prefix on this machine (~3.5 MB/s).
$mirror = 'https://ghfast.top/'

$arm = @{
    Name = 'xpack-arm-none-eabi-gcc-12.2.1-1.2'
    Url  = 'https://github.com/xpack-dev-tools/arm-none-eabi-gcc-xpack/releases/download/v12.2.1-1.2/xpack-arm-none-eabi-gcc-12.2.1-1.2-win32-x64.zip'
    Probe = 'bin\arm-none-eabi-gcc.exe'
}

$mingw = @{
    Name = 'mingw64'
    Url  = 'https://github.com/brechtsanders/winlibs_mingw/releases/download/14.2.0posix-19.1.1-12.0.0-ucrt-r2/winlibs-x86_64-posix-seh-gcc-14.2.0-mingw-w64ucrt-12.0.0-r2.zip'
    Probe = 'bin\mingw32-make.exe'
}

function Get-Toolchain($tc) {
    $root = Join-Path $Dest $tc.Name
    if (Test-Path (Join-Path $root $tc.Probe)) {
        Write-Host "[skip] $($tc.Name) already present"
        return $root
    }

    $zip = Join-Path $Dest "$($tc.Name).zip"
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null

    Write-Host "[get ] $($tc.Name)"
    & curl.exe -L -k --retry 2 -o $zip ($mirror + $tc.Url)
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $zip)) { throw "download failed: $($tc.Url)" }

    $staging = Join-Path $Dest "$($tc.Name).tmp"
    Remove-Item $staging -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $staging | Out-Null

    # bsdtar from System32; the Git for Windows tar does not understand drive letters.
    & "$env:SystemRoot\System32\tar.exe" -xf $zip -C $staging
    if ($LASTEXITCODE -ne 0) { throw "extract failed: $zip" }

    # zips contain either the payload at the root or a single wrapper directory
    $inner = Get-ChildItem $staging
    if ($inner.Count -eq 1 -and $inner[0].PSIsContainer -and -not (Test-Path (Join-Path $staging $tc.Probe))) {
        Move-Item $inner[0].FullName $root
    }
    else {
        Move-Item $staging $root
    }
    Remove-Item $staging -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $zip -Force -ErrorAction SilentlyContinue

    if (-not (Test-Path (Join-Path $root $tc.Probe))) { throw "unexpected archive layout: $($tc.Name)" }
    Write-Host "[ok  ] $root"
    return $root
}

$armRoot = Get-Toolchain $arm
$mingwRoot = Get-Toolchain $mingw

Write-Host ""
Write-Host "Add this to the repository's make/local.mk:"
Write-Host "  ARM_SDK_DIR          := $armRoot"
Write-Host "  GCC_REQUIRED_VERSION := 12.2.1"
Write-Host "  EXTRA_FLAGS          += -Wno-error"
