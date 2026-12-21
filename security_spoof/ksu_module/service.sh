#!/system/bin/sh
# ==============================================================================
# Frost Stealth Guard — KernelSU-Next Late-Start Service Hook (POCO C40 / frost)
# Completes post-ADB ro.debuggable=0 cloaking and registers FBE-decrypted
# /sdcard/TWRP & OrangeFox SUSFS paths once Android boot completes.
# ==============================================================================

MODDIR="${0%/*}"
export PATH="/data/adb/ksu/bin:/data/adb/ap/bin:/data/adb/magisk:/system/bin:/system/xbin:/vendor/bin:$PATH"

STEALTH_ENABLE="$(getprop persist.frost.stealth.enable 2>/dev/null)"
if [ "$STEALTH_ENABLE" = "0" ] || [ "$STEALTH_ENABLE" = "false" ]; then
    exit 0
fi

# Wait for sys.boot_completed=1 (bounded to 120s so we never hang ksud)
WAIT_COUNT=0
while [ "$(getprop sys.boot_completed 2>/dev/null)" != "1" ] && [ "$WAIT_COUNT" -lt 60 ]; do
    sleep 2
    WAIT_COUNT=$((WAIT_COUNT + 1))
done

# Give FBE userdata / emulated storage mount 3 seconds to settle after unlock
WAIT_FBE=0
while [ ! -d /data/media/0 ] && [ "$WAIT_FBE" -lt 15 ]; do
    sleep 2
    WAIT_FBE=$((WAIT_FBE + 1))
done

if [ -x /system/bin/frost_susfs_init.sh ]; then
    /system/bin/sh /system/bin/frost_susfs_init.sh late
fi

SUSFS_BIN=""
for bin in /data/adb/ksu/bin/ksu_susfs /system/bin/ksu_susfs "$MODDIR/bin/ksu_susfs"; do
    if [ -x "$bin" ]; then
        SUSFS_BIN="$bin"
        break
    fi
done

RESETPROP_BIN=""
for bin in /data/adb/ksu/bin/resetprop /system/bin/resetprop /data/adb/magisk/resetprop; do
    if [ -x "$bin" ]; then
        RESETPROP_BIN="$bin"
        break
    fi
done
[ -z "$RESETPROP_BIN" ] && command -v resetprop >/dev/null 2>&1 && RESETPROP_BIN="$(command -v resetprop)"

# Post-ADB-init ro.debuggable=0 cloak (-n preserves active adbd daemon)
KEEP_DBG="$(getprop persist.frost.stealth.keep_debuggable 2>/dev/null)"
if [ "$KEEP_DBG" != "1" ] && [ "$KEEP_DBG" != "true" ] && [ -n "$RESETPROP_BIN" ]; then
    "$RESETPROP_BIN" -n ro.debuggable 0 >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n ro.secure 1 >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n ro.adb.secure 1 >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n ro.boot.verifiedbootstate green >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n ro.boot.flash.locked 1 >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n ro.boot.vbmeta.device_state locked >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n ro.boot.veritymode enforcing >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n ro.warranty_bit 0 >/dev/null 2>&1 || true
    "$RESETPROP_BIN" -n sys.oem_unlock_allowed 0 >/dev/null 2>&1 || true
fi

# Register post-decryption recovery folder & late HAL bind-mount stealth entries
if [ -n "$SUSFS_BIN" ]; then
    "$SUSFS_BIN" hide_sus_mnts_for_non_su_procs 1 >/dev/null 2>&1 || true

    for mnt in \
        /mnt/frost_hal \
        /mnt/phh \
        /vendor/lib64/libhubconnection.so \
        /vendor/etc/bluetooth_qti_audio_policy_configuration.xml; do
        if [ -e "$mnt" ] || grep -Fq " $mnt " /proc/mounts 2>/dev/null; then
            "$SUSFS_BIN" add_sus_mount "$mnt" >/dev/null 2>&1 || true
            "$SUSFS_BIN" add_try_umount "$mnt" 1 >/dev/null 2>&1 || true
        fi
    done

    for dyn_dir in \
        /sdcard/TWRP \
        /storage/emulated/0/TWRP \
        /data/media/0/TWRP \
        /sdcard/Fox \
        /storage/emulated/0/Fox \
        /data/media/0/Fox \
        /sdcard/OrangeFox \
        /storage/emulated/0/OrangeFox \
        /data/media/0/OrangeFox; do
        if [ -e "$dyn_dir" ] || [ -L "$dyn_dir" ]; then
            "$SUSFS_BIN" add_sus_path_loop "$dyn_dir" >/dev/null 2>&1 || \
                "$SUSFS_BIN" add_sus_path "$dyn_dir" >/dev/null 2>&1 || true
        fi
    done
fi

exit 0
