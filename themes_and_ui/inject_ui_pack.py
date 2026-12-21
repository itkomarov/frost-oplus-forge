#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — HiOS / Cyber-GT Visual & First-Boot Injector
Target: Xiaomi POCO C40 (frost, 720x1650 @ 60Hz)

Orchestrates injection of the complete visual & first-boot customization pack
into the flattened Oplus System-as-Root staging tree (--staging-dir):
  1. Synthesizes 60fps dark cyber-neon FROST // HYPER-FORGE bootanimation.zip
     (pure Python, ZIP_STORED) into:
       - my_product/media/bootanimation/bootanimation.zip
       - system/product/media/bootanimation/bootanimation.zip
  2. Synthesizes 48kHz 16-bit PCM .wav UI sounds (Lock.wav, Unlock.wav,
     ChargingStarted.wav, Effect_Tick.wav) into:
       - my_product/media/audio/ui/
       - system/product/media/audio/ui/
  3. Installs first-boot Android init trigger & POSIX defaults script:
       - system/etc/init/init.frost.uipack.rc
       - system/bin/frost-firstboot-ui.sh (0755, shell/system)
  4. Merges cyber_hios_colors.prop into my_product/build.prop,
     system/product/etc/build.prop, and system/build.prop.
  5. Exports SELinux contexts & Unix modes via FsMetadataRegistry to
     <staging>/../meta/uipack_fs_meta.json and writes uipack_report.json.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from lib.python_common import (  # noqa: E402
    FsMetadataRegistry,
    apply_prop_overrides,
    load_frost_env,
    log_info,
    parse_prop_lines,
    sha256_file,
    write_text_lf,
)
from themes_and_ui.bootanimation.generate_bootanim import (  # noqa: E402
    generate_bootanimation_zip,
)
from themes_and_ui.sounds.generate_ui_sounds import (  # noqa: E402
    DEFAULT_SAMPLE_RATE,
    generate_all_ui_sounds,
)

MODULE_DIR = Path(__file__).resolve().parent
PRESETS_DIR = MODULE_DIR / "presets"

PROFILE_DEFAULT_DENSITY: Dict[str, int] = {
    "realmeui3_max": 300,
    "coloros12_full": 300,
    "oxygenos12_clean": 320,
}


def _parse_resolution(res_str: str) -> tuple[int, int]:
    if "x" in res_str.lower():
        w_s, h_s = res_str.lower().split("x", 1)
        return int(w_s.strip()), int(h_s.strip())
    return 720, 1650


def _register_parent_dirs(
    registry: FsMetadataRegistry,
    rel_file_path: str,
    selinux_context: str = "u:object_r:system_file:s0",
) -> None:
    parts = rel_file_path.strip("/").split("/")[:-1]
    acc: List[str] = []
    for part in parts:
        acc.append(part)
        dir_rel = "/".join(acc)
        if dir_rel not in registry.entries:
            registry.register(
                dir_rel,
                uid=0,
                gid=0,
                mode=0o755,
                selinux_context=selinux_context,
            )


