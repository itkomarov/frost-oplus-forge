#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Safe Linux Fastboot / Fastbootd Flasher
# Target Hardware : Xiaomi POCO C40 (frost / JLQ JR510, 4GB/64GB, A/B VAB)
# Required Base   : Stock MIUI 13 V13.0.17.0.RGFRUXM (Android 11 / VNDK 30 vendor)
#
# Hardware Safety Invariants Enforced:
#   1. NEVER invokes ramdisk/memory boot via bootloader (unsupported on JR510!).
#   2. Verifies product == frost, unlocked == yes, is-userspace == no in bootloader.
#   3. Flashes vbmeta_<slot> and boot_<slot>, then transitions into userspace fastbootd.
#   4. Verifies is-userspace == yes and snapshot-update-status == none (VAB safety).
#   5. Frees product_<slot>, system_ext_<slot>, vendor_dlkm_<slot> in dynamic super
#      while leaving stock vendor_a / vendor_b 100% untouched.
#   6. Ensures logical system_<slot> exists, flashes with -S 4M sparse chunks and
#      automatic USB re-enumeration retry on JLQ DWC2 controller hiccups.
#   7. Formats userdata & metadata (--clean) ONLY AFTER system_<slot> succeeds 100%.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -t 1 ]]; then
    C_RESET=$'\033[0m'
    C_INFO=$'\033[1;36m'
    C_OK=$'\033[1;32m'
    C_WARN=$'\033[1;33m'
    C_ERR=$'\033[1;31m'
    C_BOLD=$'\033[1m'
else
    C_RESET=""
    C_INFO=""
    C_OK=""
    C_WARN=""
    C_ERR=""
    C_BOLD=""
fi

info() { printf '%s[FROST-FLASH]%s %s\n' "${C_INFO}" "${C_RESET}" "$*"; }
ok()   { printf '%s[FROST-OK]%s    %s\n' "${C_OK}" "${C_RESET}" "$*"; }
warn() { printf '%s[FROST-WARN]%s  %s\n' "${C_WARN}" "${C_RESET}" "$*" >&2; }
err()  { printf '%s[FROST-ERR]%s   %s\n' "${C_ERR}" "${C_RESET}" "$*" >&2; }
die()  { err "$*"; exit 1; }

usage() {
    cat <<'EOF'
FROST OXYGEN/REALME FORGE — POCO C40 (frost / JLQ JR510) Linux Flasher

Usage:
  ./flash_linux.sh [--clean | --keep-data] [options]

Install Mode (interactive prompt if omitted):
  --clean                Clean install: --disable-verity --disable-verification on
                         vbmeta_<slot>, and erase userdata + metadata AFTER system
                         flash succeeds 100% (RECOMMENDED when coming from MIUI).
  --keep-data            Update / dirty flash: preserve userdata & metadata.

Options:
  --slot <auto|a|b>      Target A/B slot (default: auto = active bootloader slot)
  --images-dir <dir>     Directory containing system.img, boot.img, vbmeta.img
  --fastboot <path>      Explicit path to Android SDK fastboot binary (r31+)
  --serial, -s <id>      Target specific USB device serial
  --retries <N>          Max attempts for -S 4M system_<slot> transfer (default: 4)
  --skip-sha256          Skip pre-flight SHA256SUMS.txt verification
  --no-reboot            Stay in fastbootd after flashing completes
  --dry-run              Validate local images & print planned commands without flashing
  --yes, -y              Skip interactive confirmation prompt
  --help, -h             Show this help message
EOF
}

