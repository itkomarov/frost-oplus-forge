#Requires -Version 5.1
<#
.SYNOPSIS
    FROST OXYGEN/REALME FORGE - Safe Windows Fastboot / Fastbootd Flasher
    Target Hardware : Xiaomi POCO C40 (frost / JLQ JR510, 4GB/64GB, A/B VAB)
    Required Base   : Stock MIUI 13 V13.0.17.0.RGFRUXM (Android 11 / VNDK 30 vendor)

.DESCRIPTION
    Bulletproof Windows flashing orchestrator engineered for JLQ JR510 quirks:
      1. NEVER invokes bootloader memory-boot (unsupported by JR510 bootloader).
      2. Verifies product == frost, unlocked == yes, is-userspace == no in bootloader.
      3. Flashes vbmeta_<slot> and boot_<slot>, then transitions into userspace fastbootd.
      4. Verifies is-userspace == yes and snapshot-update-status == none (VAB safety).
      5. Frees product_<slot>, system_ext_<slot>, vendor_dlkm_<slot> in dynamic super
         while preserving stock vendor_a / vendor_b 100% untouched.
      6. Ensures logical system_<slot> exists, flashes with -S 4M sparse chunks, and
         automatically recovers/retries if JLQ DWC2 USB drops a bulk transfer.
      7. Formats userdata & metadata (--clean) ONLY AFTER system_<slot> succeeds 100%.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition

function Write-FrostInfo([string]$Message) {
    Write-Host "[FROST-FLASH] " -ForegroundColor Cyan -NoNewline
    Write-Host $Message
}

function Write-FrostOk([string]$Message) {
    Write-Host "[FROST-OK]    " -ForegroundColor Green -NoNewline
    Write-Host $Message
}

function Write-FrostWarn([string]$Message) {
    Write-Host "[FROST-WARN]  " -ForegroundColor Yellow -NoNewline
    Write-Host $Message
}

function Stop-FrostWithError([string]$Message) {
    Write-Host "[FROST-ERR]   " -ForegroundColor Red -NoNewline
    Write-Host $Message
    exit 1
}

function Show-FrostUsage {
    @"
FROST OXYGEN/REALME FORGE - POCO C40 (frost / JLQ JR510) Windows Flasher

Usage:
  .\flash_windows.ps1 [--clean | --keep-data] [options]

Install Mode (interactive menu if omitted):
  --clean, -Clean            Clean install: --disable-verity --disable-verification on
                             vbmeta_<slot>, and erase userdata + metadata AFTER system
                             flash succeeds 100% (RECOMMENDED when coming from MIUI).
  --keep-data, -KeepData     Update / dirty flash: preserve userdata & metadata.

Options:
  --slot <auto|a|b>          Target A/B slot (default: auto = active bootloader slot)
  --images-dir <dir>         Directory containing system.img, boot.img, vbmeta.img
  --fastboot <path>          Explicit path to fastboot.exe (Android Platform-Tools r33+)
  --serial, -s <id>          Target specific USB device serial
  --retries <N>              Max attempts for -S 4M system_<slot> transfer (default: 4)
  --skip-sha256              Skip pre-flight SHA256SUMS.txt verification
  --no-reboot                Stay in fastbootd after flashing completes
  --dry-run                  Validate local images & print planned commands without flashing
  --yes, -y                  Skip interactive confirmation prompt
  --help, -h                 Show this help message
"@ | Write-Host
}

# ------------------------------------------------------------------------------
# CLI Parser (supports both GNU --keep-data/--clean and PowerShell -KeepData/-Clean)
# ------------------------------------------------------------------------------
$InstallMode  = ""
$SlotChoice   = "auto"
$ImagesDir    = ""
$FastbootBin  = if ($env:FASTBOOT) { $env:FASTBOOT } else { "" }
$DeviceSerial = if ($env:ANDROID_SERIAL) { $env:ANDROID_SERIAL } else { "" }
$MaxRetries   = 4
$SkipSha256   = $false
$NoReboot     = $false
$DryRun       = $false
$AssumeYes    = $false

