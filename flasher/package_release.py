#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Release Bundle & Archive Packager

Assembles the flashable POCO C40 (`frost` / JLQ JR510) release bundle and
ZIP64 archive inside `--dist-dir`:
  - `system.img`                  (flattened System-as-Root Oplus Android 12 image)
  - `boot.img`                    (Boot Header v3, Linux 5.4.242 + KernelSU-Next + SUSFS)
  - `vbmeta.img`                  (AVB 2.0 flags=0x03; auto-generated via make_vbmeta.py if absent)
  - `kernel/AnyKernel3-frost-ksu.zip` (standalone flashable kernel package)
  - `flash_windows.ps1`           (Windows PowerShell 5.1+ fastbootd flasher, CRLF)
  - `flash_linux.sh`              (Linux bash fastbootd flasher, LF, chmod 0755)
  - `unbrick_restore_stock.md`    (Russian MIUI V13.0.17.0.RGFRUXM recovery manual, LF)
  - `BUILD_INFO.json`             (deterministic build provenance & partition metadata)
  - `SHA256SUMS.txt`              (GNU coreutils compatible SHA-256 manifest)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

FORGE_ROOT = Path(__file__).resolve().parents[1]
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from flasher.vbmeta.make_vbmeta import (  # noqa: E402
    AVB_FLAGS_DISABLED_ALL,
    parse_vbmeta_header,
    write_vbmeta_image,
)
from lib.python_common import (  # noqa: E402
    load_frost_env,
    load_partition_spec,
    log_info,
    log_warn,
    sha256_file,
    write_text_lf,
)

FLASHER_DIR = Path(__file__).resolve().parent


def _detect_git_revision(repo_root: Path) -> str:
    """Read-only query of current HEAD commit if git is available."""
    git_dir = repo_root / ".git"
    if not git_dir.exists():
        return "unknown"
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        rev = proc.stdout.strip()
        return rev if proc.returncode == 0 and rev else "uncommitted"
    except Exception:
        return "unknown"


def _stage_file_fast(src: Path, dst: Path, executable: bool = False) -> None:
    """Hardlink large immutable build outputs when on the same filesystem, else copy."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    linked = False
    if src.stat().st_size >= 16 * 1024 * 1024:
        try:
            os.link(src, dst)
            linked = True
        except OSError:
            linked = False
    if not linked:
        shutil.copy2(src, dst)
    if executable:
        try:
            dst.chmod(0o755)
        except OSError:
            pass


def _write_crlf_script(src: Path, dst: Path) -> None:
    """Ensure Windows PowerShell script uses clean UTF-8 (no BOM) with CRLF endings."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    text = src.read_text(encoding="utf-8")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    with open(dst, "w", encoding="utf-8", newline="") as fh:
        fh.write(normalized)


def _write_lf_asset(src: Path, dst: Path, executable: bool = False) -> None:
    """Copy a text/shell/markdown asset normalizing strictly to UTF-8 LF."""
    content = src.read_text(encoding="utf-8")
    write_text_lf(dst, content)
    if executable:
        try:
            dst.chmod(0o755)
        except OSError:
            pass


def _ensure_valid_vbmeta(out_dir: Path) -> Path:
    """Locate existing vbmeta.img in out_dir or auto-generate via make_vbmeta.py."""
    vbmeta_path = out_dir / "vbmeta.img"
    if vbmeta_path.is_file():
        try:
            hdr = parse_vbmeta_header(vbmeta_path.read_bytes())
            if hdr["flags"] == AVB_FLAGS_DISABLED_ALL:
                log_info(
                    f"Using existing validated vbmeta.img ({hdr['image_size']} bytes, flags=0x{hdr['flags']:02x})"
                )
                return vbmeta_path
            log_warn(
                f"Existing vbmeta.img has flags=0x{hdr['flags']:02x} (expected 0x03); regenerating..."
            )
        except Exception as exc:
            log_warn(f"Existing vbmeta.img failed validation ({exc}); regenerating...")

    log_info(f"Auto-generating AVB 2.0 disabled-verity vbmeta.img -> {vbmeta_path}")
    return write_vbmeta_image(vbmeta_path, flags=AVB_FLAGS_DISABLED_ALL)