INSTALL_MODE=""
SLOT_CHOICE="auto"
IMAGES_DIR=""
FASTBOOT_BIN="${FASTBOOT:-}"
DEVICE_SERIAL="${ANDROID_SERIAL:-}"
MAX_RETRIES=4
SKIP_SHA256=0
NO_REBOOT=0
DRY_RUN=0
ASSUME_YES=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --clean)
            [[ "${INSTALL_MODE}" != "keep-data" ]] || die "Cannot combine --clean and --keep-data."
            INSTALL_MODE="clean"
            shift
            ;;
        --keep-data|--dirty)
            [[ "${INSTALL_MODE}" != "clean" ]] || die "Cannot combine --clean and --keep-data."
            INSTALL_MODE="keep-data"
            shift
            ;;
        --slot)
            SLOT_CHOICE="${2:?Missing value for --slot (expected auto, a, or b)}"
            shift 2
            ;;
        --slot=*)
            SLOT_CHOICE="${1#*=}"
            shift
            ;;
        --images-dir)
            IMAGES_DIR="${2:?Missing value for --images-dir}"
            shift 2
            ;;
        --images-dir=*)
            IMAGES_DIR="${1#*=}"
            shift
            ;;
        --fastboot)
            FASTBOOT_BIN="${2:?Missing value for --fastboot}"
            shift 2
            ;;
        --fastboot=*)
            FASTBOOT_BIN="${1#*=}"
            shift
            ;;
        --serial|-s)
            DEVICE_SERIAL="${2:?Missing value for --serial}"
            shift 2
            ;;
        --retries)
            MAX_RETRIES="${2:?Missing value for --retries}"
            shift 2
            ;;
        --skip-sha256)
            SKIP_SHA256=1
            shift
            ;;
        --no-reboot)
            NO_REBOOT=1
            shift
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --yes|-y)
            ASSUME_YES=1
            shift
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            die "Unknown argument: '$1' (run ./flash_linux.sh --help)"
            ;;
    esac
done

case "${SLOT_CHOICE}" in
    auto|a|b) ;;
    _a) SLOT_CHOICE="a" ;;
    _b) SLOT_CHOICE="b" ;;
    *) die "Invalid --slot '${SLOT_CHOICE}'. Must be 'auto', 'a', or 'b'." ;;
esac

if ! [[ "${MAX_RETRIES}" =~ ^[1-9][0-9]*$ ]]; then
    die "--retries must be a positive integer (got: '${MAX_RETRIES}')"
fi

resolve_fastboot() {
    if [[ -n "${FASTBOOT_BIN}" ]]; then
        [[ -x "${FASTBOOT_BIN}" ]] || die "Specified fastboot binary is not executable: ${FASTBOOT_BIN}"
        return 0
    fi
    local candidate
    for candidate in \
        "${SCRIPT_DIR}/platform-tools/fastboot" \
        "${SCRIPT_DIR}/bin/fastboot" \
        "$(command -v fastboot 2>/dev/null || true)"; do
        if [[ -n "${candidate}" && -x "${candidate}" ]]; then
            FASTBOOT_BIN="${candidate}"
            return 0
        fi
    done
    die "fastboot binary not found! Install Android SDK Platform-Tools (r33+) or pass --fastboot <path>."
}

resolve_images_dir() {
    if [[ -n "${IMAGES_DIR}" ]]; then
        [[ -d "${IMAGES_DIR}" ]] || die "Images directory does not exist: ${IMAGES_DIR}"
        return 0
    fi
    if [[ -f "${SCRIPT_DIR}/system.img" && -f "${SCRIPT_DIR}/boot.img" ]]; then
        IMAGES_DIR="${SCRIPT_DIR}"
    elif [[ -f "${SCRIPT_DIR}/../out/system.img" && -f "${SCRIPT_DIR}/../out/boot.img" ]]; then
        IMAGES_DIR="$(cd "${SCRIPT_DIR}/../out" && pwd)"
    else
        IMAGES_DIR="${SCRIPT_DIR}"
    fi
}

fb_cmd() {
    local -a args=()
    if [[ -n "${DEVICE_SERIAL}" ]]; then
        args+=("-s" "${DEVICE_SERIAL}")
    fi
    args+=("$@")
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        info "[DRY-RUN] ${FASTBOOT_BIN} ${args[*]}"
        return 0
    fi
    "${FASTBOOT_BIN}" "${args[@]}"
}