$idx = 0
while ($idx -lt $args.Count) {
    $arg = [string]$args[$idx]
    switch -Regex ($arg) {
        '^(--clean|-Clean)$' {
            if ($InstallMode -eq "keep-data") { Stop-FrostWithError "Cannot combine --clean and --keep-data." }
            $InstallMode = "clean"
            $idx++
        }
        '^(--keep-data|--dirty|-KeepData|-Dirty)$' {
            if ($InstallMode -eq "clean") { Stop-FrostWithError "Cannot combine --clean and --keep-data." }
            $InstallMode = "keep-data"
            $idx++
        }
        '^(--slot|-Slot)$' {
            if ($idx + 1 -ge $args.Count) { Stop-FrostWithError "Missing value for $arg (expected auto, a, or b)." }
            $SlotChoice = ([string]$args[$idx + 1]).ToLowerInvariant()
            $idx += 2
        }
        '^--slot=(.+)$' {
            $SlotChoice = $Matches[1].ToLowerInvariant()
            $idx++
        }
        '^(--images-dir|-ImagesDir)$' {
            if ($idx + 1 -ge $args.Count) { Stop-FrostWithError "Missing value for $arg." }
            $ImagesDir = [string]$args[$idx + 1]
            $idx += 2
        }
        '^--images-dir=(.+)$' {
            $ImagesDir = $Matches[1]
            $idx++
        }
        '^(--fastboot|-FastbootPath|-Fastboot)$' {
            if ($idx + 1 -ge $args.Count) { Stop-FrostWithError "Missing value for $arg." }
            $FastbootBin = [string]$args[$idx + 1]
            $idx += 2
        }
        '^--fastboot=(.+)$' {
            $FastbootBin = $Matches[1]
            $idx++
        }
        '^(--serial|-s|-Serial)$' {
            if ($idx + 1 -ge $args.Count) { Stop-FrostWithError "Missing value for $arg." }
            $DeviceSerial = [string]$args[$idx + 1]
            $idx += 2
        }
        '^(--retries|-Retries)$' {
            if ($idx + 1 -ge $args.Count) { Stop-FrostWithError "Missing value for $arg." }
            $parsedRetries = 0
            if (-not [int]::TryParse([string]$args[$idx + 1], [ref]$parsedRetries) -or $parsedRetries -lt 1) {
                Stop-FrostWithError "--retries must be a positive integer."
            }
            $MaxRetries = $parsedRetries
            $idx += 2
        }
        '^(--skip-sha256|-SkipSha256)$' {
            $SkipSha256 = $true
            $idx++
        }
        '^(--no-reboot|-NoReboot)$' {
            $NoReboot = $true
            $idx++
        }
        '^(--dry-run|-DryRun)$' {
            $DryRun = $true
            $idx++
        }
        '^(--yes|-y|-Yes)$' {
            $AssumeYes = $true
            $idx++
        }
        '^(--help|-h|-\?|/h|/\?|-Help)$' {
            Show-FrostUsage
            exit 0
        }
        default {
            Stop-FrostWithError "Unknown argument '$arg'. Run .\flash_windows.ps1 --help for usage."
        }
    }
}

if ($SlotChoice -eq "_a") { $SlotChoice = "a" }
if ($SlotChoice -eq "_b") { $SlotChoice = "b" }
if ($SlotChoice -notin @("auto", "a", "b")) {
    Stop-FrostWithError "Invalid --slot '$SlotChoice'. Expected 'auto', 'a', or 'b'."
}

