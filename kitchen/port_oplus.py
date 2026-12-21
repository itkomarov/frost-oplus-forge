#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Oplus Android 12.1 -> POCO C40 (frost, VNDK 30) Porter
Performs full System-as-Root (SAR) assembly & VNDK 30 vendor bridging:
  1. Copies donor SAR `system` into `--staging-dir` (normalizing flat vs SAR layout).
  2. Flattens `system_ext` -> `system/system_ext` (root symlink `/system_ext -> /system/system_ext`)
     and `product` -> `system/product` (root symlink `/product -> /system/product`).
  3. Merges all 9 Oplus `my_*` partitions (`my_product`, `my_stock`, `my_heytap`, `my_region`,
     `my_bigball`, `my_manifest`, `my_carrier`, `my_company`, `my_engineering`) into `/<my_part>`
     and creates `/mnt/vendor/<my_part>` bind-mount targets.
  4. Harvests non-HAL Oplus userspace framework/RRO items from donor `odm` while strictly
     excluding hardware HALs (`frost` retains stock `/vendor`).
  5. Bridges Android 12 (`SDK 31`) framework to `frost`'s Android 11 (`VNDK 30`) vendor:
     injects `com.android.vndk.v30` APEX from stock `frost` if missing, patches VINTF manifest
     `<vendor-ndk>` to declare version `30`, configures linkerconfig / VNDK 30 properties, and
     strips conflicting donor SoC `fstab.*` / `oplusreserve` first-stage mounts.
  6. Overlays `--hal-dir` (`out/hal_pack`), stamps POCO C40 (`frost`) identity properties while
     preserving RealmeUI 3.0 / OxygenOS 12.1 / ColorOS 12.1 UI flavor properties, and exports
     base + stage metadata via `FsMetadataRegistry.save_json`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from lib.python_common import (  # noqa: E402
    FsMetadataRegistry,
    apply_prop_overrides,
    load_frost_env,
    load_partition_spec,
    log_info,
    log_warn,
    write_text_lf,
)

OPLUS_MY_PARTITIONS: Tuple[str, ...] = (
    "my_product",
    "my_stock",
    "my_heytap",
    "my_region",
    "my_bigball",
    "my_manifest",
    "my_carrier",
    "my_company",
    "my_engineering",
)

SAR_ROOT_DIRS: Tuple[str, ...] = (
    "acct",
    "apex",
    "cache",
    "config",
    "data",
    "debug_ramdisk",
    "dev",
    "linkerconfig",
    "metadata",
    "mnt",
    "mnt/frost_hal",
    "mnt/vendor",
    "odm",
    "oem",
    "postinstall",
    "proc",
    "second_stage_resources",
    "storage",
    "sys",
    "vendor",
)

SAR_DEFAULT_SYMLINKS: Dict[str, str] = {
    "bin": "/system/bin",
    "etc": "/system/etc",
    "init": "/system/bin/init",
    "product": "/system/product",
    "system_ext": "/system/system_ext",
    "sdcard": "/storage/self/primary",
    "d": "/sys/kernel/debug",
    "bugreports": "/data/user_de/0/com.android.shell/files/bugreports",
}

ODM_EXCLUDED_HARDWARE_KEYWORDS: Tuple[str, ...] = (
    "fingerprint",
    "biometrics",
    "camera",
    "sensors",
    "audio",
    "qcom",
    "qualcomm",
    "mtk",
    "mediatek",
    "cutout",
    "heteromorphism",
    "udfps",
    "optical",
)


def load_donor_profile(profile_name: str) -> dict:
    profile_path = FORGE_ROOT / "kitchen" / "profiles" / f"{profile_name}.json"
    if not profile_path.is_file():
        raise FileNotFoundError(f"Donor profile JSON not found: {profile_path}")
    return json.loads(profile_path.read_text(encoding="utf-8"))


def safe_symlink(target: str, link_path: Path, registry: FsMetadataRegistry, rel_key: str) -> None:
    """Creates a POSIX symlink (falling back to metadata-only record on unprivileged Windows)."""
    if link_path.is_symlink() or link_path.is_file():
        link_path.unlink()
    elif link_path.is_dir():
        shutil.rmtree(link_path)

    link_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link_path)
    except OSError as exc:
        if os.name == "nt":
            log_warn(f"Windows symlink fallback recorded in FsMetadataRegistry for {rel_key} -> {target} ({exc})")
        else:
            raise

    registry.register(
        rel_path=rel_key,
        uid=0,
        gid=0,
        mode=0o777,
        selinux_context="u:object_r:system_file:s0",
        symlink_target=target,
    )


