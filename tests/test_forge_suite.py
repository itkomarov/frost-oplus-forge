#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Comprehensive Static & Functional Test Suite
Target: Xiaomi POCO C40 (frost / JLQ JR510, 4 GB RAM / 64 GB eMMC, VNDK 30)

Validates:
1. Line-ending & encoding discipline (strict LF, zero CRLF, zero UTF-8 BOMs).
2. Repository-wide Python AST & bytecode compilation.
3. Configuration & schema integrity (frost.env, partitions_frost.json, all JSON & XML, Kconfig fragments, flasher invariants).
4. Kernel unified-diff patch integrity (diff --git headers & exact @@ hunk line counts) and ARM64 sensor HAL blob SHA-256.
5. Dry-run functional integration tests in isolated temporary directories:
   - lib.python_common (write_text_lf, apply_prop_overrides, FsMetadataRegistry)
   - flasher/vbmeta/make_vbmeta.py (AVB 2.0 header magic 'AVB0' & flags 0x03)
   - tuning/apply_tuning.py (4 GB PSI-LMKD, Mali-G52 blur kill, Cortex-A55 ART, ZRAM & debloat)
   - customizations/inject_customizations.py (Oplus feature XML unlocks & Frost Control Center KSU WebUI ZIP)
   - patches/smali/patch_framework.py (deterministic Dalvik/Smali transformations & idempotency)
"""
from __future__ import annotations

import ast
import importlib
import inspect
import json
import os
import py_compile
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from lib.python_common import (  # noqa: E402
    FsMetadataRegistry,
    apply_prop_overrides,
    load_frost_env,
    load_partition_spec,
    parse_prop_lines,
    sha256_file,
    write_text_lf,
)

IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "venv",
        "work",
        "out",
        "dist",
        "downloads",
        "toolchain",
        "node_modules",
    }
)

STRICT_LF_EXTENSIONS = frozenset(
    {
        ".sh",
        ".bash",
        ".py",
        ".patch",
        ".diff",
        ".fragment",
        ".config",
        ".env",
        ".prop",
        ".rc",
        ".kl",
        ".te",
        ".cil",
        ".xml",
        ".json",
        ".yml",
        ".yaml",
        ".md",
        ".html",
        ".css",
        ".js",
        ".txt",
    }
)

STRICT_LF_FILENAMES = frozenset(
    {
        "Makefile",
        ".gitattributes",
        ".gitignore",
    }
)

WINDOWS_SCRIPT_EXTENSIONS = frozenset({".ps1", ".bat", ".cmd"})

EXPECTED_FIXED_SENSOR_BLOB_SHA256 = (
    "63713863dbbf290fc7f39582617adea5bebb75bd63fe6392867c2581e62aad9d"
)


def iter_repo_files(root: Path = FORGE_ROOT) -> Iterable[Path]:
    """Yields all repository source files while skipping transient build/git directories."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIR_NAMES)
        base = Path(dirpath)
        for fname in sorted(filenames):
            yield base / fname


def rel_posix(path: Path) -> str:
    return path.relative_to(FORGE_ROOT).as_posix()


def validate_unified_patch_text(patch_text: str, patch_name: str) -> Tuple[int, int]:
    """
    Validates git unified diff structure and exact @@ hunk line counts.
    Handles standard trailing '\\ No newline at end of file' markers as well as
    upstream concatenated diff headers on no-newline single-line files.
    Returns (file_diff_count, hunk_count).
    """
    normalized = re.sub(r"(\+[^\n]*?)(diff --git a/)", r"\1\n\2", patch_text)
    lines = normalized.splitlines()

    diff_headers = [ln for ln in lines if ln.startswith("diff --git ")]
    if not diff_headers:
        raise AssertionError(f"{patch_name}: contains zero 'diff --git' headers")

    for hdr in diff_headers:
        if not re.match(r"^diff --git a/\S+ b/\S+$", hdr):
            raise AssertionError(f"{patch_name}: malformed diff header: {hdr!r}")

    hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    idx = 0
    hunk_count = 0
    total_lines = len(lines)

    while idx < total_lines:
        line = lines[idx]
        match = hunk_re.match(line)
        if not match:
            idx += 1
            continue

        hunk_count += 1
        hunk_line_no = idx + 1
        old_expected = int(match.group(2)) if match.group(2) is not None else 1
        new_expected = int(match.group(4)) if match.group(4) is not None else 1

        old_actual = 0
        new_actual = 0
        idx += 1

        while idx < total_lines and (old_actual < old_expected or new_actual < new_expected):
            hline = lines[idx]
            if hline.startswith("\\ No newline"):
                idx += 1
                continue
            if hline.startswith(" ") or hline == "":
                old_actual += 1
                new_actual += 1
            elif hline.startswith("-"):
                old_actual += 1
            elif hline.startswith("+"):
                new_actual += 1
            else:
                raise AssertionError(
                    f"{patch_name}:{idx + 1}: unexpected line inside hunk started at line "
                    f"{hunk_line_no} (old {old_actual}/{old_expected}, "
                    f"new {new_actual}/{new_expected}): {hline!r}"
                )
            idx += 1

        if old_actual != old_expected or new_actual != new_expected:
            raise AssertionError(
                f"{patch_name}:{hunk_line_no}: hunk line count mismatch: "
                f"expected -{old_expected}/+{new_expected}, got -{old_actual}/+{new_actual}"
            )

        while idx < total_lines and lines[idx].startswith("\\ No newline"):
            idx += 1

        if idx < total_lines:
            nxt = lines[idx]
            if not (nxt.startswith("@@ ") or nxt.startswith("diff --git ")):
                raise AssertionError(
                    f"{patch_name}:{idx + 1}: uncounted trailing hunk line after hunk at "
                    f"line {hunk_line_no}: {nxt!r}"
                )

    if hunk_count == 0:
        raise AssertionError(f"{patch_name}: contains zero '@@' hunks")

    return len(diff_headers), hunk_count