function Resolve-FastbootBinary {
    if (-not [string]::IsNullOrWhiteSpace($script:FastbootBin)) {
        if (-not (Test-Path -LiteralPath $script:FastbootBin -PathType Leaf)) {
            Stop-FrostWithError "Specified fastboot binary not found: $($script:FastbootBin)"
        }
        $script:FastbootBin = (Resolve-Path -LiteralPath $script:FastbootBin).Path
        return
    }

    $candidates = @(
        (Join-Path $ScriptDir "platform-tools\fastboot.exe"),
        (Join-Path $ScriptDir "bin\fastboot.exe"),
        (Join-Path $ScriptDir "fastboot.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c -PathType Leaf) {
            $script:FastbootBin = (Resolve-Path -LiteralPath $c).Path
            return
        }
    }

    $cmd = Get-Command "fastboot.exe" -ErrorAction SilentlyContinue
    if (-not $cmd) {
        $cmd = Get-Command "fastboot" -ErrorAction SilentlyContinue
    }
    if ($cmd) {
        $script:FastbootBin = $cmd.Source
        return
    }

    Stop-FrostWithError "fastboot.exe not found! Extract Google Android SDK Platform-Tools (r33+) into .\platform-tools\ or add it to PATH."
}

function Resolve-ImagesDirectory {
    if (-not [string]::IsNullOrWhiteSpace($script:ImagesDir)) {
        if (-not (Test-Path -LiteralPath $script:ImagesDir -PathType Container)) {
            Stop-FrostWithError "Images directory not found: $($script:ImagesDir)"
        }
        $script:ImagesDir = (Resolve-Path -LiteralPath $script:ImagesDir).Path
        return
    }

    $localSys = Join-Path $ScriptDir "system.img"
    $localBoot = Join-Path $ScriptDir "boot.img"
    $parentOut = Join-Path (Split-Path -Parent $ScriptDir) "out"
    if ((Test-Path -LiteralPath $localSys) -and (Test-Path -LiteralPath $localBoot)) {
        $script:ImagesDir = $ScriptDir
    } elseif ((Test-Path -LiteralPath (Join-Path $parentOut "system.img")) -and (Test-Path -LiteralPath (Join-Path $parentOut "boot.img"))) {
        $script:ImagesDir = (Resolve-Path -LiteralPath $parentOut).Path
    } else {
        $script:ImagesDir = $ScriptDir
    }
}

function Invoke-FastbootCapture([string[]]$FbArgs) {
    $fullArgs = New-Object System.Collections.Generic.List[string]
    if (-not [string]::IsNullOrWhiteSpace($script:DeviceSerial)) {
        $fullArgs.Add("-s")
        $fullArgs.Add($script:DeviceSerial)
    }
    foreach ($a in $FbArgs) { $fullArgs.Add($a) }

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $script:FastbootBin
    $quoted = $fullArgs | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }
    $psi.Arguments = ($quoted -join " ")
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true

    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    $stdout = $proc.StandardOutput.ReadToEnd()
    $stderr = $proc.StandardError.ReadToEnd()
    $proc.WaitForExit()

    return [PSCustomObject]@{
        ExitCode = $proc.ExitCode
        Combined = ($stdout + "`n" + $stderr)
    }
}

function Invoke-FastbootStreaming([string[]]$FbArgs, [switch]$AllowFailure) {
    $fullArgs = @()
    if (-not [string]::IsNullOrWhiteSpace($script:DeviceSerial)) {
        $fullArgs += @("-s", $script:DeviceSerial)
    }
    $fullArgs += $FbArgs

    if ($script:DryRun) {
        Write-FrostInfo ("[DRY-RUN] " + $script:FastbootBin + " " + ($fullArgs -join " "))
        return 0
    }

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $script:FastbootBin @fullArgs
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }

    if (($code -ne 0) -and (-not $AllowFailure)) {
        Stop-FrostWithError ("fastboot command failed with exit code " + $code + ": fastboot " + ($fullArgs -join " "))
    }
    return $code
}

function Get-FastbootVar([string]$VarName) {
    $res = Invoke-FastbootCapture -FbArgs @("getvar", $VarName)
    if ($res.ExitCode -ne 0) {
        return ""
    }
    $escaped = [Regex]::Escape($VarName)
    foreach ($rawLine in ($res.Combined -split "`r?`n")) {
        $line = $rawLine.Trim()
        if ($line -match "^(?:\(bootloader\)\s*)?${escaped}:\s*(.*)$") {
            return $Matches[1].Trim()
        }
    }
    return ""
}

