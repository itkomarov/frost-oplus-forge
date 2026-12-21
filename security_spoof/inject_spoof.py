#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — SUSFS v2.4.0 Stealth & Play Integrity Spoof Injector

Applies POCO C40 (frost / JLQ JR510) userspace root/bootloader stealth and
certified Play Integrity / CTS Basic profile alignment into a flattened Android
System-as-Root staging directory:
  1. Merges stealth_build.prop overrides across system/product/system_ext/Oplus
     build.prop files, deletes custom-ROM/debug leak keys, and scrubs residual
     userdebug/eng/test-keys tokens across all partition prop files.
  2. Installs frost_susfs_init.sh (/system/bin/frost_susfs_init.sh) and
     init.frost.stealth.rc (/system/etc/init/init.frost.stealth.rc) with strict
     UTF-8 LF line endings.
  3. Deterministically builds the KernelSU-Next companion module archive
     frost_stealth_guard.zip via Python zipfile and installs it to
     /system/etc/ksu_modules/frost_stealth_guard.zip.
  4. Registers exact UID/GID/mode/SELinux labels into stealth_fs_meta.json via
     FsMetadataRegistry and writes stealth_report.json.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import zipfile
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
    log_warn,
    parse_prop_lines,
    sha256_file,
    write_text_lf,
)

SPOOF_ROOT = Path(__file__).resolve().parent
KSU_MODULE_SRC_DIR = SPOOF_ROOT / "ksu_module"
STEALTH_BUILD_PROP_PATH = SPOOF_ROOT / "stealth_build.prop"
PREBUILT_ZIP_NAME = "frost_stealth_guard.zip"

CERTIFIED_FROST_FINGERPRINT = (
    "POCO/frost_ru/frost:11/RKQ1.211001.001/V13.0.17.0.RGFRUXM:user/release-keys"
)
STOCK_FROST_UNAME_RELEASE = "5.4.219-qgki-gd82c580f1a2b"

# Core build.prop files always created/updated inside --staging-dir
PRIMARY_STEALTH_PROPS: Tuple[str, ...] = (
    "system/build.prop",
    "system/product/etc/build.prop",
    "my_product/build.prop",
)

# Additional partition prop files updated whenever present in --staging-dir
OPTIONAL_STEALTH_PROPS: Tuple[str, ...] = (
    "system/etc/prop.default",
    "system/system_ext/etc/build.prop",
    "system/odm/etc/build.prop",
    "my_product/etc/build.prop",
    "my_manifest/build.prop",
    "my_manifest/etc/build.prop",
    "my_stock/build.prop",
    "my_stock/etc/build.prop",
    "my_region/build.prop",
    "my_region/etc/build.prop",
    "my_heytap/build.prop",
    "my_bigball/build.prop",
    "my_carrier/build.prop",
    "my_company/build.prop",
    "my_engineering/build.prop",
)

# Custom ROM, emulator, and engineering leak properties removed from donor props
DELETE_LEAK_PROP_KEYS: Tuple[str, ...] = (
    "ro.lineage.version",
    "ro.lineage.display.version",
    "ro.lineage.build.version",
    "ro.lineage.releasetype",
    "ro.lineage.device",
    "ro.modversion",
    "ro.crdroid.version",
    "ro.evolution.version",
    "ro.pixelexperience.version",
    "ro.custom.build.version",
    "service.adb.root",
    "persist.sys.root_access",
    "ro.kernel.qemu",
    "ro.boot.qemu",
    "ro.debug.assert",
    "persist.oplus.eng.enable",
    "ro.oplus.root.survive",
)

# Runtime scripts & init RC installed into --staging-dir
RUNTIME_INSTALL_MAP: Tuple[Tuple[str, str, int, int, str], ...] = (
    # (src_rel_to_spoof_root, dst_rel_to_staging, gid, mode, selinux_context)
    (
        "susfs/frost_susfs_init.sh",
        "system/bin/frost_susfs_init.sh",
        2000,
        0o755,
        "u:object_r:system_file:s0",
    ),
    (
        "susfs/init.frost.stealth.rc",
        "system/etc/init/init.frost.stealth.rc",
        0,
        0o644,
        "u:object_r:system_file:s0",
    ),
)

