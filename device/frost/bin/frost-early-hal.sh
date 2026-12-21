#!/system/bin/sh
# shellcheck shell=sh
# ==============================================================================
# POCO C40 (frost / JLQ JR510) Early Vendor HAL Bind-Mount Fixer
# Runs on post-fs-data without modifying stock /vendor partition on eMMC:
#   1. Stages tmpfs at /mnt/frost_hal (rw,seclabel — executable for .so mmap).
#   2. Verifies stock /vendor/lib64/libhubconnection.so and patched
#      /system/etc/c40-sensors/libhubconnection-flush-fixed.so by SHA-256,
#      bind-mounts over /vendor/lib64/libhubconnection.so, and restarts
#      vendor.sensors-hal-2-1 to eliminate stuck sensor flush wakelocks.
#   3. Rewrites vendor bluetooth_qti_audio_policy_configuration.xml module name
#      from "bluetooth_qti" to "bluetooth" and bind-mounts it when stock
#      /vendor/lib/hw/audio.bluetooth.default.so is present so A2DP/SCO audio
#      works on non-MIUI Android 12 frameworks.
# ==============================================================================

set -u

FROST_HAL_TMPFS="/mnt/frost_hal"

STOCK_SENSOR_SO="/vendor/lib64/libhubconnection.so"
FIXED_SENSOR_SO="/system/etc/c40-sensors/libhubconnection-flush-fixed.so"
STAGED_SENSOR_SO="${FROST_HAL_TMPFS}/libhubconnection.so"
EXPECTED_STOCK_SENSOR_SHA="a18bb56643d952a8f61460c27158a6ffd1db9baa8be8a73820bc1856b50cd601"
EXPECTED_FIXED_SENSOR_SHA="63713863dbbf290fc7f39582617adea5bebb75bd63fe6392867c2581e62aad9d"

VENDOR_BT_POLICY="/vendor/etc/bluetooth_qti_audio_policy_configuration.xml"
FALLBACK_BT_POLICY="/system/etc/frost_hal/bluetooth_audio_policy_configuration_frost.xml"
STAGED_BT_POLICY="${FROST_HAL_TMPFS}/bluetooth_qti_audio_policy_configuration.xml"
VENDOR_BT_HAL_32="/vendor/lib/hw/audio.bluetooth.default.so"
VENDOR_BT_HAL_64="/vendor/lib64/hw/audio.bluetooth.default.so"

BACKLIGHT_MAX_NODE="/sys/class/leds/lcd-backlight/max_brightness"

log_msg() {
    if [ -w /dev/kmsg ]; then
        printf '<6>frost-early-hal: %s\n' "$*" > /dev/kmsg 2>/dev/null || true
    fi
    if command -v log >/dev/null 2>&1; then
        log -p i -t "frost-early-hal" "$*" 2>/dev/null || true
    fi
}

log_err() {
    if [ -w /dev/kmsg ]; then
        printf '<3>frost-early-hal: ERROR: %s\n' "$*" > /dev/kmsg 2>/dev/null || true
    fi
    if command -v log >/dev/null 2>&1; then
        log -p e -t "frost-early-hal" "$*" 2>/dev/null || true
    fi
}

sha256_lower() {
    if [ ! -r "$1" ]; then
        printf '%s' ""
        return 1
    fi
    sha256sum "$1" 2>/dev/null | cut -d' ' -f1 | tr 'A-F' 'a-f'
}

is_mounted_path() {
    grep -qs " $1 " /proc/mounts 2>/dev/null
}

ensure_hal_tmpfs() {
    mkdir -p "${FROST_HAL_TMPFS}" 2>/dev/null || true
    if ! is_mounted_path "${FROST_HAL_TMPFS}"; then
        # Do NOT pass noexec: vendor.sensors-hal-2-1 dlopen()s libhubconnection.so with PROT_EXEC.
        if ! mount -t tmpfs -o rw,seclabel,nosuid,nodev,mode=0755,uid=0,gid=0,size=8M tmpfs "${FROST_HAL_TMPFS}" 2>/dev/null; then
            mount -t tmpfs -o rw,mode=0755,uid=0,gid=0,size=8M tmpfs "${FROST_HAL_TMPFS}" || {
                log_err "Failed to mount tmpfs at ${FROST_HAL_TMPFS}"
                return 1
            }
        fi
    fi
    chmod 0755 "${FROST_HAL_TMPFS}" 2>/dev/null || true
    return 0
}