function Test-FastbootVersion {
    $res = Invoke-FastbootCapture -FbArgs @("--version")
    $firstLine = (($res.Combined -split "`r?`n") | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -First 1)
    Write-FrostInfo "Using fastboot: $($script:FastbootBin) ($firstLine)"
    if ($firstLine -match 'version\s+(\d+)\.') {
        $major = [int]$Matches[1]
        if ($major -lt 30) {
            Stop-FrostWithError "fastboot version $major.x is too old for Virtual A/B fastbootd! Download latest Google Platform-Tools (r33+)."
        }
    }
}

function Read-MagicBytes([string]$FilePath, [int]$Count) {
    $fs = [System.IO.File]::OpenRead($FilePath)
    try {
        $buf = New-Object byte[] $Count
        $read = $fs.Read($buf, 0, $Count)
        if ($read -lt $Count) { return "" }
        return [System.Text.Encoding]::ASCII.GetString($buf)
    } finally {
        $fs.Dispose()
    }
}

function Test-PayloadImages([string]$VbmetaPath, [string]$BootPath, [string]$SystemPath) {
    foreach ($p in @($VbmetaPath, $BootPath, $SystemPath)) {
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
            Stop-FrostWithError "Missing required image: $p"
        }
    }

    $vbMagic = Read-MagicBytes -FilePath $VbmetaPath -Count 4
    if ($vbMagic -ne "AVB0") {
        Stop-FrostWithError "Invalid vbmeta.img header (expected 'AVB0', got '$vbMagic'): $VbmetaPath"
    }

    $bootMagic = Read-MagicBytes -FilePath $BootPath -Count 8
    if ($bootMagic -ne "ANDROID!") {
        Stop-FrostWithError "Invalid boot.img header (expected 'ANDROID!', got '$bootMagic'): $BootPath"
    }

    $sysLen = (Get-Item -LiteralPath $SystemPath).Length
    if ($sysLen -lt 67108864) {
        Stop-FrostWithError "system.img looks truncated ($sysLen bytes < 64 MiB): $SystemPath"
    }
    Write-FrostOk "Validated image headers: vbmeta.img (AVB0), boot.img (ANDROID!), system.img ($sysLen bytes)"

    $sumsPath = Join-Path $script:ImagesDir "SHA256SUMS.txt"
    if ((-not $script:SkipSha256) -and (Test-Path -LiteralPath $sumsPath -PathType Leaf)) {
        Write-FrostInfo "Verifying payload integrity against SHA256SUMS.txt..."
        $expectedMap = @{}
        foreach ($line in (Get-Content -LiteralPath $sumsPath -Encoding UTF8)) {
            $trimmed = $line.Trim()
            if ($trimmed -match '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
                $expectedMap[$Matches[2].Trim()] = $Matches[1].ToLowerInvariant()
            }
        }
        foreach ($name in @("vbmeta.img", "boot.img", "system.img")) {
            if ($expectedMap.ContainsKey($name)) {
                $fullPath = Join-Path $script:ImagesDir $name
                $actual = (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256).Hash.ToLowerInvariant()
                if ($actual -ne $expectedMap[$name]) {
                    Stop-FrostWithError "SHA-256 mismatch on $name! Expected $($expectedMap[$name]), got $actual. Re-extract or re-download the release ZIP."
                }
                Write-FrostOk ("SHA-256 verified: {0} ({1}...)" -f $name, $actual.Substring(0, 12))
            }
        }
    }
}

