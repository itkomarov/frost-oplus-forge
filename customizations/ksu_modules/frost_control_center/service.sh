#!/system/bin/sh
# ==============================================================================
# FROST CONTROL CENTER — KernelSU-Next Service & Live WebUI Backend Engine
# Device : Xiaomi POCO C40 (frost) — JLQ JR510 (4+4 Cortex-A55) + Mali-G52 MC1
# Battery: 6000 mAh (sgm4154x charger IC) | RAM: 4 GB LPDDR4x + lz4 ZRAM
# ==============================================================================

export MODDIR="${0%/*}"
STATE_DIR="/data/adb/frost_cc"
mkdir -p "${STATE_DIR}"

[ -f "${STATE_DIR}/profile" ] || printf 'daily\n' > "${STATE_DIR}/profile"
[ -f "${STATE_DIR}/fps_mode" ] || printf 'off\n' > "${STATE_DIR}/fps_mode"
[ -f "${STATE_DIR}/zram_gb" ] || printf '2.5\n' > "${STATE_DIR}/zram_gb"
[ -f "${STATE_DIR}/charge_mode" ] || printf 'normal\n' > "${STATE_DIR}/charge_mode"

write_node() {
    node="$1"
    val="$2"
    if [ -e "${node}" ]; then
        chmod 0644 "${node}" 2>/dev/null || true
        printf '%s' "${val}" > "${node}" 2>/dev/null || true
    fi
}

read_node() {
    node="$1"
    fallback="$2"
    if [ -r "${node}" ]; then
        val="$(cat "${node}" 2>/dev/null | head -n 1 | tr -d '\r\n')"
        if [ -n "${val}" ]; then
            printf '%s' "${val}"
            return 0
        fi
    fi
    printf '%s' "${fallback}"
}

find_resetprop() {
    if command -v resetprop >/dev/null 2>&1; then
        command -v resetprop
    elif [ -x "/data/adb/ksu/bin/resetprop" ]; then
        printf '/data/adb/ksu/bin/resetprop'
    else
        printf ''
    fi
}

