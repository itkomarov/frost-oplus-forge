#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pure-Python AVB 2.0 Disabled-Verity vbmeta Builder

Constructs a bit-exact, spec-compliant Android Verified Boot 2.0 (libavb 1.1+)
`AvbVBMetaImageHeader` (256 bytes, big-endian, padded to a 4096-byte page block)
with zero external dependencies so both Windows hosts and Linux VDS instances
produce an identical disabled-verity `vbmeta.img` without requiring `avbtool`.

Reference layout (`external/avb/libavb/avb_vbmeta_image.h`):
  Offset  Size  Type       Field
  0       4     uint8[4]   magic ("AVB0")
  4       4     uint32_be  required_libavb_version_major (1)
  8       4     uint32_be  required_libavb_version_minor (1)
  12      8     uint64_be  authentication_data_block_size (0)
  20      8     uint64_be  auxiliary_data_block_size (0)
  28      4     uint32_be  algorithm_type (0 = AVB_ALGORITHM_TYPE_NONE)
  32      8     uint64_be  hash_offset (0)
  40      8     uint64_be  hash_size (0)
  48      8     uint64_be  signature_offset (0)
  56      8     uint64_be  signature_size (0)
  64      8     uint64_be  public_key_offset (0)
  72      8     uint64_be  public_key_size (0)
  80      8     uint64_be  public_key_metadata_offset (0)
  88      8     uint64_be  public_key_metadata_size (0)
  96      8     uint64_be  descriptors_offset (0)
  104     8     uint64_be  descriptors_size (0)
  112     8     uint64_be  rollback_index (0)
  120     4     uint32_be  flags (3 = HASHTREE_DISABLED | VERITY_DISABLED)
  124     4     uint32_be  rollback_index_location (0)
  128     48    uint8[48]  release_string (NUL-padded UTF-8/ASCII)
  176     80    uint8[80]  reserved (zeros)
  Total header = 256 bytes; image padded with zeros to 4096 bytes.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

AVB_MAGIC: bytes = b"AVB0"
AVB_VERSION_MAJOR: int = 1
AVB_VERSION_MINOR: int = 1
AVB_ALGORITHM_TYPE_NONE: int = 0

AVB_FLAG_HASHTREE_DISABLED: int = 1 << 0  # 0x01
AVB_FLAG_VERITY_DISABLED: int = 1 << 1    # 0x02
AVB_FLAGS_DISABLED_ALL: int = AVB_FLAG_HASHTREE_DISABLED | AVB_FLAG_VERITY_DISABLED  # 0x03

AVB_VBMETA_IMAGE_HEADER_SIZE: int = 256
AVB_VBMETA_BLOCK_SIZE: int = 4096
AVB_RELEASE_STRING_SIZE: int = 48
AVB_RESERVED_SIZE: int = 80
AVB_FLAGS_OFFSET: int = 120

DEFAULT_RELEASE_STRING: str = "avbtool 1.2.0 frost-forge"

# Network (big-endian) binary format for the 256-byte AvbVBMetaImageHeader
_HEADER_STRUCT = struct.Struct(">4s2I2QI11Q2I48s80s")

if _HEADER_STRUCT.size != AVB_VBMETA_IMAGE_HEADER_SIZE:
    raise AssertionError(
        f"AvbVBMetaImageHeader size mismatch: expected {AVB_VBMETA_IMAGE_HEADER_SIZE}, "
        f"got {_HEADER_STRUCT.size}"
    )


def _encode_release_string(release_string: str | bytes) -> bytes:
    raw = release_string.encode("utf-8") if isinstance(release_string, str) else bytes(release_string)
    # AVB spec requires release_string[48] to be NUL-terminated (max 47 payload bytes + 1 NUL).
    max_payload = AVB_RELEASE_STRING_SIZE - 1
    if len(raw) > max_payload:
        raw = raw[:max_payload]
    return raw.ljust(AVB_RELEASE_STRING_SIZE, b"\x00")