apply_sensor_flush_fix() {
    if [ ! -f "${STOCK_SENSOR_SO}" ]; then
        log_msg "Stock sensor library ${STOCK_SENSOR_SO} absent; skipping sensor bind-mount"
        return 0
    fi
    if [ ! -f "${FIXED_SENSOR_SO}" ]; then
        log_err "Patched sensor library ${FIXED_SENSOR_SO} missing"
        return 1
    fi

    cur_vendor_sha="$(sha256_lower "${STOCK_SENSOR_SO}" || true)"
    if [ "${cur_vendor_sha}" = "${EXPECTED_FIXED_SENSOR_SHA}" ]; then
        log_msg "Sensor library ${STOCK_SENSOR_SO} already running flush-fixed binary (${EXPECTED_FIXED_SENSOR_SHA})"
        return 0
    fi
    if [ "${cur_vendor_sha}" != "${EXPECTED_STOCK_SENSOR_SHA}" ]; then
        log_err "Refusing sensor bind-mount: unexpected stock SHA-256 ${cur_vendor_sha} (expected ${EXPECTED_STOCK_SENSOR_SHA})"
        return 1
    fi

    fixed_src_sha="$(sha256_lower "${FIXED_SENSOR_SO}" || true)"
    if [ "${fixed_src_sha}" != "${EXPECTED_FIXED_SENSOR_SHA}" ]; then
        log_err "Refusing sensor bind-mount: corrupted fixed blob SHA-256 ${fixed_src_sha} (expected ${EXPECTED_FIXED_SENSOR_SHA})"
        return 1
    fi

    cp -f "${FIXED_SENSOR_SO}" "${STAGED_SENSOR_SO}" || {
        log_err "Failed to copy ${FIXED_SENSOR_SO} to ${STAGED_SENSOR_SO}"
        return 1
    }
    chown 0:0 "${STAGED_SENSOR_SO}" || true
    chmod 0644 "${STAGED_SENSOR_SO}" || return 1
    chcon u:object_r:vendor_file:s0 "${STAGED_SENSOR_SO}" 2>/dev/null || true

    staged_sha="$(sha256_lower "${STAGED_SENSOR_SO}" || true)"
    if [ "${staged_sha}" != "${EXPECTED_FIXED_SENSOR_SHA}" ]; then
        log_err "Staged sensor blob verification failed (${staged_sha})"
        rm -f "${STAGED_SENSOR_SO}"
        return 1
    fi

    if ! mount -o bind "${STAGED_SENSOR_SO}" "${STOCK_SENSOR_SO}"; then
        log_err "mount -o bind failed for ${STOCK_SENSOR_SO}"
        return 1
    fi

    log_msg "Bind-mounted flush-fixed libhubconnection.so (${EXPECTED_FIXED_SENSOR_SHA}); restarting vendor.sensors-hal-2-1"
    setprop ctl.restart vendor.sensors-hal-2-1 2>/dev/null || {
        stop vendor.sensors-hal-2-1 2>/dev/null || true
        start vendor.sensors-hal-2-1 2>/dev/null || true
    }
    return 0
}

apply_bluetooth_audio_fix() {
    if [ ! -f "${VENDOR_BT_HAL_32}" ] && [ ! -f "${VENDOR_BT_HAL_64}" ]; then
        log_msg "audio.bluetooth.default.so not present in /vendor; skipping Bluetooth audio policy rewrite"
        return 0
    fi
    if [ ! -f "${VENDOR_BT_POLICY}" ]; then
        log_msg "${VENDOR_BT_POLICY} not present; skipping Bluetooth audio policy bind-mount"
        return 0
    fi
    if is_mounted_path "${VENDOR_BT_POLICY}"; then
        log_msg "${VENDOR_BT_POLICY} already bind-mounted"
        return 0
    fi

    if grep -q 'name="bluetooth_qti"' "${VENDOR_BT_POLICY}" 2>/dev/null; then
        sed 's/name="bluetooth_qti"/name="bluetooth"/g' "${VENDOR_BT_POLICY}" > "${STAGED_BT_POLICY}" || {
            log_err "Failed rewriting ${VENDOR_BT_POLICY}"
            return 1
        }
    elif [ -f "${FALLBACK_BT_POLICY}" ]; then
        cp -f "${FALLBACK_BT_POLICY}" "${STAGED_BT_POLICY}" || return 1
    else
        cp -f "${VENDOR_BT_POLICY}" "${STAGED_BT_POLICY}" || return 1
    fi

    if [ ! -s "${STAGED_BT_POLICY}" ] || ! grep -q 'name="bluetooth"' "${STAGED_BT_POLICY}" 2>/dev/null; then
        log_err "Staged Bluetooth audio policy XML validation failed"
        rm -f "${STAGED_BT_POLICY}"
        return 1
    fi

    chown 0:0 "${STAGED_BT_POLICY}" || true
    chmod 0644 "${STAGED_BT_POLICY}" || return 1
    chcon u:object_r:vendor_configs_file:s0 "${STAGED_BT_POLICY}" 2>/dev/null || true

    if ! mount -o bind "${STAGED_BT_POLICY}" "${VENDOR_BT_POLICY}"; then
        log_err "mount -o bind failed for ${VENDOR_BT_POLICY}"
        return 1
    fi

    log_msg "Bind-mounted AOSP-compatible Bluetooth audio policy over ${VENDOR_BT_POLICY}"
    if [ "$(getprop init.svc.audioserver 2>/dev/null)" = "running" ]; then
        setprop ctl.restart audioserver 2>/dev/null || true
    fi
    return 0
}

apply_11bit_backlight_check() {
    if [ -r "${BACKLIGHT_MAX_NODE}" ]; then
        if grep -qx "2047" "${BACKLIGHT_MAX_NODE}" 2>/dev/null; then
            if [ "$(getprop ro.persistent_properties.ready 2>/dev/null)" = "true" ]; then
                setprop persist.sys.qcom-brightness 2047 2>/dev/null || true
            fi
        fi
    fi
}

main() {
    log_msg "Starting frost JLQ JR510 early HAL setup"
    ensure_hal_tmpfs || exit 1
    apply_sensor_flush_fix || log_err "Sensor HAL fix reported an error"
    apply_bluetooth_audio_fix || log_err "Bluetooth audio policy fix reported an error"
    apply_11bit_backlight_check
    setprop sys.frost.early_hal.ready 1 2>/dev/null || true
    log_msg "Completed frost early HAL setup"
}

main "$@"
