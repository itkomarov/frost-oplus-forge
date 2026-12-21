#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — 6000 mAh Deep Doze & Instant-Push Standby Engine
# Device : Xiaomi POCO C40 (frost / JLQ JR510, 6000 mAh sh366101_fg)
# Target : ~0.5% overnight standby drain while keeping FCM / push instant
# ==============================================================================

TAG="frost-doze"

# Tuned DeviceIdleController constants for POCO C40 6000 mAh:
# - Enters INACTIVE 3 min (180000 ms) after screen off (vs stock 30 min)
# - Skips motion/GPS sensing wait (sensing_to=0, locating_to=0)
# - Enters DEEP IDLE 1 min (60000 ms) after inactive & 1 min after motion
# - Preserves generous high-priority push / notification temporary whitelists
#   so Telegram, WhatsApp, VK, banking & FCM alerts arrive instantaneously.
FROST_DEVICE_IDLE_CONSTANTS="inactive_to=180000,sensing_to=0,locating_to=0,location_accuracy=20.0,motion_inactive_to=60000,idle_after_inactive_to=60000,light_after_inactive_to=30000,light_pre_idle_to=60000,light_idle_to=300000,light_idle_factor=2.0,light_max_idle_to=900000,light_idle_maintenance_min_budget=60000,light_idle_maintenance_max_budget=180000,min_light_maintenance_time=5000,min_deep_maintenance_time=30000,idle_pending_to=120000,max_idle_pending_to=300000,idle_pending_factor=2.0,idle_to=3600000,max_idle_to=21600000,idle_factor=2.0,min_time_to_alarm=300000,max_temp_app_whitelist_duration=120000,mms_temp_app_whitelist_duration=60000,sms_temp_app_whitelist_duration=20000,notification_whitelist_duration=30000,wait_for_unlock=true"

if [ "${1:-}" = "--print-constants" ]; then
    printf '%s\n' "${FROST_DEVICE_IDLE_CONSTANTS}"
    exit 0
fi

log_msg() {
    if command -v log >/dev/null 2>&1; then
        log -p i -t "${TAG}" "$1" 2>/dev/null || true
    fi
    if [ -w "/dev/kmsg" ]; then
        printf '<6>%s: %s\n' "${TAG}" "$1" > /dev/kmsg 2>/dev/null || true
    fi
}

get_prop_val() {
    if command -v getprop >/dev/null 2>&1; then
        getprop "$1" 2>/dev/null | tr -d ' \r\n'
    fi
}

# Respect user opt-out if persist.frost.doze.deep=0
DEEP_DOZE_EN="$(get_prop_val "persist.frost.doze.deep")"
case "${DEEP_DOZE_EN}" in
    0|false|FALSE|off|OFF)
        log_msg "Deep Doze skipped (persist.frost.doze.deep=${DEEP_DOZE_EN})"
        exit 0
        ;;
esac

# 1. Wait until Android framework boot_completed & settings provider are ready
tries=0
while [ "$(get_prop_val "sys.boot_completed")" != "1" ] && [ "${tries}" -lt 60 ]; do
    sleep 2
    tries=$((tries + 1))
done

svc_tries=0
while ! settings get global app_standby_enabled >/dev/null 2>&1 && [ "${svc_tries}" -lt 30 ]; do
    sleep 2
    svc_tries=$((svc_tries + 1))
done

# 2. Apply Global Doze & App Standby settings
settings put global device_idle_constants "${FROST_DEVICE_IDLE_CONSTANTS}" >/dev/null 2>&1 || true
settings put global app_standby_enabled 1 >/dev/null 2>&1 || true
settings put global adaptive_battery_management_enabled 1 >/dev/null 2>&1 || true
settings put global forced_app_standby_enabled 1 >/dev/null 2>&1 || true
settings put global wifi_scan_always_enabled 0 >/dev/null 2>&1 || true
settings put global ble_scan_always_enabled 0 >/dev/null 2>&1 || true
settings put global wifi_wakeup_enabled 0 >/dev/null 2>&1 || true

# 3. Mirror core keys into Android 12 DeviceConfig (device_idle namespace) so
#    GMS Phenotype sync never overwrites device_idle_constants back to 30m defaults
if command -v device_config >/dev/null 2>&1; then
    device_config put device_idle inactive_to 180000 >/dev/null 2>&1 || true
    device_config put device_idle sensing_to 0 >/dev/null 2>&1 || true
    device_config put device_idle locating_to 0 >/dev/null 2>&1 || true
    device_config put device_idle motion_inactive_to 60000 >/dev/null 2>&1 || true
    device_config put device_idle idle_after_inactive_to 60000 >/dev/null 2>&1 || true
    device_config put device_idle light_after_inactive_to 30000 >/dev/null 2>&1 || true
    device_config put device_idle light_idle_to 300000 >/dev/null 2>&1 || true
    device_config put device_idle light_max_idle_to 900000 >/dev/null 2>&1 || true
    device_config put device_idle idle_to 3600000 >/dev/null 2>&1 || true
    device_config put device_idle max_idle_to 21600000 >/dev/null 2>&1 || true
    device_config put device_idle max_temp_app_whitelist_duration 120000 >/dev/null 2>&1 || true
    device_config put device_idle notification_whitelist_duration 30000 >/dev/null 2>&1 || true
    device_config put device_idle wait_for_unlock true >/dev/null 2>&1 || true
fi

# 4. Ensure Google Play Services FCM push transport stays whitelisted for instant
#    push notifications while curbing Oplus/HeyTap background telemetry wakelocks
if command -v dumpsys >/dev/null 2>&1; then
    if pm path com.google.android.gms >/dev/null 2>&1; then
        dumpsys deviceidle whitelist +com.google.android.gms >/dev/null 2>&1 || true
    fi

    # Optional user-managed instant-push whitelist from Frost Control Center
    USER_PUSH_LIST="/data/adb/frost_cc/doze_push_whitelist.txt"
    if [ -r "${USER_PUSH_LIST}" ]; then
        while IFS= read -r pkg || [ -n "${pkg}" ]; do
            clean_pkg="$(printf '%s' "${pkg}" | tr -d ' \t\r\n')"
            case "${clean_pkg}" in
                ""|\#*) continue ;;
            esac
            if pm path "${clean_pkg}" >/dev/null 2>&1; then
                dumpsys deviceidle whitelist "+${clean_pkg}" >/dev/null 2>&1 || true
            fi
        done < "${USER_PUSH_LIST}"
    fi

    # Ensure DeviceIdleController is actively enabled for both light & deep states
    dumpsys deviceidle enable all >/dev/null 2>&1 || cmd deviceidle enable all >/dev/null 2>&1 || true
fi

# 5. Silence residual Oplus/HeyTap background analytics wakelock drains if installed
if command -v cmd >/dev/null 2>&1; then
    for bloat_pkg in \
        com.oplus.statistics.rom \
        com.nearme.statistics.rom \
        com.heytap.habit.analysis \
        com.oplus.onetrace; do
        if pm path "${bloat_pkg}" >/dev/null 2>&1; then
            cmd appops set "${bloat_pkg}" WAKE_LOCK ignore >/dev/null 2>&1 || true
            cmd appops set "${bloat_pkg}" RUN_IN_BACKGROUND ignore >/dev/null 2>&1 || true
            cmd appops set "${bloat_pkg}" RUN_ANY_IN_BACKGROUND ignore >/dev/null 2>&1 || true
        fi
    done
fi

log_msg "Applied 6000mAh Deep Doze (inactive_to=180000, sensing_to=0, locating_to=0, idle_after_inactive_to=60000, app_standby_enabled=1)"
exit 0