function Select-InstallModeInteractive {
    if (-not [string]::IsNullOrWhiteSpace($script:InstallMode)) {
        return
    }
    if (-not [Environment]::UserInteractive) {
        Stop-FrostWithError "Non-interactive session: specify --clean or --keep-data explicitly."
    }

    Write-Host ""
    Write-Host "======================================================================" -ForegroundColor White
    Write-Host "  FROST OXYGEN/REALME FORGE - POCO C40 (frost / JLQ JR510) Flasher" -ForegroundColor White
    Write-Host "======================================================================" -ForegroundColor White
    Write-Host "  Prerequisite: Stock MIUI 13 V13.0.17.0.RGFRUXM vendor on device."
    Write-Host ""
    Write-Host "  Select installation mode:"
    Write-Host "    [1] Clean Install (--clean)     : Wipe userdata + metadata AFTER system succeeds (RECOMMENDED)"
    Write-Host "    [2] Keep Data     (--keep-data) : Dirty update preserving existing userdata"
    Write-Host "    [Q] Quit"
    Write-Host ""
    $choice = Read-Host "Enter choice [1/2/Q]"
    switch ($choice.Trim().ToUpperInvariant()) {
        "1" { $script:InstallMode = "clean" }
        "2" { $script:InstallMode = "keep-data" }
        "Q" { Write-FrostInfo "Cancelled by user."; exit 0 }
        default { Stop-FrostWithError "Invalid selection '$choice'." }
    }
}

function Wait-DeviceUserspaceMode([string]$ExpectedUserspace, [int]$TimeoutSeconds) {
    $elapsed = 0
    while ($elapsed -lt $TimeoutSeconds) {
        $val = Get-FastbootVar -VarName "is-userspace"
        if ($val -eq $ExpectedUserspace) {
            return $true
        }
        Start-Sleep -Seconds 2
        $elapsed += 2
    }
    return $false
}

function ConvertTo-NormalizedSlot([string]$RawSlot) {
    $clean = $RawSlot.Trim().TrimStart('_').ToLowerInvariant()
    if ($clean -in @("a", "b")) {
        return $clean
    }
    return ""
}

Resolve-ImagesDirectory
$VbmetaImg = Join-Path $ImagesDir "vbmeta.img"
$BootImg   = Join-Path $ImagesDir "boot.img"
$SystemImg = Join-Path $ImagesDir "system.img"

Test-PayloadImages -VbmetaPath $VbmetaImg -BootPath $BootImg -SystemPath $SystemImg
Select-InstallModeInteractive

if ($DryRun -and [string]::IsNullOrWhiteSpace($FastbootBin) -and (-not (Get-Command "fastboot" -ErrorAction SilentlyContinue))) {
    $FastbootBin = "fastboot.exe"
    Write-FrostWarn "Dry-run mode without local fastboot.exe; simulating target slot 'a'."
} else {
    Resolve-FastbootBinary
    Test-FastbootVersion
}

if ($DryRun) {
    $TargetSlot = if ($SlotChoice -eq "auto") { "a" } else { $SlotChoice }
    Write-FrostInfo "[DRY-RUN] Mode=$InstallMode | Slot=$TargetSlot | Images=$ImagesDir"
    if ($InstallMode -eq "clean") {
        [void](Invoke-FastbootStreaming -FbArgs @("--disable-verity", "--disable-verification", "flash", "vbmeta_$TargetSlot", $VbmetaImg))
    } else {
        [void](Invoke-FastbootStreaming -FbArgs @("flash", "vbmeta_$TargetSlot", $VbmetaImg))
    }
    [void](Invoke-FastbootStreaming -FbArgs @("flash", "boot_$TargetSlot", $BootImg))
    [void](Invoke-FastbootStreaming -FbArgs @("reboot", "fastboot"))
    [void](Invoke-FastbootStreaming -FbArgs @("delete-logical-partition", "product_$TargetSlot"))
    [void](Invoke-FastbootStreaming -FbArgs @("delete-logical-partition", "system_ext_$TargetSlot"))
    [void](Invoke-FastbootStreaming -FbArgs @("delete-logical-partition", "vendor_dlkm_$TargetSlot"))
    [void](Invoke-FastbootStreaming -FbArgs @("resize-logical-partition", "system_$TargetSlot", "0"))
    [void](Invoke-FastbootStreaming -FbArgs @("-S", "4M", "flash", "system_$TargetSlot", $SystemImg))
    if ($InstallMode -eq "clean") {
        [void](Invoke-FastbootStreaming -FbArgs @("erase", "userdata"))
        [void](Invoke-FastbootStreaming -FbArgs @("erase", "metadata"))
    }
    [void](Invoke-FastbootStreaming -FbArgs @("set_active", $TargetSlot))
    if (-not $NoReboot) {
        [void](Invoke-FastbootStreaming -FbArgs @("reboot"))
    }
    Write-FrostOk "[DRY-RUN] Planned sequence verified successfully."
    exit 0
}

