#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — 4GB RAM, Mali-G52, JR510 & Debloat Suite Installer

Applies POCO C40 (frost / JLQ JR510, 4GB LPDDR4x, 64GB eMMC 5.1) performance
tuning to a flattened Oplus Android 12 System-as-Root staging directory:
  1. Safely removes Oplus/HeyTap/QTI/MTK/China bloatware via oplus_debloat_list.txt
     while enforcing strict staging-dir containment and core UI keep-list guards.
  2. Merges PSI LMKD, Mali-G52 SurfaceFlinger/HWUI, and Cortex-A55 ART/Dalvik
     properties into system/build.prop, system/product/etc/build.prop, and
     my_product/build.prop (purging conflicting blur & heavy-RAM donor keys).
  3. Installs zram_4gb.sh, jr510_sched_io.sh, and init.frost.perf.rc with strict
     LF line endings and registers exact uid/gid/mode/SELinux contexts into
     tuning_fs_meta.json via FsMetadataRegistry.
  4. Emits tuning_summary.json with reclaimed bytes, prop counts, and SHA-256s.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.python_common import (  # noqa: E402
    FsMetadataRegistry,
    apply_prop_overrides,
    load_frost_env,
    log_info,
    log_warn,
    parse_prop_lines,
    sha256_file,
    write_text_lf,
)

TUNING_ROOT = Path(__file__).resolve().parent

PROP_SOURCE_RELPATHS: Tuple[str, ...] = (
    "ram_4gb/lmkd_4gb.prop",
    "gpu_mali_g52/hwui_sf_mali.prop",
    "dalvik/art_4gb_cortex_a55.prop",
)

PRIMARY_BUILD_PROPS: Tuple[str, ...] = (
    "system/build.prop",
    "system/product/etc/build.prop",
    "my_product/build.prop",
)

OPTIONAL_BUILD_PROPS: Tuple[str, ...] = (
    "my_product/etc/build.prop",
    "system/system_ext/etc/build.prop",
)

# Conflicting Oplus/QTI 8GB-12GB donor & heavy Gaussian/Kawase blur properties
# that must be stripped from donor build.prop files so frost 4GB tuning wins.
CONFLICTING_OPLUS_PROP_KEYS: Tuple[str, ...] = (
    # Oplus compositor / Launcher / SystemUI multi-pass blur switches
    "ro.oplus.display.blur.support",
    "ro.oplus.blur.enable",
    "ro.oplus.image.systemui_blur.enable",
    "persist.sys.oplus.blur_enable",
    "ro.Launcher.blur.enable",
    "persist.sys.Launcher.blur",
    "debug.sf.enable_blurs",
    "ro.sf.blurs_are_expensive",
    # Oplus eMMC file-backed swap (nandswap) & 8GB/12GB Athena/QTI memory overrides
    "ro.oplus.nandswap.enable",
    "persist.sys.oplus.nandswap",
    "persist.sys.oplus.nandswap.size",
    "ro.config.oplus.nandswap",
    "ro.lmk.kill_heaviest_task_dup",
    "ro.lmk.debug",
    "ro.vendor.qti.sys.fw.bg_apps_limit",
    "ro.vendor.qti.sys.fw.bservice_enable",
    "ro.vendor.qti.sys.fw.bservice_limit",
    "ro.vendor.qti.sys.fw.bservice_age",
    "ro.vendor.qti.am.reschedule_service",
    # Conflicting preopt/filter overrides and Android Go low-ram cripple flag
    "dalvik.vm.dex2oat-filter",
    "dalvik.vm.image-dex2oat-filter",
    "ro.sys.fw.dex2oat_thread_count",
    "ro.config.low_ram",
)

