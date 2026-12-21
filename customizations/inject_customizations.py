#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Customization Overload & KernelSU WebUI Injector
Target Device: Xiaomi POCO C40 (frost / JLQ JR510, 4GB RAM, 6000 mAh, 720x1650)

Responsibilities:
1. Merges/installs authentic Oplus Android 12 flagship feature unlock XMLs into
   my_product/etc/extension/com.oplus.app-features.xml and
   my_product/etc/permissions/oplus.feature.frost_max.xml while preserving
   Mali-G52 zero-lag fast frosted-tint composition (heavy Kawase/Gaussian blur off).
2. Compiles static RRO overlays (FrostFrameworkOverlay & FrostSystemUIOverlay)
   via build_rros.sh when on Linux VDS with Android build tools present, and
   stages clean overlay descriptors/sources into the rootfs.
3. Packages frost_control_center KernelSU-Next WebUI module into a deterministic
   ZIP with exact Unix 0755/0644 permissions at
   system/etc/ksu_modules/frost_control_center.zip.
4. Installs /system/etc/init/init.frost.ksumod.rc and
   /system/bin/frost-install-ksumods.sh for automatic first-boot deployment into
   /data/adb/modules/frost_control_center.
5. Exports SELinux & fs_config entries to custom_mods_fs_meta.json via
   FsMetadataRegistry.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.python_common import (  # noqa: E402
    FORGE_ROOT,
    FsMetadataRegistry,
    apply_prop_overrides,
    load_frost_env,
    log_info,
    log_warn,
    run_checked,
    sha256_file,
    write_text_lf,
)

DETERMINISTIC_ZIP_DT = (2026, 1, 1, 0, 0, 0)
SUPPORTED_PROFILES = ("realmeui3_max", "oxygenos12_clean", "coloros12_full")


def _indent_xml(elem: ET.Element, level: int = 0) -> None:
    indent_str = "\n" + ("    " * level)
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = indent_str + "    "
        if not elem.tail or not elem.tail.strip():
            elem.tail = indent_str
        last_child: Optional[ET.Element] = None
        for child in elem:
            _indent_xml(child, level + 1)
            last_child = child
        if last_child is not None and (not last_child.tail or not last_child.tail.strip()):
            last_child.tail = indent_str
    else:
        if level and (not elem.tail or not elem.tail.strip()):
            elem.tail = indent_str


def merge_oplus_app_features(src_xml: Path, dst_xml: Path, profile: str) -> int:
    """
    Idempotently merges <app_feature name="..." .../> entries from src_xml into
    dst_xml (my_product/etc/extension/com.oplus.app-features.xml), overriding
    conflicting donor entries by name while retaining non-conflicting donor entries.
    """
    unlock_tree = ET.parse(src_xml)
    unlock_root = unlock_tree.getroot()

    unlock_by_name: Dict[str, ET.Element] = {}
    unlock_order: List[str] = []
    for elem in unlock_root.findall("app_feature"):
        feat_name = elem.get("name")
        if not feat_name:
            continue
        if profile == "oxygenos12_clean" and feat_name == "com.oplus.omoji.support":
            # Keep Omoji optional/unlocked too unless explicitly unwanted; keep all flagship toys unlocked!
            pass
        if feat_name not in unlock_by_name:
            unlock_order.append(feat_name)
        unlock_by_name[feat_name] = elem

    merged_root = ET.Element("extend_features")
    preserved_count = 0

    if dst_xml.exists():
        try:
            existing_root = ET.parse(dst_xml).getroot()
            for child in existing_root:
                if child.tag != "app_feature":
                    merged_root.append(child)
                    continue
                cname = child.get("name", "")
                if cname and cname not in unlock_by_name:
                    merged_root.append(child)
                    preserved_count += 1
        except ET.ParseError as exc:
            log_warn(f"Existing {dst_xml} had malformed XML ({exc}); replacing cleanly.")

    for feat_name in unlock_order:
        merged_root.append(unlock_by_name[feat_name])

    _indent_xml(merged_root)
    xml_body = ET.tostring(merged_root, encoding="unicode")
    header = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f"<!-- Merged by Frost Forge (profile={profile}, preserved_donor={preserved_count}, "
        f"frost_unlocked={len(unlock_order)}) -->\n"
    )
    write_text_lf(dst_xml, header + xml_body.strip() + "\n")
    return len(unlock_order)


