#Requires -Version 5.1
<#
.SYNOPSIS
    FROST OXYGEN/REALME FORGE - Critical Partition & IMEI Backup Tool (Windows PowerShell)
    Target Hardware : Xiaomi POCO C40 (frost / JLQ JR510)
    Supported Modes : TWRP / OrangeFox Recovery ADB  OR  Rooted Android ADB (KernelSU-Next / Magisk)
#>
[CmdletBinding()]
param(
    [string]$OutDir = "",
    [string]$Serial = "",
    [switch]$SkipBoot,
    [switch]$Force,
    [switch]$Help
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Write-FrostInfo([string]$Msg) { Write-Host "[FROST-BACKUP] $Msg" -ForegroundColor Cyan }
function Write-FrostOk([string]$Msg)   { Write-Host "[FROST-OK]     $Msg" -ForegroundColor Green }
function Write-FrostWarn([string]$Msg) { Write-Host "[FROST-WARN]   $Msg" -ForegroundColor Yellow }
function Write-FrostErr([string]$Msg)  { Write-Host "[FROST-ERR]    $Msg" -ForegroundColor Red }

if ($Help) {
    @"
FROST OXYGEN/REALME FORGE - Critical Partition / IMEI / Persist / Boot Backup (POCO C40 / frost)

Usage:
  .\ota_recovery\backup_frost_partitions.ps1 [-OutDir <path>] [-Serial <id>] [-SkipBoot] [-Force]

Options:
  -OutDir <path>   Destination backup directory (default: .\backups\frost_<serial>_<timestamp>)
  -Serial <id>     Specific ADB device serial when multiple devices are connected
  -SkipBoot        Back up only device-unique EFS/IMEI/persist/NVRAM + super layout (skip boot/vendor_boot/dtbo/vbmeta)
  -Force           Proceed even if custom recovery codename property differs from frost
  -Help            Show this help message
"@ | Write-Host
    exit 0
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir

if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
    Write-FrostErr "ADB executable ('adb') not found in PATH. Install Android SDK Platform Tools first."
    exit 1
}

$AdbBaseArgs = @()
if (-not [string]::IsNullOrWhiteSpace($Serial)) {
    $AdbBaseArgs += @("-s", $Serial)
}

function Invoke-AdbRaw([string[]]$CmdArgs) {
    $allArgs = @($AdbBaseArgs + $CmdArgs)
    $out = & adb @allArgs 2>&1
    return @{
        ExitCode = $LASTEXITCODE
        Output   = (($out | Out-String) -replace "`r", "").Trim()
    }
}

Write-FrostInfo "Checking ADB connection state..."
$stateRes = Invoke-AdbRaw @("get-state")
$adbState = $stateRes.Output.Trim()

if ($adbState -eq "sideload") {
    Write-FrostErr "Device is in ADB Sideload mode. Exit to main TWRP/OrangeFox screen so block devices can be read."
    exit 1
}
if ($adbState -ne "recovery" -and $adbState -ne "device") {
    Write-FrostErr "No authorized ADB device detected (state: '$adbState'). Connect in TWRP/OrangeFox or rooted Android."
    exit 1
}
Write-FrostOk "Connected ADB device state: $adbState"

$serialRes = Invoke-AdbRaw @("get-serialno")
$detectedSerial = if ($serialRes.Output) { $serialRes.Output } else { "unknown" }
$safeSerial = ($detectedSerial -replace '[^A-Za-z0-9_.-]', '_')

# Detect direct root (TWRP / adb root) vs KernelSU-Next / Magisk su
$uidRes = Invoke-AdbRaw @("shell", "id -u")
$rootMode = ""
$remoteTmp = ""

if ($uidRes.Output -eq "0") {
    $rootMode = "direct"
    $remoteTmp = if ($adbState -eq "recovery") { "/tmp/frost_backup_stage" } else { "/data/local/tmp/frost_backup_stage" }
} else {
    $suRes = Invoke-AdbRaw @("shell", "su -c 'id -u'")
    if ($suRes.Output -eq "0") {
        $rootMode = "su"
        $remoteTmp = "/data/local/tmp/frost_backup_stage"
    } else {
        Write-FrostErr "No root shell available over ADB (uid='$($uidRes.Output)'). Boot TWRP/OrangeFox OR grant Shell root in KernelSU-Next."
        exit 1
    }
}
Write-FrostOk "Device privilege mode: $rootMode (staging: $remoteTmp)"

$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path $RepoRoot "backups\frost_${safeSerial}_${timestamp}"
}

