#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Critical Partition & IMEI Backup Tool (Linux/macOS)
# Target : Xiaomi POCO C40 (frost / JLQ JR510)
# Modes  : TWRP / OrangeFox Recovery ADB  OR  Rooted Android ADB (KernelSU/Magisk)
# ==============================================================================
set -euo pipefail

export MSYS_NO_PATHCONV=1
export MSYS2_ARG_CONV_EXCL="*"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -f "${REPO_ROOT}/configs/frost.env" ]]; then
    # shellcheck disable=SC1091
    source "${REPO_ROOT}/configs/frost.env"
fi

DEVICE_CODENAME="${DEVICE_CODENAME:-frost}"

if [[ -t 1 ]]; then
    C_RESET=$'\033[0m'
    C_INFO=$'\033[1;36m'
    C_OK=$'\033[1;32m'
    C_WARN=$'\033[1;33m'
    C_ERR=$'\033[1;31m'
else
    C_RESET=""
    C_INFO=""
    C_OK=""
    C_WARN=""
    C_ERR=""
fi

log_info() { printf '%s[FROST-BACKUP]%s %s\n' "${C_INFO}" "${C_RESET}" "$*"; }
log_ok()   { printf '%s[FROST-OK]%s     %s\n' "${C_OK}" "${C_RESET}" "$*"; }
log_warn() { printf '%s[FROST-WARN]%s   %s\n' "${C_WARN}" "${C_RESET}" "$*" >&2; }
log_err()  { printf '%s[FROST-ERR]%s    %s\n' "${C_ERR}" "${C_RESET}" "$*" >&2; }
die()      { log_err "$*"; exit 1; }

usage() {
    cat <<'EOF'
FROST FORGE — Резервное копирование IMEI / NVRAM / Persist / Boot для POCO C40 (frost)

Использование:
  ./ota_recovery/backup_frost_partitions.sh [опции]

Опции:
  -o, --out <dir>      Папка назначения (по умолчанию: ./backups/frost_<serial>_<timestamp>)
  -s, --serial <id>    Серийный номер ADB устройства (если подключено несколько)
      --skip-boot      Пропустить boot/vendor_boot/dtbo/vbmeta (сохранить только EFS/IMEI/persist + super layout)
      --force          Продолжить, даже если свойство codename в кастомном рекавери отличается от frost
  -h, --help           Показать эту справку

Поддерживаемые режимы подключения телефона:
  1. TWRP / OrangeFox Recovery с включённым ADB (рекомендуется)
  2. Загруженный Android с выданным root-доступом для Shell (com.android.shell) в KernelSU-Next / Magisk
EOF
}

OUT_DIR=""
ADB_SERIAL=""
SKIP_BOOT=0
FORCE_DEVICE=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        -o|--out)    OUT_DIR="${2:?Укажите путь для --out}"; shift 2 ;;
        -s|--serial) ADB_SERIAL="${2:?Укажите серийный номер для --serial}"; shift 2 ;;
        --skip-boot) SKIP_BOOT=1; shift ;;
        --force)     FORCE_DEVICE=1; shift ;;
        -h|--help)   usage; exit 0 ;;
        *)           die "Неизвестный аргумент: $1 (см. --help)" ;;
    esac
done

command -v adb >/dev/null 2>&1 || die "Утилита 'adb' не найдена в PATH. Установите Android Platform Tools."

ADB_CMD=(adb)
if [[ -n "${ADB_SERIAL}" ]]; then
    ADB_CMD+=(-s "${ADB_SERIAL}")
fi

host_sha256() {
    local target="$1"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "${target}" | awk '{print tolower($1)}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "${target}" | awk '{print tolower($1)}'
    elif command -v openssl >/dev/null 2>&1; then
        openssl dgst -sha256 "${target}" | awk '{print tolower($NF)}'
    else
        die "Не найдена утилита расчёта SHA-256 (sha256sum / shasum / openssl)."
    fi
}

file_size_bytes() {
    local target="$1"
    wc -c < "${target}" | tr -d '[:space:]'
}