def install_oplus_feature_permissions(src_xml: Path, dst_xml: Path) -> Tuple[int, int]:
    """
    Installs/merges <oplus-feature> and <unavailable-oplus-feature> flags into
    my_product/etc/permissions/oplus.feature.frost_max.xml.
    """
    src_root = ET.parse(src_xml).getroot()
    enabled_names: List[str] = []
    disabled_names: List[str] = []

    for child in src_root:
        fname = child.get("name", "").strip()
        if not fname:
            continue
        if child.tag == "oplus-feature" and fname not in enabled_names:
            enabled_names.append(fname)
        elif child.tag == "unavailable-oplus-feature" and fname not in disabled_names:
            disabled_names.append(fname)

    # Remove any contradictory enables if listed in unavailable
    disabled_set = set(disabled_names)
    enabled_names = [n for n in enabled_names if n not in disabled_set]

    out_root = ET.Element("oplus-config")
    for fname in enabled_names:
        ET.SubElement(out_root, "oplus-feature", {"name": fname})
    for fname in disabled_names:
        ET.SubElement(out_root, "unavailable-oplus-feature", {"name": fname})

    _indent_xml(out_root)
    xml_body = ET.tostring(out_root, encoding="unicode")
    header = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!-- Frost Forge Flagship Feature & Mali-G52 Zero-Blur Policy -->\n"
    )
    write_text_lf(dst_xml, header + xml_body.strip() + "\n")
    return len(enabled_names), len(disabled_names)