$partOutDir = Join-Path $OutDir "partitions"
$metaOutDir = Join-Path $OutDir "meta"
New-Item -ItemType Directory -Force -Path $partOutDir | Out-Null
New-Item -ItemType Directory -Force -Path $metaOutDir | Out-Null

# Write strict-LF POSIX helper script pushed to device
$agentScriptLf = @'
#!/system/bin/sh
set -eu

OP="${1:-}"
shift || true

find_by_name_dir() {
    for d in \
        /dev/block/by-name \
        /dev/block/bootdevice/by-name \
        /dev/block/platform/soc/by-name \
        /dev/block/platform/*/by-name \
        /dev/block/platform/*/*/by-name
    do
        if [ -d "$d" ]; then
            echo "$d"
            return 0
        fi
    done
    return 1
}

resolve_part() {
    p="$1"
    for d in \
        /dev/block/by-name \
        /dev/block/bootdevice/by-name \
        /dev/block/platform/soc/by-name \
        /dev/block/platform/*/by-name \
        /dev/block/platform/*/*/by-name
    do
        if [ -e "$d/$p" ]; then
            readlink -f "$d/$p" 2>/dev/null || echo "$d/$p"
            return 0
        fi
    done
    return 1
}

block_bytes() {
    blk="$1"
    if command -v blockdev >/dev/null 2>&1; then
        sz="$(blockdev --getsize64 "$blk" 2>/dev/null || true)"
        if [ -n "$sz" ]; then
            echo "$sz"
            return 0
        fi
    fi
    bname="$(basename "$blk")"
    if [ -f "/sys/class/block/$bname/size" ]; then
        sectors="$(cat "/sys/class/block/$bname/size")"
        echo "$((sectors * 512))"
        return 0
    fi
    echo "0"
}

