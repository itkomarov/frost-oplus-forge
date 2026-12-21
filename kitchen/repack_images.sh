#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Android System-as-Root EXT4 & Sparse Repacker
# Merges base + stage `*_fs_meta.json` permissions/SELinux labels into master
# `fs_config` and `file_contexts`, populates an Android 11/12 kernel-5.4-safe
# ext4 rootfs via `mke2fs` + `e2fsdroid`, shrinks to minimum extent size with
# `e2fsck -fy` + `resize2fs -M`, enforces `FROST_SYSTEM_IMAGE_MAX_BYTES`, and
# converts to fastbootd-ready sparse `out/system.img` via `img2simg`.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "${SCRIPT_DIR}/../lib/common.sh"

export PATH="${FORGE_ROOT}/toolchain/bin:/usr/local/bin:${PATH}"

STAGING_DIR="${STAGE_ROOTFS}"
OUT_DIR="${OUT_PATH}"

usage() {
    cat <<'EOF'
Usage:
  kitchen/repack_images.sh --staging-dir <dir> --out-dir <dir>

Options:
  --staging-dir <dir>   Populated System-as-Root staging directory (default: work/staging_system)
  --out-dir <dir>       Output directory for sparse system.img (default: out)
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --staging-dir)
            STAGING_DIR="${2:?Missing value for --staging-dir}"
            shift 2
            ;;
        --out-dir)
            OUT_DIR="${2:?Missing value for --out-dir}"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown option '$1' in repack_images.sh (see --help)"
            ;;
    esac
done

require_linux_vds
require_cmd python3 mke2fs e2fsdroid e2fsck resize2fs img2simg

[[ -d "${STAGING_DIR}" ]] || die "Staging directory does not exist: ${STAGING_DIR}"
[[ -d "${STAGING_DIR}/system" ]] || die "Invalid SAR staging directory (missing system/): ${STAGING_DIR}"

STAGING_ABS="$(cd "${STAGING_DIR}" && pwd)"
mkdir -p "${OUT_DIR}"
OUT_ABS="$(cd "${OUT_DIR}" && pwd)"

META_DIR="$(cd "$(dirname "${STAGING_ABS}")" && pwd)/meta"
mkdir -p "${META_DIR}"

MASTER_FS_CONFIG="${META_DIR}/master_fs_config"
MASTER_FILE_CONTEXTS="${META_DIR}/master_file_contexts"

# ------------------------------------------------------------------------------
# 1. Merge base_fs_config / base_file_contexts + all *_fs_meta.json files
# ------------------------------------------------------------------------------
log_info "Compiling master fs_config and file_contexts from ${META_DIR}..."
python3 - "${STAGING_ABS}" "${META_DIR}" "${MASTER_FS_CONFIG}" "${MASTER_FILE_CONTEXTS}" <<'PY'
import json
import os
import re
import stat
import sys
from pathlib import Path

staging_dir = Path(sys.argv[1])
meta_dir = Path(sys.argv[2])
fs_out = Path(sys.argv[3])
fc_out = Path(sys.argv[4])

# Map rel_path -> (uid, gid, mode_int, cap_int)
fs_entries = {"/": (0, 0, 0o755, 0)}

# Ordered dict of regex_pattern -> selinux_context (later overrides earlier)
fc_entries = {
    "/": "u:object_r:rootfs:s0",
    "/.*": "u:object_r:system_file:s0",
    "/linkerconfig(/.*)?": "u:object_r:rootfs:s0",
    "/mnt(/.*)?": "u:object_r:rootfs:s0",
    "/mnt/vendor(/.*)?": "u:object_r:mnt_vendor_file:s0",
    "/system(/.*)?": "u:object_r:system_file:s0",
    "/system/bin/init": "u:object_r:init_exec:s0",
    "/system/lib(64)?(/.*)?": "u:object_r:system_lib_file:s0",
    "/system/etc/selinux(/.*)?": "u:object_r:sepolicy_file:s0",
}