fb_getvar() {
    local var_name="$1"
    local raw_out=""
    local -a args=()
    if [[ -n "${DEVICE_SERIAL}" ]]; then
        args+=("-s" "${DEVICE_SERIAL}")
    fi
    args+=("getvar" "${var_name}")

    if ! raw_out="$("${FASTBOOT_BIN}" "${args[@]}" 2>&1)"; then
        printf '%s' ""
        return 1
    fi

    # Parse lines like "product: frost" or "(bootloader) current-slot: _a"
    local line prefix_stripped val
    while IFS= read -r line; do
        line="${line%$'\r'}"
        prefix_stripped="${line#(bootloader) }"
        if [[ "${prefix_stripped}" == "${var_name}:"* ]]; then
            val="${prefix_stripped#"${var_name}":}"
            val="${val#"${val%%[![:space:]]*}"}"
            val="${val%"${val##*[![:space:]]}"}"
            printf '%s' "${val}"
            return 0
        fi
    done <<< "${raw_out}"

    printf '%s' ""
    return 0
}

check_fastboot_version() {
    local ver_out major
    ver_out="$("${FASTBOOT_BIN}" --version 2>&1 | head -n 1 | tr -d '\r')"
    info "Using fastboot: ${FASTBOOT_BIN} (${ver_out})"
    if [[ "${ver_out}" =~ version[[:space:]]+([0-9]+)\. ]]; then
        major="${BASH_REMATCH[1]}"
        if (( major < 30 )); then
            die "fastboot version ${major}.x is too old for Virtual A/B fastbootd! Install Android SDK Platform-Tools r33+ (not outdated distro packages)."
        fi
    fi
}

verify_image_headers() {
    local vbmeta_path="$1"
    local boot_path="$2"
    local system_path="$3"

    [[ -f "${vbmeta_path}" ]] || die "Missing required image: ${vbmeta_path}"
    [[ -f "${boot_path}" ]]   || die "Missing required image: ${boot_path}"
    [[ -f "${system_path}" ]] || die "Missing required image: ${system_path}"

    local vb_magic boot_magic sys_size
    vb_magic="$(dd if="${vbmeta_path}" bs=1 count=4 2>/dev/null || true)"
    [[ "${vb_magic}" == "AVB0" ]] || die "Invalid vbmeta.img header (expected 'AVB0', got '${vb_magic}')"

    boot_magic="$(dd if="${boot_path}" bs=1 count=8 2>/dev/null || true)"
    [[ "${boot_magic}" == "ANDROID!" ]] || die "Invalid boot.img header (expected 'ANDROID!', got '${boot_magic}')"

    sys_size="$(wc -c < "${system_path}" | tr -d '[:space:]')"
    if (( sys_size < 67108864 )); then
        die "system.img looks truncated (${sys_size} bytes < 64 MiB): ${system_path}"
    fi
    ok "Validated image headers: vbmeta.img (AVB0), boot.img (ANDROID!), system.img (${sys_size} bytes)"

    local sums_file="${IMAGES_DIR}/SHA256SUMS.txt"
    if [[ "${SKIP_SHA256}" -eq 0 && -f "${sums_file}" ]] && command -v sha256sum >/dev/null 2>&1; then
        info "Verifying payload integrity against SHA256SUMS.txt..."
        local entry_file expected_hash actual_hash
        for entry_file in "vbmeta.img" "boot.img" "system.img"; do
            expected_hash="$(awk -v f="${entry_file}" '$2 == f || $2 == ("*" f) {print tolower($1); exit}' "${sums_file}")"
            if [[ -n "${expected_hash}" ]]; then
                actual_hash="$(sha256sum "${IMAGES_DIR}/${entry_file}" | awk '{print tolower($1)}')"
                if [[ "${actual_hash}" != "${expected_hash}" ]]; then
                    die "SHA-256 mismatch on ${entry_file}! Expected ${expected_hash}, got ${actual_hash}. Re-download the release archive."
                fi
                ok "SHA-256 verified: ${entry_file} (${actual_hash:0:12}...)"
            fi
        done
    fi
}

select_mode_interactively() {
    if [[ -n "${INSTALL_MODE}" ]]; then
        return 0
    fi
    if [[ ! -t 0 ]]; then
        die "Non-interactive session detected: specify --clean or --keep-data explicitly."
    fi

    printf '\n%s======================================================================%s\n' "${C_BOLD}" "${C_RESET}"
    printf '%s  FROST OXYGEN/REALME FORGE — POCO C40 (frost / JLQ JR510) Flasher%s\n' "${C_BOLD}" "${C_RESET}"
    printf '%s======================================================================%s\n' "${C_BOLD}" "${C_RESET}"
    printf '  Prerequisite: Stock MIUI 13 V13.0.17.0.RGFRUXM vendor on device.\n\n'
    printf '  Select installation mode:\n'
    printf '    [1] Clean Install (--clean)     : Wipe userdata + metadata AFTER system succeeds (RECOMMENDED)\n'
    printf '    [2] Keep Data     (--keep-data) : Dirty update preserving existing userdata\n'
    printf '    [q] Quit\n\n'

    local answer=""
    read -r -p "Enter choice [1/2/q]: " answer
    case "${answer}" in
        1) INSTALL_MODE="clean" ;;
        2) INSTALL_MODE="keep-data" ;;
        q|Q) info "Cancelled by user."; exit 0 ;;
        *) die "Invalid selection '${answer}'." ;;
    esac
}

