#!/system/bin/sh
# ==============================================================================
# Frost Stealth Guard — KernelSU-Next post-fs-data Hook (POCO C40 / frost)
# Runs before Zygote starts so banking & attestation services never observe
# unlocked bootloader, custom kernel uname, or custom bind-mounts.
# ==============================================================================

MODDIR="${0%/*}"
export PATH="/data/adb/ksu/bin:/data/adb/ap/bin:/data/adb/magisk:/system/bin:/system/xbin:/vendor/bin:$PATH"

STEALTH_ENABLE="$(getprop persist.frost.stealth.enable 2>/dev/null)"
if [ "$STEALTH_ENABLE" = "0" ] || [ "$STEALTH_ENABLE" = "false" ]; then
    exit 0
fi

# Delegate to system-integrated frost_susfs_init.sh when present
if [ -x /system/bin/frost_susfs_init.sh ]; then
    /system/bin/sh /system/bin/frost_susfs_init.sh early
fi

STOCK_UNAME_RELEASE="$(getprop persist.frost.stealth.uname_release 2>/dev/null)"
[ -z "$STOCK_UNAME_RELEASE" ] && STOCK_UNAME_RELEASE="5.4.219-qgki-gd82c580f1a2b"

STOCK_UNAME_VERSION="$(getprop persist.frost.stealth.uname_version 2>/dev/null)"
[ -z "$STOCK_UNAME_VERSION" ] && STOCK_UNAME_VERSION="#1 SMP PREEMPT Thu Nov 17 18:24:12 UTC 2022"

CERTIFIED_FP="POCO/frost_ru/frost:11/RKQ1.211001.001/V13.0.17.0.RGFRUXM:user/release-keys"
CERTIFIED_DESC="frost_ru-user 11 RKQ1.211001.001 V13.0.17.0.RGFRUXM release-keys"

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

rp_set() {
    [ -z "$RESETPROP_BIN" ] && return 0
    cur="$(getprop "$1" 2>/dev/null)"
    [ "$cur" = "$2" ] && return 0
    "$RESETPROP_BIN" -n "$1" "$2" >/dev/null 2>&1 || "$RESETPROP_BIN" "$1" "$2" >/dev/null 2>&1 || true
}

