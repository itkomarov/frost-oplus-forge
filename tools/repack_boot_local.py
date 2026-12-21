#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Cross-Platform Boot Header v3 Repacker (Windows & Linux)
Swaps compiled `Image.gz` (Linux 5.4.242 + KernelSU-Next + SUSFS v2.4.0) into a stock
POCO C40 (`frost`) Boot Header v3 `boot.img` while preserving the exact `lz4_legacy`
ramdisk, kernel cmdline, and OS version/patch-level metadata — zero external binaries
required (`magiskboot` / WSL not needed on Windows!).
"""
from __future__ import annotations

import argparse
import gzip
import struct
import sys
import tempfile
from pathlib import Path

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from lib.python_common import log_info, sha256_file  # noqa: E402

BOOT_MAGIC = b"ANDROID!"
BOOT_HEADER_V3_FMT = "<8s4I4II1536s"
BOOT_HEADER_V3_SIZE = struct.calcsize(BOOT_HEADER_V3_FMT)  # 1580 bytes
PAGE_SIZE = 4096
LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"


def align_page(size: int) -> int:
    return (size + PAGE_SIZE - 1) & ~(PAGE_SIZE - 1)


def pad_to_page(data: bytes) -> bytes:
    rem = len(data) % PAGE_SIZE
    return data if rem == 0 else data + (b"\x00" * (PAGE_SIZE - rem))


def repack_boot_v3(stock_boot: Path, kernel_gz: Path, out_boot: Path) -> dict:
    stock_bytes = stock_boot.read_bytes()
    if len(stock_bytes) < PAGE_SIZE:
        raise ValueError(f"Stock boot.img too small ({len(stock_bytes)} bytes): {stock_boot}")

    (
        magic,
        old_kernel_size,
        ramdisk_size,
        os_version,
        header_size,
        r0,
        r1,
        r2,
        r3,
        header_version,
        cmdline_raw,
    ) = struct.unpack(BOOT_HEADER_V3_FMT, stock_bytes[:BOOT_HEADER_V3_SIZE])

    if magic != BOOT_MAGIC:
        raise ValueError(f"Invalid Android boot magic {magic!r} in {stock_boot}")
    if header_version != 3:
        raise ValueError(
            f"POCO C40 (frost) requires Boot Image Header v3, got v{header_version} in {stock_boot}"
        )

    ramdisk_offset = PAGE_SIZE + align_page(old_kernel_size)
    ramdisk_end = ramdisk_offset + ramdisk_size
    if len(stock_bytes) < ramdisk_end:
        raise ValueError(
            f"Truncated stock boot.img: ramdisk end ({ramdisk_end}) exceeds file size ({len(stock_bytes)})"
        )

    ramdisk_bytes = stock_bytes[ramdisk_offset:ramdisk_end]
    if ramdisk_size >= 4 and ramdisk_bytes[:4] != LZ4_LEGACY_MAGIC:
        raise ValueError(
            f"Unexpected ramdisk compression magic {ramdisk_bytes[:4].hex()} "
            f"(expected lz4_legacy {LZ4_LEGACY_MAGIC.hex()})"
        )

    kernel_bytes = kernel_gz.read_bytes()
    if len(kernel_bytes) < 18 or kernel_bytes[:2] != b"\x1f\x8b":
        raise ValueError(f"Kernel image is not a valid gzip stream (Image.gz): {kernel_gz}")
    # Verify gzip stream integrity
    decomp_probe = gzip.decompress(kernel_bytes)
    if len(decomp_probe) < 64:
        raise ValueError(f"Decompressed Image payload unexpectedly small ({len(decomp_probe)} bytes)")

    new_header = struct.pack(
        BOOT_HEADER_V3_FMT,
        BOOT_MAGIC,
        len(kernel_bytes),
        ramdisk_size,
        os_version,
        BOOT_HEADER_V3_SIZE,
        r0,
        r1,
        r2,
        r3,
        3,
        cmdline_raw,
    )

    assembled = pad_to_page(new_header) + pad_to_page(kernel_bytes) + pad_to_page(ramdisk_bytes)
    out_boot.parent.mkdir(parents=True, exist_ok=True)
    out_boot.write_bytes(assembled)

    digest = sha256_file(out_boot)
    sha_path = out_boot.with_name(out_boot.name + ".sha256")
    sha_path.write_text(f"{digest}  {out_boot.name}\n", encoding="utf-8", newline="\n")

    cmdline_str = cmdline_raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    return {
        "out_boot": str(out_boot),
        "total_bytes": len(assembled),
        "old_kernel_bytes": old_kernel_size,
        "new_kernel_bytes": len(kernel_bytes),
        "decompressed_kernel_bytes": len(decomp_probe),
        "ramdisk_bytes": ramdisk_size,
        "cmdline": cmdline_str,
        "sha256": digest,
    }


def run_self_check() -> int:
    with tempfile.TemporaryDirectory(prefix="frost_bootv3_chk_") as td:
        tp = Path(td)
        old_kern = gzip.compress(b"OLD_STOCK_KERNEL_5_4_219_" * 64)
        new_kern = gzip.compress(b"NEW_FROST_KERNEL_5_4_242_KSU_SUSFS_" * 128)
        fake_ramdisk = LZ4_LEGACY_MAGIC + b"FROST_INIT_RAMDISK_PAYLOAD" * 50
        cmdline = b"console=ttyMSM0,115200n8 androidboot.hardware=jr510\x00".ljust(1536, b"\x00")

        hdr = struct.pack(
            BOOT_HEADER_V3_FMT,
            BOOT_MAGIC,
            len(old_kern),
            len(fake_ramdisk),
            0x16000143,
            BOOT_HEADER_V3_SIZE,
            0,
            0,
            0,
            0,
            3,
            cmdline,
        )
        stock_img = tp / "stock_boot.img"
        stock_img.write_bytes(pad_to_page(hdr) + pad_to_page(old_kern) + pad_to_page(fake_ramdisk))

        kern_gz = tp / "Image.gz"
        kern_gz.write_bytes(new_kern)

        out_img = tp / "boot_frost_ksu.img"
        info = repack_boot_v3(stock_img, kern_gz, out_img)

        raw_out = out_img.read_bytes()
        assert len(raw_out) % PAGE_SIZE == 0
        m, k_sz, r_sz, os_v, h_sz, _, _, _, _, h_ver, out_cmd = struct.unpack(
            BOOT_HEADER_V3_FMT, raw_out[:BOOT_HEADER_V3_SIZE]
        )
        assert m == BOOT_MAGIC and h_ver == 3 and h_sz == BOOT_HEADER_V3_SIZE
        assert k_sz == len(new_kern) and r_sz == len(fake_ramdisk) and os_v == 0x16000143
        assert out_cmd == cmdline
        assert raw_out[PAGE_SIZE : PAGE_SIZE + k_sz] == new_kern
        r_off = PAGE_SIZE + align_page(k_sz)
        assert raw_out[r_off : r_off + r_sz] == fake_ramdisk
        assert info["new_kernel_bytes"] == len(new_kern)

    print("[REPACK-BOOT-LOCAL-CHECK] OK: Boot Header v3 + lz4_legacy ramdisk repacker verified.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Pure-Python POCO C40 (frost) Boot Header v3 repacker for Windows & Linux."
    )
    parser.add_argument("--stock-boot", help="Path to stock POCO C40 boot.img (V13.0.17.0.RGFRUXM)")
    parser.add_argument("--kernel-gz", help="Path to compiled Image.gz (default: out/kernel/Image.gz)")
    parser.add_argument("--out-boot", help="Output boot.img path (default: out/boot.img)")
    parser.add_argument("--check", action="store_true", help="Run offline Boot Header v3 round-trip self-test")
    args = parser.parse_args()

    if args.check:
        return run_self_check()

    if not args.stock_boot:
        parser.error("--stock-boot is required (or pass --check)")

    stock_path = Path(args.stock_boot)
    kern_path = Path(args.kernel_gz) if args.kernel_gz else (FORGE_ROOT / "out" / "kernel" / "Image.gz")
    out_path = Path(args.out_boot) if args.out_boot else (FORGE_ROOT / "out" / "boot.img")

    info = repack_boot_v3(stock_path, kern_path, out_path)
    log_info(
        f"Repacked Boot Header v3 -> {info['out_boot']} "
        f"(kernel={info['new_kernel_bytes']}B, ramdisk={info['ramdisk_bytes']}B, sha256={info['sha256'][:16]}...)"
    )
    log_info("Flash safely in bootloader fastboot (NEVER use 'fastboot boot' on JR510!):")
    log_info(f"  fastboot flash boot_a {info['out_boot']}")
    log_info(f"  fastboot flash boot_b {info['out_boot']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
