#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pre-Flight Donor ROM Analyzer (verify_donor.py)
Inspects candidate OxygenOS 12.1 / RealmeUI 3.0 / ColorOS 12.1 donor archives,
images, or extracted directories before starting a VDS build for POCO C40 (frost).

Supports:
  - OTA ZIP archives containing payload.bin (streams CrAU + Protobuf manifest in pure Python)
  - Standalone payload.bin files
  - super.img / partition .img archives (.zip, .tar, .tar.gz, .tgz)
  - Standalone raw / Android sparse / EROFS / EXT4 / LP super .img files
  - Extracted directories containing partition folders or .img files
"""
from __future__ import annotations

import argparse
import io
import json
import os
import struct
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import BinaryIO, Dict, Iterable, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.python_common import load_frost_env, load_partition_spec  # noqa: E402

# Binary format magic constants
CRAU_MAGIC = b"CrAU"
SPARSE_MAGIC = 0xED26FF3A
EROFS_MAGIC = 0xE0F5E1E2
EXT4_SUPER_MAGIC = 0xEF53
LP_GEOMETRY_MAGIC = 0x616C4467  # "gDla"
LP_METADATA_HEADER_MAGIC = 0x414C5030  # "0PLA"

# Core + Oplus partitions relevant to flattened SAS system.img on frost
CORE_SAS_PARTITIONS = ("system", "system_ext", "product")
PRIMARY_OPLUS_PARTITIONS = (
    "my_product",
    "my_stock",
    "my_heytap",
    "my_region",
    "my_bigball",
)
EXTENDED_OPLUS_PARTITIONS = (
    "my_manifest",
    "my_carrier",
    "my_company",
    "my_engineering",
)
ALL_TRACKED_PARTITIONS = (
    CORE_SAS_PARTITIONS
    + PRIMARY_OPLUS_PARTITIONS
    + EXTENDED_OPLUS_PARTITIONS
    + ("odm", "vendor", "boot", "vendor_boot", "dtbo", "vbmeta")
)
MERGED_SAS_PARTITIONS = set(
    CORE_SAS_PARTITIONS + PRIMARY_OPLUS_PARTITIONS + EXTENDED_OPLUS_PARTITIONS
)


def _configure_utf8_console() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass


@dataclass
class PartitionRecord:
    name: str
    raw_size_bytes: int
    fs_type: str = "unknown"
    merged_into_sas: bool = False
    is_incremental: bool = False
    sha256_hex: str = ""
    source_entry: str = ""


@dataclass
class DonorAnalysisResult:
    target_path: str
    detected_format: str
    format_description_ru: str
    block_size: int = 4096
    is_incremental_ota: bool = False
    security_patch_level: str = ""
    ota_metadata: Dict[str, str] = field(default_factory=dict)
    dynamic_groups: Dict[str, int] = field(default_factory=dict)
    partitions: List[PartitionRecord] = field(default_factory=list)
    discovered_sas_partitions: List[str] = field(default_factory=list)
    discovered_oplus_partitions: List[str] = field(default_factory=list)
    missing_core_partitions: List[str] = field(default_factory=list)
    raw_sas_total_bytes: int = 0
    estimated_sas_bytes: int = 0
    frost_system_max_bytes: int = 3_750_000_000
    frost_slot_group_max_bytes: int = 4_650_000_000
    frost_super_total_bytes: int = 9_797_894_144
    utilization_percent: float = 0.0
    verdict: str = "INCOMPATIBLE"  # COMPATIBLE | WARNING | INCOMPATIBLE
    verdict_title_ru: str = ""
    verdict_details_ru: List[str] = field(default_factory=list)
    recommended_profile: str = "realmeui3_max"


# ==============================================================================
# Pure-Python Protobuf Wire-Format Decoder for AOSP update_metadata.proto
# ==============================================================================


def _read_varint(buf: memoryview, pos: int, limit: int) -> Tuple[int, int]:
    result = 0
    shift = 0
    while pos < limit:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift >= 70:
            raise ValueError("Corrupted protobuf varint (>10 bytes)")
    raise ValueError("Truncated protobuf varint")


def _iter_proto_fields(buf: memoryview, start: int = 0, end: Optional[int] = None) -> Iterable[Tuple[int, int, object]]:
    """
    Iterates wire-level protobuf fields in [start, end):
      yields (field_number, wire_type, value)
      - wire_type 0 (varint) -> int
      - wire_type 1 (64-bit) -> bytes (8)
      - wire_type 2 (length-delimited) -> memoryview slice
      - wire_type 5 (32-bit) -> bytes (4)
    """
    pos = start
    limit = len(buf) if end is None else end
    while pos < limit:
        tag, pos = _read_varint(buf, pos, limit)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num == 0:
            raise ValueError("Invalid protobuf field number 0")
        if wire_type == 0:
            val, pos = _read_varint(buf, pos, limit)
            yield field_num, wire_type, val
        elif wire_type == 1:
            if pos + 8 > limit:
                raise ValueError("Truncated 64-bit protobuf field")
            yield field_num, wire_type, bytes(buf[pos : pos + 8])
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(buf, pos, limit)
            if pos + length > limit:
                raise ValueError("Truncated length-delimited protobuf field")
            yield field_num, wire_type, buf[pos : pos + length]
            pos += length
        elif wire_type == 5:
            if pos + 4 > limit:
                raise ValueError("Truncated 32-bit protobuf field")
            yield field_num, wire_type, bytes(buf[pos : pos + 4])
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire_type={wire_type} at field={field_num}")


def _parse_partition_info(view: memoryview) -> Tuple[int, str]:
    size = 0
    sha_hex = ""
    for fnum, wtype, val in _iter_proto_fields(view):
        if fnum == 1 and wtype == 0:
            size = int(val)  # type: ignore[arg-type]
        elif fnum == 2 and wtype == 2:
            sha_hex = bytes(val).hex()  # type: ignore[arg-type]
    return size, sha_hex


def _parse_partition_update(view: memoryview, source_entry: str) -> PartitionRecord:
    name = ""
    fs_type = ""
    old_size = 0
    new_size = 0
    new_hash = ""
    op_count = 0

    for fnum, wtype, val in _iter_proto_fields(view):
        if fnum == 1 and wtype == 2:
            name = bytes(val).decode("utf-8", errors="replace")  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 2:
            fs_type = bytes(val).decode("utf-8", errors="replace")  # type: ignore[arg-type]
        elif fnum == 6 and wtype == 2:
            old_size, _ = _parse_partition_info(val)  # type: ignore[arg-type]
        elif fnum == 7 and wtype == 2:
            new_size, new_hash = _parse_partition_info(val)  # type: ignore[arg-type]
        elif fnum == 8 and wtype == 2:
            op_count += 1

    clean_name = _normalize_partition_name(name)
    return PartitionRecord(
        name=clean_name or name,
        raw_size_bytes=new_size,
        fs_type=fs_type or ("ota_payload" if op_count > 0 else "unknown"),
        merged_into_sas=(clean_name in MERGED_SAS_PARTITIONS),
        is_incremental=(old_size > 0),
        sha256_hex=new_hash,
        source_entry=source_entry,
    )


def _parse_dynamic_partition_metadata(view: memoryview) -> Dict[str, int]:
    groups: Dict[str, int] = {}
    for fnum, wtype, val in _iter_proto_fields(view):
        if fnum == 1 and wtype == 2:
            g_name = ""
            g_size = 0
            for gfnum, gwtype, gval in _iter_proto_fields(val):  # type: ignore[arg-type]
                if gfnum == 1 and gwtype == 2:
                    g_name = bytes(gval).decode("utf-8", errors="replace")  # type: ignore[arg-type]
                elif gfnum == 2 and gwtype == 0:
                    g_size = int(gval)  # type: ignore[arg-type]
            if g_name:
                groups[g_name] = g_size
    return groups


def parse_payload_bin_stream(stream: BinaryIO, source_entry: str = "payload.bin") -> Tuple[int, bool, str, Dict[str, int], List[PartitionRecord]]:
    """
    Reads CrAU header + DeltaArchiveManifest protobuf from a file/zip stream
    without reading past the manifest header.
    """
    hdr = stream.read(20)
    if len(hdr) < 20 or hdr[:4] != CRAU_MAGIC:
        raise ValueError(f"{source_entry}: неверная сигнатура CrAU (ожидался Android payload.bin)")

    version, manifest_size = struct.unpack(">QQ", hdr[4:20])
    if version < 1 or version > 3:
        raise ValueError(f"{source_entry}: неподдерживаемая версия CrAU payload v{version}")

    if version >= 2:
        sig_hdr = stream.read(4)
        if len(sig_hdr) < 4:
            raise ValueError(f"{source_entry}: обрезанный заголовок v2 payload.bin")
        (_meta_sig_size,) = struct.unpack(">I", sig_hdr)

    if manifest_size == 0 or manifest_size > 64 * 1024 * 1024:
        raise ValueError(f"{source_entry}: некорректный размер манифеста ({manifest_size} байт)")

    manifest_bytes = stream.read(manifest_size)
    if len(manifest_bytes) < manifest_size:
        raise ValueError(
            f"{source_entry}: обрезан манифест payload.bin ({len(manifest_bytes)} из {manifest_size} байт)"
        )

    view = memoryview(manifest_bytes)
    block_size = 4096
    minor_version = 0
    security_patch = ""
    dynamic_groups: Dict[str, int] = {}
    partitions: List[PartitionRecord] = []

    for fnum, wtype, val in _iter_proto_fields(view):
        if fnum == 3 and wtype == 0:
            block_size = int(val)  # type: ignore[arg-type]
        elif fnum == 12 and wtype == 0:
            minor_version = int(val)  # type: ignore[arg-type]
        elif fnum == 13 and wtype == 2:
            rec = _parse_partition_update(val, source_entry)  # type: ignore[arg-type]
            partitions.append(rec)
        elif fnum == 15 and wtype == 2:
            dynamic_groups.update(_parse_dynamic_partition_metadata(val))  # type: ignore[arg-type]
        elif fnum == 18 and wtype == 2:
            security_patch = bytes(val).decode("utf-8", errors="replace")  # type: ignore[arg-type]

    is_incremental = (minor_version > 0) or any(p.is_incremental for p in partitions)
    return block_size, is_incremental, security_patch, dynamic_groups, partitions


# ==============================================================================
# Filesystem / Sparse / LP Super Image Inspection
# ==============================================================================


def _normalize_partition_name(raw_name: str) -> str:
    base = Path(raw_name).name
    for suffix in (
        ".new.dat.br",
        ".new.dat",
        ".patch.dat",
        ".img.lz4",
        ".img.gz",
        ".img.xz",
        ".img.zst",
        ".erofs",
        ".ext4",
        ".sparse",
        ".img",
        ".bin",
    ):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
            break
    # Strip A/B slot suffixes like system_a / my_product_a -> system / my_product
    if base.endswith(("_a", "_b")) and base[:-2] in ALL_TRACKED_PARTITIONS:
        base = base[:-2]
    return base


def _detect_raw_fs_header(prefix_4k: bytes, fallback_size: int) -> Tuple[str, int]:
    """Inspects first 4096 bytes of an unsparsed image for EROFS / EXT4 / LP Super."""
    if len(prefix_4k) >= 0x440:
        erofs_magic = struct.unpack_from("<I", prefix_4k, 0x400)[0]
        if erofs_magic == EROFS_MAGIC:
            blkszbits = prefix_4k[0x400 + 12]
            blocks = struct.unpack_from("<I", prefix_4k, 0x400 + 36)[0]
            calc_size = blocks * (1 << blkszbits) if 9 <= blkszbits <= 16 and blocks > 0 else fallback_size
            return "erofs", max(calc_size, fallback_size)

        ext4_magic = struct.unpack_from("<H", prefix_4k, 0x438)[0]
        if ext4_magic == EXT4_SUPER_MAGIC:
            blocks_lo = struct.unpack_from("<I", prefix_4k, 0x404)[0]
            log_block_size = struct.unpack_from("<I", prefix_4k, 0x418)[0]
            blocks_hi = struct.unpack_from("<I", prefix_4k, 0x550)[0] if len(prefix_4k) >= 0x554 else 0
            total_blocks = (blocks_hi << 32) | blocks_lo
            block_size = 1024 << log_block_size if log_block_size <= 6 else 4096
            calc_size = total_blocks * block_size if total_blocks > 0 else fallback_size
            return "ext4", max(calc_size, fallback_size)

    # Check Android LP super geometry @ 0x0 or 0x1000
    if len(prefix_4k) >= 4 and struct.unpack_from("<I", prefix_4k, 0)[0] == LP_GEOMETRY_MAGIC:
        return "lp_super", fallback_size
    if len(prefix_4k) >= 0x1004 and struct.unpack_from("<I", prefix_4k, 0x1000)[0] == LP_GEOMETRY_MAGIC:
        return "lp_super", fallback_size

    return "raw", fallback_size


def inspect_image_stream(stream: BinaryIO, file_size: int) -> Tuple[str, int]:
    """
    Inspects an image stream (local file, zip member, or tar member) to identify:
      - Android sparse image (and inner EROFS/EXT4/LP super if chunk 0 is RAW)
      - EROFS image
      - EXT4 image
      - Android LP super.img
      - Raw image
    Returns (fs_type_label, logical_unsparsed_size_bytes).
    """
    head = stream.read(8192)
    if len(head) >= 28:
        magic = struct.unpack_from("<I", head, 0)[0]
        if magic == SPARSE_MAGIC:
            major_ver, _minor_ver, file_hdr_sz, chunk_hdr_sz, blk_sz, total_blks = struct.unpack_from(
                "<HHHHII", head, 4
            )
            unsparsed_size = blk_sz * total_blks if (major_ver == 1 and blk_sz > 0 and total_blks > 0) else file_size
            inner_fs = "sparse"
            if 28 <= file_hdr_sz <= 64 and chunk_hdr_sz >= 12 and len(head) >= file_hdr_sz + chunk_hdr_sz + 0x440:
                chunk_type = struct.unpack_from("<H", head, file_hdr_sz)[0]
                if chunk_type == 0xCAC1:  # CHUNK_TYPE_RAW
                    inner_payload = head[file_hdr_sz + chunk_hdr_sz :]
                    detected_inner, _ = _detect_raw_fs_header(inner_payload, unsparsed_size)
                    if detected_inner != "raw":
                        inner_fs = f"sparse+{detected_inner}"
            return inner_fs, unsparsed_size

    return _detect_raw_fs_header(head, file_size)


def _try_parse_lp_super_partitions(path: Path) -> List[PartitionRecord]:
    """
    Attempts to read Android Dynamic Partition LP metadata from a raw super.img
    (geometry @ 0x1000, metadata header '0PLA' @ 0x3000) to list logical partitions!
    """
    records: List[PartitionRecord] = []
    try:
        with open(path, "rb") as fh:
            fh.seek(0x1000)
            geom = fh.read(64)
            if len(geom) < 4 or struct.unpack_from("<I", geom, 0)[0] != LP_GEOMETRY_MAGIC:
                return []
            # Standard AOSP LpMetadata starts at 0x3000 (4096 geometry + 4096 backup geometry)
            for meta_offset in (0x3000, 0x2000, 0x10000):
                fh.seek(meta_offset)
                meta = fh.read(65536)
                if len(meta) >= 128 and struct.unpack_from("<I", meta, 0)[0] == LP_METADATA_HEADER_MAGIC:
                    header_size = struct.unpack_from("<I", meta, 8)[0]
                    # LpMetadataTableDescriptor for partitions is right at offset 40 (or 44 depending on minor)
                    # TableDescriptor: offset(u32), num_entries(u32), entry_size(u32)
                    if header_size >= 88 and len(meta) >= header_size:
                        part_off, part_cnt, part_esize = struct.unpack_from("<III", meta, 44)
                        ext_off, ext_cnt, ext_esize = struct.unpack_from("<III", meta, 56)
                        table_base = header_size
                        if 0 < part_cnt <= 64 and part_esize >= 52 and table_base + part_off + part_cnt * part_esize <= len(meta):
                            seen: Dict[str, int] = {}
                            for idx in range(part_cnt):
                                p_pos = table_base + part_off + idx * part_esize
                                raw_pname = meta[p_pos : p_pos + 36].split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
                                first_ext, num_ext = struct.unpack_from("<II", meta, p_pos + 40)
                                total_sectors = 0
                                if ext_esize >= 24 and table_base + ext_off + (first_ext + num_ext) * ext_esize <= len(meta):
                                    for e_idx in range(first_ext, first_ext + num_ext):
                                        e_pos = table_base + ext_off + e_idx * ext_esize
                                        num_sec = struct.unpack_from("<Q", meta, e_pos)[0]
                                        total_sectors += num_sec
                                norm = _normalize_partition_name(raw_pname)
                                byte_sz = total_sectors * 512
                                if norm and (byte_sz > seen.get(norm, -1)):
                                    seen[norm] = byte_sz
                            for norm, bsize in seen.items():
                                if bsize > 0 or norm in ALL_TRACKED_PARTITIONS:
                                    records.append(
                                        PartitionRecord(
                                            name=norm,
                                            raw_size_bytes=bsize,
                                            fs_type="lp_logical",
                                            merged_into_sas=(norm in MERGED_SAS_PARTITIONS),
                                            source_entry=f"{path.name}:lp_metadata",
                                        )
                                    )
                            break
    except OSError:
        return []
    return records


# ==============================================================================
# Directory & Archive Scanners
# ==============================================================================


def _compute_dir_size(root: Path) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        for fn in filenames:
            fp = dp / fn
            try:
                st = fp.lstat()
                total += st.st_size
            except OSError:
                continue
    return total


def _parse_ota_keyval_text(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _estimate_flattened_sas_bytes(
    partitions: List[PartitionRecord], is_extracted_tree: bool
) -> Tuple[int, int]:
    """
    Computes:
      1. raw_sas_total_bytes: exact sum of discovered SAS + Oplus my_* partitions
      2. estimated_sas_bytes: realistic flattened ext4 SAS image size after:
         - removing individual partition filesystem tail padding / reserve blocks
         - port_oplus.py & tuning/apply_tuning.py HeyTap/market/GMS debloat
         - ext4 duplicate-block sharing across system/product/my_* overlays
    """
    raw_total = 0
    estimated_payload = 0.0

    for p in partitions:
        if not p.merged_into_sas or p.raw_size_bytes <= 0:
            continue
        raw_total += p.raw_size_bytes
        if is_extracted_tree:
            # Extracted file sizes have zero FS padding; apply debloat savings + ext4 metadata overhead
            if p.name in ("my_heytap", "my_stock", "my_carrier", "my_company"):
                estimated_payload += p.raw_size_bytes * 0.78
            else:
                estimated_payload += p.raw_size_bytes * 0.94
        else:
            # Image / payload.bin sizes include per-partition image slack + debloatable Oplus apps
            if p.name in ("my_heytap", "my_stock", "my_carrier", "my_company"):
                estimated_payload += p.raw_size_bytes * 0.74
            elif p.name in ("product", "system_ext"):
                estimated_payload += p.raw_size_bytes * 0.87
            else:
                estimated_payload += p.raw_size_bytes * 0.89

    if raw_total == 0:
        return 0, 0

    # Add 48 MiB ext4 inode/journal/SELinux xattr reserve for flattened SAS image
    ext4_overhead = 48 * 1024 * 1024
    return raw_total, int(estimated_payload + ext4_overhead)


def analyze_donor(target: Path) -> DonorAnalysisResult:
    env = load_frost_env()
    spec = load_partition_spec()

    sys_max = int(
        env.get(
            "FROST_SYSTEM_IMAGE_MAX_BYTES",
            spec.get("super_partition", {}).get("target_system_max_bytes", 3_750_000_000),
        )
    )
    slot_max = int(
        env.get(
            "FROST_SLOT_GROUP_MAX_BYTES",
            spec.get("super_partition", {}).get("slot_group_budget_bytes", 4_650_000_000),
        )
    )
    super_total = int(
        env.get(
            "FROST_SUPER_SIZE_BYTES",
            spec.get("super_partition", {}).get("total_size_bytes", 9_797_894_144),
        )
    )

    res = DonorAnalysisResult(
        target_path=str(target),
        detected_format="unknown",
        format_description_ru="Неизвестный формат",
        frost_system_max_bytes=sys_max,
        frost_slot_group_max_bytes=slot_max,
        frost_super_total_bytes=super_total,
    )

    if not target.exists():
        res.verdict = "INCOMPATIBLE"
        res.verdict_title_ru = "НЕСОВМЕСТИМО — Файл или каталог не найден"
        res.verdict_details_ru.append(f"Указанный путь не существует: {target}")
        return res

    is_extracted_tree = False

    # Case 1: Directory
    if target.is_dir():
        payload_candidate = target / "payload.bin"
        super_candidate = target / "super.img"
        if payload_candidate.is_file():
            res.detected_format = "extracted_payload_dir"
            res.format_description_ru = "Распакованный OTA-каталог с payload.bin"
            with open(payload_candidate, "rb") as fh:
                bsize, is_inc, sec_patch, dyn_groups, parts = parse_payload_bin_stream(
                    fh, "payload.bin"
                )
            res.block_size = bsize
            res.is_incremental_ota = is_inc
            res.security_patch_level = sec_patch
            res.dynamic_groups = dyn_groups
            res.partitions = parts
        else:
            # Check for partition subdirectories or .img files
            part_map: Dict[str, PartitionRecord] = {}
            for child in sorted(target.iterdir()):
                if child.is_dir():
                    norm = _normalize_partition_name(child.name)
                    if norm in ALL_TRACKED_PARTITIONS:
                        is_extracted_tree = True
                        dsize = _compute_dir_size(child)
                        part_map[norm] = PartitionRecord(
                            name=norm,
                            raw_size_bytes=dsize,
                            fs_type="dir_rootfs",
                            merged_into_sas=(norm in MERGED_SAS_PARTITIONS),
                            source_entry=f"{child.name}/",
                        )
                elif child.is_file() and child.suffix.lower() in (".img", ".erofs", ".ext4"):
                    norm = _normalize_partition_name(child.name)
                    if norm == "super":
                        lp_parts = _try_parse_lp_super_partitions(child)
                        if lp_parts:
                            res.detected_format = "extracted_super_dir"
                            res.format_description_ru = "Каталог с образом динамического раздела super.img"
                            for lp in lp_parts:
                                part_map[lp.name] = lp
                            continue
                    if norm in ALL_TRACKED_PARTITIONS or norm == "super":
                        with open(child, "rb") as fh:
                            fstype, logical_sz = inspect_image_stream(fh, child.stat().st_size)
                        part_map[norm] = PartitionRecord(
                            name=norm,
                            raw_size_bytes=logical_sz,
                            fs_type=fstype,
                            merged_into_sas=(norm in MERGED_SAS_PARTITIONS),
                            source_entry=child.name,
                        )

            if res.detected_format == "unknown":
                if is_extracted_tree:
                    res.detected_format = "extracted_rootfs_dir"
                    res.format_description_ru = "Распакованный каталог разделов (RootFS дерево)"
                elif super_candidate.is_file():
                    res.detected_format = "super_img_dir"
                    res.format_description_ru = "Каталог с образом super.img (требуется lpunpack)"
                else:
                    res.detected_format = "partition_img_dir"
                    res.format_description_ru = "Каталог с образами разделов (.img)"
            res.partitions = list(part_map.values())

    # Case 2: ZIP Archive
    elif zipfile.is_zipfile(target):
        with zipfile.ZipFile(target, "r") as zf:
            names = zf.namelist()
            payload_entries = [n for n in names if Path(n).name == "payload.bin"]
            # Read OTA metadata if present
            for meta_entry in ("META-INF/com/android/metadata", "payload_properties.txt", "ota_property.txt"):
                matched = [n for n in names if n.endswith(meta_entry)]
                if matched:
                    try:
                        txt = zf.read(matched[0]).decode("utf-8", errors="replace")
                        res.ota_metadata.update(_parse_ota_keyval_text(txt))
                    except Exception:
                        pass

            if payload_entries:
                res.detected_format = "payload_ota_zip"
                res.format_description_ru = "OTA ZIP-архив с payload.bin (CrAU v2 Protobuf)"
                with zf.open(payload_entries[0], "r") as pf:
                    bsize, is_inc, sec_patch, dyn_groups, parts = parse_payload_bin_stream(
                        pf, payload_entries[0]
                    )
                res.block_size = bsize
                res.is_incremental_ota = is_inc
                res.security_patch_level = sec_patch or res.ota_metadata.get(
                    "security_patch_level", ""
                )
                res.dynamic_groups = dyn_groups
                res.partitions = parts
            else:
                part_map = {}
                has_super = False
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    fname = Path(info.filename).name
                    norm = _normalize_partition_name(fname)
                    if fname.lower().startswith("super.img"):
                        has_super = True
                    if norm in ALL_TRACKED_PARTITIONS or norm == "super":
                        fstype = "zip_entry"
                        logical_sz = info.file_size
                        if fname.lower().endswith((".img", ".erofs", ".ext4")):
                            try:
                                with zf.open(info, "r") as zstream:
                                    fstype, logical_sz = inspect_image_stream(zstream, info.file_size)
                            except Exception:
                                pass
                        elif fname.lower().endswith(".new.dat.br"):
                            fstype = "brotli_dat"
                            # Brotli Android block image typically expands ~1.65x
                            logical_sz = int(info.file_size * 1.65)
                        part_map[norm] = PartitionRecord(
                            name=norm,
                            raw_size_bytes=logical_sz,
                            fs_type=fstype,
                            merged_into_sas=(norm in MERGED_SAS_PARTITIONS),
                            source_entry=info.filename,
                        )
                if has_super:
                    res.detected_format = "super_zip"
                    res.format_description_ru = "ZIP-архив с динамическим образом super.img"
                else:
                    res.detected_format = "images_zip"
                    res.format_description_ru = "ZIP-архив с раздельными образами разделов"
                res.partitions = list(part_map.values())

    # Case 3: TAR / TGZ / TAR.GZ Archive
    elif target.is_file() and (
        target.name.lower().endswith((".tgz", ".tar.gz", ".tar"))
        or tarfile.is_tarfile(target)
    ):
        part_map = {}
        has_super = False
        with tarfile.open(target, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                fname = Path(member.name).name
                norm = _normalize_partition_name(fname)
                if fname.lower().startswith("super.img"):
                    has_super = True
                if norm in ALL_TRACKED_PARTITIONS or norm == "super":
                    fstype = "tar_entry"
                    logical_sz = member.size
                    if fname.lower().endswith((".img", ".erofs", ".ext4")):
                        fobj = tf.extractfile(member)
                        if fobj is not None:
                            fstype, logical_sz = inspect_image_stream(fobj, member.size)
                    part_map[norm] = PartitionRecord(
                        name=norm,
                        raw_size_bytes=logical_sz,
                        fs_type=fstype,
                        merged_into_sas=(norm in MERGED_SAS_PARTITIONS),
                        source_entry=member.name,
                    )
        res.detected_format = "super_tgz" if has_super else "images_tgz"
        res.format_description_ru = (
            "TAR/TGZ-архив с образом super.img"
            if has_super
            else "TAR/TGZ-архив с образами разделов"
        )
        res.partitions = list(part_map.values())

    # Case 4: Standalone payload.bin or .img file
    elif target.is_file():
        with open(target, "rb") as fh:
            magic4 = fh.read(4)
        if magic4 == CRAU_MAGIC:
            res.detected_format = "payload_bin"
            res.format_description_ru = "Бинарный OTA-пакет payload.bin (CrAU Protobuf)"
            with open(target, "rb") as fh:
                bsize, is_inc, sec_patch, dyn_groups, parts = parse_payload_bin_stream(
                    fh, target.name
                )
            res.block_size = bsize
            res.is_incremental_ota = is_inc
            res.security_patch_level = sec_patch
            res.dynamic_groups = dyn_groups
            res.partitions = parts
        else:
            fsize = target.stat().st_size
            with open(target, "rb") as fh:
                fstype, logical_sz = inspect_image_stream(fh, fsize)
            norm = _normalize_partition_name(target.name)
            if fstype == "lp_super" or norm == "super":
                res.detected_format = "super_img"
                res.format_description_ru = f"Образ динамического раздела super.img ({fstype})"
                lp_parts = _try_parse_lp_super_partitions(target)
                if lp_parts:
                    res.partitions = lp_parts
                else:
                    res.partitions = [
                        PartitionRecord(
                            name="super",
                            raw_size_bytes=logical_sz,
                            fs_type=fstype,
                            merged_into_sas=False,
                            source_entry=target.name,
                        )
                    ]
            else:
                res.detected_format = f"{fstype}_img"
                res.format_description_ru = f"Одиночный образ файловой системы ({fstype.upper()})"
                res.partitions = [
                    PartitionRecord(
                        name=norm,
                        raw_size_bytes=logical_sz,
                        fs_type=fstype,
                        merged_into_sas=(norm in MERGED_SAS_PARTITIONS),
                        source_entry=target.name,
                    )
                ]

    # Summarize discovered partitions & compute SAS budget
    by_name = {p.name: p for p in res.partitions}
    res.discovered_sas_partitions = [p.name for p in res.partitions if p.merged_into_sas]
    res.discovered_oplus_partitions = [
        name
        for name in (PRIMARY_OPLUS_PARTITIONS + EXTENDED_OPLUS_PARTITIONS)
        if name in by_name
    ]
    res.missing_core_partitions = [name for name in CORE_SAS_PARTITIONS if name not in by_name]

    raw_sas, est_sas = _estimate_flattened_sas_bytes(res.partitions, is_extracted_tree)
    res.raw_sas_total_bytes = raw_sas
    res.estimated_sas_bytes = est_sas
    if sys_max > 0:
        res.utilization_percent = round((est_sas / sys_max) * 100.0, 2)

    # Evaluate Russian compatibility verdict
    _evaluate_verdict(res, by_name)
    return res


def _fmt_gb(num_bytes: int) -> str:
    gb_dec = num_bytes / 1_000_000_000
    gib = num_bytes / (1024**3)
    return f"{gb_dec:.2f} ГБ ({gib:.2f} GiB / {num_bytes:,} байт)".replace(",", " ")


def _evaluate_verdict(res: DonorAnalysisResult, by_name: Dict[str, PartitionRecord]) -> None:
    if res.is_incremental_ota or res.ota_metadata.get("ota-type", "").upper() == "BRICK":
        res.verdict = "INCOMPATIBLE"
        res.verdict_title_ru = (
            "НЕСОВМЕСТИМО — Обнаружен инкрементальный (Delta) OTA-патч вместо полной прошивки!"
        )
        res.verdict_details_ru.append(
            "Для портирования на POCO C40 (frost) необходим ПОЛНЫЙ (Full OTA) архив прошивки (размер обычно 3.2–5.0 ГБ)."
        )
        return

    # Unpacked super.img inside zip/tgz where inner partitions aren't visible until lpunpack
    if "super" in by_name and "system" not in by_name:
        super_sz = by_name["super"].raw_size_bytes
        res.verdict = "WARNING"
        res.verdict_title_ru = (
            "УСЛОВНО СОВМЕСТИМО — Контейнер super.img обнаружен (внутренние разделы будут проверены после lpunpack)"
        )
        res.verdict_details_ru.append(
            f"Логический размер super.img донора: {_fmt_gb(super_sz)}. Этап './forge.sh fetch' автоматически распакует разделы через simg2img + lpunpack."
        )
        return

    if "system" not in by_name:
        if len(by_name) == 1:
            only = next(iter(by_name.values()))
            res.verdict = "WARNING"
            res.verdict_title_ru = (
                f"ЧАСТИЧНЫЙ ОБРАЗ — Передан одиночный раздел '{only.name}' ({only.fs_type}), отсутствует полный набор ROM"
            )
            res.verdict_details_ru.append(
                f"Размер раздела '{only.name}': {_fmt_gb(only.raw_size_bytes)}. Для полной сборки укажите архив со всеми разделами (system + product + system_ext + my_*)."
            )
            return

        res.verdict = "INCOMPATIBLE"
        res.verdict_title_ru = "НЕСОВМЕСТИМО — В архиве/каталоге не найден базовый раздел 'system'!"
        res.verdict_details_ru.append(
            "Проверьте, что вы указали прошивку RealmeUI 3.0 / OxygenOS 12.1 / ColorOS 12.1, а не архив с ядром или патчем."
        )
        return

    if res.discovered_oplus_partitions:
        res.verdict_details_ru.append(
            f"Найдены фирменные разделы Oplus ({len(res.discovered_oplus_partitions)} шт.): {', '.join(res.discovered_oplus_partitions)}."
        )
    else:
        res.verdict_details_ru.append(
            "Фирменные разделы my_* не обнаружены (похоже на чистый AOSP/GSI или уже объединённый SAS-образ)."
        )

    if res.missing_core_partitions:
        res.verdict_details_ru.append(
            f"Примечание: разделы {', '.join(res.missing_core_partitions)} отсутствуют отдельно (возможно, уже встроены в system)."
        )

    if res.estimated_sas_bytes <= res.frost_system_max_bytes:
        headroom_mb = (res.frost_system_max_bytes - res.estimated_sas_bytes) / (1024 * 1024)
        res.verdict = "COMPATIBLE"
        res.recommended_profile = "realmeui3_max"
        res.verdict_title_ru = (
            "СОВМЕСТИМО — Отличный донор для POCO C40 (frost)! Укладывается в бюджет system.img (3.75 ГБ)"
        )
        res.verdict_details_ru.append(
            f"Запас свободного места в целевом SAS system.img: ~{headroom_mb:.0f} МиБ (загрузка бюджета: {res.utilization_percent:.1f}%)."
        )
        res.verdict_details_ru.append(
            "Рекомендуемый профиль сборки: 'realmeui3_max' (максимальный кастом со всеми фишками Oplus)."
        )
    elif res.estimated_sas_bytes <= res.frost_slot_group_max_bytes:
        over_mb = (res.estimated_sas_bytes - res.frost_system_max_bytes) / (1024 * 1024)
        res.verdict = "WARNING"
        res.recommended_profile = "oxygenos12_clean"
        res.verdict_title_ru = (
            f"УСЛОВНО СОВМЕСТИМО — Превышение базового лимита 3.75 ГБ на ~{over_mb:.0f} МиБ (потребуется агрессивный деблоат)"
        )
        res.verdict_details_ru.append(
            "Сборка помещается в слот super POCO C40 (4.65 ГБ), но превышает стандартный лимит FROST_SYSTEM_IMAGE_MAX_BYTES (3.75 ГБ)."
        )
        res.verdict_details_ru.append(
            "Рекомендуется выбрать профиль 'oxygenos12_clean' для автоматического удаления тяжёлых HeyTap/Oplus-приложений из my_stock/my_heytap."
        )
    else:
        over_mb = (res.estimated_sas_bytes - res.frost_slot_group_max_bytes) / (1024 * 1024)
        res.verdict = "INCOMPATIBLE"
        res.verdict_title_ru = (
            f"НЕСОВМЕСТИМО — Критический перевес объёма (+{over_mb:.0f} МиБ сверх лимита слота super 4.65 ГБ)!"
        )
        res.verdict_details_ru.append(
            "Даже после освобождения product_a/system_ext_a в fastbootd данный донор не поместится на раздел super POCO C40 без ручного вырезания крупных пакетов."
        )


def print_russian_report(res: DonorAnalysisResult) -> None:
    use_color = sys.stdout.isatty() or os.environ.get("TERM", "") not in ("", "dumb")
    c_reset = "\033[0m" if use_color else ""
    c_bold = "\033[1m" if use_color else ""
    c_cyan = "\033[1;36m" if use_color else ""
    c_green = "\033[1;32m" if use_color else ""
    c_yellow = "\033[1;33m" if use_color else ""
    c_red = "\033[1;31m" if use_color else ""

    v_color = c_green if res.verdict == "COMPATIBLE" else (c_yellow if res.verdict == "WARNING" else c_red)

    print(f"{c_cyan}=============================================================================={c_reset}")
    print(f"{c_bold}  FROST OXYGEN/REALME FORGE — ПРЕДВАРИТЕЛЬНЫЙ АНАЛИЗ ДОНОРА (POCO C40 / frost){c_reset}")
    print(f"{c_cyan}=============================================================================={c_reset}")
    print(f"  Источник           : {res.target_path}")
    print(f"  Формат контейнера  : {res.format_description_ru} [{res.detected_format}]")
    if res.security_patch_level:
        print(f"  Патч безопасности  : {res.security_patch_level}")
    if res.ota_metadata.get("post-build"):
        print(f"  Сборка донора      : {res.ota_metadata['post-build']}")
    print(f"{c_cyan}------------------------------------------------------------------------------{c_reset}")

    if res.partitions:
        print(f"  {'Раздел':<18} {'Тип ФС/контейнер':<18} {'Размер':>16}   {'В SAS system.img'}")
        print(f"  {'-' * 18} {'-' * 18} {'-' * 16}   {'-' * 16}")
        for p in sorted(res.partitions, key=lambda x: (not x.merged_into_sas, -x.raw_size_bytes, x.name)):
            mb_str = f"{p.raw_size_bytes / (1024 * 1024):10.2f} МиБ"
            sas_flag = f"{c_green}ДА (слияние){c_reset}" if p.merged_into_sas else "пропуск (сток frost)"
            print(f"  {p.name:<18} {p.fs_type:<18} {mb_str:>16}   {sas_flag}")
        print(f"{c_cyan}------------------------------------------------------------------------------{c_reset}")

    print(f"  Сырой объём SAS-разделов донора     : {_fmt_gb(res.raw_sas_total_bytes)}")
    print(f"  Оценка итогового SAS system.img     : {_fmt_gb(res.estimated_sas_bytes)}")
    print(f"  Лимит POCO C40 system.img (бюджет)  : {_fmt_gb(res.frost_system_max_bytes)}")
    print(f"  Максимум слота super (A/B группа)   : {_fmt_gb(res.frost_slot_group_max_bytes)}")
    print(f"  Использование бюджета system.img    : {res.utilization_percent:.1f}%")
    print(f"{c_cyan}------------------------------------------------------------------------------{c_reset}")
    print(f"  ВЕРДИКТ: {v_color}{res.verdict_title_ru}{c_reset}")
    for line in res.verdict_details_ru:
        print(f"   • {line}")
    print(f"{c_cyan}=============================================================================={c_reset}")


# ==============================================================================
# Built-in Self-Test (--check) — Zero External Dependencies
# ==============================================================================


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _proto_varint_field(fnum: int, val: int) -> bytes:
    return _encode_varint((fnum << 3) | 0) + _encode_varint(val)


def _proto_bytes_field(fnum: int, data: bytes) -> bytes:
    return _encode_varint((fnum << 3) | 2) + _encode_varint(len(data)) + data


def _build_synthetic_payload_bin(part_sizes: Dict[str, int], security_patch: str = "2023-10-05") -> bytes:
    manifest = bytearray()
    # block_size = 4096 (field 3)
    manifest += _proto_varint_field(3, 4096)
    # minor_version = 0 (field 12 — full OTA)
    manifest += _proto_varint_field(12, 0)
    # PartitionUpdate entries (field 13)
    for pname, psize in part_sizes.items():
        pinfo = _proto_varint_field(1, psize) + _proto_bytes_field(2, b"\xaa" * 32)
        pupdate = (
            _proto_bytes_field(1, pname.encode("utf-8"))
            + _proto_bytes_field(4, b"erofs")
            + _proto_bytes_field(7, pinfo)
        )
        manifest += _proto_bytes_field(13, pupdate)
    # security_patch_level (field 18)
    manifest += _proto_bytes_field(18, security_patch.encode("utf-8"))

    header = CRAU_MAGIC + struct.pack(">QQI", 2, len(manifest), 0)
    return header + bytes(manifest)


def run_self_check() -> int:
    with tempfile.TemporaryDirectory(prefix="frost_verify_donor_chk_") as tmp:
        tmp_dir = Path(tmp)

        # 1. Test OTA ZIP with synthetic CrAU v2 payload.bin (RealmeUI 3.0 layout)
        ota_zip = tmp_dir / "RealmeUI3_RMX_FullOTA.zip"
        synth_payload = _build_synthetic_payload_bin(
            {
                "system": 1_150_000_000,
                "system_ext": 420_000_000,
                "product": 680_000_000,
                "my_product": 390_000_000,
                "my_stock": 510_000_000,
                "my_heytap": 320_000_000,
                "my_region": 18_000_000,
                "my_bigball": 95_000_000,
                "vendor": 920_000_000,
            }
        )
        with zipfile.ZipFile(ota_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("payload.bin", synth_payload)
            zf.writestr(
                "META-INF/com/android/metadata",
                "ota-type=AB\npost-build=RMX3363_11_C.14\n",
            )

        res_ota = analyze_donor(ota_zip)
        assert res_ota.detected_format == "payload_ota_zip", f"Unexpected format: {res_ota.detected_format}"
        assert res_ota.verdict == "COMPATIBLE", f"Expected COMPATIBLE, got {res_ota.verdict}"
        assert set(PRIMARY_OPLUS_PARTITIONS).issubset(set(res_ota.discovered_oplus_partitions))
        assert res_ota.security_patch_level == "2023-10-05"
        assert 2_500_000_000 < res_ota.estimated_sas_bytes <= res_ota.frost_system_max_bytes

        # 2. Test Android Sparse + EROFS .img detection
        sparse_img = tmp_dir / "system.img"
        erofs_chunk = bytearray(4096)
        struct.pack_into("<I", erofs_chunk, 0x400, EROFS_MAGIC)
        erofs_chunk[0x400 + 12] = 12  # 4096-byte blocks
        struct.pack_into("<I", erofs_chunk, 0x400 + 36, 262144)  # 1 GiB
        sparse_hdr = struct.pack(
            "<IHHHHIIII",
            SPARSE_MAGIC,
            1,
            0,
            28,
            12,
            4096,
            262144,  # 1 GiB logical size
            1,
            0,
        )
        raw_chunk_hdr = struct.pack("<HHII", 0xCAC1, 0, 1, 12 + len(erofs_chunk))
        sparse_img.write_bytes(sparse_hdr + raw_chunk_hdr + bytes(erofs_chunk))

        res_img = analyze_donor(sparse_img)
        assert res_img.detected_format == "sparse+erofs_img", f"Got {res_img.detected_format}"
        assert res_img.partitions[0].raw_size_bytes == 262144 * 4096

        # 3. Test oversized donor detection (>4.65 GB -> INCOMPATIBLE)
        huge_bin = tmp_dir / "oversized_payload.bin"
        huge_bin.write_bytes(
            _build_synthetic_payload_bin(
                {
                    "system": 2_800_000_000,
                    "product": 1_800_000_000,
                    "my_stock": 1_500_000_000,
                }
            )
        )
        res_huge = analyze_donor(huge_bin)
        assert res_huge.verdict == "INCOMPATIBLE", f"Expected INCOMPATIBLE, got {res_huge.verdict}"

    print("[VERIFY-DONOR-CHECK] OK: CrAU v2 Protobuf, Sparse+EROFS, и расчёт бюджета SAS для frost (3.75 ГБ) прошли самопроверку.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_donor.py",
        description=(
            "Предварительный анализатор совместимости донорской прошивки "
            "(RealmeUI 3.0 / OxygenOS 12.1 / ColorOS 12.1) для POCO C40 (frost)."
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="Путь к архиву прошивки (.zip/.tgz), payload.bin, образу (.img) или распакованной папке",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Вывести подробный отчёт в машиночитаемом формате JSON (UTF-8)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Запустить встроенную офлайн-самопроверку парсеров CrAU Protobuf / Sparse / EROFS",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    _configure_utf8_console()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.check:
        return run_self_check()

    if not args.target:
        parser.error("необходимо указать путь <zip_or_dir_or_img> или флаг --check")

    result = analyze_donor(Path(args.target))
    if args.json:
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    else:
        print_russian_report(result)

    return 0 if result.verdict in ("COMPATIBLE", "WARNING") else 2


if __name__ == "__main__":
    raise SystemExit(main())
