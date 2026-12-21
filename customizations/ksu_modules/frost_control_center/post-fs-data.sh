#!/system/bin/sh
# ==============================================================================
# FROST CONTROL CENTER — KernelSU-Next post-fs-data Hook
# Initializes persistent configuration and early game FPS prop overrides.
# ==============================================================================

export MODDIR="${0%/*}"
STATE_DIR="/data/adb/frost_cc"

mkdir -p "${STATE_DIR}"
chmod 0700 "${STATE_DIR}"

[ -f "${STATE_DIR}/profile" ] || printf 'daily\n' > "${STATE_DIR}/profile"
[ -f "${STATE_DIR}/fps_mode" ] || printf 'off\n' > "${STATE_DIR}/fps_mode"
[ -f "${STATE_DIR}/zram_gb" ] || printf '2.5\n' > "${STATE_DIR}/zram_gb"
[ -f "${STATE_DIR}/charge_mode" ] || printf 'normal\n' > "${STATE_DIR}/charge_mode"

find_resetprop() {
    if command -v resetprop >/dev/null 2>&1; then
        command -v resetprop
    elif [ -x "/data/adb/ksu/bin/resetprop" ]; then
        printf '/data/adb/ksu/bin/resetprop\n'
    elif [ -x "/data/adb/ap/bin/resetprop" ]; then
        printf '/data/adb/ap/bin/resetprop\n'
    else
        printf '\n'
    fi
}

RP="$(find_resetprop)"
FPS_MODE="$(cat "${STATE_DIR}/fps_mode" 2>/dev/null | tr -d ' \r\n')"

if [ -n "${RP}" ]; then
    case "${FPS_MODE}" in
        90)
            "${RP}" -n debug.frost.fps_unlocker 90
            "${RP}" -n persist.oplus.display.vrr 1
            "${RP}" -n ro.product.gaming.brand OnePlus
            "${RP}" -n ro.product.gaming.model IN2023
            "${RP}" -n ro.product.model IN2023
            "${RP}" -n ro.product.brand OnePlus
            "${RP}" -n ro.product.manufacturer OnePlus
            ;;
        120)
            "${RP}" -n debug.frost.fps_unlocker 120
            "${RP}" -n persist.oplus.display.vrr 1
            "${RP}" -n ro.product.gaming.brand asus
            "${RP}" -n ro.product.gaming.model ASUS_AI2201_F
            "${RP}" -n ro.product.model ASUS_AI2201_F
            "${RP}" -n ro.product.brand asus
            "${RP}" -n ro.product.manufacturer ASUSTeK
            ;;
        *)
            "${RP}" -n debug.frost.fps_unlocker 60
            ;;
    esac
fi

exit 0