def merge_tree(src_dir: Path, dst_dir: Path) -> int:
    """Recursively copies files, directories, and symlinks from src_dir onto dst_dir."""
    copied = 0
    if not src_dir.is_dir():
        return 0
    dst_dir.mkdir(parents=True, exist_ok=True)

    for root, dirs, files in os.walk(src_dir, followlinks=False):
        dirs.sort()
        files.sort()
        rp = Path(root)
        rel_dir = rp.relative_to(src_dir)
        target_dir = dst_dir / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        for dname in dirs:
            sp = rp / dname
            dp = target_dir / dname
            if sp.is_symlink():
                link_to = os.readlink(sp)
                if dp.exists() or dp.is_symlink():
                    if dp.is_dir() and not dp.is_symlink():
                        shutil.rmtree(dp)
                    else:
                        dp.unlink()
                try:
                    os.symlink(link_to, dp)
                except OSError:
                    if os.name != "nt":
                        raise
                copied += 1
            else:
                dp.mkdir(parents=True, exist_ok=True)

        for fname in files:
            sp = rp / fname
            dp = target_dir / fname
            if dp.exists() or dp.is_symlink():
                if dp.is_dir() and not dp.is_symlink():
                    shutil.rmtree(dp)
                else:
                    dp.unlink()
            if sp.is_symlink():
                link_to = os.readlink(sp)
                try:
                    os.symlink(link_to, dp)
                except OSError:
                    if os.name != "nt":
                        raise
            else:
                shutil.copy2(sp, dp, follow_symlinks=False)
            copied += 1

    return copied


# ==============================================================================
# Step 1 & 2: System-as-Root Staging + Flattening system_ext / product / my_*
# ==============================================================================
def stage_donor_sar(
    donor_dir: Path,
    staging_dir: Path,
    registry: FsMetadataRegistry,
) -> Dict[str, int]:
    donor_sys = donor_dir / "system"
    if not donor_sys.is_dir():
        raise FileNotFoundError(f"Donor system directory missing: {donor_sys}")

    if staging_dir.exists():
        log_info(f"Cleaning previous staging rootfs at {staging_dir}...")
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    counts: Dict[str, int] = {}
    is_sar = (donor_sys / "system" / "build.prop").is_file() or (donor_sys / "system" / "bin").is_dir()
    if is_sar:
        log_info("Copying System-as-Root (SAR) donor `system` -> staging...")
        counts["system"] = merge_tree(donor_sys, staging_dir)
    else:
        log_info("Normalizing flat donor `system` into System-as-Root layout...")
        counts["system"] = merge_tree(donor_sys, staging_dir / "system")

    for rdir in SAR_ROOT_DIRS:
        dpath = staging_dir / rdir
        if not dpath.is_symlink():
            dpath.mkdir(parents=True, exist_ok=True)
        ctx = "u:object_r:mnt_vendor_file:s0" if rdir.startswith("mnt/vendor") else "u:object_r:rootfs:s0"
        registry.register(rdir, uid=0, gid=0, mode=0o755, selinux_context=ctx)

    # Flatten donor system_ext -> system/system_ext + symlink /system_ext
    sys_ext_dst = staging_dir / "system" / "system_ext"
    if sys_ext_dst.is_symlink():
        sys_ext_dst.unlink()
    sys_ext_dst.mkdir(parents=True, exist_ok=True)
    if (donor_dir / "system_ext").is_dir():
        log_info("Flattening donor `system_ext` -> `system/system_ext`...")
        counts["system_ext"] = merge_tree(donor_dir / "system_ext", sys_ext_dst)
    safe_symlink("/system/system_ext", staging_dir / "system_ext", registry, "system_ext")

    # Flatten donor product -> system/product + symlink /product
    prod_dst = staging_dir / "system" / "product"
    if prod_dst.is_symlink():
        prod_dst.unlink()
    prod_dst.mkdir(parents=True, exist_ok=True)
    if (donor_dir / "product").is_dir():
        log_info("Flattening donor `product` -> `system/product`...")
        counts["product"] = merge_tree(donor_dir / "product", prod_dst)
    safe_symlink("/system/product", staging_dir / "product", registry, "product")

    # Ensure standard SAR root symlinks if missing
    for link_name, link_target in SAR_DEFAULT_SYMLINKS.items():
        if link_name in ("product", "system_ext"):
            continue
        lp = staging_dir / link_name
        if not lp.exists() and not lp.is_symlink():
            safe_symlink(link_target, lp, registry, link_name)

    # Flatten all Oplus my_* partitions into /<my_part> + /mnt/vendor/<my_part>
    for my_part in OPLUS_MY_PARTITIONS:
        root_my = staging_dir / my_part
        if root_my.is_symlink():
            root_my.unlink()
        root_my.mkdir(parents=True, exist_ok=True)
        registry.register(my_part, uid=0, gid=0, mode=0o755, selinux_context="u:object_r:system_file:s0")

        mnt_my = staging_dir / "mnt" / "vendor" / my_part
        if mnt_my.is_symlink():
            mnt_my.unlink()
        mnt_my.mkdir(parents=True, exist_ok=True)
        registry.register(
            f"mnt/vendor/{my_part}",
            uid=0,
            gid=0,
            mode=0o755,
            selinux_context="u:object_r:mnt_vendor_file:s0",
        )

        src_my = donor_dir / my_part
        if src_my.is_dir():
            log_info(f"Merging Oplus partition `{my_part}` -> `/{my_part}`...")
            counts[my_part] = merge_tree(src_my, root_my)
        else:
            counts[my_part] = 0

    return counts


