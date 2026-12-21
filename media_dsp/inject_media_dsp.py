#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Media Codec, Audio DSP & Camera2 HAL3 Injector
Target : Xiaomi POCO C40 (frost / JLQ JR510 + SIA81xx Smart Amp + Mali-G52 MC1)

Stages hardware-calibrated CCodec/OMX performance hints, crash-free AOSP software
audio effects compatible with Oplus RealSound/Dirac UI, SIA81xx & Bluetooth HD
audio properties, and Camera2 HAL3 sensor overrides into the ROM staging rootfs.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

MODULE_DIR = Path(__file__).resolve().parent
FORGE_ROOT = MODULE_DIR.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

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

CODEC_PROP_PATH = MODULE_DIR / "codecs" / "codec_hw_bridge.prop"
CODEC_XML_PATH = MODULE_DIR / "codecs" / "media_codecs_performance_frost.xml"
AUDIO_PROP_PATH = MODULE_DIR / "audio" / "audio_dsp_frost.prop"
AUDIO_XML_PATH = MODULE_DIR / "audio" / "audio_effects_compat.xml"
CAMERA_PROP_PATH = MODULE_DIR / "camera" / "camera2_frost.prop"

# Missing vendor DSP shared libraries found in Oplus/Qualcomm/MTK donor ROMs that
# cause audioserver / EffectsFactory crash loops on POCO C40 stock /vendor.
BROKEN_VENDOR_DSP_TOKENS: Tuple[str, ...] = (
    "liboplus_dirac.so",
    "liboplus_dolby",
    "libdolby_dap.so",
    "libswdap.so",
    "libhwdap.so",
    "libqcbassboost.so",
    "libqcvirt.so",
    "libqcreverb.so",
    "libmisoundfx.so",
    "libdirac.so",
    "/odm/lib/soundfx/",
    "/odm/lib64/soundfx/",
)

# Donor build.prop keys removed so they cannot override frost hardware bridges.
CONFLICTING_DONOR_PROP_KEYS: Tuple[str, ...] = (
    "debug.stagefright.ccodec_force_c2",
    "persist.vendor.audio.dolby.ds2.enabled",
    "ro.vendor.dolby.dax.version",
    "oplus.dolby.effect.support",
    "ro.oplus.display.osie.video",
    "ro.oplus.camera.heic_10bit_encode",
    "persist.oplus.camera.aps.algo",
    "persist.vendor.btstack.enable.splita2dp",
    "persist.vendor.btstack.a2dp_offload_cap",
)

# Candidate donor directories scanned for conflicting DSP / codec configs.
DONOR_DSP_SCAN_DIRS: Tuple[str, ...] = (
    "system/etc",
    "system/product/etc",
    "system/system_ext/etc",
    "system/odm_oplus/etc",
    "my_product/etc",
    "my_stock/etc",
    "my_heytap/etc",
    "my_region/etc",
)

# Standalone Oplus/legacy config filenames renamed to *.oplus.bak if present so
# Android EffectsFactory / MediaCodecsXmlParser uses our staged compat XMLs.
CONFLICTING_DSP_FILENAMES: Tuple[str, ...] = (
    "audio_effects.conf",
    "audio_effects_oplus.xml",
    "oplus_audio_effects.xml",
    "audio_effects_dolby.xml",
    "dax-default.xml",
    "media_codecs_performance_oplus.xml",
    "media_codecs_performance_qti.xml",
)


def validate_xml_asset(xml_path: Path) -> str:
    if not xml_path.is_file():
        raise FileNotFoundError(f"Missing required XML asset: {xml_path}")
    raw = xml_path.read_text(encoding="utf-8")
    root = ET.fromstring(raw)
    return root.tag


def build_profile_prop_map(profile: str) -> Dict[str, str]:
    merged: Dict[str, str] = {}
    for prop_path in (CODEC_PROP_PATH, AUDIO_PROP_PATH, CAMERA_PROP_PATH):
        if not prop_path.is_file():
            raise FileNotFoundError(f"Missing required prop asset: {prop_path}")
        lines = prop_path.read_text(encoding="utf-8").splitlines()
        merged.update(parse_prop_lines(lines))

    norm_profile = profile.strip().lower()
    if norm_profile == "oxygenos12_clean":
        # OxygenOS 12.1 (OnePlus 8T/9R donors) checks OnePlus-prefixed Dirac/Camera props
        merged["ro.oneplus.audio.dirac.support"] = "true"
        merged["ro.oneplus.audio.dolby.support"] = "false"
        merged["ro.oneplus.camera.aps.support"] = "0"
    elif norm_profile in ("realmeui3_max", "coloros12_full"):
        merged["ro.oplus.audio.effect.type"] = "dirac"
        merged["persist.sys.oplus.realsound.sw_fallback"] = "true"

    merged["ro.frost.media_dsp.profile"] = profile
    return merged


