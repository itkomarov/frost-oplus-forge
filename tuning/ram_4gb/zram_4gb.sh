#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — 4GB RAM ZRAM & VM Subsystem Initializer
# Target : Xiaomi POCO C40 (frost / JLQ JR510, 4GB LPDDR4x, 64GB eMMC 5.1)
# Config : 2.5 GB (2684354560 bytes) ZRAM, lz4 compression, low-latency VM
# ==============================================================================

ZRAM_BYTES="2684354560"
ZRAM_ALGO="lz4"
ZRAM_SYSFS="/sys/block/zram0"

log_kmsg() {
    if [ -w /dev/kmsg ]; then
        printf '<6>frost-zram: %s\n' "$1" > /dev/kmsg 2>/dev/null
    fi
}

write_val() {
    if [ -w "$1" ]; then
        printf '%s' "$2" > "$1" 2>/dev/null || true
    fi
}

# Disable any slow eMMC loop-backed Oplus nandswap devices if mounted
if [ -r /proc/swaps ]; then
    while IFS=' ' read -r swap_dev _rest; do
        case "$swap_dev" in
            /dev/block/loop*|/dev/loop*|*nandswap*)
                swapoff "$swap_dev" 2>/dev/null || true
                log_kmsg "Disabled eMMC loop swap device: $swap_dev"
                ;;
        esac
    done < /proc/swaps
fi

# Ensure zram0 control node exists
if [ ! -d "$ZRAM_SYSFS" ] && [ -r /sys/class/zram-control/hot_add ]; then
    cat /sys/class/zram-control/hot_add >/dev/null 2>&1 || true
fi

if [ -d "$ZRAM_SYSFS" ]; then
    if [ -b /dev/block/zram0 ]; then
        ZRAM_DEV="/dev/block/zram0"
    elif [ -b /dev/zram0 ]; then
        ZRAM_DEV="/dev/zram0"
    else
        ZRAM_DEV=""
    fi

    CUR_SIZE="0"
    if [ -r "${ZRAM_SYSFS}/disksize" ]; then
        read -r CUR_SIZE < "${ZRAM_SYSFS}/disksize" || CUR_SIZE="0"
    fi

    ZRAM_ACTIVE="0"
    if [ -n "$ZRAM_DEV" ] && [ -r /proc/swaps ]; then
        if grep -q "zram0" /proc/swaps 2>/dev/null; then
            ZRAM_ACTIVE="1"
        fi
    fi

    if [ "$ZRAM_ACTIVE" = "1" ] && [ "$CUR_SIZE" = "$ZRAM_BYTES" ]; then
        log_kmsg "zram0 already active at ${ZRAM_BYTES} bytes; refreshing VM sysctls"
    elif [ -n "$ZRAM_DEV" ]; then
        if [ "$ZRAM_ACTIVE" = "1" ]; then
            swapoff "$ZRAM_DEV" 2>/dev/null || true
        fi
        write_val "${ZRAM_SYSFS}/reset" "1"
        write_val "${ZRAM_SYSFS}/max_comp_streams" "8"

        if [ -w "${ZRAM_SYSFS}/comp_algorithm" ]; then
            if ! printf '%s' "$ZRAM_ALGO" > "${ZRAM_SYSFS}/comp_algorithm" 2>/dev/null; then
                printf '%s' "lzo-rle" > "${ZRAM_SYSFS}/comp_algorithm" 2>/dev/null || true
            fi
        fi

        write_val "${ZRAM_SYSFS}/disksize" "$ZRAM_BYTES"

        # Zero readahead and I/O stats overhead on RAM-backed swap block queue
        write_val "${ZRAM_SYSFS}/queue/read_ahead_kb" "0"
        write_val "${ZRAM_SYSFS}/queue/iostats" "0"
        write_val "${ZRAM_SYSFS}/queue/add_random" "0"

        if mkswap "$ZRAM_DEV" >/dev/null 2>&1; then
            swapon -p 32758 "$ZRAM_DEV" 2>/dev/null || swapon "$ZRAM_DEV" 2>/dev/null || true
            log_kmsg "Activated ${ZRAM_DEV} (${ZRAM_BYTES} bytes, algo=${ZRAM_ALGO})"
        else
            log_kmsg "WARN: mkswap failed on ${ZRAM_DEV}"
        fi
    fi
fi

# Apply 4GB LPDDR4x + ZRAM virtual memory parameters
write_val /proc/sys/vm/swappiness "100"
write_val /proc/sys/vm/page-cluster "0"
write_val /proc/sys/vm/dirty_background_ratio "5"
write_val /proc/sys/vm/dirty_ratio "15"
write_val /proc/sys/vm/vfs_cache_pressure "120"
write_val /proc/sys/vm/stat_interval "10"
write_val /proc/sys/vm/extra_free_kbytes "24576"
write_val /proc/sys/vm/watermark_scale_factor "20"

if command -v setprop >/dev/null 2>&1; then
    setprop sys.frost.zram.ready 1 2>/dev/null || true
fi

exit 0
