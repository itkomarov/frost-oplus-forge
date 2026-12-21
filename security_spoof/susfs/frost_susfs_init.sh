#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — SUSFS v2.4.0 & Verified Boot Green Spoofer
# Target  : Xiaomi POCO C40 (frost / JLQ JR510)
# Stock   : MIUI 13 Android 11 (V13.0.17.0.RGFRUXM), Kernel 5.4.219-qgki
# Purpose : Configures SUSFS v2.4.0 kernel stealth hooks + resetprop Verified
#           Boot green state so banking apps (Mir Pay, Sber, T-Bank, Gosuslugi)
#           and anti-cheat engines see an unmodified, locked stock device.
# ==============================================================================

STAGE="${1:-all}"

# Respect runtime master switch (enabled by default)
STEALTH_ENABLE="$(getprop persist.frost.stealth.enable 2>/dev/null)"
if [ "$STEALTH_ENABLE" = "0" ] || [ "$STEALTH_ENABLE" = "false" ]; then
    exit 0
fi

STOCK_UNAME_RELEASE="$(getprop persist.frost.stealth.uname_release 2>/dev/null)"
[ -z "$STOCK_UNAME_RELEASE" ] && STOCK_UNAME_RELEASE="5.4.219-qgki-gd82c580f1a2b"

STOCK_UNAME_VERSION="$(getprop persist.frost.stealth.uname_version 2>/dev/null)"
[ -z "$STOCK_UNAME_VERSION" ] && STOCK_UNAME_VERSION="#1 SMP PREEMPT Thu Nov 17 18:24:12 UTC 2022"

CERTIFIED_FINGERPRINT="POCO/frost_ru/frost:11/RKQ1.211001.001/V13.0.17.0.RGFRUXM:user/release-keys"
CERTIFIED_DESC="frost_ru-user 11 RKQ1.211001.001 V13.0.17.0.RGFRUXM release-keys"

export PATH="/data/adb/ksu/bin:/data/adb/ap/bin:/data/adb/magisk:/system/bin:/system/xbin:/vendor/bin:$PATH"

# Locate ksu_susfs userspace control binary
SUSFS_BIN=""
for candidate in \
    /data/adb/ksu/bin/ksu_susfs \
    /system/bin/ksu_susfs \
    /system/xbin/ksu_susfs \
    /data/adb/modules/frost_stealth_guard/bin/ksu_susfs; do
    if [ -x "$candidate" ]; then
        SUSFS_BIN="$candidate"
        break
    fi
done

# Locate resetprop binary (KernelSU-Next ksud / Magisk / system fallback)
RESETPROP_BIN=""
for candidate in \
    /data/adb/ksu/bin/resetprop \
    /system/bin/resetprop \
    /system/xbin/resetprop \
    /data/adb/magisk/resetprop \
    /sbin/resetprop; do
    if [ -x "$candidate" ]; then
        RESETPROP_BIN="$candidate"
        break
    fi
done
if [ -z "$RESETPROP_BIN" ] && command -v resetprop >/dev/null 2>&1; then
    RESETPROP_BIN="$(command -v resetprop)"
fi

# Safe wrapper around resetprop (-n updates property area without triggering init rules)
spoof_prop() {
    prop_name="$1"
    prop_val="$2"
    [ -z "$prop_name" ] && return 0

    current_val="$(getprop "$prop_name" 2>/dev/null)"
    if [ "$current_val" = "$prop_val" ]; then
        return 0
    fi

    if [ -n "$RESETPROP_BIN" ]; then
        "$RESETPROP_BIN" -n "$prop_name" "$prop_val" >/dev/null 2>&1 || \
            "$RESETPROP_BIN" "$prop_name" "$prop_val" >/dev/null 2>&1 || true
    else
        # Fallback for writable sys.*/persist.* properties when rootless
        case "$prop_name" in
            ro.*) ;;
            *) setprop "$prop_name" "$prop_val" >/dev/null 2>&1 || true ;;
        esac
    fi
}

# Safe wrapper around ksu_susfs subcommands
susfs_call() {
    [ -z "$SUSFS_BIN" ] && return 1
    "$SUSFS_BIN" "$@" >/dev/null 2>&1
}

