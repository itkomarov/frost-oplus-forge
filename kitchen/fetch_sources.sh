#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Firmware Source Fetcher & Extractor Driver
# Resolves stock POCO C40 (frost) and Oplus donor ROM inputs (local files,
# pre-staged directories, or remote HTTP/HTTPS URLs) into ${DOWNLOAD_PATH},
# validates archive integrity, and unpacks both via kitchen/unpack_firmware.py.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "${SCRIPT_DIR}/../lib/common.sh"

export PATH="${FORGE_ROOT}/toolchain/bin:/usr/local/bin:${PATH}"

PROFILE="${DONOR_PROFILE:-${DEFAULT_DONOR_PROFILE}}"
DONOR_SRC="${DONOR_INPUT:-}"
STOCK_SRC="${STOCK_INPUT:-}"

usage() {
    cat <<'EOF'
Usage:
  kitchen/fetch_sources.sh --profile <name> [--donor <path|url>] [--stock <path|url>]

Options:
  --profile <name>     Donor profile JSON name in kitchen/profiles/
                       (realmeui3_max | oxygenos12_clean | coloros12_full)
  --donor <path|url>   Local file/dir or direct HTTP(S) URL for Oplus Android 12.1 donor ROM
  --stock <path|url>   Local file/dir or direct HTTP(S) URL for POCO C40 V13.0.17.0.RGFRUXM
  -h, --help           Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --profile)
            PROFILE="${2:?Missing value for --profile}"
            shift 2
            ;;
        --donor)
            DONOR_SRC="${2:?Missing value for --donor}"
            shift 2
            ;;
        --stock)
            STOCK_SRC="${2:?Missing value for --stock}"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown option '$1' in fetch_sources.sh (see --help)"
            ;;
    esac
done

ensure_dirs
require_cmd python3

PROFILE_JSON="${FORGE_ROOT}/kitchen/profiles/${PROFILE}.json"
[[ -f "${PROFILE_JSON}" ]] || die "Donor profile not found: ${PROFILE_JSON}"

PROFILE_SUMMARY="$(python3 - "${PROFILE_JSON}" <<'PY'
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
donors = ", ".join(f"{d['device_name']} ({d['model_code']})" for d in data.get("recommended_donors", []))
print(f"{data['display_name']} | Recommended donors: {donors}")
PY
)"
log_info "Selected profile [${PROFILE}]: ${PROFILE_SUMMARY}"

sanitize_url_filename() {
    local raw_url="$1"
    local fallback="$2"
    local stripped="${raw_url%%\?*}"
    stripped="${stripped%%\#*}"
    local base
    base="$(basename "${stripped}")"
    if [[ -z "${base}" || "${base}" == "/" || "${base}" != *.* ]]; then
        printf '%s' "${fallback}"
    else
        # Sanitize any URL-encoded characters into safe POSIX filename chars
        printf '%s' "${base}" | tr -c 'A-Za-z0-9._-' '_'
    fi
}

validate_nonempty_archive() {
    local file_path="$1"
    local label="$2"
    [[ -f "${file_path}" ]] || die "${label} archive does not exist: ${file_path}"
    [[ -s "${file_path}" ]] || die "${label} archive is empty (0 bytes): ${file_path}"

    local size_bytes
    size_bytes="$(stat -c '%s' "${file_path}" 2>/dev/null || wc -c < "${file_path}")"
    if [[ "${size_bytes}" -lt 1048576 ]]; then
        # Guard against expired mirror links returning tiny HTML error pages
        local magic
        magic="$(head -c 64 "${file_path}" | tr -d '\000' || true)"
        if [[ "${magic}" == *"<html"* || "${magic}" == *"<!DOCTYPE"* ]]; then
            die "${label} download at ${file_path} appears to be an HTML webpage (${size_bytes} bytes), not a firmware archive."
        fi
    fi
    log_ok "Validated ${label} input: ${file_path} (${size_bytes} bytes)"
}

