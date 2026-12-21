#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — TWRP / OrangeFox Recovery Installer ZIP Builder
Target : Xiaomi POCO C40 (frost / JLQ JR510, A/B Dynamic Partitions, Boot Header v3)
Output : dist/FrostForge-TWRP-<profile>.zip (+ .sha256 & twrp_zip_manifest.json)

Wraps compiled out/system.img (sparse or raw), out/boot.img (or out/kernel/Image.gz),
and out/vbmeta.img (auto-generating AVB 2.0 disabled vbmeta if absent) into a
flashable TWRP / OrangeFox ZIP using the #MAGISK POSIX shell update-binary protocol.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.python_common import (  # noqa: E402
    load_frost_env,
    load_partition_spec,
    log_info,
    log_warn,
    sha256_file,
    write_text_lf,
)

SPARSE_HEADER_MAGIC = 0xED26FF3A
SPARSE_CHUNK_RAW = 0xCAC1
SPARSE_CHUNK_DONT_CARE = 0xCAC3
AVB_MAGIC = b"AVB0"
AVB_FLAGS_DISABLED = 3  # AVB_VBMETA_IMAGE_FLAGS_HASHTREE_DISABLED (1) | VERITY_DISABLED (2)
ALIGN_4M = 4 * 1024 * 1024


def build_disabled_vbmeta_bytes() -> bytes:
    """
    Constructs a spec-compliant 4096-byte Android AVB 2.0 vbmeta.img with
    HASHTREE_DISABLED | VERITY_DISABLED (flags = 0x03).
    Layout matches libavb AvbVBMetaImageHeader (256 bytes, big-endian).
    """
    release_str = b"avbtool 1.2.0 frost-forge".ljust(48, b"\x00")[:48]
    reserved = b"\x00" * 80
    header = struct.pack(
        ">4sIIQQIQQQQQQQQQQQII48s80s",
        AVB_MAGIC,          # magic
        1,                  # required_libavb_version_major
        1,                  # required_libavb_version_minor
        0,                  # authentication_data_block_size
        0,                  # auxiliary_data_block_size
        0,                  # algorithm_type (NONE)
        0,                  # hash_offset
        0,                  # hash_size
        0,                  # signature_offset
        0,                  # signature_size
        0,                  # public_key_offset
        0,                  # public_key_size
        0,                  # public_key_metadata_offset
        0,                  # public_key_metadata_size
        0,                  # descriptors_offset
        0,                  # descriptors_size
        0,                  # rollback_index
        AVB_FLAGS_DISABLED, # flags = 3
        0,                  # rollback_index_location
        release_str,        # release_string[48]
        reserved,           # reserved[80]
    )
    if len(header) != 256:
        raise ValueError(f"Unexpected AvbVBMetaImageHeader size: {len(header)}")
    return header + (b"\x00" * (4096 - len(header)))


def inspect_system_image(system_img: Path) -> Tuple[bool, int]:
    """
    Detects whether system.img is an Android sparse image (0xED26FF3A) or a raw image
    and returns (is_sparse, expanded_raw_bytes).
    """
    file_size = system_img.stat().st_size
    if file_size < 28:
        raise ValueError(f"system.img is too small ({file_size} bytes): {system_img}")

    with open(system_img, "rb") as fh:
        hdr = fh.read(28)

    magic, major, _minor, file_hdr_sz, chunk_hdr_sz, blk_sz, total_blks, _total_chunks, _csum = struct.unpack(
        "<IHHHHIIII", hdr
    )
    if magic == SPARSE_HEADER_MAGIC and major == 1 and file_hdr_sz >= 28 and chunk_hdr_sz >= 12 and blk_sz > 0:
        raw_bytes = int(blk_sz) * int(total_blks)
        if raw_bytes <= 0:
            raise ValueError(f"Invalid sparse block count in {system_img}: blk_sz={blk_sz}, total_blks={total_blks}")
        return True, raw_bytes

    return False, file_size


