#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Hardware-Level Gaming & Touch Boost Engine Injector

Installs the POCO C40 (`frost`: JLQ JR510 4+4 Cortex-A55, ARM Mali-G52 MC1 GPU,
Novatek `nt36xxx` touchscreen) gaming & touch boost suite (`frost-gamed`) into
the flattened Android 12 System-as-Root staging tree:
  1. Validates and installs `profiles/game_packages.txt` ->
     `/system/etc/frost_gamed/game_packages.txt`.
  2. Installs `daemon/frost-gamed.sh` -> `/system/bin/frost-gamed.sh` (0755)
     and `daemon/init.frost.gamed.rc` -> `/system/etc/init/init.frost.gamed.rc` (0644).
  3. Installs `profiles/gaming_frost.prop` -> `/system/etc/frost_gamed/gaming_frost.prop`
     and merges Android 12 GameManager, Mali-G52 frame pacing, low-latency AAudio,
     and Novatek touch sampling properties into staging `build.prop` files.
  4. Persists SELinux & fs_config entries to `gaming_fs_meta.json` via
     `FsMetadataRegistry` and writes `gaming_report.json`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.python_common import (  # noqa: E402
    FsMetadataRegistry,
    apply_prop_overrides,
    load_frost_env,
    log_info,
    parse_prop_lines,
    sha256_file,
    write_text_lf,
)

GAMING_ROOT = Path(__file__).resolve().parent

PRIMARY_BUILD_PROPS: Tuple[str, ...] = (
    "system/build.prop",
    "system/product/etc/build.prop",
    "my_product/build.prop",
)

OPTIONAL_BUILD_PROPS: Tuple[str, ...] = (
    "my_product/etc/build.prop",
    "system/system_ext/etc/build.prop",
)

CONFLICTING_GAMING_PROP_KEYS: Tuple[str, ...] = (
    "persist.sys.oplus.game.thermal_limit",
    "ro.oplus.game.fps_limit",
    "persist.vendor.powerhal.game_throttling",
)

RUNTIME_ASSET_MAP: Tuple[Tuple[str, str, int, int, str], ...] = (
    # (src_rel_to_gaming_engine, dst_rel_to_staging, gid, mode, selinux_context)
    (
        "daemon/frost-gamed.sh",
        "system/bin/frost-gamed.sh",
        2000,
        0o755,
        "u:object_r:system_file:s0",
    ),
    (
        "daemon/init.frost.gamed.rc",
        "system/etc/init/init.frost.gamed.rc",
        0,
        0o644,
        "u:object_r:system_file:s0",
    ),
    (
        "profiles/game_packages.txt",
        "system/etc/frost_gamed/game_packages.txt",
        0,
        0o644,
        "u:object_r:system_file:s0",
    ),
    (
        "profiles/gaming_frost.prop",
        "system/etc/frost_gamed/gaming_frost.prop",
        0,
        0o644,
        "u:object_r:system_file:s0",
    ),
)

VALID_BOOST_TIERS = frozenset({"heavy", "competitive", "medium", "light"})
PKG_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")

REQUIRED_CORE_GAMES: Tuple[str, ...] = (
    "com.tencent.ig",
    "com.pubg.imobile",
    "com.axlebolt.standoff2",
    "com.supercell.brawlstars",
    "com.mobile.legends",
    "com.activision.callofduty.shooter",
    "com.dts.freefireth",
    "com.dts.freefiremax",
    "com.miHoYo.GenshinImpact",
    "com.roblox.client",
    "net.wargaming.wot.blitz",
    "com.Valve.CounterStrike",
    "com.carxtech.sr",
)


@dataclass(frozen=True)
class GamePackageEntry:
    package: str
    downscale: float
    downscale_str: str
    target_fps: int
    tier: str