case "$OP" in
    probe)
        stage_dir="$1"
        mkdir -p "$stage_dir"
        chmod 0777 "$stage_dir" 2>/dev/null || true
        dev="$(getprop ro.product.device 2>/dev/null || true)"
        [ -n "$dev" ] || dev="$(getprop ro.build.product 2>/dev/null || true)"
        [ -n "$dev" ] || dev="$(getprop ro.product.vendor.device 2>/dev/null || true)"
        model="$(getprop ro.product.model 2>/dev/null || true)"
        soc="$(getprop ro.board.platform 2>/dev/null || getprop ro.boot.hardware 2>/dev/null || true)"
        slot="$(getprop ro.boot.slot_suffix 2>/dev/null || true)"
        fp="$(getprop ro.build.fingerprint 2>/dev/null || getprop ro.vendor.build.fingerprint 2>/dev/null || true)"
        free_kb="$(df -Pk "$stage_dir" 2>/dev/null | awk 'NR==2 {print $4}' || echo 0)"
        echo "DEVICE=$dev"
        echo "MODEL=$model"
        echo "SOC=$soc"
        echo "SLOT=$slot"
        echo "FINGERPRINT=$fp"
        echo "FREE_KB=$free_kb"
        ;;
    check_part)
        part="$1"
        if blk="$(resolve_part "$part")"; then
            sz="$(block_bytes "$blk")"
            echo "FOUND|$part|$blk|$sz"
        else
            echo "MISSING|$part||0"
        fi
        ;;
    stage_part)
        part="$1"
        out_file="$2"
        blk="$(resolve_part "$part")" || { echo "ERR|missing_block"; exit 2; }
        rm -f "$out_file"
        dd if="$blk" of="$out_file" bs=1048576 2>/dev/null || dd if="$blk" of="$out_file" bs=4096 2>/dev/null
        sync
        chmod 0644 "$out_file"
        sha="$(sha256sum "$out_file" | awk '{print tolower($1)}')"
        sz="$(wc -c < "$out_file" | tr -d ' \t\r\n')"
        echo "OK|$sha|$sz|$blk"
        ;;
    dump_meta)
        meta_dir="$1"
        mkdir -p "$meta_dir"
        getprop > "$meta_dir/getprop_snapshot.txt" 2>&1 || true
        cat /proc/partitions > "$meta_dir/proc_partitions.txt" 2>&1 || true
        cat /proc/cmdline > "$meta_dir/proc_cmdline.txt" 2>&1 || true
        getprop ro.boot.slot_suffix > "$meta_dir/active_slot.txt" 2>&1 || true
        if bdir="$(find_by_name_dir)"; then
            ls -la "$bdir" > "$meta_dir/by_name_map.txt" 2>&1 || true
        fi
        if super_blk="$(resolve_part super)"; then
            dd if="$super_blk" of="$meta_dir/super_lpmetadata_header_2m.bin" bs=1048576 count=2 2>/dev/null || true
            if command -v lpdump >/dev/null 2>&1; then
                lpdump "$super_blk" > "$meta_dir/super_lpdump.txt" 2>&1 || lpdump > "$meta_dir/super_lpdump.txt" 2>&1 || true
                lpdump --slot 0 "$super_blk" > "$meta_dir/super_lpdump_slot_a.txt" 2>&1 || true
                lpdump --slot 1 "$super_blk" > "$meta_dir/super_lpdump_slot_b.txt" 2>&1 || true
            else
                echo "lpdump binary not present in current environment; raw 2 MiB LpMetadata saved in super_lpmetadata_header_2m.bin" > "$meta_dir/super_lpdump.txt"
            fi
        fi
        chmod -R 0755 "$meta_dir" 2>/dev/null || true
        chmod 0644 "$meta_dir"/* 2>/dev/null || true
        echo "META_OK"
        ;;
    rm_file)
        rm -rf "$1"
        ;;
esac
'@ -replace "`r`n", "`n"

$localAgentPath = Join-Path $metaOutDir ".frost_bk_agent.sh"
[System.IO.File]::WriteAllBytes($localAgentPath, [System.Text.UTF8Encoding]::new($false).GetBytes($agentScriptLf))

$remoteAgentPath = if ($adbState -eq "recovery") { "/tmp/.frost_bk_agent.sh" } else { "/data/local/tmp/.frost_bk_agent.sh" }

function Invoke-Agent([string]$AgentArgs) {
    if ($rootMode -eq "direct") {
        $res = Invoke-AdbRaw @("shell", "sh '$remoteAgentPath' $AgentArgs")
    } else {
        $res = Invoke-AdbRaw @("shell", "su -c 'sh $remoteAgentPath $AgentArgs'")
    }
    return $res.Output
}

try {
    $pushRes = Invoke-AdbRaw @("push", $localAgentPath, $remoteAgentPath)
    if ($pushRes.ExitCode -ne 0) {
        throw "Failed to push on-device backup agent over ADB: $($pushRes.Output)"
    }
    Remove-Item -LiteralPath $localAgentPath -Force -ErrorAction SilentlyContinue
    Invoke-AdbRaw @("shell", "chmod 0755 '$remoteAgentPath'") | Out-Null

    $probeText = Invoke-Agent "probe '$remoteTmp'"
    $probeMap = @{}
    foreach ($line in ($probeText -split "`n")) {
        if ($line -match '^([A-Z_]+)=(.*)$') {
            $probeMap[$Matches[1]] = $Matches[2].Trim()
        }
    }

    $devCode  = if ($probeMap.ContainsKey("DEVICE"))      { $probeMap["DEVICE"] }      else { "" }
    $devModel = if ($probeMap.ContainsKey("MODEL"))       { $probeMap["MODEL"] }       else { "" }
    $devSoc   = if ($probeMap.ContainsKey("SOC"))         { $probeMap["SOC"] }         else { "" }
    $devSlot  = if ($probeMap.ContainsKey("SLOT"))        { $probeMap["SLOT"] }        else { "" }
    $devFp    = if ($probeMap.ContainsKey("FINGERPRINT")) { $probeMap["FINGERPRINT"] } else { "" }

    Write-FrostInfo "Target Device : $devModel (codename='$devCode', soc='$devSoc', slot='$devSlot')"

    $combinedId = "$devCode $devModel $devSoc".ToLowerInvariant()
    if ($combinedId -notmatch 'frost|220333q|jr510') {
        if ($Force) {
            Write-FrostWarn "Device codename '$devCode' did not match frost, proceeding due to -Force."
        } else {
            throw "Detected device '$devCode' ($devModel), expected POCO C40 (frost). Pass -Force only if certain."
        }
    } else {
        Write-FrostOk "Verified POCO C40 (frost / JLQ JR510) hardware family."
    }

    Write-FrostInfo "Capturing partition table map, getprop snapshot, and super lpdump layout..."
    Invoke-Agent "dump_meta '$remoteTmp/meta'" | Out-Null

    $metaFiles = @(
        "getprop_snapshot.txt",
        "proc_partitions.txt",
        "proc_cmdline.txt",
        "active_slot.txt",
        "by_name_map.txt",
        "super_lpdump.txt",
        "super_lpdump_slot_a.txt",
        "super_lpdump_slot_b.txt",
        "super_lpmetadata_header_2m.bin"
    )
    foreach ($mf in $metaFiles) {
        $destMeta = Join-Path $metaOutDir $mf
        Invoke-AdbRaw @("pull", "$remoteTmp/meta/$mf", $destMeta) | Out-Null
    }
    Invoke-Agent "rm_file '$remoteTmp/meta'" | Out-Null

    $criticalUniqueParts = @(
        "modemst1", "modemst2", "fsg", "fsc",
        "persist", "persistbak",
        "nvram", "nvdata", "nvcfg",
        "cali", "calinv", "prodnv", "modem_nv", "rf_nv",
        "secinfo", "proinfo", "devinfo", "frp", "misc", "ssd", "keystore"
    )
    $coreExpected = @("modemst1", "modemst2", "fsg", "fsc", "persist")

    $bootChainParts = @(
        "boot_a", "boot_b",
        "vendor_boot_a", "vendor_boot_b",
        "vbmeta_a", "vbmeta_b",
        "vbmeta_system_a", "vbmeta_system_b",
        "vbmeta_vendor_a", "vbmeta_vendor_b",
        "dtbo_a", "dtbo_b"
    )
    $nonSlottedFallbacks = @("boot", "vendor_boot", "vbmeta", "dtbo")

    $shaLines      = New-Object System.Collections.Generic.List[string]
    $backedUpEfs   = New-Object System.Collections.Generic.List[string]
    $backedUpBoot  = New-Object System.Collections.Generic.List[string]
    $manifestItems = New-Object System.Collections.Generic.List[object]

    function Backup-SinglePartition([string]$PartName, [string]$Category, [bool]$WarnIfMissing) {
        $chk = Invoke-Agent "check_part $PartName"
        if (-not $chk.StartsWith("FOUND|")) {
            if ($WarnIfMissing) {
                Write-FrostWarn "Core partition '$PartName' was not found under /dev/block/*/by-name!"
            }
            return $false
        }
        $tokens = $chk.Split("|")
        $blkPath = $tokens[2]
        $szBytes = [int64]$tokens[3]
        $szKiB   = [math]::Floor($szBytes / 1024)

        Write-FrostInfo "Backing up [$Category] $PartName ($blkPath, $szKiB KiB)..."
        $remoteImg = "$remoteTmp/$PartName.img"
        $localImg  = Join-Path $partOutDir "$PartName.img"

        $stRes = Invoke-Agent "stage_part $PartName '$remoteImg'"
        if (-not $stRes.StartsWith("OK|")) {
            throw "Failed reading partition ${PartName}: $stRes"
        }
        $stTokens = $stRes.Split("|")
        $devSha   = $stTokens[1].ToLowerInvariant()

        $pullRes = Invoke-AdbRaw @("pull", $remoteImg, $localImg)
        Invoke-Agent "rm_file '$remoteImg'" | Out-Null
        if ($pullRes.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $localImg)) {
            throw "ADB pull failed for ${PartName}: $($pullRes.Output)"
        }

        $hostSha = (Get-FileHash -LiteralPath $localImg -Algorithm SHA256).Hash.ToLowerInvariant()
        $hostLen = (Get-Item -LiteralPath $localImg).Length

        if ($hostSha -ne $devSha) {
            throw "CRITICAL SHA-256 mismatch on ${PartName}: device=$devSha, host=$hostSha!"
        }

        $shaLines.Add("$hostSha  partitions/$PartName.img")
        Write-FrostOk "Saved $PartName.img ($hostLen bytes, SHA256=$($hostSha.Substring(0, 16))...)"

        if ($Category -eq "efs") {
            $backedUpEfs.Add($PartName)
        } else {
            $backedUpBoot.Add($PartName)
        }

        $manifestItems.Add([ordered]@{
            name       = $PartName
            category   = $Category
            block      = $blkPath
            size_bytes = $hostLen
            sha256     = $hostSha
        })
        return $true
    }

    Write-FrostInfo "=== Stage 1: Irreplaceable Device-Unique Radio / IMEI / Persist / NVRAM / Cali ==="
    foreach ($p in $criticalUniqueParts) {
        $isCore = ($coreExpected -contains $p)
        Backup-SinglePartition -PartName $p -Category "efs" -WarnIfMissing $isCore | Out-Null
    }

    if (-not $SkipBoot) {
        Write-FrostInfo "=== Stage 2: A/B Boot Chain (boot / vendor_boot / vbmeta / dtbo) ==="
        foreach ($p in $bootChainParts) {
            Backup-SinglePartition -PartName $p -Category "boot" -WarnIfMissing $false | Out-Null
        }
        if ($backedUpBoot.Count -eq 0) {
            foreach ($p in $nonSlottedFallbacks) {
                Backup-SinglePartition -PartName $p -Category "boot" -WarnIfMissing $false | Out-Null
            }
        }
    }

    Get-ChildItem -LiteralPath $metaOutDir -File | Sort-Object Name | ForEach-Object {
        $mHash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        $shaLines.Add("$mHash  meta/$($_.Name)")
    }

    $shaFilePath = Join-Path $OutDir "SHA256SUMS.txt"
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllBytes($shaFilePath, $utf8NoBom.GetBytes(($shaLines -join "`n") + "`n"))

    $manifestObj = [ordered]@{
        forge_tool  = "backup_frost_partitions.ps1"
        timestamp   = $timestamp
        serial      = $detectedSerial
        device      = $devCode
        model       = $devModel
        soc         = $devSoc
        fingerprint = $devFp
        active_slot = $devSlot
        adb_mode    = "$adbState ($rootMode)"
        partitions  = $manifestItems
    }
    $manifestJson = ($manifestObj | ConvertTo-Json -Depth 6) -replace "`r`n", "`n"
    [System.IO.File]::WriteAllBytes((Join-Path $OutDir "BACKUP_MANIFEST.json"), $utf8NoBom.GetBytes($manifestJson + "`n"))

    # Generate restore_backup.ps1 inside the backup directory
    $efsQuoted  = ($backedUpEfs  | ForEach-Object { "`"$_`"" }) -join ", "
    $bootQuoted = ($backedUpBoot | ForEach-Object { "`"$_`"" }) -join ", "

    $restorePs1Content = @'
#Requires -Version 5.1
param(
    [ValidateSet("boot", "efs", "all")]
    [string]$Mode = "boot",
    [switch]$Yes
)
$ErrorActionPreference = "Stop"
$BackupDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EfsList  = @(__EFS_LIST__)
$BootList = @(__BOOT_LIST__)

Write-Host "[RESTORE] Verifying SHA256SUMS.txt before flashing..." -ForegroundColor Cyan
Get-Content (Join-Path $BackupDir "SHA256SUMS.txt") | ForEach-Object {
    $line = $_.Trim()
    if (-not $line) { return }
    $parts = $line -split '\s+', 2
    $expected = $parts[0].ToLowerInvariant()
    $rel = $parts[1] -replace '/', [IO.Path]::DirectorySeparatorChar
    $full = Join-Path $BackupDir $rel
    $actual = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) {
        throw "SHA-256 mismatch on $rel (expected $expected, got $actual)"
    }
}
Write-Host "[OK] All backup images passed SHA-256 verification." -ForegroundColor Green

if (-not $Yes) {
    $ans = Read-Host "Restore partitions in mode '$Mode'? Type YES to confirm"
    if ($ans -ne "YES") { throw "Aborted by user." }
}

$adbState = ""
try { $adbState = (& adb get-state 2>$null).Trim() } catch {}

if ($Mode -eq "boot" -and $adbState -ne "recovery") {
    $fbDevs = (& fastboot devices 2>$null)
    if ($fbDevs) {
        foreach ($p in $BootList) {
            $img = Join-Path $BackupDir "partitions\$p.img"
            if (Test-Path -LiteralPath $img) {
                Write-Host "[FASTBOOT] Flashing $p..." -ForegroundColor Cyan
                & fastboot flash $p $img
                if ($LASTEXITCODE -ne 0) { throw "fastboot flash failed on $p" }
            }
        }
        Write-Host "[OK] Boot partitions restored via Fastboot." -ForegroundColor Green
        exit 0
    }
}

if ($adbState -ne "recovery") {
    throw "Connect POCO C40 in TWRP / OrangeFox Recovery (ADB recovery state) to restore partitions!"
}

function Restore-TwrpPartition([string]$PartName) {
    $img = Join-Path $BackupDir "partitions\$PartName.img"
    if (-not (Test-Path -LiteralPath $img)) { return }
    Write-Host "[TWRP-ADB] Writing $PartName.img..." -ForegroundColor Cyan
    & adb push $img "/tmp/restore_$PartName.img" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "adb push failed for $PartName" }
    $cmd = 'blk=$(readlink -f /dev/block/by-name/__PART__ 2>/dev/null || readlink -f /dev/block/bootdevice/by-name/__PART__); [ -n "$blk" ] && blockdev --setrw "$blk" 2>/dev/null || true; dd if=/tmp/restore___PART__.img of="$blk" bs=1048576 conv=fsync && rm -f /tmp/restore___PART__.img'.Replace('__PART__', $PartName)
    & adb shell $cmd
    if ($LASTEXITCODE -ne 0) { throw "dd write failed for $PartName in TWRP" }
}

