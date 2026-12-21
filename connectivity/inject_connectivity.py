#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Connectivity, Wi-Fi, GNSS & RU/CIS VoLTE Orchestrator
Applies TCP BBR + FQ low-ping sysctl & Android init rules, WCN39x0/qca_cld3_wlan
screen-off PNO + low-latency Wi-Fi properties, fast GNSS cold/warm satellite lock
(`system/etc/gps_debug.conf`), and RU/CIS VoLTE + Internet + IMS APN profiles
into the staged Android System-as-Root filesystem.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from connectivity.apn.apns_ru_cis_patch import patch_apns_conf  # noqa: E402
from lib.python_common import (  # noqa: E402
    FsMetadataRegistry,
    apply_prop_overrides,
    load_frost_env,
    log_info,
    parse_prop_lines,
    sha256_file,
    write_text_lf,
)

CONNECTIVITY_DIR = Path(__file__).resolve().parent

PROFILE_EXTRA_PROPS: Dict[str, Dict[str, str]] = {
    "realmeui3_max": {
        "persist.sys.oplus.wlan.sla.enable": "1",
        "persist.sys.oplus.wlan.dual_sta.enable": "1",
        "ro.oplus.ShowVolteSwitch": "true",
        "ro.oplus.ShowVowifiSwitch": "true",
    },
    "coloros12_full": {
        "persist.sys.oplus.wlan.sla.enable": "1",
        "persist.sys.oplus.wlan.dual_sta.enable": "1",
        "ro.oplus.ShowVolteSwitch": "true",
        "ro.oplus.ShowVowifiSwitch": "true",
    },
    "oxygenos12_clean": {
        "persist.sys.oplus.wlan.sla.enable": "1",
        "ro.oplus.ShowVolteSwitch": "true",
        "ro.oplus.ShowVowifiSwitch": "true",
    },
}

CONFLICTING_PROP_KEYS: Tuple[str, ...] = (
    "persist.dbg.volte_avail_ovr_off",
    "ro.config.disable_volte",
    "wifi.supplicant_scan_interval_ms",
)


def _parse_sysctl_conf(conf_path: Path) -> Dict[str, str]:
    entries: Dict[str, str] = {}
    for raw in conf_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        entries[k.strip()] = v.strip()
    return entries


def _parse_kv_conf(conf_path: Path) -> Dict[str, str]:
    entries: Dict[str, str] = {}
    for raw in conf_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        entries[k.strip()] = v.strip()
    return entries


def _stage_text_asset(
    src: Path,
    staging_dir: Path,
    rel_dest: str,
    registry: FsMetadataRegistry,
    mode: int = 0o644,
    selinux_context: str = "u:object_r:system_file:s0",
) -> Dict[str, str]:
    if not src.exists():
        raise FileNotFoundError(f"Required connectivity asset missing: {src}")
    content = src.read_text(encoding="utf-8")
    clean_rel = rel_dest.strip("/")
    dest = staging_dir / clean_rel
    write_text_lf(dest, content)

    # Register newly created parent directories under system/etc/* when needed
    parts = Path(clean_rel).parts
    for idx in range(1, len(parts)):
        parent_rel = "/".join(parts[:idx])
        if parent_rel in ("system/etc/sysctl.d", "system/etc/init", "system/etc/wifi", "system/product/etc"):
            registry.register(
                parent_rel,
                uid=0,
                gid=0,
                mode=0o755,
                selinux_context="u:object_r:system_file:s0",
            )

    registry.register(
        clean_rel,
        uid=0,
        gid=0,
        mode=mode,
        selinux_context=selinux_context,
    )
    return {
        "rel_path": clean_rel,
        "source": str(src.relative_to(FORGE_ROOT).as_posix()),
        "sha256": sha256_file(dest),
        "mode": oct(mode),
        "selinux_context": selinux_context,
    }