# 1. Standalone SUSFS v2.4.0 early kernel configuration
if [ -n "$SUSFS_BIN" ]; then
    "$SUSFS_BIN" enable_log 0 >/dev/null 2>&1 || true
    "$SUSFS_BIN" enable_avc_log_spoofing 1 >/dev/null 2>&1 || true
    "$SUSFS_BIN" set_uname "$STOCK_UNAME_RELEASE" "$STOCK_UNAME_VERSION" >/dev/null 2>&1 || \
        "$SUSFS_BIN" set_uname "$STOCK_UNAME_RELEASE" "default" >/dev/null 2>&1 || true
    "$SUSFS_BIN" hide_sus_mnts_for_non_su_procs 1 >/dev/null 2>&1 || true

    # Build sanitized /proc/cmdline payload inside /data/adb/ksu (0600 root:root)
    if [ -r /proc/cmdline ]; then
        CMDLINE_OUT="/data/adb/ksu/.frost_susfs_cmdline"
        [ ! -d /data/adb/ksu ] && CMDLINE_OUT="$MODDIR/.frost_susfs_cmdline"
        RAW_LINE="$(tr '\n' ' ' < /proc/cmdline)"
        OUT_LINE=""
        SEEN_VB=0
        SEEN_LOCK=0
        SEEN_DEVSTATE=0
        SEEN_VERITY=0
        SEEN_WARRANTY=0

        for param in $RAW_LINE; do
            case "$param" in
                androidboot.verifiedbootstate=*)
                    OUT_LINE="$OUT_LINE androidboot.verifiedbootstate=green"
                    SEEN_VB=1
                    ;;
                androidboot.flash.locked=*)
                    OUT_LINE="$OUT_LINE androidboot.flash.locked=1"
                    SEEN_LOCK=1
                    ;;
                androidboot.vbmeta.device_state=*)
                    OUT_LINE="$OUT_LINE androidboot.vbmeta.device_state=locked"
                    SEEN_DEVSTATE=1
                    ;;
                androidboot.veritymode=*)
                    OUT_LINE="$OUT_LINE androidboot.veritymode=enforcing"
                    SEEN_VERITY=1
                    ;;
                androidboot.warranty_bit=*)
                    OUT_LINE="$OUT_LINE androidboot.warranty_bit=0"
                    SEEN_WARRANTY=1
                    ;;
                androidboot.selinux=*)
                    OUT_LINE="$OUT_LINE androidboot.selinux=enforcing"
                    ;;
                androidboot.debuggable=*)
                    OUT_LINE="$OUT_LINE androidboot.debuggable=0"
                    ;;
                skip_override|printk.devkmsg=on|ksu.*|kernelsu.*|magisk.*)
                    ;;
                *)
                    OUT_LINE="$OUT_LINE $param"
                    ;;
            esac
        done

        [ "$SEEN_VB" -eq 0 ] && OUT_LINE="$OUT_LINE androidboot.verifiedbootstate=green"
        [ "$SEEN_LOCK" -eq 0 ] && OUT_LINE="$OUT_LINE androidboot.flash.locked=1"
        [ "$SEEN_DEVSTATE" -eq 0 ] && OUT_LINE="$OUT_LINE androidboot.vbmeta.device_state=locked"
        [ "$SEEN_VERITY" -eq 0 ] && OUT_LINE="$OUT_LINE androidboot.veritymode=enforcing"
        [ "$SEEN_WARRANTY" -eq 0 ] && OUT_LINE="$OUT_LINE androidboot.warranty_bit=0"

        umask 077
        printf '%s' "${OUT_LINE# }" > "$CMDLINE_OUT" 2>/dev/null
        chmod 0600 "$CMDLINE_OUT" 2>/dev/null || true
        "$SUSFS_BIN" set_cmdline_or_bootconfig "$CMDLINE_OUT" >/dev/null 2>&1 || true
        "$SUSFS_BIN" add_sus_path "$CMDLINE_OUT" >/dev/null 2>&1 || true
    fi

    for mnt in /mnt/frost_hal /mnt/phh /dev/phh /data/adb/modules /debug_ramdisk; do
        if [ -e "$mnt" ] || grep -Fq " $mnt " /proc/mounts 2>/dev/null; then
            "$SUSFS_BIN" add_sus_mount "$mnt" >/dev/null 2>&1 || true
            "$SUSFS_BIN" add_try_umount "$mnt" 1 >/dev/null 2>&1 || true
        fi
    done

    for p in /system/addon.d /product/addon.d /system_ext/addon.d /mnt/frost_hal /mnt/phh \
             /system/etc/ksu_modules /system/bin/frost_susfs_init.sh /cache/recovery; do
        [ -e "$p" ] && { "$SUSFS_BIN" add_sus_path "$p" >/dev/null 2>&1 || true; }
    done
fi

# 2. Standalone Verified Boot Green & Certified Fingerprint Alignment
rp_set ro.boot.verifiedbootstate green
rp_set ro.boot.flash.locked 1
rp_set ro.boot.vbmeta.device_state locked
rp_set ro.boot.veritymode enforcing
rp_set ro.boot.vbmeta.invalidate_on_error yes
rp_set ro.warranty_bit 0
rp_set ro.boot.warranty_bit 0
rp_set vendor.boot.vbmeta.device_state locked
rp_set vendor.boot.verifiedbootstate green
rp_set ro.boot.selinux enforcing
rp_set ro.build.selinux 1
rp_set sys.oem_unlock_allowed 0
rp_set ro.secure 1
rp_set ro.adb.secure 1
rp_set ro.build.type user
rp_set ro.build.tags release-keys
rp_set ro.build.fingerprint "$CERTIFIED_FP"
rp_set ro.system.build.fingerprint "$CERTIFIED_FP"
rp_set ro.system_ext.build.fingerprint "$CERTIFIED_FP"
rp_set ro.product.build.fingerprint "$CERTIFIED_FP"
rp_set ro.odm.build.fingerprint "$CERTIFIED_FP"
rp_set ro.bootimage.build.fingerprint "$CERTIFIED_FP"
rp_set ro.vendor.build.fingerprint "$CERTIFIED_FP"
rp_set ro.build.description "$CERTIFIED_DESC"
rp_set ro.build.flavor "frost_ru-user"

exit 0
