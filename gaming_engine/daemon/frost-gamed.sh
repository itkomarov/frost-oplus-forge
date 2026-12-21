#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Hardware-Level Gaming & Touch Boost Daemon
# Daemon : frost-gamed (/system/bin/frost-gamed.sh)
# Target : Xiaomi POCO C40 (frost)
#   - SoC   : JLQ JR510 (policy0: 4x A55 @ 1.5 GHz, policy4: 4x A55 @ 2.0 GHz)
#   - GPU   : ARM Mali-G52 MC1 Bifrost (mali_kbase / devfreq)
#   - Touch : Novatek nt36xxx capacitive controller (pinned to CPU7 in games)
#   - RAM   : 4 GB LPDDR4x + 2.5 GB LZ4 ZRAM
#
# Design : Pure POSIX /system/bin/sh, <0.1% CPU footprint, in-memory package
#          table, /proc top-app fast path, thermal safety envelope, instant
#          cool-down restore on exit to launcher/chat apps.
# ==============================================================================

PATH="/system/bin:/system/xbin:/vendor/bin:/product/bin:${PATH:-}"
export PATH

SYS_GAME_LIST="${SYS_GAME_LIST:-/system/etc/frost_gamed/game_packages.txt}"
USER_GAME_LIST="${USER_GAME_LIST:-/data/adb/frost_gamed/custom_packages.txt}"
STATE_DIR="${STATE_DIR:-/data/adb/frost_gamed}"
STATUS_FILE="${STATE_DIR}/status.json"

# JR510 Cortex-A55 frequency constants (kHz)
POL0_DIR="/sys/devices/system/cpu/cpufreq/policy0"
POL4_DIR="/sys/devices/system/cpu/cpufreq/policy4"

POL0_MIN_BALANCED="614400"
POL0_MIN_FLY="1056000"
POL0_MIN_GAME="1209600"
POL0_MAX_DEFAULT="1516800"

POL4_MIN_BALANCED="806400"
POL4_MIN_FLY="1344000"
POL4_MIN_GAME="1651200"
POL4_MIN_GAME_PEAK="2016000"
POL4_MIN_THERMAL_GUARD="1344000"
POL4_MAX_DEFAULT="2016000"

# Thermal safety thresholds (battery tenths of degC, SoC millidegC)
BATT_THERMAL_GUARD_DECIC="455"
SOC_THERMAL_GUARD_MILLIC="86000"

# In-memory state
GAME_DB="|"
GAME_DB_STAMP=""
MALI_DEVFREQ_DIR=""
MALI_KBASE_DIR=""
MALI_MIN_IDLE=""
MALI_MIN_BOOST=""
MALI_MAX_OPP=""
TOUCH_IRQ_LIST=""
GPU_IRQ_LIST=""

ACTIVE_STATE="uninitialized"
ACTIVE_PKG="none"
ACTIVE_TIER="none"
ACTIVE_SCALE="1.00"
LAST_CACHE_DROP_PKG=""
INTERVENTIONS_APPLIED_STAMP=""

log_kmsg() {
    if [ -w /dev/kmsg ]; then
        printf '<6>frost-gamed: %s\n' "$1" > /dev/kmsg 2>/dev/null || true
    fi
}

write_val() {
    node="$1"
    val="$2"
    if [ -e "$node" ]; then
        if [ ! -w "$node" ]; then
            chmod 0644 "$node" 2>/dev/null || true
        fi
        printf '%s' "$val" > "$node" 2>/dev/null || true
    fi
}

read_first_line() {
    node="$1"
    fallback="$2"
    if [ -r "$node" ]; then
        val=""
        read -r val < "$node" 2>/dev/null || val=""
        if [ -n "$val" ]; then
            printf '%s' "$val"
            return 0
        fi
    fi
    printf '%s' "$fallback"
}

get_prop_or() {
    prop_key="$1"
    def_val="$2"
    if command -v getprop >/dev/null 2>&1; then
        val="$(getprop "$prop_key" 2>/dev/null)"
        if [ -n "$val" ]; then
            printf '%s' "$val"
            return 0
        fi
    fi
    printf '%s' "$def_val"
}

set_prop_safe() {
    if command -v setprop >/dev/null 2>&1; then
        setprop "$1" "$2" 2>/dev/null || true
    fi
}

# Confine frost-gamed itself to efficiency cores 0-3 so it never perturbs big cores 4-7
confine_self_to_little_cluster() {
    if [ -w /dev/cpuset/system-background/tasks ]; then
        printf '%s' "$$" > /dev/cpuset/system-background/tasks 2>/dev/null || true
    elif [ -w /dev/cpuset/background/tasks ]; then
        printf '%s' "$$" > /dev/cpuset/background/tasks 2>/dev/null || true
    fi
    if command -v renice >/dev/null 2>&1; then
        renice -n 5 -p "$$" >/dev/null 2>&1 || true
    fi
}

