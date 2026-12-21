#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — 6000mAh Battery, 18W Fast-Charge, Thermal & Deep Doze Injector

Installs the POCO C40 (frost / JLQ JR510) power & thermal management suite into a
flattened Android 12 (RealmeUI 3.0 / OxygenOS 12.1 / ColorOS 12.1) System-as-Root
staging directory:
  1. Installs `frost-thermal-charger.sh` (`/system/bin/frost-thermal-charger.sh`)
     driving `sgm4154x_charger` / `sd7601` + `sh366101_fg` (6000 mAh) across
     battery + JLQ `tsens` thermal tiers (up to 18W `3000000` uA / `2000000` uA
     input <39C screen-off) with 80% health limit (`persist.frost.charge.limit80`).
  2. Installs `frost_deep_doze.sh` (`/system/bin/frost_deep_doze.sh`) configuring
     `device_idle_constants` and `app_standby_enabled=1` for ~0.5% overnight standby
     drain while keeping push notifications instant.
  3. Installs `init.frost.power.rc` (`/system/etc/init/init.frost.power.rc`).
  4. Merges `power_frost.prop` into `system/build.prop`, `system/product/etc/build.prop`,
     and `my_product/build.prop` while purging conflicting donor VOOC/Horae/battery keys.
  5. Registers SELinux contexts & permissions via `FsMetadataRegistry`
     (`power_thermal_fs_meta.json`) and writes `power_thermal_report.json`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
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

POWER_THERMAL_ROOT = Path(__file__).resolve().parent

PROP_SOURCE_RELPATH = "thermal/power_frost.prop"

PRIMARY_BUILD_PROPS: Tuple[str, ...] = (
    "system/build.prop",
    "system/product/etc/build.prop",
    "my_product/build.prop",
)

OPTIONAL_BUILD_PROPS: Tuple[str, ...] = (
    "my_product/etc/build.prop",
    "system/system_ext/etc/build.prop",
)

# Donor Oplus VOOC/SuperVOOC/Horae & wrong-capacity battery keys (e.g. 4500/5000 mAh)
# that must be stripped from donor build.prop files so frost's 6000mAh sh366101 +
# sgm4154x/sd7601 configuration wins cleanly.
CONFLICTING_DONOR_POWER_PROP_KEYS: Tuple[str, ...] = (
    "ro.oplus.battery.capacity.mah",
    "ro.oplus.chg.vooc_version",
    "ro.oplus.chg.svooc_version",
    "ro.oplus.chg.warp_support",
    "persist.sys.oplus.vooc_enable",
    "persist.vendor.oplus.horae.enable",
    "ro.vendor.qti.chg.fastchg",
)

# (src_rel_to_power_thermal, dst_rel_to_staging, gid, mode, selinux_context)
RUNTIME_INSTALL_MAP: Tuple[Tuple[str, str, int, int, str], ...] = (
    (
        "charger/frost-thermal-charger.sh",
        "system/bin/frost-thermal-charger.sh",
        2000,
        0o755,
        "u:object_r:system_file:s0",
    ),
    (
        "doze/frost_deep_doze.sh",
        "system/bin/frost_deep_doze.sh",
        2000,
        0o755,
        "u:object_r:system_file:s0",
    ),
    (
        "charger/init.frost.power.rc",
        "system/etc/init/init.frost.power.rc",
        0,
        0o644,
        "u:object_r:system_file:s0",
    ),
    (
        "thermal/power_frost.prop",
        "system/etc/frost_power/power_frost.prop",
        0,
        0o644,
        "u:object_r:system_file:s0",
    ),
)

REQUIRED_DOZE_KEYS: Dict[str, str] = {
    "inactive_to": "180000",
    "sensing_to": "0",
    "locating_to": "0",
    "motion_inactive_to": "60000",
    "idle_after_inactive_to": "60000",
}

REQUIRED_PROP_KEYS: Dict[str, str] = {
    "ro.charger.enable_suspend": "1",
    "persist.vendor.cp.taper_term_mv": "4400",
    "ro.frost.battery.capacity": "6000",
}

