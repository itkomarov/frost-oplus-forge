#!/usr/bin/env bash
# ==============================================================================
# POCO C40 (frost / JLQ JR510) HAL & Driver Pack Builder
# Assembles a complete System-as-Root `system/` overlay inside `--out-dir`
# containing init .rc scripts, early sensor/Bluetooth/CNE scripts, uinput-fpc
# keylayout, flush-fixed sensor blob, VINTF matrix, VNDK 30 SELinux CIL rules,
# and verified stock IMS/VoLTE + FM blobs harvested from `--stock-dir`.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../lib/common.sh
source "${SCRIPT_DIR}/../../../lib/common.sh"

DEVICE_FROST_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

usage() {
    cat <<'EOF'
Usage:
  device/frost/hal/build_hal_pack.sh --stock-dir <dir> --out-dir <dir> [--strict-blobs]

Options:
  --stock-dir <dir>    Path to extracted stock frost firmware (optional if not yet extracted)
  --out-dir <dir>      Target directory where system/ overlay and hal_pack_manifest.json are written
  --strict-blobs       Fail if --stock-dir is missing any IMS/VoLTE or FM proprietary blob
  -h, --help           Show this help message
EOF
}

STOCK_DIR=""
OUT_DIR=""
STRICT_BLOBS=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --stock-dir)
            STOCK_DIR="${2:?Missing value for --stock-dir}"
            shift 2
            ;;
        --out-dir)
            OUT_DIR="${2:?Missing value for --out-dir}"
            shift 2
            ;;
        --strict-blobs)
            STRICT_BLOBS=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown argument: $1 (run with --help)"
            ;;
    esac
done

[[ -n "${OUT_DIR}" ]] || die "Missing required --out-dir <dir>"

resolve_python() {
    local candidate
    for candidate in python3 python; do
        if command -v "${candidate}" >/dev/null 2>&1 && \
           "${candidate}" -c "import sys; sys.exit(0 if sys.version_info[0] >= 3 else 1)" >/dev/null 2>&1; then
            printf '%s\n' "${candidate}"
            return 0
        fi
    done
    die "Python 3 is required to assemble hal_pack_manifest.json"
}

install_file() {
    local src="$1"
    local dst="$2"
    local mode="$3"
    [[ -f "${src}" ]] || die "Missing HAL source file: ${src}"
    mkdir -p "$(dirname "${dst}")"
    cp -f "${src}" "${dst}"
    chmod "${mode}" "${dst}"
}

log_info "Assembling POCO C40 (frost / ${SOC_PLATFORM}) HAL & Driver Pack -> ${OUT_DIR}"

# Clean previous output overlay tree for deterministic builds
rm -rf "${OUT_DIR}/system" "${OUT_DIR}/hal_pack_manifest.json"
mkdir -p \
    "${OUT_DIR}/system/bin" \
    "${OUT_DIR}/system/etc/init" \
    "${OUT_DIR}/system/etc/c40-sensors" \
    "${OUT_DIR}/system/etc/vintf" \
    "${OUT_DIR}/system/etc/selinux" \
    "${OUT_DIR}/system/etc/frost_hal" \
    "${OUT_DIR}/system/usr/keylayout" \
    "${OUT_DIR}/system/system_ext/etc/permissions"

# 1. Verify patched sensor blob SHA-256 against frost.env contract
FIXED_SENSOR_BLOB="${DEVICE_FROST_DIR}/blobs/sensors/libhubconnection-flush-fixed.so"
verify_sha256 "${FIXED_SENSOR_BLOB}" "${SHA256_FIXED_LIBHUBCONNECTION}"

# 2. Stage static HAL & driver fixes into system/ overlay
install_file \
    "${DEVICE_FROST_DIR}/keylayout/Vendor_0666_Product_0888.kl" \
    "${OUT_DIR}/system/usr/keylayout/Vendor_0666_Product_0888.kl" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/init/init.frost.fixes.rc" \
    "${OUT_DIR}/system/etc/init/init.frost.fixes.rc" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/init/init.frost.oplus_mounts.rc" \
    "${OUT_DIR}/system/etc/init/init.frost.oplus_mounts.rc" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/bin/frost-early-hal.sh" \
    "${OUT_DIR}/system/bin/frost-early-hal.sh" \
    0755

install_file \
    "${DEVICE_FROST_DIR}/bin/frost-cne-grant.sh" \
    "${OUT_DIR}/system/bin/frost-cne-grant.sh" \
    0755