# ------------------------------------------------------------------------------
# STAGE 1: Bootloader Fastboot Hardware & Security Verification
# ------------------------------------------------------------------------------
Write-FrostInfo "Waiting for POCO C40 (frost) in Bootloader Fastboot (hold Vol- + Power)..."
if (-not (Wait-DeviceUserspaceMode -ExpectedUserspace "no" -TimeoutSeconds 20)) {
    $curUs = Get-FastbootVar -VarName "is-userspace"
    if ($curUs -eq "yes") {
        Stop-FrostWithError "Device is currently in userspace fastbootd (is-userspace == yes). Reboot into Bootloader Fastboot first via: fastboot reboot bootloader"
    }
    Stop-FrostWithError "No fastboot device found! Check USB 2.0 port and install Google Android Bootloader Interface driver (Device Manager / Zadig WinUSB)."
}

$ProductVal   = Get-FastbootVar -VarName "product"
$UnlockedVal  = Get-FastbootVar -VarName "unlocked"
$UserspaceVal = Get-FastbootVar -VarName "is-userspace"
$RawSlot      = Get-FastbootVar -VarName "current-slot"

if ($ProductVal -ne "frost") {
    Stop-FrostWithError "Device mismatch: expected product == 'frost' (POCO C40), got '$ProductVal'! Aborting."
}
if ($UnlockedVal -ne "yes") {
    Stop-FrostWithError "Bootloader is LOCKED (unlocked == '$UnlockedVal')! Unlock via Mi Unlock before flashing."
}
if ($UserspaceVal -ne "no") {
    Stop-FrostWithError "Expected bootloader fastboot (is-userspace == no), got '$UserspaceVal'."
}

$DetectedSlot = ConvertTo-NormalizedSlot -RawSlot $RawSlot
if ($SlotChoice -eq "auto") {
    if ([string]::IsNullOrWhiteSpace($DetectedSlot)) {
        Stop-FrostWithError "Could not detect current-slot from bootloader ('$RawSlot'). Re-run with --slot a or --slot b."
    }
    $TargetSlot = $DetectedSlot
} else {
    $TargetSlot = $SlotChoice
}

Write-FrostOk "Bootloader verified: product=$ProductVal, unlocked=$UnlockedVal, is-userspace=$UserspaceVal, current-slot=$DetectedSlot -> target=$TargetSlot"

if (-not $AssumeYes) {
    Write-Host ""
    Write-Host "Target Summary:" -ForegroundColor White
    Write-Host "  Device / SoC  : POCO C40 (frost / JLQ JR510)"
    Write-Host "  Target Slot   : $TargetSlot (stock vendor_$TargetSlot kept untouched)"
    Write-Host "  Install Mode  : $InstallMode"
    Write-Host "  Images Path   : $ImagesDir"
    Write-Host ""
    $confirm = Read-Host "Type YES to begin flashing"
    if ($confirm -cne "YES") {
        Stop-FrostWithError "Aborted by user (expected exact 'YES')."
    }
}