def align_up(value: int, alignment: int = ALIGN_4M) -> int:
    return ((value + alignment - 1) // alignment) * alignment


def render_update_binary(env: Dict[str, str], part_spec: dict) -> str:
    """
    Generates the POSIX shell META-INF/com/google/android/update-binary script
    executed by TWRP / OrangeFox Recovery.
    """
    mod_devices_csv = env.get(
        "DEVICE_MOD_DEVICES",
        "frost,frost_ru,frost_global,frost_eea,frost_id,frost_in,frost_tw,frost_tr,220333QPG,220333QPI,220333QL",
    )
    allowed_space = " ".join(x.strip() for x in mod_devices_csv.split(",") if x.strip())
    freed_parts = part_spec.get("super_partition", {}).get(
        "freed_logical_partitions_in_fastbootd", ["product", "system_ext"]
    )
    freed_space = " ".join(freed_parts + ["vendor_dlkm"])

    script = f"""#!/sbin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — TWRP / OrangeFox Recovery Installer
# Target : Xiaomi POCO C40 (frost / JLQ JR510, A/B VAB, Boot Header v3, VNDK 30)
# ==============================================================================
umask 022
export PATH="/sbin:/system/bin:/system/xbin:/vendor/bin:$PATH"

API_VER="$1"
OUTFD="$2"
ZIPFILE="$3"

# Resolve real recovery pipe FD when update-binary is invoked through a wrapper
if [ -n "$OUTFD" ] && readlink "/proc/$$/fd/$OUTFD" 2>/dev/null | grep -q "/tmp"; then
    for fd in $(ls "/proc/$$/fd" 2>/dev/null); do
        if readlink "/proc/$$/fd/$fd" 2>/dev/null | grep -q "pipe"; then
            if ps 2>/dev/null | grep -v grep | grep -q " $API_VER $fd "; then
                OUTFD="$fd"
                break
            fi
        fi
    done
fi

ui_print() {{
    if [ -n "$OUTFD" ] && [ -e "/proc/$$/fd/$OUTFD" ]; then
        printf 'ui_print %s\\nui_print\\n' "$*" >&"$OUTFD"
    else
        printf '%s\\n' "$*"
    fi
}}

set_progress() {{
    if [ -n "$OUTFD" ] && [ -e "/proc/$$/fd/$OUTFD" ]; then
        printf 'set_progress %s\\n' "$1" >&"$OUTFD"
    fi
}}

show_progress() {{
    if [ -n "$OUTFD" ] && [ -e "/proc/$$/fd/$OUTFD" ]; then
        printf 'show_progress %s %s\\n' "$1" "$2" >&"$OUTFD"
    fi
}}

draw_bar() {{
    pct="$1"
    label="$2"
    filled=$((pct / 5))
    empty=$((20 - filled))
    bar=""
    i=0
    while [ "$i" -lt "$filled" ]; do
        bar="${{bar}}#"
        i=$((i + 1))
    done
    i=0
    while [ "$i" -lt "$empty" ]; do
        bar="${{bar}}-"
        i=$((i + 1))
    done
    ui_print "$(printf '[%s] %3d%% | %s' "$bar" "$pct" "$label")"
}}

WORK_DIR="/tmp/frost_twrp_work"
cleanup() {{
    rm -rf "$WORK_DIR" /data/.frost_tmp_sys.simg /tmp/.frost_tmp_sys.simg 2>/dev/null || true
}}

abort_install() {{
    ui_print " "
    ui_print "================================================"
    ui_print "[ОШИБКА] $*"
    ui_print "Установка прервана без повреждения загрузчика."
    ui_print "================================================"
    cleanup
    exit 1
}}

trap cleanup EXIT

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR"

[ -f "$ZIPFILE" ] || abort_install "Архив прошивки не найден: $ZIPFILE"

unzip -oq "$ZIPFILE" install_manifest.env -d "$WORK_DIR" || abort_install "В архиве отсутствует install_manifest.env!"
# shellcheck disable=SC1091
. "$WORK_DIR/install_manifest.env"

ui_print "================================================"
ui_print "   FROST OXYGEN / REALME FORGE — RECOVERY ZIP"
ui_print "   Устройство : Xiaomi POCO C40 (frost / JR510)"
ui_print "   Профиль    : $FORGE_PROFILE"
ui_print "   Версия     : $FORGE_BUILD_STAMP"
ui_print "================================================"
show_progress 1.00 0
set_progress 0.05
draw_bar 5 "Инициализация установщика TWRP / OrangeFox..."

# ------------------------------------------------------------------------------
# 1. Verify target device codename (ro.product.device / ro.build.product)
# ------------------------------------------------------------------------------
get_any_prop() {{
    key="$1"
    val="$(getprop "$key" 2>/dev/null | tr -d '\\r')"
    if [ -z "$val" ]; then
        for pf in /default.prop /prop.default /system/build.prop /vendor/build.prop; do
            if [ -f "$pf" ]; then
                val="$(grep -m1 "^${{key}}=" "$pf" 2>/dev/null | cut -d= -f2- | tr -d '\\r')"
                [ -n "$val" ] && break
            fi
        done
    fi
    printf '%s' "$val"
}}

DEV_PROP_1="$(get_any_prop ro.product.device)"
DEV_PROP_2="$(get_any_prop ro.build.product)"
DEV_PROP_3="$(get_any_prop ro.product.vendor.device)"
DEV_PROP_4="$(get_any_prop ro.boot.product.hardware.sku)"

ALLOWED_LIST="{allowed_space}"
DEVICE_MATCH=0
for cand in "$DEV_PROP_1" "$DEV_PROP_2" "$DEV_PROP_3" "$DEV_PROP_4"; do
    [ -n "$cand" ] || continue
    for allowed in $ALLOWED_LIST; do
        if [ "$cand" = "$allowed" ]; then
            DEVICE_MATCH=1
            MATCHED_NAME="$cand"
            break
        fi
    done
    [ "$DEVICE_MATCH" -eq 1 ] && break
done

if [ "$DEVICE_MATCH" -ne 1 ]; then
    abort_install "Несовместимое устройство (ro.product.device='$DEV_PROP_1', ro.build.product='$DEV_PROP_2')! Пакет предназначен ТОЛЬКО для POCO C40 (frost)."
fi

set_progress 0.12
draw_bar 12 "Проверка устройства пройдена: $MATCHED_NAME"

# ------------------------------------------------------------------------------
# 2. Detect active A/B slot (_a or _b)
# ------------------------------------------------------------------------------
SLOT="$(getprop ro.boot.slot_suffix 2>/dev/null | tr -d '\\r')"
if [ -z "$SLOT" ] && [ -f /proc/cmdline ]; then
    for tok in $(cat /proc/cmdline); do
        case "$tok" in
            androidboot.slot_suffix=*) SLOT="${{tok#androidboot.slot_suffix=}}" ;;
            androidboot.slot=*)        SLOT="_${{tok#androidboot.slot=}}" ;;
        esac
    done
fi
if [ -z "$SLOT" ] && command -v bootctl >/dev/null 2>&1; then
    cur_idx="$(bootctl get-current-slot 2>/dev/null | tr -d '\\r ')"
    case "$cur_idx" in
        0) SLOT="_a" ;;
        1) SLOT="_b" ;;
    esac
fi

case "$SLOT" in
    _a|_b) ;;
    a) SLOT="_a" ;;
    b) SLOT="_b" ;;
    *) abort_install "Не удалось определить активный A/B слот (получено: '$SLOT')." ;;
esac

set_progress 0.18
draw_bar 18 "Активный слот A/B определен: $SLOT"

# Unmount system/logical mountpoints before modifying super / dm devices
for mp in /system_root /system /system_ext /product /vendor_dlkm /mnt/system; do
    umount "$mp" 2>/dev/null || umount -l "$mp" 2>/dev/null || true
done

resolve_block() {{
    pname="$1"
    for dir in \\
        /dev/block/by-name \\
        /dev/block/bootdevice/by-name \\
        /dev/block/platform/soc/by-name \\
        /dev/block/platform/*/by-name \\
        /dev/block/platform/*/*/by-name \\
        /dev/block/mapper
    do
        if [ -e "$dir/$pname" ]; then
            readlink -f "$dir/$pname" 2>/dev/null || printf '%s' "$dir/$pname"
            return 0
        fi
    done
    for sysdm in /sys/block/dm-*/dm/name; do
        if [ -f "$sysdm" ] && [ "$(cat "$sysdm" 2>/dev/null)" = "$pname" ]; then
            dm_node="/dev/block/$( printf '%s' "$sysdm" | cut -d/ -f4 )"
            [ -b "$dm_node" ] && {{ printf '%s' "$dm_node"; return 0; }}
        fi
    done
    return 1
}}

verify_stream_sha256() {{
    entry="$1"
    expected="$2"
    actual="$(unzip -p "$ZIPFILE" "$entry" | sha256sum | awk '{{print tolower($1)}}')"
    if [ "$actual" != "$expected" ]; then
        abort_install "Контрольная сумма $entry повреждена (ожидалось $expected, получено $actual)!"
    fi
}}

# ------------------------------------------------------------------------------
# 3. Flash vbmeta_<slot> (AVB 2.0 Disabled Verity/Hashtree)
# ------------------------------------------------------------------------------
set_progress 0.25
draw_bar 25 "Проверка и прошивка vbmeta${{SLOT}}..."

VBMETA_BLK="$(resolve_block "vbmeta${{SLOT}}")" || VBMETA_BLK="$(resolve_block "vbmeta")" || abort_install "Раздел vbmeta${{SLOT}} не найден!"
unzip -oq "$ZIPFILE" vbmeta.img -d "$WORK_DIR" || abort_install "Не удалось извлечь vbmeta.img!"
ACTUAL_VB_SHA="$(sha256sum "$WORK_DIR/vbmeta.img" | awk '{{print tolower($1)}}')"
[ "$ACTUAL_VB_SHA" = "$SHA256_VBMETA" ] || abort_install "Несовпадение SHA-256 для vbmeta.img!"

blockdev --setrw "$VBMETA_BLK" 2>/dev/null || true
dd if="$WORK_DIR/vbmeta.img" of="$VBMETA_BLK" bs=4096 conv=fsync 2>/dev/null || abort_install "Ошибка записи в $VBMETA_BLK!"
rm -f "$WORK_DIR/vbmeta.img"

set_progress 0.34
draw_bar 34 "Раздел vbmeta${{SLOT}} успешно прошит"

# ------------------------------------------------------------------------------
# 4. Flash boot_<slot> (Boot Header v3 + KernelSU-Next + SUSFS v2.4.0)
# ------------------------------------------------------------------------------
set_progress 0.40
draw_bar 40 "Подготовка ядра и прошивка boot${{SLOT}}..."

BOOT_BLK="$(resolve_block "boot${{SLOT}}")" || BOOT_BLK="$(resolve_block "boot")" || abort_install "Раздел boot${{SLOT}} не найден!"
blockdev --setrw "$BOOT_BLK" 2>/dev/null || true

if [ "$BOOT_PAYLOAD_MODE" = "boot_img" ]; then
    unzip -oq "$ZIPFILE" boot.img -d "$WORK_DIR" || abort_install "Не удалось извлечь boot.img!"
    ACTUAL_BOOT_SHA="$(sha256sum "$WORK_DIR/boot.img" | awk '{{print tolower($1)}}')"
    [ "$ACTUAL_BOOT_SHA" = "$SHA256_BOOT" ] || abort_install "Несовпадение SHA-256 для boot.img!"
    dd if="$WORK_DIR/boot.img" of="$BOOT_BLK" bs=1048576 conv=fsync 2>/dev/null || abort_install "Ошибка записи boot.img в $BOOT_BLK!"
    rm -f "$WORK_DIR/boot.img"
elif [ "$BOOT_PAYLOAD_MODE" = "kernel_gz" ]; then
    unzip -oq "$ZIPFILE" Image.gz -d "$WORK_DIR" || abort_install "Не удалось извлечь Image.gz!"
    ACTUAL_KERN_SHA="$(sha256sum "$WORK_DIR/Image.gz" | awk '{{print tolower($1)}}')"
    [ "$ACTUAL_KERN_SHA" = "$SHA256_BOOT" ] || abort_install "Несовпадение SHA-256 для Image.gz!"
    MAGISKBOOT_BIN=""
    for mb in /system/bin/magiskboot /sbin/magiskboot /data/adb/ksu/bin/magiskboot /data/adb/magisk/magiskboot; do
        if [ -x "$mb" ]; then
            MAGISKBOOT_BIN="$mb"
            break
        fi
    done
    [ -n "$MAGISKBOOT_BIN" ] || abort_install "В рекавери не найден magiskboot для перепаковки Image.gz! Соберите полный out/boot.img."
    mkdir -p "$WORK_DIR/boot_repack"
    dd if="$BOOT_BLK" of="$WORK_DIR/boot_repack/stock_boot.img" bs=1048576 2>/dev/null || abort_install "Не удалось считать текущий $BOOT_BLK!"
    (
        cd "$WORK_DIR/boot_repack" || exit 1
        "$MAGISKBOOT_BIN" unpack stock_boot.img >/dev/null 2>&1 || exit 1
        cp -f "$WORK_DIR/Image.gz" kernel
        "$MAGISKBOOT_BIN" repack stock_boot.img new-boot.img >/dev/null 2>&1 || exit 1
    ) || abort_install "Ошибка перепаковки Boot Header v3 через magiskboot!"
    dd if="$WORK_DIR/boot_repack/new-boot.img" of="$BOOT_BLK" bs=1048576 conv=fsync 2>/dev/null || abort_install "Ошибка записи new-boot.img в $BOOT_BLK!"
    rm -rf "$WORK_DIR/boot_repack" "$WORK_DIR/Image.gz"
fi

set_progress 0.50
draw_bar 50 "Раздел boot${{SLOT}} успешно обновлен"

# ------------------------------------------------------------------------------
# 5. Prepare dynamic super & resize logical system_<slot> (preserve vendor!)
# ------------------------------------------------------------------------------
set_progress 0.56
draw_bar 56 "Проверка целостности архива system.img перед записью..."
verify_stream_sha256 "system.img" "$SHA256_SYSTEM"

set_progress 0.64
draw_bar 64 "Переразметка логических разделов super (слот ${{SLOT}})..."

SUPER_BLK="$(resolve_block super || true)"
[ -n "$SUPER_BLK" ] && blockdev --setrw "$SUPER_BLK" 2>/dev/null || true

if command -v snapshotctl >/dev/null 2>&1; then
    snapshotctl unmap 2>/dev/null || true
fi

FREED_LOGICAL="{freed_space}"
if command -v lptools >/dev/null 2>&1; then
    ui_print "  -> Используется lptools для освобождения $FREED_LOGICAL (${{SLOT}})..."
    for lp in $FREED_LOGICAL; do
        lptools unmap "${{lp}}${{SLOT}}" >/dev/null 2>&1 || true
        lptools remove "${{lp}}${{SLOT}}" >/dev/null 2>&1 || true
    done
    lptools unmap "system${{SLOT}}" >/dev/null 2>&1 || true
    if ! lptools resize "system${{SLOT}}" "$SYSTEM_LP_BYTES" >/dev/null 2>&1; then
        lptools remove "system${{SLOT}}" >/dev/null 2>&1 || true
        lptools create "system${{SLOT}}" "$SYSTEM_LP_BYTES" >/dev/null 2>&1 || abort_install "lptools не смог выделить $SYSTEM_LP_BYTES байт для system${{SLOT}}!"
    fi
    lptools map "system${{SLOT}}" >/dev/null 2>&1 || true
else
    ui_print "  -> lptools не найден; проверка существующего mapper-раздела system${{SLOT}}..."
    for lp in $FREED_LOGICAL; do
        if command -v dmctl >/dev/null 2>&1; then
            dmctl delete "${{lp}}${{SLOT}}" >/dev/null 2>&1 || true
        fi
    done
fi

SYS_BLK="$(resolve_block "system${{SLOT}}")" || SYS_BLK="$(resolve_block "system")" || abort_install "Логический раздел system${{SLOT}} не найден в /dev/block/mapper! Используйте OrangeFox R11.1+ с lptools или fastbootd."
blockdev --setrw "$SYS_BLK" 2>/dev/null || true

if command -v blockdev >/dev/null 2>&1; then
    CUR_SYS_BYTES="$(blockdev --getsize64 "$SYS_BLK" 2>/dev/null || echo 0)"
    if [ "$CUR_SYS_BYTES" -gt 0 ] && [ "$CUR_SYS_BYTES" -lt "$SYSTEM_RAW_BYTES" ]; then
        abort_install "Размер system${{SLOT}} ($CUR_SYS_BYTES байт) меньше образа ($SYSTEM_RAW_BYTES байт), а lptools отсутствует в этом рекавери! Прошейте через OrangeFox или flash_windows.ps1."
    fi
fi

# ------------------------------------------------------------------------------
# 6. Flash system_<slot> via simg2img (sparse) or dd (raw)
# ------------------------------------------------------------------------------
set_progress 0.72
draw_bar 72 "Прошивка OxygenOS 12.1 / RealmeUI 3.0 в system${{SLOT}}..."
ui_print "  -> Целевой блок : $SYS_BLK"
ui_print "  -> Размер образа: $((SYSTEM_RAW_BYTES / 1048576)) МиБ (sparse=$SYSTEM_IS_SPARSE)"

if [ "$SYSTEM_IS_SPARSE" = "1" ]; then
    command -v simg2img >/dev/null 2>&1 || abort_install "В рекавери отсутствует simg2img для распаковки sparse system.img!"
    FLASH_OK=0
    if unzip -p "$ZIPFILE" system.img | simg2img /proc/self/fd/0 "$SYS_BLK" 2>/dev/null; then
        FLASH_OK=1
    else
        ui_print "  -> Прямой поток simg2img не поддерживается бинарником рекавери; распаковка через буфер..."
        STAGE_SIMG=""
        DATA_FREE_KB="$(df -Pk /data 2>/dev/null | awk 'NR==2 {{print $4}}' || echo 0)"
        TMP_FREE_KB="$(df -Pk /tmp 2>/dev/null | awk 'NR==2 {{print $4}}' || echo 0)"
        NEED_KB=$(( (SYSTEM_ARCHIVE_BYTES / 1024) + 32768 ))
        if [ "${{DATA_FREE_KB:-0}}" -gt "$NEED_KB" ]; then
            STAGE_SIMG="/data/.frost_tmp_sys.simg"
        elif [ "${{TMP_FREE_KB:-0}}" -gt "$NEED_KB" ]; then
            STAGE_SIMG="/tmp/.frost_tmp_sys.simg"
        else
            abort_install "Недостаточно места в /data и /tmp для буферизации sparse system.img ($NEED_KB KiB)!"
        fi
        unzip -p "$ZIPFILE" system.img > "$STAGE_SIMG" || abort_install "Ошибка распаковки system.img во временный буфер!"
        simg2img "$STAGE_SIMG" "$SYS_BLK" || abort_install "Ошибка записи simg2img -> $SYS_BLK!"
        rm -f "$STAGE_SIMG"
        FLASH_OK=1
    fi
    [ "$FLASH_OK" -eq 1 ] || abort_install "Не удалось прошить sparse system.img!"
else
    unzip -p "$ZIPFILE" system.img | dd of="$SYS_BLK" bs=4194304 conv=fsync 2>/dev/null || abort_install "Ошибка записи raw system.img в $SYS_BLK!"
fi

set_progress 0.90
draw_bar 90 "Проверка файловой системы system${{SLOT}} и синхронизация..."

if command -v e2fsck >/dev/null 2>&1; then
    e2fsck -fp "$SYS_BLK" >/dev/null 2>&1 || true
fi

# Optional clean-flash wipe if ZIP filename contains 'wipe' or 'clean', or /tmp/.frost_wipe exists
ZIP_LOWER="$(basename "$ZIPFILE" | tr '[:upper:]' '[:lower:]')"
case "$ZIP_LOWER" in
    *wipe*|*clean*) DO_WIPE=1 ;;
    *)              DO_WIPE=0 ;;
esac
[ -f /tmp/.frost_wipe ] && DO_WIPE=1

if [ "$DO_WIPE" -eq 1 ]; then
    draw_bar 95 "Выполняется очистка /metadata и /data (с сохранением /data/media)..."
    META_BLK="$(resolve_block metadata || true)"
    if [ -n "$META_BLK" ] && command -v mke2fs >/dev/null 2>&1; then
        umount /metadata 2>/dev/null || true
        mke2fs -t ext4 -F "$META_BLK" >/dev/null 2>&1 || true
    fi
    if mountpoint -q /data 2>/dev/null || mount /data 2>/dev/null; then
        for item in /data/* /data/.*; do
            base="$(basename "$item")"
            case "$base" in
                .|..|media|lost+found) continue ;;
            esac
            rm -rf "$item" 2>/dev/null || true
        done
    fi
fi

if command -v bootctl >/dev/null 2>&1; then
    if [ "$SLOT" = "_a" ]; then
        bootctl set-active-boot-slot 0 >/dev/null 2>&1 || true
    else
        bootctl set-active-boot-slot 1 >/dev/null 2>&1 || true
    fi
fi

sync
set_progress 1.00
draw_bar 100 "Готово! Прошивка успешно установлена в слот ${{SLOT}}."

ui_print "================================================"
ui_print " [OK] FROST FORGE ($FORGE_PROFILE) УСТАНОВЛЕН!"
ui_print "  * Слот загрузки : $SLOT (сток /vendor сохранен)"
ui_print "  * Root и защита : KernelSU-Next + SUSFS v2.4.0"
ui_print "  * Для чистой установки при переходе с MIUI"
ui_print "    выполните Format Data (yes) перед перезагрузкой."
ui_print "================================================"
exit 0
"""
    return script.replace("\r\n", "\n").replace("\r", "\n")


def _write_zip_text_entry(zf: zipfile.ZipFile, arcname: str, text: str, mode: int = 0o644) -> None:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    zinfo = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
    zinfo.compress_type = zipfile.ZIP_DEFLATED
    zinfo.create_system = 3  # Unix
    zinfo.external_attr = ((0o100000 | mode) & 0xFFFF) << 16
    zf.writestr(zinfo, normalized)


def _write_zip_file_streamed(
    zf: zipfile.ZipFile,
    src_path: Path,
    arcname: str,
    compress_type: int = zipfile.ZIP_DEFLATED,
    mode: int = 0o644,
) -> None:
    zinfo = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
    zinfo.compress_type = compress_type
    zinfo.create_system = 3  # Unix
    zinfo.external_attr = ((0o100000 | mode) & 0xFFFF) << 16
    zinfo.file_size = src_path.stat().st_size

    with open(src_path, "rb") as src_fh, zf.open(zinfo, "w", force_zip64=True) as dst_fh:
        shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)


