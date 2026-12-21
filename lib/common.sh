#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Shared Linux VDS Shell Library
# ==============================================================================
set -euo pipefail

FORGE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../configs/frost.env
source "${FORGE_ROOT}/configs/frost.env"

export WORK_PATH="${FORGE_ROOT}/${FORGE_WORK_DIR}"
export DOWNLOAD_PATH="${FORGE_ROOT}/${FORGE_DOWNLOAD_DIR}"
export OUT_PATH="${FORGE_ROOT}/${FORGE_OUT_DIR}"
export DIST_PATH="${FORGE_ROOT}/${FORGE_DIST_DIR}"
export STAGE_ROOTFS="${WORK_PATH}/staging_system"
export STOCK_EXTRACTED="${WORK_PATH}/stock_frost"
export DONOR_EXTRACTED="${WORK_PATH}/donor_oplus"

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

log_info() { printf '%s[FROST-FORGE]%s %s\n' "${C_INFO}" "${C_RESET}" "$*"; }
log_ok()   { printf '%s[FROST-OK]%s    %s\n' "${C_OK}" "${C_RESET}" "$*"; }
log_warn() { printf '%s[FROST-WARN]%s  %s\n' "${C_WARN}" "${C_RESET}" "$*" >&2; }
log_err()  { printf '%s[FROST-ERR]%s   %s\n' "${C_ERR}" "${C_RESET}" "$*" >&2; }
die()      { log_err "$*"; exit 1; }

ensure_dirs() {
    mkdir -p "${WORK_PATH}" "${DOWNLOAD_PATH}" "${OUT_PATH}" "${DIST_PATH}"
}

require_linux_vds() {
    local os
    os="$(uname -s)"
    [[ "${os}" == "Linux" ]] || die "This build stage requires a Linux VDS (detected: ${os}). Run './forge.sh verify' for host-agnostic checks."
}

require_cmd() {
    local cmd
    for cmd in "$@"; do
        command -v "${cmd}" >/dev/null 2>&1 || die "Missing required command '${cmd}'. Run './forge.sh setup-vds' first."
    done
}

sha256_of() {
    local file="$1"
    [[ -f "${file}" ]] || die "sha256_of: file not found: ${file}"
    sha256sum "${file}" | awk '{print tolower($1)}'
}

verify_sha256() {
    local file="$1"
    local expected
    expected="$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')"
    local actual
    actual="$(sha256_of "${file}")"
    if [[ "${actual}" != "${expected}" ]]; then
        die "SHA-256 mismatch on ${file}: expected ${expected}, got ${actual}"
    fi
    log_ok "Verified SHA-256 for $(basename "${file}") (${actual:0:12}...)"
}

download_file() {
    local url="$1"
    local dest="$2"
    local expected_sha="${3:-}"

    mkdir -p "$(dirname "${dest}")"
    if [[ -f "${dest}" && -n "${expected_sha}" ]]; then
        local cur_sha
        cur_sha="$(sha256_of "${dest}")"
        if [[ "${cur_sha}" == "$(printf '%s' "${expected_sha}" | tr '[:upper:]' '[:lower:]')" ]]; then
            log_info "Cached valid download: $(basename "${dest}")"
            return 0
        fi
        log_warn "Cached file hash mismatch for $(basename "${dest}"), re-downloading..."
        rm -f "${dest}"
    fi

    log_info "Downloading ${url} -> ${dest}"
    if command -v aria2c >/dev/null 2>&1; then
        aria2c -x16 -s16 -k1M --allow-overwrite=true --file-allocation=none \
            -d "$(dirname "${dest}")" -o "$(basename "${dest}")" "${url}"
    else
        curl -fL --retry 5 --retry-delay 3 --continue-at - -o "${dest}" "${url}"
    fi

    if [[ -n "${expected_sha}" ]]; then
        verify_sha256 "${dest}" "${expected_sha}"
    fi
}

clone_pinned_git() {
    local repo_url="$1"
    local commit_sha="$2"
    local target_dir="$3"
    local branch="${4:-}"

    if [[ ! -d "${target_dir}/.git" ]]; then
        mkdir -p "${target_dir}"
        git init -q "${target_dir}"
        git -C "${target_dir}" remote add origin "${repo_url}"
    else
        git -C "${target_dir}" remote set-url origin "${repo_url}"
    fi

    if ! git -C "${target_dir}" cat-file -e "${commit_sha}^{commit}" 2>/dev/null; then
        log_info "Fetching ${repo_url} @ ${commit_sha:0:12}..."
        if ! git -C "${target_dir}" fetch --depth=1 origin "${commit_sha}"; then
            if [[ -n "${branch}" ]]; then
                git -C "${target_dir}" fetch --depth=50 origin "${branch}"
            else
                git -C "${target_dir}" fetch origin
            fi
        fi
    fi
    git -C "${target_dir}" checkout -f "${commit_sha}"
}

run_as_root() {
    if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    else
        die "Root privileges (or sudo) required for: $*"
    fi
}