wait_for_device_mode() {
    local expected_userspace="$1"
    local timeout_sec="${2:-60}"
    local elapsed=0
    local us_val=""

    while (( elapsed < timeout_sec )); do
        us_val="$(fb_getvar "is-userspace" || true)"
        if [[ "${us_val}" == "${expected_userspace}" ]]; then
            return 0
        fi
        sleep 2
        elapsed=$(( elapsed + 2 ))
    done
    return 1
}

normalize_slot() {
    local raw="$1"
    raw="${raw#_}"
    case "${raw}" in
        a|b) printf '%s' "${raw}"; return 0 ;;
        *)   printf '%s' ""; return 1 ;;
    esac
}

resolve_images_dir
VBMETA_IMG="${IMAGES_DIR}/vbmeta.img"
BOOT_IMG="${IMAGES_DIR}/boot.img"
SYSTEM_IMG="${IMAGES_DIR}/system.img"

verify_image_headers "${VBMETA_IMG}" "${BOOT_IMG}" "${SYSTEM_IMG}"
select_mode_interactively

if [[ "${DRY_RUN}" -eq 1 && -z "${FASTBOOT_BIN}" ]] && ! command -v fastboot >/dev/null 2>&1; then
    FASTBOOT_BIN="fastboot"
    warn "Dry-run mode without local fastboot binary; simulating target slot 'a'."
else
    resolve_fastboot
    check_fastboot_version
fi

if [[ "${DRY_RUN}" -eq 1 ]]; then
    TARGET_SLOT="${SLOT_CHOICE}"
    [[ "${TARGET_SLOT}" == "auto" ]] && TARGET_SLOT="a"
    info "[DRY-RUN] Mode=${INSTALL_MODE} | Slot=${TARGET_SLOT} | Images=${IMAGES_DIR}"
    if [[ "${INSTALL_MODE}" == "clean" ]]; then
        fb_cmd --disable-verity --disable-verification flash "vbmeta_${TARGET_SLOT}" "${VBMETA_IMG}"
    else
        fb_cmd flash "vbmeta_${TARGET_SLOT}" "${VBMETA_IMG}"
    fi
    fb_cmd flash "boot_${TARGET_SLOT}" "${BOOT_IMG}"
    fb_cmd reboot fastboot
    fb_cmd delete-logical-partition "product_${TARGET_SLOT}"
    fb_cmd delete-logical-partition "system_ext_${TARGET_SLOT}"
    fb_cmd delete-logical-partition "vendor_dlkm_${TARGET_SLOT}"
    fb_cmd resize-logical-partition "system_${TARGET_SLOT}" 0
    fb_cmd -S 4M flash "system_${TARGET_SLOT}" "${SYSTEM_IMG}"
    if [[ "${INSTALL_MODE}" == "clean" ]]; then
        fb_cmd erase userdata
        fb_cmd erase metadata
    fi
    fb_cmd set_active "${TARGET_SLOT}"
    [[ "${NO_REBOOT}" -eq 0 ]] && fb_cmd reboot
    ok "[DRY-RUN] Planned sequence verified successfully."
    exit 0
fi

# ------------------------------------------------------------------------------
# STAGE 1: Bootloader Fastboot Hardware & Security Verification
# ------------------------------------------------------------------------------
info "Waiting for POCO C40 (frost) in Bootloader Fastboot (Vol- + Power)..."
if ! wait_for_device_mode "no" 20; then
    cur_us="$(fb_getvar "is-userspace" || true)"
    if [[ "${cur_us}" == "yes" ]]; then
        die "Device is currently in userspace fastbootd (is-userspace == yes). Reboot to Bootloader Fastboot first via: fastboot reboot bootloader"
    fi
    die "No fastboot device detected (or missing Linux udev permissions — try running with sudo)."
fi

PRODUCT_VAL="$(fb_getvar "product" || true)"
UNLOCKED_VAL="$(fb_getvar "unlocked" || true)"
USERSPACE_VAL="$(fb_getvar "is-userspace" || true)"
RAW_SLOT="$(fb_getvar "current-slot" || true)"