base_fs = meta_dir / "base_fs_config"
if base_fs.is_file():
    for raw in base_fs.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) < 4:
            continue
        p_key = "/" if parts[0] == "/" else parts[0].strip("/")
        try:
            uid = int(parts[1], 0)
            gid = int(parts[2], 0)
            mode = int(parts[3], 8)
        except ValueError:
            continue
        cap = 0
        for extra in parts[4:]:
            if extra.startswith("capabilities="):
                try:
                    cap = int(extra.split("=", 1)[1], 0)
                except ValueError:
                    cap = 0
        fs_entries[p_key] = (uid, gid, mode, cap)

base_fc = meta_dir / "base_file_contexts"
if base_fc.is_file():
    for raw in base_fc.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) < 2:
            continue
        # Handle optional `--` / `-d` / `-l` file type specifiers in file_contexts
        if len(parts) >= 3 and parts[1].startswith("-") and len(parts[1]) == 2:
            pat_key = f"{parts[0]} {parts[1]}"
            ctx = parts[2]
        else:
            pat_key = parts[0]
            ctx = parts[1]
        if ctx.startswith("u:object_r:"):
            fc_entries[pat_key] = ctx

# Overlay all stage *_fs_meta.json files in deterministic order:
# port_oplus first, then hal/smali/tuning/custom_mods
meta_files = sorted(meta_dir.glob("*_fs_meta.json"), key=lambda p: (0 if "port_oplus" in p.name else 1, p.name))
for mf in meta_files:
    data = json.loads(mf.read_text(encoding="utf-8"))
    for raw_key, info in sorted(data.items()):
        p_key = "/" if raw_key.strip("/") == "" else raw_key.strip("/")
        uid = int(info.get("uid", 0))
        gid = int(info.get("gid", 0))
        mode_raw = str(info.get("mode", "0o644"))
        mode = int(mode_raw, 8) if mode_raw.startswith(("0o", "0O", "0")) and mode_raw != "0" else int(mode_raw, 0)
        cap_raw = str(info.get("capabilities", "0x0"))
        cap = int(cap_raw, 0)
        ctx = info.get("selinux_context", "u:object_r:system_file:s0")
        symlink_target = info.get("symlink_target")

        # Materialize symlink in staging tree if registered in metadata
        if symlink_target and p_key != "/":
            dst_p = staging_dir / p_key
            if not dst_p.is_symlink():
                if dst_p.is_dir():
                    import shutil
                    shutil.rmtree(dst_p)
                elif dst_p.exists():
                    dst_p.unlink()
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(symlink_target, dst_p)

        fs_entries[p_key] = (uid, gid, mode, cap)
        escaped = "/" if p_key == "/" else re.escape("/" + p_key)
        fc_entries[escaped] = ctx

# Walk staging_dir to guarantee every live inode has an fs_config entry
for root, dirs, files in os.walk(staging_dir, followlinks=False):
    dirs.sort()
    files.sort()
    rp = Path(root)
    for item in [rp / d for d in dirs] + [rp / f for f in files]:
        rel = item.relative_to(staging_dir).as_posix()
        if rel in fs_entries:
            continue
        st = item.lstat()
        is_link = stat.S_ISLNK(st.st_mode)
        is_dir = stat.S_ISDIR(st.st_mode)
        in_bin = "/bin/" in f"/{rel}/" or rel.startswith("system/bin/")
        gid = 2000 if (in_bin and not is_link) else 0
        if is_link:
            mode = 0o777
        elif is_dir:
            mode = 0o755
        elif in_bin or rel.endswith(".sh") or (st.st_mode & 0o111):
            mode = 0o755
        else:
            mode = 0o644
        fs_entries[rel] = (0, gid, mode, 0)

# Write AOSP canned_fs_config (<path> <uid> <gid> <mode>[ capabilities=0x...])
fs_lines = []
for key in ["/"] + sorted(k for k in fs_entries if k != "/"):
    uid, gid, mode, cap = fs_entries[key]
    cap_suffix = f" capabilities=0x{cap:x}" if cap else ""
    fs_lines.append(f"{key} {uid} {gid} {mode:04o}{cap_suffix}")