def inject_ui_pack(
    staging_dir: Path,
    profile: str = "realmeui3_max",
    lcd_density: Optional[int] = None,
    intro_frames: int = 12,
    loop_frames: int = 16,
    report_out: Optional[Path] = None,
) -> dict:
    """Applies the complete HiOS / Cyber-GT Visual & First-Boot Pack to staging_dir."""
    t0 = time.perf_counter()
    staging_dir = staging_dir.resolve()
    staging_dir.mkdir(parents=True, exist_ok=True)

    frost_env = load_frost_env()
    width, height = _parse_resolution(frost_env.get("DISPLAY_RESOLUTION", "720x1650"))
    fps = int(frost_env.get("DISPLAY_REFRESH_HZ", "60"))

    effective_density = (
        lcd_density
        if lcd_density is not None
        else PROFILE_DEFAULT_DENSITY.get(profile, 300)
    )

    registry = FsMetadataRegistry()

    # 1. Generate 60fps FROST // HYPER-FORGE bootanimation.zip
    primary_bootanim_rel = "my_product/media/bootanimation/bootanimation.zip"
    mirror_bootanim_rel = "system/product/media/bootanimation/bootanimation.zip"
    primary_bootanim_path = staging_dir / primary_bootanim_rel
    mirror_bootanim_path = staging_dir / mirror_bootanim_rel

    log_info(
        f"Synthesizing {width}x{height}@{fps}fps Cyber-Neon bootanimation.zip "
        f"(profile={profile})..."
    )
    bootanim_meta = generate_bootanimation_zip(
        out_zip=primary_bootanim_path,
        width=width,
        height=height,
        fps=fps,
        intro_frames=intro_frames,
        loop_frames=loop_frames,
    )
    mirror_bootanim_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(primary_bootanim_path, mirror_bootanim_path)
    bootanim_sha256 = sha256_file(primary_bootanim_path)

    for rel_zip in (primary_bootanim_rel, mirror_bootanim_rel):
        _register_parent_dirs(registry, rel_zip)
        registry.register(
            rel_zip,
            uid=0,
            gid=0,
            mode=0o644,
            selinux_context="u:object_r:system_file:s0",
        )

    # 2. Generate 48kHz PCM WAV UI sounds into my_product & system/product
    my_prod_ui_audio_rel = "my_product/media/audio/ui"
    sys_prod_ui_audio_rel = "system/product/media/audio/ui"
    my_prod_ui_audio_dir = staging_dir / my_prod_ui_audio_rel
    sys_prod_ui_audio_dir = staging_dir / sys_prod_ui_audio_rel

    log_info(f"Synthesizing {DEFAULT_SAMPLE_RATE}Hz PCM WAV UI sound pack...")
    sounds_manifest = generate_all_ui_sounds(
        out_dir=my_prod_ui_audio_dir,
        sample_rate=DEFAULT_SAMPLE_RATE,
    )
    sys_prod_ui_audio_dir.mkdir(parents=True, exist_ok=True)

    sound_records: Dict[str, dict] = {}
    for wav_name, wav_info in sorted(sounds_manifest.items()):
        src_wav = my_prod_ui_audio_dir / wav_name
        dst_wav = sys_prod_ui_audio_dir / wav_name
        shutil.copy2(src_wav, dst_wav)
        wav_sha = sha256_file(src_wav)

        for base_rel in (my_prod_ui_audio_rel, sys_prod_ui_audio_rel):
            rel_wav = f"{base_rel}/{wav_name}"
            _register_parent_dirs(registry, rel_wav)
            registry.register(
                rel_wav,
                uid=0,
                gid=0,
                mode=0o644,
                selinux_context="u:object_r:system_file:s0",
            )

        sound_records[wav_name] = {
            "size_bytes": wav_info["size_bytes"],
            "sample_rate_hz": wav_info["sample_rate_hz"],
            "channels": wav_info["channels"],
            "duration_ms": wav_info["duration_ms"],
            "sha256": wav_sha,
        }

    # 3. Stage init.frost.uipack.rc & /system/bin/frost-firstboot-ui.sh
    rc_src = PRESETS_DIR / "init.frost.uipack.rc"
    sh_src = PRESETS_DIR / "firstboot_ui_defaults.sh"

    rc_rel = "system/etc/init/init.frost.uipack.rc"
    sh_rel = "system/bin/frost-firstboot-ui.sh"
    rc_dst = staging_dir / rc_rel
    sh_dst = staging_dir / sh_rel

    write_text_lf(rc_dst, rc_src.read_text(encoding="utf-8"))
    write_text_lf(sh_dst, sh_src.read_text(encoding="utf-8"))
    try:
        os.chmod(rc_dst, 0o644)
        os.chmod(sh_dst, 0o755)
    except OSError:
        pass

    _register_parent_dirs(registry, rc_rel)
    registry.register(
        rc_rel,
        uid=0,
        gid=0,
        mode=0o644,
        selinux_context="u:object_r:system_file:s0",
    )
    _register_parent_dirs(registry, sh_rel)
    registry.register_executable(
        sh_rel,
        selinux_context="u:object_r:system_file:s0",
        gid=2000,
    )

    # 4. Merge cyber_hios_colors.prop into Oplus & Android build.prop files
    prop_src = PRESETS_DIR / "cyber_hios_colors.prop"
    prop_overrides = parse_prop_lines(prop_src.read_text(encoding="utf-8").splitlines())
    prop_overrides["ro.sf.lcd_density"] = str(effective_density)
    prop_overrides["ro.frost.ui.profile"] = profile

    prop_targets = (
        "my_product/build.prop",
        "system/product/etc/build.prop",
        "system/build.prop",
    )
    prop_changes: Dict[str, int] = {}
    for prop_rel in prop_targets:
        pfile = staging_dir / prop_rel
        changed = apply_prop_overrides(
            prop_file=pfile,
            overrides=prop_overrides,
            banner="FROST HIOS CYBER-GT UI PACK",
        )
        prop_changes[prop_rel] = changed
        _register_parent_dirs(registry, prop_rel)
        registry.register(
            prop_rel,
            uid=0,
            gid=0,
            mode=0o600 if prop_rel == "system/build.prop" else 0o644,
            selinux_context="u:object_r:system_file:s0",
        )

    # 5. Export FsMetadataRegistry & uipack_report.json
    meta_dir = staging_dir.parent / "meta"
    fs_meta_path = registry.save_json(meta_dir, "uipack_fs_meta.json")

    elapsed_s = round(time.perf_counter() - t0, 4)
    report = {
        "stage": "themes_and_ui",
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "profile": profile,
        "lcd_density": effective_density,
        "bootanimation": {
            "targets": [primary_bootanim_rel, mirror_bootanim_rel],
            "sha256": bootanim_sha256,
            "size_bytes": bootanim_meta["size_bytes"],
            "resolution": bootanim_meta["resolution"],
            "fps": bootanim_meta["fps"],
            "part0_frames": bootanim_meta["part0_frames"],
            "part1_frames": bootanim_meta["part1_frames"],
            "zip_compression": bootanim_meta["zip_compression"],
            "generation_seconds": bootanim_meta["elapsed_seconds"],
        },
        "ui_sounds": {
            "directories": [my_prod_ui_audio_rel, sys_prod_ui_audio_rel],
            "assets": sound_records,
        },
        "firstboot_init": {
            "rc_path": rc_rel,
            "rc_sha256": sha256_file(rc_dst),
            "script_path": sh_rel,
            "script_sha256": sha256_file(sh_dst),
        },
        "prop_overrides": {
            "key_count": len(prop_overrides),
            "updated_files": prop_changes,
        },
        "fs_metadata_file": str(fs_meta_path),
        "registered_fs_entries": len(registry.entries),
        "elapsed_seconds": elapsed_s,
    }

    report_json_str = json.dumps(report, indent=2, sort_keys=True) + "\n"
    meta_report_path = meta_dir / "uipack_report.json"
    write_text_lf(meta_report_path, report_json_str)

    if report_out is not None:
        write_text_lf(report_out, report_json_str)
    else:
        write_text_lf(staging_dir.parent / "uipack_report.json", report_json_str)

    log_info(
        f"HiOS / Cyber-GT UI Pack injected in {elapsed_s}s "
        f"(bootanim={bootanim_meta['size_bytes']}B, sounds={len(sound_records)}, "
        f"density={effective_density})"
    )
    return report


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    env_defaults = load_frost_env()
    default_profile = env_defaults.get("DEFAULT_DONOR_PROFILE", "realmeui3_max")

    parser = argparse.ArgumentParser(
        description="Inject HiOS / Cyber-GT BootAnimation, PCM UI Sounds & First-Boot Defaults"
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        required=True,
        help="Path to flattened System-as-Root staging directory (work/staging_system)",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=default_profile,
        help=f"ROM donor profile (default: {default_profile})",
    )
    parser.add_argument(
        "--density",
        type=int,
        default=None,
        help="Optional explicit LCD density override (e.g. 300 compact HiOS or 320 stock)",
    )
    parser.add_argument(
        "--report-out",
        type=Path,
        default=None,
        help="Optional explicit path for uipack_report.json",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    inject_ui_pack(
        staging_dir=args.staging_dir,
        profile=args.profile,
        lcd_density=args.density,
        report_out=args.report_out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