if ($Mode -eq "efs" -or $Mode -eq "all") {
    foreach ($p in $EfsList) { Restore-TwrpPartition $p }
}
if ($Mode -eq "boot" -or $Mode -eq "all") {
    foreach ($p in $BootList) { Restore-TwrpPartition $p }
}
& adb shell "sync" | Out-Null
Write-Host "[OK] Restore ($Mode) completed." -ForegroundColor Green
'@.Replace('__EFS_LIST__', $efsQuoted).Replace('__BOOT_LIST__', $bootQuoted)
    [System.IO.File]::WriteAllBytes((Join-Path $OutDir "restore_backup.ps1"), $utf8NoBom.GetBytes($restorePs1Content))

    # Also generate Linux/macOS restore_backup.sh (strict LF) inside the backup folder
    $efsSpace  = $backedUpEfs  -join " "
    $bootSpace = $backedUpBoot -join " "
    $restoreShContent = @"
#!/usr/bin/env bash
set -euo pipefail
BACKUP_DIR="`$(cd "`$(dirname "`${BASH_SOURCE[0]}")" && pwd)"
MODE="`$(if [[ "`${1:-}" == "--mode" ]]; then echo "`${2:-boot}"; else echo "boot"; fi)"
EFS_LIST=($efsSpace)
BOOT_LIST=($bootSpace)
(cd "`${BACKUP_DIR}" && (sha256sum -c SHA256SUMS.txt || shasum -a 256 -c SHA256SUMS.txt))
restore_part() {
    local p="`$1"
    local img="`${BACKUP_DIR}/partitions/`${p}.img"
    [[ -f "`${img}" ]] || return 0
    adb push "`${img}" "/tmp/restore_`${p}.img" >/dev/null
    adb shell "blk=\`$(readlink -f /dev/block/by-name/`${p} 2>/dev/null || readlink -f /dev/block/bootdevice/by-name/`${p}); blockdev --setrw \"\`$blk\" 2>/dev/null || true; dd if=/tmp/restore_`${p}.img of=\"\`$blk\" bs=1048576 conv=fsync && rm -f /tmp/restore_`${p}.img"
}
if [[ "`${MODE}" == "efs" || "`${MODE}" == "all" ]]; then for p in "`${EFS_LIST[@]}"; do restore_part "`$p"; done; fi
if [[ "`${MODE}" == "boot" || "`${MODE}" == "all" ]]; then for p in "`${BOOT_LIST[@]}"; do restore_part "`$p"; done; fi
adb shell sync
echo "[OK] Restore (`${MODE}) finished."
"@ -replace "`r`n", "`n"
    [System.IO.File]::WriteAllBytes((Join-Path $OutDir "restore_backup.sh"), $utf8NoBom.GetBytes($restoreShContent))

    Write-FrostOk "======================================================================"
    Write-FrostOk "POCO C40 (frost) partition backup completed and verified by SHA-256!"
    Write-FrostOk "Backup Folder    : $OutDir"
    Write-FrostOk "Unique EFS/NVRAM : $($backedUpEfs.Count) partitions ($($backedUpEfs -join ', '))"
    Write-FrostOk "A/B Boot Chain   : $($backedUpBoot.Count) partitions ($(if ($backedUpBoot.Count -gt 0) { $backedUpBoot -join ', ' } else { 'skipped' }))"
    Write-FrostOk "Checksums        : $shaFilePath"
    Write-FrostOk "Restore Script   : $(Join-Path $OutDir 'restore_backup.ps1')"
    Write-FrostOk "======================================================================"
}
finally {
    try { Invoke-Agent "rm_file '$remoteTmp'" | Out-Null } catch {}
    try { Invoke-AdbRaw @("shell", "rm -f '$remoteAgentPath'") | Out-Null } catch {}
}
