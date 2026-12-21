#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — 18W Adaptive Thermal Charger & 6000mAh FG Controller
# Device       : Xiaomi POCO C40 (frost) — JLQ JR510 Octa-Core Cortex-A55
# Fuel Gauge   : SinoWealth sh366101_fg (CONFIG_JLQ_SH36610X=y, 6000 mAh, 4.40V)
# Charger ICs  : SGMicro sgm4154x_charger (CONFIG_JLQ_SGM4154X=y) /
#                sd7601 (CONFIG_JLQ_SD7601=y) + CONFIG_JLQ_CHARGER_MANAGER=y
# Thermal Zone : JLQ tsens (CONFIG_JLQ_TSENS=y) + battery NTC thermistor
#
# Purpose:
#   Oplus (RealmeUI 3.0 / OxygenOS 12.1 / ColorOS 12.1) userspace chargerd looks
#   for proprietary VOOC /proc/oplus_chg interfaces absent on frost's JLQ kernel,
#   clamping USB/IBAT current to 500-1000 mA on a 6000 mAh cell. This controller
#   drives frost's native sgm4154x / sd7601 charger IC & sh366101 fuel gauge
#   safely across battery + JLQ tsens thermal tiers, with 80% health limit
#   support controllable from Frost Control Center (persist.frost.charge.limit80).
# ==============================================================================

TAG="frost-charger"
STATE_DIR="/data/adb/frost_cc"
RUNTIME_STATE="/dev/frost_power_state.prop"
POLL_CHARGING_SEC=8
POLL_UNPLUGGED_SEC=20

# Taper termination ceiling (4400 mV -> 4400000 uV)
TAPER_TERM_UV="4400000"
DESIGN_CAP_UAH="6000000"

LAST_APPLIED_KEY=""
LIMIT80_HOLD_ACTIVE=0

log_msg() {
    if command -v log >/dev/null 2>&1; then
        log -p i -t "${TAG}" "$1" 2>/dev/null || true
    fi
    if [ -w "/dev/kmsg" ]; then
        printf '<6>%s: %s\n' "${TAG}" "$1" > /dev/kmsg 2>/dev/null || true
    fi
}

read_raw() {
    node="$1"
    fallback="$2"
    if [ -r "${node}" ]; then
        val="$(sed -n '1p' "${node}" 2>/dev/null | tr -d '\r\n')"
        if [ -n "${val}" ]; then
            printf '%s' "${val}"
            return 0
        fi
    fi
    printf '%s' "${fallback}"
}

read_int() {
    node="$1"
    fallback="$2"
    raw="$(read_raw "${node}" "")"
    clean="$(printf '%s' "${raw}" | sed -n 's/^[[:space:]]*\(-\{0,1\}[0-9][0-9]*\).*/\1/p')"
    if [ -n "${clean}" ]; then
        printf '%s' "${clean}"
    else
        printf '%s' "${fallback}"
    fi
}

write_node() {
    node="$1"
    val="$2"
    if [ -e "${node}" ]; then
        if [ ! -w "${node}" ]; then
            chmod 0644 "${node}" 2>/dev/null || true
        fi
        printf '%s' "${val}" > "${node}" 2>/dev/null || true
    fi
}

get_prop_val() {
    key="$1"
    fallback="$2"
    if command -v getprop >/dev/null 2>&1; then
        val="$(getprop "${key}" 2>/dev/null | tr -d ' \r\n')"
        if [ -n "${val}" ]; then
            printf '%s' "${val}"
            return 0
        fi
    fi
    printf '%s' "${fallback}"
}

is_truthy() {
    case "$1" in
        1|true|TRUE|yes|YES|on|ON) return 0 ;;
        *) return 1 ;;
    esac
}