# Explicit ordered manifest of files packaged into frost_stealth_guard.zip
KSU_MODULE_ENTRIES: Tuple[Tuple[str, int], ...] = (
    ("module.prop", 0o644),
    ("post-fs-data.sh", 0o755),
    ("service.sh", 0o755),
    ("sepolicy.rule", 0o644),
    ("customize.sh", 0o755),
    ("META-INF/com/google/android/update-binary", 0o755),
    ("META-INF/com/google/android/updater-script", 0o644),
)

SUSFS_HIDDEN_PATHS: Tuple[str, ...] = (
    "/system/addon.d",
    "/system/product/addon.d",
    "/system/system_ext/addon.d",
    "/mnt/frost_hal",
    "/mnt/phh",
    "/dev/phh",
    "/system/etc/ksu_modules",
    "/system/bin/frost_susfs_init.sh",
    "/system/bin/ksu_susfs",
    "/cache/recovery",
    "/sdcard/TWRP",
    "/storage/emulated/0/TWRP",
    "/data/media/0/TWRP",
    "/sdcard/Fox",
    "/storage/emulated/0/Fox",
    "/data/media/0/Fox",
    "/sdcard/OrangeFox",
    "/storage/emulated/0/OrangeFox",
    "/data/media/0/OrangeFox",
)

SUSFS_HIDDEN_MOUNTS: Tuple[str, ...] = (
    "/mnt/frost_hal",
    "/mnt/phh",
    "/dev/phh",
    "/data/adb/modules",
    "/debug_ramdisk",
    "/vendor/lib64/libhubconnection.so",
    "/vendor/etc/bluetooth_qti_audio_policy_configuration.xml",
)

VERIFIED_BOOT_GREEN_PROPS: Dict[str, str] = {
    "ro.boot.verifiedbootstate": "green",
    "ro.boot.flash.locked": "1",
    "ro.boot.vbmeta.device_state": "locked",
    "ro.boot.veritymode": "enforcing",
    "ro.warranty_bit": "0",
    "ro.debuggable": "0",
    "ro.secure": "1",
    "ro.build.type": "user",
    "ro.build.tags": "release-keys",
}

_ZIP_DETERMINISTIC_TIME = (2026, 1, 1, 0, 0, 0)
_FINGERPRINT_KEY_RE = re.compile(r"^ro\.(?:[a-z0-9_]+\.)?build\.fingerprint$")
_BUILD_TYPE_KEY_RE = re.compile(r"^ro\.(?:[a-z0-9_]+\.)?build\.type$")
_BUILD_TAGS_KEY_RE = re.compile(r"^ro\.(?:[a-z0-9_]+\.)?build\.tags$")


def load_stealth_prop_overrides(prop_path: Optional[Path] = None) -> Dict[str, str]:
    target = prop_path or STEALTH_BUILD_PROP_PATH
    if not target.is_file():
        raise FileNotFoundError(f"Missing stealth build.prop template: {target}")
    return parse_prop_lines(target.read_text(encoding="utf-8").splitlines())