def resolve_boot_payload(out_dir: Path) -> Tuple[str, str, Path]:
    """
    Locates either repacked out/boot.img (preferred) or compiled kernel Image.gz.
    Returns (payload_mode, zip_arcname, host_path).
    """
    boot_img = out_dir / "boot.img"
    if boot_img.is_file():
        return "boot_img", "boot.img", boot_img

    for candidate in (out_dir / "kernel" / "Image.gz", out_dir / "Image.gz"):
        if candidate.is_file():
            return "kernel_gz", "Image.gz", candidate

    raise FileNotFoundError(
        f"Neither {boot_img} nor {out_dir / 'kernel' / 'Image.gz'} found in --out-dir ({out_dir})"
    )


def ensure_vbmeta_image(out_dir: Path) -> Path:
    vbmeta_path = out_dir / "vbmeta.img"
    if vbmeta_path.is_file() and vbmeta_path.stat().st_size >= 256:
        return vbmeta_path

    log_info(f"vbmeta.img not present in {out_dir}; generating spec-compliant AVB 2.0 disabled vbmeta.img...")
    vbmeta_path.parent.mkdir(parents=True, exist_ok=True)
    vbmeta_path.write_bytes(build_disabled_vbmeta_bytes())
    return vbmeta_path


def build_twrp_zip(out_dir: Path, dist_dir: Path, profile: str) -> Path:
    env = load_frost_env()
    part_spec = load_partition_spec()

    system_img = out_dir / "system.img"
    if not system_img.is_file():
        raise FileNotFoundError(f"Compiled system.img not found at {system_img}")

    boot_mode, boot_arcname, boot_src = resolve_boot_payload(out_dir)
    vbmeta_src = ensure_vbmeta_image(out_dir)

    is_sparse, system_raw_bytes = inspect_system_image(system_img)
    system_archive_bytes = system_img.stat().st_size

    max_sys_bytes = int(
        env.get(
            "FROST_SYSTEM_IMAGE_MAX_BYTES",
            str(part_spec.get("super_partition", {}).get("target_system_max_bytes", 3750000000)),
        )
    )
    if system_raw_bytes > max_sys_bytes:
        log_warn(
            f"system.img raw size ({system_raw_bytes} B) exceeds recommended frost budget ({max_sys_bytes} B)!"
        )

    # Add 32 MiB safety margin rounded up to 4 MiB extent alignment for lptools resize
    system_lp_bytes = align_up(system_raw_bytes + (32 * 1024 * 1024), ALIGN_4M)
    slot_budget = int(env.get("FROST_SLOT_GROUP_MAX_BYTES", "4650000000"))
    if system_lp_bytes > slot_budget:
        system_lp_bytes = align_up(system_raw_bytes, ALIGN_4M)

    log_info(f"Computing payload SHA-256 digests for profile '{profile}'...")
    sha_system = sha256_file(system_img)
    sha_boot = sha256_file(boot_src)
    sha_vbmeta = sha256_file(vbmeta_src)

    build_stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    manifest_env = "\n".join(
        [
            "# FROST FORGE — Embedded TWRP/OrangeFox Installer Metadata",
            f'FORGE_PROFILE="{profile}"',
            f'FORGE_BUILD_STAMP="{build_stamp}"',
            f'TARGET_DEVICE="{env.get("DEVICE_CODENAME", "frost")}"',
            f'BOOT_PAYLOAD_MODE="{boot_mode}"',
            f'BOOT_ENTRY_NAME="{boot_arcname}"',
            f'SHA256_VBMETA="{sha_vbmeta}"',
            f'SHA256_BOOT="{sha_boot}"',
            f'SHA256_SYSTEM="{sha_system}"',
            f'SYSTEM_IS_SPARSE="{1 if is_sparse else 0}"',
            f'SYSTEM_ARCHIVE_BYTES="{system_archive_bytes}"',
            f'SYSTEM_RAW_BYTES="{system_raw_bytes}"',
            f'SYSTEM_LP_BYTES="{system_lp_bytes}"',
            "",
        ]
    )

    update_binary_sh = render_update_binary(env, part_spec)
    updater_script = "#MAGISK\n"

    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"FrostForge-TWRP-{profile}.zip"
    zip_path = dist_dir / zip_name

    log_info(f"Packaging TWRP/OrangeFox installer -> {zip_path} ...")
    with zipfile.ZipFile(zip_path, mode="w", allowZip64=True) as zf:
        _write_zip_text_entry(
            zf, "META-INF/com/google/android/update-binary", update_binary_sh, mode=0o755
        )
        _write_zip_text_entry(
            zf, "META-INF/com/google/android/updater-script", updater_script, mode=0o644
        )
        _write_zip_text_entry(zf, "install_manifest.env", manifest_env, mode=0o644)
        _write_zip_file_streamed(zf, vbmeta_src, "vbmeta.img", compress_type=zipfile.ZIP_DEFLATED)
        _write_zip_file_streamed(zf, boot_src, boot_arcname, compress_type=zipfile.ZIP_DEFLATED)
        # Sparse images compress rapidly with Deflate; already-compressed huge blobs still stream safely
        _write_zip_file_streamed(zf, system_img, "system.img", compress_type=zipfile.ZIP_DEFLATED)

    zip_sha = sha256_file(zip_path)
    write_text_lf(dist_dir / f"{zip_name}.sha256", f"{zip_sha}  {zip_name}\n")

    report = {
        "zip_name": zip_name,
        "zip_path": str(zip_path),
        "zip_size_bytes": zip_path.stat().st_size,
        "zip_sha256": zip_sha,
        "profile": profile,
        "device": env.get("DEVICE_CODENAME", "frost"),
        "boot_payload_mode": boot_mode,
        "boot_entry": boot_arcname,
        "system_is_sparse": is_sparse,
        "system_raw_bytes": system_raw_bytes,
        "system_lp_bytes": system_lp_bytes,
        "payload_hashes": {
            "system.img": sha_system,
            boot_arcname: sha_boot,
            "vbmeta.img": sha_vbmeta,
        },
    }
    write_text_lf(dist_dir / f"twrp_manifest_{profile}.json", json.dumps(report, indent=2) + "\n")
    log_info(f"Built {zip_name} ({zip_path.stat().st_size} bytes, SHA256={zip_sha[:16]}...)")
    return zip_path