susfs_hide_path() {
    target_path="$1"
    [ -z "$SUSFS_BIN" ] || [ -z "$target_path" ] && return 0
    if [ -e "$target_path" ] || [ -L "$target_path" ]; then
        susfs_call add_sus_path "$target_path" || true
    fi
}

susfs_hide_path_loop() {
    target_path="$1"
    [ -z "$SUSFS_BIN" ] || [ -z "$target_path" ] && return 0
    if [ -e "$target_path" ] || [ -L "$target_path" ]; then
        susfs_call add_sus_path_loop "$target_path" || \
            susfs_call add_sus_path "$target_path" || true
    fi
}

susfs_hide_mount() {
    mnt_path="$1"
    [ -z "$SUSFS_BIN" ] || [ -z "$mnt_path" ] && return 0
    if [ -e "$mnt_path" ] || grep -Fq " $mnt_path " /proc/mounts 2>/dev/null; then
        susfs_call add_sus_mount "$mnt_path" || true
        susfs_call add_try_umount "$mnt_path" 1 || true
    fi
}

# Sanitize /proc/cmdline into a verified-green locked bootloader command line
configure_susfs_cmdline_and_uname() {
    [ -z "$SUSFS_BIN" ] && return 0

    # Silence kernel SUSFS debug printk and spoof SELinux AVC audit checks
    susfs_call enable_log 0 || true
    susfs_call enable_avc_log_spoofing 1 || true

    # Spoof uname syscall release & version so /proc/version matches stock frost MIUI 13
    susfs_call set_uname "$STOCK_UNAME_RELEASE" "$STOCK_UNAME_VERSION" || \
        susfs_call set_uname "$STOCK_UNAME_RELEASE" "default" || true

    # Build sanitized single-line /proc/cmdline payload in a root-only tmpfs/adb location
    CMDLINE_STAGE_DIR="/mnt/frost_hal"
    if [ ! -d "$CMDLINE_STAGE_DIR" ]; then
        if [ -d "/data/adb/ksu" ]; then
            CMDLINE_STAGE_DIR="/data/adb/ksu"
        else
            CMDLINE_STAGE_DIR="/dev"
        fi
    fi
    FAKE_CMDLINE_FILE="${CMDLINE_STAGE_DIR}/.frost_susfs_cmdline"

    if [ -r /proc/cmdline ]; then
        RAW_CMDLINE="$(tr '\n' ' ' < /proc/cmdline)"
        CLEAN_CMDLINE=""
        HAS_VBSTATE=0
        HAS_FLASH_LOCKED=0
        HAS_VBMETA_STATE=0
        HAS_VERITY_MODE=0
        HAS_WARRANTY=0

        for tok in $RAW_CMDLINE; do
            case "$tok" in
                androidboot.verifiedbootstate=*)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.verifiedbootstate=green"
                    HAS_VBSTATE=1
                    ;;
                androidboot.flash.locked=*)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.flash.locked=1"
                    HAS_FLASH_LOCKED=1
                    ;;
                androidboot.vbmeta.device_state=*)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.vbmeta.device_state=locked"
                    HAS_VBMETA_STATE=1
                    ;;
                androidboot.veritymode=*)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.veritymode=enforcing"
                    HAS_VERITY_MODE=1
                    ;;
                androidboot.warranty_bit=*)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.warranty_bit=0"
                    HAS_WARRANTY=1
                    ;;
                androidboot.selinux=*)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.selinux=enforcing"
                    ;;
                androidboot.debuggable=*)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.debuggable=0"
                    ;;
                skip_override|printk.devkmsg=on|ksu.*|kernelsu.*|magisk.*)
                    # Strip custom ramdisk / root debug tokens from visible cmdline
                    ;;
                *)
                    CLEAN_CMDLINE="${CLEAN_CMDLINE} ${tok}"
                    ;;
            esac
        done

        [ "$HAS_VBSTATE" -eq 0 ] && CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.verifiedbootstate=green"
        [ "$HAS_FLASH_LOCKED" -eq 0 ] && CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.flash.locked=1"
        [ "$HAS_VBMETA_STATE" -eq 0 ] && CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.vbmeta.device_state=locked"
        [ "$HAS_VERITY_MODE" -eq 0 ] && CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.veritymode=enforcing"
        [ "$HAS_WARRANTY" -eq 0 ] && CLEAN_CMDLINE="${CLEAN_CMDLINE} androidboot.warranty_bit=0"

        CLEAN_CMDLINE="${CLEAN_CMDLINE# }"
        umask 077
        printf '%s' "$CLEAN_CMDLINE" > "$FAKE_CMDLINE_FILE" 2>/dev/null
        chmod 0600 "$FAKE_CMDLINE_FILE" 2>/dev/null || true
        chown 0:0 "$FAKE_CMDLINE_FILE" 2>/dev/null || true

        susfs_call set_cmdline_or_bootconfig "$FAKE_CMDLINE_FILE" || true
        susfs_hide_path "$FAKE_CMDLINE_FILE"
    fi
}

