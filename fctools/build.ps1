# Build Rotorflight on Windows without touching the system PATH.
#
#   .\build.ps1 -Repo C:\project\rotorflight-firmware -Target STM32F7X2
#   .\build.ps1 -Repo <repo> TARGET=STM32F405 -j8      # raw make arguments also work
#   .\build.ps1 -Repo <repo> -Target STM32F7X2 -Strict # do not relax -Werror
#
# Toolchains are looked up in <repo>\downloads first (gitignored, per checkout),
# then in %USERPROFILE%\.dsh\toolchains (shared). See get-toolchain.ps1.

param(
    [string] $Repo = (Get-Location).Path,
    [string] $Target,
    [string] $Toolchain = (Join-Path $env:USERPROFILE '.dsh\toolchains'),
    [switch] $Strict,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $MakeArgs
)

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path $Repo).Path

function Find-Dir([string[]] $patterns) {
    foreach ($p in $patterns) {
        $hit = Get-Item $p -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

$armRoot = Find-Dir @(
    (Join-Path $Repo 'downloads\xpack-arm-none-eabi-gcc-*'),
    (Join-Path $Toolchain 'xpack-arm-none-eabi-gcc-*'),
    (Join-Path $Repo 'tools\gcc-arm-none-eabi-*')
)
$makeRoot = Find-Dir @(
    (Join-Path $Repo 'downloads\mingw64'),
    (Join-Path $Toolchain 'mingw64')
)

if (-not $armRoot) { throw "ARM toolchain not found. Run get-toolchain.ps1 first." }
if (-not $makeRoot) { throw "mingw64 (mingw32-make) not found. Run get-toolchain.ps1 first." }

$makeExe = Join-Path $makeRoot 'bin\mingw32-make.exe'
$gccExe = Join-Path $armRoot 'bin\arm-none-eabi-gcc.exe'
if (-not (Test-Path $makeExe)) { throw "missing $makeExe" }
if (-not (Test-Path $gccExe)) { throw "missing $gccExe" }

# git for windows supplies the POSIX shell and coreutils make relies on
$env:PATH = @(
    (Join-Path $makeRoot 'bin'),
    (Join-Path $armRoot 'bin'),
    'C:\Program Files\Git\usr\bin',
    $env:PATH
) -join ';'

$gccVersion = (& $gccExe -dumpversion).Trim()

$makeArgs = @(
    "ARM_SDK_DIR=$($armRoot -replace '\\', '/')",
    "GCC_REQUIRED_VERSION=$gccVersion"
)
if (-not $Strict) {
    # GCC 12 warns in files written for GCC 9; do not let that break the link.
    $makeArgs += 'EXTRA_FLAGS=-Wno-error'
}
if ($Target) { $makeArgs += "TARGET=$Target" }
if ($MakeArgs) { $makeArgs += $MakeArgs }

Push-Location $Repo
try {
    Write-Host "repo      : $Repo"
    Write-Host "toolchain : $armRoot (gcc $gccVersion)"
    Write-Host "make      : $makeExe"
    Write-Host ""
    & $makeExe @makeArgs
    $code = $LASTEXITCODE
    if ($code -eq 0) {
        Get-ChildItem (Join-Path $Repo 'obj') -Filter 'rotorflight_*.hex' -ErrorAction SilentlyContinue |
            ForEach-Object { Write-Host "artifact  : $($_.FullName)" }
    }
    exit $code
}
finally {
    Pop-Location
}