detect_charger_ic() {
    for p in \
        /sys/class/power_supply/sgm4154x-charger \
        /sys/class/power_supply/sgm4154x_charger \
        /sys/bus/i2c/drivers/sgm4154x-charger \
        /sys/bus/i2c/drivers/sgm4154x; do
        if [ -e "${p}" ]; then
            printf 'sgm4154x'
            return 0
        fi
    done
    for p in \
        /sys/class/power_supply/sd7601-charger \
        /sys/class/power_supply/sd7601_charger \
        /sys/class/power_supply/sd7601 \
        /sys/bus/i2c/drivers/sd7601; do
        if [ -e "${p}" ]; then
            printf 'sd7601'
            return 0
        fi
    done
    printf 'sgm4154x_sd7601'
}

detect_fg_ic() {
    for p in \
        /sys/class/power_supply/sh366101_fg \
        /sys/class/power_supply/sh366101 \
        /sys/class/power_supply/sh36610x \
        /sys/bus/i2c/drivers/sh366101 \
        /sys/bus/i2c/drivers/sh36610x; do
        if [ -e "${p}" ]; then
            printf 'sh366101_fg'
            return 0
        fi
    done
    printf 'sh366101_fg'
}

normalize_temp_deci_c() {
    raw_t="$1"
    default_deci="$2"
    case "${raw_t}" in
        ""|*[!0-9-]*)
            printf '%s' "${default_deci}"
            return 0
            ;;
    esac
    if [ "${raw_t}" -le -40000 ] 2>/dev/null || [ "${raw_t}" -ge 150000 ] 2>/dev/null; then
        printf '%s' "${default_deci}"
        return 0
    fi
    if [ "${raw_t}" -ge 1200 ] 2>/dev/null || [ "${raw_t}" -le -1200 ] 2>/dev/null; then
        # Millidegrees Celsius (e.g. 41500 -> 415 deci-C)
        printf '%s' "$((raw_t / 100))"
    elif [ "${raw_t}" -ge -40 ] 2>/dev/null && [ "${raw_t}" -le 95 ] 2>/dev/null; then
        # Whole degrees Celsius (e.g. 38 -> 380 deci-C)
        printf '%s' "$((raw_t * 10))"
    else
        # Standard Android power_supply deci-Celsius (e.g. 385 -> 38.5 C)
        printf '%s' "${raw_t}"
    fi
}

read_batt_temp_deci_c() {
    for node in \
        /sys/class/power_supply/battery/temp \
        /sys/class/power_supply/sh366101_fg/temp \
        /sys/class/power_supply/bms/temp; do
        if [ -r "${node}" ]; then
            t="$(read_int "${node}" "")"
            if [ -n "${t}" ]; then
                normalize_temp_deci_c "${t}" "300"
                return 0
            fi
        fi
    done
    printf '300'
}

# Scans JLQ tsens (/sys/class/thermal/thermal_zone*) and populates:
#   TSENS_SOC_DECI_C   : Peak JLQ SoC/CPU/GPU tsens die temperature (deci-C)
#   TSENS_BOARD_DECI_C : Peak board/charger/skin/quiet zone temperature (deci-C)
scan_jlq_tsens() {
    TSENS_SOC_DECI_C=350
    TSENS_BOARD_DECI_C=0
    any_zone_max=0

    for tz in /sys/class/thermal/thermal_zone*; do
        [ -d "${tz}" ] || continue
        [ -r "${tz}/temp" ] || continue

        raw_temp="$(read_int "${tz}/temp" "")"
        [ -n "${raw_temp}" ] || continue

        deci="$(normalize_temp_deci_c "${raw_temp}" "0")"
        # Ignore disabled/uncalibrated sensor sentinels (< 0.1C or > 120.0C)
        if [ "${deci}" -le 0 ] || [ "${deci}" -ge 1200 ]; then
            continue
        fi

        if [ "${deci}" -gt "${any_zone_max}" ]; then
            any_zone_max="${deci}"
        fi

        tz_type="$(read_raw "${tz}/type" "unknown" | tr 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' 'abcdefghijklmnopqrstuvwxyz')"
        case "${tz_type}" in
            *tsens*|*cpu*|*soc*|*gpu*|*cluster*|*little*|*big*|*jr510*)
                if [ "${deci}" -gt "${TSENS_SOC_DECI_C}" ]; then
                    TSENS_SOC_DECI_C="${deci}"
                fi
                ;;
            *chg*|*charger*|*usb*|*board*|*skin*|*quiet*|*xo*|*pmic*)
                if [ "${deci}" -gt "${TSENS_BOARD_DECI_C}" ]; then
                    TSENS_BOARD_DECI_C="${deci}"
                fi
                ;;
            *batt*)
                # Battery zone already handled via power_supply/battery/temp,
                # keep as fallback board indicator if needed
                if [ "${deci}" -gt "${TSENS_BOARD_DECI_C}" ]; then
                    TSENS_BOARD_DECI_C="${deci}"
                fi
                ;;
        esac
    done

    if [ "${TSENS_SOC_DECI_C}" -eq 350 ] && [ "${any_zone_max}" -gt 350 ]; then
        TSENS_SOC_DECI_C="${any_zone_max}"
    fi
}