# Compute lightweight modification stamp for game package lists without stat portability issues
compute_list_stamp() {
    stamp=""
    for f in "$SYS_GAME_LIST" "$USER_GAME_LIST"; do
        if [ -r "$f" ]; then
            sz="$(wc -c < "$f" 2>/dev/null | tr -d ' ')"
            stamp="${stamp}:${f}=${sz}"
        fi
    done
    printf '%s' "$stamp"
}

# Load game_packages.txt into an in-memory pipe-delimited lookup string:
#   |<pkg>:<scale>:<fps>:<tier>|<pkg2>:<scale2>:<fps2>:<tier2>|
load_game_database() {
    cur_stamp="$(compute_list_stamp)"
    if [ -n "$cur_stamp" ] && [ "$cur_stamp" = "$GAME_DB_STAMP" ] && [ "$GAME_DB" != "|" ]; then
        return 0
    fi

    db="|"
    count=0
    for list_file in "$SYS_GAME_LIST" "$USER_GAME_LIST"; do
        [ -r "$list_file" ] || continue
        while IFS='|' read -r raw_pkg raw_scale raw_fps raw_tier _extra || [ -n "$raw_pkg" ]; do
            # Strip comments and whitespace using POSIX parameter expansion
            line_check="${raw_pkg#"${raw_pkg%%[![:space:]]*}"}"
            case "$line_check" in
                ""|\#*) continue ;;
            esac
            pkg="${line_check%%[[:space:]]*}"
            scale="${raw_scale:-0.85}"
            fps="${raw_fps:-60}"
            tier="${raw_tier:-heavy}"
            scale="${scale%%[[:space:]#]*}"
            fps="${fps%%[[:space:]#]*}"
            tier="${tier%%[[:space:]#]*}"
            [ -n "$scale" ] || scale="0.85"
            [ -n "$fps" ] || fps="60"
            [ -n "$tier" ] || tier="heavy"

            case "$db" in
                *"|${pkg}:"*)
                    # Replace earlier entry if overridden by custom_packages.txt
                    prefix="${db%%"|${pkg}:"*}"
                    rest="${db#*"|${pkg}:"}"
                    rest="${rest#*|}"
                    db="${prefix}|${pkg}:${scale}:${fps}:${tier}|${rest}"
                    ;;
                *)
                    db="${db}${pkg}:${scale}:${fps}:${tier}|"
                    count=$((count + 1))
                    ;;
            esac
        done < "$list_file"
    done

    GAME_DB="$db"
    GAME_DB_STAMP="$cur_stamp"
    log_kmsg "Loaded ${count} game profile entries into memory"
}

# Pure POSIX in-memory lookup: sets FOUND_SCALE, FOUND_FPS, FOUND_TIER and returns 0 on match
lookup_game_pkg() {
    q_pkg="$1"
    [ -n "$q_pkg" ] || return 1
    case "$GAME_DB" in
        *"|${q_pkg}:"*)
            tail_part="${GAME_DB#*"|${q_pkg}:"}"
            entry="${tail_part%%|*}"
            FOUND_SCALE="${entry%%:*}"
            rem="${entry#*:}"
            FOUND_FPS="${rem%%:*}"
            FOUND_TIER="${rem#*:}"
            return 0
            ;;
    esac
    return 1
}

