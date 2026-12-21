#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — 1-Command Fresh VDS Bootstrapper
# Usage on fresh Ubuntu 22.04 / 24.04 x86_64 VDS:
#   curl -fsSL https://raw.githubusercontent.com/itkomarov/frost-oplus-forge/main/vds_quickstart.sh | bash
# ==============================================================================
set -euo pipefail

REPO_URL="${FROST_REPO_URL:-https://github.com/itkomarov/frost-oplus-forge.git}"
INSTALL_DIR="${FROST_INSTALL_DIR:-$HOME/frost-oplus-forge}"
MIN_SWAP_MB=8192
TMUX_SESSION="frost"

log() { printf '\033[1;36m[VDS-BOOT]\033[0m %s\n' "$*"; }
err() { printf '\033[1;31m[VDS-ERR]\033[0m  %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == "Linux" ]] || err "Run this script on your Ubuntu/Debian Linux VDS."
[[ "$(uname -m)" == "x86_64" ]] || err "x86_64 VDS required for AOSP Clang & Android image tools (detected: $(uname -m))."

SUDO=""
if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    command -v sudo >/dev/null 2>&1 && SUDO="sudo" || err "Run as root or install sudo."
fi

log "Checking VDS memory & swap..."
TOTAL_SWAP_MB="$(awk '/SwapTotal/ {printf "%d", $2/1024}' /proc/meminfo)"
if [[ "${TOTAL_SWAP_MB}" -lt "${MIN_SWAP_MB}" ]]; then
    if [[ ! -f /swapfile_frost ]]; then
        log "Creating 8 GB NVMe swapfile (/swapfile_frost) to prevent ld.lld / e2fsdroid OOM..."
        ${SUDO} fallocate -l 8G /swapfile_frost 2>/dev/null || ${SUDO} dd if=/dev/zero of=/swapfile_frost bs=1M count=8192 status=progress
        ${SUDO} chmod 600 /swapfile_frost
        ${SUDO} mkswap /swapfile_frost
        ${SUDO} swapon /swapfile_frost
        if ! grep -q '/swapfile_frost' /etc/fstab; then
            echo '/swapfile_frost none swap sw 0 0' | ${SUDO} tee -a /etc/fstab >/dev/null
        fi
    else
        ${SUDO} swapon /swapfile_frost 2>/dev/null || true
    fi
fi

log "Installing base bootstrap packages (git, tmux, curl, ca-certificates, python3)..."
export DEBIAN_FRONTEND=noninteractive
${SUDO} apt-get update -qq
${SUDO} apt-get install -y -qq git tmux curl ca-certificates python3

if [[ ! -d "${INSTALL_DIR}/.git" ]]; then
    log "Cloning ${REPO_URL} -> ${INSTALL_DIR}..."
    git clone "${REPO_URL}" "${INSTALL_DIR}"
else
    log "Updating existing checkout in ${INSTALL_DIR}..."
    git -C "${INSTALL_DIR}" pull --ff-only
fi

cd "${INSTALL_DIR}"
chmod +x forge.sh vds_quickstart.sh

log "Running VDS toolchain & Android kitchen setup (./forge.sh setup-vds)..."
./forge.sh setup-vds

log "Bootstrap complete!"
if [[ -t 0 && -t 1 ]] && [[ -z "${TMUX:-}" ]]; then
    log "Launching persistent tmux session '${TMUX_SESSION}' (safe against SSH disconnects)..."
    if tmux has-session -t "${TMUX_SESSION}" 2>/dev/null; then
        exec tmux attach-session -t "${TMUX_SESSION}"
    else
        exec tmux new-session -s "${TMUX_SESSION}" "cd '${INSTALL_DIR}' && ./forge.sh tui; exec bash"
    fi
else
    log "Next step:"
    log "  tmux new -s ${TMUX_SESSION}"
    log "  cd ${INSTALL_DIR} && ./forge.sh tui"
fi
