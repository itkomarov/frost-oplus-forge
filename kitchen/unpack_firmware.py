#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Universal Firmware Archive & Filesystem Unpacker
Handles:
  - OTA .zip with payload.bin (via payload-dumper-go)
  - Block OTA .zip with *.new.dat.br / *.new.dat + *.transfer.list (brotli + built-in sdat2img)
  - Fastboot / super .zip archives
  - Xiaomi Fastboot .tgz / .tar.gz archives (images/super.img + images/boot.img)
  - Standalone super.img, sparse/raw .img, .erofs, or pre-staged image directories
Unpacks super.img via lpunpack (with pure-Python LpMetadata v10 fallback),
unsparses via simg2img (with pure-Python sparse fallback), and extracts EROFS
(extract.erofs -x / fsck.erofs / 7z / loop) & EXT4 (debugfs / loop / 7z) while
persisting fs_config and file_contexts into <out-dir>/meta/.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from lib.python_common import log_info, log_warn, write_text_lf  # noqa: E402

SPARSE_HEADER_MAGIC = 0xED26FF3A
SPARSE_CHUNK_RAW = 0xCAC1
SPARSE_CHUNK_FILL = 0xCAC2
SPARSE_CHUNK_DONT_CARE = 0xCAC3
SPARSE_CHUNK_CRC32 = 0xCAC4

EROFS_SUPER_MAGIC_V1 = 0xE0F5E1E2
EXT4_SUPER_MAGIC = 0xEF53

LP_METADATA_GEOMETRY_MAGIC = 0x616C4467
LP_METADATA_HEADER_MAGIC = 0x414C5030
LP_TARGET_TYPE_LINEAR = 0
LP_SECTOR_SIZE = 512

STOCK_TARGET_PARTITIONS: Set[str] = {
    "system",
    "system_ext",
    "product",
    "vendor",
}

DONOR_TARGET_PARTITIONS: Set[str] = {
    "system",
    "system_ext",
    "product",
    "odm",
    "my_product",
    "my_stock",
    "my_heytap",
    "my_region",
    "my_bigball",
    "my_manifest",
    "my_carrier",
    "my_company",
    "my_engineering",
}

PASSTHROUGH_BOOT_IMAGES: Set[str] = {
    "boot.img",
    "vendor_boot.img",
    "vbmeta.img",
    "dtbo.img",
}


def build_tool_env() -> Dict[str, str]:
    env = os.environ.copy()
    tc_bin = str(FORGE_ROOT / "toolchain" / "bin")
    cur_path = env.get("PATH", "")
    env["PATH"] = f"{tc_bin}:/usr/local/bin:{cur_path}" if cur_path else f"{tc_bin}:/usr/local/bin"
    return env


def find_tool(name: str, env: Dict[str, str]) -> Optional[str]:
    return shutil.which(name, path=env.get("PATH"))


def detect_image_magic(img_path: Path) -> str:
    """Returns 'sparse', 'super_raw', 'erofs', 'ext4', or 'unknown'."""
    size = img_path.stat().st_size
    if size < 2048:
        return "unknown"
    with open(img_path, "rb") as fh:
        head = fh.read(8192)

    if len(head) >= 4 and struct.unpack_from("<I", head, 0)[0] == SPARSE_HEADER_MAGIC:
        return "sparse"
    if len(head) >= 0x1004 and struct.unpack_from("<I", head, 0x1000)[0] == LP_METADATA_GEOMETRY_MAGIC:
        return "super_raw"
    if len(head) >= 0x404 and struct.unpack_from("<I", head, 0x400)[0] == EROFS_SUPER_MAGIC_V1:
        return "erofs"
    if len(head) >= 0x43A and struct.unpack_from("<H", head, 0x438)[0] == EXT4_SUPER_MAGIC:
        return "ext4"
    return "unknown"


def normalize_partition_name(stem: str) -> str:
    clean = stem.lower()
    for suffix in (".raw", ".ext4", ".erofs", "_a", "_b"):
        if clean.endswith(suffix):
            clean = clean[: -len(suffix)]
    return clean