class TestLineEndingsAndEncoding(unittest.TestCase):
    """Ensures strict UTF-8 (no BOM) and LF-only line endings across all VDS/Android assets."""

    def test_zero_bom_and_strict_lf_discipline(self) -> None:
        bom_violations: List[str] = []
        crlf_violations: List[str] = []
        utf8_violations: List[str] = []
        checked_lf_count = 0

        for path in iter_repo_files():
            suffix = path.suffix.lower()
            is_strict_lf = suffix in STRICT_LF_EXTENSIONS or path.name in STRICT_LF_FILENAMES
            is_win_script = suffix in WINDOWS_SCRIPT_EXTENSIONS

            if not (is_strict_lf or is_win_script):
                continue

            raw = path.read_bytes()
            rpath = rel_posix(path)

            if (
                raw.startswith(b"\xef\xbb\xbf")
                or raw.startswith(b"\xff\xfe")
                or raw.startswith(b"\xfe\xff")
            ):
                bom_violations.append(rpath)

            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                utf8_violations.append(f"{rpath} ({exc})")

            if is_strict_lf:
                checked_lf_count += 1
                if b"\r\n" in raw or b"\r" in raw:
                    crlf_violations.append(rpath)

        self.assertGreater(checked_lf_count, 0, "Expected to scan repository text files")
        self.assertEqual(
            bom_violations,
            [],
            f"Files with forbidden byte-order mark (BOM): {bom_violations}",
        )
        self.assertEqual(
            utf8_violations,
            [],
            f"Files failing UTF-8 decoding: {utf8_violations}",
        )
        self.assertEqual(
            crlf_violations,
            [],
            f"Files containing forbidden CRLF/CR bytes (strict LF required): {crlf_violations}",
        )

    def test_shell_scripts_have_valid_headers_and_syntax(self) -> None:
        sh_files = [p for p in iter_repo_files() if p.suffix.lower() in {".sh", ".bash"}]
        self.assertGreaterEqual(len(sh_files), 2, "Expected forge.sh and lib/common.sh")

        for sh_path in sh_files:
            text = sh_path.read_text(encoding="utf-8")
            self.assertTrue(len(text.strip()) > 0, f"Empty shell script: {rel_posix(sh_path)}")
            first_line = text.splitlines()[0].strip()
            if sh_path.name != "anykernel.sh":
                self.assertTrue(
                    first_line.startswith("#!"),
                    f"{rel_posix(sh_path)}: missing shebang on line 1 ({first_line!r})",
                )

            if sys.platform.startswith("linux"):
                shell_bin = "sh" if "bin/sh" in first_line else "bash"
                proc = subprocess.run(
                    [shell_bin, "-n", str(sh_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"{rel_posix(sh_path)} failed '{shell_bin} -n': {proc.stderr}",
                )


class TestPythonCompilation(unittest.TestCase):
    """Compiles every .py file in the repository via ast.parse and py_compile."""

    def test_all_python_files_parse_and_compile(self) -> None:
        py_files = [p for p in iter_repo_files() if p.suffix.lower() == ".py"]
        self.assertGreaterEqual(len(py_files), 3, "Expected core Python modules and test files")

        with tempfile.TemporaryDirectory(prefix="frost_pyc_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx, py_path in enumerate(py_files):
                rpath = rel_posix(py_path)
                source = py_path.read_text(encoding="utf-8")
                try:
                    ast.parse(source, filename=rpath)
                except SyntaxError as exc:
                    self.fail(f"AST syntax error in {rpath}: {exc}")

                cfile = tmp_root / f"mod_{idx}_{py_path.stem}.pyc"
                try:
                    py_compile.compile(str(py_path), cfile=str(cfile), doraise=True)
                except py_compile.PyCompileError as exc:
                    self.fail(f"py_compile failed for {rpath}: {exc}")
                self.assertTrue(cfile.is_file(), f"Bytecode output missing for {rpath}")


class TestConfigsAndSchemas(unittest.TestCase):
    """Validates frost.env, partitions_frost.json, all JSON/XML files, and Kconfig/flasher invariants."""

    def test_frost_env_master_contract(self) -> None:
        env = load_frost_env()
        required_exact = {
            "DEVICE_CODENAME": "frost",
            "SOC_PLATFORM": "jr510",
            "CPU_ISA_VARIANT": "cortex-a55",
            "GPU_MODEL": "Mali-G52",
            "RAM_SIZE_GB": "4",
            "STORAGE_SIZE_GB": "64",
            "DISPLAY_RESOLUTION": "720x1650",
            "MAX_BACKLIGHT_11BIT": "2047",
            "BATTERY_CAPACITY_MAH": "6000",
            "TARGET_VNDK_VERSION": "30",
            "STOCK_VENDOR_BASE": "V13.0.17.0.RGFRUXM",
            "STOCK_KERNEL_MODULE_KABI": "5.4.219",
            "BOOT_HEADER_VERSION": "3",
            "BOOT_RAMDISK_FORMAT": "lz4_legacy",
            "FASTBOOT_SPARSE_CHUNK": "4M",
            "SHA256_FIXED_LIBHUBCONNECTION": EXPECTED_FIXED_SENSOR_BLOB_SHA256,
            "FROST_SUPER_SIZE_BYTES": "9797894144",
            "ZRAM_SIZE_BYTES": "2684354560",
            "ZRAM_ALGO": "lz4",
        }
        for key, expected in required_exact.items():
            self.assertIn(key, env, f"Missing required key {key} in configs/frost.env")
            self.assertEqual(
                env[key],
                expected,
                f"frost.env[{key}] expected {expected!r}, got {env[key]!r}",
            )

        for sha_key in (
            "SHA256_STOCK_LIBHUBCONNECTION",
            "SHA256_FIXED_LIBHUBCONNECTION",
            "SHA256_STOCK_CNE_APK",
        ):
            self.assertRegex(env[sha_key], r"^[0-9a-f]{64}$", f"Invalid SHA-256 in {sha_key}")

        for commit_key in ("KERNEL_COMMIT", "KSU_COMMIT", "AK3_COMMIT", "CLANG_COMMIT"):
            self.assertRegex(env[commit_key], r"^[0-9a-f]{40}$", f"Invalid Git SHA in {commit_key}")

    def test_partitions_frost_schema_and_budget(self) -> None:
        spec = load_partition_spec()
        self.assertEqual(spec.get("device"), "frost")
        self.assertTrue(spec.get("ab_ota"))
        self.assertTrue(spec.get("virtual_ab"))
        self.assertEqual(spec.get("boot_header_version"), 3)
        self.assertEqual(spec.get("ramdisk_compression"), "lz4_legacy")
        self.assertIs(spec.get("fastboot_boot_supported"), False)
        self.assertEqual(spec.get("fastboot_sparse_limit"), "4M")

        super_cfg = spec.get("super_partition", {})
        total_super = int(super_cfg["total_size_bytes"])
        slot_budget = int(super_cfg["slot_group_budget_bytes"])
        sys_max = int(super_cfg["target_system_max_bytes"])

        self.assertEqual(total_super, 9797894144)
        self.assertLess(slot_budget * 2, total_super, "Two A/B slot budgets must fit inside super.img")
        self.assertLess(sys_max, slot_budget, "system.img budget must leave room for stock vendor")
        self.assertIn("vendor", super_cfg.get("retained_stock_partitions", []))
        self.assertEqual(
            set(super_cfg.get("freed_logical_partitions_in_fastbootd", [])),
            {"product", "system_ext"},
        )

        merge_map = spec.get("oplus_partition_merge_map", {})
        expected_oplus_parts = {
            "system_ext",
            "product",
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
        self.assertTrue(
            expected_oplus_parts.issubset(merge_map.keys()),
            f"Missing Oplus merge map entries: {expected_oplus_parts - set(merge_map.keys())}",
        )

    def test_all_json_files_parse_cleanly(self) -> None:
        json_files = [p for p in iter_repo_files() if p.suffix.lower() == ".json"]
        self.assertGreaterEqual(len(json_files), 1)
        for jpath in json_files:
            rpath = rel_posix(jpath)
            try:
                parsed = json.loads(jpath.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                self.fail(f"Invalid JSON in {rpath}: {exc}")
            self.assertIsInstance(parsed, (dict, list), f"{rpath}: top-level JSON must be dict or list")

        profiles_dir = FORGE_ROOT / "kitchen" / "profiles"
        if profiles_dir.is_dir():
            for prof_name in ("realmeui3_max.json", "oxygenos12_clean.json", "coloros12_full.json"):
                prof_file = profiles_dir / prof_name
                if prof_file.is_file():
                    pdata = json.loads(prof_file.read_text(encoding="utf-8"))
                    self.assertIsInstance(pdata, dict, f"{prof_name} must be a JSON object")
                    self.assertGreater(len(pdata), 0, f"{prof_name} must not be empty")

    def test_all_xml_files_parse_cleanly(self) -> None:
        xml_files = [p for p in iter_repo_files() if p.suffix.lower() == ".xml"]
        for xpath in xml_files:
            rpath = rel_posix(xpath)
            content = xpath.read_text(encoding="utf-8")
            try:
                root_elem = ET.fromstring(content)
            except ET.ParseError as exc:
                self.fail(f"Malformed XML in {rpath}: {exc}")
            self.assertTrue(bool(root_elem.tag), f"Empty root tag in {rpath}")

    def test_kernel_fragments_and_flasher_safety_when_present(self) -> None:
        kcfg_dir = FORGE_ROOT / "kernel" / "configs"
        if kcfg_dir.is_dir():
            kline_re = re.compile(r"^(CONFIG_[A-Z0-9_]+=(y|m|n|\d+|0x[0-9a-fA-F]+|\".*\")|# CONFIG_[A-Z0-9_]+ is not set)$")
            merged_lines: List[str] = []
            for frag in sorted(kcfg_dir.glob("*.fragment")):
                rpath = rel_posix(frag)
                for lineno, raw in enumerate(frag.read_text(encoding="utf-8").splitlines(), 1):
                    s = raw.strip()
                    if not s or (s.startswith("#") and not s.endswith("is not set")):
                        continue
                    self.assertRegex(
                        s,
                        kline_re,
                        f"{rpath}:{lineno}: invalid Kconfig directive: {s!r}",
                    )
                    merged_lines.append(s)

            if merged_lines:
                joined = "\n".join(merged_lines)
                for critical_flag in (
                    "CONFIG_KSU=y",
                    "CONFIG_KSU_MANUAL_HOOK=y",
                    "CONFIG_SHADOW_CALL_STACK=y",
                ):
                    self.assertIn(critical_flag, joined, f"Missing critical kernel flag: {critical_flag}")

        for flasher_rel in ("flasher/flash_windows.ps1", "flasher/flash_linux.sh"):
            fpath = FORGE_ROOT / flasher_rel
            if fpath.is_file():
                ftext = fpath.read_text(encoding="utf-8")
                self.assertIn("-S 4M", ftext, f"{flasher_rel} must enforce '-S 4M' sparse chunking for JR510")
                for lineno, raw_line in enumerate(ftext.splitlines(), 1):
                    code_line = raw_line.split("#", 1)[0].strip()
                    if not code_line or code_line.lower().startswith(("echo ", "write-host ", "write-warning ", "log_")):
                        continue
                    self.assertNotRegex(
                        code_line,
                        r"\bfastboot(?:\.exe)?\s+boot\b",
                        f"{flasher_rel}:{lineno} invokes forbidden 'fastboot boot' on JR510!",
                    )


class TestKernelPatchesAndBlobs(unittest.TestCase):
    """Verifies kernel patch hunk mathematics and prebuilt ARM64 HAL binary integrity."""

    def test_fixed_sensor_blob_elf64_and_sha256(self) -> None:
        blob_path = FORGE_ROOT / "device" / "frost" / "blobs" / "sensors" / "libhubconnection-flush-fixed.so"
        self.assertTrue(blob_path.is_file(), f"Missing prebuilt sensor fix blob: {blob_path}")

        header = blob_path.read_bytes()[:20]
        self.assertEqual(header[:4], b"\x7fELF", "Sensor blob must be a valid ELF binary")
        self.assertEqual(header[4], 2, "Sensor blob must be 64-bit ELFCLASS64")
        self.assertEqual(header[5], 1, "Sensor blob must be little-endian ELFDATA2LSB")
        e_machine = struct.unpack("<H", header[18:20])[0]
        self.assertEqual(e_machine, 183, f"Expected EM_AARCH64 (183), got {e_machine}")

        actual_sha = sha256_file(blob_path)
        self.assertEqual(
            actual_sha,
            EXPECTED_FIXED_SENSOR_BLOB_SHA256,
            "SHA-256 mismatch on libhubconnection-flush-fixed.so",
        )

    def test_kernel_patches_headers_and_hunk_counts(self) -> None:
        patch_dir = FORGE_ROOT / "kernel" / "patches"
        self.assertTrue(patch_dir.is_dir(), "Missing kernel/patches directory")
        patches = sorted(patch_dir.glob("*.patch"))
        self.assertGreaterEqual(len(patches), 3, "Expected at least 0001, 0002, 0003 kernel patches")

        for pfile in patches:
            ptext = pfile.read_text(encoding="utf-8")
            diff_count, hunk_count = validate_unified_patch_text(ptext, rel_posix(pfile))
            self.assertGreater(diff_count, 0)
            self.assertGreater(hunk_count, 0)


class TestFunctionalDryRunIntegration(unittest.TestCase):
    """Dry-run functional integration tests for Python infrastructure and sibling ROM pipeline stages."""

    def test_python_common_props_and_fs_metadata(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frost_common_") as tmp:
            root = Path(tmp)
            prop_path = root / "system" / "build.prop"
            write_text_lf(
                prop_path,
                "# Sample build.prop\r\n"
                "ro.build.type=user\r\n"
                "ro.surface_flinger.supports_background_blur=1\r\n"
                "ro.oplus.obsolete.flag=true\r\n",
            )
            self.assertNotIn(b"\r", prop_path.read_bytes())

            changed = apply_prop_overrides(
                prop_path,
                overrides={
                    "ro.surface_flinger.supports_background_blur": "0",
                    "ro.lmk.use_psi": "true",
                },
                delete_keys=("ro.oplus.obsolete.flag",),
                banner="UNIT-TEST OVERRIDES",
            )
            self.assertEqual(changed, 3)

            props = parse_prop_lines(prop_path.read_text(encoding="utf-8").splitlines())
            self.assertEqual(props["ro.build.type"], "user")
            self.assertEqual(props["ro.surface_flinger.supports_background_blur"], "0")
            self.assertEqual(props["ro.lmk.use_psi"], "true")
            self.assertNotIn("ro.oplus.obsolete.flag", props)

            second_pass_changes = apply_prop_overrides(
                prop_path,
                overrides={
                    "ro.surface_flinger.supports_background_blur": "0",
                    "ro.lmk.use_psi": "true",
                },
                delete_keys=("ro.oplus.obsolete.flag",),
                banner="UNIT-TEST OVERRIDES",
            )
            self.assertEqual(second_pass_changes, 0, "apply_prop_overrides must be idempotent")

            reg = FsMetadataRegistry()
            reg.register_executable("system/bin/frost-early-hal.sh")
            reg.register(
                "system/etc/c40-sensors/libhubconnection-flush-fixed.so",
                uid=0,
                gid=0,
                mode=0o644,
                selinux_context="u:object_r:vendor_file:s0",
            )
            reg.register(
                "product",
                uid=0,
                gid=0,
                mode=0o777,
                selinux_context="u:object_r:system_file:s0",
                symlink_target="/system/product",
            )

            meta_json = reg.save_json(root / "meta", "stage1_fs_meta.json")
            self.assertTrue(meta_json.is_file())
            saved = json.loads(meta_json.read_text(encoding="utf-8"))
            self.assertIn("system/bin/frost-early-hal.sh", saved)
            self.assertEqual(saved["product"]["symlink_target"], "/system/product")

            fs_cfg = root / "meta" / "fs_config"
            f_ctx = root / "meta" / "file_contexts"
            n_fs, n_fc = reg.export_fs_config_and_contexts(fs_cfg, f_ctx)
            self.assertEqual((n_fs, n_fc), (3, 3))
            self.assertIn("system/bin/frost-early-hal.sh 0 2000 0755", fs_cfg.read_text(encoding="utf-8"))
            self.assertIn("u:object_r:vendor_file:s0", f_ctx.read_text(encoding="utf-8"))

    def test_vbmeta_generator(self) -> None:
        script = FORGE_ROOT / "flasher" / "vbmeta" / "make_vbmeta.py"
        if not script.is_file():
            self.skipTest("flasher/vbmeta/make_vbmeta.py not yet present in workspace")

        with tempfile.TemporaryDirectory(prefix="frost_vbmeta_") as tmp:
            out_img = Path(tmp) / "vbmeta.img"
            subprocess.run(
                [sys.executable, str(script), "--out", str(out_img)],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertTrue(out_img.is_file(), "make_vbmeta.py did not produce vbmeta.img")
            blob = out_img.read_bytes()
            self.assertGreaterEqual(len(blob), 256)
            self.assertEqual(len(blob) % 4096, 0, "vbmeta.img should be 4096-byte aligned")
            self.assertEqual(blob[0:4], b"AVB0", "Invalid AVB0 magic header")

            ver_major, ver_minor = struct.unpack(">II", blob[4:12])
            self.assertEqual(ver_major, 1)
            self.assertGreaterEqual(ver_minor, 0)

            flags = struct.unpack(">I", blob[120:124])[0]
            self.assertEqual(
                flags,
                0x03,
                f"Expected AVB flags 0x03 (HASHTREE_DISABLED | VERITY_DISABLED), got 0x{flags:02x}",
            )
            release_str = blob[128:176].split(b"\x00", 1)[0].decode("ascii", errors="replace")
            self.assertIn("avbtool", release_str.lower())

    def test_tuning_suite_on_synthetic_oplus_rootfs(self) -> None:
        script = FORGE_ROOT / "tuning" / "apply_tuning.py"
        if not script.is_file():
            self.skipTest("tuning/apply_tuning.py not yet present in workspace")

        with tempfile.TemporaryDirectory(prefix="frost_tuning_") as tmp:
            work_dir = Path(tmp) / "work"
            staging = work_dir / "staging_system"

            write_text_lf(
                staging / "system" / "build.prop",
                "ro.build.version.release=12\n"
                "ro.surface_flinger.supports_background_blur=1\n"
                "dalvik.vm.heapgrowthlimit=384m\n",
            )
            write_text_lf(
                staging / "system" / "product" / "etc" / "build.prop",
                "ro.product.system.brand=oplus\n",
            )
            write_text_lf(
                staging / "my_product" / "build.prop",
                "ro.oplus.image.my_product.type=realme\n"
                "persist.sys.sf.disable_blurs=0\n",
            )

            # Seed protected Oplus UI apps that must survive debloating
            protected_launcher = staging / "my_product" / "priv-app" / "OplusLauncher" / "OplusLauncher.apk"
            protected_sidebar = staging / "my_product" / "app" / "SmartSidebar" / "SmartSidebar.apk"
            write_text_lf(protected_launcher, "apk-placeholder")
            write_text_lf(protected_sidebar, "apk-placeholder")

            # Seed a real bloatware target from oplus_debloat_list.txt if present
            seeded_bloat: Path | None = None
            debloat_list = FORGE_ROOT / "tuning" / "debloat" / "oplus_debloat_list.txt"
            if debloat_list.is_file():
                for raw in debloat_list.read_text(encoding="utf-8").splitlines():
                    entry = raw.strip()
                    if entry and not entry.startswith("#") and "*" not in entry and "?" not in entry:
                        seeded_bloat = staging / entry.lstrip("/") / "bloat.apk"
                        write_text_lf(seeded_bloat, "bloat-placeholder")
                        break

            subprocess.run(
                [sys.executable, str(script), "--staging-dir", str(staging), "--profile", "4gb"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

            merged_props: Dict[str, str] = {}
            for rel_p in (
                "system/build.prop",
                "system/product/etc/build.prop",
                "my_product/build.prop",
            ):
                pfile = staging / rel_p
                if pfile.is_file():
                    merged_props.update(parse_prop_lines(pfile.read_text(encoding="utf-8").splitlines()))

            self.assertEqual(merged_props.get("ro.lmk.use_psi"), "true")
            self.assertEqual(merged_props.get("ro.surface_flinger.supports_background_blur"), "0")
            self.assertEqual(merged_props.get("dalvik.vm.isa.arm64.variant"), "cortex-a55")
            self.assertEqual(merged_props.get("dalvik.vm.heapgrowthlimit"), "256m")

            self.assertTrue(protected_launcher.exists(), "Core OplusLauncher must not be debloated")
            self.assertTrue(protected_sidebar.exists(), "SmartSidebar must not be debloated")
            if seeded_bloat is not None:
                self.assertFalse(seeded_bloat.exists(), f"Seeded bloatware was not removed: {seeded_bloat}")

            staged_names = {p.name for p in staging.rglob("*") if p.is_file()}
            self.assertIn("init.frost.perf.rc", staged_names)
            self.assertTrue(
                any("zram" in n for n in staged_names),
                f"Expected ZRAM setup script in staging rootfs, found: {sorted(staged_names)}",
            )
            self.assertTrue(
                (work_dir / "meta" / "tuning_fs_meta.json").is_file()
                or any(work_dir.rglob("tuning_fs_meta.json")),
                "Expected tuning_fs_meta.json metadata output",
            )

    def test_customizations_injector_on_synthetic_rootfs(self) -> None:
        script = FORGE_ROOT / "customizations" / "inject_customizations.py"
        if not script.is_file():
            self.skipTest("customizations/inject_customizations.py not yet present in workspace")

        with tempfile.TemporaryDirectory(prefix="frost_custom_") as tmp:
            work_dir = Path(tmp) / "work"
            staging = work_dir / "staging_system"
            write_text_lf(staging / "system" / "build.prop", "ro.build.version.sdk=31\n")
            (staging / "my_product" / "etc" / "extension").mkdir(parents=True, exist_ok=True)
            (staging / "my_product" / "etc" / "permissions").mkdir(parents=True, exist_ok=True)

            subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--staging-dir",
                    str(staging),
                    "--profile",
                    "realmeui3_max",
                ],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

            # 1. Verify Oplus XML unlocks installed and well-formed
            ext_xmls = list((staging / "my_product" / "etc" / "extension").glob("*.xml"))
            perm_xmls = list((staging / "my_product" / "etc" / "permissions").glob("*.xml"))
            self.assertGreater(len(ext_xmls) + len(perm_xmls), 0, "Expected Oplus feature XML unlocks")
            for xfile in ext_xmls + perm_xmls:
                ET.fromstring(xfile.read_text(encoding="utf-8"))

            # 2. Verify Frost Control Center KernelSU WebUI ZIP module
            ksu_zips = list(staging.rglob("frost_control_center.zip"))
            self.assertEqual(len(ksu_zips), 1, "Expected frost_control_center.zip in staging rootfs")
            with zipfile.ZipFile(ksu_zips[0], "r") as zf:
                names = set(zf.namelist())
                for required_member in (
                    "module.prop",
                    "webroot/index.html",
                    "webroot/styles.css",
                    "webroot/app.js",
                ):
                    self.assertIn(
                        required_member,
                        names,
                        f"Missing {required_member} inside frost_control_center.zip",
                    )
                for member in names:
                    if member.endswith((".sh", ".prop", ".html", ".css", ".js")):
                        self.assertNotIn(
                            b"\r\n",
                            zf.read(member),
                            f"CRLF found inside frost_control_center.zip:{member}",
                        )

            # 3. Verify init auto-deployment & fs metadata
            staged_files = {p.name for p in staging.rglob("*") if p.is_file()}
            self.assertIn("init.frost.ksumod.rc", staged_files)
            self.assertIn("frost-install-ksumods.sh", staged_files)
            self.assertTrue(
                (work_dir / "meta" / "custom_mods_fs_meta.json").is_file()
                or any(work_dir.rglob("custom_mods_fs_meta.json")),
                "Expected custom_mods_fs_meta.json metadata output",
            )

    def test_smali_patcher_rules_on_synthetic_fixtures(self) -> None:
        script = FORGE_ROOT / "patches" / "smali" / "patch_framework.py"
        if not script.is_file():
            self.skipTest("patches/smali/patch_framework.py not yet present in workspace")

        # 1. Execute built-in self-test if exposed via CLI
        help_out = subprocess.run(
            [sys.executable, str(script), "--help"],
            cwd=str(FORGE_ROOT),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        if "--run-self-test" in help_out:
            subprocess.run(
                [sys.executable, str(script), "--run-self-test"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

        # 2. Programmatically exercise apply_rules_to_smali_tree on synthetic Smali fixtures
        mod = importlib.import_module("patches.smali.patch_framework")
        self.assertTrue(
            hasattr(mod, "apply_rules_to_smali_tree"),
            "patches.smali.patch_framework must expose apply_rules_to_smali_tree()",
        )
        apply_fn = getattr(mod, "apply_rules_to_smali_tree")

        # Discover rule collections from sibling rule modules
        collected_rules: List[object] = []
        for rmod_name in (
            "patches.smali.rules.framework_patches",
            "patches.smali.rules.services_patches",
            "patches.smali.rules.systemui_patches",
        ):
            rmod = importlib.import_module(rmod_name)
            for attr_name, attr_val in vars(rmod).items():
                if attr_name.isupper() and isinstance(attr_val, (list, tuple)) and attr_val:
                    collected_rules.extend(attr_val)
                    break
                if callable(attr_val) and attr_name.startswith("get_"):
                    sig = inspect.signature(attr_val)
                    if len(sig.parameters) == 0:
                        res = attr_val()
                        if isinstance(res, (list, tuple)):
                            collected_rules.extend(res)
                            break

        self.assertGreater(len(collected_rules), 0, "Expected non-empty Smali patch rules")

        with tempfile.TemporaryDirectory(prefix="frost_smali_") as tmp:
            smali_root = Path(tmp) / "smali_classes"
            write_text_lf(
                smali_root / "android" / "util" / "apk" / "ApkSignatureVerifier.smali",
                ".class public Landroid/util/apk/ApkSignatureVerifier;\n"
                ".super Ljava/lang/Object;\n\n"
                ".method public static getMinimumSignatureSchemeVersionForTargetSdk(I)I\n"
                "    .locals 2\n"
                "    const/16 v0, 0x1e\n"
                "    if-lt p0, v0, :cond_0\n"
                "    const/4 v1, 0x2\n"
                "    return v1\n"
                "    :cond_0\n"
                "    const/4 v1, 0x1\n"
                "    return v1\n"
                ".end method\n",
            )
            write_text_lf(
                smali_root / "android" / "util" / "jar" / "StrictJarVerifier.smali",
                ".class Landroid/util/jar/StrictJarVerifier;\n"
                ".super Ljava/lang/Object;\n\n"
                ".method private static verifyMessageDigest([B[B)Z\n"
                "    .locals 1\n"
                "    invoke-static {p0, p1}, Ljava/security/MessageDigest;->isEqual([B[B)Z\n"
                "    move-result v0\n"
                "    return v0\n"
                ".end method\n",
            )
            write_text_lf(
                smali_root / "com" / "android" / "server" / "pm" / "PackageManagerServiceUtils.smali",
                ".class public Lcom/android/server/pm/PackageManagerServiceUtils;\n"
                ".super Ljava/lang/Object;\n\n"
                ".method public static checkDowngrade(Lcom/android/server/pm/parsing/pkg/AndroidPackage;Landroid/content/pm/PackageInfoLite;)V\n"
                "    .locals 2\n"
                "    new-instance v0, Lcom/android/server/pm/PackageManagerException;\n"
                "    throw v0\n"
                ".end method\n\n"
                ".method public static compareSignatures([Landroid/content/pm/Signature;[Landroid/content/pm/Signature;)I\n"
                "    .locals 1\n"
                "    const/4 v0, -0x3\n"
                "    return v0\n"
                ".end method\n",
            )
            write_text_lf(
                smali_root / "com" / "android" / "systemui" / "statusbar" / "BlurUtils.smali",
                ".class public Lcom/android/systemui/statusbar/BlurUtils;\n"
                ".super Ljava/lang/Object;\n\n"
                ".method public supportsBlursOnWindows()Z\n"
                "    .locals 1\n"
                "    const/4 v0, 0x1\n"
                "    return v0\n"
                ".end method\n",
            )

            report_1 = apply_fn(smali_root, collected_rules)
            self.assertIsNotNone(report_1)

            apk_sig_after = (
                smali_root / "android" / "util" / "apk" / "ApkSignatureVerifier.smali"
            ).read_text(encoding="utf-8")
            blur_after = (
                smali_root / "com" / "android" / "systemui" / "statusbar" / "BlurUtils.smali"
            ).read_text(encoding="utf-8")

            self.assertIn("patched-by-frost-forge", apk_sig_after + blur_after)
            self.assertIn("const/4 v0, 0x0", blur_after)

            snapshot_1 = {
                rel: p.read_text(encoding="utf-8")
                for p in sorted(smali_root.rglob("*.smali"))
                for rel in [p.relative_to(smali_root).as_posix()]
            }
            apply_fn(smali_root, collected_rules)
            snapshot_2 = {
                rel: p.read_text(encoding="utf-8")
                for p in sorted(smali_root.rglob("*.smali"))
                for rel in [p.relative_to(smali_root).as_posix()]
            }
            self.assertEqual(snapshot_1, snapshot_2, "Smali patching must be strictly idempotent")

    def test_extended_feature_packs_and_cli_tools(self) -> None:
        staging_injectors = (
            "connectivity/inject_connectivity.py",
            "media_dsp/inject_media_dsp.py",
            "themes_and_ui/inject_ui_pack.py",
            "security_spoof/inject_spoof.py",
            "power_thermal/inject_power_thermal.py",
            "gaming_engine/inject_gaming.py",
        )
        present_injectors = [
            FORGE_ROOT / rel for rel in staging_injectors if (FORGE_ROOT / rel).is_file()
        ]

        if present_injectors:
            with tempfile.TemporaryDirectory(prefix="frost_extpacks_") as tmp:
                work_dir = Path(tmp) / "work"
                staging = work_dir / "staging_system"
                write_text_lf(staging / "system" / "build.prop", "ro.build.version.sdk=31\n")
                write_text_lf(staging / "system" / "product" / "etc" / "build.prop", "ro.product.brand=POCO\n")
                write_text_lf(staging / "my_product" / "build.prop", "ro.oplus.image.my_product.type=realme\n")

                for inj in present_injectors:
                    subprocess.run(
                        [
                            sys.executable,
                            str(inj),
                            "--staging-dir",
                            str(staging),
                            "--profile",
                            "realmeui3_max",
                        ],
                        cwd=str(FORGE_ROOT),
                        check=True,
                        capture_output=True,
                        text=True,
                    )

        twrp_builder = FORGE_ROOT / "ota_recovery" / "make_twrp_zip.py"
        if twrp_builder.is_file():
            subprocess.run(
                [sys.executable, str(twrp_builder), "--self-test"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

        tui_script = FORGE_ROOT / "tools" / "frost_tui.py"
        if tui_script.is_file():
            subprocess.run(
                [sys.executable, str(tui_script), "--non-interactive", "--check"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

        bench_script = FORGE_ROOT / "tools" / "bench_frost_adb.py"
        if bench_script.is_file():
            subprocess.run(
                [sys.executable, str(bench_script), "--check"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

        dl_kern_script = FORGE_ROOT / "tools" / "download_prebuilt_kernel.py"
        if dl_kern_script.is_file():
            subprocess.run(
                [sys.executable, str(dl_kern_script), "--check"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

        repack_boot_py = FORGE_ROOT / "tools" / "repack_boot_local.py"
        if repack_boot_py.is_file():
            subprocess.run(
                [sys.executable, str(repack_boot_py), "--check"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

    def test_port_oplus_and_release_packager_e2e(self) -> None:
        port_script = FORGE_ROOT / "kitchen" / "port_oplus.py"
        pkg_script = FORGE_ROOT / "flasher" / "package_release.py"
        vbmeta_script = FORGE_ROOT / "flasher" / "vbmeta" / "make_vbmeta.py"
        if not (port_script.is_file() and pkg_script.is_file() and vbmeta_script.is_file()):
            self.skipTest("port_oplus.py or package_release.py missing")

        with tempfile.TemporaryDirectory(prefix="frost_port_pkg_e2e_") as tmp:
            root = Path(tmp)
            stock = root / "stock"
            donor = root / "donor"
            hal_pack = root / "hal_pack"
            staging = root / "work" / "staging_system"
            out_dir = root / "out"
            dist_dir = root / "dist"

            (stock / "system_ext" / "apex").mkdir(parents=True, exist_ok=True)
            (stock / "system_ext" / "apex" / "com.android.vndk.v30.apex").write_bytes(b"VNDK30_APEX")

            (donor / "system" / "system" / "etc" / "vintf").mkdir(parents=True, exist_ok=True)
            (donor / "system" / "system" / "build.prop").write_text(
                "ro.build.version.release=12\nro.build.version.sdk=31\n", encoding="utf-8", newline="\n"
            )
            (donor / "system" / "system" / "etc" / "vintf" / "manifest.xml").write_text(
                '<manifest version="1.0" type="framework"><vendor-ndk><version>31</version></vendor-ndk></manifest>\n',
                encoding="utf-8",
                newline="\n",
            )
            (donor / "my_product").mkdir(parents=True, exist_ok=True)
            (donor / "my_product" / "build.prop").write_text("ro.oplus.image.my_product.type=RU\n", encoding="utf-8", newline="\n")
            (hal_pack / "system" / "bin").mkdir(parents=True, exist_ok=True)
            (hal_pack / "system" / "bin" / "frost-early-hal.sh").write_text("#!/system/bin/sh\n", encoding="utf-8", newline="\n")

            subprocess.run(
                [
                    sys.executable,
                    str(port_script),
                    "--stock-dir",
                    str(stock),
                    "--donor-dir",
                    str(donor),
                    "--staging-dir",
                    str(staging),
                    "--hal-dir",
                    str(hal_pack),
                    "--profile",
                    "realmeui3_max",
                ],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertTrue((staging / "system" / "system_ext" / "apex" / "com.android.vndk.v30.apex").is_file())
            self.assertTrue((staging / "my_product" / "build.prop").is_file())

            (out_dir / "kernel").mkdir(parents=True, exist_ok=True)
            (out_dir / "system.img").write_bytes(b"\x3a\xff\x26\xed" + b"\x00" * 252)
            (out_dir / "boot.img").write_bytes(b"ANDROID!" + b"\x00" * 4088)
            (out_dir / "kernel" / "Image.gz").write_bytes(b"\x1f\x8b\x08\x00")
            (out_dir / "kernel" / "AnyKernel3-frost-ksu.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)

            subprocess.run(
                [sys.executable, str(vbmeta_script), "--out", str(out_dir / "vbmeta.img")],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [
                    sys.executable,
                    str(pkg_script),
                    "--out-dir",
                    str(out_dir),
                    "--dist-dir",
                    str(dist_dir),
                    "--profile",
                    "realmeui3_max",
                ],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )
            zips = list(dist_dir.glob("*.zip"))
            self.assertGreaterEqual(len(zips), 1)

    def test_prebuilt_kernel_and_repack_contract(self) -> None:
        forge_sh = (FORGE_ROOT / "forge.sh").read_text(encoding="utf-8")
        self.assertIn("prebuilt-kernel)", forge_sh)
        self.assertIn("--prebuilt-kernel", forge_sh)
        self.assertIn("run_prebuilt_kernel", forge_sh)

        repack_local = FORGE_ROOT / "tools" / "repack_boot_local.py"
        dl_prebuilt = FORGE_ROOT / "tools" / "download_prebuilt_kernel.py"
        for tool in (repack_local, dl_prebuilt):
            subprocess.run(
                [sys.executable, str(tool), "--check"],
                cwd=str(FORGE_ROOT),
                check=True,
                capture_output=True,
                text=True,
            )

        real_kimg = FORGE_ROOT / "out" / "kernel" / "Image.gz"
        if real_kimg.is_file() and real_kimg.stat().st_size > 1_000_000:
            import gzip

            raw_img = gzip.decompress(real_kimg.read_bytes())
            self.assertEqual(raw_img[0x38:0x3C], b"ARMd", "Expected ARM64 Linux Image header magic at 0x38")
            self.assertIn(b"Linux version 5.4.242", raw_img)
            self.assertIn(b"susfs", raw_img.lower())
            self.assertIn(b"tcp_bbr", raw_img)


def load_full_suite() -> unittest.TestSuite:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for cls in (
        TestLineEndingsAndEncoding,
        TestPythonCompilation,
        TestConfigsAndSchemas,
        TestKernelPatchesAndBlobs,
        TestFunctionalDryRunIntegration,
    ):
        suite.addTests(loader.loadTestsFromTestCase(cls))
    return suite


if __name__ == "__main__":
    unittest.main(verbosity=2)