# Discover ARM Mali-G52 devfreq and kbase control directories + OPP bounds
discover_mali_gpu() {
    if [ -z "$MALI_DEVFREQ_DIR" ] || [ ! -d "$MALI_DEVFREQ_DIR" ]; then
        for cand in \
            /sys/class/devfreq/*mali* \
            /sys/devices/platform/soc/*mali*/devfreq/* \
            /sys/devices/platform/*mali*/devfreq/* \
            /sys/class/misc/mali0/device/devfreq/* \
            /sys/class/devfreq/*gpu*; do
            if [ -d "$cand" ]; then
                MALI_DEVFREQ_DIR="$cand"
                break
            fi
        done
    fi

    if [ -z "$MALI_KBASE_DIR" ] || [ ! -d "$MALI_KBASE_DIR" ]; then
        for kcand in \
            /sys/class/misc/mali0/device \
            /sys/devices/platform/soc/*mali* \
            /sys/devices/platform/*mali*; do
            if [ -d "$kcand" ]; then
                MALI_KBASE_DIR="$kcand"
                break
            fi
        done
    fi

    if [ -n "$MALI_DEVFREQ_DIR" ] && [ -z "$MALI_MAX_OPP" ]; then
        avail="$(read_first_line "${MALI_DEVFREQ_DIR}/available_frequencies" "")"
        if [ -n "$avail" ]; then
            lowest=""
            highest=""
            second_highest=""
            for opp in $avail; do
                case "$opp" in
                    *[!0-9]*|"") continue ;;
                esac
                if [ -z "$lowest" ] || [ "$opp" -lt "$lowest" ]; then
                    lowest="$opp"
                fi
                if [ -z "$highest" ] || [ "$opp" -gt "$highest" ]; then
                    second_highest="$highest"
                    highest="$opp"
                elif [ -z "$second_highest" ] || [ "$opp" -gt "$second_highest" ]; then
                    if [ "$opp" -lt "$highest" ]; then
                        second_highest="$opp"
                    fi
                fi
            done
            MALI_MIN_IDLE="$lowest"
            MALI_MAX_OPP="$highest"
            MALI_MIN_BOOST="${second_highest:-$highest}"
        else
            MALI_MIN_IDLE="$(read_first_line "${MALI_DEVFREQ_DIR}/min_freq" "")"
            MALI_MAX_OPP="$(read_first_line "${MALI_DEVFREQ_DIR}/max_freq" "")"
            MALI_MIN_BOOST="$MALI_MAX_OPP"
        fi
    fi
}

# Discover Novatek nt36xxx / touchscreen IRQs and Mali GPU IRQs
discover_hardware_irqs() {
    t_irqs=""
    g_irqs=""

    # 1. Scan /proc/irq/<num>/<handler_dir> action directories
    for action_dir in /proc/irq/*/*; do
        [ -d "$action_dir" ] || continue
        action_name="${action_dir##*/}"
        irq_parent="${action_dir%/*}"
        irq_num="${irq_parent##*/}"
        case "$irq_num" in
            *[!0-9]*|"") continue ;;
        esac

        case "$action_name" in
            *nt36xxx*|*nt36*|*novatek*|*nvt*|*touch*|*tp_irq*|*fts_ts*|*goodix*)
                case " $t_irqs " in
                    *" $irq_num "*) ;;
                    *) t_irqs="${t_irqs} ${irq_num}" ;;
                esac
                ;;
            *mali*|*gpu*)
                case " $g_irqs " in
                    *" $irq_num "*) ;;
                    *) g_irqs="${g_irqs} ${irq_num}" ;;
                esac
                ;;
        esac
    done

    # 2. Fallback scan of /proc/interrupts if /proc/irq subdirectories are restricted
    if [ -z "$t_irqs" ] && [ -r /proc/interrupts ]; then
        while IFS= read -r intr_line; do
            case "$intr_line" in
                *nt36xxx*|*nt36*|*novatek*|*nvt_ts*|*touch*|*tp_irq*|*fts_ts*)
                    trimmed="${intr_line#"${intr_line%%[![:space:]]*}"}"
                    inum="${trimmed%%:*}"
                    case "$inum" in
                        *[!0-9]*|"") ;;
                        *)
                            case " $t_irqs " in
                                *" $inum "*) ;;
                                *) t_irqs="${t_irqs} ${inum}" ;;
                            esac
                            ;;
                    esac
                    ;;
            esac
        done < /proc/interrupts
    fi

    TOUCH_IRQ_LIST="${t_irqs# }"
    GPU_IRQ_LIST="${g_irqs# }"
}

cpu_id_to_hex_mask() {
    case "$1" in
        0) printf '01' ;;
        1) printf '02' ;;
        2) printf '04' ;;
        3) printf '08' ;;
        4) printf '10' ;;
        5) printf '20' ;;
        6) printf '40' ;;
        7) printf '80' ;;
        "0-3") printf '0f' ;;
        "4-7") printf 'f0' ;;
        *) printf 'ff' ;;
    esac
}

pin_irq_list() {
    irqs="$1"
    cpu_list="$2"
    [ -n "$irqs" ] || return 0
    hex_mask="$(cpu_id_to_hex_mask "$cpu_list")"
    for irq in $irqs; do
        if [ -e "/proc/irq/${irq}/smp_affinity_list" ]; then
            write_val "/proc/irq/${irq}/smp_affinity_list" "$cpu_list"
        elif [ -e "/proc/irq/${irq}/smp_affinity" ]; then
            write_val "/proc/irq/${irq}/smp_affinity" "$hex_mask"
        fi
    done
}

set_novatek_touch_game_mode() {
    mode_val="$1"
    for tp_node in \
        /proc/touchpanel/game_switch_enable \
        /sys/touchpanel/game_switch_enable \
        /proc/nvt_game_mode \
        /sys/bus/i2c/drivers/nt36xxx/*/game_mode \
        /sys/class/touch/touch_dev/palm_sensor; do
        if [ -e "$tp_node" ]; then
            write_val "$tp_node" "$mode_val"
        fi
    done
}

# Fast non-blocking screen state check (returns 0 when screen is ON, 1 when OFF)
is_screen_awake() {
    for bl in \
        /sys/class/leds/lcd-backlight/brightness \
        /sys/class/backlight/*/brightness; do
        if [ -r "$bl" ]; then
            bval="$(read_first_line "$bl" "1")"
            case "$bval" in
                0) return 1 ;;
                *[0-9]*) return 0 ;;
            esac
        fi
    done
    return 0
}

