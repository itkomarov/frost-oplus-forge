#!/system/bin/sh
# shellcheck shell=sh
# ==============================================================================
# POCO C40 (frost / JLQ JR510) Stock Vendor CNE Permission & Telemetry Guard
# Runs on sys.boot_completed=1:
#   1. Waits for Android PackageManager service readiness.
#   2. Verifies stock /vendor/app/CneApp/CneApp.apk against known V13.0.17.0
#      SHA-256 (ed8a1c8a...) and ensures com.quicinc.cne.CNEService resolves
#      exclusively to /vendor/app/CneApp/CneApp.apk before granting
#      android.permission.INTERACT_ACROSS_USERS (prevents CNE crash-loop on A12).
#   3. Disables crashing stock QTI/vendor telemetry receivers & diagnostic apps
#      so background broadcast storms never stall JR510 or spam DropBox.
# ==============================================================================

set -u

STOCK_CNE_APK="/vendor/app/CneApp/CneApp.apk"
EXPECTED_CNE_SHA="ed8a1c8a24c4205306e2ef155526a46f09d50e5fa934695d7e909974191d041f"
CNE_PKG="com.quicinc.cne.CNEService"
CNE_PERMISSION="android.permission.INTERACT_ACROSS_USERS"

log_msg() {
    if [ -w /dev/kmsg ]; then
        printf '<6>frost-cne-grant: %s\n' "$*" > /dev/kmsg 2>/dev/null || true
    fi
    if command -v log >/dev/null 2>&1; then
        log -p i -t "frost-cne-grant" "$*" 2>/dev/null || true
    fi
}

log_err() {
    if [ -w /dev/kmsg ]; then
        printf '<3>frost-cne-grant: ERROR: %s\n' "$*" > /dev/kmsg 2>/dev/null || true
    fi
    if command -v log >/dev/null 2>&1; then
        log -p e -t "frost-cne-grant" "$*" 2>/dev/null || true
    fi
}

sha256_lower() {
    if [ ! -r "$1" ]; then
        printf '%s' ""
        return 1
    fi
    sha256sum "$1" 2>/dev/null | cut -d' ' -f1 | tr 'A-F' 'a-f'
}

wait_for_package_manager() {
    attempt=0
    while [ "${attempt}" -lt 30 ]; do
        if cmd package list packages "${CNE_PKG}" >/dev/null 2>&1; then
            return 0
        fi
        attempt=$((attempt + 1))
        sleep 1
    done
    return 1
}

grant_verified_cne_permission() {
    if [ ! -f "${STOCK_CNE_APK}" ]; then
        log_msg "Stock ${STOCK_CNE_APK} not present; skipping CNE grant"
        return 0
    fi

    actual_sha="$(sha256_lower "${STOCK_CNE_APK}" || true)"
    if [ "${actual_sha}" != "${EXPECTED_CNE_SHA}" ]; then
        log_err "Refusing CNE grant: ${STOCK_CNE_APK} SHA-256 ${actual_sha} != ${EXPECTED_CNE_SHA}"
        return 1
    fi

    resolved_path="$(cmd package path "${CNE_PKG}" 2>/dev/null | head -n 1 | sed 's/^package://')"
    if [ -z "${resolved_path}" ]; then
        resolved_path="$(pm path "${CNE_PKG}" 2>/dev/null | head -n 1 | sed 's/^package://')"
    fi

    if [ "${resolved_path}" != "${STOCK_CNE_APK}" ]; then
        log_err "Refusing CNE grant: ${CNE_PKG} resolved to '${resolved_path}' instead of ${STOCK_CNE_APK}"
        return 1
    fi

    if cmd package grant --user 0 "${CNE_PKG}" "${CNE_PERMISSION}" >/dev/null 2>&1 || \
       pm grant --user 0 "${CNE_PKG}" "${CNE_PERMISSION}" >/dev/null 2>&1 || \
       pm grant "${CNE_PKG}" "${CNE_PERMISSION}" >/dev/null 2>&1; then
        log_msg "Granted ${CNE_PERMISSION} to verified ${CNE_PKG} (${EXPECTED_CNE_SHA})"
    else
        log_err "PackageManager rejected ${CNE_PERMISSION} grant for ${CNE_PKG}"
    fi
    return 0
}

disable_vendor_pkg_if_present() {
    target_pkg="$1"
    pkg_path="$(cmd package path "${target_pkg}" 2>/dev/null | head -n 1 | sed 's/^package://')"
    case "${pkg_path}" in
        /vendor/*|/system/vendor/*)
            cmd package disable-user --user 0 "${target_pkg}" >/dev/null 2>&1 || \
                pm disable-user --user 0 "${target_pkg}" >/dev/null 2>&1 || true
            log_msg "Disabled crashing vendor telemetry package ${target_pkg} (${pkg_path})"
            ;;
        *)
            ;;
    esac
}

disable_component_if_present() {
    target_comp="$1"
    target_pkg="${target_comp%%/*}"
    if cmd package path "${target_pkg}" >/dev/null 2>&1; then
        cmd package disable --user 0 "${target_comp}" >/dev/null 2>&1 || \
            pm disable --user 0 "${target_comp}" >/dev/null 2>&1 || \
            pm disable "${target_comp}" >/dev/null 2>&1 || true
    fi
}

disable_crashing_vendor_telemetry() {
    # Stock QTI/Xiaomi vendor telemetry & diagnostic packages that crash-loop against Android 12 SDK 31 APIs
    for pkg in \
        com.qualcomm.qti.qdma \
        com.quicinc.qdma \
        com.qualcomm.qti.devicestatisticsservice \
        com.qualcomm.qti.smq \
        com.qualcomm.qti.optinoverlay \
        com.miui.AnalyticsCore \
        com.xiaomi.mtb; do
        disable_vendor_pkg_if_present "${pkg}"
    done

    # Specific crashing vendor telemetry broadcast receivers (leaving core CNEService & RIL intact)
    for comp in \
        "com.qualcomm.qti.qdma/com.qualcomm.qti.qdma.receiver.BootReceiver" \
        "com.qualcomm.qti.qdma/com.qualcomm.qti.qdma.QdmaService" \
        "com.quicinc.qdma/com.quicinc.qdma.QdmaReceiver" \
        "com.qualcomm.qti.devicestatisticsservice/com.qualcomm.qti.devicestatisticsservice.BootReceiver" \
        "com.quicinc.cne.CNEService/com.quicinc.cne.CNEService.TelemetryReceiver" \
        "com.qualcomm.qti.workloadclassifier/com.qualcomm.qti.workloadclassifier.BootReceiver"; do
        disable_component_if_present "${comp}"
    done
}

main() {
    if ! wait_for_package_manager; then
        log_err "Timed out waiting for Android PackageManager"
        exit 1
    fi

    grant_verified_cne_permission || true
    disable_crashing_vendor_telemetry
    setprop sys.frost.cne_grant.done 1 2>/dev/null || true
    log_msg "Completed frost vendor CNE & telemetry stabilization"
}

main "$@"