def verify_twrp_zip(zip_path: Path) -> Dict[str, object]:
    """
    Validates the structure, Unix permissions, LF discipline, AVB header, and
    required frost/A-B/lptools/Russian progress logic inside a TWRP installer ZIP.
    """
    if not zip_path.is_file():
        raise AssertionError(f"ZIP file does not exist: {zip_path}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        required = {
            "META-INF/com/google/android/update-binary",
            "META-INF/com/google/android/updater-script",
            "install_manifest.env",
            "vbmeta.img",
            "system.img",
        }
        missing = required - names
        if missing:
            raise AssertionError(f"Missing required entries in TWRP ZIP: {sorted(missing)}")

        if "boot.img" not in names and "Image.gz" not in names:
            raise AssertionError("Neither boot.img nor Image.gz present in TWRP ZIP")

        ub_info = zf.getinfo("META-INF/com/google/android/update-binary")
        ub_mode = (ub_info.external_attr >> 16) & 0o777
        if ub_mode != 0o755:
            raise AssertionError(f"update-binary must have Unix mode 0755, got {oct(ub_mode)}")

        ub_bytes = zf.read("META-INF/com/google/android/update-binary")
        if b"\r" in ub_bytes:
            raise AssertionError("CRLF bytes detected in META-INF/com/google/android/update-binary")
        ub_text = ub_bytes.decode("utf-8")

        us_bytes = zf.read("META-INF/com/google/android/updater-script")
        if us_bytes != b"#MAGISK\n":
            raise AssertionError(f"Unexpected updater-script content: {us_bytes!r}")

        manifest_bytes = zf.read("install_manifest.env")
        if b"\r" in manifest_bytes:
            raise AssertionError("CRLF bytes detected in install_manifest.env")
        manifest_text = manifest_bytes.decode("utf-8")

        vb_bytes = zf.read("vbmeta.img")
        if len(vb_bytes) < 256 or vb_bytes[:4] != AVB_MAGIC:
            raise AssertionError("Invalid AVB0 magic in packaged vbmeta.img")
        vb_flags = struct.unpack(">I", vb_bytes[120:124])[0]
        if vb_flags != AVB_FLAGS_DISABLED:
            raise AssertionError(f"Expected vbmeta flags == {AVB_FLAGS_DISABLED}, got {vb_flags}")

        # Verify critical update-binary features
        expected_tokens: List[str] = [
            "#!/sbin/sh",
            "ro.product.device",
            "ro.build.product",
            "frost",
            "ro.boot.slot_suffix",
            "_a",
            "_b",
            "vbmeta${SLOT}",
            "boot${SLOT}",
            "lptools",
            "blockdev",
            "simg2img",
            "system${SLOT}",
            "draw_bar",
            "set_progress",
            "Прошивка",
        ]
        for tok in expected_tokens:
            if tok not in ub_text:
                raise AssertionError(f"update-binary is missing required logic token: {tok!r}")

        # Verify embedded SHA-256 digests match packaged files
        sys_sha = hashlib.sha256(zf.read("system.img")).hexdigest().lower()
        if f'SHA256_SYSTEM="{sys_sha}"' not in manifest_text:
            raise AssertionError("SHA256_SYSTEM in install_manifest.env does not match packaged system.img")

    # Optional POSIX shell syntax check if sh is present on host (Linux VDS / CI)
    sh_bin = shutil.which("sh")
    if sh_bin and os.name != "nt":
        with tempfile.TemporaryDirectory(prefix="frost_ub_chk_") as tmpd:
            ub_file = Path(tmpd) / "update-binary"
            ub_file.write_bytes(ub_bytes)
            subprocess.run([sh_bin, "-n", str(ub_file)], check=True)

    return {
        "verified": True,
        "zip_path": str(zip_path),
        "entries": sorted(names),
        "update_binary_mode": oct(ub_mode),
        "vbmeta_flags": vb_flags,
    }