def _sanitize_residual_prop_file(prop_file: Path, certified_fp: str) -> int:
    """
    Scans any partition-specific .prop / prop.default file (e.g. ro.my_manifest.build.*)
    for residual userdebug/eng/test-keys/dev-keys values and normalizes them to
    certified release-keys user state with strict LF endings.
    """
    if not prop_file.is_file() or prop_file.is_symlink():
        return 0

    lines = prop_file.read_text(encoding="utf-8", errors="replace").splitlines()
    out_lines: List[str] = []
    scrubbed = 0

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out_lines.append(line)
            continue

        key, raw_val = stripped.split("=", 1)
        key = key.strip()
        val = raw_val.strip()

        if key in DELETE_LEAK_PROP_KEYS:
            scrubbed += 1
            continue

        new_val = val
        if _FINGERPRINT_KEY_RE.match(key):
            new_val = certified_fp
        elif _BUILD_TYPE_KEY_RE.match(key) and val in ("userdebug", "eng"):
            new_val = "user"
        elif _BUILD_TAGS_KEY_RE.match(key) and ("test-keys" in val or "dev-keys" in val):
            new_val = "release-keys"
        elif key.startswith("ro.") and ("test-keys" in val or ":userdebug/" in val or ":eng/" in val):
            new_val = (
                val.replace(":userdebug/", ":user/")
                .replace(":eng/", ":user/")
                .replace("test-keys", "release-keys")
                .replace("dev-keys", "release-keys")
            )
        elif key.endswith(".build.flavor") and (val.endswith("-userdebug") or val.endswith("-eng")):
            new_val = re.sub(r"-(?:userdebug|eng)$", "-user", val)

        if new_val != val:
            scrubbed += 1
            out_lines.append(f"{key}={new_val}")
        else:
            out_lines.append(line)

    if scrubbed > 0:
        write_text_lf(prop_file, "\n".join(out_lines) + "\n")
    return scrubbed