# Top-level partition directories inside staging-dir that may never be deleted
PROTECTED_ROOT_RELPATHS: Set[str] = {
    "",
    ".",
    "system",
    "system/app",
    "system/priv-app",
    "system/bin",
    "system/etc",
    "system/framework",
    "system/product",
    "system/product/app",
    "system/product/priv-app",
    "system/product/overlay",
    "system/system_ext",
    "system/system_ext/app",
    "system/system_ext/priv-app",
    "my_product",
    "my_product/app",
    "my_product/priv-app",
    "my_stock",
    "my_stock/app",
    "my_stock/priv-app",
    "my_heytap",
    "my_heytap/app",
    "my_heytap/priv-app",
    "my_bigball",
    "my_region",
    "my_manifest",
    "my_carrier",
    "my_company",
    "my_engineering",
}

# Explicit keep-list package/folder tokens that must never be removed by debloat
PROTECTED_APP_TOKENS: Tuple[str, ...] = (
    "launcher",
    "systemui",
    "smartsidebar",
    "gamespace",
    "cosas",
    "hyperboost",
    "themestore",
    "thememanager",
    "flexiblewindow",
    "omoji",
    "wallpaper",
    "screenshot",
    "longshot",
    "filemanager",
    "calculator",
    "alarmclock",
    "deskclock",
)

RUNTIME_INSTALL_MAP: Tuple[Tuple[str, str, int, int, str], ...] = (
    # (source_rel_to_tuning, dest_rel_to_staging, gid, mode, selinux_context)
    ("ram_4gb/zram_4gb.sh", "system/bin/zram_4gb.sh", 2000, 0o755, "u:object_r:system_file:s0"),
    ("cpu_jr510/jr510_sched_io.sh", "system/bin/jr510_sched_io.sh", 2000, 0o755, "u:object_r:system_file:s0"),
    ("cpu_jr510/init.frost.perf.rc", "system/etc/init/init.frost.perf.rc", 0, 0o644, "u:object_r:system_file:s0"),
)


@dataclass
class DebloatResult:
    patterns_loaded: int = 0
    removed_paths: List[str] = field(default_factory=list)
    skipped_protected: List[str] = field(default_factory=list)
    rejected_unsafe_patterns: List[str] = field(default_factory=list)
    reclaimed_bytes: int = 0


def _is_within_root(root_resolved: Path, target_resolved: Path) -> bool:
    if target_resolved == root_resolved:
        return False
    try:
        target_resolved.relative_to(root_resolved)
        return True
    except ValueError:
        return False


def is_safe_staging_target(staging_root: Path, candidate: Path) -> bool:
    """
    Verifies that `candidate` resides strictly underneath `staging_root` and that
    no intermediate parent directory escapes `staging_root` via a symlink.
    """
    root_resolved = staging_root.resolve()
    try:
        rel_parts = candidate.relative_to(staging_root).parts
    except ValueError:
        try:
            rel_parts = candidate.resolve().relative_to(root_resolved).parts
        except ValueError:
            return False

    if not rel_parts or ".." in rel_parts:
        return False

    # Walk intermediate parent directories to prevent symlink directory traversal
    cursor = staging_root
    for part in rel_parts[:-1]:
        cursor = cursor / part
        if cursor.is_symlink():
            return False
        cursor_resolved = cursor.resolve()
        if cursor_resolved != root_resolved and not _is_within_root(root_resolved, cursor_resolved):
            return False

    parent_resolved = candidate.parent.resolve()
    if parent_resolved != root_resolved and not _is_within_root(root_resolved, parent_resolved):
        return False

    if not candidate.is_symlink():
        cand_resolved = candidate.resolve()
        if not _is_within_root(root_resolved, cand_resolved):
            return False

    return True


def _validate_relative_pattern(raw_pattern: str) -> Optional[str]:
    norm = raw_pattern.strip().replace("\\", "/")
    if not norm:
        return None
    if norm.startswith("/") or norm.startswith("~") or ":" in norm.split("/")[0]:
        return None
    posix_parts = PurePosixPath(norm).parts
    if not posix_parts or any(p in ("..", "") for p in posix_parts):
        return None
    return "/".join(posix_parts)