def _create_synthetic_sparse_image(dest: Path, block_size: int = 4096, total_blocks: int = 16384) -> None:
    """
    Creates a valid 64 MiB logical Android sparse image (~4 KiB on disk):
    Chunk 1: 1 RAW block (4096 bytes)
    Chunk 2: (total_blocks - 1) DONT_CARE blocks
    """
    file_hdr = struct.pack(
        "<IHHHHIIII",
        SPARSE_HEADER_MAGIC,
        1,              # major_version
        0,              # minor_version
        28,             # file_hdr_sz
        12,             # chunk_hdr_sz
        block_size,     # blk_sz
        total_blocks,   # total_blks (16384 * 4096 = 64 MiB)
        2,              # total_chunks
        0,              # image_checksum
    )
    raw_block = b"FROST_SPARSE_EXT4_TEST_BLOCK".ljust(block_size, b"\x00")
    chunk1 = struct.pack("<HHII", SPARSE_CHUNK_RAW, 0, 1, 12 + block_size) + raw_block
    chunk2 = struct.pack("<HHII", SPARSE_CHUNK_DONT_CARE, 0, total_blocks - 1, 12)
    dest.write_bytes(file_hdr + chunk1 + chunk2)


def _create_synthetic_boot_v3_image(dest: Path) -> None:
    """
    Creates a synthetic Android Boot Image Header v3 (ANDROID! magic, header_version=3).
    """
    kernel_payload = b"\x1f\x8b\x08\x00FROST_SYNTHETIC_KERNEL_GZ"
    ramdisk_payload = b"\x02\x21\x4c\x18FROST_SYNTHETIC_LZ4_LEGACY_RAMDISK"
    hdr = struct.pack(
        "<8sIIII",
        b"ANDROID!",
        len(kernel_payload),
        len(ramdisk_payload),
        0,     # os_version
        1580,  # header_size for v3
    )
    hdr = hdr + (b"\x00" * 16) + struct.pack("<I", 3)  # reserved[4] + header_version=3
    page0 = hdr.ljust(4096, b"\x00")
    page1 = kernel_payload.ljust(4096, b"\x00")
    page2 = ramdisk_payload.ljust(4096, b"\x00")
    dest.write_bytes(page0 + page1 + page2)