def load_and_validate_game_packages(
    packages_file: Optional[Path] = None,
) -> List[GamePackageEntry]:
    target = packages_file or (GAMING_ROOT / "profiles" / "game_packages.txt")
    if not target.is_file():
        raise FileNotFoundError(f"Missing game package list: {target}")

    entries: List[GamePackageEntry] = []
    seen: Dict[str, int] = {}

    for line_no, raw_line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # Strip inline comment if present
        clean_line = stripped.split("#", 1)[0].strip()
        parts = [p.strip() for p in clean_line.split("|")]
        if len(parts) != 4:
            raise ValueError(
                f"{target}:{line_no}: expected 4 pipe-separated fields "
                f"'<package>|<downscale>|<fps>|<tier>', got {raw_line!r}"
            )

        pkg, scale_raw, fps_raw, tier = parts
        if not PKG_NAME_RE.match(pkg):
            raise ValueError(f"{target}:{line_no}: invalid Android package name {pkg!r}")
        if pkg in seen:
            raise ValueError(
                f"{target}:{line_no}: duplicate package {pkg!r} (first seen at line {seen[pkg]})"
            )

        try:
            scale_val = float(scale_raw)
        except ValueError as exc:
            raise ValueError(f"{target}:{line_no}: invalid downscale float {scale_raw!r}") from exc
        if not (0.50 <= scale_val <= 1.00):
            raise ValueError(
                f"{target}:{line_no}: downscale {scale_val} outside valid [0.50, 1.00] range"
            )

        try:
            fps_val = int(fps_raw)
        except ValueError as exc:
            raise ValueError(f"{target}:{line_no}: invalid integer target_fps {fps_raw!r}") from exc
        if fps_val not in (30, 45, 60, 90, 120):
            raise ValueError(f"{target}:{line_no}: unsupported target_fps {fps_val}")

        if tier not in VALID_BOOST_TIERS:
            raise ValueError(
                f"{target}:{line_no}: invalid boost tier {tier!r} (expected one of {sorted(VALID_BOOST_TIERS)})"
            )

        seen[pkg] = line_no
        entries.append(
            GamePackageEntry(
                package=pkg,
                downscale=scale_val,
                downscale_str=scale_raw,
                target_fps=fps_val,
                tier=tier,
            )
        )

    missing_core = [req for req in REQUIRED_CORE_GAMES if req not in seen]
    if missing_core:
        raise ValueError(
            f"{target}: missing required core game packages: {', '.join(missing_core)}"
        )

    return entries


def resolve_runtime_profile_default(profile: str) -> str:
    norm = profile.strip().lower()
    if norm in ("gaming", "hyper"):
        return "gaming"
    if norm == "fly":
        return "fly"
    if norm == "eco":
        return "eco"
    return "balanced"


def load_gaming_props(
    profile: str,
    prop_path: Optional[Path] = None,
) -> Dict[str, str]:
    target = prop_path or (GAMING_ROOT / "profiles" / "gaming_frost.prop")
    if not target.is_file():
        raise FileNotFoundError(f"Missing gaming property profile: {target}")

    props = parse_prop_lines(target.read_text(encoding="utf-8").splitlines())
    props["persist.frost.profile"] = resolve_runtime_profile_default(profile)
    return props


