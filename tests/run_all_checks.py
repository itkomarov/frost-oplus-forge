#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Master Cross-Platform Verification Runner
Invoked by `./forge.sh verify` and `python tests/run_all_checks.py`.

Runs static repository inventory diagnostics followed by the full unittest
and dry-run integration suite on both Windows hosts and Linux VDS servers.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
import unittest
from pathlib import Path

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from tests.test_forge_suite import (  # noqa: E402
    STRICT_LF_EXTENSIONS,
    STRICT_LF_FILENAMES,
    iter_repo_files,
    load_full_suite,
)

SIBLING_PIPELINE_ENTRYPOINTS = (
    "lib/python_common.py",
    "kernel/build_kernel.sh",
    "kernel/repack_boot.sh",
    "device/frost/hal/build_hal_pack.sh",
    "kitchen/setup_vds.sh",
    "kitchen/port_oplus.py",
    "patches/smali/patch_framework.py",
    "tuning/apply_tuning.py",
    "customizations/inject_customizations.py",
    "themes_and_ui/inject_ui_pack.py",
    "media_dsp/inject_media_dsp.py",
    "connectivity/inject_connectivity.py",
    "security_spoof/inject_spoof.py",
    "power_thermal/inject_power_thermal.py",
    "gaming_engine/inject_gaming.py",
    "ota_recovery/make_twrp_zip.py",
    "tools/frost_tui.py",
    "flasher/vbmeta/make_vbmeta.py",
    "flasher/package_release.py",
)


def collect_repo_inventory() -> dict:
    files = list(iter_repo_files(FORGE_ROOT))
    lf_files = [
        p
        for p in files
        if p.suffix.lower() in STRICT_LF_EXTENSIONS or p.name in STRICT_LF_FILENAMES
    ]
    py_files = [p for p in files if p.suffix.lower() == ".py"]
    sh_files = [p for p in files if p.suffix.lower() in {".sh", ".bash"}]
    json_files = [p for p in files if p.suffix.lower() == ".json"]
    xml_files = [p for p in files if p.suffix.lower() == ".xml"]
    patch_files = [p for p in files if p.suffix.lower() == ".patch"]
    md_files = [p for p in files if p.suffix.lower() == ".md"]

    present_entrypoints = [
        ep for ep in SIBLING_PIPELINE_ENTRYPOINTS if (FORGE_ROOT / ep).is_file()
    ]
    missing_entrypoints = [
        ep for ep in SIBLING_PIPELINE_ENTRYPOINTS if not (FORGE_ROOT / ep).is_file()
    ]

    return {
        "total_repo_files": len(files),
        "strict_lf_files": len(lf_files),
        "python_files": len(py_files),
        "shell_scripts": len(sh_files),
        "json_files": len(json_files),
        "xml_files": len(xml_files),
        "kernel_patches": len(patch_files),
        "markdown_docs": len(md_files),
        "present_entrypoints": present_entrypoints,
        "missing_entrypoints": missing_entrypoints,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="FROST OXYGEN/REALME FORGE — Cross-platform repository & integration verifier"
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Minimal unittest output (verbosity=1)",
    )
    parser.add_argument(
        "--failfast",
        action="store_true",
        help="Stop immediately on first failing check",
    )
    parser.add_argument(
        "--require-all-modules",
        action="store_true",
        help="Fail if any pipeline entrypoint script is missing from the repository",
    )
    parser.add_argument(
        "--json-report",
        type=Path,
        default=None,
        help="Optional path to write machine-readable verification summary JSON",
    )
    args = parser.parse_args(argv)

    start_ts = time.perf_counter()
    inv = collect_repo_inventory()

    print("=" * 78)
    print(" FROST OXYGEN/REALME FORGE — AUTOMATED VERIFICATION SUITE")
    print(f" Host OS      : {platform.system()} {platform.release()} ({platform.machine()})")
    print(f" Python       : {platform.python_version()}")
    print(f" Workspace    : {FORGE_ROOT}")
    print("-" * 78)
    print(
        f" Inventory    : {inv['total_repo_files']} files | "
        f"{inv['strict_lf_files']} LF-checked | "
        f"{inv['python_files']} .py | "
        f"{inv['shell_scripts']} .sh | "
        f"{inv['json_files']} .json | "
        f"{inv['xml_files']} .xml | "
        f"{inv['kernel_patches']} .patch | "
        f"{inv['markdown_docs']} .md"
    )
    print(
        f" Stage Modules: {len(inv['present_entrypoints'])}/{len(SIBLING_PIPELINE_ENTRYPOINTS)} "
        "pipeline entrypoints present"
    )
    if inv["missing_entrypoints"]:
        print(f" Pending Stage: {', '.join(inv['missing_entrypoints'])}")
    print("=" * 78, flush=True)

    if args.require_all_modules and inv["missing_entrypoints"]:
        print(
            f"[VERIFY-FAIL] Missing required pipeline entrypoints: {inv['missing_entrypoints']}",
            file=sys.stderr,
        )
        return 1

    suite = load_full_suite()
    runner = unittest.TextTestRunner(
        stream=sys.stdout,
        verbosity=1 if args.quiet else 2,
        failfast=args.failfast,
    )
    result = runner.run(suite)
    elapsed = time.perf_counter() - start_ts

    passed = result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped)
    status_ok = result.wasSuccessful()

    if args.json_report is not None:
        args.json_report.parent.mkdir(parents=True, exist_ok=True)
        summary = {
            "success": status_ok,
            "tests_run": result.testsRun,
            "passed": passed,
            "skipped": len(result.skipped),
            "failures": len(result.failures),
            "errors": len(result.errors),
            "elapsed_seconds": round(elapsed, 3),
            "inventory": inv,
        }
        with open(args.json_report, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(summary, fh, indent=2, sort_keys=True)
            fh.write("\n")

    print("-" * 78)
    verdict = "ALL CHECKS PASSED" if status_ok else "VERIFICATION FAILED"
    print(
        f" [{verdict}] ran={result.testsRun} passed={passed} "
        f"skipped={len(result.skipped)} failed={len(result.failures)} "
        f"errors={len(result.errors)} time={elapsed:.2f}s"
    )
    print("-" * 78, flush=True)
    return 0 if status_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