fc_lines = [f"{pat} {ctx}" for pat, ctx in fc_entries.items()]

with open(fs_out, "w", encoding="utf-8", newline="\n") as fh:
    fh.write("\n".join(fs_lines) + "\n")

with open(fc_out, "w", encoding="utf-8", newline="\n") as fh:
    fh.write("\n".join(fc_lines) + "\n")

print(f"[FROST-PY] Compiled {len(fs_lines)} fs_config entries and {len(fc_lines)} file_contexts rules (from {len(meta_files)} stage JSONs).")
PY

# ------------------------------------------------------------------------------
# 2. Compute Required EXT4 Allocation Size & Check Budget
# ------------------------------------------------------------------------------
TREE_BYTES="$(du -sb "${STAGING_ABS}" | awk '{print $1}')"
INODE_COUNT="$(find "${STAGING_ABS}" | wc -l | awk '{print $1}')"

# Allocate 20% headroom + 512B/inode + 128 MiB slack for initial mke2fs formatting;
# resize2fs -M will shrink the final image to minimum tight extent count afterward.
ALLOC_BYTES=$(( (TREE_BYTES * 120 / 100) + (INODE_COUNT * 512) + 134217728 ))
MIN_BYTES=$(( 64 * 1024 * 1024 ))
if [[ "${ALLOC_BYTES}" -lt "${MIN_BYTES}" ]]; then
    ALLOC_BYTES="${MIN_BYTES}"
fi
ALLOC_BLOCKS=$(( (ALLOC_BYTES + 4095) / 4096 ))
ALLOC_INODES=$(( INODE_COUNT + 4096 ))
if [[ "${ALLOC_INODES}" -lt 8192 ]]; then
    ALLOC_INODES=8192
fi

log_info "Staging payload: ${TREE_BYTES} bytes across ${INODE_COUNT} inodes (initial ext4 blocks: ${ALLOC_BLOCKS} x 4K)"

RAW_SYSTEM_IMG="${WORK_PATH}/system.raw.ext4.img"
SPARSE_SYSTEM_IMG="${OUT_ABS}/system.img"
rm -f "${RAW_SYSTEM_IMG}" "${SPARSE_SYSTEM_IMG}"

# ------------------------------------------------------------------------------
# 3. Format EXT4 (Linux 5.4 JR510 Safe Superblock Features) + Populate via e2fsdroid
# ------------------------------------------------------------------------------
MKE2FS_BIN="mke2fs"
if command -v mke2fs.android >/dev/null 2>&1; then
    MKE2FS_BIN="mke2fs.android"
fi

EXT4_FEATURES="^has_journal"
if [[ -f /etc/mke2fs.conf ]]; then
    if grep -q "orphan_file" /etc/mke2fs.conf 2>/dev/null; then
        EXT4_FEATURES="${EXT4_FEATURES},^orphan_file"
    fi
    if grep -q "metadata_csum_seed" /etc/mke2fs.conf 2>/dev/null; then
        EXT4_FEATURES="${EXT4_FEATURES},^metadata_csum_seed"
    fi
fi

log_info "Creating raw ext4 container via ${MKE2FS_BIN} (features: ${EXT4_FEATURES})..."
"${MKE2FS_BIN}" \
    -t ext4 \
    -b 4096 \
    -I 256 \
    -N "${ALLOC_INODES}" \
    -O "${EXT4_FEATURES}" \
    -L "/" \
    -M "/" \
    -U "00000000-0000-0000-0000-000000000000" \
    -E "hash_seed=00000000-0000-0000-0000-000000000000" \
    -F "${RAW_SYSTEM_IMG}" \
    "${ALLOC_BLOCKS}"