def build_ksu_module_zip(module_src_dir: Path, out_zip_path: Path) -> Tuple[str, List[str]]:
    """
    Builds frost_control_center.zip cleanly in pure Python with deterministic
    timestamps, LF line endings, and Unix 0755/0644 file permissions.
    """
    if not module_src_dir.is_dir():
        raise FileNotFoundError(f"KernelSU module source directory missing: {module_src_dir}")

    out_zip_path.parent.mkdir(parents=True, exist_ok=True)
    packaged_files: List[str] = []

    all_paths = sorted(module_src_dir.rglob("*"), key=lambda p: p.relative_to(module_src_dir).as_posix())

    with zipfile.ZipFile(out_zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in all_paths:
            rel_posix = path.relative_to(module_src_dir).as_posix()
            if path.is_dir():
                dir_info = zipfile.ZipInfo(filename=rel_posix.rstrip("/") + "/", date_time=DETERMINISTIC_ZIP_DT)
                dir_info.create_system = 3  # Unix
                dir_info.external_attr = (0o040755 << 16) | 0x10
                dir_info.compress_type = zipfile.ZIP_STORED
                zf.writestr(dir_info, b"")
                continue

            is_exec = path.suffix == ".sh"
            unix_mode = 0o100755 if is_exec else 0o100644

            info = zipfile.ZipInfo(filename=rel_posix, date_time=DETERMINISTIC_ZIP_DT)
            info.create_system = 3  # Unix
            info.external_attr = unix_mode << 16
            info.compress_type = zipfile.ZIP_DEFLATED

            raw_bytes = path.read_bytes()
            # Normalize text assets to strict LF inside the KSU archive
            if path.suffix in {".sh", ".prop", ".html", ".css", ".js", ".json", ".md", ".xml"}:
                text = raw_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                payload = text.encode("utf-8")
            else:
                payload = raw_bytes

            zf.writestr(info, payload)
            packaged_files.append(rel_posix)

    return sha256_file(out_zip_path), packaged_files


def _can_compile_rros_on_host(staging_dir: Path) -> bool:
    if not sys.platform.startswith("linux"):
        return False

    extra_bin = str(FORGE_ROOT / "toolchain" / "bin")
    search_path = f"{extra_bin}{os.pathsep}{os.environ.get('PATH', '')}"

    has_aapt = bool(shutil.which("aapt2", path=search_path) or shutil.which("aapt", path=search_path))
    has_sign = all(
        shutil.which(tool, path=search_path) is not None
        for tool in ("zipalign", "apksigner", "openssl", "bash")
    )
    if not (has_aapt and has_sign):
        return False

    framework_candidates = [
        FORGE_ROOT / "toolchain" / "android.jar",
        Path("/usr/lib/android-sdk/platforms/android-33/android.jar"),
        Path("/usr/lib/android-sdk/platforms/android-32/android.jar"),
        Path("/usr/lib/android-sdk/platforms/android-31/android.jar"),
        Path("/usr/lib/android-sdk/platforms/android-30/android.jar"),
        Path("/usr/lib/android-sdk/platforms/android-29/android.jar"),
        Path("/usr/lib/android-sdk/platforms/android-28/android.jar"),
        Path("/usr/share/android-framework-res/framework-res.apk"),
        staging_dir / "system" / "framework" / "framework-res.apk",
    ]
    if any(p.is_file() for p in framework_candidates):
        return True

    sdk_root = Path("/usr/lib/android-sdk/platforms")
    if sdk_root.is_dir() and any(sdk_root.glob("android-*/android.jar")):
        return True

    return False


def stage_rro_overlays(
    overlays_root: Path,
    staging_dir: Path,
    work_dir: Path,
    registry: FsMetadataRegistry,
    skip_compile: bool = False,
) -> Dict[str, object]:
    """
    Stages overlay source descriptors cleanly into system/etc/frost_overlays/
    and compiles signed FrostFrameworkOverlay.apk + FrostSystemUIOverlay.apk
    into system/product/overlay/ when running on a Linux VDS with build tools.
    """
    overlay_names = ("FrostFrameworkOverlay", "FrostSystemUIOverlay")
    product_overlay_dir = staging_dir / "system" / "product" / "overlay"
    product_overlay_dir.mkdir(parents=True, exist_ok=True)
    registry.register("system/product", uid=0, gid=0, mode=0o755, selinux_context="u:object_r:system_file:s0")
    registry.register("system/product/overlay", uid=0, gid=0, mode=0o755, selinux_context="u:object_r:system_file:s0")

    staged_src_root = staging_dir / "system" / "etc" / "frost_overlays"
    staged_src_root.mkdir(parents=True, exist_ok=True)
    registry.register("system/etc/frost_overlays", uid=0, gid=0, mode=0o755, selinux_context="u:object_r:system_file:s0")

    staged_xml_count = 0
    for ov_name in overlay_names:
        src_ov = overlays_root / ov_name
        for src_file in sorted(src_ov.rglob("*")):
            rel = src_file.relative_to(overlays_root).as_posix()
            dst_file = staged_src_root / rel
            if src_file.is_dir():
                dst_file.mkdir(parents=True, exist_ok=True)
                registry.register(
                    f"system/etc/frost_overlays/{rel}",
                    uid=0,
                    gid=0,
                    mode=0o755,
                    selinux_context="u:object_r:system_file:s0",
                )
            else:
                write_text_lf(dst_file, src_file.read_text(encoding="utf-8"))
                registry.register(
                    f"system/etc/frost_overlays/{rel}",
                    uid=0,
                    gid=0,
                    mode=0o644,
                    selinux_context="u:object_r:system_file:s0",
                )
                staged_xml_count += 1

    compiled_apks: List[str] = []
    build_script = overlays_root / "build_rros.sh"

    if not skip_compile and _can_compile_rros_on_host(staging_dir):
        log_info("Linux VDS Android RRO toolchain detected; compiling signed overlay APKs...")
        run_checked(
            [
                "bash",
                str(build_script),
                "--staging-dir",
                str(staging_dir),
                "--work-dir",
                str(work_dir),
            ]
        )
    else:
        log_info(
            "Skipping binary APK RRO compilation on current host "
            "(overlay sources staged cleanly; VDS './forge.sh custom-mods' compiles signed APKs)."
        )

    for ov_name in overlay_names:
        apk_path = product_overlay_dir / f"{ov_name}.apk"
        if apk_path.is_file():
            rel_apk = f"system/product/overlay/{ov_name}.apk"
            registry.register(rel_apk, uid=0, gid=0, mode=0o644, selinux_context="u:object_r:system_file:s0")
            compiled_apks.append(rel_apk)

    return {
        "compiled_apks": compiled_apks,
        "staged_source_files": staged_xml_count,
    }


def inject_customizations(
    staging_dir: Path,
    profile: str = "realmeui3_max",
    work_dir: Optional[Path] = None,
    skip_rro_compile: bool = False,
) -> Dict[str, object]:
    staging_dir = staging_dir.resolve()
    staging_dir.mkdir(parents=True, exist_ok=True)
    effective_work_dir = (work_dir or (staging_dir.parent / "rro_build")).resolve()
    frost_env = load_frost_env()

    log_info(f"Injecting Frost Customizations + KSU Control Center into {staging_dir} (profile={profile})")

    registry = FsMetadataRegistry()

    # 1. Oplus Flagship Feature Unlocks + Fast Frosted-Tint Policy
    app_feat_src = SCRIPT_DIR / "oplus_features" / "app_feature_unlock.xml"
    perm_feat_src = SCRIPT_DIR / "oplus_features" / "oplus_feature_permissions.xml"

    app_feat_dst = staging_dir / "my_product" / "etc" / "extension" / "com.oplus.app-features.xml"
    perm_feat_dst = staging_dir / "my_product" / "etc" / "permissions" / "oplus.feature.frost_max.xml"

    unlocked_app_features = merge_oplus_app_features(app_feat_src, app_feat_dst, profile=profile)
    enabled_perms, disabled_blur_perms = install_oplus_feature_permissions(perm_feat_src, perm_feat_dst)

    for rel_dir in (
        "my_product",
        "my_product/etc",
        "my_product/etc/extension",
        "my_product/etc/permissions",
    ):
        registry.register(rel_dir, uid=0, gid=0, mode=0o755, selinux_context="u:object_r:system_file:s0")

    registry.register(
        "my_product/etc/extension/com.oplus.app-features.xml",
        uid=0,
        gid=0,
        mode=0o644,
        selinux_context="u:object_r:system_file:s0",
    )
    registry.register(
        "my_product/etc/permissions/oplus.feature.frost_max.xml",
        uid=0,
        gid=0,
        mode=0o644,
        selinux_context="u:object_r:system_file:s0",
    )

    # Apply Oplus UI customization & cutout props in my_product/build.prop
    my_product_prop = staging_dir / "my_product" / "build.prop"
    ui_flavor_map = {
        "realmeui3_max": "RealmeUI_3.0_MaxOverload",
        "oxygenos12_clean": "OxygenOS_12.1_Flagship",
        "coloros12_full": "ColorOS_12.1_Full",
    }
    custom_props = {
        "ro.frost.customizations.profile": profile,
        "ro.frost.customizations.flavor": ui_flavor_map.get(profile, profile),
        "ro.frost.battery.capacity_mah": frost_env.get("BATTERY_CAPACITY_MAH", "6000"),
        "ro.oplus.display.rc.size": "24,24,24,24",
        "ro.oplus.screenhole.positon": "320,0:400,49",
        "persist.sys.oplus.smartsidebar": "true",
        "persist.sys.oplus.flexible_window": "true",
        "persist.sys.oplus.anim_level": "2",
        "persist.sys.oplus.paneltint_fast": "true",
    }
    prop_changes = apply_prop_overrides(
        my_product_prop,
        overrides=custom_props,
        banner=f"FROST CUSTOMIZATION OVERLOAD ({profile})",
    )
    registry.register("my_product/build.prop", uid=0, gid=0, mode=0o644, selinux_context="u:object_r:system_file:s0")

    # 2. Static RRO Overlays (FrostFrameworkOverlay & FrostSystemUIOverlay)
    rro_result = stage_rro_overlays(
        overlays_root=SCRIPT_DIR / "overlays",
        staging_dir=staging_dir,
        work_dir=effective_work_dir,
        registry=registry,
        skip_compile=skip_rro_compile,
    )

    # 3. KernelSU-Next frost_control_center Module ZIP (Unix 0755/0644)
    ksu_mod_src = SCRIPT_DIR / "ksu_modules" / "frost_control_center"
    ksu_zip_dst = staging_dir / "system" / "etc" / "ksu_modules" / "frost_control_center.zip"
    ksu_zip_sha256, ksu_zip_entries = build_ksu_module_zip(ksu_mod_src, ksu_zip_dst)

    for rel_dir in ("system", "system/etc", "system/etc/ksu_modules", "system/etc/init", "system/bin"):
        registry.register(rel_dir, uid=0, gid=0, mode=0o755, selinux_context="u:object_r:system_file:s0")

    registry.register(
        "system/etc/ksu_modules/frost_control_center.zip",
        uid=0,
        gid=0,
        mode=0o644,
        selinux_context="u:object_r:system_file:s0",
    )

    # 4. First-Boot Auto-Installer RC & Shell Script
    rc_src = SCRIPT_DIR / "ksu_modules" / "init.frost.ksumod.rc"
    installer_src = SCRIPT_DIR / "ksu_modules" / "frost-install-ksumods.sh"

    rc_dst = staging_dir / "system" / "etc" / "init" / "init.frost.ksumod.rc"
    installer_dst = staging_dir / "system" / "bin" / "frost-install-ksumods.sh"

    write_text_lf(rc_dst, rc_src.read_text(encoding="utf-8"))
    write_text_lf(installer_dst, installer_src.read_text(encoding="utf-8"))
    try:
        os.chmod(installer_dst, 0o755)
    except OSError:
        pass

    registry.register(
        "system/etc/init/init.frost.ksumod.rc",
        uid=0,
        gid=0,
        mode=0o644,
        selinux_context="u:object_r:system_file:s0",
    )
    registry.register_executable(
        "system/bin/frost-install-ksumods.sh",
        selinux_context="u:object_r:system_file:s0",
        gid=2000,
    )

    # 5. Export Filesystem & SELinux Metadata
    meta_dir = staging_dir.parent / "meta"
    meta_json_path = registry.save_json(meta_dir, "custom_mods_fs_meta.json")

    summary = {
        "profile": profile,
        "staging_dir": str(staging_dir),
        "unlocked_app_features": unlocked_app_features,
        "enabled_oplus_permissions": enabled_perms,
        "disabled_heavy_blur_permissions": disabled_blur_perms,
        "my_product_prop_updates": prop_changes,
        "rro_overlays": rro_result,
        "ksu_module": {
            "id": "frost_control_center",
            "zip_rel_path": "system/etc/ksu_modules/frost_control_center.zip",
            "sha256": ksu_zip_sha256,
            "entries": ksu_zip_entries,
            "init_rc": "system/etc/init/init.frost.ksumod.rc",
            "boot_installer": "system/bin/frost-install-ksumods.sh",
        },
        "fs_meta_json": str(meta_json_path),
    }
    write_text_lf(meta_dir / "custom_mods_summary.json", json.dumps(summary, indent=2, sort_keys=True) + "\n")

    log_info(
        f"Customizations injected: {unlocked_app_features} app_features, "
        f"{enabled_perms} oplus-features, KSU zip sha256={ksu_zip_sha256[:12]}..., "
        f"fs_meta -> {meta_json_path}"
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inject RealmeUI 3.0 / OxygenOS 12.1 flagship unlocks, frost RROs & KSU WebUI module."
    )
    parser.add_argument(
        "--staging-dir",
        required=True,
        type=Path,
        help="Path to the target staging system rootfs directory.",
    )
    parser.add_argument(
        "--profile",
        default="realmeui3_max",
        help=f"Donor profile name (recommended: {', '.join(SUPPORTED_PROFILES)}).",
    )
    parser.add_argument(
        "--work-dir",
        default=None,
        type=Path,
        help="Optional working directory for RRO APK compilation.",
    )
    parser.add_argument(
        "--skip-rro-compile",
        action="store_true",
        help="Stage RRO XML sources without running aapt2/apksigner binary build.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    inject_customizations(
        staging_dir=args.staging_dir,
        profile=args.profile,
        work_dir=args.work_dir,
        skip_rro_compile=args.skip_rro_compile,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