THERMAL_LADDER_SPEC: List[Dict[str, Any]] = [
    {
        "tier": "fast18w_3000ma",
        "condition": "< 39C (screen off)",
        "temp_range_c": "< 39",
        "screen_off_required": True,
        "constant_charge_current_max_ua": 3000000,
        "usb_current_max_ua": 2000000,
    },
    {
        "tier": "balanced_2000ma",
        "condition": "39C - 42C (or < 39C screen on)",
        "temp_range_c": "39 - 42",
        "screen_off_required": False,
        "constant_charge_current_max_ua": 2000000,
        "usb_current_max_ua": 2000000,
    },
    {
        "tier": "cooldown_1200ma",
        "condition": "43C - 45C",
        "temp_range_c": "43 - 45",
        "screen_off_required": False,
        "constant_charge_current_max_ua": 1200000,
        "usb_current_max_ua": 1200000,
    },
    {
        "tier": "thermal_safety_500ma",
        "condition": ">= 46C",
        "temp_range_c": ">= 46",
        "screen_off_required": False,
        "constant_charge_current_max_ua": 500000,
        "usb_current_max_ua": 500000,
    },
]


def extract_doze_constants(doze_script_text: str) -> Dict[str, str]:
    match = re.search(r'FROST_DEVICE_IDLE_CONSTANTS="([^"]+)"', doze_script_text)
    if not match:
        raise ValueError("frost_deep_doze.sh is missing FROST_DEVICE_IDLE_CONSTANTS assignment")
    parsed: Dict[str, str] = {}
    for item in match.group(1).split(","):
        part = item.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        parsed[k.strip()] = v.strip()
    return parsed


def validate_power_thermal_sources(base_dir: Optional[Path] = None) -> Tuple[Dict[str, str], Dict[str, str]]:
    """
    Validates that all required power/thermal scripts, RC files, and properties exist
    and carry the exact POCO C40 (frost) 6000mAh / 18W / Deep Doze invariants.
    Returns (parsed_power_props, parsed_doze_constants).
    """
    base = base_dir or POWER_THERMAL_ROOT

    charger_sh = base / "charger" / "frost-thermal-charger.sh"
    power_rc = base / "charger" / "init.frost.power.rc"
    doze_sh = base / "doze" / "frost_deep_doze.sh"
    prop_path = base / PROP_SOURCE_RELPATH

    for required in (charger_sh, power_rc, doze_sh, prop_path):
        if not required.is_file():
            raise FileNotFoundError(f"Missing required power_thermal asset: {required}")

    charger_text = charger_sh.read_text(encoding="utf-8")
    for token in (
        "3000000",
        "2000000",
        "1200000",
        "500000",
        "constant_charge_current_max",
        "/sys/class/power_supply/usb/current_max",
        "/sys/class/power_supply/battery/temp",
        "/sys/class/thermal/thermal_zone",
        "persist.frost.charge.limit80",
        "sgm4154x",
        "sd7601",
        "sh366101",
    ):
        if token not in charger_text:
            raise ValueError(f"frost-thermal-charger.sh missing required contract token: {token!r}")

    rc_text = power_rc.read_text(encoding="utf-8")
    for rc_token in (
        "/system/bin/frost-thermal-charger.sh",
        "/system/bin/frost_deep_doze.sh",
        "persist.frost.charge.limit80",
    ):
        if rc_token not in rc_text:
            raise ValueError(f"init.frost.power.rc missing required trigger/service token: {rc_token!r}")

    doze_text = doze_sh.read_text(encoding="utf-8")
    if "app_standby_enabled 1" not in doze_text:
        raise ValueError("frost_deep_doze.sh must enable global app_standby_enabled=1")

    doze_constants = extract_doze_constants(doze_text)
    for dk, expected_dv in REQUIRED_DOZE_KEYS.items():
        actual_dv = doze_constants.get(dk)
        if actual_dv != expected_dv:
            raise ValueError(
                f"frost_deep_doze.sh constant {dk!r} expected {expected_dv!r}, got {actual_dv!r}"
            )

    props = parse_prop_lines(prop_path.read_text(encoding="utf-8").splitlines())
    for pk, expected_pv in REQUIRED_PROP_KEYS.items():
        actual_pv = props.get(pk)
        if actual_pv != expected_pv:
            raise ValueError(
                f"power_frost.prop key {pk!r} expected {expected_pv!r}, got {actual_pv!r}"
            )

    return props, doze_constants


