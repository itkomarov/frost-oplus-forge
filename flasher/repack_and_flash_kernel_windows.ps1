#Requires -Version 5.1
<#
.SYNOPSIS
    FROST OXYGEN/REALME FORGE - Windows 1-Click Prebuilt Kernel Repacker & Flasher
    Downloads the compiled Linux 5.4.242 (KernelSU-Next + SUSFS v2.4.0) Image.gz from
    GitHub Releases, repacks your stock POCO C40 (frost) boot.img (Boot Header v3 +
    lz4_legacy ramdisk), and optionally flashes it via fastboot (NEVER fastboot boot!).
#>

param(
    [Parameter(Mandatory = $false)]
    [string]$StockBoot = "",

    [Parameter(Mandatory = $false)]
    [string]$KernelGz = "",

    [Parameter(Mandatory = $false)]
    [string]$OutBoot = "",

    [switch]$Flash,
    [ValidateSet("auto", "a", "b", "both")]
    [string]$Slot = "auto",
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir

if ([string]::IsNullOrWhiteSpace($OutBoot)) {
    $OutBoot = Join-Path $RepoRoot "out\boot_frost_ksu.img"
}
if ([string]::IsNullOrWhiteSpace($KernelGz)) {
    $KernelGz = Join-Path $RepoRoot "out\kernel\Image.gz"
}

if (-not (Test-Path -LiteralPath $KernelGz -PathType Leaf)) {
    Write-Host "[FROST-KERN] Image.gz not found locally; downloading latest release from GitHub..." -ForegroundColor Cyan
    & python (Join-Path $RepoRoot "tools\download_prebuilt_kernel.py")
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to download prebuilt Image.gz from GitHub Releases."
    }
}

if ([string]::IsNullOrWhiteSpace($StockBoot)) {
    throw "Pass -StockBoot <path\to\stock_boot.img> (extracted from V13.0.17.0.RGFRUXM)."
}
if (-not (Test-Path -LiteralPath $StockBoot -PathType Leaf)) {
    throw "Stock boot.img not found: $StockBoot"
}

Write-Host "[FROST-KERN] Repacking Boot Header v3 image on Windows..." -ForegroundColor Cyan
& python (Join-Path $RepoRoot "tools\repack_boot_local.py") --stock-boot $StockBoot --kernel-gz $KernelGz --out-boot $OutBoot
if ($LASTEXITCODE -ne 0) {
    throw "repack_boot_local.py failed."
}

Write-Host "[FROST-OK] Ready: $OutBoot" -ForegroundColor Green

if (-not $Flash) {
    Write-Host "Pass -Flash to flash directly to POCO C40 in bootloader fastboot mode." -ForegroundColor Yellow
    exit 0
}

$fb = Get-Command "fastboot.exe" -ErrorAction SilentlyContinue
if (-not $fb) { $fb = Get-Command "fastboot" -ErrorAction SilentlyContinue }
if (-not $fb) { throw "fastboot.exe not found in PATH." }

if ($DryRun) {
    Write-Host "[DRY-RUN] Would verify product==frost, unlocked==yes, is-userspace==no and flash $OutBoot (slot=$Slot)." -ForegroundColor Cyan
    exit 0
}

$prodOut = (& $fb.Source getvar product 2>&1) -join "`n"
if ($prodOut -notmatch "product:\s*frost\b") {
    throw "Connected device is NOT POCO C40 (frost)! Output: $prodOut"
}
$unlockOut = (& $fb.Source getvar unlocked 2>&1) -join "`n"
if ($unlockOut -notmatch "unlocked:\s*yes\b") {
    throw "Bootloader is locked! Unlock bootloader first."
}
$userspaceOut = (& $fb.Source getvar is-userspace 2>&1) -join "`n"
if ($userspaceOut -match "is-userspace:\s*yes\b") {
    throw "Phone is in fastbootd; reboot to bootloader first: fastboot reboot bootloader"
}

$targets = @()
if ($Slot -eq "both") {
    $targets = @("boot_a", "boot_b")
} elseif ($Slot -in @("a", "b")) {
    $targets = @("boot_$Slot")
} else {
    $slotOut = (& $fb.Source getvar current-slot 2>&1) -join "`n"
    if ($slotOut -match "current-slot:\s*_?([ab])\b") {
        $targets = @("boot_$($Matches[1])")
    } else {
        throw "Could not detect active slot from: $slotOut"
    }
}

foreach ($part in $targets) {
    Write-Host "[FROST-FLASH] Flashing $part <- $OutBoot ..." -ForegroundColor Cyan
    & $fb.Source flash $part $OutBoot
    if ($LASTEXITCODE -ne 0) { throw "fastboot flash $part failed!" }
}

Write-Host "[FROST-OK] Kernel flashed successfully! Rebooting..." -ForegroundColor Green
& $fb.Source reboot