def run_self_test() -> Dict[str, object]:
    log_info("Running make_twrp_zip.py --self-test ...")
    with tempfile.TemporaryDirectory(prefix="frost_twrp_selftest_") as tmp_root:
        root = Path(tmp_root)
        out_dir = root / "out"
        dist_dir = root / "dist"
        out_dir.mkdir(parents=True, exist_ok=True)

        _create_synthetic_sparse_image(out_dir / "system.img", block_size=4096, total_blocks=16384)
        _create_synthetic_boot_v3_image(out_dir / "boot.img")

        is_sparse, raw_sz = inspect_system_image(out_dir / "system.img")
        if not is_sparse or raw_sz != 64 * 1024 * 1024:
            raise AssertionError(f"Sparse parser mismatch: is_sparse={is_sparse}, raw_sz={raw_sz}")

        zip_path = build_twrp_zip(out_dir=out_dir, dist_dir=dist_dir, profile="selftest_realmeui3")
        res = verify_twrp_zip(zip_path)

        # Also test kernel Image.gz fallback path (when out/boot.img is absent)
        out_dir_kern = root / "out_kern_only"
        dist_dir_kern = root / "dist_kern_only"
        (out_dir_kern / "kernel").mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_dir / "system.img", out_dir_kern / "system.img")
        (out_dir_kern / "kernel" / "Image.gz").write_bytes(b"\x1f\x8b\x08\x00SYNTHETIC_IMAGE_GZ")

        zip_kern = build_twrp_zip(out_dir=out_dir_kern, dist_dir=dist_dir_kern, profile="selftest_kern")
        res_kern = verify_twrp_zip(zip_kern)
        if "Image.gz" not in res_kern["entries"]:
            raise AssertionError("Expected Image.gz fallback entry when boot.img is absent")

    log_info("SELF-TEST PASSED: TWRP/OrangeFox installer ZIP structure, permissions, and AVB0 verified.")
    return res


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    env = load_frost_env()
    default_profile = env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max")
    default_out = REPO_ROOT / env.get("FORGE_OUT_DIR", "out")
    default_dist = REPO_ROOT / env.get("FORGE_DIST_DIR", "dist")

    parser = argparse.ArgumentParser(
        description="Build flashable TWRP / OrangeFox Recovery ZIP for POCO C40 (frost)"
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=default_out,
        help="Input build directory containing system.img, boot.img / kernel/Image.gz, vbmeta.img",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=default_dist,
        help="Destination release directory for FrostForge-TWRP-<profile>.zip",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=default_profile,
        help=f"ROM donor profile name (default: {default_profile})",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Generate synthetic TWRP installer ZIPs in a temp directory and verify structure",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.self_test:
        run_self_test()
        return 0

    zip_path = build_twrp_zip(
        out_dir=args.out_dir.resolve(),
        dist_dir=args.dist_dir.resolve(),
        profile=args.profile,
    )
    verify_twrp_zip(zip_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