def _locate_anykernel_zip(out_dir: Path) -> Optional[Path]:
    candidates = [
        out_dir / "kernel" / "AnyKernel3-frost-ksu.zip",
        out_dir / "AnyKernel3-frost-ksu.zip",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _collect_optional_stage_reports(out_dir: Path) -> Dict[str, Any]:
    reports: Dict[str, Any] = {}
    candidate_json_files = [
        out_dir / "hal_pack" / "hal_pack_manifest.json",
        out_dir / "smali_patch_report.json",
        out_dir / "tuning_summary.json",
    ]
    for path in candidate_json_files:
        if path.is_file():
            try:
                reports[path.stem] = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                pass
    return reports


def _add_file_to_zip(
    zf: zipfile.ZipFile,
    src_path: Path,
    arcname: str,
    unix_mode: int = 0o644,
    timestamp: Tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0),
) -> None:
    """Write a file into a ZIP64 archive preserving POSIX executable permissions."""
    st = src_path.stat()
    zinfo = zipfile.ZipInfo(filename=arcname, date_time=timestamp)
    zinfo.external_attr = ((0o100000 | (unix_mode & 0o7777)) & 0xFFFF) << 16
    zinfo.flag_bits |= 0x800  # UTF-8 filename flag

    # Already-compressed archives are stored directly; sparse .img and scripts deflate fast.
    if src_path.suffix.lower() in {".zip", ".gz", ".lz4", ".xz", ".zst"}:
        compress_type = zipfile.ZIP_STORED
        compress_level = None
    elif st.st_size >= 64 * 1024 * 1024:
        compress_type = zipfile.ZIP_DEFLATED
        compress_level = 1
    else:
        compress_type = zipfile.ZIP_DEFLATED
        compress_level = 6

    zinfo.compress_type = compress_type
    with zf.open(zinfo, mode="w", force_zip64=(st.st_size >= 0x7FFFFFFF)) as dest_stream:
        with open(src_path, "rb") as src_stream:
            shutil.copyfileobj(src_stream, dest_stream, length=4 * 1024 * 1024)
    # Silence unused-variable lint on Python versions where compresslevel isn't passed to zf.open
    _ = compress_level