[[ "${PRODUCT_VAL}" == "frost" ]] || die "Device mismatch: expected product == 'frost' (POCO C40), got '${PRODUCT_VAL:-<empty>}'! Aborting."
[[ "${UNLOCKED_VAL}" == "yes" ]]  || die "Bootloader is LOCKED (unlocked == '${UNLOCKED_VAL:-no}')! Unlock bootloader via Mi Unlock before flashing."
[[ "${USERSPACE_VAL}" == "no" ]]  || die "Expected bootloader fastboot (is-userspace == no), got '${USERSPACE_VAL:-<empty>}'."

DETECTED_SLOT="$(normalize_slot "${RAW_SLOT}" || true)"
if [[ "${SLOT_CHOICE}" == "auto" ]]; then
    [[ -n "${DETECTED_SLOT}" ]] || die "Could not determine active slot from bootloader (current-slot='${RAW_SLOT}'). Pass --slot a or --slot b."
    TARGET_SLOT="${DETECTED_SLOT}"
else
    TARGET_SLOT="${SLOT_CHOICE}"
fi

ok "Bootloader verified: product=${PRODUCT_VAL}, unlocked=${UNLOCKED_VAL}, is-userspace=${USERSPACE_VAL}, current-slot=${DETECTED_SLOT:-unknown} -> target=${TARGET_SLOT}"

if [[ "${ASSUME_YES}" -eq 0 ]]; then
    printf '\n%sTarget Summary:%s\n' "${C_BOLD}" "${C_RESET}"
    printf '  Device / SoC  : POCO C40 (frost / JLQ JR510)\n'
    printf '  Target Slot   : %s (stock vendor_%s kept untouched)\n' "${TARGET_SLOT}" "${TARGET_SLOT}"
    printf '  Install Mode  : %s\n' "${INSTALL_MODE}"
    printf '  Images Path   : %s\n\n' "${IMAGES_DIR}"
    confirm=""
    read -r -p "Type YES to begin flashing: " confirm
    [[ "${confirm}" == "YES" ]] || die "Aborted by user (confirmation was '${confirm}', expected 'YES')."
fi

# ------------------------------------------------------------------------------
# STAGE 2: Flash vbmeta_<slot> & boot_<slot>, then Enter Userspace fastbootd
# Note: JR510 bootloader lacks memory-boot support; always flash boot_<slot>
# directly and transition via 'fastboot reboot fastboot'.
# ------------------------------------------------------------------------------
info "Flashing AVB 2.0 disabled-verity vbmeta_${TARGET_SLOT}..."
if [[ "${INSTALL_MODE}" == "clean" ]]; then
    fb_cmd --disable-verity --disable-verification flash "vbmeta_${TARGET_SLOT}" "${VBMETA_IMG}"
else
    fb_cmd flash "vbmeta_${TARGET_SLOT}" "${VBMETA_IMG}"
fi

info "Flashing Linux 5.4.242 + KernelSU-Next + SUSFS boot_${TARGET_SLOT}..."
fb_cmd flash "boot_${TARGET_SLOT}" "${BOOT_IMG}"

info "Transitioning from bootloader into userspace fastbootd..."
fb_cmd reboot fastboot

info "Waiting up to 60s for userspace fastbootd USB re-enumeration..."
if ! wait_for_device_mode "yes" 60; then
    die "Timed out waiting for userspace fastbootd (is-userspace == yes). Check USB cable/udev rules; userdata has NOT been touched."
fi

# ------------------------------------------------------------------------------
# STAGE 3: Userspace fastbootd & Virtual A/B Snapshot Merge Verification
# ------------------------------------------------------------------------------
FB_USERSPACE="$(fb_getvar "is-userspace" || true)"
[[ "${FB_USERSPACE}" == "yes" ]] || die "Device did not reach userspace fastbootd (is-userspace='${FB_USERSPACE}'). Aborting safely."

SNAPSHOT_STATUS="$(fb_getvar "snapshot-update-status" || true)"
if [[ "${SNAPSHOT_STATUS}" != "none" ]]; then
    die "UNSAFE VIRTUAL A/B STATE: snapshot-update-status is '${SNAPSHOT_STATUS:-<empty>}' (must be 'none')! Boot your existing system once to finish pending OTA merge or restore stock via MiFlash before modifying super."
fi
ok "Userspace fastbootd verified: is-userspace=${FB_USERSPACE}, snapshot-update-status=${SNAPSHOT_STATUS}"