def is_protected_debloat_target(rel_posix: str) -> bool:
    clean = rel_posix.strip("/")
    if clean in PROTECTED_ROOT_RELPATHS:
        return True
    leaf_lower = PurePosixPath(clean).name.lower()
    if leaf_lower == "clock" or leaf_lower.startswith("oplusclock") or leaf_lower.startswith("colorclock"):
        return True
    return any(tok in leaf_lower for tok in PROTECTED_APP_TOKENS)


def _measure_tree_bytes(target: Path) -> int:
    if target.is_symlink():
        return 0
    if target.is_file():
        try:
            return target.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(target, followlinks=False):
        root_path = Path(root)
        for fname in files:
            fpath = root_path / fname
            if not fpath.is_symlink():
                try:
                    total += fpath.stat().st_size
                except OSError:
                    pass
    return total


def _handle_rm_readonly(func: Any, path: str, _exc_info: Any) -> None:
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    func(path)


def load_debloat_patterns(list_path: Optional[Path] = None) -> List[str]:
    target = list_path or (TUNING_ROOT / "debloat" / "oplus_debloat_list.txt")
    if not target.is_file():
        raise FileNotFoundError(f"Debloat manifest not found: {target}")
    patterns: List[str] = []
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line)
    return patterns


def execute_debloat(
    staging_dir: Path,
    patterns: Iterable[str],
    dry_run: bool = False,
) -> DebloatResult:
    result = DebloatResult()
    staging_root = staging_dir.resolve()
    matched_candidates: Dict[str, Path] = {}

    for raw_pat in patterns:
        result.patterns_loaded += 1
        safe_pat = _validate_relative_pattern(raw_pat)
        if safe_pat is None:
            log_warn(f"Rejected unsafe debloat pattern outside staging-dir: {raw_pat!r}")
            result.rejected_unsafe_patterns.append(raw_pat)
            continue

        has_glob = any(ch in safe_pat for ch in ("*", "?", "["))
        if has_glob:
            candidates = list(staging_dir.glob(safe_pat))
        else:
            direct = staging_dir / safe_pat
            candidates = [direct] if (direct.exists() or direct.is_symlink()) else []

        for cand in candidates:
            if not is_safe_staging_target(staging_dir, cand):
                log_warn(f"Blocked path escape candidate during debloat: {cand}")
                result.rejected_unsafe_patterns.append(raw_pat)
                continue
            rel_posix = cand.relative_to(staging_dir).as_posix()
            if is_protected_debloat_target(rel_posix):
                if rel_posix not in result.skipped_protected:
                    result.skipped_protected.append(rel_posix)
                continue
            matched_candidates[rel_posix] = cand

    # Sort shallowest paths first so parent app dirs remove cleanly in one pass
    for rel_posix in sorted(matched_candidates.keys(), key=lambda p: (p.count("/"), p)):
        cand = matched_candidates[rel_posix]
        if not cand.exists() and not cand.is_symlink():
            continue
        # Double-check containment against resolved root right before deletion
        if not is_safe_staging_target(staging_dir, cand):
            log_warn(f"Skipped unsafe candidate right before unlink: {cand}")
            continue

        size_bytes = _measure_tree_bytes(cand)
        if not dry_run:
            if cand.is_symlink() or cand.is_file():
                cand.unlink()
            elif cand.is_dir():
                shutil.rmtree(cand, onerror=_handle_rm_readonly)
            else:
                continue

            # Ensure staging_root itself is still intact
            if not staging_root.is_dir():
                raise RuntimeError("Staging directory integrity check failed")

        result.removed_paths.append(rel_posix)
        result.reclaimed_bytes += size_bytes

    return result