is_screen_on() {
    # Fast path: POCO C40 11-bit backlight sysfs node (0..2047) — zero Binder overhead
    for bl in \
        /sys/class/leds/lcd-backlight/brightness \
        /sys/class/backlight/panel0-backlight/brightness \
        /sys/class/backlight/*/brightness; do
        if [ -r "${bl}" ]; then
            val="$(read_int "${bl}" "0")"
            if [ "${val}" -gt 0 ] 2>/dev/null; then
                printf '1'
            else
                printf '0'
            fi
            return 0
        fi
    done

    # Fallback if backlight node is unavailable
    if command -v dumpsys >/dev/null 2>&1; then
        if dumpsys power 2>/dev/null | grep -q "mWakefulness=Awake"; then
            printf '1'
            return 0
        fi
    fi
    printf '0'
}

is_charger_online() {
    for node in \
        /sys/class/power_supply/usb/online \
        /sys/class/power_supply/ac/online \
        /sys/class/power_supply/main/online \
        /sys/class/power_supply/sgm4154x-charger/online \
        /sys/class/power_supply/sgm4154x_charger/online \
        /sys/class/power_supply/sd7601-charger/online \
        /sys/class/power_supply/sd7601/online \
        /sys/class/power_supply/charger/online; do
        if [ -r "${node}" ]; then
            on="$(read_int "${node}" "0")"
            if [ "${on}" -eq 1 ] 2>/dev/null; then
                printf '1'
                return 0
            fi
        fi
    done

    status="$(read_raw "/sys/class/power_supply/battery/status" "Discharging")"
    case "${status}" in
        Charging|Full)
            printf '1'
            return 0
            ;;
    esac
    printf '0'
}

read_limit80_enabled() {
    prop_lim="$(get_prop_val "persist.frost.charge.limit80" "")"
    if is_truthy "${prop_lim}"; then
        printf '1'
        return 0
    fi
    if [ -r "${STATE_DIR}/limit80" ]; then
        file_lim="$(read_raw "${STATE_DIR}/limit80" "0")"
        if is_truthy "${file_lim}"; then
            printf '1'
            return 0
        fi
    fi
    printf '0'
}

set_charging_gate() {
    enable_chg="$1"
    if [ "${enable_chg}" = "1" ]; then
        write_node "/sys/class/power_supply/battery/input_suspend" "0"
        write_node "/sys/class/power_supply/battery/charge_disable" "0"
        write_node "/sys/class/power_supply/battery/charging_enabled" "1"
        write_node "/sys/class/power_supply/battery/battery_charging_enabled" "1"
        write_node "/sys/class/power_supply/sgm4154x-charger/charging_enabled" "1"
        write_node "/sys/class/power_supply/sgm4154x_charger/charging_enabled" "1"
        write_node "/sys/class/power_supply/sgm4154x-charger/charge_enabled" "1"
        write_node "/sys/class/power_supply/sd7601-charger/charging_enabled" "1"
        write_node "/sys/class/power_supply/sd7601/charging_enabled" "1"
        write_node "/sys/class/power_supply/sd7601-charger/charge_enabled" "1"
        write_node "/sys/class/power_supply/charger/charging_enabled" "1"
    else
        # Keep VBUS input_suspend=0 so system load draws from USB bypass instead of cycling the cell
        write_node "/sys/class/power_supply/battery/input_suspend" "0"
        write_node "/sys/class/power_supply/battery/charge_disable" "1"
        write_node "/sys/class/power_supply/battery/charging_enabled" "0"
        write_node "/sys/class/power_supply/battery/battery_charging_enabled" "0"
        write_node "/sys/class/power_supply/sgm4154x-charger/charging_enabled" "0"
        write_node "/sys/class/power_supply/sgm4154x_charger/charging_enabled" "0"
        write_node "/sys/class/power_supply/sgm4154x-charger/charge_enabled" "0"
        write_node "/sys/class/power_supply/sd7601-charger/charging_enabled" "0"
        write_node "/sys/class/power_supply/sd7601/charging_enabled" "0"
        write_node "/sys/class/power_supply/sd7601-charger/charge_enabled" "0"
        write_node "/sys/class/power_supply/charger/charging_enabled" "0"
    fi
}

# Computes STEP_FCC_UA, STEP_ICL_UA, STEP_GATE, STEP_TIER, and updates LIMIT80_HOLD_ACTIVE.
# Thermal Ladder Specification (POCO C40 6000mAh sh366101 + sgm4154x/sd7601 + JLQ tsens):
#   - < 39.0C (screen off) -> 18W fast charge: 3000000 uA IBAT / 2000000 uA VBUS input
#   - 39.0C - 42.9C        -> balanced       : 2000000 uA IBAT / 2000000 uA VBUS input
#   - 43.0C - 45.9C        -> cool-down step : 1200000 uA IBAT / 1200000 uA VBUS input
#   - >= 46.0C             -> thermal safety :  500000 uA IBAT /  500000 uA VBUS input
#   - limit80=1 (>= 80%)   -> health hold    : charging paused with 77% hysteresis resume
compute_thermal_step() {
    b_deci="$1"
    scr_on="$2"
    soc_deci="$3"
    brd_deci="$4"
    cap_pct="$5"
    lim80="$6"

    # 1. Evaluate 80% Battery Health Charge Limit (with 77%-80% anti-ripple hysteresis)
    if [ "${lim80}" = "1" ]; then
        if [ "${cap_pct}" -ge 80 ] 2>/dev/null; then
            LIMIT80_HOLD_ACTIVE=1
            STEP_GATE=0
            STEP_FCC_UA=0
            STEP_ICL_UA=1500000
            STEP_TIER="limit80_hold"
            return 0
        fi
        if [ "${LIMIT80_HOLD_ACTIVE}" -eq 1 ] && [ "${cap_pct}" -gt 77 ] 2>/dev/null; then
            STEP_GATE=0
            STEP_FCC_UA=0
            STEP_ICL_UA=1500000
            STEP_TIER="limit80_hysteresis"
            return 0
        fi
    fi
    LIMIT80_HOLD_ACTIVE=0

    # 2. Extreme Li-Po Cold / Over-Temperature Hardware Guards
    if [ "${b_deci}" -lt 0 ] 2>/dev/null; then
        STEP_GATE=0
        STEP_FCC_UA=0
        STEP_ICL_UA=500000
        STEP_TIER="subzero_protect_stop"
        return 0
    fi
    if [ "${b_deci}" -lt 50 ] 2>/dev/null; then
        STEP_GATE=1
        STEP_FCC_UA=500000
        STEP_ICL_UA=500000
        STEP_TIER="cold_precharge_500ma"
        return 0
    fi
    if [ "${b_deci}" -ge 520 ] 2>/dev/null || [ "${soc_deci}" -ge 950 ] 2>/dev/null; then
        STEP_GATE=0
        STEP_FCC_UA=0
        STEP_ICL_UA=500000
        STEP_TIER="critical_overtemp_stop"
        return 0
    fi

    # 3. Effective Thermal Control Temperature (Battery NTC + JLQ tsens SoC/Board fusion)
    eff_deci="${b_deci}"
    if [ "${brd_deci}" -gt "${eff_deci}" ] 2>/dev/null; then
        eff_deci="${brd_deci}"
    fi
    if [ "${soc_deci}" -ge 880 ] 2>/dev/null && [ "${eff_deci}" -lt 460 ]; then
        eff_deci=460
    elif [ "${soc_deci}" -ge 820 ] 2>/dev/null && [ "${eff_deci}" -lt 430 ]; then
        eff_deci=430
    elif [ "${soc_deci}" -ge 750 ] 2>/dev/null && [ "${eff_deci}" -lt 390 ]; then
        eff_deci=390
    fi

    # 4. Stepwise Current Selection
    STEP_GATE=1
    if [ "${eff_deci}" -ge 460 ] 2>/dev/null; then
        # >= 46.0C -> Thermal safety 500 mA
        STEP_FCC_UA=500000
        STEP_ICL_UA=500000
        STEP_TIER="thermal_safety_500ma"
    elif [ "${eff_deci}" -ge 430 ] 2>/dev/null; then
        # 43.0C - 45.9C -> Cool-down step 1200 mA
        STEP_FCC_UA=1200000
        STEP_ICL_UA=1200000
        STEP_TIER="cooldown_1200ma"
    elif [ "${eff_deci}" -ge 390 ] 2>/dev/null; then
        # 39.0C - 42.9C -> Balanced 2000 mA
        STEP_FCC_UA=2000000
        STEP_ICL_UA=2000000
        STEP_TIER="balanced_2000ma"
    else
        # < 39.0C -> Check screen state & user fast-charge preferences
        fast_en="$(get_prop_val "persist.frost.charge.fast18w" "1")"
        scr_fast="$(get_prop_val "persist.frost.charge.screen_on_fast" "0")"
        cc_mode="$(read_raw "${STATE_DIR}/charge_mode" "boost")"

        if ! is_truthy "${fast_en}" || [ "${cc_mode}" = "eco" ]; then
            STEP_FCC_UA=2000000
            STEP_ICL_UA=2000000
            STEP_TIER="eco_cap_2000ma"
        elif [ "${scr_on}" = "0" ]; then
            # Screen OFF & < 39C -> Full 18W Fast Charge (3000000 uA IBAT / 2000000 uA USB input)
            STEP_FCC_UA=3000000
            STEP_ICL_UA=2000000
            STEP_TIER="fast18w_3000ma"
        elif is_truthy "${scr_fast}" && [ "${eff_deci}" -lt 365 ] 2>/dev/null; then
            STEP_FCC_UA=3000000
            STEP_ICL_UA=2000000
            STEP_TIER="screen_on_fast18w_3000ma"
        else
            # Screen ON & < 39C -> Balanced 2.0A to prevent display + buck IC heat buildup
            STEP_FCC_UA=2000000
            STEP_ICL_UA=2000000
            STEP_TIER="screen_on_balanced_2000ma"
        fi
    fi
}

apply_hardware_limits() {
    fcc_ua="$1"
    icl_ua="$2"
    gate="$3"

    # Enforce 4.40V taper voltage ceiling & 6000mAh design metadata where writable
    for vnode in \
        /sys/class/power_supply/battery/constant_charge_voltage_max \
        /sys/class/power_supply/sgm4154x-charger/constant_charge_voltage \
        /sys/class/power_supply/sgm4154x_charger/constant_charge_voltage \
        /sys/class/power_supply/sd7601-charger/constant_charge_voltage \
        /sys/class/power_supply/sd7601/constant_charge_voltage; do
        write_node "${vnode}" "${TAPER_TERM_UV}"
    done

    set_charging_gate "${gate}"

    # Program IBAT constant charge current (sgm4154x / sd7601 / JLQ charger_manager)
    for fnode in \
        /sys/class/power_supply/battery/constant_charge_current_max \
        /sys/class/power_supply/battery/constant_charge_current \
        /sys/class/power_supply/main/constant_charge_current_max \
        /sys/class/power_supply/sgm4154x-charger/constant_charge_current \
        /sys/class/power_supply/sgm4154x_charger/constant_charge_current \
        /sys/class/power_supply/sd7601-charger/constant_charge_current \
        /sys/class/power_supply/sd7601/constant_charge_current \
        /sys/class/power_supply/charger/constant_charge_current; do
        write_node "${fnode}" "${fcc_ua}"
    done

    # Program VBUS USB / Adapter input current limit (up to 2.0A @ 9V = 18W)
    for inode in \
        /sys/class/power_supply/usb/current_max \
        /sys/class/power_supply/usb/input_current_limit \
        /sys/class/power_supply/usb/hw_current_max \
        /sys/class/power_supply/ac/current_max \
        /sys/class/power_supply/ac/input_current_limit \
        /sys/class/power_supply/battery/input_current_limit \
        /sys/class/power_supply/sgm4154x-charger/input_current_limit \
        /sys/class/power_supply/sgm4154x_charger/input_current_limit \
        /sys/class/power_supply/sd7601-charger/input_current_limit \
        /sys/class/power_supply/sd7601/input_current_limit; do
        write_node "${inode}" "${icl_ua}"
    done
}

neutralize_oplus_vooc_conflicts() {
    # Prevent Oplus VOOC chargerd / horae from clamping non-VOOC sgm4154x/sd7601 to 500 mA
    if command -v stop >/dev/null 2>&1; then
        for svc in chargerd vendor.oplus.chargerd horae; do
            svc_state="$(get_prop_val "init.svc.${svc}" "")"
            if [ "${svc_state}" = "running" ]; then
                stop "${svc}" 2>/dev/null || true
            fi
        done
    fi
}

write_live_telemetry() {
    chg_ic="$1"
    fg_ic="$2"
    online="$3"
    cap="$4"
    b_deci="$5"
    soc_deci="$6"
    scr="$7"
    lim80="$8"
    tier="$9"
    fcc="${10}"
    icl="${11}"

    if [ -d "/dev" ] && [ -w "/dev" ]; then
        cat <<EOF > "${RUNTIME_STATE}.tmp" 2>/dev/null && mv "${RUNTIME_STATE}.tmp" "${RUNTIME_STATE}" 2>/dev/null || true
charger_ic=${chg_ic}
fg_ic=${fg_ic}
design_capacity_uah=${DESIGN_CAP_UAH}
online=${online}
capacity_pct=${cap}
batt_temp_deci_c=${b_deci}
tsens_soc_deci_c=${soc_deci}
screen_on=${scr}
limit80_enabled=${lim80}
thermal_tier=${tier}
target_fcc_ua=${fcc}
target_icl_ua=${icl}
EOF
    fi

    if [ -d "${STATE_DIR}" ] && [ -w "${STATE_DIR}" ]; then
        cat <<EOF > "${STATE_DIR}/power_thermal_live.json.tmp" 2>/dev/null && mv "${STATE_DIR}/power_thermal_live.json.tmp" "${STATE_DIR}/power_thermal_live.json" 2>/dev/null || true
{
  "charger_ic": "${chg_ic}",
  "fuel_gauge_ic": "${fg_ic}",
  "battery_capacity_mah": 6000,
  "online": ${online},
  "capacity_pct": ${cap},
  "batt_temp_deci_c": ${b_deci},
  "tsens_soc_deci_c": ${soc_deci},
  "screen_on": ${scr},
  "limit80_enabled": ${lim80},
  "thermal_tier": "${tier}",
  "target_fcc_ua": ${fcc},
  "target_icl_ua": ${icl}
}
EOF
    fi
}

run_control_cycle() {
    CHG_IC="$1"
    FG_IC="$2"

    online="$(is_charger_online)"
    cap_pct="$(read_int "/sys/class/power_supply/battery/capacity" "50")"
    batt_deci="$(read_batt_temp_deci_c)"
    scan_jlq_tsens
    scr_on="$(is_screen_on)"
    lim80="$(read_limit80_enabled)"

    if [ "${online}" = "0" ]; then
        # Reset 80% hold latch while unplugged and keep charging gate ready for next plug-in
        if [ "${LIMIT80_HOLD_ACTIVE}" -eq 1 ] || [ "${LAST_APPLIED_KEY}" != "unplugged_${lim80}" ]; then
            LIMIT80_HOLD_ACTIVE=0
            if [ "${lim80}" = "0" ] || [ "${cap_pct}" -lt 80 ] 2>/dev/null; then
                set_charging_gate "1"
            fi
            LAST_APPLIED_KEY="unplugged_${lim80}"
            write_live_telemetry "${CHG_IC}" "${FG_IC}" "0" "${cap_pct}" "${batt_deci}" "${TSENS_SOC_DECI_C}" "${scr_on}" "${lim80}" "discharging" "2000000" "2000000"
        fi
        return 1
    fi

    neutralize_oplus_vooc_conflicts
    compute_thermal_step "${batt_deci}" "${scr_on}" "${TSENS_SOC_DECI_C}" "${TSENS_BOARD_DECI_C}" "${cap_pct}" "${lim80}"
    apply_hardware_limits "${STEP_FCC_UA}" "${STEP_ICL_UA}" "${STEP_GATE}"

    state_key="${STEP_TIER}_${STEP_FCC_UA}_${STEP_ICL_UA}_${STEP_GATE}_${lim80}"
    if [ "${state_key}" != "${LAST_APPLIED_KEY}" ]; then
        log_msg "tier=${STEP_TIER} batt=${batt_deci}dC tsens=${TSENS_SOC_DECI_C}dC cap=${cap_pct}% scr=${scr_on} limit80=${lim80} -> fcc=${STEP_FCC_UA}uA icl=${STEP_ICL_UA}uA gate=${STEP_GATE} (${CHG_IC}/${FG_IC})"
        LAST_APPLIED_KEY="${state_key}"
    fi

    write_live_telemetry "${CHG_IC}" "${FG_IC}" "1" "${cap_pct}" "${batt_deci}" "${TSENS_SOC_DECI_C}" "${scr_on}" "${lim80}" "${STEP_TIER}" "${STEP_FCC_UA}" "${STEP_ICL_UA}"
    return 0
}

MODE="${1:-daemon}"

case "${MODE}" in
    --simulate)
        # Deterministic dry-run evaluator:
        # frost-thermal-charger.sh --simulate <batt_deci_c> <screen_on> <tsens_soc_deci_c> <cap_pct> <limit80>
        sim_batt="${2:-350}"
        sim_scr="${3:-0}"
        sim_soc="${4:-420}"
        sim_cap="${5:-50}"
        sim_lim80="${6:-0}"
        compute_thermal_step "${sim_batt}" "${sim_scr}" "${sim_soc}" "0" "${sim_cap}" "${sim_lim80}"
        printf 'tier=%s fcc_ua=%s icl_ua=%s gate=%s\n' "${STEP_TIER}" "${STEP_FCC_UA}" "${STEP_ICL_UA}" "${STEP_GATE}"
        exit 0
        ;;
    --status)
        if [ -r "${RUNTIME_STATE}" ]; then
            cat "${RUNTIME_STATE}"
        else
            printf 'charger_ic=%s\nfg_ic=%s\n' "$(detect_charger_ic)" "$(detect_fg_ic)"
        fi
        exit 0
        ;;
    --once|once)
        CHG_IC="$(detect_charger_ic)"
        FG_IC="$(detect_fg_ic)"
        run_control_cycle "${CHG_IC}" "${FG_IC}" || true
        exit 0
        ;;
    daemon|*)
        CHG_IC="$(detect_charger_ic)"
        FG_IC="$(detect_fg_ic)"
        log_msg "Starting POCO C40 6000mAh 18W thermal charger controller (charger=${CHG_IC}, fg=${FG_IC})"
        while true; do
            if run_control_cycle "${CHG_IC}" "${FG_IC}"; then
                sleep "${POLL_CHARGING_SEC}"
            else
                sleep "${POLL_UNPLUGGED_SEC}"
            fi
        done
        ;;
esac