# ------------------------------------------------------------------------------
# STAGE 4: Free Dynamic Super Space & Flash Flattened SAS system_<slot> (-S 4M)
# ------------------------------------------------------------------------------
info "Reclaiming dynamic super space in slot '${TARGET_SLOT}' (preserving vendor_${TARGET_SLOT} untouched)..."
for obsolete_part in "product_${TARGET_SLOT}" "system_ext_${TARGET_SLOT}" "vendor_dlkm_${TARGET_SLOT}"; do
    is_log="$(fb_getvar "is-logical:${obsolete_part}" || true)"
    if [[ "${is_log}" == "yes" ]]; then
        info "Deleting logical partition ${obsolete_part}..."
        fb_cmd delete-logical-partition "${obsolete_part}" || warn "Ignored non-fatal status deleting ${obsolete_part}"
    else
        info "Logical partition ${obsolete_part} already absent; skipping."
    fi
done

ensure_system_logical_partition() {
    local sys_part="system_${TARGET_SLOT}"
    local sys_logical
    sys_logical="$(fb_getvar "is-logical:${sys_part}" || true)"
    if [[ "${sys_logical}" != "yes" ]]; then
        info "Logical partition ${sys_part} is missing; creating in dynamic super..."
        fb_cmd create-logical-partition "${sys_part}" 4096
    else
        info "Resetting ${sys_part} logical extent allocation to 0 before sparse resize..."
        if ! fb_cmd resize-logical-partition "${sys_part}" 0; then
            warn "resize-logical-partition ${sys_part} 0 returned non-zero; attempting create-logical-partition fallback..."
            fb_cmd create-logical-partition "${sys_part}" 4096 || true
        fi
    fi
}

ensure_system_logical_partition

SYSTEM_FLASHED=0
attempt=1
while (( attempt <= MAX_RETRIES )); do
    info "Flashing system_${TARGET_SLOT} with 4M sparse chunks (attempt ${attempt}/${MAX_RETRIES})..."
    if fb_cmd -S 4M flash "system_${TARGET_SLOT}" "${SYSTEM_IMG}"; then
        SYSTEM_FLASHED=1
        ok "system_${TARGET_SLOT} flashed 100% cleanly on attempt ${attempt}!"
        break
    fi

    warn "JLQ JR510 USB transfer interrupted during attempt ${attempt}/${MAX_RETRIES}."
    if (( attempt < MAX_RETRIES )); then
        info "Waiting 5s for fastbootd USB recovery before retrying..."
        sleep 5
        if ! wait_for_device_mode "yes" 45; then
            die "Device disconnected and did not return to fastbootd. Connect to a rear motherboard USB 2.0 port and re-run (userdata was NOT erased)."
        fi
        ensure_system_logical_partition
    fi
    attempt=$(( attempt + 1 ))
done

if [[ "${SYSTEM_FLASHED}" -ne 1 ]]; then
    die "Failed to flash system_${TARGET_SLOT} after ${MAX_RETRIES} attempts! Aborting BEFORE touching userdata/metadata. Switch to a rear USB 2.0 port/hub or see unbrick_restore_stock.md."
fi

# ------------------------------------------------------------------------------
# STAGE 5: Post-System Commit (Optional Wipe, Set Active Slot, Reboot)
# ------------------------------------------------------------------------------
if [[ "${INSTALL_MODE}" == "clean" ]]; then
    info "system_${TARGET_SLOT} succeeded 100% — erasing userdata & metadata for clean first boot..."
    fb_cmd erase userdata
    meta_type="$(fb_getvar "partition-type:metadata" || true)"
    if [[ -n "${meta_type}" ]]; then
        fb_cmd erase metadata
    else
        fb_cmd erase metadata || warn "metadata erase returned non-zero (partition may be unmanaged by fastbootd)."
    fi
else
    info "Keep-data mode selected — skipping userdata/metadata erase."
fi

info "Setting active boot slot to '${TARGET_SLOT}'..."
if ! fb_cmd set_active "${TARGET_SLOT}"; then
    fb_cmd "--set-active=${TARGET_SLOT}"
fi

if [[ "${NO_REBOOT}" -eq 0 ]]; then
    info "Rebooting POCO C40 into Frost Oxygen/Realme OS (first boot takes ~3-5 minutes)..."
    fb_cmd reboot
else
    info "--no-reboot specified; leaving device in fastbootd."
fi

ok "FLASHING COMPLETE! After boot, install KernelSU-Next Manager v3.4.2 to open Frost Control Center WebUI."