def merge_power_props(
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
                delete_keys=CONFLICTING_DONOR_POWER_PROP_KEYS,
                banner="FROST-FORGE 6000MAH BATTERY, 18W CHARGER & THERMAL OVERRIDES",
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


def install_power_runtime_assets(
    staging_dir: Path,
    registry: FsMetadataRegistry,
    base_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, str]:
    base = base_dir or POWER_THERMAL_ROOT
    installed_hashes: Dict[str, str] = {}

    for src_rel, dst_rel, gid, mode, secontext in RUNTIME_INSTALL_MAP:
        src_path = base / src_rel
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


def inject_power_thermal(
    staging_dir: Path,
    profile: Optional[str] = None,
    meta_dir: Optional[Path] = None,
    report_out: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    frost_env = load_frost_env()
    active_profile = profile or frost_env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max")

    staging_dir = Path(staging_dir).resolve()
    if not dry_run:
        staging_dir.mkdir(parents=True, exist_ok=True)

    target_meta_dir = Path(meta_dir).resolve() if meta_dir else (staging_dir.parent / "meta")
    power_props, doze_constants = validate_power_thermal_sources()

    log_info(
        f"Injecting POCO C40 (frost) 6000mAh / 18W Fast-Charge / JLQ tsens / Deep Doze suite "
        f"(profile={active_profile}) -> {staging_dir}"
    )

    registry = FsMetadataRegistry()

    # 1. Merge 6000mAh sh366101 + VOOC/Horae suppression properties
    prop_changes = merge_power_props(staging_dir, power_props, registry, dry_run=dry_run)
    log_info(
        f"Merged {len(power_props)} power/thermal properties across {len(prop_changes)} build.prop file(s)"
    )

    # 2. Install thermal charger daemon, deep doze script, init RC, and reference prop
    installed_files = install_power_runtime_assets(staging_dir, registry, dry_run=dry_run)
    log_info(f"Installed power/thermal assets: {', '.join(sorted(installed_files.keys()))}")

    # 3. Save FsMetadataRegistry (power_thermal_fs_meta.json) & power_thermal_report.json
    fs_meta_path = target_meta_dir / "power_thermal_fs_meta.json"
    primary_report_path = (
        Path(report_out).resolve() if report_out else (target_meta_dir / "power_thermal_report.json")
    )

    battery_mah = int(frost_env.get("BATTERY_CAPACITY_MAH", "6000"))
    report: Dict[str, Any] = {
        "stage": "power_thermal",
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "soc": frost_env.get("SOC_PLATFORM", "jr510"),
        "profile": active_profile,
        "staging_dir": str(staging_dir),
        "hardware_contract": {
            "battery_capacity_mah": battery_mah,
            "fuel_gauge_ic": "sh366101_fg",
            "charger_ics": ["sgm4154x_charger", "sd7601"],
            "thermal_sensor": "jlq_tsens",
            "taper_term_mv": int(power_props["persist.vendor.cp.taper_term_mv"]),
            "max_fast_charge_watts": 18,
            "limit80_prop": "persist.frost.charge.limit80",
            "limit80_resume_hysteresis_pct": 77,
        },
        "thermal_charging_ladder": THERMAL_LADDER_SPEC,
        "deep_doze": {
            "app_standby_enabled": 1,
            "adaptive_battery_management_enabled": 1,
            "target_overnight_drain_pct": 0.5,
            "instant_push_preserved": True,
            "constants": doze_constants,
        },
        "properties": {
            "override_key_count": len(power_props),
            "deleted_conflict_keys": list(CONFLICTING_DONOR_POWER_PROP_KEYS),
            "updated_files": prop_changes,
        },
        "installed_runtime_files": installed_files,
        "fs_meta_path": str(fs_meta_path),
        "report_path": str(primary_report_path),
    }

    if not dry_run:
        registry.save_json(target_meta_dir, "power_thermal_fs_meta.json")
        report_json = json.dumps(report, indent=2, sort_keys=True) + "\n"
        write_text_lf(primary_report_path, report_json)

        sys_tmp_root = Path(tempfile.gettempdir()).resolve()
        if report_out is None and staging_dir.parent != sys_tmp_root:
            mirror_report = staging_dir.parent / "power_thermal_report.json"
            if mirror_report.resolve() != primary_report_path.resolve():
                write_text_lf(mirror_report, report_json)

    log_info(f"Saved filesystem metadata  -> {fs_meta_path}")
    log_info(f"Saved power/thermal report -> {primary_report_path}")
    return report


def run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="frost_power_thermal_test_") as tmp_dir:
        work_root = Path(tmp_dir) / "work"
        staging = work_root / "staging_system"

        write_text_lf(
            staging / "system" / "build.prop",
            "ro.build.version.sdk=31\n"
            "ro.oplus.vooc.support=true\n"
            "persist.sys.horae.enable=1\n"
            "ro.oplus.battery.capacity.mah=4500\n",
        )
        write_text_lf(
            staging / "my_product" / "build.prop",
            "ro.oplus.image.my_product.type=realme\n"
            "ro.oplus.svooc.support=true\n",
        )

        report_first = inject_power_thermal(staging_dir=staging, profile="realmeui3_max")
        report_second = inject_power_thermal(staging_dir=staging, profile="realmeui3_max")

        if any(v != 0 for v in report_second["properties"]["updated_files"].values()):
            raise AssertionError(
                f"Expected idempotent 0 second-pass build.prop changes, got: {report_second['properties']['updated_files']}"
            )

        sys_props = parse_prop_lines((staging / "system" / "build.prop").read_text(encoding="utf-8").splitlines())
        if sys_props.get("ro.charger.enable_suspend") != "1":
            raise AssertionError("ro.charger.enable_suspend=1 missing after injection")
        if sys_props.get("persist.vendor.cp.taper_term_mv") != "4400":
            raise AssertionError("persist.vendor.cp.taper_term_mv=4400 missing after injection")
        if sys_props.get("ro.frost.battery.capacity") != "6000":
            raise AssertionError("ro.frost.battery.capacity=6000 missing after injection")
        if sys_props.get("persist.sys.horae.enable") != "0":
            raise AssertionError("persist.sys.horae.enable=0 override failed")
        if sys_props.get("ro.oplus.vooc.support") != "false":
            raise AssertionError("ro.oplus.vooc.support=false override failed")
        if "ro.oplus.battery.capacity.mah" in sys_props:
            raise AssertionError("Conflicting donor battery capacity prop was not purged")

        for _, dst_rel, _, _, _ in RUNTIME_INSTALL_MAP:
            f = staging / dst_rel
            if not f.is_file():
                raise AssertionError(f"Expected installed file missing: {f}")
            if b"\r" in f.read_bytes():
                raise AssertionError(f"CRLF detected in installed file: {f}")

        meta_file = Path(report_first["fs_meta_path"])
        rep_file = Path(report_first["report_path"])
        if not meta_file.is_file() or not rep_file.is_file():
            raise AssertionError("Expected power_thermal_fs_meta.json and power_thermal_report.json")

        fs_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        for expected_entry in (
            "system/bin/frost-thermal-charger.sh",
            "system/bin/frost_deep_doze.sh",
            "system/etc/init/init.frost.power.rc",
            "system/etc/frost_power/power_frost.prop",
            "system/build.prop",
        ):
            if expected_entry not in fs_meta:
                raise AssertionError(f"Missing FsMetadataRegistry entry: {expected_entry}")

    log_info("Self-test passed: all 6000mAh / 18W charger / Deep Doze invariants verified.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Inject POCO C40 (frost) 6000 mAh sh366101_fg, 18W sgm4154x/sd7601 thermal charger, "
            "JLQ tsens controller, and Deep Doze suite."
        )
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        default=None,
        help="Path to flattened Android rootfs staging directory (e.g. work/staging_system).",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Donor ROM profile name (e.g. realmeui3_max | oxygenos12_clean | coloros12_full).",
    )
    parser.add_argument(
        "--meta-dir",
        type=Path,
        default=None,
        help="Optional directory for power_thermal_fs_meta.json and power_thermal_report.json (defaults to <staging-dir>/../meta).",
    )
    parser.add_argument(
        "--report-out",
        type=Path,
        default=None,
        help="Optional explicit output path for power_thermal_report.json.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate assets and compute changes without mutating --staging-dir.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run isolated synthetic staging verification and exit.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    if args.staging_dir is None:
        parser.error("the following arguments are required: --staging-dir")

    inject_power_thermal(
        staging_dir=args.staging_dir,
        profile=args.profile,
        meta_dir=args.meta_dir,
        report_out=args.report_out,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