log_info "Populating rootfs, UID/GID/capabilities, and SELinux xattrs via e2fsdroid..."
e2fsdroid \
    -e \
    -T 1640995200 \
    -f "${STAGING_ABS}" \
    -S "${MASTER_FILE_CONTEXTS}" \
    -C "${MASTER_FS_CONFIG}" \
    -a / \
    "${RAW_SYSTEM_IMG}"

# ------------------------------------------------------------------------------
# 4. Optimize, Shrink to Minimum Blocks, and Enforce frost Super Budget
# ------------------------------------------------------------------------------
log_info "Running pre-shrink e2fsck verification..."
EC=0
e2fsck -fy "${RAW_SYSTEM_IMG}" || EC=$?
if [[ "${EC}" -gt 1 ]]; then
    die "e2fsck failed on ${RAW_SYSTEM_IMG} with exit code ${EC}"
fi

log_info "Shrinking ext4 image to minimal footprint via resize2fs -M..."
resize2fs -M "${RAW_SYSTEM_IMG}"

EC=0
e2fsck -fy "${RAW_SYSTEM_IMG}" || EC=$?
if [[ "${EC}" -gt 1 ]]; then
    die "Post-shrink e2fsck failed on ${RAW_SYSTEM_IMG} with exit code ${EC}"
fi

FINAL_RAW_BYTES="$(stat -c '%s' "${RAW_SYSTEM_IMG}")"
MAX_BUDGET="${FROST_SYSTEM_IMAGE_MAX_BYTES:-3750000000}"

log_info "Shrunk logical ext4 system size: ${FINAL_RAW_BYTES} bytes (budget: ${MAX_BUDGET} bytes)"
if [[ "${FINAL_RAW_BYTES}" -gt "${MAX_BUDGET}" ]]; then
    OVER_MB=$(( (FINAL_RAW_BYTES - MAX_BUDGET) / 1048576 ))
    rm -f "${RAW_SYSTEM_IMG}"
    die "Repacked logical system image (${FINAL_RAW_BYTES} bytes) exceeds FROST_SYSTEM_IMAGE_MAX_BYTES (${MAX_BUDGET} bytes) by ~${OVER_MB} MiB!"
fi

# ------------------------------------------------------------------------------
# 5. Convert to Sparse Image (out/system.img) & Emit Build Metadata
# ------------------------------------------------------------------------------
log_info "Converting raw ext4 image to Android sparse image -> ${SPARSE_SYSTEM_IMG}"
img2simg "${RAW_SYSTEM_IMG}" "${SPARSE_SYSTEM_IMG}" 4096
rm -f "${RAW_SYSTEM_IMG}"

[[ -s "${SPARSE_SYSTEM_IMG}" ]] || die "img2simg failed to generate non-empty ${SPARSE_SYSTEM_IMG}"
SPARSE_BYTES="$(stat -c '%s' "${SPARSE_SYSTEM_IMG}")"
SPARSE_SHA256="$(sha256_of "${SPARSE_SYSTEM_IMG}")"

python3 - "${OUT_ABS}/system_repack_info.json" "${FINAL_RAW_BYTES}" "${SPARSE_BYTES}" "${MAX_BUDGET}" "${SPARSE_SHA256}" <<'PY'
import json
import sys
from pathlib import Path

out_file = Path(sys.argv[1])
info = {
    "image": "system.img",
    "fs_type": "ext4",
    "sparse": True,
    "logical_raw_bytes": int(sys.argv[2]),
    "sparse_file_bytes": int(sys.argv[3]),
    "frost_budget_bytes": int(sys.argv[4]),
    "sha256": sys.argv[5],
}
with open(out_file, "w", encoding="utf-8", newline="\n") as fh:
    fh.write(json.dumps(info, indent=2, sort_keys=True) + "\n")
PY

log_ok "Built sparse ${SPARSE_SYSTEM_IMG} (sparse: ${SPARSE_BYTES} B, logical: ${FINAL_RAW_BYTES} B, sha256: ${SPARSE_SHA256:0:16}...)"