# ------------------------------------------------------------------------------
# STAGE 2: Flash vbmeta_<slot> & boot_<slot>, then Enter Userspace fastbootd
# Note: JR510 bootloader lacks memory-boot support; always flash boot_<slot>
# directly and transition via 'fastboot reboot fastboot'.
# ------------------------------------------------------------------------------
Write-FrostInfo "Flashing AVB 2.0 disabled-verity vbmeta_$TargetSlot..."
if ($InstallMode -eq "clean") {
    [void](Invoke-FastbootStreaming -FbArgs @("--disable-verity", "--disable-verification", "flash", "vbmeta_$TargetSlot", $VbmetaImg))
} else {
    [void](Invoke-FastbootStreaming -FbArgs @("flash", "vbmeta_$TargetSlot", $VbmetaImg))
}

Write-FrostInfo "Flashing Linux 5.4.242 + KernelSU-Next + SUSFS boot_$TargetSlot..."
[void](Invoke-FastbootStreaming -FbArgs @("flash", "boot_$TargetSlot", $BootImg))

Write-FrostInfo "Rebooting from bootloader into userspace fastbootd..."
[void](Invoke-FastbootStreaming -FbArgs @("reboot", "fastboot"))

Write-FrostInfo "Waiting up to 60s for Windows fastbootd USB composite driver enumeration..."
if (-not (Wait-DeviceUserspaceMode -ExpectedUserspace "yes" -TimeoutSeconds 60)) {
    Stop-FrostWithError "Timed out waiting for userspace fastbootd (is-userspace == yes). If Device Manager shows an yellow exclamation on 'Android', bind 'Android Bootloader Interface' / WinUSB driver and re-run (userdata was NOT touched)."
}

# ------------------------------------------------------------------------------
# STAGE 3: Userspace fastbootd & Virtual A/B Snapshot Merge Verification
# ------------------------------------------------------------------------------
$FbUserspace = Get-FastbootVar -VarName "is-userspace"
if ($FbUserspace -ne "yes") {
    Stop-FrostWithError "Device did not reach userspace fastbootd (is-userspace='$FbUserspace'). Aborting safely."
}

$SnapshotStatus = Get-FastbootVar -VarName "snapshot-update-status"
if ($SnapshotStatus -ne "none") {
    Stop-FrostWithError "UNSAFE VIRTUAL A/B STATE: snapshot-update-status is '$SnapshotStatus' (must be 'none')! Boot your existing OS once to finish pending OTA merge or restore stock via MiFlash before modifying super."
}
Write-FrostOk "Userspace fastbootd verified: is-userspace=$FbUserspace, snapshot-update-status=$SnapshotStatus"

# ------------------------------------------------------------------------------
# STAGE 4: Free Dynamic Super Space & Flash Flattened SAS system_<slot> (-S 4M)
# ------------------------------------------------------------------------------
Write-FrostInfo "Reclaiming dynamic super space in slot '$TargetSlot' (preserving vendor_$TargetSlot untouched)..."
foreach ($obsoletePart in @("product_$TargetSlot", "system_ext_$TargetSlot", "vendor_dlkm_$TargetSlot")) {
    $isLogical = Get-FastbootVar -VarName "is-logical:$obsoletePart"
    if ($isLogical -eq "yes") {
        Write-FrostInfo "Deleting logical partition $obsoletePart..."
        $delCode = Invoke-FastbootStreaming -FbArgs @("delete-logical-partition", $obsoletePart) -AllowFailure
        if ($delCode -ne 0) {
            Write-FrostWarn "Ignored non-fatal return ($delCode) deleting $obsoletePart"
        }
    } else {
        Write-FrostInfo "Logical partition $obsoletePart already absent; skipping."
    }
}

function Initialize-SystemLogicalPartition([string]$Slot) {
    $sysPart = "system_$Slot"
    $sysLogical = Get-FastbootVar -VarName "is-logical:$sysPart"
    if ($sysLogical -ne "yes") {
        Write-FrostInfo "Logical partition $sysPart is missing; creating in dynamic super..."
        [void](Invoke-FastbootStreaming -FbArgs @("create-logical-partition", $sysPart, "4096"))
    } else {
        Write-FrostInfo "Resetting $sysPart logical extent size to 0 before sparse resize..."
        $resCode = Invoke-FastbootStreaming -FbArgs @("resize-logical-partition", $sysPart, "0") -AllowFailure
        if ($resCode -ne 0) {
            Write-FrostWarn "resize-logical-partition $sysPart 0 returned $resCode; trying create-logical-partition fallback..."
            [void](Invoke-FastbootStreaming -FbArgs @("create-logical-partition", $sysPart, "4096") -AllowFailure)
        }
    }
}

