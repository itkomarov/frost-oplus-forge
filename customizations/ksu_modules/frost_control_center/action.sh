#!/system/bin/sh
# ==============================================================================
# FROST CONTROL CENTER — KernelSU-Next Quick Action Button Handler
# Cycles active performance profile and flushes pagecache + runs FSTRIM.
# ==============================================================================

MODDIR="${0%/*}"
STATE_DIR="/data/adb/frost_cc"
CUR="$(cat "${STATE_DIR}/profile" 2>/dev/null | tr -d ' \r\n')"

case "${CUR}" in
    eco)   NEXT="daily" ;;
    daily) NEXT="fly"   ;;
    fly)   NEXT="hyper" ;;
    hyper) NEXT="eco"   ;;
    *)     NEXT="daily" ;;
esac

echo "========================================================"
echo "  FROST CONTROL CENTER — POCO C40 (JLQ JR510 / 6000mAh)"
echo "========================================================"
echo "[*] Switching Performance Profile: ${CUR:-daily} -> ${NEXT}"
sh "${MODDIR}/service.sh" set-profile "${NEXT}" >/dev/null
echo "[*] Flushing clean pagecache & running eMMC FSTRIM..."
sh "${MODDIR}/service.sh" drop-caches-fstrim >/dev/null

FREED="$(cat "${STATE_DIR}/last_freed_mb" 2>/dev/null || echo 0)"
FPS="$(cat "${STATE_DIR}/fps_mode" 2>/dev/null | tr -d '\r\n')"
ZRAM="$(cat "${STATE_DIR}/zram_gb" 2>/dev/null | tr -d '\r\n')"
CHG="$(cat "${STATE_DIR}/charge_mode" 2>/dev/null | tr -d '\r\n')"

echo "[+] Active Profile   : ${NEXT}"
echo "[+] Game FPS Unlocker: ${FPS:-off}"
echo "[+] ZRAM (lz4) Size  : ${ZRAM:-2.5} GB"
echo "[+] sgm4154x Charger : ${CHG:-normal}"
echo "[+] Reclaimed RAM    : +${FREED} MB"
echo "--------------------------------------------------------"
echo "Tip: Tap the WebUI icon in KernelSU-Next Manager to open"
echo "the full live Frost Cyber Dashboard!"
echo "========================================================"
exit 0