# ==============================================================================
# Step 3: Harvest Non-HAL Oplus Userspace Items from Donor `odm`
# ==============================================================================
def harvest_oplus_odm_userspace(
    donor_dir: Path,
    staging_dir: Path,
    registry: FsMetadataRegistry,
) -> int:
    """
    Harvests ONLY Oplus userspace framework, theme RROs, and feature XMLs from
    donor `odm`. Strictly skips all hardware HAL binaries, .so libraries, VINTF,
    audio/sensor/camera configs, and init scripts so stock frost /vendor is pure.
    """
    odm_src = donor_dir / "odm"
    if not odm_src.is_dir():
        return 0

    harvested = 0
    odm_oplus_dst = staging_dir / "system" / "odm_oplus"
    odm_oplus_dst.mkdir(parents=True, exist_ok=True)
    registry.register("system/odm_oplus", uid=0, gid=0, mode=0o755)

    # 1. Pure Oplus UI/theme RRO overlays (excluding hardware/SoC overlays)
    for ov_dir_name in ("overlay", "app/overlay"):
        ov_src = odm_src / ov_dir_name
        if not ov_src.is_dir():
            continue
        for apk in sorted(ov_src.rglob("*.apk")):
            low = apk.name.lower()
            if any(hw_kw in low for hw_kw in ODM_EXCLUDED_HARDWARE_KEYWORDS):
                continue
            dst_a = odm_oplus_dst / "overlay" / apk.name
            dst_b = staging_dir / "system" / "product" / "overlay" / apk.name
            dst_a.parent.mkdir(parents=True, exist_ok=True)
            dst_b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(apk, dst_a)
            shutil.copy2(apk, dst_b)
            registry.register(f"system/odm_oplus/overlay/{apk.name}", mode=0o644)
            registry.register(f"system/product/overlay/{apk.name}", mode=0o644)
            harvested += 1

    # 2. Pure Java framework JARs in odm/framework
    fw_src = odm_src / "framework"
    if fw_src.is_dir():
        for jar in sorted(fw_src.glob("*.jar")):
            dst_jar = odm_oplus_dst / "framework" / jar.name
            dst_jar.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(jar, dst_jar)
            registry.register(f"system/odm_oplus/framework/{jar.name}", mode=0o644)
            harvested += 1

    # 3. Oplus feature XMLs (etc/extension/*.xml and etc/permissions/*oplus*.xml)
    for sub in ("etc/extension", "etc/permissions"):
        xml_src = odm_src / sub
        if not xml_src.is_dir():
            continue
        for xml_file in sorted(xml_src.glob("*.xml")):
            low = xml_file.name.lower()
            if "oplus" not in low and "realme" not in low and "feature" not in low:
                continue
            if any(hw_kw in low for hw_kw in ODM_EXCLUDED_HARDWARE_KEYWORDS):
                continue
            dst_xml = odm_oplus_dst / sub / xml_file.name
            dst_my_prod = staging_dir / "my_product" / sub / xml_file.name
            dst_xml.parent.mkdir(parents=True, exist_ok=True)
            dst_my_prod.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(xml_file, dst_xml)
            if not dst_my_prod.exists():
                shutil.copy2(xml_file, dst_my_prod)
                registry.register(f"my_product/{sub}/{xml_file.name}", mode=0o644)
            registry.register(f"system/odm_oplus/{sub}/{xml_file.name}", mode=0o644)
            harvested += 1

    # Keep root /odm clean as empty mountpoint for stock vendor
    odm_mount = staging_dir / "odm"
    if odm_mount.is_dir() and not odm_mount.is_symlink():
        for child in list(odm_mount.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()

    log_info(f"Harvested {harvested} non-HAL Oplus userspace items from donor `odm`.")
    return harvested


# ==============================================================================
# Step 4: VNDK 30 Bridge (APEX v30, VINTF, Linkerconfig, First-Stage Fstab)
# ==============================================================================
def inject_vndk30_apex(
    stock_dir: Path,
    staging_dir: Path,
    registry: FsMetadataRegistry,
) -> str:
    apex_dir = staging_dir / "system" / "system_ext" / "apex"
    apex_dir.mkdir(parents=True, exist_ok=True)

    existing = list(apex_dir.glob("com.android.vndk.v30*")) + list(
        (staging_dir / "system" / "apex").glob("com.android.vndk.v30*")
    )
    if existing:
        log_info(f"Donor already contains VNDK 30 APEX: {existing[0].name}")
        return f"donor:{existing[0].name}"

    search_roots = [
        stock_dir / "system_ext" / "apex",
        stock_dir / "system" / "system" / "system_ext" / "apex",
        stock_dir / "system" / "system_ext" / "apex",
        stock_dir / "system" / "system" / "apex",
        stock_dir / "system" / "apex",
    ]

    for sroot in search_roots:
        if not sroot.is_dir():
            continue
        for cand in sorted(sroot.glob("com.android.vndk.v30*")):
            dst = apex_dir / cand.name
            log_info(f"Injecting stock frost VNDK 30 APEX `{cand}` -> `{dst}`...")
            if cand.is_dir():
                merge_tree(cand, dst)
                for p in sorted(dst.rglob("*")):
                    rel = p.relative_to(staging_dir).as_posix()
                    mode = 0o755 if p.is_dir() else 0o644
                    registry.register(rel, uid=0, gid=0, mode=mode)
            else:
                shutil.copy2(cand, dst)
                registry.register(dst.relative_to(staging_dir).as_posix(), uid=0, gid=0, mode=0o644)
            return f"stock:{cand.name}"

    log_warn("com.android.vndk.v30 APEX not found in donor or stock tree; check stock extraction.")
    return "missing"


def patch_vintf_for_vndk30(staging_dir: Path, registry: FsMetadataRegistry) -> int:
    """Ensures framework VINTF manifests explicitly accept vendor-ndk version 30."""
    patched = 0
    manifest_candidates = [
        staging_dir / "system" / "etc" / "vintf" / "manifest.xml",
        staging_dir / "system" / "system_ext" / "etc" / "vintf" / "manifest.xml",
    ]
    vndk30_block = "    <vendor-ndk>\n        <version>30</version>\n    </vendor-ndk>\n"

    for mf in manifest_candidates:
        if not mf.is_file():
            continue
        text = mf.read_text(encoding="utf-8", errors="replace")
        if re.search(r"<vendor-ndk>\s*<version>\s*30\s*</version>", text):
            continue
        if "</manifest>" in text:
            updated = text.replace("</manifest>", f"{vndk30_block}</manifest>", 1)
            write_text_lf(mf, updated)
            registry.register(mf.relative_to(staging_dir).as_posix(), uid=0, gid=0, mode=0o644)
            patched += 1

    return patched


def clean_donor_fstabs_and_mounts(staging_dir: Path, registry: FsMetadataRegistry) -> int:
    """
    Removes conflicting donor Qualcomm/MTK system fstabs and neutralizes donor
    init mount lines waiting on non-existent oplusreserve / logical my_* blocks.
    """
    cleaned = 0
    etc_roots = [
        staging_dir / "system" / "etc",
        staging_dir / "system" / "system_ext" / "etc",
        staging_dir / "system" / "product" / "etc",
    ] + [staging_dir / mp / "etc" for mp in OPLUS_MY_PARTITIONS]

    for eroot in etc_roots:
        if not eroot.is_dir():
            continue
        for fstab in sorted(eroot.glob("fstab.*")):
            if fstab.name == "fstab.postinstall":
                continue
            # Donor hardware fstabs in system conflict with frost's stock vendor fstab.jr510
            log_info(f"Removing conflicting donor fstab: {fstab.relative_to(staging_dir)}")
            fstab.unlink()
            cleaned += 1

    # Sanitize donor init/*.rc lines that block boot waiting for oplusreserve2 / op2
    blocking_tokens = (
        "/by-name/oplusreserve",
        "/by-name/op2",
        "mount ext4 /dev/block/bootdevice/by-name/oplusreserve",
        "wait /dev/block/bootdevice/by-name/oplusreserve",
    )
    init_dirs = [
        staging_dir / "system" / "etc" / "init",
        staging_dir / "system" / "system_ext" / "etc" / "init",
        staging_dir / "system" / "product" / "etc" / "init",
    ]
    for idir in init_dirs:
        if not idir.is_dir():
            continue
        for rc_file in sorted(idir.glob("*.rc")):
            if rc_file.name.startswith("init.frost."):
                continue
            raw = rc_file.read_text(encoding="utf-8", errors="replace")
            if not any(tok in raw for tok in blocking_tokens):
                continue
            out_lines: List[str] = []
            changed = False
            for ln in raw.splitlines():
                stripped = ln.strip()
                if not stripped.startswith("#") and any(tok in stripped for tok in blocking_tokens):
                    out_lines.append(f"    # [frost-forge disabled donor block wait] {stripped}")
                    changed = True
                else:
                    out_lines.append(ln)
            if changed:
                write_text_lf(rc_file, "\n".join(out_lines) + "\n")
                registry.register(rc_file.relative_to(staging_dir).as_posix(), uid=0, gid=0, mode=0o644)
                cleaned += 1

    # Write VNDK 30 linkerconfig & namespace compatibility init hook
    bridge_rc = staging_dir / "system" / "etc" / "init" / "init.frost.vndk30_bridge.rc"
    bridge_rc_content = """# FROST-FORGE: Android 12 (SDK 31) <-> Stock Frost Vendor (VNDK 30) Bridge
on early-init
    mkdir /linkerconfig 0755 root root
    mkdir /mnt/frost_hal 0755 root root

on post-fs
    setprop ro.vndk.version 30
    setprop ro.product.vndk.version 30
"""
    write_text_lf(bridge_rc, bridge_rc_content)
    registry.register("system/etc/init/init.frost.vndk30_bridge.rc", uid=0, gid=0, mode=0o644)
    return cleaned


# ==============================================================================
# Step 5: Overlay Frost HAL Pack & Stamp Build Properties
# ==============================================================================
def overlay_hal_pack(
    hal_dir: Path,
    staging_dir: Path,
    registry: FsMetadataRegistry,
) -> int:
    if not hal_dir.is_dir():
        log_warn(f"HAL pack directory {hal_dir} not found; skipping HAL overlay.")
        return 0

    overlaid = 0
    for root, dirs, files in os.walk(hal_dir, followlinks=False):
        dirs.sort()
        files.sort()
        rp = Path(root)
        rel_dir = rp.relative_to(hal_dir)

        for dname in dirs:
            if rel_dir == Path(".") and dname == "meta":
                continue
            dp = staging_dir / rel_dir / dname
            dp.mkdir(parents=True, exist_ok=True)
            registry.register((rel_dir / dname).as_posix(), uid=0, gid=0, mode=0o755)

        for fname in files:
            if rel_dir == Path(".") and fname == "hal_pack_manifest.json":
                meta_dst = staging_dir.parent / "meta" / "hal_pack_manifest.json"
                meta_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(rp / fname, meta_dst)
                continue
            if fname.endswith("_fs_meta.json"):
                meta_dst = staging_dir.parent / "meta" / fname
                meta_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(rp / fname, meta_dst)
                continue

            sp = rp / fname
            rel_path = (rel_dir / fname).as_posix()
            dp = staging_dir / rel_path
            dp.parent.mkdir(parents=True, exist_ok=True)
            if sp.is_symlink():
                safe_symlink(os.readlink(sp), dp, registry, rel_path)
            else:
                shutil.copy2(sp, dp, follow_symlinks=False)
                in_bin = "/bin/" in f"/{rel_path}" or rel_path.endswith(".sh")
                if in_bin:
                    registry.register_executable(rel_path, selinux_context="u:object_r:system_file:s0")
                elif "/etc/selinux/" in f"/{rel_path}" and rel_path.endswith(".cil"):
                    registry.register(rel_path, uid=0, gid=0, mode=0o644, selinux_context="u:object_r:sepolicy_file:s0")
                else:
                    registry.register(rel_path, uid=0, gid=0, mode=0o644, selinux_context="u:object_r:system_file:s0")
            overlaid += 1

    log_info(f"Overlaid {overlaid} files from frost HAL pack ({hal_dir}).")
    return overlaid


def stamp_frost_and_oplus_props(
    staging_dir: Path,
    profile: dict,
    frost_env: Dict[str, str],
    registry: FsMetadataRegistry,
) -> int:
    bp_cfg = profile.get("build_prop_overrides", {})
    vndk_props: Dict[str, str] = dict(profile.get("vndk_bridge", {}).get("bridge_props", {}))
    common_id: Dict[str, str] = dict(bp_cfg.get("common_identity", {}))
    ui_props: Dict[str, str] = dict(bp_cfg.get("ui_flavor_props", {}))
    delete_keys: List[str] = list(bp_cfg.get("delete_keys", []))
    namespaces: List[str] = list(bp_cfg.get("partition_identity_namespaces", ["system", "system_ext", "product", "odm"]))

    # Enforce master frost.env hardware parameters
    common_id.setdefault("ro.product.device", frost_env.get("DEVICE_CODENAME", "frost"))
    common_id.setdefault("ro.product.model", frost_env.get("DEVICE_MODEL", "POCO C40"))
    common_id.setdefault("ro.product.brand", frost_env.get("DEVICE_BRAND", "POCO"))
    common_id.setdefault("ro.product.manufacturer", frost_env.get("DEVICE_MANUFACTURER", "Xiaomi"))
    common_id.setdefault("ro.sf.lcd_density", frost_env.get("DISPLAY_DENSITY", "320"))

    ns_props: Dict[str, str] = {}
    for ns in namespaces:
        ns_props[f"ro.product.{ns}.device"] = common_id["ro.product.device"]
        ns_props[f"ro.product.{ns}.model"] = common_id["ro.product.model"]
        ns_props[f"ro.product.{ns}.brand"] = common_id["ro.product.brand"]
        ns_props[f"ro.product.{ns}.manufacturer"] = common_id["ro.product.manufacturer"]
        ns_props[f"ro.product.{ns}.marketname"] = common_id.get("ro.product.marketname", common_id["ro.product.model"])
        ns_props[f"ro.product.{ns}.name"] = common_id.get("ro.product.name", "frost_global")

    merged_overrides: Dict[str, str] = {}
    merged_overrides.update(vndk_props)
    merged_overrides.update(common_id)
    merged_overrides.update(ns_props)
    merged_overrides.update(ui_props)

    prop_targets: List[Path] = [
        staging_dir / "system" / "build.prop",
    ]

    for sub_part in ("system_ext", "product"):
        etc_bp = staging_dir / "system" / sub_part / "etc" / "build.prop"
        root_bp = staging_dir / "system" / sub_part / "build.prop"
        if root_bp.exists() and not etc_bp.exists():
            prop_targets.append(root_bp)
        else:
            prop_targets.append(etc_bp)

    for my_part in OPLUS_MY_PARTITIONS:
        my_bp = staging_dir / my_part / "build.prop"
        my_etc_bp = staging_dir / my_part / "etc" / "build.prop"
        if my_bp.exists() or my_part in ("my_product", "my_manifest", "my_region", "my_stock"):
            prop_targets.append(my_bp)
        if my_etc_bp.exists():
            prop_targets.append(my_etc_bp)

    total_changes = 0
    seen_realpaths: Set[Path] = set()
    for prop_path in prop_targets:
        resolved = prop_path.resolve() if prop_path.exists() else prop_path
        if resolved in seen_realpaths:
            continue
        seen_realpaths.add(resolved)
        total_changes += apply_prop_overrides(
            prop_file=prop_path,
            overrides=merged_overrides,
            delete_keys=delete_keys,
            banner=f"FROST-FORGE PORT ({profile.get('profile_id', 'oplus')})",
        )
        registry.register(prop_path.relative_to(staging_dir).as_posix(), uid=0, gid=0, mode=0o600)

    log_info(f"Stamped {total_changes} property updates across {len(seen_realpaths)} build.prop files.")
    return total_changes


# ==============================================================================
# Step 6: Export Base Remapped Metadata + Stage FsMetadataRegistry
# ==============================================================================
def export_base_donor_metadata(donor_dir: Path, staging_dir: Path, meta_out_dir: Path) -> Tuple[int, int]:
    """
    Merges and remaps donor `<donor>/meta/<part>_fs_config` & `<part>_file_contexts`
    to match the flattened SAR hierarchy (`system_ext` -> `system/system_ext`,
    `product` -> `system/product`, `my_*` -> `<my_part>`).
    """
    donor_meta = donor_dir / "meta"
    meta_out_dir.mkdir(parents=True, exist_ok=True)

    remap_prefixes: Dict[str, str] = {
        "system": "",
        "system_ext": "system/system_ext",
        "product": "system/product",
    }
    for mp in OPLUS_MY_PARTITIONS:
        remap_prefixes[mp] = mp

    fs_map: Dict[str, str] = {"/": "/ 0 0 0755"}
    fc_lines: List[str] = ["/ u:object_r:rootfs:s0"]
    seen_fc: Set[str] = set(fc_lines)

    if donor_meta.is_dir():
        for part, target_prefix in remap_prefixes.items():
            fsc = donor_meta / f"{part}_fs_config"
            if fsc.is_file():
                for raw in fsc.read_text(encoding="utf-8", errors="replace").splitlines():
                    ln = raw.strip()
                    if not ln or ln.startswith("#"):
                        continue
                    tokens = ln.split(None, 1)
                    if len(tokens) < 2:
                        continue
                    orig_p, rest = tokens[0], tokens[1]
                    if orig_p == "/":
                        if not target_prefix:
                            fs_map["/"] = f"/ {rest}"
                        else:
                            fs_map[target_prefix] = f"{target_prefix} {rest}"
                        continue
                    rel = orig_p.strip("/")
                    if part != "system" and rel.startswith(f"{part}/"):
                        rel = rel[len(part) + 1 :]
                    elif part != "system" and rel == part:
                        rel = ""
                    new_p = f"{target_prefix}/{rel}".strip("/") if target_prefix else rel
                    if new_p:
                        fs_map[new_p] = f"{new_p} {rest}"

            fc = donor_meta / f"{part}_file_contexts"
            if fc.is_file():
                for raw in fc.read_text(encoding="utf-8", errors="replace").splitlines():
                    ln = raw.strip()
                    if not ln or ln.startswith("#"):
                        continue
                    tokens = ln.split(None, 1)
                    if len(tokens) < 2:
                        continue
                    pat, ctx = tokens[0], tokens[1]
                    if part in ("system_ext", "product") and pat.startswith(f"/{part}"):
                        pat = f"/system{pat}"
                    rewritten = f"{pat} {ctx}"
                    if rewritten not in seen_fc:
                        seen_fc.add(rewritten)
                        fc_lines.append(rewritten)

    # Ensure every file/dir/symlink currently in staging_dir has a baseline fs_config entry
    for root, dirs, files in os.walk(staging_dir, followlinks=False):
        dirs.sort()
        files.sort()
        rp = Path(root)
        for item in [rp / d for d in dirs] + [rp / f for f in files]:
            rel = item.relative_to(staging_dir).as_posix()
            if rel in fs_map:
                continue
            st = item.lstat()
            is_link = stat.S_ISLNK(st.st_mode)
            is_dir = stat.S_ISDIR(st.st_mode)
            in_bin = "/bin/" in f"/{rel}/" or rel.startswith("system/bin/")
            gid = 2000 if (in_bin and not is_link) else 0
            if is_link:
                link_t = os.readlink(item)
                fs_map[rel] = f"{rel} 0 0 0777 {link_t}"
            elif is_dir:
                fs_map[rel] = f"{rel} 0 {gid} 0755"
            elif in_bin or rel.endswith(".sh") or (st.st_mode & 0o111):
                fs_map[rel] = f"{rel} 0 {gid} 0755"
            else:
                fs_map[rel] = f"{rel} 0 0 0644"

    sorted_fs = [fs_map["/"]] + [fs_map[k] for k in sorted(k for k in fs_map if k != "/")]
    write_text_lf(meta_out_dir / "base_fs_config", "\n".join(sorted_fs) + "\n")
    write_text_lf(meta_out_dir / "base_file_contexts", "\n".join(fc_lines) + "\n")
    return len(sorted_fs), len(fc_lines)


def port_oplus_to_frost(
    stock_dir: Path,
    donor_dir: Path,
    staging_dir: Path,
    hal_dir: Path,
    profile_name: str,
) -> dict:
    frost_env = load_frost_env()
    _part_spec = load_partition_spec()
    profile = load_donor_profile(profile_name)
    registry = FsMetadataRegistry()

    partition_counts = stage_donor_sar(donor_dir, staging_dir, registry)
    odm_harvested = harvest_oplus_odm_userspace(donor_dir, staging_dir, registry)
    vndk_apex_status = inject_vndk30_apex(stock_dir, staging_dir, registry)
    vintf_patched = patch_vintf_for_vndk30(staging_dir, registry)
    fstab_cleaned = clean_donor_fstabs_and_mounts(staging_dir, registry)
    hal_overlaid = overlay_hal_pack(hal_dir, staging_dir, registry)
    prop_updates = stamp_frost_and_oplus_props(staging_dir, profile, frost_env, registry)

    meta_dir = staging_dir.parent / "meta"
    base_fs_count, base_fc_count = export_base_donor_metadata(donor_dir, staging_dir, meta_dir)
    meta_json_path = registry.save_json(meta_dir, "port_oplus_fs_meta.json")

    report = {
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "profile": profile_name,
        "ui_flavor": profile.get("ui_flavor"),
        "target_vndk": frost_env.get("TARGET_VNDK_VERSION", "30"),
        "partition_file_counts": partition_counts,
        "odm_userspace_harvested": odm_harvested,
        "vndk30_apex_source": vndk_apex_status,
        "vintf_manifests_patched": vintf_patched,
        "donor_fstabs_and_init_cleaned": fstab_cleaned,
        "hal_pack_files_overlaid": hal_overlaid,
        "build_prop_updates": prop_updates,
        "base_fs_config_entries": base_fs_count,
        "base_file_contexts_entries": base_fc_count,
        "stage_fs_meta": str(meta_json_path),
    }
    write_text_lf(meta_dir / "port_report.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
    log_info(f"Oplus -> frost port stage complete ({profile_name}). Metadata saved to {meta_dir}")
    return report


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Port Oplus Android 12.1 donor ROM onto POCO C40 (frost, VNDK 30).")
    parser.add_argument("--stock-dir", required=True, type=Path, help="Extracted stock frost firmware directory")
    parser.add_argument("--donor-dir", required=True, type=Path, help="Extracted donor Oplus firmware directory")
    parser.add_argument("--staging-dir", required=True, type=Path, help="Target System-as-Root staging directory")
    parser.add_argument("--hal-dir", required=True, type=Path, help="Assembled frost HAL pack directory")
    parser.add_argument("--profile", default="realmeui3_max", help="Donor profile JSON name")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    port_oplus_to_frost(
        stock_dir=args.stock_dir,
        donor_dir=args.donor_dir,
        staging_dir=args.staging_dir,
        hal_dir=args.hal_dir,
        profile_name=args.profile,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