def _register_parent_dirs(
    registry: FsMetadataRegistry, staging_dir: Path, target_path: Path
) -> None:
    rel = target_path.relative_to(staging_dir)
    parts = rel.parts[:-1]
    accum = Path()
    for part in parts:
        accum = accum / part
        registry.register(
            accum.as_posix(),
            uid=0,
            gid=0,
            mode=0o755,
            selinux_context="u:object_r:system_file:s0",
        )


def _archive_backup(staging_dir: Path, src_file: Path, backup_root: Path) -> str:
    rel = src_file.relative_to(staging_dir).as_posix()
    dest = backup_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_file, dest)
    return rel


def _neutralize_conflicting_donor_configs(
    staging_dir: Path,
    backup_root: Path,
    registry: FsMetadataRegistry,
    managed_targets: Set[str],
) -> List[Dict[str, str]]:
    backed_up: List[Dict[str, str]] = []

    for rel_dir in DONOR_DSP_SCAN_DIRS:
        scan_dir = staging_dir / rel_dir
        if not scan_dir.is_dir():
            continue

        for candidate in sorted(scan_dir.rglob("*")):
            if not candidate.is_file():
                continue
            if candidate.name.endswith(".bak"):
                continue

            rel_posix = candidate.relative_to(staging_dir).as_posix()
            if rel_posix in managed_targets:
                # Managed targets are backed up right before replacement if they exist
                continue

            is_named_conflict = candidate.name in CONFLICTING_DSP_FILENAMES
            has_broken_blob_ref = False
            if candidate.suffix.lower() in (".xml", ".conf"):
                content = candidate.read_text(encoding="utf-8", errors="ignore")
                if any(tok in content for tok in BROKEN_VENDOR_DSP_TOKENS):
                    if "audio_effect" in candidate.name.lower() or "dolby" in candidate.name.lower():
                        has_broken_blob_ref = True

            if is_named_conflict or has_broken_blob_ref:
                _archive_backup(staging_dir, candidate, backup_root)
                bak_target = candidate.with_name(candidate.name + ".oplus.bak")
                if bak_target.exists():
                    bak_target.unlink()
                candidate.rename(bak_target)
                bak_rel = bak_target.relative_to(staging_dir).as_posix()
                _register_parent_dirs(registry, staging_dir, bak_target)
                registry.register(
                    bak_rel,
                    uid=0,
                    gid=0,
                    mode=0o644,
                    selinux_context="u:object_r:system_file:s0",
                )
                backed_up.append(
                    {
                        "original_rel_path": rel_posix,
                        "action": "renamed_to_bak",
                        "backup_rel_path": bak_rel,
                    }
                )
                log_info(f"Neutralized conflicting donor DSP/codec config: {rel_posix} -> {bak_rel}")

    return backed_up