install_file \
    "${FIXED_SENSOR_BLOB}" \
    "${OUT_DIR}/system/etc/c40-sensors/libhubconnection-flush-fixed.so" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/vintf/compatibility_matrix.frost.xml" \
    "${OUT_DIR}/system/etc/vintf/compatibility_matrix.frost.xml" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/sepolicy/frost_oplus_compat.cil" \
    "${OUT_DIR}/system/etc/selinux/frost_oplus_compat.cil" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/ims/privapp-permissions-qti-ims.xml" \
    "${OUT_DIR}/system/system_ext/etc/permissions/privapp-permissions-qti-ims.xml" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/ims/ims_overlay_config.xml" \
    "${OUT_DIR}/system/etc/frost_hal/ims_overlay_config.xml" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/ims/wifi_overlay_config.xml" \
    "${OUT_DIR}/system/etc/frost_hal/wifi_overlay_config.xml" \
    0644

install_file \
    "${DEVICE_FROST_DIR}/audio/bluetooth_audio_policy_configuration_frost.xml" \
    "${OUT_DIR}/system/etc/frost_hal/bluetooth_audio_policy_configuration_frost.xml" \
    0644

# 3. Harvest verified stock IMS/VoLTE + FM blobs from --stock-dir (when available)
#    and write deterministic hal_pack_manifest.json with fs_config/SELinux metadata.
PY_BIN="$(resolve_python)"

"${PY_BIN}" - "${FORGE_ROOT}" "${DEVICE_FROST_DIR}" "${STOCK_DIR}" "${OUT_DIR}" "${STRICT_BLOBS}" <<'PYEOF'
import json
import os
import shutil
import sys
from pathlib import Path

forge_root = Path(sys.argv[1]).resolve()
device_dir = Path(sys.argv[2]).resolve()
stock_dir_arg = sys.argv[3].strip()
out_dir = Path(sys.argv[4]).resolve()
strict_blobs = sys.argv[5] == "1"

sys.path.insert(0, str(forge_root))
from lib.python_common import load_frost_env, sha256_file, write_text_lf  # noqa: E402

frost_env = load_frost_env()
stock_dir = Path(stock_dir_arg).resolve() if stock_dir_arg else None