def build_vbmeta_bytes(
    flags: int = AVB_FLAGS_DISABLED_ALL,
    release_string: str | bytes = DEFAULT_RELEASE_STRING,
    major: int = AVB_VERSION_MAJOR,
    minor: int = AVB_VERSION_MINOR,
    rollback_index: int = 0,
    rollback_index_location: int = 0,
    pad_to: int = AVB_VBMETA_BLOCK_SIZE,
) -> bytes:
    """Construct a spec-compliant AVB 2.0 vbmeta image byte buffer."""
    if not (0 <= flags <= 0xFFFFFFFF):
        raise ValueError(f"flags out of uint32 range: {flags}")
    if pad_to < AVB_VBMETA_IMAGE_HEADER_SIZE:
        raise ValueError(
            f"pad_to ({pad_to}) must be >= {AVB_VBMETA_IMAGE_HEADER_SIZE}"
        )
    if pad_to % AVB_VBMETA_IMAGE_HEADER_SIZE != 0:
        raise ValueError(
            f"pad_to ({pad_to}) must be a multiple of {AVB_VBMETA_IMAGE_HEADER_SIZE}"
        )

    rel_bytes = _encode_release_string(release_string)
    reserved = b"\x00" * AVB_RESERVED_SIZE

    header = _HEADER_STRUCT.pack(
        AVB_MAGIC,                  # magic[4]
        major,                      # required_libavb_version_major
        minor,                      # required_libavb_version_minor
        0,                          # authentication_data_block_size
        0,                          # auxiliary_data_block_size
        AVB_ALGORITHM_TYPE_NONE,    # algorithm_type
        0,                          # hash_offset
        0,                          # hash_size
        0,                          # signature_offset
        0,                          # signature_size
        0,                          # public_key_offset
        0,                          # public_key_size
        0,                          # public_key_metadata_offset
        0,                          # public_key_metadata_size
        0,                          # descriptors_offset
        0,                          # descriptors_size
        rollback_index,             # rollback_index
        flags,                      # flags (offset 120..123)
        rollback_index_location,    # rollback_index_location (offset 124..127)
        rel_bytes,                  # release_string[48] (offset 128..175)
        reserved,                   # reserved[80] (offset 176..255)
    )

    padding_len = pad_to - len(header)
    return header + (b"\x00" * padding_len)


def parse_vbmeta_header(data: bytes) -> Dict[str, Any]:
    """Unpack and validate the 256-byte AvbVBMetaImageHeader from raw image bytes."""
    if len(data) < AVB_VBMETA_IMAGE_HEADER_SIZE:
        raise ValueError(
            f"vbmeta buffer too short ({len(data)} bytes; need >= {AVB_VBMETA_IMAGE_HEADER_SIZE})"
        )

    unpacked = _HEADER_STRUCT.unpack(data[:AVB_VBMETA_IMAGE_HEADER_SIZE])
    magic = unpacked[0]
    if magic != AVB_MAGIC:
        raise ValueError(f"Invalid AVB magic: expected {AVB_MAGIC!r}, got {magic!r}")

    rel_raw: bytes = unpacked[19]
    rel_str = rel_raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")

    return {
        "magic": magic,
        "required_libavb_version_major": unpacked[1],
        "required_libavb_version_minor": unpacked[2],
        "authentication_data_block_size": unpacked[3],
        "auxiliary_data_block_size": unpacked[4],
        "algorithm_type": unpacked[5],
        "hash_offset": unpacked[6],
        "hash_size": unpacked[7],
        "signature_offset": unpacked[8],
        "signature_size": unpacked[9],
        "public_key_offset": unpacked[10],
        "public_key_size": unpacked[11],
        "public_key_metadata_offset": unpacked[12],
        "public_key_metadata_size": unpacked[13],
        "descriptors_offset": unpacked[14],
        "descriptors_size": unpacked[15],
        "rollback_index": unpacked[16],
        "flags": unpacked[17],
        "hashtree_disabled": bool(unpacked[17] & AVB_FLAG_HASHTREE_DISABLED),
        "verity_disabled": bool(unpacked[17] & AVB_FLAG_VERITY_DISABLED),
        "rollback_index_location": unpacked[18],
        "release_string": rel_str,
        "release_string_raw": rel_raw,
        "reserved": unpacked[20],
        "image_size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def write_vbmeta_image(
    out_path: Path | str,
    flags: int = AVB_FLAGS_DISABLED_ALL,
    release_string: str | bytes = DEFAULT_RELEASE_STRING,
    pad_to: int = AVB_VBMETA_BLOCK_SIZE,
) -> Path:
    """Build and write a validated 4096-byte disabled-verity vbmeta.img to disk."""
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = build_vbmeta_bytes(
        flags=flags,
        release_string=release_string,
        pad_to=pad_to,
    )
    # Self-verify generated bytes before committing to disk
    parsed = parse_vbmeta_header(payload)
    if parsed["magic"] != AVB_MAGIC or parsed["flags"] != flags or len(payload) != pad_to:
        raise RuntimeError("Internal AVB header self-verification failed")

    dest.write_bytes(payload)
    return dest