def inject_media_dsp(
    staging_dir: Path,
    profile: Optional[str] = None,
    report_out: Optional[Path] = None,
) -> Dict[str, object]:
    staging_dir = staging_dir.resolve()
    staging_dir.mkdir(parents=True, exist_ok=True)

    frost_env = load_frost_env()
    active_profile = profile or frost_env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max")

    codec_root_tag = validate_xml_asset(CODEC_XML_PATH)
    audio_root_tag = validate_xml_asset(AUDIO_XML_PATH)
    log_info(
        f"Validated XML assets (codec={codec_root_tag}, audio={audio_root_tag}) for profile '{active_profile}'"
    )

    meta_dir = staging_dir.parent / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    backup_root = meta_dir / "media_dsp_backups"

    registry = FsMetadataRegistry()

    codec_targets: List[str] = [
        "system/etc/media_codecs_performance_frost.xml",
        "system/etc/media_codecs_performance.xml",
        "system/product/etc/media_codecs_performance.xml",
        "my_product/etc/media_codecs_performance.xml",
    ]
    audio_targets: List[str] = [
        "system/etc/audio_effects_compat.xml",
        "system/etc/audio_effects.xml",
        "system/product/etc/audio_effects.xml",
        "my_product/etc/audio_effects.xml",
    ]
    managed_set: Set[str] = set(codec_targets) | set(audio_targets)

    backed_up_configs = _neutralize_conflicting_donor_configs(
        staging_dir=staging_dir,
        backup_root=backup_root,
        registry=registry,
        managed_targets=managed_set,
    )

    codec_xml_text = CODEC_XML_PATH.read_text(encoding="utf-8")
    audio_xml_text = AUDIO_XML_PATH.read_text(encoding="utf-8")

    staged_files: List[Dict[str, str]] = []

    for rel_target, xml_payload in (
        *[(t, codec_xml_text) for t in codec_targets],
        *[(t, audio_xml_text) for t in audio_targets],
    ):
        dest_path = staging_dir / rel_target
        if dest_path.is_file():
            existing_text = dest_path.read_text(encoding="utf-8", errors="ignore")
            if existing_text != xml_payload:
                _archive_backup(staging_dir, dest_path, backup_root)
                backed_up_configs.append(
                    {
                        "original_rel_path": rel_target,
                        "action": "archived_before_replace",
                        "backup_rel_path": f"meta/media_dsp_backups/{rel_target}",
                    }
                )
        write_text_lf(dest_path, xml_payload)
        _register_parent_dirs(registry, staging_dir, dest_path)
        registry.register(
            rel_target,
            uid=0,
            gid=0,
            mode=0o644,
            selinux_context="u:object_r:system_file:s0",
        )
        staged_files.append(
            {
                "rel_path": rel_target,
                "sha256": sha256_file(dest_path),
            }
        )

    prop_overrides = build_profile_prop_map(active_profile)

    # Apply overrides across system, product, and my_product build.prop files so
    # higher-precedence Oplus partitions never shadow frost codec/audio/camera keys.
    prop_targets: List[str] = [
        "system/build.prop",
        "system/product/etc/build.prop",
        "my_product/build.prop",
    ]
    for optional_prop in (
        "system/product/build.prop",
        "system/system_ext/etc/build.prop",
        "system/system_ext/build.prop",
    ):
        if (staging_dir / optional_prop).is_file():
            prop_targets.append(optional_prop)

    prop_results: Dict[str, int] = {}
    for rel_prop in prop_targets:
        prop_file = staging_dir / rel_prop
        changes = apply_prop_overrides(
            prop_file=prop_file,
            overrides=prop_overrides,
            delete_keys=CONFLICTING_DONOR_PROP_KEYS,
            banner="FROST-FORGE MEDIA-DSP-CAMERA2 PACK",
        )
        _register_parent_dirs(registry, staging_dir, prop_file)
        registry.register(
            rel_prop,
            uid=0,
            gid=0,
            mode=0o644,
            selinux_context="u:object_r:system_file:s0",
        )
        prop_results[rel_prop] = changes
        log_info(f"Patched {rel_prop} ({changes} key updates/insertions/removals)")

    fs_meta_path = registry.save_json(meta_dir, "media_dsp_fs_meta.json")
    log_info(f"Saved filesystem & SELinux metadata -> {fs_meta_path}")

    default_meta_report = meta_dir / "media_dsp_report.json"
    default_work_report = staging_dir.parent / "media_dsp_report.json"

    if default_meta_report.is_file():
        try:
            prev = json.loads(default_meta_report.read_text(encoding="utf-8"))
            seen_orig = {item["original_rel_path"] for item in backed_up_configs}
            for prev_item in prev.get("backed_up_configs", []):
                if isinstance(prev_item, dict) and prev_item.get("original_rel_path") not in seen_orig:
                    backed_up_configs.append(prev_item)
                    seen_orig.add(prev_item["original_rel_path"])
        except Exception:
            pass

    report: Dict[str, object] = {
        "stage": "media_dsp",
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "soc": frost_env.get("SOC_PLATFORM", "jr510"),
        "vndk_version": frost_env.get("TARGET_VNDK_VERSION", "30"),
        "profile": active_profile,
        "total_override_keys": len(prop_overrides),
        "deleted_conflict_keys": list(CONFLICTING_DONOR_PROP_KEYS),
        "prop_files_updated": prop_results,
        "staged_xml_files": staged_files,
        "backed_up_configs": backed_up_configs,
        "fs_meta_json": str(fs_meta_path),
        "key_highlights": {
            "ccodec": prop_overrides["debug.stagefright.ccodec"],
            "omx_default_rank": prop_overrides["debug.stagefright.omx_default_rank"],
            "c2inputsurface": prop_overrides["debug.stagefright.c2inputsurface"],
            "media_vol_steps": prop_overrides["ro.config.media_vol_steps"],
            "bt_a2dp_offload_supported": prop_overrides["ro.bluetooth.a2dp_offload.supported"],
            "camera_hal3": prop_overrides["persist.vendor.camera.HAL3.enabled"],
            "oplus_10bit_heic": prop_overrides["ro.oplus.camera.10bit.heic.support"],
        },
    }

    report_json = json.dumps(report, indent=2, sort_keys=True) + "\n"
    write_text_lf(default_meta_report, report_json)
    write_text_lf(default_work_report, report_json)
    if report_out is not None:
        write_text_lf(report_out.resolve(), report_json)

    log_info(
        f"Media/Audio/Camera2 pack applied: {len(staged_files)} XMLs staged, "
        f"{len(backed_up_configs)} conflicting donor configs backed up."
    )
    return report


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Inject POCO C40 (frost / JR510) Hardware Codec, Audio DSP & Camera2 HAL3 Pack."
    )
    parser.add_argument(
        "--staging-dir",
        required=True,
        type=Path,
        help="Path to extracted/flattened Android staging rootfs (e.g. work/staging_system).",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Donor ROM profile (realmeui3_max | oxygenos12_clean | coloros12_full).",
    )
    parser.add_argument(
        "--report-out",
        default=None,
        type=Path,
        help="Optional explicit output path for media_dsp_report.json.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    try:
        inject_media_dsp(
            staging_dir=args.staging_dir,
            profile=args.profile,
            report_out=args.report_out,
        )
    except Exception as exc:
        log_warn(f"Media/DSP injection failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
