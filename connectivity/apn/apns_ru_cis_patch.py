#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — RU/CIS Carrier VoLTE, IMS & Internet APN Patcher
Programmatically verifies and injects clean dual-stack (IPV4V6) Internet, MMS,
and VoLTE IMS APNs for major Russian and Kazakhstan/CIS mobile operators into
Android's `system/product/etc/apns-conf.xml` (or creates a standalone valid
AOSP version="8" `apns-conf.xml` when absent in staging).
"""
from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

FORGE_ROOT = Path(__file__).resolve().parents[2]
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from lib.python_common import log_info, log_warn, write_text_lf  # noqa: E402

REQUIRED_PLMNS: Tuple[str, ...] = (
    "250-01",  # MTS RU
    "250-02",  # MegaFon RU (+ Yota MVNO)
    "250-11",  # Yota RU (native PLMN)
    "250-20",  # Tele2 / T2 RU
    "250-99",  # Beeline RU
    "401-01",  # Beeline KZ
    "401-02",  # Kcell / Activ KZ
    "401-77",  # Tele2 / Altel KZ
)

# Canonical attribute ordering matching AOSP sample_apns-conf.xml (version 8)
APN_ATTR_ORDER: Tuple[str, ...] = (
    "carrier",
    "mcc",
    "mnc",
    "apn",
    "proxy",
    "port",
    "mmsc",
    "mmsproxy",
    "mmsport",
    "user",
    "password",
    "server",
    "authtype",
    "type",
    "protocol",
    "roaming_protocol",
    "bearer_bitmask",
    "mvno_type",
    "mvno_match_data",
    "user_visible",
    "user_editable",
)

RU_CIS_APN_CATALOG: List[Dict[str, str]] = [
    # --- MTS Russia (250-01) ---
    {
        "carrier": "MTS Internet",
        "mcc": "250",
        "mnc": "01",
        "apn": "internet.mts.ru",
        "user": "mts",
        "password": "mts",
        "authtype": "1",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "MTS MMS",
        "mcc": "250",
        "mnc": "01",
        "apn": "mms.mts.ru",
        "mmsc": "http://mmsc",
        "mmsproxy": "192.168.192.192",
        "mmsport": "8080",
        "user": "mts",
        "password": "mts",
        "authtype": "1",
        "type": "mms",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "MTS IMS",
        "mcc": "250",
        "mnc": "01",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    # --- MegaFon Russia (250-02) ---
    {
        "carrier": "MegaFon Internet",
        "mcc": "250",
        "mnc": "02",
        "apn": "internet",
        "user": "gdata",
        "password": "gdata",
        "authtype": "1",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "MegaFon MMS",
        "mcc": "250",
        "mnc": "02",
        "apn": "mms",
        "mmsc": "http://mmsc:8002",
        "mmsproxy": "10.10.10.10",
        "mmsport": "8080",
        "user": "mms",
        "password": "mms",
        "authtype": "1",
        "type": "mms",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "MegaFon IMS",
        "mcc": "250",
        "mnc": "02",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    # --- Yota Russia (250-11 native + 250-02 SPN MVNO) ---
    {
        "carrier": "Yota Internet",
        "mcc": "250",
        "mnc": "11",
        "apn": "internet.yota",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Yota IMS",
        "mcc": "250",
        "mnc": "11",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    {
        "carrier": "Yota Internet (MVNO)",
        "mcc": "250",
        "mnc": "02",
        "apn": "internet.yota",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
        "mvno_type": "spn",
        "mvno_match_data": "YOTA",
    },
    {
        "carrier": "Yota IMS (MVNO)",
        "mcc": "250",
        "mnc": "02",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "mvno_type": "spn",
        "mvno_match_data": "YOTA",
        "user_visible": "false",
    },
    # --- Beeline Russia (250-99) ---
    {
        "carrier": "Beeline Internet",
        "mcc": "250",
        "mnc": "99",
        "apn": "internet.beeline.ru",
        "user": "beeline",
        "password": "beeline",
        "authtype": "1",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Beeline MMS",
        "mcc": "250",
        "mnc": "99",
        "apn": "mms.beeline.ru",
        "mmsc": "http://mms/",
        "mmsproxy": "192.168.94.23",
        "mmsport": "8080",
        "user": "beeline",
        "password": "beeline",
        "authtype": "1",
        "type": "mms",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Beeline IMS",
        "mcc": "250",
        "mnc": "99",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    # --- Tele2 / T2 Russia (250-20) ---
    {
        "carrier": "Tele2/T2 Internet",
        "mcc": "250",
        "mnc": "20",
        "apn": "internet.tele2.ru",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Tele2/T2 MMS",
        "mcc": "250",
        "mnc": "20",
        "apn": "mms.tele2.ru",
        "mmsc": "http://mmsc.tele2.ru",
        "mmsproxy": "193.12.40.65",
        "mmsport": "8080",
        "type": "mms",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Tele2/T2 IMS",
        "mcc": "250",
        "mnc": "20",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    # --- Beeline Kazakhstan (401-01) ---
    {
        "carrier": "Beeline KZ Internet",
        "mcc": "401",
        "mnc": "01",
        "apn": "internet.beeline.kz",
        "user": "@internet.beeline",
        "password": "beeline",
        "authtype": "1",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Beeline KZ IMS",
        "mcc": "401",
        "mnc": "01",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    # --- Kcell / Activ Kazakhstan (401-02) ---
    {
        "carrier": "Kcell/Activ Internet",
        "mcc": "401",
        "mnc": "02",
        "apn": "internet",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Kcell/Activ IMS",
        "mcc": "401",
        "mnc": "02",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    # --- Tele2 / Altel Kazakhstan (401-77 & 401-07) ---
    {
        "carrier": "Tele2/Altel KZ Internet",
        "mcc": "401",
        "mnc": "77",
        "apn": "internet.tele2.kz",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Tele2/Altel KZ IMS",
        "mcc": "401",
        "mnc": "77",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
    {
        "carrier": "Altel 4G KZ Internet",
        "mcc": "401",
        "mnc": "07",
        "apn": "internet",
        "type": "default,supl,dun",
        "protocol": "IPV4V6",
        "roaming_protocol": "IP",
    },
    {
        "carrier": "Altel 4G KZ IMS",
        "mcc": "401",
        "mnc": "07",
        "apn": "ims",
        "type": "ims",
        "protocol": "IPV4V6",
        "roaming_protocol": "IPV4V6",
        "bearer_bitmask": "14|18|20",
        "user_visible": "false",
    },
]


@dataclass
class ApnPatchResult:
    apns_xml_path: str
    created_standalone: bool
    total_apns_before: int
    total_apns_after: int
    injected_count: int
    updated_count: int
    verified_plmns: List[str]

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def _parse_types(type_str: str) -> Set[str]:
    return {t.strip().lower() for t in type_str.split(",") if t.strip()}


def _role_of_apn(attrs: Dict[str, str]) -> str:
    types = _parse_types(attrs.get("type", ""))
    apn_val = attrs.get("apn", "").strip().lower()
    if "ims" in types or apn_val == "ims":
        return "ims"
    if "mms" in types and "default" not in types:
        return "mms"
    if "default" in types or "*" in types:
        return "default"
    return apn_val or "other"


def _identity_key(attrs: Dict[str, str]) -> Tuple[str, str, str, str, str, str]:
    """
    Deduplication key distinguishing PLMN, APN role (default vs ims vs mms),
    APN name, and MVNO selector so MVNO entries (e.g. Yota on 250-02) coexist
    cleanly alongside host MNO entries (MegaFon on 250-02).
    """
    mcc = attrs.get("mcc", "").strip()
    mnc = attrs.get("mnc", "").strip()
    role = _role_of_apn(attrs)
    apn_name = attrs.get("apn", "").strip().lower()
    mvno_type = attrs.get("mvno_type", "").strip().lower()
    mvno_data = attrs.get("mvno_match_data", "").strip().upper()
    return (mcc, mnc, role, apn_name, mvno_type, mvno_data)


def _ordered_attrib(raw: Dict[str, str]) -> Dict[str, str]:
    ordered: Dict[str, str] = {}
    for k in APN_ATTR_ORDER:
        if k in raw:
            ordered[k] = raw[k]
    for k in sorted(raw.keys()):
        if k not in ordered:
            ordered[k] = raw[k]
    return ordered


def _indent_xml(elem: ET.Element, level: int = 0) -> None:
    if hasattr(ET, "indent"):
        ET.indent(elem, space="  ", level=level)
        return
    indent_str = "\n" + level * "  "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = indent_str + "  "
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


def serialize_apns_tree(root: ET.Element) -> str:
    _indent_xml(root)
    xml_body = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    return f'<?xml version="1.0" encoding="utf-8"?>\n{xml_body.strip()}\n'


def verify_apns_xml(apns_xml: Path) -> Dict[str, object]:
    if not apns_xml.exists():
        return {
            "ok": False,
            "error": f"Missing file: {apns_xml}",
            "missing_internet_plmns": list(REQUIRED_PLMNS),
            "missing_ims_plmns": list(REQUIRED_PLMNS),
            "total_apns": 0,
        }

    tree = ET.parse(apns_xml)
    root = tree.getroot()
    if root.tag != "apns":
        return {
            "ok": False,
            "error": f"Unexpected root tag '{root.tag}' (expected 'apns')",
            "missing_internet_plmns": list(REQUIRED_PLMNS),
            "missing_ims_plmns": list(REQUIRED_PLMNS),
            "total_apns": 0,
        }

    internet_plmns: Set[str] = set()
    ims_plmns: Set[str] = set()
    apn_elements = root.findall("apn")

    for node in apn_elements:
        plmn = f"{node.attrib.get('mcc', '').strip()}-{node.attrib.get('mnc', '').strip()}"
        role = _role_of_apn(node.attrib)
        types = _parse_types(node.attrib.get("type", ""))
        if role == "default" or "default" in types or "*" in types:
            internet_plmns.add(plmn)
        if role == "ims" or "ims" in types:
            ims_plmns.add(plmn)

    missing_internet = [p for p in REQUIRED_PLMNS if p not in internet_plmns]
    missing_ims = [p for p in REQUIRED_PLMNS if p not in ims_plmns]
    verified = [p for p in REQUIRED_PLMNS if p in internet_plmns and p in ims_plmns]

    return {
        "ok": len(missing_internet) == 0 and len(missing_ims) == 0 and root.attrib.get("version") == "8",
        "version": root.attrib.get("version", ""),
        "total_apns": len(apn_elements),
        "verified_plmns": verified,
        "missing_internet_plmns": missing_internet,
        "missing_ims_plmns": missing_ims,
    }


def patch_apns_conf(apns_xml: Path) -> ApnPatchResult:
    """
    Idempotently patches `apns_xml` in-place with verified RU/CIS Internet, MMS,
    and VoLTE IMS APNs, or generates a standalone AOSP v8 `apns-conf.xml` if absent.
    """
    created_standalone = False
    if apns_xml.exists() and apns_xml.stat().st_size > 0:
        raw_xml = apns_xml.read_text(encoding="utf-8", errors="replace")
        try:
            root = ET.fromstring(raw_xml)
        except ET.ParseError as exc:
            log_warn(f"Corrupt donor apns-conf.xml at {apns_xml} ({exc}); rebuilding clean standalone file.")
            root = ET.Element("apns", {"version": "8"})
            created_standalone = True
    else:
        root = ET.Element("apns", {"version": "8"})
        created_standalone = True

    if root.tag != "apns":
        raise ValueError(f"Expected <apns> root element in {apns_xml}, got <{root.tag}>")
    root.set("version", "8")

    existing_nodes = root.findall("apn")
    total_before = len(existing_nodes)

    # Index existing APN elements by exact identity and by looser (mcc, mnc, role, mvno) key
    by_exact_key: Dict[Tuple[str, str, str, str, str, str], ET.Element] = {}
    by_role_key: Dict[Tuple[str, str, str, str, str], ET.Element] = {}
    for elem in existing_nodes:
        ekey = _identity_key(elem.attrib)
        by_exact_key[ekey] = elem
        rkey = (ekey[0], ekey[1], ekey[2], ekey[4], ekey[5])
        if rkey not in by_role_key:
            by_role_key[rkey] = elem

    injected_count = 0
    updated_count = 0

    for target_apn in RU_CIS_APN_CATALOG:
        ekey = _identity_key(target_apn)
        rkey = (ekey[0], ekey[1], ekey[2], ekey[4], ekey[5])

        matched = by_exact_key.get(ekey)
        if matched is None and ekey[2] == "ims":
            # Reuse existing IMS record for the same PLMN/MVNO if present
            matched = by_role_key.get(rkey)

        if matched is not None:
            changed = False
            # Ensure dual-stack IPV4V6 + required APN type tokens & VoLTE attributes
            desired_types = _parse_types(target_apn["type"])
            current_types = _parse_types(matched.attrib.get("type", ""))
            if not desired_types.issubset(current_types):
                merged_types = list(matched.attrib.get("type", "").split(","))
                for req_t in target_apn["type"].split(","):
                    if req_t and req_t.lower() not in current_types:
                        merged_types.append(req_t)
                matched.set("type", ",".join(t for t in merged_types if t))
                changed = True

            for critical_attr in ("protocol", "roaming_protocol", "apn"):
                if critical_attr in target_apn and matched.attrib.get(critical_attr) != target_apn[critical_attr]:
                    matched.set(critical_attr, target_apn[critical_attr])
                    changed = True

            if ekey[2] == "ims":
                for ims_attr in ("bearer_bitmask", "user_visible"):
                    if ims_attr in target_apn and matched.attrib.get(ims_attr) != target_apn[ims_attr]:
                        matched.set(ims_attr, target_apn[ims_attr])
                        changed = True

            if changed:
                matched.attrib = _ordered_attrib(dict(matched.attrib))
                updated_count += 1
        else:
            new_elem = ET.SubElement(root, "apn", _ordered_attrib(target_apn))
            by_exact_key[ekey] = new_elem
            by_role_key[rkey] = new_elem
            injected_count += 1

    serialized = serialize_apns_tree(root)
    write_text_lf(apns_xml, serialized)

    verification = verify_apns_xml(apns_xml)
    if not verification["ok"]:
        raise RuntimeError(f"APN verification failed for {apns_xml}: {verification}")

    total_after = int(verification["total_apns"])
    verified_plmns = list(verification["verified_plmns"])
    log_info(
        f"APN patch complete ({apns_xml}): standalone={created_standalone}, "
        f"injected={injected_count}, updated={updated_count}, total={total_after}"
    )

    return ApnPatchResult(
        apns_xml_path=str(apns_xml),
        created_standalone=created_standalone,
        total_apns_before=total_before,
        total_apns_after=total_after,
        injected_count=injected_count,
        updated_count=updated_count,
        verified_plmns=verified_plmns,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify and inject RU/CIS VoLTE + Internet + IMS APNs into Android apns-conf.xml"
    )
    parser.add_argument(
        "--apns-xml",
        type=Path,
        required=True,
        help="Path to target system/product/etc/apns-conf.xml",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Only verify existing apns-conf.xml without writing modifications",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON summary to stdout",
    )
    args = parser.parse_args(argv)

    if args.verify_only:
        verdict = verify_apns_xml(args.apns_xml)
        if args.json:
            print(json.dumps(verdict, indent=2, sort_keys=True))
        else:
            log_info(f"Verification result for {args.apns_xml}: ok={verdict['ok']}")
        return 0 if verdict["ok"] else 1

    result = patch_apns_conf(args.apns_xml)
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