# Ergonomic aliases for callers and test harnesses
make_vbmeta = write_vbmeta_image
generate_vbmeta = write_vbmeta_image
create_vbmeta = write_vbmeta_image


def run_self_test() -> Dict[str, Any]:
    """Verify binary layout, big-endian offsets, flags, and release string."""
    img = build_vbmeta_bytes()
    assert len(img) == AVB_VBMETA_BLOCK_SIZE, f"Expected 4096 bytes, got {len(img)}"
    assert img[0:4] == b"AVB0", f"Bad magic: {img[0:4]!r}"
    assert struct.unpack(">I", img[4:8])[0] == 1, "major != 1"
    assert struct.unpack(">I", img[8:12])[0] == 1, "minor != 1"
    assert struct.unpack(">I", img[120:124])[0] == 3, "flags != 3"
    assert img[123] == 0x03, "LSB of flags at offset 123 != 0x03"
    assert img[128:153] == b"avbtool 1.2.0 frost-forge", f"Bad release_string: {img[128:176]!r}"
    assert img[153:176] == b"\x00" * (48 - 25), "release_string not NUL-padded"
    assert img[176:256] == b"\x00" * 80, "reserved[80] not zeroed"
    assert img[256:4096] == b"\x00" * (4096 - 256), "block padding not zeroed"
    return parse_vbmeta_header(img)


def build_arg_parser() -> argparse.ArgumentParser:
    default_out = Path(__file__).resolve().parents[2] / "out" / "vbmeta.img"
    parser = argparse.ArgumentParser(
        description="Pure-Python AVB 2.0 disabled-verity vbmeta.img generator for POCO C40 (frost)."
    )
    parser.add_argument(
        "--out",
        "-o",
        type=Path,
        default=None,
        help=f"Destination path for generated vbmeta.img (default: {default_out})",
    )
    parser.add_argument(
        "--flags",
        type=lambda v: int(v, 0),
        default=AVB_FLAGS_DISABLED_ALL,
        help="AVB header flags uint32 (default: 0x03 = HASHTREE_DISABLED | VERITY_DISABLED)",
    )
    parser.add_argument(
        "--release-string",
        type=str,
        default=DEFAULT_RELEASE_STRING,
        help=f"48-byte AVB release string (default: '{DEFAULT_RELEASE_STRING}')",
    )
    parser.add_argument(
        "--pad-to",
        type=int,
        default=AVB_VBMETA_BLOCK_SIZE,
        help=f"Total padded image byte length (default: {AVB_VBMETA_BLOCK_SIZE})",
    )
    parser.add_argument(
        "--verify",
        type=Path,
        default=None,
        help="Inspect and validate an existing vbmeta.img instead of generating one",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run in-memory AVB 2.0 header struct self-test without writing files",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        info = run_self_test()
        print(
            f"[VBMETA-OK] Self-test passed: magic={info['magic'].decode('ascii')} "
            f"libavb={info['required_libavb_version_major']}.{info['required_libavb_version_minor']} "
            f"flags=0x{info['flags']:02x} size={info['image_size']} sha256={info['sha256']}"
        )
        return 0

    if args.verify is not None:
        raw = args.verify.read_bytes()
        info = parse_vbmeta_header(raw)
        print(
            f"[VBMETA-VERIFY] {args.verify}: magic={info['magic'].decode('ascii')} "
            f"libavb={info['required_libavb_version_major']}.{info['required_libavb_version_minor']} "
            f"flags=0x{info['flags']:02x} (hashtree_disabled={info['hashtree_disabled']}, "
            f"verity_disabled={info['verity_disabled']}) release='{info['release_string']}' "
            f"size={info['image_size']} sha256={info['sha256']}"
        )
        return 0

    out_path = args.out or (Path(__file__).resolve().parents[2] / "out" / "vbmeta.img")
    run_self_test()
    written = write_vbmeta_image(
        out_path=out_path,
        flags=args.flags,
        release_string=args.release_string,
        pad_to=args.pad_to,
    )
    info = parse_vbmeta_header(written.read_bytes())
    print(
        f"[VBMETA-GEN] Wrote {written} ({info['image_size']} bytes) | "
        f"magic={info['magic'].decode('ascii')} "
        f"libavb={info['required_libavb_version_major']}.{info['required_libavb_version_minor']} "
        f"flags=0x{info['flags']:02x} release='{info['release_string']}' "
        f"sha256={info['sha256']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