# Register SUSFS v2.4.0 path & mount cloaking for non-root Zygote app UIDs
configure_susfs_mounts_and_paths() {
    [ -z "$SUSFS_BIN" ] && return 0

    # SUSFS v2.4.0 global mount-table cloak for non-SU processes
    susfs_call hide_sus_mnts_for_non_su_procs 1 || true

    # Custom HAL & treble bind-mounts (never hide /my_* RRO resource mounts needed by UI)
    for mnt_target in \
        /mnt/frost_hal \
        /mnt/phh \
        /dev/phh \
        /data/adb/modules \
        /debug_ramdisk \
        /vendor/lib64/libhubconnection.so \
        /vendor/etc/bluetooth_qti_audio_policy_configuration.xml; do
        susfs_hide_mount "$mnt_target"
    done

    # Static ROM / recovery / root-artifact paths hidden from non-root user apps
    for sus_target in \
        /system/addon.d \
        /system/product/addon.d \
        /system/system_ext/addon.d \
        /product/addon.d \
        /system_ext/addon.d \
        /mnt/frost_hal \
        /mnt/phh \
        /dev/phh \
        /system/etc/ksu_modules \
        /system/bin/frost_susfs_init.sh \
        /system/bin/ksu_susfs \
        /system/xbin/ksu_susfs \
        /cache/recovery \
        /tmp/recovery.log \
        /sbin/.magisk \
        /dev/.magisk; do
        susfs_hide_path "$sus_target"
    done

    # Recovery & root folders on FBE internal storage (loop variant handles FUSE/sdcardfs rebinds)
    for dynamic_target in \
        /sdcard/TWRP \
        /storage/emulated/0/TWRP \
        /data/media/0/TWRP \
        /sdcard/Fox \
        /storage/emulated/0/Fox \
        /data/media/0/Fox \
        /sdcard/OrangeFox \
        /storage/emulated/0/OrangeFox \
        /data/media/0/OrangeFox; do
        susfs_hide_path_loop "$dynamic_target"
    done
}