def load_merged_tuning_props(tuning_dir: Optional[Path] = None) -> Dict[str, str]:
    base = tuning_dir or TUNING_ROOT
    merged: Dict[str, str] = {}
    for rel in PROP_SOURCE_RELPATHS:
        prop_path = base / rel
        if not prop_path.is_file():
            raise FileNotFoundError(f"Missing required tuning prop file: {prop_path}")
        parsed = parse_prop_lines(prop_path.read_text(encoding="utf-8").splitlines())
        merged.update(parsed)
    return merged


def merge_tuning_props(
    staging_dir: Path,
    overrides: Dict[str, str],
    registry: FsMetadataRegistry,
    dry_run: bool = False,
) -> Dict[str, int]:
    prop_changes: Dict[str, int] = {}

    target_relpaths: List[str] = list(PRIMARY_BUILD_PROPS)
    for opt_rel in OPTIONAL_BUILD_PROPS:
        if (staging_dir / opt_rel).is_file():
            target_relpaths.append(opt_rel)

    for rel_prop in target_relpaths:
        prop_file = staging_dir / rel_prop
        if not dry_run:
            changes = apply_prop_overrides(
                prop_file=prop_file,
                overrides=overrides,
                delete_keys=CONFLICTING_OPLUS_PROP_KEYS,
                banner="FROST-FORGE 4GB/JR510/MALI-G52 PERFORMANCE TUNING",
            )
            if os.name != "nt":
                os.chmod(prop_file, 0o644)
        else:
            changes = len(overrides)

        registry.register(
            rel_path=rel_prop,
            uid=0,
            gid=0,
            mode=0o644,
            selinux_context="u:object_r:system_file:s0",
        )
        prop_changes[rel_prop] = changes

    return prop_changes


def install_runtime_scripts(
    staging_dir: Path,
    registry: FsMetadataRegistry,
    tuning_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, str]:
    base = tuning_dir or TUNING_ROOT
    installed_hashes: Dict[str, str] = {}

    for src_rel, dst_rel, gid, mode, secontext in RUNTIME_INSTALL_MAP:
        src_path = base / src_rel
        if not src_path.is_file():
            raise FileNotFoundError(f"Missing required tuning runtime asset: {src_path}")

        content = src_path.read_text(encoding="utf-8")
        dst_path = staging_dir / dst_rel

        if not dry_run:
            write_text_lf(dst_path, content)
            if os.name != "nt":
                os.chmod(dst_path, mode)
            installed_hashes[dst_rel] = sha256_file(dst_path)
        else:
            installed_hashes[dst_rel] = sha256_file(src_path)

        if mode == 0o755:
            registry.register_executable(rel_path=dst_rel, selinux_context=secontext, gid=gid)
        else:
            registry.register(rel_path=dst_rel, uid=0, gid=gid, mode=mode, selinux_context=secontext)

    return installed_hashes