STATIC_FILES = [
    ("system/usr/keylayout/Vendor_0666_Product_0888.kl", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/etc/init/init.frost.fixes.rc", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/etc/init/init.frost.oplus_mounts.rc", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/bin/frost-early-hal.sh", 0o755, 2000, "u:object_r:system_file:s0"),
    ("system/bin/frost-cne-grant.sh", 0o755, 2000, "u:object_r:system_file:s0"),
    ("system/etc/c40-sensors/libhubconnection-flush-fixed.so", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/etc/vintf/compatibility_matrix.frost.xml", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/etc/selinux/frost_oplus_compat.cil", 0o644, 0, "u:object_r:sepolicy_file:s0"),
    ("system/system_ext/etc/permissions/privapp-permissions-qti-ims.xml", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/etc/frost_hal/ims_overlay_config.xml", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/etc/frost_hal/wifi_overlay_config.xml", 0o644, 0, "u:object_r:system_file:s0"),
    ("system/etc/frost_hal/bluetooth_audio_policy_configuration_frost.xml", 0o644, 0, "u:object_r:system_file:s0"),
]


def locate_stock_blob(root: Path, source_rel: str):
    clean = source_rel.lstrip("/")
    candidates = [
        root / clean,
        root / "system" / clean,
        root / "partitions" / clean,
    ]
    if clean.startswith("system_ext/"):
        sub = clean[len("system_ext/"):]
        candidates.append(root / sub)
        candidates.append(root / "system_ext" / "system_ext" / sub)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def selinux_for_blob(rel_target: str) -> str:
    if "/lib/" in rel_target or "/lib64/" in rel_target:
        return "u:object_r:system_lib_file:s0"
    return "u:object_r:system_file:s0"


staged_records = []
fs_metadata = {}

for rel_path, mode, gid, secontext in STATIC_FILES:
    full_path = out_dir / rel_path
    if not full_path.is_file():
        raise RuntimeError(f"Expected staged file missing: {full_path}")
    digest = sha256_file(full_path)
    size = full_path.stat().st_size
    staged_records.append({
        "target": rel_path,
        "category": "static_hal_fix",
        "bytes": size,
        "sha256": digest,
        "mode": f"0{mode:o}",
        "selinux_context": secontext,
    })
    fs_metadata[rel_path] = {
        "uid": 0,
        "gid": gid,
        "mode": oct(mode),
        "selinux_context": secontext,
        "capabilities": "0x0",
        "symlink_target": None,
    }

spec_groups = [
    ("ims_volte", device_dir / "ims" / "proprietary-files.json"),
    ("fm_radio", device_dir / "ims" / "proprietary-fm.json"),
]

blob_results = []
harvested_count = 0
missing_count = 0
mismatch_count = 0

for group_name, spec_file in spec_groups:
    entries = json.loads(spec_file.read_text(encoding="utf-8"))
    for item in entries:
        src_spec = item["source"]
        expected_sha = item["sha256"].lower()
        expected_bytes = int(item["bytes"])
        # Flattened SAS target: /system_ext/... -> system/system_ext/...
        target_rel = f"system/{src_spec.lstrip('/')}"

        if stock_dir is None or not stock_dir.is_dir():
            missing_count += 1
            blob_results.append({
                "group": group_name,
                "source": src_spec,
                "target": target_rel,
                "expected_bytes": expected_bytes,
                "expected_sha256": expected_sha,
                "status": "stock_dir_unavailable",
            })
            continue

        found_src = locate_stock_blob(stock_dir, src_spec)
        if found_src is None:
            missing_count += 1
            blob_results.append({
                "group": group_name,
                "source": src_spec,
                "target": target_rel,
                "expected_bytes": expected_bytes,
                "expected_sha256": expected_sha,
                "status": "missing_in_stock_dir",
            })
            continue

        actual_bytes = found_src.stat().st_size
        actual_sha = sha256_file(found_src)
        if actual_sha != expected_sha or actual_bytes != expected_bytes:
            mismatch_count += 1
            print(
                f"[FROST-WARN] Blob verification mismatch for {src_spec}: "
                f"expected ({expected_bytes}B, {expected_sha[:12]}...), "
                f"got ({actual_bytes}B, {actual_sha[:12]}...)",
                file=sys.stderr,
            )
            blob_results.append({
                "group": group_name,
                "source": src_spec,
                "resolved_from": str(found_src),
                "target": target_rel,
                "expected_bytes": expected_bytes,
                "actual_bytes": actual_bytes,
                "expected_sha256": expected_sha,
                "actual_sha256": actual_sha,
                "status": "verification_failed",
            })
            continue

        dst_path = out_dir / target_rel
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(found_src, dst_path)
        os.chmod(dst_path, 0o644)
        secontext = selinux_for_blob(target_rel)
        harvested_count += 1

        staged_records.append({
            "target": target_rel,
            "category": group_name,
            "bytes": actual_bytes,
            "sha256": actual_sha,
            "mode": "0644",
            "selinux_context": secontext,
        })
        fs_metadata[target_rel] = {
            "uid": 0,
            "gid": 0,
            "mode": oct(0o644),
            "selinux_context": secontext,
            "capabilities": "0x0",
            "symlink_target": None,
        }
        blob_results.append({
            "group": group_name,
            "source": src_spec,
            "resolved_from": str(found_src),
            "target": target_rel,
            "bytes": actual_bytes,
            "sha256": actual_sha,
            "status": "harvested",
        })

if strict_blobs and (missing_count > 0 or mismatch_count > 0):
    raise SystemExit(
        f"Strict blob harvest failed: harvested={harvested_count}, "
        f"missing={missing_count}, mismatch={mismatch_count}"
    )

manifest = {
    "device": frost_env.get("DEVICE_CODENAME", "frost"),
    "model": frost_env.get("DEVICE_MODEL", "POCO C40"),
    "soc": frost_env.get("SOC_PLATFORM", "jr510"),
    "target_vndk": int(frost_env.get("TARGET_VNDK_VERSION", "30")),
    "stock_vendor_base": frost_env.get("STOCK_VENDOR_BASE", "V13.0.17.0.RGFRUXM"),
    "verified_hashes": {
        "stock_libhubconnection_so": frost_env["SHA256_STOCK_LIBHUBCONNECTION"],
        "fixed_libhubconnection_so": frost_env["SHA256_FIXED_LIBHUBCONNECTION"],
        "stock_cne_apk": frost_env["SHA256_STOCK_CNE_APK"],
    },
    "summary": {
        "static_files_staged": len(STATIC_FILES),
        "proprietary_blobs_total": len(blob_results),
        "proprietary_blobs_harvested": harvested_count,
        "proprietary_blobs_missing": missing_count,
        "proprietary_blobs_mismatched": mismatch_count,
    },
    "staged_files": staged_records,
    "proprietary_harvest": blob_results,
    "fs_metadata": fs_metadata,
}

manifest_path = out_dir / "hal_pack_manifest.json"
write_text_lf(manifest_path, json.dumps(manifest, indent=2) + "\n")
print(
    f"[FROST-PY] HAL pack ready: {len(STATIC_FILES)} static fixes + "
    f"{harvested_count}/{len(blob_results)} verified stock IMS/FM blobs harvested."
)
PYEOF

log_ok "HAL pack manifest written to ${OUT_DIR}/hal_pack_manifest.json"