# Apply Verified Boot Green & Release-Keys property profile
apply_verified_boot_props() {
    spoof_prop ro.boot.verifiedbootstate green
    spoof_prop ro.boot.flash.locked 1
    spoof_prop ro.boot.vbmeta.device_state locked
    spoof_prop ro.boot.veritymode enforcing
    spoof_prop ro.boot.vbmeta.invalidate_on_error yes
    spoof_prop ro.boot.vbmeta.avb_version 1.0
    spoof_prop ro.warranty_bit 0
    spoof_prop ro.boot.warranty_bit 0
    spoof_prop vendor.boot.vbmeta.device_state locked
    spoof_prop vendor.boot.verifiedbootstate green
    spoof_prop ro.boot.selinux enforcing
    spoof_prop ro.build.selinux 1
    spoof_prop sys.oem_unlock_allowed 0

    spoof_prop ro.secure 1
    spoof_prop ro.adb.secure 1
    spoof_prop ro.build.type user
    spoof_prop ro.system.build.type user
    spoof_prop ro.system_ext.build.type user
    spoof_prop ro.product.build.type user
    spoof_prop ro.odm.build.type user
    spoof_prop ro.vendor.build.type user

    spoof_prop ro.build.tags release-keys
    spoof_prop ro.system.build.tags release-keys
    spoof_prop ro.system_ext.build.tags release-keys
    spoof_prop ro.product.build.tags release-keys
    spoof_prop ro.odm.build.tags release-keys
    spoof_prop ro.vendor.build.tags release-keys

    # Ensure certified POCO C40 Global/RU Play Integrity fingerprint alignment
    spoof_prop ro.build.fingerprint "$CERTIFIED_FINGERPRINT"
    spoof_prop ro.system.build.fingerprint "$CERTIFIED_FINGERPRINT"
    spoof_prop ro.system_ext.build.fingerprint "$CERTIFIED_FINGERPRINT"
    spoof_prop ro.product.build.fingerprint "$CERTIFIED_FINGERPRINT"
    spoof_prop ro.odm.build.fingerprint "$CERTIFIED_FINGERPRINT"
    spoof_prop ro.bootimage.build.fingerprint "$CERTIFIED_FINGERPRINT"
    spoof_prop ro.vendor.build.fingerprint "$CERTIFIED_FINGERPRINT"
    spoof_prop ro.build.description "$CERTIFIED_DESC"
    spoof_prop ro.build.flavor "frost_ru-user"

    # Scrub engineering / emulator / root leak properties if present
    if [ -n "$RESETPROP_BIN" ]; then
        for leak_key in \
            service.adb.root \
            persist.sys.root_access \
            ro.lineage.version \
            ro.lineage.display.version \
            ro.modversion; do
            if [ -n "$(getprop "$leak_key" 2>/dev/null)" ]; then
                "$RESETPROP_BIN" --delete "$leak_key" >/dev/null 2>&1 || \
                    "$RESETPROP_BIN" -d "$leak_key" >/dev/null 2>&1 || true
            fi
        done
    fi
}

# Apply ro.debuggable=0 after adbd initialization so ADB keeps working while apps see user build
apply_post_adb_debuggable_cloak() {
    KEEP_DEBUGGABLE="$(getprop persist.frost.stealth.keep_debuggable 2>/dev/null)"
    if [ "$KEEP_DEBUGGABLE" = "1" ] || [ "$KEEP_DEBUGGABLE" = "true" ]; then
        return 0
    fi
    spoof_prop ro.debuggable 0
    spoof_prop ro.secure 1
    spoof_prop ro.adb.secure 1
}

# Stage frost_stealth_guard.zip into KernelSU-Next on first rooted boot if not yet installed
auto_enroll_ksu_module() {
    AUTO_MOD="$(getprop persist.frost.stealth.auto_module 2>/dev/null)"
    if [ "$AUTO_MOD" = "0" ] || [ "$AUTO_MOD" = "false" ]; then
        return 0
    fi
    MOD_ZIP="/system/etc/ksu_modules/frost_stealth_guard.zip"
    KSUD_BIN="/data/adb/ksu/bin/ksud"
    if [ -f "$MOD_ZIP" ] && [ -x "$KSUD_BIN" ] && [ -d "/data/adb/ksu" ]; then
        if [ ! -d "/data/adb/modules/frost_stealth_guard" ] && \
           [ ! -d "/data/adb/modules_update/frost_stealth_guard" ]; then
            "$KSUD_BIN" module install "$MOD_ZIP" >/dev/null 2>&1 || true
        fi
    fi
}

case "$STAGE" in
    early|post-fs-data)
        configure_susfs_cmdline_and_uname
        apply_verified_boot_props
        configure_susfs_mounts_and_paths
        ;;
    post-adb)
        apply_post_adb_debuggable_cloak
        ;;
    late|boot_completed)
        configure_susfs_cmdline_and_uname
        apply_verified_boot_props
        apply_post_adb_debuggable_cloak
        configure_susfs_mounts_and_paths
        auto_enroll_ksu_module
        ;;
    all|*)
        configure_susfs_cmdline_and_uname
        apply_verified_boot_props
        apply_post_adb_debuggable_cloak
        configure_susfs_mounts_and_paths
        auto_enroll_ksu_module
        ;;
esac

exit 0