log_info "Проверка подключения ADB..."
ADB_STATE="$("${ADB_CMD[@]}" get-state 2>/dev/null | tr -d '\r[:space:]' || true)"
case "${ADB_STATE}" in
    recovery|device)
        log_ok "Обнаружено устройство в режиме ADB: ${ADB_STATE}"
        ;;
    sideload)
        die "Телефон находится в режиме ADB Sideload. Выйдите на главный экран TWRP/OrangeFox для полного доступа к разделам."
        ;;
    *)
        die "Устройство ADB не найдено или не авторизовано (статус: '${ADB_STATE:-none}'). Проверьте кабель и подтверждение отладки по USB."
        ;;
esac

DETECTED_SERIAL="$("${ADB_CMD[@]}" get-serialno 2>/dev/null | tr -d '\r[:space:]' || echo "unknown")"
SAFE_SERIAL="$(printf '%s' "${DETECTED_SERIAL}" | tr -c 'A-Za-z0-9_.-' '_')"

# Determine execution mode (direct root in TWRP/adb-root vs su -c in Android)
DIRECT_UID="$("${ADB_CMD[@]}" shell "id -u" 2>/dev/null | tr -d '\r[:space:]' || true)"
ROOT_MODE=""
REMOTE_TMP=""

if [[ "${DIRECT_UID}" == "0" ]]; then
    ROOT_MODE="direct"
    if [[ "${ADB_STATE}" == "recovery" ]]; then
        REMOTE_TMP="/tmp/frost_backup_stage"
    else
        REMOTE_TMP="/data/local/tmp/frost_backup_stage"
    fi
else
    SU_UID="$("${ADB_CMD[@]}" shell "su -c 'id -u'" 2>/dev/null | tr -d '\r[:space:]' || true)"
    if [[ "${SU_UID}" == "0" ]]; then
        ROOT_MODE="su"
        REMOTE_TMP="/data/local/tmp/frost_backup_stage"
    else
        die "Нет root-доступа через ADB (uid=${DIRECT_UID:-?}). Перезагрузите телефон в TWRP/OrangeFox ИЛИ выдайте root для Shell (com.android.shell) в KernelSU-Next."
    fi
fi
log_ok "Режим привилегий на устройстве: ${ROOT_MODE} (staging: ${REMOTE_TMP})"

TIMESTAMP="$(date '+%Y%m%d_%H%M%S')"
if [[ -z "${OUT_DIR}" ]]; then
    OUT_DIR="${REPO_ROOT}/backups/frost_${SAFE_SERIAL}_${TIMESTAMP}"
fi
mkdir -p "${OUT_DIR}/partitions" "${OUT_DIR}/meta"

LOCAL_AGENT="${OUT_DIR}/meta/.frost_bk_agent.sh"
cat <<'AGENT_EOF' > "${LOCAL_AGENT}"
#!/system/bin/sh
set -eu

OP="${1:-}"
shift || true

find_by_name_dir() {
    for d in \
        /dev/block/by-name \
        /dev/block/bootdevice/by-name \
        /dev/block/platform/soc/by-name \
        /dev/block/platform/*/by-name \
        /dev/block/platform/*/*/by-name
    do
        if [ -d "$d" ]; then
            echo "$d"
            return 0
        fi
    done
    return 1
}

resolve_part() {
    p="$1"
    for d in \
        /dev/block/by-name \
        /dev/block/bootdevice/by-name \
        /dev/block/platform/soc/by-name \
        /dev/block/platform/*/by-name \
        /dev/block/platform/*/*/by-name
    do
        if [ -e "$d/$p" ]; then
            readlink -f "$d/$p" 2>/dev/null || echo "$d/$p"
            return 0
        fi
    done
    return 1
}

block_bytes() {
    blk="$1"
    if command -v blockdev >/dev/null 2>&1; then
        sz="$(blockdev --getsize64 "$blk" 2>/dev/null || true)"
        if [ -n "$sz" ]; then
            echo "$sz"
            return 0
        fi
    fi
    bname="$(basename "$blk")"
    if [ -f "/sys/class/block/$bname/size" ]; then
        sectors="$(cat "/sys/class/block/$bname/size")"
        echo "$((sectors * 512))"
        return 0
    fi
    echo "0"
}

