#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — First-Boot KernelSU-Next Module Installer
# Deploys /system/etc/ksu_modules/frost_control_center.zip into
# /data/adb/modules/frost_control_center idempotently while respecting user
# module disable/remove markers in KernelSU-Next Manager.
# ==============================================================================

MOD_ID="frost_control_center"
ZIP_SRC="/system/etc/ksu_modules/${MOD_ID}.zip"
ADB_DIR="/data/adb"
MODULES_DIR="${ADB_DIR}/modules"
TARGET_DIR="${MODULES_DIR}/${MOD_ID}"
STAMP_FILE="${TARGET_DIR}/.frost_rom_sha256"

[ -f "${ZIP_SRC}" ] || exit 0

# Wait briefly if /data is still finishing credential-encrypted mount
tries=0
while [ ! -d "/data/system" ] && [ "${tries}" -lt 15 ]; do
    sleep 1
    tries=$((tries + 1))
done

mkdir -p "${ADB_DIR}"
chmod 0700 "${ADB_DIR}" 2>/dev/null || true
mkdir -p "${MODULES_DIR}"
chmod 0755 "${MODULES_DIR}" 2>/dev/null || true

# Respect user choice if they explicitly removed the module via Manager
if [ -f "${TARGET_DIR}/remove" ]; then
    exit 0
fi

SRC_HASH=""
if command -v sha256sum >/dev/null 2>&1; then
    SRC_HASH="$(sha256sum "${ZIP_SRC}" 2>/dev/null | awk '{print $1}')"
elif command -v toybox >/dev/null 2>&1; then
    SRC_HASH="$(toybox sha256sum "${ZIP_SRC}" 2>/dev/null | awk '{print $1}')"
fi

OLD_HASH=""
if [ -f "${STAMP_FILE}" ]; then
    OLD_HASH="$(cat "${STAMP_FILE}" 2>/dev/null | tr -d ' \r\n')"
fi

if [ -z "${SRC_HASH}" ] || [ "${SRC_HASH}" != "${OLD_HASH}" ] || [ ! -f "${TARGET_DIR}/module.prop" ]; then
    WAS_DISABLED=0
    [ -f "${TARGET_DIR}/disable" ] && WAS_DISABLED=1

    mkdir -p "${TARGET_DIR}"
    if command -v unzip >/dev/null 2>&1; then
        unzip -oq "${ZIP_SRC}" -d "${TARGET_DIR}"
    elif [ -x "/data/adb/ksu/bin/busybox" ]; then
        /data/adb/ksu/bin/busybox unzip -oq "${ZIP_SRC}" -d "${TARGET_DIR}"
    elif command -v toybox >/dev/null 2>&1; then
        toybox unzip -oq "${ZIP_SRC}" -d "${TARGET_DIR}"
    fi

    chmod 0755 "${TARGET_DIR}" "${TARGET_DIR}/webroot" 2>/dev/null || true
    chmod 0755 \
        "${TARGET_DIR}/post-fs-data.sh" \
        "${TARGET_DIR}/service.sh" \
        "${TARGET_DIR}/action.sh" 2>/dev/null || true
    chmod 0644 \
        "${TARGET_DIR}/module.prop" \
        "${TARGET_DIR}/webroot/index.html" \
        "${TARGET_DIR}/webroot/styles.css" \
        "${TARGET_DIR}/webroot/app.js" 2>/dev/null || true

    chown -R 0:0 "${TARGET_DIR}" 2>/dev/null || true

    if [ "${WAS_DISABLED}" -eq 1 ]; then
        touch "${TARGET_DIR}/disable"
    fi

    if [ -n "${SRC_HASH}" ]; then
        printf '%s\n' "${SRC_HASH}" > "${STAMP_FILE}"
        chmod 0644 "${STAMP_FILE}" 2>/dev/null || true
    fi
fi

# Apply initial Frost runtime profile if module is enabled
if [ ! -f "${TARGET_DIR}/disable" ] && [ -f "${TARGET_DIR}/service.sh" ]; then
    sh "${TARGET_DIR}/service.sh" boot-init >/dev/null 2>&1 || true
fi

exit 0