# Check thermal headroom (returns 0 if hot >= guard threshold, 1 if cool)
is_thermally_hot() {
    batt_t="$(read_first_line /sys/class/power_supply/battery/temp "320")"
    case "$batt_t" in
        *[!0-9-]*) batt_t="320" ;;
    esac
    if [ "$batt_t" -ge "$BATT_THERMAL_GUARD_DECIC" ] 2>/dev/null; then
        return 0
    fi

    for tz in /sys/class/thermal/thermal_zone0/temp /sys/class/thermal/thermal_zone1/temp; do
        if [ -r "$tz" ]; then
            st="$(read_first_line "$tz" "45000")"
            case "$st" in
                *[!0-9-]*) continue ;;
            esac
            if [ "$st" -ge "$SOC_THERMAL_GUARD_MILLIC" ] 2>/dev/null; then
                return 0
            fi
        fi
    done
    return 1
}

# Ultra-low-overhead foreground package detection:
# 1. Inspects /dev/cpuset/top-app/cgroup.procs (or tasks) -> /proc/<pid>/cmdline (zero Java IPC!)
# 2. Falls back to dumpsys activity/window only if /dev/cpuset/top-app yields no valid package.
detect_foreground_pkg() {
    if ! is_screen_awake; then
        printf '__SCREEN_OFF__'
        return 0
    fi

    procs_file=""
    if [ -r /dev/cpuset/top-app/cgroup.procs ]; then
        procs_file="/dev/cpuset/top-app/cgroup.procs"
    elif [ -r /dev/cpuset/top-app/tasks ]; then
        procs_file="/dev/cpuset/top-app/tasks"
    fi

    last_valid_pkg=""
    if [ -n "$procs_file" ]; then
        # Collect unique PIDs (focusing on the tail where newly resumed UI process sits)
        pid_window=""
        while IFS= read -r pid; do
            [ -n "$pid" ] || continue
            pid_window="${pid_window} ${pid}"
            # Bound window length to last ~12 entries to keep loop O(1)
            set -- $pid_window
            if [ "$#" -gt 12 ]; then
                shift
                pid_window="$*"
            fi
        done < "$procs_file"

        for pid in $pid_window; do
            [ -r "/proc/${pid}/cmdline" ] || continue
            raw_cmd="$(tr '\000' ' ' < "/proc/${pid}/cmdline" 2>/dev/null)"
            raw_cmd="${raw_cmd%% *}"
            pkg_cand="${raw_cmd%%:*}"
            case "$pkg_cand" in
                ""|/*|system_server|surfaceflinger|com.android.systemui|android.*|webview_zygote*|zygote*)
                    continue
                    ;;
                *.*)
                    # If any top-app process matches a known game, return it immediately!
                    if lookup_game_pkg "$pkg_cand"; then
                        printf '%s' "$pkg_cand"
                        return 0
                    fi
                    last_valid_pkg="$pkg_cand"
                    ;;
            esac
        done
    fi

    if [ -n "$last_valid_pkg" ]; then
        printf '%s' "$last_valid_pkg"
        return 0
    fi

    # Fallback: lightweight dumpsys activity topResumedActivity parse
    if command -v dumpsys >/dev/null 2>&1; then
        resumed="$(dumpsys activity activities 2>/dev/null | grep -E 'topResumedActivity|mResumedActivity' | head -n 1)"
        if [ -n "$resumed" ]; then
            # Extract token before '/' (e.g., u0 com.tencent.ig/com.epicgames.ue4.GameActivity)
            slash_prefix="${resumed%%/*}"
            fg_pkg="${slash_prefix##* }"
            case "$fg_pkg" in
                *.*)
                    printf '%s' "$fg_pkg"
                    return 0
                    ;;
            esac
        fi
    fi

    printf 'unknown'
}

# Pre-seed Android 12 GameManager overlay configs for all registered games on boot
sync_all_game_overlays() {
    downscale_on="$(get_prop_or persist.frost.gamed.downscale 1)"
    override_scale="$(get_prop_or persist.frost.gamed.default_scale "")"
    stamp="${GAME_DB_STAMP}:ds=${downscale_on}:ovr=${override_scale}"
    if [ "$stamp" = "$INTERVENTIONS_APPLIED_STAMP" ]; then
        return 0
    fi

    command -v device_config >/dev/null 2>&1 || return 0

    rest="${GAME_DB#|}"
    while [ -n "$rest" ]; do
        item="${rest%%|*}"
        rest="${rest#*|}"
        [ -n "$item" ] || continue

        pkg="${item%%:*}"
        rem1="${item#*:}"
        scale="${rem1%%:*}"
        rem2="${rem1#*:}"
        fps="${rem2%%:*}"

        eff_scale="1.0"
        if [ "$downscale_on" = "1" ]; then
            eff_scale="$scale"
            if [ "$eff_scale" = "1.00" ]; then
                eff_scale="1.0"
            fi
        fi

        device_config put game_overlay "$pkg" \
            "mode=2,downscaleFactor=${eff_scale},fps=${fps}:mode=3,downscaleFactor=0.70,fps=30" \
            >/dev/null 2>&1 || true
    done

    INTERVENTIONS_APPLIED_STAMP="$stamp"
}

# Apply Android 12 Game Mode 2 + optional Mali-G52 resolution downscale for active game
apply_game_intervention_for_pkg() {
    pkg="$1"
    pkg_scale="$2"
    pkg_fps="$3"
    [ -n "$pkg" ] && [ "$pkg" != "none" ] && [ "$pkg" != "profile_forced" ] || return 0

    downscale_on="$(get_prop_or persist.frost.gamed.downscale 1)"
    eff_scale="1.0"
    if [ "$downscale_on" = "1" ] && [ "$pkg_scale" != "1.00" ] && [ "$pkg_scale" != "1.0" ]; then
        eff_scale="${pkg_scale:-0.85}"
    fi

    if command -v device_config >/dev/null 2>&1; then
        device_config put game_overlay "$pkg" \
            "mode=2,downscaleFactor=${eff_scale},fps=${pkg_fps:-60}:mode=3,downscaleFactor=0.70,fps=30" \
            >/dev/null 2>&1 || true
    fi

    if command -v cmd >/dev/null 2>&1; then
        cmd game mode 2 "$pkg" >/dev/null 2>&1 || cmd game set --mode 2 "$pkg" >/dev/null 2>&1 || true
        if [ "$downscale_on" = "1" ] && [ "$eff_scale" != "1.0" ]; then
            cmd game downscale "$eff_scale" "$pkg" >/dev/null 2>&1 || true
        else
            cmd game downscale disable "$pkg" >/dev/null 2>&1 || true
        fi
    fi
}

# Boost JR510 policy4/policy0, Mali-G52 GPU, Novatek touch IRQ, and drop clean pagecache
apply_gaming_boost() {
    pkg="$1"
    scale="$2"
    fps="$3"
    tier="$4"

    discover_mali_gpu
    if [ -z "$TOUCH_IRQ_LIST" ]; then
        discover_hardware_irqs
    fi

    pol0_max="$(read_first_line "${POL0_DIR}/cpuinfo_max_freq" "$POL0_MAX_DEFAULT")"
    pol4_max="$(read_first_line "${POL4_DIR}/cpuinfo_max_freq" "$POL4_MAX_DEFAULT")"

    target_pol4_min="$POL4_MIN_GAME"
    target_uclamp="45"
    target_stune="35"

    if [ "$tier" = "heavy" ] || [ "$tier" = "competitive" ]; then
        target_pol4_min="$POL4_MIN_GAME_PEAK"
        target_uclamp="55"
        target_stune="45"
    fi

    # Thermal guardrail: step back min floor to 1.34 GHz if battery >= 45.5C or SoC >= 86C
    thermal_clamped="0"
    if is_thermally_hot; then
        target_pol4_min="$POL4_MIN_THERMAL_GUARD"
        target_uclamp="30"
        thermal_clamped="1"
    fi

    # Clamp target_pol4_min to hardware max
    if [ "$target_pol4_min" -gt "$pol4_max" ] 2>/dev/null; then
        target_pol4_min="$pol4_max"
    fi

    # 1. Boost JR510 policy4 (4x Cortex-A55 @ 2.0 GHz big cluster)
    if [ -d "$POL4_DIR" ]; then
        write_val "${POL4_DIR}/scaling_governor" "schedutil"
        write_val "${POL4_DIR}/scaling_max_freq" "$pol4_max"
        write_val "${POL4_DIR}/scaling_min_freq" "$target_pol4_min"
        if [ -d "${POL4_DIR}/schedutil" ]; then
            write_val "${POL4_DIR}/schedutil/hispeed_freq" "$pol4_max"
            write_val "${POL4_DIR}/schedutil/hispeed_load" "65"
            write_val "${POL4_DIR}/schedutil/up_rate_limit_us" "0"
            write_val "${POL4_DIR}/schedutil/down_rate_limit_us" "30000"
        fi
    fi

    # 2. Boost JR510 policy0 (4x Cortex-A55 @ 1.5 GHz little cluster)
    if [ -d "$POL0_DIR" ]; then
        write_val "${POL0_DIR}/scaling_governor" "schedutil"
        write_val "${POL0_DIR}/scaling_max_freq" "$pol0_max"
        write_val "${POL0_DIR}/scaling_min_freq" "$POL0_MIN_GAME"
        if [ -d "${POL0_DIR}/schedutil" ]; then
            write_val "${POL0_DIR}/schedutil/hispeed_freq" "$pol0_max"
            write_val "${POL0_DIR}/schedutil/hispeed_load" "70"
            write_val "${POL0_DIR}/schedutil/up_rate_limit_us" "0"
            write_val "${POL0_DIR}/schedutil/down_rate_limit_us" "25000"
        fi
    fi

    # 3. Top-app UClamp / Schedtune & Cpuset isolation
    write_val /dev/cpuctl/top-app/cpu.uclamp.min "$target_uclamp"
    write_val /dev/cpuctl/top-app/cpu.uclamp.latency_sensitive "1"
    write_val /dev/stune/top-app/schedtune.boost "$target_stune"
    write_val /dev/stune/top-app/schedtune.prefer_idle "1"
    write_val /dev/cpuset/top-app/cpus "0-7"
    write_val /dev/cpuset/foreground/cpus "0-6"
    write_val /dev/cpuset/background/cpus "0-1"
    write_val /dev/cpuset/system-background/cpus "0-2"

    # 4. Boost ARM Mali-G52 MC1 Bifrost GPU min_freq & upthreshold
    if [ -n "$MALI_DEVFREQ_DIR" ] && [ -d "$MALI_DEVFREQ_DIR" ]; then
        gpu_floor="$MALI_MIN_BOOST"
        if [ "$tier" = "heavy" ] && [ "$thermal_clamped" = "0" ] && [ -n "$MALI_MAX_OPP" ]; then
            gpu_floor="$MALI_MAX_OPP"
        fi
        [ -n "$MALI_MAX_OPP" ] && write_val "${MALI_DEVFREQ_DIR}/max_freq" "$MALI_MAX_OPP"
        [ -n "$gpu_floor" ] && write_val "${MALI_DEVFREQ_DIR}/min_freq" "$gpu_floor"
        write_val "${MALI_DEVFREQ_DIR}/polling_interval" "16"
        write_val "${MALI_DEVFREQ_DIR}/upthreshold" "45"
        write_val "${MALI_DEVFREQ_DIR}/downdifferential" "15"
    fi
    if [ -n "$MALI_KBASE_DIR" ] && [ -d "$MALI_KBASE_DIR" ]; then
        write_val "${MALI_KBASE_DIR}/upthreshold" "45"
        write_val "${MALI_KBASE_DIR}/dvfs_upthreshold" "45"
        if [ -r "${MALI_KBASE_DIR}/power_policy" ]; then
            if grep -q "coarse_demand" "${MALI_KBASE_DIR}/power_policy" 2>/dev/null; then
                write_val "${MALI_KBASE_DIR}/power_policy" "coarse_demand"
            fi
        fi
    fi

    # 5. Pin Novatek nt36xxx touchscreen IRQ to fast core 7 (and Mali IRQ to core 6)
    touch_cpu="$(get_prop_or persist.frost.gamed.touch_irq_cpu 7)"
    gpu_cpu="$(get_prop_or persist.frost.gamed.gpu_irq_cpu 6)"
    pin_irq_list "$TOUCH_IRQ_LIST" "$touch_cpu"
    pin_irq_list "$GPU_IRQ_LIST" "$gpu_cpu"
    set_novatek_touch_game_mode "1"

    # 6. One-shot pagecache reclamation + GameManager intervention on fresh game entry
    if [ "$pkg" != "$LAST_CACHE_DROP_PKG" ]; then
        if [ "$pkg" != "none" ] && [ "$pkg" != "profile_forced" ]; then
            apply_game_intervention_for_pkg "$pkg" "$scale" "$fps"
        fi
        write_val /proc/sys/vm/drop_caches "1"
        LAST_CACHE_DROP_PKG="$pkg"
        log_kmsg "BOOST engaged for ${pkg} (tier=${tier}, scale=${scale}, touch_irq_cpu=${touch_cpu})"
    fi

    ACTIVE_STATE="boosted"
    ACTIVE_PKG="$pkg"
    ACTIVE_TIER="$tier"
    ACTIVE_SCALE="$scale"
    set_prop_safe sys.frost.gamed.state "boosted"
    set_prop_safe sys.frost.gamed.active_pkg "$pkg"
    write_status_snapshot "$thermal_clamped"
}

# Immediately restore cool, battery-friendly clocks on exit to launcher/chat apps
restore_cool_profile() {
    base_profile="$(get_prop_or persist.frost.profile balanced)"
    discover_mali_gpu
    if [ -z "$TOUCH_IRQ_LIST" ]; then
        discover_hardware_irqs
    fi

    pol0_max="$(read_first_line "${POL0_DIR}/cpuinfo_max_freq" "$POL0_MAX_DEFAULT")"
    pol4_max="$(read_first_line "${POL4_DIR}/cpuinfo_max_freq" "$POL4_MAX_DEFAULT")"

    case "$base_profile" in
        fly)
            r_pol0_min="$POL0_MIN_FLY"
            r_pol4_min="$POL4_MIN_FLY"
            r_up_rate="0"
            r_down_rate="25000"
            r_hispeed_load="80"
            r_uclamp="30"
            r_stune="25"
            ;;
        eco)
            r_pol0_min="$POL0_MIN_BALANCED"
            r_pol4_min="$POL4_MIN_BALANCED"
            r_up_rate="4000"
            r_down_rate="2000"
            r_hispeed_load="90"
            r_uclamp="0"
            r_stune="0"
            ;;
        *)
            # Default: balanced / daily cool profile
            r_pol0_min="$POL0_MIN_BALANCED"
            r_pol4_min="$POL4_MIN_BALANCED"
            r_up_rate="500"
            r_down_rate="10000"
            r_hispeed_load="85"
            r_uclamp="15"
            r_stune="10"
            ;;
    esac

    if [ -d "$POL4_DIR" ]; then
        write_val "${POL4_DIR}/scaling_governor" "schedutil"
        write_val "${POL4_DIR}/scaling_min_freq" "$r_pol4_min"
        write_val "${POL4_DIR}/scaling_max_freq" "$pol4_max"
        if [ -d "${POL4_DIR}/schedutil" ]; then
            write_val "${POL4_DIR}/schedutil/hispeed_freq" "$pol4_max"
            write_val "${POL4_DIR}/schedutil/hispeed_load" "$r_hispeed_load"
            write_val "${POL4_DIR}/schedutil/up_rate_limit_us" "$r_up_rate"
            write_val "${POL4_DIR}/schedutil/down_rate_limit_us" "$r_down_rate"
        fi
    fi

    if [ -d "$POL0_DIR" ]; then
        write_val "${POL0_DIR}/scaling_governor" "schedutil"
        write_val "${POL0_DIR}/scaling_min_freq" "$r_pol0_min"
        write_val "${POL0_DIR}/scaling_max_freq" "$pol0_max"
        if [ -d "${POL0_DIR}/schedutil" ]; then
            write_val "${POL0_DIR}/schedutil/hispeed_freq" "$pol0_max"
            write_val "${POL0_DIR}/schedutil/hispeed_load" "$r_hispeed_load"
            write_val "${POL0_DIR}/schedutil/up_rate_limit_us" "$r_up_rate"
            write_val "${POL0_DIR}/schedutil/down_rate_limit_us" "$r_down_rate"
        fi
    fi

    write_val /dev/cpuctl/top-app/cpu.uclamp.min "$r_uclamp"
    write_val /dev/cpuctl/top-app/cpu.uclamp.latency_sensitive "1"
    write_val /dev/stune/top-app/schedtune.boost "$r_stune"
    write_val /dev/stune/top-app/schedtune.prefer_idle "1"
    write_val /dev/cpuset/top-app/cpus "0-7"
    write_val /dev/cpuset/foreground/cpus "0-6"
    write_val /dev/cpuset/background/cpus "0-2"
    write_val /dev/cpuset/system-background/cpus "0-3"

    # Restore Mali-G52 GPU to cool on-demand floor
    if [ -n "$MALI_DEVFREQ_DIR" ] && [ -d "$MALI_DEVFREQ_DIR" ]; then
        write_val "${MALI_DEVFREQ_DIR}/governor" "simple_ondemand"
        [ -n "$MALI_MIN_IDLE" ] && write_val "${MALI_DEVFREQ_DIR}/min_freq" "$MALI_MIN_IDLE"
        [ -n "$MALI_MAX_OPP" ] && write_val "${MALI_DEVFREQ_DIR}/max_freq" "$MALI_MAX_OPP"
        write_val "${MALI_DEVFREQ_DIR}/polling_interval" "50"
        write_val "${MALI_DEVFREQ_DIR}/upthreshold" "80"
        write_val "${MALI_DEVFREQ_DIR}/downdifferential" "10"
    fi
    if [ -n "$MALI_KBASE_DIR" ] && [ -d "$MALI_KBASE_DIR" ]; then
        write_val "${MALI_KBASE_DIR}/upthreshold" "80"
        write_val "${MALI_KBASE_DIR}/dvfs_upthreshold" "80"
    fi

    # Return touchscreen & GPU IRQs to cool efficiency cluster (0-3)
    pin_irq_list "$TOUCH_IRQ_LIST" "0-3"
    pin_irq_list "$GPU_IRQ_LIST" "0-3"
    set_novatek_touch_game_mode "0"

    ACTIVE_STATE="cool_${base_profile}"
    ACTIVE_PKG="none"
    ACTIVE_TIER="none"
    ACTIVE_SCALE="1.00"
    LAST_CACHE_DROP_PKG=""
    set_prop_safe sys.frost.gamed.state "idle"
    set_prop_safe sys.frost.gamed.active_pkg "none"
    write_status_snapshot "0"
    log_kmsg "Restored cool ${base_profile} frequencies and IRQ affinity (0-3)"
}

write_status_snapshot() {
    therm_guard="${1:-0}"
    mkdir -p "$STATE_DIR" 2>/dev/null || return 0
    p4_min="$(read_first_line "${POL4_DIR}/scaling_min_freq" "0")"
    p4_cur="$(read_first_line "${POL4_DIR}/scaling_cur_freq" "0")"
    g_min="0"
    if [ -n "$MALI_DEVFREQ_DIR" ]; then
        g_min="$(read_first_line "${MALI_DEVFREQ_DIR}/min_freq" "0")"
    fi
    cat <<EOF > "${STATUS_FILE}.tmp" 2>/dev/null || return 0
{
  "daemon": "frost-gamed",
  "state": "${ACTIVE_STATE}",
  "active_package": "${ACTIVE_PKG}",
  "tier": "${ACTIVE_TIER}",
  "render_scale": "${ACTIVE_SCALE}",
  "policy4_min_khz": ${p4_min},
  "policy4_cur_khz": ${p4_cur},
  "mali_min_freq": ${g_min},
  "touch_irqs": "${TOUCH_IRQ_LIST}",
  "thermal_guard_active": ${therm_guard}
}
EOF
    mv -f "${STATUS_FILE}.tmp" "$STATUS_FILE" 2>/dev/null || true
}

run_daemon_loop() {
    confine_self_to_little_cluster
    mkdir -p "$STATE_DIR" 2>/dev/null || true

    # Wait for Android boot completion before polling ActivityManager/cpuset
    boot_wait=0
    while [ "$(get_prop_or sys.boot_completed 0)" != "1" ] && [ "$boot_wait" -lt 90 ]; do
        sleep 2
        boot_wait=$((boot_wait + 1))
    done

    load_game_database
    discover_mali_gpu
    discover_hardware_irqs
    sync_all_game_overlays
    set_prop_safe sys.frost.gamed.ready "1"
    log_kmsg "Daemon online (touch_irqs='${TOUCH_IRQ_LIST:-none}', mali='${MALI_DEVFREQ_DIR:-none}')"

    while :; do
        enabled="$(get_prop_or persist.frost.gamed.enable 1)"
        if [ "$enabled" = "0" ] || [ "$enabled" = "false" ]; then
            if [ "$ACTIVE_STATE" = "boosted" ]; then
                restore_cool_profile
            fi
            sleep 6
            continue
        fi

        load_game_database
        sync_all_game_overlays

        sys_profile="$(get_prop_or persist.frost.profile balanced)"
        poll_sec="$(get_prop_or persist.frost.gamed.poll_sec 3)"
        case "$poll_sec" in
            *[!0-9]*|"") poll_sec=3 ;;
        esac
        [ "$poll_sec" -lt 2 ] && poll_sec=2

        fg_pkg="$(detect_foreground_pkg)"

        if [ "$fg_pkg" = "__SCREEN_OFF__" ]; then
            if [ "$ACTIVE_STATE" = "boosted" ] || [ "$ACTIVE_STATE" = "uninitialized" ]; then
                restore_cool_profile
            fi
            sleep 5
            continue
        fi

        if lookup_game_pkg "$fg_pkg"; then
            # Listed game in foreground: apply or thermally refresh boost
            if [ "$ACTIVE_STATE" != "boosted" ] || [ "$ACTIVE_PKG" != "$fg_pkg" ]; then
                apply_gaming_boost "$fg_pkg" "$FOUND_SCALE" "$FOUND_FPS" "$FOUND_TIER"
            elif is_thermally_hot; then
                apply_gaming_boost "$fg_pkg" "$FOUND_SCALE" "$FOUND_FPS" "$FOUND_TIER"
            fi
            sleep "$poll_sec"
            continue
        fi

        if [ "$sys_profile" = "gaming" ] || [ "$sys_profile" = "hyper" ]; then
            # User explicitly forced persistent Gaming Mode in Frost Control Center
            def_scale="$(get_prop_or persist.frost.gamed.default_scale 0.85)"
            if [ "$ACTIVE_STATE" != "boosted" ] || [ "$ACTIVE_PKG" != "profile_forced" ]; then
                apply_gaming_boost "profile_forced" "$def_scale" "60" "heavy"
            elif is_thermally_hot; then
                apply_gaming_boost "profile_forced" "$def_scale" "60" "heavy"
            fi
            sleep "$poll_sec"
            continue
        fi

        # Non-game foreground app (Launcher, Telegram, Browser, etc.)
        desired_cool="cool_${sys_profile}"
        if [ "$ACTIVE_STATE" != "$desired_cool" ]; then
            restore_cool_profile
        fi

        sleep "$poll_sec"
    done
}

case "${1:---daemon}" in
    --daemon|"")
        run_daemon_loop
        ;;
    --restore)
        load_game_database
        restore_cool_profile
        ;;
    --boost)
        load_game_database
        target_pkg="${2:-profile_forced}"
        if lookup_game_pkg "$target_pkg"; then
            apply_gaming_boost "$target_pkg" "$FOUND_SCALE" "$FOUND_FPS" "$FOUND_TIER"
        else
            def_scale="$(get_prop_or persist.frost.gamed.default_scale 0.85)"
            apply_gaming_boost "$target_pkg" "$def_scale" "60" "heavy"
        fi
        ;;
    --apply-interventions)
        load_game_database
        sync_all_game_overlays
        ;;
    --status)
        if [ -r "$STATUS_FILE" ]; then
            cat "$STATUS_FILE"
        else
            printf '{"daemon":"frost-gamed","state":"stopped"}\n'
        fi
        ;;
    *)
        printf 'Usage: %s [--daemon|--restore|--boost <pkg>|--apply-interventions|--status]\n' "$0" >&2
        exit 1
        ;;
esac

exit 0