def inject_connectivity(
    staging_dir: Path,
    profile: str = "realmeui3_max",
    report_out: Optional[Path] = None,
) -> Dict[str, object]:
    staging_dir = staging_dir.resolve()
    staging_dir.mkdir(parents=True, exist_ok=True)

    frost_env = load_frost_env()
    effective_profile = profile or frost_env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max")
    registry = FsMetadataRegistry()

    log_info(f"Applying POCO C40 (frost) connectivity pack to {staging_dir} [profile={effective_profile}]")

    # 1. Stage TCP BBR + FQ sysctl config & Android init RC script
    sysctl_src = CONNECTIVITY_DIR / "sysctl" / "99-frost-bbr-net.conf"
    init_rc_src = CONNECTIVITY_DIR / "sysctl" / "init.frost.net.rc"
    gps_src = CONNECTIVITY_DIR / "gps" / "gps_frost.conf"
    wifi_xml_src = CONNECTIVITY_DIR / "wifi" / "frost_wifi_config.xml"
    wifi_prop_src = CONNECTIVITY_DIR / "wifi" / "wifi_frost.prop"
    volte_prop_src = CONNECTIVITY_DIR / "apn" / "carrier_volte_frost.prop"

    staged_files: List[Dict[str, str]] = [
        _stage_text_asset(
            sysctl_src,
            staging_dir,
            "system/etc/sysctl.d/99-frost-bbr-net.conf",
            registry,
        ),
        _stage_text_asset(
            init_rc_src,
            staging_dir,
            "system/etc/init/init.frost.net.rc",
            registry,
        ),
        _stage_text_asset(
            gps_src,
            staging_dir,
            "system/etc/gps_debug.conf",
            registry,
        ),
        _stage_text_asset(
            wifi_xml_src,
            staging_dir,
            "system/etc/wifi/frost_wifi_config.xml",
            registry,
        ),
    ]

    # 2. Merge Wi-Fi + Carrier VoLTE + Profile network properties
    wifi_props = parse_prop_lines(wifi_prop_src.read_text(encoding="utf-8").splitlines())
    volte_props = parse_prop_lines(volte_prop_src.read_text(encoding="utf-8").splitlines())

    combined_props: Dict[str, str] = {}
    combined_props.update(wifi_props)
    combined_props.update(volte_props)
    combined_props.update(PROFILE_EXTRA_PROPS.get(effective_profile, PROFILE_EXTRA_PROPS["realmeui3_max"]))

    prop_targets: List[str] = [
        "system/build.prop",
        "system/product/etc/build.prop",
    ]
    if (staging_dir / "my_product").exists() or (staging_dir / "my_product" / "build.prop").exists():
        prop_targets.append("my_product/build.prop")
    if (staging_dir / "system" / "system_ext" / "etc" / "build.prop").exists():
        prop_targets.append("system/system_ext/etc/build.prop")

    prop_changes_by_file: Dict[str, int] = {}
    for rel_prop in prop_targets:
        prop_path = staging_dir / rel_prop
        existed_before = prop_path.exists()
        changed = apply_prop_overrides(
            prop_path,
            overrides=combined_props,
            delete_keys=CONFLICTING_PROP_KEYS,
            banner="FROST-FORGE CONNECTIVITY (BBR + WIFI PNO + RU/CIS VOLTE)",
        )
        prop_changes_by_file[rel_prop] = changed
        if not existed_before:
            registry.register(
                rel_prop,
                uid=0,
                gid=0,
                mode=0o600 if rel_prop == "system/build.prop" else 0o644,
                selinux_context="u:object_r:system_file:s0",
            )

    # 3. Verify & inject RU/CIS Internet + MMS + IMS VoLTE APNs
    product_apns_rel = "system/product/etc/apns-conf.xml"
    product_apns_path = staging_dir / product_apns_rel
    apn_result = patch_apns_conf(product_apns_path)
    registry.register(
        "system/product/etc",
        uid=0,
        gid=0,
        mode=0o755,
        selinux_context="u:object_r:system_file:s0",
    )
    registry.register(
        product_apns_rel,
        uid=0,
        gid=0,
        mode=0o644,
        selinux_context="u:object_r:system_file:s0",
    )
    staged_files.append(
        {
            "rel_path": product_apns_rel,
            "source": "connectivity/apn/apns_ru_cis_patch.py",
            "sha256": sha256_file(product_apns_path),
            "mode": oct(0o644),
            "selinux_context": "u:object_r:system_file:s0",
        }
    )

    # Keep legacy /system/etc/apns-conf.xml in sync if donor ROM also carries a copy there
    legacy_apns_rel = "system/etc/apns-conf.xml"
    legacy_apns_path = staging_dir / legacy_apns_rel
    legacy_apns_patched = False
    if legacy_apns_path.exists() and not legacy_apns_path.is_symlink():
        patch_apns_conf(legacy_apns_path)
        registry.register(
            legacy_apns_rel,
            uid=0,
            gid=0,
            mode=0o644,
            selinux_context="u:object_r:system_file:s0",
        )
        legacy_apns_patched = True

    # 4. Persist filesystem & SELinux metadata for kitchen/repack_images.sh
    meta_dir = staging_dir.parent / "meta"
    fs_meta_path = registry.save_json(meta_dir, "connectivity_fs_meta.json")

    sysctl_map = _parse_sysctl_conf(sysctl_src)
    gps_map = _parse_kv_conf(gps_src)

    report: Dict[str, object] = {
        "module": "connectivity",
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "soc": frost_env.get("SOC_PLATFORM", "jr510"),
        "profile": effective_profile,
        "staging_dir": str(staging_dir),
        "sysctl": {
            "congestion_control": sysctl_map.get("net.ipv4.tcp_congestion_control"),
            "default_qdisc": sysctl_map.get("net.core.default_qdisc"),
            "tcp_fastopen": sysctl_map.get("net.ipv4.tcp_fastopen"),
            "tcp_ecn": sysctl_map.get("net.ipv4.tcp_ecn"),
            "tcp_mtu_probing": sysctl_map.get("net.ipv4.tcp_mtu_probing"),
            "tcp_notsent_lowat": sysctl_map.get("net.ipv4.tcp_notsent_lowat"),
            "tcp_tw_reuse": sysctl_map.get("net.ipv4.tcp_tw_reuse"),
            "rmem_max": sysctl_map.get("net.core.rmem_max"),
            "wmem_max": sysctl_map.get("net.core.wmem_max"),
            "total_parameters": len(sysctl_map),
        },
        "gnss": {
            "target_path": "system/etc/gps_debug.conf",
            "ntp_servers": [
                gps_map.get("NTP_SERVER", ""),
                gps_map.get("NTP_SERVER_2", ""),
                gps_map.get("NTP_SERVER_3", ""),
            ],
            "intermediate_pos": gps_map.get("INTERMEDIATE_POS"),
            "accuracy_thres": gps_map.get("ACCURACY_THRES"),
            "glonass_protocol_mask": gps_map.get("A_GLONASS_POS_PROTOCOL_SELECT"),
        },
        "wifi": {
            "driver": "qca_cld3_wlan (icnss2)",
            "supplicant_scan_interval": wifi_props.get("wifi.supplicant_scan_interval"),
            "background_scan_pno": True,
            "low_latency_mode": wifi_props.get("persist.wifi.low_latency_mode") == "1",
        },
        "volte_apn": {
            **apn_result.to_dict(),
            "legacy_system_etc_synced": legacy_apns_patched,
            "ims_package": "org.codeaurora.ims",
        },
        "prop_overrides": {
            "total_keys": len(combined_props),
            "changes_by_file": prop_changes_by_file,
        },
        "staged_files": staged_files,
        "fs_meta_json": str(fs_meta_path),
    }

    report_json = json.dumps(report, indent=2, sort_keys=True) + "\n"
    primary_report = report_out.resolve() if report_out else (staging_dir.parent / "connectivity_report.json")
    write_text_lf(primary_report, report_json)
    meta_report = meta_dir / "connectivity_report.json"
    if meta_report.resolve() != primary_report:
        write_text_lf(meta_report, report_json)

    log_info(f"Wrote connectivity metadata -> {fs_meta_path}")
    log_info(f"Wrote connectivity report   -> {primary_report}")
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="FROST OXYGEN/REALME FORGE — Inject Low-Ping BBR+FQ, Wi-Fi PNO, GNSS & RU/CIS VoLTE pack"
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        required=True,
        help="Path to staged Android rootfs directory (e.g. work/staging_system)",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default="realmeui3_max",
        help="Donor ROM profile (realmeui3_max | oxygenos12_clean | coloros12_full)",
    )
    parser.add_argument(
        "--report-out",
        type=Path,
        default=None,
        help="Optional explicit path for connectivity_report.json",
    )
    args = parser.parse_args(argv)
    inject_connectivity(
        staging_dir=args.staging_dir,
        profile=args.profile,
        report_out=args.report_out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