def apply_tuning(
    staging_dir: Path,
    profile: str = "4gb",
    debloat_list_path: Optional[Path] = None,
    meta_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    staging_dir = Path(staging_dir).resolve()
    if not dry_run:
        staging_dir.mkdir(parents=True, exist_ok=True)

    frost_env = load_frost_env()
    target_meta_dir = Path(meta_dir).resolve() if meta_dir else (staging_dir.parent / "meta")

    log_info(f"Applying POCO C40 (frost) 4GB/JR510/Mali-G52 tuning suite (profile={profile}) -> {staging_dir}")

    # 1. Precision Oplus/HeyTap/Vendor Debloat
    patterns = load_debloat_patterns(debloat_list_path)
    debloat_res = execute_debloat(staging_dir, patterns, dry_run=dry_run)
    reclaimed_mb = round(debloat_res.reclaimed_bytes / (1024 * 1024), 2)
    log_info(
        f"Debloat complete: removed {len(debloat_res.removed_paths)} target(s), "
        f"reclaimed {reclaimed_mb:.2f} MiB ({debloat_res.reclaimed_bytes} bytes)"
    )

    # 2. Merge RAM/LMKD, GPU/SurfaceFlinger, and Cortex-A55 ART props
    registry = FsMetadataRegistry()
    merged_props = load_merged_tuning_props()
    prop_changes = merge_tuning_props(staging_dir, merged_props, registry, dry_run=dry_run)
    log_info(
        f"Merged {len(merged_props)} tuning properties across {len(prop_changes)} build.prop target(s)"
    )

    # 3. Install ZRAM, JR510 Scheduler/eMMC, and Android Init RC scripts
    installed_scripts = install_runtime_scripts(staging_dir, registry, dry_run=dry_run)
    log_info(f"Installed runtime scripts & init triggers: {', '.join(sorted(installed_scripts.keys()))}")

    # 4. Persist FsMetadataRegistry (tuning_fs_meta.json) & tuning_summary.json
    fs_meta_path = target_meta_dir / "tuning_fs_meta.json"
    summary_path = target_meta_dir / "tuning_summary.json"

    summary: Dict[str, Any] = {
        "stage": "tuning",
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "soc": frost_env.get("SOC_PLATFORM", "jr510"),
        "profile": profile,
        "ram_gb": int(frost_env.get("RAM_SIZE_GB", "4")),
        "zram_size_bytes": int(frost_env.get("ZRAM_SIZE_BYTES", "2684354560")),
        "zram_algo": frost_env.get("ZRAM_ALGO", "lz4"),
        "staging_dir": str(staging_dir),
        "debloat": {
            "patterns_loaded": debloat_res.patterns_loaded,
            "removed_count": len(debloat_res.removed_paths),
            "removed_paths": debloat_res.removed_paths,
            "skipped_protected": debloat_res.skipped_protected,
            "rejected_unsafe_patterns": debloat_res.rejected_unsafe_patterns,
            "reclaimed_bytes": debloat_res.reclaimed_bytes,
        },
        "properties": {
            "override_key_count": len(merged_props),
            "deleted_conflict_keys": list(CONFLICTING_OPLUS_PROP_KEYS),
            "updated_files": prop_changes,
        },
        "installed_runtime_files": installed_scripts,
        "fs_meta_path": str(fs_meta_path),
        "summary_path": str(summary_path),
    }

    if not dry_run:
        registry.save_json(target_meta_dir, "tuning_fs_meta.json")
        summary_json = json.dumps(summary, indent=2, sort_keys=True) + "\n"
        write_text_lf(summary_path, summary_json)

        # Also mirror tuning_summary.json next to staging_dir when staging_dir lives
        # inside a dedicated workspace folder (e.g., work/staging_system -> work/tuning_summary.json)
        sys_tmp_root = Path(tempfile.gettempdir()).resolve()
        if staging_dir.parent != sys_tmp_root:
            write_text_lf(staging_dir.parent / "tuning_summary.json", summary_json)

    log_info(f"Saved filesystem metadata -> {fs_meta_path}")
    log_info(f"Saved tuning summary      -> {summary_path}")
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Apply POCO C40 (frost) 4GB RAM, Mali-G52, JR510 & Debloat tuning suite."
    )
    parser.add_argument(
        "--staging-dir",
        required=True,
        type=Path,
        help="Path to flattened Android rootfs staging directory (e.g. work/staging_system).",
    )
    parser.add_argument(
        "--profile",
        default="4gb",
        help="Tuning profile identifier (default: 4gb).",
    )
    parser.add_argument(
        "--debloat-list",
        type=Path,
        default=None,
        help="Optional path to custom debloat manifest (defaults to tuning/debloat/oplus_debloat_list.txt).",
    )
    parser.add_argument(
        "--meta-dir",
        type=Path,
        default=None,
        help="Optional directory for tuning_fs_meta.json and tuning_summary.json (defaults to <staging-dir>/../meta).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute debloat and property merges without mutating staging-dir.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    apply_tuning(
        staging_dir=args.staging_dir,
        profile=args.profile,
        debloat_list_path=args.debloat_list,
        meta_dir=args.meta_dir,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