resolve_source() {
    local input_spec="$1"
    local role="$2"
    local default_filename="$3"
    local extracted_dir="$4"
    local role_dl_dir="${DOWNLOAD_PATH}/${role}"

    mkdir -p "${role_dl_dir}"

    # Case 1: Explicit input provided via --stock / --donor
    if [[ -n "${input_spec}" ]]; then
        if [[ "${input_spec}" =~ ^https?:// ]]; then
            local fname
            fname="$(sanitize_url_filename "${input_spec}" "${default_filename}")"
            local dest="${role_dl_dir}/${fname}"
            download_file "${input_spec}" "${dest}"
            validate_nonempty_archive "${dest}" "${role}"
            printf '%s' "${dest}"
            return 0
        elif [[ -d "${input_spec}" ]]; then
            local abs_dir
            abs_dir="$(cd "${input_spec}" && pwd)"
            [[ -n "$(ls -A "${abs_dir}" 2>/dev/null || true)" ]] || die "${role} directory is empty: ${abs_dir}"
            log_ok "Using local ${role} directory: ${abs_dir}"
            printf '%s' "${abs_dir}"
            return 0
        elif [[ -f "${input_spec}" ]]; then
            local abs_file
            abs_file="$(cd "$(dirname "${input_spec}")" && pwd)/$(basename "${input_spec}")"
            validate_nonempty_archive "${abs_file}" "${role}"
            local staged_link
            staged_link="${role_dl_dir}/$(basename "${abs_file}")"
            if [[ "${abs_file}" != "${staged_link}" ]]; then
                ln -sf "${abs_file}" "${staged_link}"
            fi
            printf '%s' "${staged_link}"
            return 0
        else
            die "${role} source not found (neither local path nor HTTP/HTTPS URL): ${input_spec}"
        fi
    fi

    # Case 2: No CLI flag passed — check cached archive in ${DOWNLOAD_PATH}/${role}/
    local cached
    cached="$(find "${role_dl_dir}" -maxdepth 1 \( -type f -o -type l \) \( -name '*.tgz' -o -name '*.tar.gz' -o -name '*.zip' -o -name '*.img' -o -name '*.erofs' \) | sort | head -n 1 || true)"
    if [[ -n "${cached}" && -s "${cached}" ]]; then
        validate_nonempty_archive "${cached}" "${role}"
        printf '%s' "${cached}"
        return 0
    fi

    # Case 3: Check already-unpacked directory from an earlier run
    if [[ -d "${extracted_dir}/system" ]]; then
        log_info "Reusing previously extracted ${role} tree at ${extracted_dir}"
        printf '%s' "${extracted_dir}"
        return 0
    fi

    die "No ${role} source supplied and no cached archive found in ${role_dl_dir}. Pass --${role} <path|url>."
}

log_info "=== Resolving Stock POCO C40 (${STOCK_VENDOR_BASE}) Firmware ==="
STOCK_RESOLVED="$(resolve_source "${STOCK_SRC}" "stock" "frost_stock_${STOCK_VENDOR_BASE}.tgz" "${STOCK_EXTRACTED}")"

log_info "=== Resolving Donor Oplus Firmware (Profile: ${PROFILE}) ==="
DONOR_RESOLVED="$(resolve_source "${DONOR_SRC}" "donor" "donor_${PROFILE}.zip" "${DONOR_EXTRACTED}")"

if [[ "${STOCK_RESOLVED}" != "${STOCK_EXTRACTED}" ]]; then
    log_info "Unpacking stock frost firmware -> ${STOCK_EXTRACTED}"
    python3 "${FORGE_ROOT}/kitchen/unpack_firmware.py" \
        --input "${STOCK_RESOLVED}" \
        --out-dir "${STOCK_EXTRACTED}" \
        --role stock \
        --profile "${PROFILE}"
else
    log_ok "Stock frost tree already unpacked at ${STOCK_EXTRACTED}"
fi

if [[ "${DONOR_RESOLVED}" != "${DONOR_EXTRACTED}" ]]; then
    log_info "Unpacking donor Oplus firmware -> ${DONOR_EXTRACTED}"
    python3 "${FORGE_ROOT}/kitchen/unpack_firmware.py" \
        --input "${DONOR_RESOLVED}" \
        --out-dir "${DONOR_EXTRACTED}" \
        --role donor \
        --profile "${PROFILE}"
else
    log_ok "Donor Oplus tree already unpacked at ${DONOR_EXTRACTED}"
fi

log_ok "Both stock (${STOCK_EXTRACTED}) and donor (${DONOR_EXTRACTED}) sources are ready."
