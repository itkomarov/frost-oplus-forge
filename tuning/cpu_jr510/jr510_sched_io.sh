#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — JLQ JR510 CPU, Cpuset, UClamp & eMMC 5.1 Tuner
# Target : POCO C40 (frost) — 4+4 Cortex-A55 (policy0 + policy4) + mmcblk0
# ==============================================================================

write_val() {
    if [ -w "$1" ]; then
        printf '%s' "$2" > "$1" 2>/dev/null || true
    fi
}

log_kmsg() {
    if [ -w /dev/kmsg ]; then
        printf '<6>frost-perf: %s\n' "$1" > /dev/kmsg 2>/dev/null
    fi
}

# 1. Silence excessive kernel printk UART/ringbuffer spam
write_val /proc/sys/kernel/printk "3 4 1 3"
write_val /proc/sys/kernel/printk_devkmsg "ratelimit"

# 2. JLQ JR510 dual Cortex-A55 cluster cpufreq tuning (policy0 & policy4)
for pol in /sys/devices/system/cpu/cpufreq/policy0 /sys/devices/system/cpu/cpufreq/policy4; do
    if [ -d "$pol" ]; then
        write_val "${pol}/scaling_governor" "schedutil"
        if [ -d "${pol}/schedutil" ]; then
            write_val "${pol}/schedutil/up_rate_limit_us" "500"
            write_val "${pol}/schedutil/down_rate_limit_us" "10000"
            write_val "${pol}/schedutil/hispeed_load" "85"
            if [ -r "${pol}/cpuinfo_max_freq" ] && [ -w "${pol}/schedutil/hispeed_freq" ]; then
                read -r max_khz < "${pol}/cpuinfo_max_freq" || max_khz=""
                if [ -n "$max_khz" ]; then
                    write_val "${pol}/schedutil/hispeed_freq" "$max_khz"
                fi
            fi
        fi
    fi
done

# 3. Cpuset core isolation (keep background daemons off big 2.0 GHz cluster)
if [ -d /dev/cpuset ]; then
    write_val /dev/cpuset/top-app/cpus "0-7"
    write_val /dev/cpuset/foreground/cpus "0-6"
    write_val /dev/cpuset/background/cpus "0-2"
    write_val /dev/cpuset/system-background/cpus "0-3"
    write_val /dev/cpuset/restricted/cpus "0-3"
fi

# 4. Top-app utilization clamping (uclamp / schedtune) — 15% floor for instant UI ramp
if [ -d /dev/cpuctl/top-app ]; then
    write_val /dev/cpuctl/top-app/cpu.uclamp.min "15"
    write_val /dev/cpuctl/top-app/cpu.uclamp.latency_sensitive "1"
    write_val /dev/cpuctl/foreground/cpu.uclamp.min "2"
    write_val /dev/cpuctl/background/cpu.uclamp.max "50"
    write_val /dev/cpuctl/system-background/cpu.uclamp.max "60"
fi

if [ -d /dev/stune/top-app ]; then
    write_val /dev/stune/top-app/schedtune.boost "15"
    write_val /dev/stune/top-app/schedtune.prefer_idle "1"
    write_val /dev/stune/foreground/schedtune.boost "2"
    write_val /dev/stune/foreground/schedtune.prefer_idle "1"
    write_val /dev/stune/background/schedtune.boost "0"
    write_val /dev/stune/background/schedtune.prefer_idle "0"
fi

# 5. Linux 5.4 CFS scheduler interactivity parameters
write_val /proc/sys/kernel/sched_migration_cost_ns "500000"
write_val /proc/sys/kernel/sched_min_granularity_ns "1500000"
write_val /proc/sys/kernel/sched_wakeup_granularity_ns "2000000"
write_val /proc/sys/kernel/sched_child_runs_first "0"
write_val /proc/sys/kernel/perf_cpu_time_max_percent "5"

# 6. eMMC 5.1 (mmcblk0) & logical dm-* block queue optimization
if [ -d /sys/block/mmcblk0/queue ]; then
    if [ -w /sys/block/mmcblk0/queue/scheduler ]; then
        if grep -q "mq-deadline" /sys/block/mmcblk0/queue/scheduler 2>/dev/null; then
            write_val /sys/block/mmcblk0/queue/scheduler "mq-deadline"
        fi
    fi
    write_val /sys/block/mmcblk0/queue/read_ahead_kb "256"
    write_val /sys/block/mmcblk0/queue/nr_requests "64"
    write_val /sys/block/mmcblk0/queue/rq_affinity "2"
    write_val /sys/block/mmcblk0/queue/iostats "0"
    write_val /sys/block/mmcblk0/queue/add_random "0"
fi

for dm_q in /sys/block/dm-*/queue; do
    if [ -d "$dm_q" ]; then
        write_val "${dm_q}/read_ahead_kb" "256"
        write_val "${dm_q}/rq_affinity" "2"
        write_val "${dm_q}/iostats" "0"
        write_val "${dm_q}/add_random" "0"
    fi
done

# 7. Ensure TCP BBR + FQ qdisc when compiled into frost 5.4.242 kernel
if [ -r /proc/sys/net/ipv4/tcp_available_congestion_control ]; then
    if grep -q "bbr" /proc/sys/net/ipv4/tcp_available_congestion_control 2>/dev/null; then
        write_val /proc/sys/net/core/default_qdisc "fq"
        write_val /proc/sys/net/ipv4/tcp_congestion_control "bbr"
    fi
fi

log_kmsg "Applied JR510 schedutil, cpuset, uclamp=15%, and mmcblk0 eMMC 5.1 tuning"

if command -v setprop >/dev/null 2>&1; then
    setprop sys.frost.perf.ready 1 2>/dev/null || true
fi

exit 0