case "$OP" in
    probe)
        stage_dir="$1"
        mkdir -p "$stage_dir"
        chmod 0777 "$stage_dir" 2>/dev/null || true
        dev="$(getprop ro.product.device 2>/dev/null || true)"
        [ -n "$dev" ] || dev="$(getprop ro.build.product 2>/dev/null || true)"
        [ -n "$dev" ] || dev="$(getprop ro.product.vendor.device 2>/dev/null || true)"
        model="$(getprop ro.product.model 2>/dev/null || true)"
        soc="$(getprop ro.board.platform 2>/dev/null || getprop ro.boot.hardware 2>/dev/null || true)"
        slot="$(getprop ro.boot.slot_suffix 2>/dev/null || true)"
        fp="$(getprop ro.build.fingerprint 2>/dev/null || getprop ro.vendor.build.fingerprint 2>/dev/null || true)"
        free_kb="$(df -Pk "$stage_dir" 2>/dev/null | awk 'NR==2 {print $4}' || echo 0)"
        echo "DEVICE=$dev"
        echo "MODEL=$model"
        echo "SOC=$soc"
        echo "SLOT=$slot"
        echo "FINGERPRINT=$fp"
        echo "FREE_KB=$free_kb"
        ;;
    check_part)
        part="$1"
        if blk="$(resolve_part "$part")"; then
            sz="$(block_bytes "$blk")"
            echo "FOUND|$part|$blk|$sz"
        else
            echo "MISSING|$part||0"
        fi
        ;;
    stage_part)
        part="$1"
        out_file="$2"
        blk="$(resolve_part "$part")" || { echo "ERR|missing_block"; exit 2; }
        rm -f "$out_file"
        dd if="$blk" of="$out_file" bs=1048576 2>/dev/null || dd if="$blk" of="$out_file" bs=4096 2>/dev/null
        sync
        chmod 0644 "$out_file"
        sha="$(sha256sum "$out_file" | awk '{print tolower($1)}')"
        sz="$(wc -c < "$out_file" | tr -d ' \t\r\n')"
        echo "OK|$sha|$sz|$blk"
        ;;
    hash_part)
        part="$1"
        blk="$(resolve_part "$part")" || { echo "ERR|missing_block"; exit 2; }
        sha="$(sha256sum "$blk" | awk '{print tolower($1)}')"
        sz="$(block_bytes "$blk")"
        echo "OK|$sha|$sz|$blk"
        ;;
    dump_meta)
        meta_dir="$1"
        mkdir -p "$meta_dir"
        getprop > "$meta_dir/getprop_snapshot.txt" 2>&1 || true
        cat /proc/partitions > "$meta_dir/proc_partitions.txt" 2>&1 || true
        cat /proc/cmdline > "$meta_dir/proc_cmdline.txt" 2>&1 || true
        getprop ro.boot.slot_suffix > "$meta_dir/active_slot.txt" 2>&1 || true
        if bdir="$(find_by_name_dir)"; then
            ls -la "$bdir" > "$meta_dir/by_name_map.txt" 2>&1 || true
        fi
        if super_blk="$(resolve_part super)"; then
            dd if="$super_blk" of="$meta_dir/super_lpmetadata_header_2m.bin" bs=1048576 count=2 2>/dev/null || true
            if command -v lpdump >/dev/null 2>&1; then
                lpdump "$super_blk" > "$meta_dir/super_lpdump.txt" 2>&1 || lpdump > "$meta_dir/super_lpdump.txt" 2>&1 || true
                lpdump --slot 0 "$super_blk" > "$meta_dir/super_lpdump_slot_a.txt" 2>&1 || true
                lpdump --slot 1 "$super_blk" > "$meta_dir/super_lpdump_slot_b.txt" 2>&1 || true
            else
                echo "lpdump binary not present in current environment; raw 2 MiB LpMetadata saved in super_lpmetadata_header_2m.bin" > "$meta_dir/super_lpdump.txt"
            fi
        fi
        chmod -R 0755 "$meta_dir" 2>/dev/null || true
        chmod 0644 "$meta_dir"/* 2>/dev/null || true
        echo "META_OK"
        ;;
    rm_file)
        rm -rf "$1"
        ;;
esac
AGENT_EOF

REMOTE_AGENT_BOOT="/data/local/tmp/.frost_bk_agent.sh"
if [[ "${ADB_STATE}" == "recovery" ]]; then
    REMOTE_AGENT_BOOT="/tmp/.frost_bk_agent.sh"
fi

"${ADB_CMD[@]}" push "${LOCAL_AGENT}" "${REMOTE_AGENT_BOOT}" >/dev/null
rm -f "${LOCAL_AGENT}"
"${ADB_CMD[@]}" shell "chmod 0755 '${REMOTE_AGENT_BOOT}'" >/dev/null

run_agent() {
    if [[ "${ROOT_MODE}" == "direct" ]]; then
        "${ADB_CMD[@]}" shell "sh '${REMOTE_AGENT_BOOT}' $*" | tr -d '\r'
    else
        "${ADB_CMD[@]}" shell "su -c 'sh ${REMOTE_AGENT_BOOT} $*'" | tr -d '\r'
    fi
}

cleanup_remote() {
    run_agent rm_file "'${REMOTE_TMP}'" >/dev/null 2>&1 || true
    "${ADB_CMD[@]}" shell "rm -f '${REMOTE_AGENT_BOOT}'" >/dev/null 2>&1 || true
}
trap cleanup_remote EXIT

PROBE_OUT="$(run_agent probe "'${REMOTE_TMP}'")"
DEV_CODE="$(printf '%s\n' "${PROBE_OUT}" | awk -F= '$1=="DEVICE"{print $2}')"
DEV_MODEL="$(printf '%s\n' "${PROBE_OUT}" | awk -F= '$1=="MODEL"{print $2}')"
DEV_SOC="$(printf '%s\n' "${PROBE_OUT}" | awk -F= '$1=="SOC"{print $2}')"
DEV_SLOT="$(printf '%s\n' "${PROBE_OUT}" | awk -F= '$1=="SLOT"{print $2}')"
DEV_FP="$(printf '%s\n' "${PROBE_OUT}" | awk -F= '$1=="FINGERPRINT"{print $2}')"
FREE_KB="$(printf '%s\n' "${PROBE_OUT}" | awk -F= '$1=="FREE_KB"{print $2}')"
FREE_KB="${FREE_KB:-0}"

log_info "Устройство : ${DEV_MODEL:-unknown} (codename='${DEV_CODE:-unknown}', soc='${DEV_SOC:-unknown}', slot='${DEV_SLOT:-n/a}')"

case "${DEV_CODE,,}:${DEV_MODEL,,}:${DEV_SOC,,}" in
        *"${DEVICE_CODENAME,,}"*|*frost*|*220333q*|*jr510*)
        log_ok "Подтверждена совместимость с платформой POCO C40 (${DEVICE_CODENAME} / JLQ JR510)."
        ;;
    *)
        if [[ "${FORCE_DEVICE}" -eq 1 ]]; then
            log_warn "Codename '${DEV_CODE}' не совпал с frost, но включён --force. Продолжаем."
        else
            die "Обнаружено устройство '${DEV_CODE}' (${DEV_MODEL}), ожидался POCO C40 (frost). Используйте --force только если уверены."
        fi
        ;;
esac

log_info "Снятие карты разделов, getprop и геометрии super (lpdump + LpMetadata)..."
run_agent dump_meta "'${REMOTE_TMP}/meta'" >/dev/null
for mfile in \
    getprop_snapshot.txt \
    proc_partitions.txt \
    proc_cmdline.txt \
    active_slot.txt \
    by_name_map.txt \
    super_lpdump.txt \
    super_lpdump_slot_a.txt \
    super_lpdump_slot_b.txt \
    super_lpmetadata_header_2m.bin
do
    "${ADB_CMD[@]}" pull "${REMOTE_TMP}/meta/${mfile}" "${OUT_DIR}/meta/${mfile}" >/dev/null 2>&1 || true
done
run_agent rm_file "'${REMOTE_TMP}/meta'" >/dev/null

# Critical device-unique IMEI/EFS/NVRAM/Calibration & Persist partitions (frost / JLQ JR510)
CRITICAL_UNIQUE_PARTS=(
    modemst1
    modemst2
    fsg
    fsc
    persist
    persistbak
    nvram
    nvdata
    nvcfg
    cali
    calinv
    prodnv
    modem_nv
    rf_nv
    secinfo
    proinfo
    devinfo
    frp
    misc
    ssd
    keystore
)

BOOT_CHAIN_PARTS=(
    boot_a
    boot_b
    vendor_boot_a
    vendor_boot_b
    vbmeta_a
    vbmeta_b
    vbmeta_system_a
    vbmeta_system_b
    vbmeta_vendor_a
    vbmeta_vendor_b
    dtbo_a
    dtbo_b
)

NON_SLOTTED_FALLBACKS=(
    boot
    vendor_boot
    vbmeta
    dtbo
)

SHA_FILE="${OUT_DIR}/SHA256SUMS.txt"
: > "${SHA_FILE}"

BACKED_UP_EFS=()
BACKED_UP_BOOT=()
MANIFEST_ENTRIES=()

backup_single_partition() {
    local part="$1"
    local category="$2"
    local required_hint="$3"

    local chk
    chk="$(run_agent check_part "${part}")"
    local status="${chk%%|*}"
    if [[ "${status}" != "FOUND" ]]; then
        if [[ "${required_hint}" == "core" ]]; then
            log_warn "Основной раздел '${part}' не найден в /dev/block/*/by-name на этой ревизии прошивки!"
        fi
        return 1
    fi

    local rest="${chk#FOUND|"${part}"|}"
    local blk="${rest%|*}"
    local sz_bytes="${rest##*|}"
    local part_kb=$(( (sz_bytes + 1023) / 1024 ))
    local out_img="${OUT_DIR}/partitions/${part}.img"
    local remote_img="${REMOTE_TMP}/${part}.img"
    local dev_sha=""

    log_info "Копирование [${category}] ${part} (${blk}, $((sz_bytes / 1024)) KiB)..."

    if [[ "${FREE_KB}" -gt $((part_kb + 24576)) ]]; then
        local st_res
        st_res="$(run_agent stage_part "${part}" "'${remote_img}'")"
        if [[ "${st_res}" != OK\|* ]]; then
            die "Ошибка чтения раздела ${part}: ${st_res}"
        fi
        dev_sha="$(printf '%s' "${st_res}" | cut -d'|' -f2)"
        "${ADB_CMD[@]}" pull "${remote_img}" "${out_img}" >/dev/null
        run_agent rm_file "'${remote_img}'" >/dev/null
    else
        log_warn "Мало места в ${REMOTE_TMP} (${FREE_KB} KiB), потоковая передача ${part} через exec-out..."
        local h_res
        h_res="$(run_agent hash_part "${part}")"
        dev_sha="$(printf '%s' "${h_res}" | cut -d'|' -f2)"
        if [[ "${ROOT_MODE}" == "direct" ]]; then
            "${ADB_CMD[@]}" exec-out "dd if='${blk}' bs=1048576 2>/dev/null" > "${out_img}"
        else
            "${ADB_CMD[@]}" exec-out "su -c 'dd if=${blk} bs=1048576 2>/dev/null'" > "${out_img}"
        fi
    fi

    local host_sha
    host_sha="$(host_sha256 "${out_img}")"
    local host_sz
    host_sz="$(file_size_bytes "${out_img}")"

    if [[ "${host_sha}" != "${dev_sha}" ]]; then
        die "КРИТИЧЕСКАЯ ОШИБКА SHA-256 для ${part}: устройство=${dev_sha}, ПК=${host_sha}!"
    fi

    printf '%s  partitions/%s.img\n' "${host_sha}" "${part}" >> "${SHA_FILE}"
    log_ok "Сохранен ${part}.img (${host_sz} байт, SHA256=${host_sha:0:16}...)"

    if [[ "${category}" == "efs" ]]; then
        BACKED_UP_EFS+=("${part}")
    else
        BACKED_UP_BOOT+=("${part}")
    fi

    MANIFEST_ENTRIES+=("    {\"name\": \"${part}\", \"category\": \"${category}\", \"block\": \"${blk}\", \"size_bytes\": ${host_sz}, \"sha256\": \"${host_sha}\"}")
    return 0
}