Initialize-SystemLogicalPartition -Slot $TargetSlot

$SystemFlashed = $false
for ($attempt = 1; $attempt -le $MaxRetries; $attempt++) {
    Write-FrostInfo "Flashing system_$TargetSlot with 4M sparse chunks (attempt $attempt/$MaxRetries)..."
    $flashCode = Invoke-FastbootStreaming -FbArgs @("-S", "4M", "flash", "system_$TargetSlot", $SystemImg) -AllowFailure
    if ($flashCode -eq 0) {
        $SystemFlashed = $true
        Write-FrostOk "system_$TargetSlot flashed 100% cleanly on attempt $attempt!"
        break
    }

    Write-FrostWarn "JLQ JR510 DWC2 USB transfer dropped during attempt $attempt/$MaxRetries (exit code $flashCode)."
    if ($attempt -lt $MaxRetries) {
        Write-FrostInfo "Waiting 5s for fastbootd USB re-enumeration before retrying..."
        Start-Sleep -Seconds 5
        if (-not (Wait-DeviceUserspaceMode -ExpectedUserspace "yes" -TimeoutSeconds 45)) {
            Stop-FrostWithError "Device disconnected and did not return to fastbootd. Plug into a rear motherboard USB 2.0 port and re-run (userdata was NOT erased)."
        }
        Initialize-SystemLogicalPartition -Slot $TargetSlot
    }
}

if (-not $SystemFlashed) {
    Stop-FrostWithError "Failed to flash system_$TargetSlot after $MaxRetries attempts! Aborting BEFORE touching userdata/metadata. Use a rear USB 2.0 port / USB 2.0 hub or consult unbrick_restore_stock.md."
}

# ------------------------------------------------------------------------------
# STAGE 5: Post-System Commit (Optional Wipe, Set Active Slot, Reboot)
# ------------------------------------------------------------------------------
if ($InstallMode -eq "clean") {
    Write-FrostInfo "system_$TargetSlot succeeded 100% - erasing userdata & metadata for clean first boot..."
    [void](Invoke-FastbootStreaming -FbArgs @("erase", "userdata"))
    $metaType = Get-FastbootVar -VarName "partition-type:metadata"
    if (-not [string]::IsNullOrWhiteSpace($metaType)) {
        [void](Invoke-FastbootStreaming -FbArgs @("erase", "metadata"))
    } else {
        $metaCode = Invoke-FastbootStreaming -FbArgs @("erase", "metadata") -AllowFailure
        if ($metaCode -ne 0) {
            Write-FrostWarn "metadata erase returned $metaCode (continuing)."
        }
    }
} else {
    Write-FrostInfo "Keep-data mode selected - skipping userdata/metadata erase."
}

Write-FrostInfo "Setting active boot slot to '$TargetSlot'..."
$slotCode = Invoke-FastbootStreaming -FbArgs @("set_active", $TargetSlot) -AllowFailure
if ($slotCode -ne 0) {
    [void](Invoke-FastbootStreaming -FbArgs @("--set-active=$TargetSlot"))
}

if (-not $NoReboot) {
    Write-FrostInfo "Rebooting POCO C40 into Frost Oxygen/Realme OS (first boot takes ~3-5 minutes)..."
    [void](Invoke-FastbootStreaming -FbArgs @("reboot"))
} else {
    Write-FrostInfo "--no-reboot specified; leaving device in fastbootd."
}

Write-FrostOk "FLASHING COMPLETE! After boot, install KernelSU-Next Manager v3.4.2 to open Frost Control Center WebUI."