find_mali_devfreq() {
    for d in /sys/class/misc/mali0/device/devfreq/* /sys/class/devfreq/*mali* /sys/class/devfreq/*gpu*; do
        if [ -d "${d}" ]; then
            printf '%s' "${d}"
            return 0
        fi
    done
    printf ''
}

apply_profile() {
    prof="$1"
    mali_df="$(find_mali_devfreq)"

    case "${prof}" in
        eco)
            # Eco Battery (6000 mAh Marathon): Gentle clocks, conservative boost
            for pol in /sys/devices/system/cpu/cpufreq/policy0 /sys/devices/system/cpu/cpu0/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "schedutil"
                write_node "${pol}/scaling_min_freq" "614400"
                write_node "${pol}/scaling_max_freq" "1305600"
                write_node "${pol}/schedutil/up_rate_limit_us" "4000"
                write_node "${pol}/schedutil/down_rate_limit_us" "2000"
            done
            for pol in /sys/devices/system/cpu/cpufreq/policy4 /sys/devices/system/cpu/cpu4/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "schedutil"
                write_node "${pol}/scaling_min_freq" "806400"
                write_node "${pol}/scaling_max_freq" "1344000"
                write_node "${pol}/schedutil/up_rate_limit_us" "6000"
                write_node "${pol}/schedutil/down_rate_limit_us" "2000"
            done
            write_node "/dev/cpuset/top-app/cpus" "0-6"
            write_node "/dev/cpuset/foreground/cpus" "0-5"
            write_node "/dev/cpuset/background/cpus" "0-1"
            write_node "/dev/stune/top-app/schedtune.boost" "0"
            write_node "/dev/cpuctl/top-app/cpu.uclamp.min" "0"
            write_node "/proc/sys/vm/swappiness" "85"
            write_node "/sys/block/mmcblk0/queue/read_ahead_kb" "128"
            if [ -n "${mali_df}" ]; then
                write_node "${mali_df}/governor" "simple_ondemand"
            fi
            cmd power set-fixed-performance-mode-enabled false >/dev/null 2>&1 || true
            settings put global low_power 1 >/dev/null 2>&1 || true
            setprop persist.frost.profile eco 2>/dev/null || true
            ;;

        daily)
            # Daily Smooth (Default Balanced 60 FPS Zero-Lag)
            for pol in /sys/devices/system/cpu/cpufreq/policy0 /sys/devices/system/cpu/cpu0/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "schedutil"
                write_node "${pol}/scaling_min_freq" "614400"
                write_node "${pol}/scaling_max_freq" "1516800"
                write_node "${pol}/schedutil/up_rate_limit_us" "500"
                write_node "${pol}/schedutil/down_rate_limit_us" "10000"
            done
            for pol in /sys/devices/system/cpu/cpufreq/policy4 /sys/devices/system/cpu/cpu4/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "schedutil"
                write_node "${pol}/scaling_min_freq" "806400"
                write_node "${pol}/scaling_max_freq" "2016000"
                write_node "${pol}/schedutil/up_rate_limit_us" "500"
                write_node "${pol}/schedutil/down_rate_limit_us" "10000"
            done
            write_node "/dev/cpuset/top-app/cpus" "0-7"
            write_node "/dev/cpuset/foreground/cpus" "0-6"
            write_node "/dev/cpuset/background/cpus" "0-2"
            write_node "/dev/stune/top-app/schedtune.boost" "10"
            write_node "/dev/cpuctl/top-app/cpu.uclamp.min" "15"
            write_node "/proc/sys/vm/swappiness" "100"
            write_node "/sys/block/mmcblk0/queue/read_ahead_kb" "256"
            if [ -n "${mali_df}" ]; then
                write_node "${mali_df}/governor" "simple_ondemand"
            fi
            cmd power set-fixed-performance-mode-enabled false >/dev/null 2>&1 || true
            settings put global low_power 0 >/dev/null 2>&1 || true
            settings put global window_animation_scale 1.0 >/dev/null 2>&1 || true
            settings put global transition_animation_scale 1.0 >/dev/null 2>&1 || true
            settings put global animator_duration_scale 1.0 >/dev/null 2>&1 || true
            setprop persist.frost.profile balanced 2>/dev/null || true
            ;;

        fly)
            # FLY MODE (Instant Touch & App Launch Responsiveness)
            for pol in /sys/devices/system/cpu/cpufreq/policy0 /sys/devices/system/cpu/cpu0/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "schedutil"
                write_node "${pol}/scaling_min_freq" "1056000"
                write_node "${pol}/scaling_max_freq" "1516800"
                write_node "${pol}/schedutil/up_rate_limit_us" "0"
                write_node "${pol}/schedutil/down_rate_limit_us" "25000"
            done
            for pol in /sys/devices/system/cpu/cpufreq/policy4 /sys/devices/system/cpu/cpu4/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "schedutil"
                write_node "${pol}/scaling_min_freq" "1344000"
                write_node "${pol}/scaling_max_freq" "2016000"
                write_node "${pol}/schedutil/up_rate_limit_us" "0"
                write_node "${pol}/schedutil/down_rate_limit_us" "25000"
            done
            write_node "/dev/cpuset/top-app/cpus" "0-7"
            write_node "/dev/cpuset/foreground/cpus" "0-7"
            write_node "/dev/cpuset/background/cpus" "0-1"
            write_node "/dev/stune/top-app/schedtune.boost" "25"
            write_node "/dev/cpuctl/top-app/cpu.uclamp.min" "30"
            write_node "/proc/sys/vm/swappiness" "100"
            write_node "/sys/block/mmcblk0/queue/read_ahead_kb" "512"
            if [ -n "${mali_df}" ]; then
                write_node "${mali_df}/governor" "simple_ondemand"
            fi
            cmd power set-fixed-performance-mode-enabled false >/dev/null 2>&1 || true
            settings put global low_power 0 >/dev/null 2>&1 || true
            settings put global window_animation_scale 0.5 >/dev/null 2>&1 || true
            settings put global transition_animation_scale 0.5 >/dev/null 2>&1 || true
            settings put global animator_duration_scale 0.5 >/dev/null 2>&1 || true
            setprop persist.frost.profile fly 2>/dev/null || true
            ;;

        hyper)
            # HYPER GAMING (Locked Max JR510 Clocks + Mali-G52 Max OPP + Cache Flush)
            for pol in /sys/devices/system/cpu/cpufreq/policy0 /sys/devices/system/cpu/cpu0/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "performance"
                write_node "${pol}/scaling_min_freq" "1516800"
                write_node "${pol}/scaling_max_freq" "1516800"
            done
            for pol in /sys/devices/system/cpu/cpufreq/policy4 /sys/devices/system/cpu/cpu4/cpufreq; do
                [ -d "${pol}" ] || continue
                write_node "${pol}/scaling_governor" "performance"
                write_node "${pol}/scaling_min_freq" "2016000"
                write_node "${pol}/scaling_max_freq" "2016000"
            done
            write_node "/dev/cpuset/top-app/cpus" "0-7"
            write_node "/dev/cpuset/foreground/cpus" "0-6"
            write_node "/dev/cpuset/background/cpus" "0-1"
            write_node "/dev/stune/top-app/schedtune.boost" "50"
            write_node "/dev/cpuctl/top-app/cpu.uclamp.min" "50"
            write_node "/sys/block/mmcblk0/queue/read_ahead_kb" "512"
            if [ -n "${mali_df}" ]; then
                max_g="$(read_node "${mali_df}/max_freq" "")"
                write_node "${mali_df}/governor" "performance"
                [ -n "${max_g}" ] && write_node "${mali_df}/min_freq" "${max_g}"
            fi
            write_node "/proc/sys/vm/drop_caches" "1"
            cmd power set-fixed-performance-mode-enabled true >/dev/null 2>&1 || true
            settings put global low_power 0 >/dev/null 2>&1 || true
            setprop persist.frost.profile gaming 2>/dev/null || true
            ;;
        *)
            return 1
            ;;
    esac

    printf '%s\n' "${prof}" > "${STATE_DIR}/profile"
}

apply_fps_mode() {
    mode="$1"
    rp="$(find_resetprop)"

    case "${mode}" in
        off)
            if [ -n "${rp}" ]; then
                "${rp}" -n debug.frost.fps_unlocker 60
                "${rp}" -n ro.product.brand POCO
                "${rp}" -n ro.product.manufacturer Xiaomi
                "${rp}" -n ro.product.model "POCO C40"
                "${rp}" -n ro.product.system.model "POCO C40"
                "${rp}" -n ro.product.product.model "POCO C40"
            fi
            ;;
        90)
            if [ -n "${rp}" ]; then
                "${rp}" -n debug.frost.fps_unlocker 90
                "${rp}" -n persist.oplus.display.vrr 1
                "${rp}" -n ro.product.brand OnePlus
                "${rp}" -n ro.product.manufacturer OnePlus
                "${rp}" -n ro.product.model IN2023
                "${rp}" -n ro.product.system.model IN2023
                "${rp}" -n ro.product.product.model IN2023
            fi
            ;;
        120)
            if [ -n "${rp}" ]; then
                "${rp}" -n debug.frost.fps_unlocker 120
                "${rp}" -n persist.oplus.display.vrr 1
                "${rp}" -n ro.product.brand asus
                "${rp}" -n ro.product.manufacturer ASUSTeK
                "${rp}" -n ro.product.model ASUS_AI2201_F
                "${rp}" -n ro.product.system.model ASUS_AI2201_F
                "${rp}" -n ro.product.product.model ASUS_AI2201_F
            fi
            ;;
        *)
            return 1
            ;;
    esac

    printf '%s\n' "${mode}" > "${STATE_DIR}/fps_mode"
}

apply_zram_size() {
    target_gb="$1"
    case "${target_gb}" in
        2.0) target_bytes="2147483648" ;;
        2.5) target_bytes="2684354560" ;;
        3.0) target_bytes="3221225472" ;;
        *)   return 1 ;;
    esac

    if [ -b "/dev/block/zram0" ] && [ -e "/sys/block/zram0/disksize" ]; then
        cur_bytes="$(read_node "/sys/block/zram0/disksize" "0")"
        if [ "${cur_bytes}" != "${target_bytes}" ]; then
            sync
            write_node "/proc/sys/vm/drop_caches" "3"
            swapoff /dev/block/zram0 2>/dev/null || swapoff /dev/zram0 2>/dev/null || true
            write_node "/sys/block/zram0/reset" "1"
            write_node "/sys/block/zram0/comp_algorithm" "lz4"
            write_node "/sys/block/zram0/disksize" "${target_bytes}"
            mkswap /dev/block/zram0 >/dev/null 2>&1 || true
            swapon -p 32758 /dev/block/zram0 >/dev/null 2>&1 || swapon /dev/block/zram0 >/dev/null 2>&1 || true
        fi
        write_node "/proc/sys/vm/swappiness" "100"
        write_node "/proc/sys/vm/page-cluster" "0"
    fi

    printf '%s\n' "${target_gb}" > "${STATE_DIR}/zram_gb"
}

apply_charge_mode() {
    cmode="$1"
    batt_temp="$(read_node "/sys/class/power_supply/battery/temp" "300")"

    case "${cmode}" in
        normal)
            setprop persist.frost.charge.limit80 0 2>/dev/null || true
            for node in \
                /sys/class/power_supply/battery/constant_charge_current_max \
                /sys/class/power_supply/battery/input_current_limit \
                /sys/class/power_supply/usb/input_current_limit \
                /sys/class/power_supply/sgm4154x-charger/constant_charge_current; do
                write_node "${node}" "2000000"
            done
            ;;
        boost)
            setprop persist.frost.charge.limit80 0 2>/dev/null || true
            # Thermal safety guard: step back to 2.0A if battery exceeds 41.5C (415)
            if [ "${batt_temp}" -lt 415 ] 2>/dev/null; then
                target_ua="3000000"
            else
                target_ua="2000000"
            fi
            for node in \
                /sys/class/power_supply/battery/constant_charge_current_max \
                /sys/class/power_supply/battery/input_current_limit \
                /sys/class/power_supply/usb/input_current_limit \
                /sys/class/power_supply/sgm4154x-charger/constant_charge_current; do
                write_node "${node}" "${target_ua}"
            done
            ;;
        limit80)
            setprop persist.frost.charge.limit80 1 2>/dev/null || true
            for node in \
                /sys/class/power_supply/battery/constant_charge_current_max \
                /sys/class/power_supply/battery/input_current_limit \
                /sys/class/power_supply/usb/input_current_limit \
                /sys/class/power_supply/sgm4154x-charger/constant_charge_current; do
                write_node "${node}" "2000000"
            done
            ;;
        *)
            return 1
            ;;
    esac

    printf '%s\n' "${cmode}" > "${STATE_DIR}/charge_mode"
}

run_drop_caches_fstrim() {
    avail_before="$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)"
    [ -n "${avail_before}" ] || avail_before=0

    sync
    write_node "/proc/sys/vm/drop_caches" "3"
    write_node "/proc/sys/vm/compact_memory" "1"
    fstrim /data >/dev/null 2>&1 || sm fstrim >/dev/null 2>&1 || true
    fstrim /cache >/dev/null 2>&1 || true

    avail_after="$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)"
    [ -n "${avail_after}" ] || avail_after=0
    freed=$((avail_after - avail_before))
    [ "${freed}" -lt 0 ] && freed=0
    printf '%s' "${freed}" > "${STATE_DIR}/last_freed_mb"
}

emit_status_json() {
    prof="$(read_node "${STATE_DIR}/profile" "daily")"
    fps_mode="$(read_node "${STATE_DIR}/fps_mode" "off")"
    zram_gb="$(read_node "${STATE_DIR}/zram_gb" "2.5")"
    charge_mode="$(read_node "${STATE_DIR}/charge_mode" "normal")"
    last_freed="$(read_node "${STATE_DIR}/last_freed_mb" "0")"

    c0_cur="$(read_node "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq" "1305600")"
    c0_max="$(read_node "/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq" "1516800")"
    c4_cur="$(read_node "/sys/devices/system/cpu/cpu4/cpufreq/scaling_cur_freq" "1651200")"
    c4_max="$(read_node "/sys/devices/system/cpu/cpu4/cpufreq/scaling_max_freq" "2016000")"
    gov="$(read_node "/sys/devices/system/cpu/cpu4/cpufreq/scaling_governor" "schedutil")"

    c0_mhz=$((c0_cur / 1000))
    c0_max_mhz=$((c0_max / 1000))
    c4_mhz=$((c4_cur / 1000))
    c4_max_mhz=$((c4_max / 1000))

    mali_df="$(find_mali_devfreq)"
    gpu_load="0"
    gpu_mhz="650"
    if [ -r "/sys/class/misc/mali0/device/utilization" ]; then
        gpu_load="$(cat /sys/class/misc/mali0/device/utilization 2>/dev/null | tr -dc '0-9')"
    elif [ -n "${mali_df}" ] && [ -r "${mali_df}/load" ]; then
        gpu_load="$(cat "${mali_df}/load" 2>/dev/null | cut -d'@' -f1 | tr -dc '0-9')"
    fi
    [ -n "${gpu_load}" ] || gpu_load="12"
    if [ -n "${mali_df}" ] && [ -r "${mali_df}/cur_freq" ]; then
        gf="$(read_node "${mali_df}/cur_freq" "650000000")"
        if [ "${gf}" -gt 1000000 ] 2>/dev/null; then
            gpu_mhz=$((gf / 1000000))
        else
            gpu_mhz=$((gf / 1000))
        fi
    fi

    mem_total="$(awk '/MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)"
    mem_avail="$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)"
    swap_total="$(awk '/SwapTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)"
    swap_free="$(awk '/SwapFree:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)"
    [ -n "${mem_total}" ] || mem_total=3840
    [ -n "${mem_avail}" ] || mem_avail=1920
    [ -n "${swap_total}" ] || swap_total=2560
    [ -n "${swap_free}" ] || swap_free=2048
    mem_used=$((mem_total - mem_avail))
    swap_used=$((swap_total - swap_free))

    zram_algo="lz4"
    if [ -r "/sys/block/zram0/comp_algorithm" ]; then
        z_raw="$(cat /sys/block/zram0/comp_algorithm 2>/dev/null)"
        z_sel="$(printf '%s' "${z_raw}" | sed -n 's/.*\[\([^]]*\)\].*/\1/p')"
        [ -n "${z_sel}" ] && zram_algo="${z_sel}"
    fi

    batt_pct="$(read_node "/sys/class/power_supply/battery/capacity" "85")"
    batt_temp_raw="$(read_node "/sys/class/power_supply/battery/temp" "325")"
    batt_cur_raw="$(read_node "/sys/class/power_supply/battery/current_now" "-240000")"
    batt_volt_raw="$(read_node "/sys/class/power_supply/battery/voltage_now" "4120000")"
    batt_status="$(read_node "/sys/class/power_supply/battery/status" "Discharging")"

    batt_temp_c="$(awk -v t="${batt_temp_raw}" 'BEGIN { printf "%.1f", t / 10.0 }' 2>/dev/null || printf '32.5')"
    batt_cur_ma=$((batt_cur_raw / 1000))
    batt_volt_mv=$((batt_volt_raw / 1000))
    kver="$(uname -r 2>/dev/null | tr -d '\r\n\"')"
    [ -n "${kver}" ] || kver="5.4.242-frost-ksu-susfs"

    cat <<EOF
{
  "device": "POCO C40 (frost)",
  "soc": "JLQ JR510 + Mali-G52 MC1",
  "kernel": "${kver}",
  "profile": "${prof}",
  "fps_mode": "${fps_mode}",
  "zram_gb": "${zram_gb}",
  "charge_mode": "${charge_mode}",
  "last_freed_mb": ${last_freed},
  "cpu": {
    "little_mhz": ${c0_mhz},
    "little_max_mhz": ${c0_max_mhz},
    "big_mhz": ${c4_mhz},
    "big_max_mhz": ${c4_max_mhz},
    "governor": "${gov}"
  },
  "gpu": {
    "load_pct": ${gpu_load},
    "freq_mhz": ${gpu_mhz}
  },
  "memory": {
    "ram_total_mb": ${mem_total},
    "ram_used_mb": ${mem_used},
    "ram_avail_mb": ${mem_avail},
    "zram_total_mb": ${swap_total},
    "zram_used_mb": ${swap_used},
    "zram_algo": "${zram_algo}"
  },
  "battery": {
    "capacity_mah": 6000,
    "percent": ${batt_pct},
    "temp_c": ${batt_temp_c},
    "current_ma": ${batt_cur_ma},
    "voltage_mv": ${batt_volt_mv},
    "status": "${batt_status}"
  }
}
EOF
}