def merge_gaming_props(
    staging_dir: Path,
    overrides: Dict[str, str],
    registry: FsMetadataRegistry,
    dry_run: bool = False,
) -> Dict[str, int]:
    updated: Dict[str, int] = {}
    targets: List[str] = list(PRIMARY_BUILD_PROPS)
    for opt_rel in OPTIONAL_BUILD_PROPS:
        if (staging_dir / opt_rel).is_file():
            targets.append(opt_rel)

    for rel_prop in targets:
        prop_file = staging_dir / rel_prop
        if not dry_run:
            changes = apply_prop_overrides(
                prop_file=prop_file,
                overrides=overrides,
                delete_keys=CONFLICTING_GAMING_PROP_KEYS,
                banner="FROST-FORGE GAMING & NOVATEK TOUCH BOOST ENGINE",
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
        updated[rel_prop] = changes

    return updated


def install_gaming_assets(
    staging_dir: Path,
    registry: FsMetadataRegistry,
    gaming_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, str]:
    base = gaming_dir or GAMING_ROOT
    installed_hashes: Dict[str, str] = {}

    # Ensure /system/etc/frost_gamed directory is created & registered for rootfs repackers
    conf_dir_rel = "system/etc/frost_gamed"
    if not dry_run:
        conf_dir = staging_dir / conf_dir_rel
        conf_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(conf_dir, 0o755)
    registry.register(
        rel_path=conf_dir_rel,
        uid=0,
        gid=0,
        mode=0o755,
        selinux_context="u:object_r:system_file:s0",
    )

    for src_rel, dst_rel, gid, mode, secontext in RUNTIME_ASSET_MAP:
        src_path = base / src_rel
        if not src_path.is_file():
            raise FileNotFoundError(f"Missing required gaming engine asset: {src_path}")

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
            registry.register(
                rel_path=dst_rel,
                uid=0,
                gid=gid,
                mode=mode,
                selinux_context=secontext,
            )

    return installed_hashes


def inject_gaming_engine(
    staging_dir: Path,
    profile: str = "realmeui3_max",
    meta_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    staging_dir = Path(staging_dir).resolve()
    if not dry_run:
        staging_dir.mkdir(parents=True, exist_ok=True)

    frost_env = load_frost_env()
    target_meta_dir = Path(meta_dir).resolve() if meta_dir else (staging_dir.parent / "meta")
    runtime_profile = resolve_runtime_profile_default(profile)

    log_info(
        f"Injecting POCO C40 (frost) Hardware Gaming & Touch Boost Engine "
        f"(profile={profile}, runtime_default={runtime_profile}) -> {staging_dir}"
    )

    # 1. Validate game_packages.txt schema and core game coverage
    game_entries = load_and_validate_game_packages()
    tier_counts: Dict[str, int] = {}
    downscaled_count = 0
    for entry in game_entries:
        tier_counts[entry.tier] = tier_counts.get(entry.tier, 0) + 1
        if entry.downscale < 1.0:
            downscaled_count += 1

    log_info(
        f"Validated {len(game_entries)} curated games "
        f"({downscaled_count} with Mali-G52 render downscale hints)"
    )

    # 2. Install frost-gamed.sh, init.frost.gamed.rc, game_packages.txt, and gaming_frost.prop
    registry = FsMetadataRegistry()
    installed_files = install_gaming_assets(staging_dir, registry, dry_run=dry_run)
    log_info(f"Installed gaming runtime assets: {', '.join(sorted(installed_files.keys()))}")

    # 3. Merge gaming & touch sampling properties into build.prop targets
    gaming_props = load_gaming_props(profile=profile)
    prop_updates = merge_gaming_props(staging_dir, gaming_props, registry, dry_run=dry_run)
    log_info(
        f"Merged {len(gaming_props)} GameManager & Novatek touch properties "
        f"across {len(prop_updates)} build.prop file(s)"
    )

    # 4. Save gaming_fs_meta.json and gaming_report.json
    fs_meta_path = target_meta_dir / "gaming_fs_meta.json"
    report_path = target_meta_dir / "gaming_report.json"

    report: Dict[str, Any] = {
        "stage": "gaming_engine",
        "daemon": "frost-gamed",
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "soc": frost_env.get("SOC_PLATFORM", "jr510"),
        "gpu": frost_env.get("GPU_MODEL", "Mali-G52"),
        "touch_controller": "nt36xxx",
        "touch_irq_pinned_cpu": int(gaming_props.get("persist.frost.gamed.touch_irq_cpu", "7")),
        "gpu_irq_pinned_cpu": int(gaming_props.get("persist.frost.gamed.gpu_irq_cpu", "6")),
        "donor_profile": profile,
        "default_runtime_profile": runtime_profile,
        "staging_dir": str(staging_dir),
        "game_catalog": {
            "total_packages": len(game_entries),
            "downscale_enabled_packages": downscaled_count,
            "tier_breakdown": tier_counts,
            "packages": [asdict(e) for e in game_entries],
        },
        "properties": {
            "override_key_count": len(gaming_props),
            "updated_files": prop_updates,
        },
        "installed_files": installed_files,
        "fs_meta_path": str(fs_meta_path),
        "report_path": str(report_path),
    }

    if not dry_run:
        registry.save_json(target_meta_dir, "gaming_fs_meta.json")
        report_json = json.dumps(report, indent=2, sort_keys=True) + "\n"
        write_text_lf(report_path, report_json)

        sys_tmp_root = Path(tempfile.gettempdir()).resolve()
        if staging_dir.parent != sys_tmp_root:
            write_text_lf(staging_dir.parent / "gaming_report.json", report_json)

    log_info(f"Saved filesystem metadata -> {fs_meta_path}")
    log_info(f"Saved gaming report       -> {report_path}")
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Install POCO C40 (frost) Hardware-Level Gaming & Novatek Touch Boost "
            "Engine (frost-gamed) into a staging rootfs."
        )
    )
    parser.add_argument(
        "--staging-dir",
        required=True,
        type=Path,
        help="Path to flattened Android rootfs staging directory (e.g. work/staging_system).",
    )
    parser.add_argument(
        "--profile",
        default="realmeui3_max",
        help="Build or runtime profile (realmeui3_max | oxygenos12_clean | coloros12_full | balanced | fly | gaming).",
    )
    parser.add_argument(
        "--meta-dir",
        type=Path,
        default=None,
        help="Optional output directory for gaming_fs_meta.json & gaming_report.json (defaults to <staging-dir>/../meta).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate catalog & compute metadata without mutating staging-dir.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    inject_gaming_engine(
        staging_dir=args.staging_dir,
        profile=args.profile,
        meta_dir=args.meta_dir,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