# ==============================================================================
# Sparse Image Unpacker (simg2img + Pure-Python Fallback)
# ==============================================================================
def unsparse_python(sparse_path: Path, raw_out: Path) -> None:
    with open(sparse_path, "rb") as fin, open(raw_out, "wb") as fout:
        hdr = fin.read(28)
        if len(hdr) < 28:
            raise ValueError(f"Truncated sparse header in {sparse_path}")
        (
            magic,
            major_ver,
            _minor_ver,
            file_hdr_sz,
            chunk_hdr_sz,
            blk_sz,
            _total_blks,
            total_chunks,
            _image_checksum,
        ) = struct.unpack("<IHHHHIIII", hdr)
        if magic != SPARSE_HEADER_MAGIC or major_ver != 1:
            raise ValueError(f"Unsupported sparse header in {sparse_path}: magic=0x{magic:x} v{major_ver}")
        if file_hdr_sz > 28:
            fin.seek(file_hdr_sz - 28, os.SEEK_CUR)

        for _ in range(total_chunks):
            chdr = fin.read(12)
            if len(chdr) < 12:
                raise ValueError(f"Truncated sparse chunk header in {sparse_path}")
            chunk_type, _reserved, chunk_sz, total_sz = struct.unpack("<HHII", chdr)
            if chunk_hdr_sz > 12:
                fin.seek(chunk_hdr_sz - 12, os.SEEK_CUR)
            payload_bytes = total_sz - chunk_hdr_sz
            out_bytes = chunk_sz * blk_sz

            if chunk_type == SPARSE_CHUNK_RAW:
                remaining = out_bytes
                while remaining > 0:
                    buf = fin.read(min(remaining, 4 * 1024 * 1024))
                    if not buf:
                        raise ValueError("Unexpected EOF inside SPARSE_CHUNK_RAW")
                    fout.write(buf)
                    remaining -= len(buf)
            elif chunk_type == SPARSE_CHUNK_FILL:
                fill_word = fin.read(4)
                if payload_bytes > 4:
                    fin.seek(payload_bytes - 4, os.SEEK_CUR)
                if fill_word == b"\x00\x00\x00\x00":
                    fout.seek(out_bytes, os.SEEK_CUR)
                else:
                    block_pat = fill_word * (blk_sz // 4)
                    for _ in range(chunk_sz):
                        fout.write(block_pat)
            elif chunk_type == SPARSE_CHUNK_DONT_CARE:
                if payload_bytes > 0:
                    fin.seek(payload_bytes, os.SEEK_CUR)
                fout.seek(out_bytes, os.SEEK_CUR)
            elif chunk_type == SPARSE_CHUNK_CRC32:
                if payload_bytes > 0:
                    fin.seek(payload_bytes, os.SEEK_CUR)
            else:
                raise ValueError(f"Unknown sparse chunk type 0x{chunk_type:x}")

        # Materialize trailing sparse file size if last chunk was DONT_CARE
        cur_pos = fout.tell()
        fout.truncate(cur_pos)


def ensure_raw_image(img_path: Path, work_dir: Path, env: Dict[str, str]) -> Tuple[Path, bool]:
    """If img_path is Android sparse, converts to raw image and returns (raw_path, created_temp)."""
    if detect_image_magic(img_path) != "sparse":
        return img_path, False

    raw_out = work_dir / f"{img_path.stem}.raw.img"
    simg2img = find_tool("simg2img", env)
    if simg2img:
        log_info(f"Converting sparse image {img_path.name} -> {raw_out.name} via simg2img...")
        subprocess.run([simg2img, str(img_path), str(raw_out)], env=env, check=True)
    else:
        log_info(f"Converting sparse image {img_path.name} -> {raw_out.name} via built-in unsparser...")
        unsparse_python(img_path, raw_out)
    return raw_out, True


# ==============================================================================
# Built-in Block OTA sdat2img Converter (.transfer.list + .new.dat -> .img)
# ==============================================================================
def parse_rangeset(src: str) -> List[Tuple[int, int]]:
    parts = [int(x) for x in src.strip().split(",")]
    count = parts[0]
    nums = parts[1:]
    if len(nums) != count or count % 2 != 0:
        raise ValueError(f"Malformed transfer.list rangeset: {src}")
    return [(nums[i], nums[i + 1]) for i in range(0, count, 2)]


def sdat2img_convert(transfer_list: Path, new_dat: Path, out_img: Path) -> None:
    block_size = 4096
    lines = [ln.strip() for ln in transfer_list.read_text(encoding="utf-8").splitlines() if ln.strip()]
    version = int(lines[0])
    total_blocks = int(lines[1])
    cmd_idx = 2
    if version >= 2:
        cmd_idx = 4  # skip stash entries + max stashed blocks

    commands: List[Tuple[str, List[Tuple[int, int]]]] = []
    max_block = total_blocks
    for line in lines[cmd_idx:]:
        tokens = line.split(" ")
        cmd = tokens[0]
        if cmd in ("new", "erase", "zero") and len(tokens) >= 2:
            ranges = parse_rangeset(tokens[1])
            for _, end_blk in ranges:
                if end_blk > max_block:
                    max_block = end_blk
            commands.append((cmd, ranges))

    out_img.parent.mkdir(parents=True, exist_ok=True)
    with open(new_dat, "rb") as fdat, open(out_img, "wb") as fout:
        fout.truncate(max_block * block_size)
        for cmd, ranges in commands:
            if cmd != "new":
                continue
            for begin_blk, end_blk in ranges:
                fout.seek(begin_blk * block_size)
                remaining = (end_blk - begin_blk) * block_size
                while remaining > 0:
                    chunk = fdat.read(min(remaining, 4 * 1024 * 1024))
                    if not chunk:
                        raise ValueError(f"Unexpected EOF in {new_dat} during sdat2img")
                    fout.write(chunk)
                    remaining -= len(chunk)


# ==============================================================================
# Super Partition Unpacker (lpunpack + Pure-Python LpMetadata v10 Fallback)
# ==============================================================================
def lpunpack_python(super_raw: Path, out_dir: Path) -> List[Path]:
    """Pure-Python Android liblp LpMetadata v10.x unpacker for linear extents."""
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted: List[Path] = []

    with open(super_raw, "rb") as fh:
        fh.seek(0x1000)
        geom = fh.read(52)
        g_magic, _g_size, _g_sha, metadata_max_size, metadata_slot_count, _blk_sz = struct.unpack(
            "<II32sIII", geom
        )
        if g_magic != LP_METADATA_GEOMETRY_MAGIC:
            raise ValueError(f"Invalid LP geometry magic 0x{g_magic:x} in {super_raw}")

        # Primary metadata starts at 0x3000 (after 4KB Primary + 4KB Backup Geometry)
        meta_base = 0x3000
        fh.seek(meta_base)
        hdr_buf = fh.read(256)
        h_magic, _major, _minor, header_size = struct.unpack_from("<IHHI", hdr_buf, 0)
        if h_magic != LP_METADATA_HEADER_MAGIC:
            # Try backup metadata copies if slot 0 was zeroed
            found = False
            for slot in range(1, max(metadata_slot_count, 2) * 2):
                cand = meta_base + slot * metadata_max_size
                fh.seek(cand)
                hdr_buf = fh.read(256)
                if len(hdr_buf) >= 12:
                    h_magic, _major, _minor, header_size = struct.unpack_from("<IHHI", hdr_buf, 0)
                    if h_magic == LP_METADATA_HEADER_MAGIC:
                        meta_base = cand
                        found = True
                        break
            if not found:
                raise ValueError(f"Could not find valid LP metadata header in {super_raw}")

        # Table descriptors start at offset 76: partitions (12B), extents (12B)
        part_off, part_num, part_entry_sz = struct.unpack_from("<III", hdr_buf, 76)
        ext_off, ext_num, ext_entry_sz = struct.unpack_from("<III", hdr_buf, 88)

        tables_base = meta_base + header_size
        fh.seek(tables_base + ext_off)
        ext_raw = fh.read(ext_num * ext_entry_sz)
        extents: List[Tuple[int, int, int, int]] = []
        for idx in range(ext_num):
            eb = ext_raw[idx * ext_entry_sz : (idx + 1) * ext_entry_sz]
            num_sectors, target_type, target_data, target_source = struct.unpack_from("<QIQI", eb, 0)
            extents.append((num_sectors, target_type, target_data, target_source))

        fh.seek(tables_base + part_off)
        part_raw = fh.read(part_num * part_entry_sz)
        for idx in range(part_num):
            pb = part_raw[idx * part_entry_sz : (idx + 1) * part_entry_sz]
            raw_name, _attrs, first_ext, num_exts, _grp_idx = struct.unpack_from("<36sIIII", pb, 0)
            name = raw_name.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
            if not name or num_exts == 0:
                continue

            dest_img = out_dir / f"{name}.img"
            with open(dest_img, "wb") as pout:
                for e_idx in range(first_ext, first_ext + num_exts):
                    num_sectors, target_type, target_data, _src = extents[e_idx]
                    byte_len = num_sectors * LP_SECTOR_SIZE
                    if target_type == LP_TARGET_TYPE_LINEAR:
                        fh.seek(target_data * LP_SECTOR_SIZE)
                        rem = byte_len
                        while rem > 0:
                            buf = fh.read(min(rem, 4 * 1024 * 1024))
                            if not buf:
                                raise ValueError(f"EOF while unpacking extent for {name}")
                            pout.write(buf)
                            rem -= len(buf)
                    else:
                        pout.write(b"\x00" * byte_len)
            extracted.append(dest_img)

    return extracted


def unpack_super_image(super_img: Path, out_imgs_dir: Path, env: Dict[str, str]) -> List[Path]:
    raw_super, is_temp = ensure_raw_image(super_img, out_imgs_dir, env)
    lp_dir = out_imgs_dir / "super_logical"
    lp_dir.mkdir(parents=True, exist_ok=True)

    lpunpack_bin = find_tool("lpunpack", env)
    try:
        if lpunpack_bin:
            log_info(f"Unpacking dynamic super partition {raw_super.name} via lpunpack...")
            subprocess.run([lpunpack_bin, str(raw_super), str(lp_dir)], env=env, check=True)
            imgs = sorted(lp_dir.glob("*.img"))
        else:
            log_info(f"Unpacking dynamic super partition {raw_super.name} via built-in LpMetadata parser...")
            imgs = lpunpack_python(raw_super, lp_dir)
    finally:
        if is_temp and raw_super.exists():
            raw_super.unlink()

    return imgs


def select_best_logical_images(candidates: Iterable[Path], target_names: Set[str]) -> Dict[str, Path]:
    """
    Selects non-empty logical partition images, preferring `_a` over base over `_b`
    when multiple slot images exist.
    """
    grouped: Dict[str, List[Path]] = {}
    for p in candidates:
        if not p.is_file() or p.stat().st_size <= 4096:
            continue
        norm = normalize_partition_name(p.stem)
        if norm not in target_names:
            continue
        grouped.setdefault(norm, []).append(p)

    selected: Dict[str, Path] = {}
    for norm, paths in grouped.items():
        def _rank(path: Path) -> Tuple[int, int]:
            s = path.stem.lower()
            if s.endswith("_a"):
                prio = 0
            elif not s.endswith("_b"):
                prio = 1
            else:
                prio = 2
            return (prio, -path.stat().st_size)

        paths.sort(key=_rank)
        selected[norm] = paths[0]
    return selected


# ==============================================================================
# EROFS & EXT4 Filesystem Extraction + Metadata Discovery
# ==============================================================================
def infer_default_selinux_context(part_name: str, rel_path: str) -> str:
    clean = rel_path.strip("/")
    if not clean:
        return "u:object_r:rootfs:s0" if part_name == "system" else "u:object_r:system_file:s0"
    if clean.startswith(("system/bin/init", "bin/init")) or clean == "init":
        return "u:object_r:init_exec:s0"
    if "/etc/selinux/" in f"/{clean}":
        return "u:object_r:sepolicy_file:s0"
    if part_name == "vendor" or clean.startswith("vendor/"):
        if "/etc/" in f"/{clean}":
            return "u:object_r:vendor_configs_file:s0"
        return "u:object_r:vendor_file:s0"
    if clean.startswith(("mnt/vendor",)):
        return "u:object_r:mnt_vendor_file:s0"
    if "/lib/" in f"/{clean}" or "/lib64/" in f"/{clean}":
        return "u:object_r:system_lib_file:s0"
    return "u:object_r:system_file:s0"


def synthesize_metadata_from_tree(
    part_dir: Path,
    part_name: str,
    fs_config_out: Path,
    file_contexts_out: Path,
    captured_xattrs: Optional[Dict[str, Tuple[int, int, int, str, Optional[str]]]] = None,
) -> None:
    """
    Ensures <out>/meta/<part>_fs_config and <part>_file_contexts exist and cover
    extracted files, incorporating live xattrs and in-partition etc/selinux/*_file_contexts.
    """
    fs_lines: List[str] = []
    fc_lines: List[str] = []

    # Harvest embedded policy file_contexts inside the partition if present
    embedded_fc: List[str] = []
    for fc_cand in sorted(part_dir.rglob("*file_contexts")):
        if fc_cand.is_file() and "selinux" in str(fc_cand):
            for ln in fc_cand.read_text(encoding="utf-8", errors="replace").splitlines():
                s = ln.strip()
                if s and not s.startswith("#"):
                    embedded_fc.append(s)

    prefix = "" if part_name == "system" else part_name

    # Root entry
    root_fs_key = prefix if prefix else "/"
    fs_lines.append(f"{root_fs_key} 0 0 0755")
    fc_lines.append(f"/{prefix}(/.*)? u:object_r:system_file:s0" if prefix else "/ u:object_r:rootfs:s0")

    for root, dirs, files in os.walk(part_dir, followlinks=False):
        dirs.sort()
        files.sort()
        root_p = Path(root)

        # Include directory symlinks (os.walk puts symlinked dirs in `dirs` when followlinks=False)
        items: List[Path] = [root_p / d for d in dirs] + [root_p / f for f in files]
        for item in items:
            rel = item.relative_to(part_dir).as_posix()
            fs_rel = f"{prefix}/{rel}".strip("/") if prefix else rel

            if captured_xattrs and rel in captured_xattrs:
                uid, gid, mode, ctx, link_target = captured_xattrs[rel]
            else:
                st = item.lstat()
                is_link = stat.S_ISLNK(st.st_mode)
                is_dir = stat.S_ISDIR(st.st_mode)
                link_target = os.readlink(item) if is_link else None
                in_bin = "/bin/" in f"/{fs_rel}/" or fs_rel.endswith("/bin") or fs_rel.startswith("bin/")
                uid = 0
                gid = 2000 if (in_bin and not is_link) else 0
                if is_link:
                    mode = 0o777
                elif is_dir:
                    mode = 0o755
                elif in_bin or fs_rel.endswith(".sh") or (st.st_mode & 0o111):
                    mode = 0o755
                else:
                    mode = 0o644
                ctx = infer_default_selinux_context(part_name, fs_rel)

            link_part = f" {link_target}" if link_target else ""
            fs_lines.append(f"{fs_rel} {uid} {gid} {mode:04o}{link_part}")
            if captured_xattrs and rel in captured_xattrs:
                fc_lines.append(f"{re.escape('/' + fs_rel)} {ctx}")

    if embedded_fc:
        fc_lines.extend(embedded_fc)

    write_text_lf(fs_config_out, "\n".join(fs_lines) + "\n")
    write_text_lf(file_contexts_out, "\n".join(fc_lines) + "\n")


def try_loop_mount_extract(
    raw_img: Path,
    fs_type: str,
    dest_dir: Path,
    env: Dict[str, str],
) -> Optional[Dict[str, Tuple[int, int, int, str, Optional[str]]]]:
    """
    Attempts read-only loop mount (when root or passwordless sudo is available)
    and copies the tree while reading exact UID, GID, mode, and security.selinux xattrs.
    """
    if os.name != "posix":
        return None

    mount_cmd_prefix: List[str] = []
    if os.geteuid() != 0:
        sudo = find_tool("sudo", env)
        if not sudo:
            return None
        chk = subprocess.run([sudo, "-n", "true"], env=env, capture_output=True)
        if chk.returncode != 0:
            return None
        mount_cmd_prefix = [sudo, "-n"]

    mnt_dir = Path(tempfile.mkdtemp(prefix="frost_loop_", dir=str(dest_dir.parent)))
    opts = "loop,ro,noload" if fs_type == "ext4" else "loop,ro"
    mounted = False
    try:
        res = subprocess.run(
            mount_cmd_prefix + ["mount", "-t", fs_type, "-o", opts, str(raw_img), str(mnt_dir)],
            env=env,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            return None
        mounted = True

        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

        captured: Dict[str, Tuple[int, int, int, str, Optional[str]]] = {}
        for root, dirs, files in os.walk(mnt_dir, followlinks=False):
            dirs.sort()
            files.sort()
            rp = Path(root)
            rel_root = rp.relative_to(mnt_dir)
            target_root = dest_dir / rel_root
            target_root.mkdir(parents=True, exist_ok=True)

            for name in dirs + files:
                src_p = rp / name
                rel_s = src_p.relative_to(mnt_dir).as_posix()
                dst_p = dest_dir / rel_s
                st = src_p.lstat()
                mode = stat.S_IMODE(st.st_mode)
                ctx = "u:object_r:system_file:s0"
                if hasattr(os, "getxattr"):
                    try:
                        raw_x = os.getxattr(src_p, "security.selinux", follow_symlinks=False)
                        ctx = raw_x.rstrip(b"\x00").decode("utf-8", errors="replace")
                    except OSError:
                        pass

                link_t: Optional[str] = None
                if stat.S_ISLNK(st.st_mode):
                    link_t = os.readlink(src_p)
                    if dst_p.exists() or dst_p.is_symlink():
                        dst_p.unlink()
                    os.symlink(link_t, dst_p)
                elif stat.S_ISDIR(st.st_mode):
                    dst_p.mkdir(parents=True, exist_ok=True)
                elif stat.S_ISREG(st.st_mode):
                    shutil.copy2(src_p, dst_p, follow_symlinks=False)

                captured[rel_s] = (st.st_uid, st.st_gid, mode, ctx, link_t)

        return captured
    finally:
        if mounted:
            subprocess.run(mount_cmd_prefix + ["umount", "-l", str(mnt_dir)], env=env, check=False)
        shutil.rmtree(mnt_dir, ignore_errors=True)


def extract_erofs_partition(
    raw_img: Path,
    part_name: str,
    dest_dir: Path,
    meta_dir: Path,
    env: Dict[str, str],
) -> None:
    log_info(f"Extracting EROFS partition [{part_name}] from {raw_img.name}...")
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    meta_dir.mkdir(parents=True, exist_ok=True)

    fs_cfg_dest = meta_dir / f"{part_name}_fs_config"
    fc_dest = meta_dir / f"{part_name}_file_contexts"

    extract_erofs = find_tool("extract.erofs", env)
    if extract_erofs:
        tmp_out = dest_dir.parent / f".erofs_tmp_{part_name}"
        shutil.rmtree(tmp_out, ignore_errors=True)
        tmp_out.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [extract_erofs, "-i", str(raw_img), "-o", str(tmp_out), "-x"],
            env=env,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            # extract.erofs places files in tmp_out/<img_stem>/ and configs in tmp_out/config/
            cfg_dir = tmp_out / "config"
            if cfg_dir.is_dir():
                for cfg_f in cfg_dir.glob("*_fs_config"):
                    write_text_lf(fs_cfg_dest, cfg_f.read_text(encoding="utf-8", errors="replace"))
                for fc_f in cfg_dir.glob("*_file_contexts"):
                    write_text_lf(fc_dest, fc_f.read_text(encoding="utf-8", errors="replace"))

            sub_root = tmp_out / raw_img.stem
            if sub_root.is_dir():
                shutil.move(str(sub_root), str(dest_dir))
            else:
                shutil.rmtree(cfg_dir, ignore_errors=True)
                shutil.move(str(tmp_out), str(dest_dir))
            shutil.rmtree(tmp_out, ignore_errors=True)

            if not fs_cfg_dest.exists() or not fc_dest.exists():
                synthesize_metadata_from_tree(dest_dir, part_name, fs_cfg_dest, fc_dest)
            return
        shutil.rmtree(tmp_out, ignore_errors=True)
        log_warn(f"extract.erofs exited with {res.returncode}; trying fallback extractors...")

    fsck_erofs = find_tool("fsck.erofs", env)
    if fsck_erofs:
        dest_dir.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [fsck_erofs, f"--extract={dest_dir}", str(raw_img)],
            env=env,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and any(dest_dir.iterdir()):
            synthesize_metadata_from_tree(dest_dir, part_name, fs_cfg_dest, fc_dest)
            return

    captured = try_loop_mount_extract(raw_img, "erofs", dest_dir, env)
    if captured is not None and any(dest_dir.iterdir()):
        synthesize_metadata_from_tree(dest_dir, part_name, fs_cfg_dest, fc_dest, captured)
        return

    seven_z = find_tool("7z", env)
    if seven_z:
        dest_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([seven_z, "x", "-y", f"-o{dest_dir}", str(raw_img)], env=env, check=True)
        synthesize_metadata_from_tree(dest_dir, part_name, fs_cfg_dest, fc_dest)
        return

    raise RuntimeError(f"Unable to extract EROFS image {raw_img}: install erofs-utils (extract.erofs) or p7zip-full")


def extract_ext4_partition(
    raw_img: Path,
    part_name: str,
    dest_dir: Path,
    meta_dir: Path,
    env: Dict[str, str],
) -> None:
    log_info(f"Extracting EXT4 partition [{part_name}] from {raw_img.name}...")
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    meta_dir.mkdir(parents=True, exist_ok=True)

    fs_cfg_dest = meta_dir / f"{part_name}_fs_config"
    fc_dest = meta_dir / f"{part_name}_file_contexts"

    # Prefer read-only loop mount when root/passwordless-sudo is available so exact
    # security.selinux extended attributes and uid/gid/capabilities are captured.
    captured = try_loop_mount_extract(raw_img, "ext4", dest_dir, env)
    if captured is not None and any(dest_dir.iterdir()):
        synthesize_metadata_from_tree(dest_dir, part_name, fs_cfg_dest, fc_dest, captured)
        return

    debugfs = find_tool("debugfs", env)
    if debugfs:
        res = subprocess.run(
            [debugfs, "-R", f'rdump / "{dest_dir}"', str(raw_img)],
            env=env,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and any(dest_dir.iterdir()):
            synthesize_metadata_from_tree(dest_dir, part_name, fs_cfg_dest, fc_dest)
            return
        log_warn(f"debugfs rdump fallback triggered for {raw_img.name}")

    seven_z = find_tool("7z", env)
    if seven_z:
        subprocess.run([seven_z, "x", "-y", f"-o{dest_dir}", str(raw_img)], env=env, check=True)
        if any(dest_dir.iterdir()):
            synthesize_metadata_from_tree(dest_dir, part_name, fs_cfg_dest, fc_dest)
            return

    raise RuntimeError(f"Failed to extract EXT4 image {raw_img} via loop, debugfs, or 7z")


def extract_partition_image(
    img_path: Path,
    part_name: str,
    out_dir: Path,
    work_dir: Path,
    env: Dict[str, str],
) -> str:
    raw_img, created_temp = ensure_raw_image(img_path, work_dir, env)
    try:
        fs_kind = detect_image_magic(raw_img)
        part_dest = out_dir / part_name
        meta_dir = out_dir / "meta"
        if fs_kind == "erofs":
            extract_erofs_partition(raw_img, part_name, part_dest, meta_dir, env)
            return "erofs"
        if fs_kind == "ext4":
            extract_ext4_partition(raw_img, part_name, part_dest, meta_dir, env)
            return "ext4"
        raise RuntimeError(f"Unsupported filesystem magic ({fs_kind}) in partition [{part_name}] ({raw_img})")
    finally:
        if created_temp and raw_img.exists():
            raw_img.unlink()


# ==============================================================================
# Container Unpackers (.zip / .tgz / .tar.gz / directory / standalone .img)
# ==============================================================================
def stage_zip_archive(
    zip_path: Path,
    imgs_dir: Path,
    out_dir: Path,
    target_parts: Set[str],
    env: Dict[str, str],
) -> List[Path]:
    discovered_imgs: List[Path] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        payload_entries = [n for n in names if Path(n).name == "payload.bin"]

        # 1. OTA payload.bin ZIP
        if payload_entries:
            payload_member = payload_entries[0]
            payload_file = imgs_dir / "payload.bin"
            log_info(f"Extracting {payload_member} from {zip_path.name}...")
            with zf.open(payload_member) as src, open(payload_file, "wb") as dst:
                shutil.copyfileobj(src, dst, length=8 * 1024 * 1024)

            dumper = find_tool("payload-dumper-go", env)
            if not dumper:
                raise RuntimeError("payload-dumper-go not found in PATH. Run './forge.sh setup-vds' first.")

            payload_out = imgs_dir / "payload_out"
            payload_out.mkdir(parents=True, exist_ok=True)
            log_info("Running payload-dumper-go on payload.bin...")
            subprocess.run([dumper, "-o", str(payload_out), str(payload_file)], env=env, check=True)
            payload_file.unlink(missing_ok=True)

            for p_img in sorted(payload_out.glob("*.img")):
                if p_img.name in PASSTHROUGH_BOOT_IMAGES:
                    shutil.copy2(p_img, out_dir / p_img.name)
                norm = normalize_partition_name(p_img.stem)
                if norm in target_parts:
                    discovered_imgs.append(p_img)
                else:
                    p_img.unlink(missing_ok=True)
            return discovered_imgs

        # 2. Block-based OTA (.new.dat.br / .new.dat + .transfer.list)
        transfer_members = [n for n in names if n.endswith(".transfer.list")]
        if transfer_members:
            brotli_bin = find_tool("brotli", env)
            for tm in transfer_members:
                base_prefix = tm[: -len(".transfer.list")]
                part_stem = normalize_partition_name(Path(base_prefix).name)
                if part_stem not in target_parts:
                    continue

                tlist_path = imgs_dir / f"{part_stem}.transfer.list"
                with zf.open(tm) as src, open(tlist_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)

                dat_br = f"{base_prefix}.new.dat.br"
                dat_raw = f"{base_prefix}.new.dat"
                new_dat_path = imgs_dir / f"{part_stem}.new.dat"

                if dat_br in names:
                    br_path = imgs_dir / f"{part_stem}.new.dat.br"
                    with zf.open(dat_br) as src, open(br_path, "wb") as dst:
                        shutil.copyfileobj(src, dst, length=8 * 1024 * 1024)
                    if not brotli_bin:
                        raise RuntimeError("brotli CLI required to decompress .new.dat.br")
                    subprocess.run([brotli_bin, "-d", "-f", "-o", str(new_dat_path), str(br_path)], env=env, check=True)
                    br_path.unlink(missing_ok=True)
                elif dat_raw in names:
                    with zf.open(dat_raw) as src, open(new_dat_path, "wb") as dst:
                        shutil.copyfileobj(src, dst, length=8 * 1024 * 1024)
                else:
                    continue

                out_part_img = imgs_dir / f"{part_stem}.img"
                log_info(f"Converting {part_stem}.new.dat -> {out_part_img.name} via sdat2img...")
                sdat2img_convert(tlist_path, new_dat_path, out_part_img)
                new_dat_path.unlink(missing_ok=True)
                discovered_imgs.append(out_part_img)

        # 3. Fastboot / Super / Raw .img or .erofs inside ZIP
        for member in names:
            bname = Path(member).name
            if not bname or member.endswith("/"):
                continue
            if bname in PASSTHROUGH_BOOT_IMAGES:
                with zf.open(member) as src, open(out_dir / bname, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=4 * 1024 * 1024)
                continue
            if bname.endswith((".img", ".erofs")):
                stem_norm = normalize_partition_name(Path(bname).stem)
                if stem_norm == "super" or stem_norm in target_parts:
                    dest_f = imgs_dir / bname
                    log_info(f"Extracting {bname} from {zip_path.name}...")
                    with zf.open(member) as src, open(dest_f, "wb") as dst:
                        shutil.copyfileobj(src, dst, length=8 * 1024 * 1024)
                    discovered_imgs.append(dest_f)

    return discovered_imgs


def stage_tar_archive(
    tar_path: Path,
    imgs_dir: Path,
    out_dir: Path,
    target_parts: Set[str],
) -> List[Path]:
    discovered_imgs: List[Path] = []
    log_info(f"Scanning tarball {tar_path.name} for super/partition/boot images...")
    with tarfile.open(tar_path, "r:*") as tf:
        for member in tf:
            if not member.isfile():
                continue
            bname = Path(member.name).name
            if bname in PASSTHROUGH_BOOT_IMAGES:
                fobj = tf.extractfile(member)
                if fobj is not None:
                    with fobj, open(out_dir / bname, "wb") as dst:
                        shutil.copyfileobj(fobj, dst, length=8 * 1024 * 1024)
                continue
            if bname.endswith((".img", ".erofs")):
                stem_norm = normalize_partition_name(Path(bname).stem)
                if stem_norm == "super" or stem_norm in target_parts:
                    dest_f = imgs_dir / bname
                    log_info(f"Extracting {member.name} ({member.size} bytes)...")
                    fobj = tf.extractfile(member)
                    if fobj is not None:
                        with fobj, open(dest_f, "wb") as dst:
                            shutil.copyfileobj(fobj, dst, length=8 * 1024 * 1024)
                        discovered_imgs.append(dest_f)
    return discovered_imgs


def unpack_firmware(
    input_path: Path,
    out_dir: Path,
    role: str = "donor",
    keep_raw_images: bool = False,
) -> Dict[str, str]:
    if not input_path.exists():
        raise FileNotFoundError(f"Input firmware path does not exist: {input_path}")

    env = build_tool_env()
    target_parts = STOCK_TARGET_PARTITIONS if role == "stock" else DONOR_TARGET_PARTITIONS
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_dir = out_dir / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)

    # Handle directory inputs directly if already extracted
    if input_path.is_dir():
        if (input_path / "system").is_dir() and input_path.resolve() != out_dir.resolve():
            log_info(f"Copying pre-extracted {role} directory {input_path} -> {out_dir}")
            for child in input_path.iterdir():
                dst = out_dir / child.name
                if child.is_dir():
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(child, dst, symlinks=True)
                else:
                    shutil.copy2(child, dst)
            for p_dir in sorted(out_dir.iterdir()):
                if p_dir.is_dir() and p_dir.name in target_parts:
                    fc = meta_dir / f"{p_dir.name}_file_contexts"
                    fsc = meta_dir / f"{p_dir.name}_fs_config"
                    if not fc.exists() or not fsc.exists():
                        synthesize_metadata_from_tree(p_dir, p_dir.name, fsc, fc)
            return {p.name: "directory" for p in out_dir.iterdir() if p.is_dir() and p.name in target_parts}

    work_imgs = out_dir / ".work_images"
    shutil.rmtree(work_imgs, ignore_errors=True)
    work_imgs.mkdir(parents=True, exist_ok=True)

    staged_imgs: List[Path] = []
    lower_name = input_path.name.lower()

    try:
        if input_path.is_dir():
            for cand in sorted(input_path.rglob("*")):
                if not cand.is_file():
                    continue
                if cand.name in PASSTHROUGH_BOOT_IMAGES:
                    shutil.copy2(cand, out_dir / cand.name)
                elif cand.suffix.lower() in (".img", ".erofs"):
                    staged_imgs.append(cand)
        elif zipfile.is_zipfile(input_path):
            staged_imgs = stage_zip_archive(input_path, work_imgs, out_dir, target_parts, env)
        elif lower_name.endswith((".tgz", ".tar.gz", ".tar", ".tar.xz", ".tar.zst")):
            staged_imgs = stage_tar_archive(input_path, work_imgs, out_dir, target_parts)
        elif lower_name.endswith((".img", ".erofs")):
            if input_path.name in PASSTHROUGH_BOOT_IMAGES:
                shutil.copy2(input_path, out_dir / input_path.name)
                return {}
            staged_imgs = [input_path]
        else:
            raise ValueError(f"Unsupported firmware input format: {input_path}")

        # Expand any super.img into logical partition images
        expanded_imgs: List[Path] = []
        for img in staged_imgs:
            stem_norm = normalize_partition_name(img.stem)
            kind = detect_image_magic(img)
            if stem_norm == "super" or kind == "super_raw":
                expanded_imgs.extend(unpack_super_image(img, work_imgs, env))
            else:
                expanded_imgs.append(img)

        chosen = select_best_logical_images(expanded_imgs, target_parts)
        if not chosen:
            raise RuntimeError(
                f"No matching {role} partitions ({sorted(target_parts)}) found inside {input_path}"
            )

        extracted_summary: Dict[str, str] = {}
        for part_name in sorted(chosen.keys()):
            img_file = chosen[part_name]
            fs_used = extract_partition_image(img_file, part_name, out_dir, work_imgs, env)
            extracted_summary[part_name] = fs_used

        manifest = {
            "source": str(input_path),
            "role": role,
            "boot_image_present": (out_dir / "boot.img").is_file(),
            "partitions": extracted_summary,
        }
        write_text_lf(meta_dir / "unpack_manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        log_info(f"Unpacked {len(extracted_summary)} {role} partitions into {out_dir}: {sorted(extracted_summary)}")
        return extracted_summary
    finally:
        if not keep_raw_images:
            shutil.rmtree(work_imgs, ignore_errors=True)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Unpack Android stock/donor firmware into partition trees.")
    parser.add_argument("--input", required=True, type=Path, help="Input .zip, .tgz, .tar.gz, .img, .erofs, or dir")
    parser.add_argument("--out-dir", required=True, type=Path, help="Output directory for extracted partitions")
    parser.add_argument("--role", choices=("stock", "donor"), default="donor", help="Firmware role")
    parser.add_argument("--profile", default="realmeui3_max", help="Donor profile name (informational)")
    parser.add_argument("--keep-raw-images", action="store_true", help="Keep intermediate raw .img files")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    unpack_firmware(
        input_path=args.input,
        out_dir=args.out_dir,
        role=args.role,
        keep_raw_images=args.keep_raw_images,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