def apply_stealth_props(
    staging_dir: Path,
    overrides: Dict[str, str],
    registry: FsMetadataRegistry,
    dry_run: bool = False,
) -> Tuple[Dict[str, int], Dict[str, int]]:
    updated_files: Dict[str, int] = {}
    residual_scrubbed: Dict[str, int] = {}

    target_relpaths: List[str] = list(PRIMARY_STEALTH_PROPS)
    for opt_rel in OPTIONAL_STEALTH_PROPS:
        if (staging_dir / opt_rel).is_file():
            target_relpaths.append(opt_rel)

    for rel_prop in target_relpaths:
        prop_file = staging_dir / rel_prop
        if not dry_run:
            changes = apply_prop_overrides(
                prop_file=prop_file,
                overrides=overrides,
                delete_keys=DELETE_LEAK_PROP_KEYS,
                banner="FROST-FORGE CERTIFIED PLAY INTEGRITY & STEALTH OVERRIDES",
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
        updated_files[rel_prop] = changes

    # Sweep all discovered *.prop and prop.default files under staging_dir
    certified_fp = overrides.get("ro.build.fingerprint", CERTIFIED_FROST_FINGERPRINT)
    if staging_dir.is_dir():
        for root, _dirs, files in os.walk(staging_dir, followlinks=False):
            root_path = Path(root)
            for fname in sorted(files):
                if not (fname.endswith(".prop") or fname == "prop.default"):
                    continue
                cand = root_path / fname
                if cand.is_symlink():
                    continue
                rel_posix = cand.relative_to(staging_dir).as_posix()
                if not dry_run:
                    count = _sanitize_residual_prop_file(cand, certified_fp)
                else:
                    count = 0
                if count > 0:
                    residual_scrubbed[rel_posix] = count
                    registry.register(
                        rel_path=rel_posix,
                        uid=0,
                        gid=0,
                        mode=0o644,
                        selinux_context="u:object_r:system_file:s0",
                    )

    return updated_files, residual_scrubbed


def install_susfs_runtime_files(
    staging_dir: Path,
    registry: FsMetadataRegistry,
    spoof_root: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, str]:
    base = spoof_root or SPOOF_ROOT
    installed_hashes: Dict[str, str] = {}

    for src_rel, dst_rel, gid, mode, secontext in RUNTIME_INSTALL_MAP:
        src_path = base / src_rel
        if not src_path.is_file():
            raise FileNotFoundError(f"Missing SUSFS stealth asset: {src_path}")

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


def build_ksu_stealth_zip(
    out_zip_path: Path,
    module_src_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Packages security_spoof/ksu_module/ into a deterministic, LF-normalized
    KernelSU-Next / Magisk flashable module zip using Python's zipfile module.
    """
    src_dir = module_src_dir or KSU_MODULE_SRC_DIR
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Missing KernelSU module source directory: {src_dir}")

    out_zip_path.parent.mkdir(parents=True, exist_ok=True)
    packaged_entries: List[str] = []

    with zipfile.ZipFile(out_zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Add explicit parent directory entries with 0755 permissions for unzippers
        seen_dirs: set[str] = set()
        for rel_entry, file_mode in KSU_MODULE_ENTRIES:
            src_file = src_dir / rel_entry
            if not src_file.is_file():
                raise FileNotFoundError(f"Missing required KSU module file: {src_file}")

            parts = rel_entry.split("/")
            for depth in range(1, len(parts)):
                dir_arc = "/".join(parts[:depth]) + "/"
                if dir_arc not in seen_dirs:
                    seen_dirs.add(dir_arc)
                    dinfo = zipfile.ZipInfo(filename=dir_arc, date_time=_ZIP_DETERMINISTIC_TIME)
                    dinfo.create_system = 3  # UNIX
                    dinfo.external_attr = (0o040755 << 16) | 0x10
                    zf.writestr(dinfo, b"")

            normalized_bytes = (
                src_file.read_text(encoding="utf-8")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
                .encode("utf-8")
            )
            zinfo = zipfile.ZipInfo(filename=rel_entry, date_time=_ZIP_DETERMINISTIC_TIME)
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.create_system = 3  # UNIX
            zinfo.external_attr = (0o100000 | file_mode) << 16
            zf.writestr(zinfo, normalized_bytes)
            packaged_entries.append(rel_entry)

    if os.name != "nt":
        os.chmod(out_zip_path, 0o644)

    return {
        "zip_path": str(out_zip_path),
        "zip_sha256": sha256_file(out_zip_path),
        "zip_size_bytes": out_zip_path.stat().st_size,
        "entries": packaged_entries,
    }


def inject_spoof(
    staging_dir: Path,
    profile: Optional[str] = None,
    meta_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    staging_dir = Path(staging_dir).resolve()
    frost_env = load_frost_env()
    effective_profile = profile or frost_env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max")
    target_meta_dir = Path(meta_dir).resolve() if meta_dir else (staging_dir.parent / "meta")

    if not dry_run:
        staging_dir.mkdir(parents=True, exist_ok=True)

    log_info(
        f"Injecting SUSFS v2.4.0 stealth & Play Integrity profile "
        f"(profile={effective_profile}) -> {staging_dir}"
    )

    registry = FsMetadataRegistry()

    # 1. Apply stealth_build.prop & sanitize residual test-keys / userdebug / eng props
    overrides = load_stealth_prop_overrides()
    updated_props, scrubbed_props = apply_stealth_props(
        staging_dir=staging_dir,
        overrides=overrides,
        registry=registry,
        dry_run=dry_run,
    )
    log_info(
        f"Applied {len(overrides)} certified frost_ru stealth properties across "
        f"{len(updated_props)} build.prop target(s) "
        f"(scrubbed {len(scrubbed_props)} residual prop file(s))"
    )

    # 2. Install frost_susfs_init.sh & init.frost.stealth.rc
    installed_files = install_susfs_runtime_files(
        staging_dir=staging_dir,
        registry=registry,
        dry_run=dry_run,
    )

    # 3. Build frost_stealth_guard.zip for /system/etc/ksu_modules/frost_stealth_guard.zip
    ksu_dir_rel = "system/etc/ksu_modules"
    ksu_zip_rel = f"{ksu_dir_rel}/{PREBUILT_ZIP_NAME}"
    staged_zip_path = staging_dir / ksu_zip_rel
    local_prebuilt_zip = SPOOF_ROOT / PREBUILT_ZIP_NAME

    if not dry_run:
        zip_meta = build_ksu_stealth_zip(staged_zip_path)
        # Keep security_spoof/frost_stealth_guard.zip synced for standalone KSU flashing
        build_ksu_stealth_zip(local_prebuilt_zip)
        installed_files[ksu_zip_rel] = zip_meta["zip_sha256"]
    else:
        with tempfile.TemporaryDirectory(prefix="frost_stealth_dry_") as tmp_d:
            tmp_zip = Path(tmp_d) / PREBUILT_ZIP_NAME
            zip_meta = build_ksu_stealth_zip(tmp_zip)
            installed_files[ksu_zip_rel] = zip_meta["zip_sha256"]

    registry.register(
        rel_path=ksu_dir_rel,
        uid=0,
        gid=0,
        mode=0o755,
        selinux_context="u:object_r:system_file:s0",
    )
    registry.register(
        rel_path=ksu_zip_rel,
        uid=0,
        gid=0,
        mode=0o644,
        selinux_context="u:object_r:system_file:s0",
    )
    log_info(
        f"Packaged KernelSU-Next companion module -> {ksu_zip_rel} "
        f"({zip_meta['zip_size_bytes']} bytes, sha256={zip_meta['zip_sha256'][:16]}...)"
    )

    # 4. Save FsMetadataRegistry (stealth_fs_meta.json) & stealth_report.json
    fs_meta_path = target_meta_dir / "stealth_fs_meta.json"
    report_path = target_meta_dir / "stealth_report.json"

    report: Dict[str, Any] = {
        "stage": "security_spoof",
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "model": frost_env.get("DEVICE_MODEL", "POCO C40"),
        "soc": frost_env.get("SOC_PLATFORM", "jr510"),
        "profile": effective_profile,
        "susfs_version": "v2.4.0",
        "spoofed_uname_release": overrides.get(
            "persist.frost.stealth.uname_release", STOCK_FROST_UNAME_RELEASE
        ),
        "certified_fingerprint": overrides.get(
            "ro.build.fingerprint", CERTIFIED_FROST_FINGERPRINT
        ),
        "verified_boot_props": VERIFIED_BOOT_GREEN_PROPS,
        "susfs_hidden_paths": list(SUSFS_HIDDEN_PATHS),
        "susfs_hidden_mounts": list(SUSFS_HIDDEN_MOUNTS),
        "staging_dir": str(staging_dir),
        "properties": {
            "override_key_count": len(overrides),
            "deleted_leak_keys": list(DELETE_LEAK_PROP_KEYS),
            "updated_files": updated_props,
            "residual_sanitized_files": scrubbed_props,
        },
        "installed_files": installed_files,
        "ksu_module": {
            "module_id": "frost_stealth_guard",
            "staged_rel_path": ksu_zip_rel,
            "prebuilt_path": str(local_prebuilt_zip),
            "zip_sha256": zip_meta["zip_sha256"],
            "zip_size_bytes": zip_meta["zip_size_bytes"],
            "entries": zip_meta["entries"],
        },
        "fs_meta_path": str(fs_meta_path),
        "report_path": str(report_path),
    }

    if not dry_run:
        registry.save_json(target_meta_dir, "stealth_fs_meta.json")
        report_json = json.dumps(report, indent=2, sort_keys=True) + "\n"
        write_text_lf(report_path, report_json)

        sys_tmp_root = Path(tempfile.gettempdir()).resolve()
        if staging_dir.parent != sys_tmp_root:
            write_text_lf(staging_dir.parent / "stealth_report.json", report_json)

    log_info(f"Saved filesystem metadata -> {fs_meta_path}")
    log_info(f"Saved stealth report      -> {report_path}")
    return report


def run_self_test() -> int:
    log_info("Running security_spoof self-test in isolated temporary workspace...")
    with tempfile.TemporaryDirectory(prefix="frost_spoof_selftest_") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        staging = tmp_root / "staging_system"
        meta = tmp_root / "meta"

        # Seed synthetic donor build.prop & my_manifest/build.prop with userdebug/test-keys leaks
        write_text_lf(
            staging / "system" / "build.prop",
            "\n".join(
                [
                    "ro.build.version.release=12",
                    "ro.build.version.sdk=31",
                    "ro.build.type=userdebug",
                    "ro.build.tags=test-keys",
                    "ro.build.fingerprint=Realme/RMX3363/RE54ABL1:12/SKQ1.211019.001/R.202208:userdebug/test-keys",
                    "ro.lineage.version=19.1",
                    "service.adb.root=1",
                ]
            )
            + "\n",
        )
        write_text_lf(
            staging / "my_manifest" / "build.prop",
            "\n".join(
                [
                    "ro.my_manifest.build.fingerprint=OnePlus/ossi/ossi:12/SKQ1.210216.001/1234:eng/test-keys",
                    "ro.my_manifest.build.type=eng",
                    "ro.my_manifest.build.tags=dev-keys",
                ]
            )
            + "\n",
        )

        report = inject_spoof(staging_dir=staging, profile="realmeui3_max", meta_dir=meta)

        sys_props = parse_prop_lines(
            (staging / "system" / "build.prop").read_text(encoding="utf-8").splitlines()
        )
        assert sys_props["ro.build.version.sdk"] == "31", "Android 12 SDK 31 must remain intact!"
        assert sys_props["ro.build.fingerprint"] == CERTIFIED_FROST_FINGERPRINT
        assert sys_props["ro.build.type"] == "user"
        assert sys_props["ro.build.tags"] == "release-keys"
        assert sys_props["ro.boot.verifiedbootstate"] == "green"
        assert "ro.lineage.version" not in sys_props
        assert "service.adb.root" not in sys_props

        manifest_props = parse_prop_lines(
            (staging / "my_manifest" / "build.prop").read_text(encoding="utf-8").splitlines()
        )
        assert manifest_props["ro.my_manifest.build.fingerprint"] == CERTIFIED_FROST_FINGERPRINT
        assert manifest_props["ro.my_manifest.build.type"] == "user"
        assert manifest_props["ro.my_manifest.build.tags"] == "release-keys"

        zip_file = staging / "system" / "etc" / "ksu_modules" / PREBUILT_ZIP_NAME
        assert zip_file.is_file()
        with zipfile.ZipFile(zip_file, "r") as zf:
            assert zf.testzip() is None
            names = set(zf.namelist())
            for req, _mode in KSU_MODULE_ENTRIES:
                assert req in names, f"Missing {req} in {PREBUILT_ZIP_NAME}"
                raw = zf.read(req)
                assert b"\r\n" not in raw, f"CRLF detected inside zip entry {req}"

        assert (meta / "stealth_fs_meta.json").is_file()
        assert (meta / "stealth_report.json").is_file()
        assert report["susfs_version"] == "v2.4.0"

    log_info("security_spoof self-test PASSED with zero errors.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Inject POCO C40 (frost) SUSFS v2.4.0 userspace stealth, Verified Boot green "
            "spoofing, and certified Play Integrity build.prop overrides."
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
        help="Port profile name (e.g. realmeui3_max, oxygenos12_clean, coloros12_full).",
    )
    parser.add_argument(
        "--meta-dir",
        type=Path,
        default=None,
        help="Optional directory for stealth_fs_meta.json and stealth_report.json.",
    )
    parser.add_argument(
        "--build-module-only",
        action="store_true",
        help="Build security_spoof/frost_stealth_guard.zip without mutating a staging-dir.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate property merges and KSU zip packaging without modifying staging-dir.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run offline validation in a synthetic temporary staging directory.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    if args.build_module_only:
        out_zip = SPOOF_ROOT / PREBUILT_ZIP_NAME
        meta = build_ksu_stealth_zip(out_zip)
        log_info(
            f"Built {out_zip} ({meta['zip_size_bytes']} bytes, sha256={meta['zip_sha256']})"
        )
        return 0

    if args.staging_dir is None:
        parser.error("--staging-dir is required unless --self-test or --build-module-only is used.")

    inject_spoof(
        staging_dir=args.staging_dir,
        profile=args.profile,
        meta_dir=args.meta_dir,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