log_info "=== Этап 1: Уникальные радиомодульные разделы (IMEI / EFS / Persist / NVRAM / Cali) ==="
for p in "${CRITICAL_UNIQUE_PARTS[@]}"; do
    hint="optional"
    case "${p}" in
        modemst1|modemst2|fsg|fsc|persist) hint="core" ;;
    esac
    backup_single_partition "${p}" "efs" "${hint}" || true
done

if [[ "${SKIP_BOOT}" -eq 0 ]]; then
    log_info "=== Этап 2: Загрузочные разделы A/B (boot / vendor_boot / vbmeta / dtbo) ==="
    for p in "${BOOT_CHAIN_PARTS[@]}"; do
        backup_single_partition "${p}" "boot" "optional" || true
    done
    # Fallback if recovery exposes non-slotted names only
    if [[ "${#BACKED_UP_BOOT[@]}" -eq 0 ]]; then
        for p in "${NON_SLOTTED_FALLBACKS[@]}"; do
            backup_single_partition "${p}" "boot" "optional" || true
        done
    fi
fi

# Record metadata checksums in SHA256SUMS.txt as well
for mf in "${OUT_DIR}/meta"/*; do
    if [[ -f "${mf}" ]]; then
        msha="$(host_sha256 "${mf}")"
        printf '%s  meta/%s\n' "${msha}" "$(basename "${mf}")" >> "${SHA_FILE}"
    fi
done

# Write BACKUP_MANIFEST.json
MANIFEST_FILE="${OUT_DIR}/BACKUP_MANIFEST.json"
{
    printf '{\n'
    printf '  "forge_tool": "backup_frost_partitions.sh",\n'
    printf '  "timestamp": "%s",\n' "${TIMESTAMP}"
    printf '  "serial": "%s",\n' "${DETECTED_SERIAL}"
    printf '  "device": "%s",\n' "${DEV_CODE}"
    printf '  "model": "%s",\n' "${DEV_MODEL}"
    printf '  "soc": "%s",\n' "${DEV_SOC}"
    printf '  "fingerprint": "%s",\n' "${DEV_FP}"
    printf '  "active_slot": "%s",\n' "${DEV_SLOT}"
    printf '  "adb_mode": "%s (%s)",\n' "${ADB_STATE}" "${ROOT_MODE}"
    printf '  "partitions": [\n'
    for idx in "${!MANIFEST_ENTRIES[@]}"; do
        if [[ "${idx}" -lt $(( ${#MANIFEST_ENTRIES[@]} - 1 )) ]]; then
            printf '%s,\n' "${MANIFEST_ENTRIES[$idx]}"
        else
            printf '%s\n' "${MANIFEST_ENTRIES[$idx]}"
        fi
    done
    printf '  ]\n'
    printf '}\n'
} > "${MANIFEST_FILE}"

# Generate restore_backup.sh inside the backup folder
RESTORE_SH="${OUT_DIR}/restore_backup.sh"
cat <<'RESTORE_HEAD' > "${RESTORE_SH}"
#!/usr/bin/env bash
# ==============================================================================
# FROST FORGE — Автосгенерированный скрипт восстановления разделов POCO C40 (frost)
# ==============================================================================
set -euo pipefail
export MSYS_NO_PATHCONV=1
export MSYS2_ARG_CONV_EXCL="*"

BACKUP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="boot"
YES_CONFIRM=0

usage() {
    cat <<'EOF'
Восстановление резервной копии разделов POCO C40 (frost)

Использование:
  ./restore_backup.sh [--mode boot|efs|all] [--yes]

Режимы:
  --mode boot   Восстановить ТОЛЬКО загрузочные разделы (boot/vendor_boot/vbmeta/dtbo) через Fastboot или TWRP ADB (по умолчанию)
  --mode efs    Восстановить радиомодуль/IMEI/persist (modemst1, modemst2, fsg, fsc, persist, nvram/cali) через TWRP ADB
  --mode all    Восстановить ВСЕ сохранённые разделы (через TWRP ADB)
  --yes         Не запрашивать интерактивное подтверждение
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode) MODE="${2:?Укажите boot|efs|all}"; shift 2 ;;
        --yes)  YES_CONFIRM=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "[ERR] Неизвестный параметр: $1" >&2; exit 1 ;;
    esac
done

verify_sums() {
    echo "[RESTORE] Проверка целостности SHA256SUMS.txt..."
    (
        cd "${BACKUP_DIR}"
        if command -v sha256sum >/dev/null 2>&1; then
            sha256sum -c SHA256SUMS.txt
        else
            shasum -a 256 -c SHA256SUMS.txt
        fi
    )
}

RESTORE_HEAD

{
    printf 'EFS_LIST=(%s)\n' "${BACKED_UP_EFS[*]:-}"
    printf 'BOOT_LIST=(%s)\n' "${BACKED_UP_BOOT[*]:-}"
} >> "${RESTORE_SH}"

cat <<'RESTORE_BODY' >> "${RESTORE_SH}"

verify_sums

if [[ "${YES_CONFIRM}" -ne 1 ]]; then
    printf 'ВНИМАНИЕ: Будет выполнено восстановление в режиме "%s" из %s.\nВведите YES для продолжения: ' "${MODE}" "${BACKUP_DIR}"
    read -r ans
    [[ "${ans}" == "YES" ]] || { echo "Отменено."; exit 1; }
fi

restore_via_twrp() {
    local part="$1"
    local img="${BACKUP_DIR}/partitions/${part}.img"
    [[ -f "${img}" ]] || return 0
    echo "[TWRP-ADB] Запись ${part}.img -> /dev/block/by-name/${part}..."
    adb push "${img}" "/tmp/restore_${part}.img" >/dev/null
    adb shell "blk=\$(readlink -f /dev/block/by-name/${part} 2>/dev/null || readlink -f /dev/block/bootdevice/by-name/${part}); [ -n \"\$blk\" ] && blockdev --setrw \"\$blk\" 2>/dev/null || true; dd if=/tmp/restore_${part}.img of=\"\$blk\" bs=1048576 conv=fsync && rm -f /tmp/restore_${part}.img"
}

ADB_ST="$(adb get-state 2>/dev/null | tr -d '\r[:space:]' || true)"
if [[ "${MODE}" == "boot" && "${ADB_ST}" != "recovery" ]]; then
    if command -v fastboot >/dev/null 2>&1 && fastboot devices | grep -q .; then
        for p in "${BOOT_LIST[@]}"; do
            [[ -f "${BACKUP_DIR}/partitions/${p}.img" ]] || continue
            echo "[FASTBOOT] Прошивка ${p}..."
            fastboot flash "${p}" "${BACKUP_DIR}/partitions/${p}.img"
        done
        echo "[OK] Загрузочные разделы успешно восстановлены через Fastboot."
        exit 0
    fi
fi

[[ "${ADB_ST}" == "recovery" ]] || { echo "[ERR] Подключите телефон в режиме TWRP / OrangeFox Recovery (ADB recovery)!" >&2; exit 1; }

if [[ "${MODE}" == "efs" || "${MODE}" == "all" ]]; then
    for p in "${EFS_LIST[@]}"; do
        restore_via_twrp "${p}"
    done
fi

if [[ "${MODE}" == "boot" || "${MODE}" == "all" ]]; then
    for p in "${BOOT_LIST[@]}"; do
        restore_via_twrp "${p}"
    done
fi

adb shell "sync"
echo "[OK] Восстановление (${MODE}) успешно завершено!"
RESTORE_BODY
chmod +x "${RESTORE_SH}"

# Generate companion Windows PowerShell restore_backup.ps1 inside the backup folder as well
RESTORE_PS1="${OUT_DIR}/restore_backup.ps1"
EFS_PS_ITEMS=""
if [[ "${#BACKED_UP_EFS[@]}" -gt 0 ]]; then
    EFS_PS_ITEMS="$(printf '"%s",' "${BACKED_UP_EFS[@]}" | sed 's/,$//')"
fi
BOOT_PS_ITEMS=""
if [[ "${#BACKED_UP_BOOT[@]}" -gt 0 ]]; then
    BOOT_PS_ITEMS="$(printf '"%s",' "${BACKED_UP_BOOT[@]}" | sed 's/,$//')"
fi

cat <<RESTORE_PS1_HEAD > "${RESTORE_PS1}"
param(
    [ValidateSet("boot", "efs", "all")]
    [string]\$Mode = "boot",
    [switch]\$Yes
)
\$ErrorActionPreference = "Stop"
\$BackupDir = Split-Path -Parent \$MyInvocation.MyCommand.Path
\$EfsList = @(${EFS_PS_ITEMS})
\$BootList = @(${BOOT_PS_ITEMS})
RESTORE_PS1_HEAD

cat <<'RESTORE_PS1_BODY' >> "${RESTORE_PS1}"

Write-Host "[RESTORE] Проверка контрольных сумм SHA256SUMS.txt..." -ForegroundColor Cyan
Get-Content (Join-Path $BackupDir "SHA256SUMS.txt") | ForEach-Object {
    $line = $_.Trim()
    if (-not $line) { return }
    $parts = $line -split '\s+', 2
    $expected = $parts[0].ToLowerInvariant()
    $rel = $parts[1] -replace '/', [IO.Path]::DirectorySeparatorChar
    $full = Join-Path $BackupDir $rel
    $actual = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) {
        throw "SHA-256 mismatch on $rel (expected $expected, got $actual)"
    }
}
Write-Host "[OK] Все файлы резервной копии прошли проверку SHA-256." -ForegroundColor Green

if (-not $Yes) {
    $ans = Read-Host "Восстановить разделы в режиме '$Mode'? Введите YES для подтверждения"
    if ($ans -ne "YES") { throw "Операция отменена пользователем." }
}

$adbState = ""
try { $adbState = (& adb get-state 2>$null).Trim() } catch {}

if ($Mode -eq "boot" -and $adbState -ne "recovery") {
    $fbDevs = (& fastboot devices 2>$null)
    if ($fbDevs) {
        foreach ($p in $BootList) {
            $img = Join-Path $BackupDir "partitions\$p.img"
            if (Test-Path -LiteralPath $img) {
                Write-Host "[FASTBOOT] Прошивка $p..." -ForegroundColor Cyan
                & fastboot flash $p $img
                if ($LASTEXITCODE -ne 0) { throw "Ошибка fastboot flash $p" }
            }
        }
        Write-Host "[OK] Загрузочные разделы восстановлены через Fastboot." -ForegroundColor Green
        exit 0
    }
}

if ($adbState -ne "recovery") {
    throw "Для восстановления подключите POCO C40 в режиме TWRP / OrangeFox Recovery (ADB)!"
}

function Restore-TwrpPartition([string]$PartName) {
    $img = Join-Path $BackupDir "partitions\$PartName.img"
    if (-not (Test-Path -LiteralPath $img)) { return }
    Write-Host "[TWRP-ADB] Запись $PartName.img..." -ForegroundColor Cyan
    & adb push $img "/tmp/restore_$PartName.img" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Ошибка adb push для $PartName" }
    $cmd = "blk=`$(readlink -f /dev/block/by-name/$PartName 2>/dev/null || readlink -f /dev/block/bootdevice/by-name/$PartName); [ -n `"`$blk`" ] && blockdev --setrw `"`$blk`" 2>/dev/null || true; dd if=/tmp/restore_$PartName.img of=`"`$blk`" bs=1048576 conv=fsync && rm -f /tmp/restore_$PartName.img"
    & adb shell $cmd
    if ($LASTEXITCODE -ne 0) { throw "Ошибка записи раздела $PartName в TWRP" }
}

if ($Mode -eq "efs" -or $Mode -eq "all") {
    foreach ($p in $EfsList) { Restore-TwrpPartition $p }
}
if ($Mode -eq "boot" -or $Mode -eq "all") {
    foreach ($p in $BootList) { Restore-TwrpPartition $p }
}
& adb shell "sync" | Out-Null
Write-Host "[OK] Восстановление ($Mode) успешно завершено!" -ForegroundColor Green
RESTORE_PS1_BODY

log_ok "======================================================================"
log_ok "Резервная копия POCO C40 (frost) успешно создана и проверена по SHA-256!"
log_ok "Папка бэкапа      : ${OUT_DIR}"
log_ok "Уникальные EFS/NV : ${#BACKED_UP_EFS[@]} разделов (${BACKED_UP_EFS[*]:-none})"
log_ok "Boot/AVB цепочка  : ${#BACKED_UP_BOOT[@]} разделов (${BACKED_UP_BOOT[*]:-skipped})"
log_ok "Контрольные суммы : ${SHA_FILE}"
log_ok "Скрипт возврата   : ${RESTORE_SH} (и restore_backup.ps1)"
log_ok "======================================================================"