def package_release(
    out_dir: Path,
    dist_dir: Path,
    profile: str,
    version_tag: Optional[str] = None,
    build_zip: bool = True,
    require_anykernel: bool = False,
) -> Dict[str, Any]:
    """Assemble the complete release bundle directory and versioned ZIP archive."""
    frost_env = load_frost_env()
    part_spec = load_partition_spec()

    out_dir = out_dir.resolve()
    dist_dir = dist_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)

    system_img = out_dir / "system.img"
    boot_img = out_dir / "boot.img"

    missing_core: List[str] = []
    if not system_img.is_file():
        missing_core.append(str(system_img))
    if not boot_img.is_file():
        missing_core.append(str(boot_img))
    if missing_core:
        raise FileNotFoundError(
            "Cannot package release — missing required build output image(s): "
            + ", ".join(missing_core)
        )

    sys_max = int(frost_env.get("FROST_SYSTEM_IMAGE_MAX_BYTES", "3750000000"))
    if system_img.stat().st_size > sys_max:
        log_warn(
            f"system.img file size ({system_img.stat().st_size} bytes) exceeds "
            f"FROST_SYSTEM_IMAGE_MAX_BYTES ({sys_max} bytes) — verify sparse conversion!"
        )

    vbmeta_img = _ensure_valid_vbmeta(out_dir)
    ak3_src = _locate_anykernel_zip(out_dir)
    if ak3_src is None and require_anykernel:
        raise FileNotFoundError(
            f"Missing required kernel package: {out_dir / 'kernel' / 'AnyKernel3-frost-ksu.zip'}"
        )

    flash_win_src = FLASHER_DIR / "flash_windows.ps1"
    flash_lin_src = FLASHER_DIR / "flash_linux.sh"
    unbrick_src = FLASHER_DIR / "unbrick_restore_stock.md"
    for asset in (flash_win_src, flash_lin_src, unbrick_src):
        if not asset.is_file():
            raise FileNotFoundError(f"Missing flasher repository asset: {asset}")

    utc_now = dt.datetime.now(dt.timezone.utc)
    date_stamp = utc_now.strftime("%Y%m%d")
    resolved_version = (
        version_tag
        or os.environ.get("FROST_FORGE_VERSION")
        or f"v1.0.0-{date_stamp}"
    )
    safe_profile = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in profile)
    safe_ver = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in resolved_version)
    bundle_name = f"frost-forge-{safe_profile}-{safe_ver}"

    bundle_dir = dist_dir / bundle_name
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    bundle_dir.mkdir(parents=True, exist_ok=True)

    log_info(f"Staging release bundle '{bundle_name}' into {bundle_dir}...")

    # 1. Stage partition images & optional AnyKernel3 zip
    staged_entries: List[Tuple[str, int]] = []  # (rel_posix_path, unix_mode)

    _stage_file_fast(system_img, bundle_dir / "system.img")
    staged_entries.append(("system.img", 0o644))

    _stage_file_fast(boot_img, bundle_dir / "boot.img")
    staged_entries.append(("boot.img", 0o644))

    _stage_file_fast(vbmeta_img, bundle_dir / "vbmeta.img")
    staged_entries.append(("vbmeta.img", 0o644))

    if ak3_src is not None:
        _stage_file_fast(ak3_src, bundle_dir / "kernel" / "AnyKernel3-frost-ksu.zip")
        staged_entries.append(("kernel/AnyKernel3-frost-ksu.zip", 0o644))
    else:
        log_warn(
            "AnyKernel3-frost-ksu.zip not found in out/kernel/ (skipping standalone AK3 zip in bundle)."
        )

    # 2. Stage flashing scripts & recovery manual with strict OS-appropriate line endings
    _write_crlf_script(flash_win_src, bundle_dir / "flash_windows.ps1")
    staged_entries.append(("flash_windows.ps1", 0o644))

    _write_lf_asset(flash_lin_src, bundle_dir / "flash_linux.sh", executable=True)
    staged_entries.append(("flash_linux.sh", 0o755))

    _write_lf_asset(unbrick_src, bundle_dir / "unbrick_restore_stock.md")
    staged_entries.append(("unbrick_restore_stock.md", 0o644))

    # 3. Compute hashes of payload artifacts for BUILD_INFO.json
    artifact_records: Dict[str, Dict[str, Any]] = {}
    for rel_path, mode in staged_entries:
        p = bundle_dir / rel_path
        artifact_records[rel_path] = {
            "size_bytes": p.stat().st_size,
            "sha256": sha256_file(p),
            "mode": f"0{mode:03o}",
        }

    vbmeta_hdr = parse_vbmeta_header((bundle_dir / "vbmeta.img").read_bytes())

    build_info: Dict[str, Any] = {
        "bundle_name": bundle_name,
        "version": resolved_version,
        "profile": profile,
        "built_at_utc": utc_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "forge_git_commit": _detect_git_revision(FORGE_ROOT),
        "target_hardware": {
            "device": frost_env.get("DEVICE_CODENAME", "frost"),
            "brand": frost_env.get("DEVICE_BRAND", "POCO"),
            "model": frost_env.get("DEVICE_MODEL", "POCO C40"),
            "soc": frost_env.get("SOC_PLATFORM", "jr510"),
            "gpu": frost_env.get("GPU_MODEL", "Mali-G52"),
            "ram_gb": int(frost_env.get("RAM_SIZE_GB", "4")),
            "storage_gb": int(frost_env.get("STORAGE_SIZE_GB", "64")),
            "battery_mah": int(frost_env.get("BATTERY_CAPACITY_MAH", "6000")),
        },
        "vendor_and_flashing_contract": {
            "required_stock_vendor": frost_env.get("STOCK_VENDOR_BASE", "V13.0.17.0.RGFRUXM"),
            "target_vndk_version": int(frost_env.get("TARGET_VNDK_VERSION", "30")),
            "boot_header_version": int(frost_env.get("BOOT_HEADER_VERSION", "3")),
            "boot_ramdisk_format": frost_env.get("BOOT_RAMDISK_FORMAT", "lz4_legacy"),
            "fastboot_boot_supported": bool(part_spec.get("fastboot_boot_supported", False)),
            "fastboot_sparse_chunk": frost_env.get("FASTBOOT_SPARSE_CHUNK", "4M"),
            "super_total_bytes": int(frost_env.get("FROST_SUPER_SIZE_BYTES", "9797894144")),
            "freed_logical_partitions": part_spec.get("super_partition", {}).get(
                "freed_logical_partitions_in_fastbootd", ["product", "system_ext"]
            ),
            "retained_stock_partitions": part_spec.get("super_partition", {}).get(
                "retained_stock_partitions", ["vendor"]
            ),
            "vbmeta_header": {
                "magic": vbmeta_hdr["magic"].decode("ascii"),
                "libavb_version": (
                    f"{vbmeta_hdr['required_libavb_version_major']}."
                    f"{vbmeta_hdr['required_libavb_version_minor']}"
                ),
                "flags": vbmeta_hdr["flags"],
                "release_string": vbmeta_hdr["release_string"],
            },
        },
        "kernel_contract": {
            "repo": frost_env.get("KERNEL_REPO", ""),
            "branch": frost_env.get("KERNEL_BRANCH", "frost-r-oss"),
            "commit": frost_env.get("KERNEL_COMMIT", ""),
            "linux_version": frost_env.get("KERNEL_VERSION", "5.4.242"),
            "stock_module_kabi": frost_env.get("STOCK_KERNEL_MODULE_KABI", "5.4.219"),
            "ksu_repo": frost_env.get("KSU_REPO", ""),
            "ksu_commit": frost_env.get("KSU_COMMIT", ""),
            "recommended_ksu_manager": frost_env.get("KSU_MANAGER_RECOMMENDED", "v3.4.2"),
            "clang_revision": frost_env.get("CLANG_REVISION", "clang-r416183b"),
        },
        "artifacts": artifact_records,
    }

    stage_reports = _collect_optional_stage_reports(out_dir)
    if stage_reports:
        build_info["stage_reports"] = stage_reports

    build_info_path = bundle_dir / "BUILD_INFO.json"
    write_text_lf(build_info_path, json.dumps(build_info, indent=2, sort_keys=True) + "\n")
    staged_entries.append(("BUILD_INFO.json", 0o644))

    # 4. Generate SHA256SUMS.txt covering every staged file (except SHA256SUMS.txt itself)
    sha_lines: List[str] = []
    for rel_path, _mode in staged_entries:
        digest = artifact_records[rel_path]["sha256"] if rel_path in artifact_records else sha256_file(bundle_dir / rel_path)
        sha_lines.append(f"{digest}  {rel_path}")
    sha_manifest_path = bundle_dir / "SHA256SUMS.txt"
    write_text_lf(sha_manifest_path, "\n".join(sha_lines) + "\n")
    staged_entries.append(("SHA256SUMS.txt", 0o644))

    # 5. Build versioned ZIP64 archive
    zip_path: Optional[Path] = None
    zip_sha256: Optional[str] = None
    if build_zip:
        zip_path = dist_dir / f"{bundle_name}.zip"
        if zip_path.exists():
            zip_path.unlink()
        zip_ts = (
            utc_now.year,
            utc_now.month,
            utc_now.day,
            utc_now.hour,
            utc_now.minute,
            utc_now.second,
        )
        log_info(f"Compressing release archive -> {zip_path} (ZIP64 enabled)...")
        with zipfile.ZipFile(zip_path, mode="w", allowZip64=True) as zf:
            for rel_path, mode in staged_entries:
                arcname = f"{bundle_name}/{rel_path}"
                _add_file_to_zip(
                    zf=zf,
                    src_path=bundle_dir / rel_path,
                    arcname=arcname,
                    unix_mode=mode,
                    timestamp=zip_ts,
                )
        zip_sha256 = sha256_file(zip_path)
        write_text_lf(
            dist_dir / f"{bundle_name}.zip.sha256",
            f"{zip_sha256}  {zip_path.name}\n",
        )
        log_info(
            f"Release archive ready: {zip_path} ({zip_path.stat().st_size} bytes, sha256={zip_sha256[:16]}...)"
        )

    return {
        "bundle_name": bundle_name,
        "bundle_dir": str(bundle_dir),
        "zip_path": str(zip_path) if zip_path else None,
        "zip_sha256": zip_sha256,
        "files": [rel for rel, _ in staged_entries],
        "build_info": build_info,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    frost_env = load_frost_env()
    default_out = FORGE_ROOT / frost_env.get("FORGE_OUT_DIR", "out")
    default_dist = FORGE_ROOT / frost_env.get("FORGE_DIST_DIR", "dist")
    default_profile = frost_env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max")

    parser = argparse.ArgumentParser(
        description="Assemble versioned POCO C40 (frost) ROM release bundle & flashable ZIP."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=default_out,
        help=f"Build output directory containing system.img & boot.img (default: {default_out})",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=default_dist,
        help=f"Destination directory for packaged release bundle & ZIP (default: {default_dist})",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=default_profile,
        help=f"Donor ROM profile name (default: {default_profile})",
    )
    parser.add_argument(
        "--version",
        type=str,
        default=None,
        help="Explicit release version tag (default: $FROST_FORGE_VERSION or v1.0.0-YYYYMMDD)",
    )
    parser.add_argument(
        "--no-zip",
        action="store_true",
        help="Stage bundle folder only without creating the outer .zip archive",
    )
    parser.add_argument(
        "--require-anykernel",
        action="store_true",
        help="Fail if out/kernel/AnyKernel3-frost-ksu.zip is missing",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    result = package_release(
        out_dir=args.out_dir,
        dist_dir=args.dist_dir,
        profile=args.profile,
        version_tag=args.version,
        build_zip=not args.no_zip,
        require_anykernel=args.require_anykernel,
    )
    log_info(
        f"Packaged {len(result['files'])} release items into {result['bundle_dir']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