SUBCMD="${1:-daemon}"

case "${SUBCMD}" in
    status-json)
        emit_status_json
        ;;
    set-profile)
        apply_profile "${2:-daily}"
        emit_status_json
        ;;
    set-fps)
        apply_fps_mode "${2:-off}"
        emit_status_json
        ;;
    set-zram)
        apply_zram_size "${2:-2.5}"
        emit_status_json
        ;;
    set-charge)
        apply_charge_mode "${2:-normal}"
        emit_status_json
        ;;
    drop-caches-fstrim)
        run_drop_caches_fstrim
        emit_status_json
        ;;
    boot-init)
        apply_profile "$(read_node "${STATE_DIR}/profile" "daily")"
        apply_fps_mode "$(read_node "${STATE_DIR}/fps_mode" "off")"
        apply_zram_size "$(read_node "${STATE_DIR}/zram_gb" "2.5")"
        apply_charge_mode "$(read_node "${STATE_DIR}/charge_mode" "normal")"
        ;;
    daemon|*)
        # KernelSU-Next late_start background service
        (
            tries=0
            while [ "$(getprop sys.boot_completed 2>/dev/null)" != "1" ] && [ "${tries}" -lt 90 ]; do
                sleep 2
                tries=$((tries + 1))
            done
            sleep 3
            apply_profile "$(read_node "${STATE_DIR}/profile" "daily")"
            apply_fps_mode "$(read_node "${STATE_DIR}/fps_mode" "off")"
            apply_zram_size "$(read_node "${STATE_DIR}/zram_gb" "2.5")"
            apply_charge_mode "$(read_node "${STATE_DIR}/charge_mode" "normal")"
        ) >/dev/null 2>&1 &
        ;;
esac

exit 0
