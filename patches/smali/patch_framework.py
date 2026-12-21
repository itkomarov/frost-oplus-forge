#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Automated Dalvik/Smali Bytecode Patching Engine
Patches closed-source Android 12 (SDK 31) Oplus / AOSP bytecode in:
  - `system/framework/framework.jar`
  - `system/framework/services.jar` (+ `oplus-services.jar` if present)
  - `OplusSystemUI.apk` / `SystemUI.apk`

Designed for dual execution:
  1. Pure-Python Smali AST/regex rule execution (`apply_rules_to_smali_tree`)
     usable offline on Windows & Linux for deterministic unit testing.
  2. Full VDS archive pipeline (`baksmali d` / `apktool d -r` -> rule engine ->
     `smali a --api 31` -> `ZIP_STORED` repack -> `zipalign -f -p 4` -> stale
     `.odex`/`.vdex`/`.art` cleanup -> `FsMetadataRegistry` + JSON report).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Ensure repo root is importable when invoked directly as `python patches/smali/patch_framework.py`
_THIS_FILE = Path(__file__).resolve()
_REPO_ROOT = _THIS_FILE.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lib.python_common import (  # noqa: E402
    FORGE_ROOT,
    FsMetadataRegistry,
    load_frost_env,
    log_info,
    log_warn,
    run_checked,
    sha256_file,
    write_text_lf,
)
from patches.smali.rules import (  # noqa: E402
    ALL_SMALI_RULES,
    FRAMEWORK_RULES,
    IDEMPOTENCY_MARKER,
    SERVICES_RULES,
    SYSTEMUI_RULES,
    SmaliRule,
    get_all_rules,
)

DEX_ENTRY_RE = re.compile(r"^classes\d*\.dex$")
CLASS_DIRECTIVE_RE = re.compile(r"(?m)^\.class\b[^\n]*?(L[A-Za-z0-9_/$]+;)")
METHOD_BLOCK_RE = re.compile(
    r"(?m)^([ \t]*\.method\b[^\n]*\n)(.*?)^([ \t]*\.end method[ \t]*)(?=\n|$)",
    re.DOTALL,
)
METHOD_HEADER_RE = re.compile(
    r"^\.method\s+((?:[a-z0-9_-]+\s+)*)([^\s(]+\([^)]*\)\S+)\s*$"
)

TARGET_API_LEVEL = 31


@dataclass
class RuleApplicationRecord:
    rule_name: str
    rel_path: str
    class_descriptor: str
    method_signature: str
    action: str


@dataclass
class PatchReport:
    smali_root: str
    scanned_files: int = 0
    patched_files: int = 0
    patched_methods: int = 0
    already_patched: int = 0
    matched_rules: List[str] = field(default_factory=list)
    rule_hits: Dict[str, int] = field(default_factory=dict)
    modified_paths: List[str] = field(default_factory=list)
    details: List[RuleApplicationRecord] = field(default_factory=list)

    @property
    def files_modified(self) -> int:
        return self.patched_files

    @property
    def total_files_patched(self) -> int:
        return self.patched_files

    @property
    def methods_patched(self) -> int:
        return self.patched_methods

    @property
    def total_methods_patched(self) -> int:
        return self.patched_methods

    @property
    def applied_count(self) -> int:
        return self.patched_methods

    def record_hit(
        self,
        rule_name: str,
        rel_path: str,
        class_descriptor: str,
        method_signature: str,
        action: str = "patched",
    ) -> None:
        self.patched_methods += 1
        self.rule_hits[rule_name] = self.rule_hits.get(rule_name, 0) + 1
        if rule_name not in self.matched_rules:
            self.matched_rules.append(rule_name)
        self.details.append(
            RuleApplicationRecord(
                rule_name=rule_name,
                rel_path=rel_path,
                class_descriptor=class_descriptor,
                method_signature=method_signature,
                action=action,
            )
        )

    def record_already_patched(self, rule_name: str) -> None:
        self.already_patched += 1
        if rule_name not in self.matched_rules:
            self.matched_rules.append(rule_name)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "smali_root": self.smali_root,
            "scanned_files": self.scanned_files,
            "patched_files": self.patched_files,
            "patched_methods": self.patched_methods,
            "already_patched": self.already_patched,
            "matched_rules": list(self.matched_rules),
            "rule_hits": dict(self.rule_hits),
            "modified_paths": list(self.modified_paths),
            "details": [asdict(d) for d in self.details],
        }


def _param_has_end_param(lines: Sequence[str], start_idx: int) -> bool:
    """
    In official Smali grammar (`smaliParser.g`), `.param` only has nested
    parameter annotations when terminated by an explicit `.end param` immediately
    following one or more `.annotation ... .end annotation` blocks.
    """
    idx = start_idx + 1
    saw_annotation = False
    n = len(lines)
    while idx < n:
        s = lines[idx].strip()
        if not s or s.startswith("#"):
            idx += 1
            continue
        if s == ".annotation" or s.startswith(".annotation "):
            saw_annotation = True
            depth = 0
            while idx < n:
                cs = lines[idx].strip()
                if cs == ".annotation" or cs.startswith(".annotation "):
                    depth += 1
                elif cs.startswith(".end annotation"):
                    depth -= 1
                    if depth <= 0:
                        idx += 1
                        break
                idx += 1
            continue
        if saw_annotation and (s == ".end param" or s.startswith(".end param ")):
            return True
        return False
    return False


def _extract_method_level_annotations(body: str) -> List[str]:
    """
    Extracts method-level `.annotation ... .end annotation` blocks (such as
    `Ldalvik/annotation/Throws;` and `Landroid/compat/annotation/UnsupportedAppUsage;`)
    while ignoring parameter-scoped annotations inside `.param ... .end param`.
    """
    preserved: List[str] = []
    lines = body.splitlines()
    n = len(lines)
    i = 0
    in_param_block = False

    while i < n:
        stripped = lines[i].strip()
        if in_param_block:
            if stripped == ".end param" or stripped.startswith(".end param "):
                in_param_block = False
            i += 1
            continue

        if stripped == ".param" or stripped.startswith(".param "):
            if _param_has_end_param(lines, i):
                in_param_block = True
            i += 1
            continue

        if stripped == ".annotation" or stripped.startswith(".annotation "):
            depth = 0
            while i < n:
                cur = lines[i]
                cs = cur.strip()
                preserved.append(cur)
                if cs == ".annotation" or cs.startswith(".annotation "):
                    depth += 1
                elif cs.startswith(".end annotation"):
                    depth -= 1
                    if depth <= 0:
                        break
                i += 1
        i += 1

    return preserved


def apply_rules_to_smali_text(
    content: str,
    rel_posix_path: str,
    rules: Sequence[SmaliRule],
) -> Tuple[str, List[Tuple[str, str, str, str]], List[str]]:
    """
    Applies all matching `SmaliRule` definitions to a single normalized `.smali`
    document in memory.
    Returns `(updated_content, applied_records, already_patched_rule_names)`.
    """
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    cls_match = CLASS_DIRECTIVE_RE.search(normalized)
    class_descriptor = cls_match.group(1) if cls_match else ""

    matching_rules = [
        rule for rule in rules if rule.matches_file(rel_posix_path, class_descriptor)
    ]
    if not matching_rules:
        return normalized, [], []

    applied: List[Tuple[str, str, str, str]] = []
    already_patched_rules: List[str] = []

    def _transform_method(match: re.Match[str]) -> str:
        header_line = match.group(1)
        body = match.group(2)
        footer = match.group(3)

        header_parsed = METHOD_HEADER_RE.match(header_line.strip())
        if not header_parsed:
            return match.group(0)

        modifiers = set(header_parsed.group(1).split())
        signature = header_parsed.group(2)

        # Never inject bytecode into abstract interface methods or JNI native stubs
        if "abstract" in modifiers or "native" in modifiers:
            return match.group(0)

        is_ctor = signature.startswith("<init>(") or signature.startswith("<clinit>(")

        # 1. Check whole-method replacement rules first
        for rule in matching_rules:
            for spec in rule.method_replacements:
                if is_ctor and not spec.allow_constructors:
                    continue
                if not spec.method_pattern.fullmatch(signature):
                    continue

                if IDEMPOTENCY_MARKER in body:
                    already_patched_rules.append(rule.name)
                    return match.group(0)

                annotations = _extract_method_level_annotations(body)
                indent = "    "
                rebuilt_lines: List[str] = [f"{indent}.locals {spec.locals_count}"]
                if annotations:
                    rebuilt_lines.extend(annotations)
                rebuilt_lines.append("")
                rebuilt_lines.append(f"{indent}{IDEMPOTENCY_MARKER}: {rule.name}")
                for inst in spec.instructions:
                    rebuilt_lines.append(f"{indent}{inst}" if inst else "")

                new_body = "\n".join(rebuilt_lines) + "\n"
                applied.append(
                    (rule.name, rel_posix_path, class_descriptor, signature)
                )
                return f"{header_line}{new_body}{footer}"

        # 2. Check inline instruction-rewrite rules
        updated_body = body
        body_changed = False
        for rule in matching_rules:
            if not rule.instruction_rewrites:
                continue
            rule_marker = f"{IDEMPOTENCY_MARKER}: {rule.name}"
            if rule_marker in updated_body:
                already_patched_rules.append(rule.name)
                continue
            for rw in rule.instruction_rewrites:
                if not rw.method_pattern.fullmatch(signature):
                    continue
                updated_body, count = rw.instruction_pattern.subn(
                    rw.replacement_template, updated_body
                )
                if count > 0:
                    body_changed = True
                    for _ in range(count):
                        applied.append(
                            (rule.name, rel_posix_path, class_descriptor, signature)
                        )

        if body_changed:
            return f"{header_line}{updated_body}{footer}"
        return match.group(0)

    transformed = METHOD_BLOCK_RE.sub(_transform_method, normalized)
    return transformed, applied, already_patched_rules


def apply_rules_to_smali_tree(
    smali_root: Path | str,
    rules: Optional[Iterable[SmaliRule] | SmaliRule] = None,
    *,
    dry_run: bool = False,
) -> PatchReport:
    """
    Walks `smali_root` deterministically, applies `rules` (defaults to `ALL_SMALI_RULES`)
    to every `.smali` file, writes updated files with strict UTF-8 LF (`\\n`) line endings
    (unless `dry_run=True`), and returns a structured `PatchReport`.
    """
    root = Path(smali_root)
    if rules is None:
        rule_list: List[SmaliRule] = list(ALL_SMALI_RULES)
    elif isinstance(rules, SmaliRule):
        rule_list = [rules]
    else:
        rule_list = list(rules)

    report = PatchReport(smali_root=str(root))
    if not root.exists():
        return report

    smali_files = sorted(p for p in root.rglob("*.smali") if p.is_file())
    report.scanned_files = len(smali_files)

    for smali_file in smali_files:
        rel_posix = smali_file.relative_to(root).as_posix()
        raw_text = smali_file.read_text(encoding="utf-8", errors="replace")
        updated_text, applied_records, already_rules = apply_rules_to_smali_text(
            raw_text, rel_posix, rule_list
        )

        for r_name in already_rules:
            report.record_already_patched(r_name)

        if applied_records:
            report.patched_files += 1
            report.modified_paths.append(rel_posix)
            for r_name, r_path, cls_desc, sig in applied_records:
                report.record_hit(r_name, r_path, cls_desc, sig, action="patched")
            if not dry_run:
                write_text_lf(smali_file, updated_text)

    return report


@dataclass
class ToolchainCommands:
    baksmali_cmd: Optional[List[str]]
    smali_cmd: Optional[List[str]]
    apktool_cmd: Optional[List[str]]
    zipalign_bin: Optional[str]


def _find_tool_binary(name: str) -> Optional[str]:
    toolchain_candidate = FORGE_ROOT / "toolchain" / "bin" / name
    if toolchain_candidate.is_file() and os.access(toolchain_candidate, os.X_OK):
        return str(toolchain_candidate)
    return shutil.which(name)


def resolve_smali_toolchain() -> ToolchainCommands:
    java_bin = shutil.which("java")
    baksmali_bin = _find_tool_binary("baksmali")
    smali_bin = _find_tool_binary("smali")
    apktool_bin = _find_tool_binary("apktool")
    zipalign_bin = _find_tool_binary("zipalign")

    baksmali_cmd: Optional[List[str]] = [baksmali_bin] if baksmali_bin else None
    smali_cmd: Optional[List[str]] = [smali_bin] if smali_bin else None
    apktool_cmd: Optional[List[str]] = [apktool_bin] if apktool_bin else None

    if java_bin:
        if baksmali_cmd is None:
            for jar in (
                FORGE_ROOT / "toolchain" / "bin" / "baksmali.jar",
                Path("/usr/share/java/baksmali.jar"),
            ):
                if jar.is_file():
                    baksmali_cmd = [java_bin, "-Xmx2048m", "-jar", str(jar)]
                    break
        if smali_cmd is None:
            for jar in (
                FORGE_ROOT / "toolchain" / "bin" / "smali.jar",
                Path("/usr/share/java/smali.jar"),
            ):
                if jar.is_file():
                    smali_cmd = [java_bin, "-Xmx2048m", "-jar", str(jar)]
                    break
        if apktool_cmd is None:
            for jar in (
                FORGE_ROOT / "toolchain" / "bin" / "apktool.jar",
                Path("/usr/share/apktool/apktool.jar"),
                Path("/usr/share/java/apktool.jar"),
            ):
                if jar.is_file():
                    apktool_cmd = [java_bin, "-Xmx2048m", "-jar", str(jar)]
                    break

    return ToolchainCommands(
        baksmali_cmd=baksmali_cmd,
        smali_cmd=smali_cmd,
        apktool_cmd=apktool_cmd,
        zipalign_bin=zipalign_bin,
    )


def _should_store_uncompressed(entry_name: str) -> bool:
    base = Path(entry_name).name
    if base == "resources.arsc":
        return True
    if DEX_ENTRY_RE.fullmatch(entry_name):
        return True
    if entry_name.endswith(".so"):
        return True
    return False


def _required_alignment(entry_name: str, compress_type: int) -> int:
    if compress_type != zipfile.ZIP_STORED:
        return 1
    if entry_name.endswith(".so"):
        return 4096
    return 4


def _strip_zipalign_padding_extra(extra: bytes) -> bytes:
    """
    Parses standard PKWARE TLV `extra` fields while stripping any old `0xD935`
    Android `zipalign` padding field or trailing raw zero padding so clean
    alignment padding can be recalculated deterministically.
    """
    out = bytearray()
    offset = 0
    total = len(extra)
    while offset + 4 <= total:
        header_id, data_size = struct.unpack_from("<HH", extra, offset)
        end = offset + 4 + data_size
        if end > total:
            break
        if header_id != 0xD935 and not (header_id == 0 and data_size == 0):
            out.extend(extra[offset:end])
        offset = end
    return bytes(out)


def repack_archive_with_updated_dex(
    source_archive: Path,
    updated_dex_map: Dict[str, Path],
    dest_archive: Path,
    zipalign_bin: Optional[str] = None,
) -> None:
    """
    Rebuilds a JAR/APK archive with updated `classes*.dex` entries:
      - Forces `ZIP_STORED` for `classes*.dex`, `resources.arsc`, and native `.so` libs.
      - Pre-aligns `ZIP_STORED` entry data offsets in pure Python (`4096` bytes for
        `.so`, `4` bytes for `classes*.dex` / `resources.arsc` / other stored assets).
      - Runs `zipalign -f -p 4` when `zipalign` is available on the build host.
    """
    dest_archive.parent.mkdir(parents=True, exist_ok=True)
    tmp_unaligned = dest_archive.with_name(f".{dest_archive.name}.repack.tmp")
    tmp_aligned = dest_archive.with_name(f".{dest_archive.name}.aligned.tmp")

    try:
        with zipfile.ZipFile(source_archive, "r") as zin, zipfile.ZipFile(
            tmp_unaligned, "w"
        ) as zout:
            seen_entries: set[str] = set()
            for item in zin.infolist():
                entry_name = item.filename
                seen_entries.add(entry_name)

                if entry_name in updated_dex_map:
                    payload = updated_dex_map[entry_name].read_bytes()
                else:
                    payload = zin.read(entry_name)

                is_dir = entry_name.endswith("/")
                if is_dir:
                    compress_type = zipfile.ZIP_STORED
                elif _should_store_uncompressed(entry_name):
                    compress_type = zipfile.ZIP_STORED
                else:
                    compress_type = item.compress_type

                new_info = zipfile.ZipInfo(
                    filename=entry_name,
                    date_time=item.date_time,
                )
                new_info.compress_type = compress_type
                new_info.create_system = item.create_system
                new_info.external_attr = item.external_attr
                new_info.comment = item.comment
                # Clear streaming data-descriptor bit (bit 3) so sizes/CRC sit in local header
                new_info.flag_bits = item.flag_bits & ~0x0008

                base_extra = _strip_zipalign_padding_extra(item.extra)
                align = _required_alignment(entry_name, compress_type)
                if align > 1 and not is_dir:
                    fname_bytes = entry_name.encode("utf-8")
                    header_offset = zout.fp.tell()
                    data_start = header_offset + 30 + len(fname_bytes) + len(base_extra)
                    remainder = data_start % align
                    if remainder != 0:
                        pad_len = (align - remainder) % align
                        if pad_len < 4:
                            # Use raw zero-padding when < 4 bytes; TLV 0xD935 when >= 4 bytes
                            pad_total = (align - ((data_start + 4) % align)) % align
                            base_extra += struct.pack("<HH", 0xD935, pad_total) + (
                                b"\x00" * pad_total
                            )
                        else:
                            tlv_payload = pad_len - 4
                            base_extra += struct.pack("<HH", 0xD935, tlv_payload) + (
                                b"\x00" * tlv_payload
                            )
                new_info.extra = base_extra
                zout.writestr(new_info, payload, compress_type=compress_type)

            # Append any brand-new dex split if ever introduced
            for dex_name, dex_path in sorted(updated_dex_map.items()):
                if dex_name in seen_entries:
                    continue
                payload = dex_path.read_bytes()
                new_info = zipfile.ZipInfo(
                    filename=dex_name, date_time=(2022, 1, 1, 0, 0, 0)
                )
                new_info.compress_type = zipfile.ZIP_STORED
                new_info.external_attr = 0o644 << 16
                fname_bytes = dex_name.encode("utf-8")
                data_start = zout.fp.tell() + 30 + len(fname_bytes)
                rem = data_start % 4
                if rem != 0:
                    pad_total = (4 - ((data_start + 4) % 4)) % 4
                    new_info.extra = struct.pack("<HH", 0xD935, pad_total) + (
                        b"\x00" * pad_total
                    )
                zout.writestr(new_info, payload, compress_type=zipfile.ZIP_STORED)

        if zipalign_bin:
            run_checked(
                [zipalign_bin, "-f", "-p", "4", str(tmp_unaligned), str(tmp_aligned)]
            )
            shutil.move(str(tmp_aligned), str(dest_archive))
        else:
            shutil.move(str(tmp_unaligned), str(dest_archive))
    finally:
        for leftover in (tmp_unaligned, tmp_aligned):
            if leftover.exists():
                leftover.unlink()


def _verify_dex_magic(dex_file: Path) -> None:
    if not dex_file.is_file() or dex_file.stat().st_size < 112:
        raise RuntimeError(f"Compiled DEX output missing or truncated: {dex_file}")
    magic = dex_file.read_bytes()[:4]
    if magic != b"dex\n":
        raise RuntimeError(
            f"Invalid DEX magic in {dex_file}: {magic!r} (expected b'dex\\n')"
        )


def patch_archive_on_vds(
    archive_path: Path,
    rules: Sequence[SmaliRule],
    archive_work_dir: Path,
    toolchain: ToolchainCommands,
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Disassembles `classes*.dex` from `archive_path` using `baksmali d` (or fallback
    `apktool d -r`), runs `apply_rules_to_smali_tree`, recompiles modified `.dex`
    files via `smali a --api 31` (or `apktool b`), repacks with `ZIP_STORED` and
    `zipalign -f -p 4`, and returns a detailed per-archive dictionary for
    `smali_patch_report.json`.
    """
    if archive_work_dir.exists():
        shutil.rmtree(archive_work_dir)
    archive_work_dir.mkdir(parents=True, exist_ok=True)

    original_sha256 = sha256_file(archive_path)
    original_size = archive_path.stat().st_size

    with zipfile.ZipFile(archive_path, "r") as zf:
        dex_entries = sorted(
            name for name in zf.namelist() if DEX_ENTRY_RE.fullmatch(name)
        )

    if not dex_entries:
        log_warn(f"Skipping {archive_path.name}: no classes*.dex inside archive.")
        return {
            "archive": str(archive_path),
            "status": "skipped_no_dex",
            "dex_entries": [],
            "patched_dex_entries": [],
            "patched_methods": 0,
            "patched_files": 0,
            "matched_rules": [],
            "rule_hits": {},
            "sha256_before": original_sha256,
            "sha256_after": original_sha256,
        }

    updated_dex_map: Dict[str, Path] = {}
    combined_rule_hits: Dict[str, int] = {}
    matched_rules: List[str] = []
    total_patched_methods = 0
    total_patched_files = 0
    total_already_patched = 0
    dex_reports: Dict[str, Any] = {}

    use_baksmali = (
        toolchain.baksmali_cmd is not None and toolchain.smali_cmd is not None
    )

    if use_baksmali:
        assert toolchain.baksmali_cmd is not None
        assert toolchain.smali_cmd is not None
        extracted_dex_dir = archive_work_dir / "dex_in"
        rebuilt_dex_dir = archive_work_dir / "dex_out"
        extracted_dex_dir.mkdir(parents=True, exist_ok=True)
        rebuilt_dex_dir.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(archive_path, "r") as zf:
            for dex_name in dex_entries:
                zf.extract(dex_name, path=extracted_dex_dir)

        for dex_name in dex_entries:
            dex_in = extracted_dex_dir / dex_name
            smali_dir = archive_work_dir / f"smali_{dex_name[:-4]}"
            run_checked(
                [
                    *toolchain.baksmali_cmd,
                    "d",
                    "--api",
                    str(TARGET_API_LEVEL),
                    "-o",
                    str(smali_dir),
                    str(dex_in),
                ]
            )
            dex_report = apply_rules_to_smali_tree(smali_dir, rules, dry_run=False)
            dex_reports[dex_name] = dex_report.to_dict()
            total_already_patched += dex_report.already_patched

            for r_name in dex_report.matched_rules:
                if r_name not in matched_rules:
                    matched_rules.append(r_name)

            if dex_report.patched_methods > 0:
                total_patched_methods += dex_report.patched_methods
                total_patched_files += dex_report.patched_files
                for r_name, count in dex_report.rule_hits.items():
                    combined_rule_hits[r_name] = (
                        combined_rule_hits.get(r_name, 0) + count
                    )

                if not dry_run:
                    dex_out = rebuilt_dex_dir / dex_name
                    run_checked(
                        [
                            *toolchain.smali_cmd,
                            "a",
                            "--api",
                            str(TARGET_API_LEVEL),
                            "-o",
                            str(dex_out),
                            str(smali_dir),
                        ]
                    )
                    _verify_dex_magic(dex_out)
                    updated_dex_map[dex_name] = dex_out
    elif toolchain.apktool_cmd is not None:
        log_info(
            f"baksmali/smali not found; falling back to `apktool d -r` for {archive_path.name}"
        )
        apktool_dir = archive_work_dir / "apktool_unpacked"
        run_checked(
            [
                *toolchain.apktool_cmd,
                "d",
                "-r",
                "-f",
                "-o",
                str(apktool_dir),
                str(archive_path),
            ]
        )

        smali_subdirs = sorted(
            d
            for d in apktool_dir.iterdir()
            if d.is_dir() and (d.name == "smali" or d.name.startswith("smali_classes"))
        )
        modified_subdirs: List[Tuple[str, Path]] = []

        for subdir in smali_subdirs:
            if subdir.name == "smali":
                dex_name = "classes.dex"
            else:
                suffix = subdir.name.replace("smali_classes", "")
                dex_name = f"classes{suffix}.dex"

            dex_report = apply_rules_to_smali_tree(subdir, rules, dry_run=False)
            dex_reports[dex_name] = dex_report.to_dict()
            total_already_patched += dex_report.already_patched
            for r_name in dex_report.matched_rules:
                if r_name not in matched_rules:
                    matched_rules.append(r_name)

            if dex_report.patched_methods > 0:
                total_patched_methods += dex_report.patched_methods
                total_patched_files += dex_report.patched_files
                for r_name, count in dex_report.rule_hits.items():
                    combined_rule_hits[r_name] = (
                        combined_rule_hits.get(r_name, 0) + count
                    )
                modified_subdirs.append((dex_name, subdir))

        if modified_subdirs and not dry_run:
            rebuilt_dex_dir = archive_work_dir / "dex_out"
            rebuilt_dex_dir.mkdir(parents=True, exist_ok=True)
            if toolchain.smali_cmd is not None:
                for dex_name, subdir in modified_subdirs:
                    dex_out = rebuilt_dex_dir / dex_name
                    run_checked(
                        [
                            *toolchain.smali_cmd,
                            "a",
                            "--api",
                            str(TARGET_API_LEVEL),
                            "-o",
                            str(dex_out),
                            str(subdir),
                        ]
                    )
                    _verify_dex_magic(dex_out)
                    updated_dex_map[dex_name] = dex_out
            else:
                rebuilt_pkg = archive_work_dir / f"rebuilt_{archive_path.name}"
                run_checked(
                    [
                        *toolchain.apktool_cmd,
                        "b",
                        "-o",
                        str(rebuilt_pkg),
                        str(apktool_dir),
                    ]
                )
                with zipfile.ZipFile(rebuilt_pkg, "r") as zf:
                    for dex_name, _ in modified_subdirs:
                        zf.extract(dex_name, path=rebuilt_dex_dir)
                        dex_out = rebuilt_dex_dir / dex_name
                        _verify_dex_magic(dex_out)
                        updated_dex_map[dex_name] = dex_out
    else:
        raise RuntimeError(
            "Neither (`baksmali` + `smali`) nor `apktool` was found on PATH or "
            f"{FORGE_ROOT / 'toolchain/bin'}. Run `./forge.sh setup-vds` first."
        )

    final_sha256 = original_sha256
    final_size = original_size
    status = "unchanged"

    if total_patched_methods > 0:
        if dry_run:
            status = "dry_run_would_patch"
        else:
            repack_archive_with_updated_dex(
                source_archive=archive_path,
                updated_dex_map=updated_dex_map,
                dest_archive=archive_path,
                zipalign_bin=toolchain.zipalign_bin,
            )
            final_sha256 = sha256_file(archive_path)
            final_size = archive_path.stat().st_size
            status = "patched"
    elif total_already_patched > 0:
        status = "already_patched"

    return {
        "archive": str(archive_path),
        "status": status,
        "dex_entries": dex_entries,
        "patched_dex_entries": sorted(updated_dex_map.keys()),
        "patched_methods": total_patched_methods,
        "patched_files": total_patched_files,
        "already_patched": total_already_patched,
        "matched_rules": matched_rules,
        "rule_hits": combined_rule_hits,
        "sha256_before": original_sha256,
        "sha256_after": final_sha256,
        "size_before": original_size,
        "size_after": final_size,
        "dex_reports": dex_reports,
    }


def discover_staging_targets(
    staging_dir: Path,
) -> List[Tuple[str, Path, Tuple[SmaliRule, ...]]]:
    """
    Locates bootclasspath JARs (`framework.jar`, `services.jar`, optional
    `oplus-services.jar`) and `OplusSystemUI.apk` / `SystemUI.apk` across
    System-as-Root flattened partitions while deduplicating symlinked paths.
    """
    targets: List[Tuple[str, Path, Tuple[SmaliRule, ...]]] = []
    seen_realpaths: set[Path] = set()

    def _add_if_present(
        label: str, candidates: Iterable[Path], rules: Tuple[SmaliRule, ...]
    ) -> None:
        for cand in candidates:
            if not cand.is_file():
                continue
            resolved = cand.resolve()
            if resolved in seen_realpaths:
                continue
            seen_realpaths.add(resolved)
            targets.append((label, cand, rules))
            return

    _add_if_present(
        "framework.jar",
        (
            staging_dir / "system" / "framework" / "framework.jar",
            staging_dir / "framework" / "framework.jar",
        ),
        FRAMEWORK_RULES,
    )

    _add_if_present(
        "services.jar",
        (
            staging_dir / "system" / "framework" / "services.jar",
            staging_dir / "framework" / "services.jar",
        ),
        SERVICES_RULES,
    )

    _add_if_present(
        "oplus-services.jar",
        (
            staging_dir / "system" / "framework" / "oplus-services.jar",
            staging_dir / "framework" / "oplus-services.jar",
        ),
        SERVICES_RULES,
    )

    priv_app_roots = (
        staging_dir / "system" / "system_ext" / "priv-app",
        staging_dir / "system_ext" / "priv-app",
        staging_dir / "my_product" / "priv-app",
        staging_dir / "my_stock" / "priv-app",
        staging_dir / "system" / "product" / "priv-app",
        staging_dir / "product" / "priv-app",
        staging_dir / "system" / "priv-app",
    )

    for priv_root in priv_app_roots:
        if not priv_root.is_dir():
            continue
        for app_dir in sorted(priv_root.glob("*SystemUI*")):
            if not app_dir.is_dir() or "overlay" in app_dir.name.lower():
                continue
            for apk in sorted(app_dir.glob("*.apk")):
                if "overlay" in apk.name.lower():
                    continue
                resolved = apk.resolve()
                if resolved in seen_realpaths:
                    continue
                seen_realpaths.add(resolved)
                targets.append((apk.name, apk, SYSTEMUI_RULES))

    return targets


def cleanup_stale_oat_artifacts(
    staging_dir: Path,
    patched_archives: Sequence[Path],
    *,
    dry_run: bool = False,
) -> List[str]:
    """
    Removes stale preopted `.odex`, `.vdex`, and `.art` files in
    `system/framework/oat/` (when bootclasspath JARs change) and in `<AppDir>/oat/`
    (when SystemUI APKs change) so Android 12 ART compiles clean oat artifacts.
    """
    removed_rel_paths: List[str] = []
    if not patched_archives:
        return removed_rel_paths

    oat_dirs_to_scrub: List[Path] = []
    boot_jar_patched = any(p.suffix == ".jar" for p in patched_archives)
    if boot_jar_patched:
        oat_dirs_to_scrub.extend(
            [
                staging_dir / "system" / "framework" / "oat",
                staging_dir / "framework" / "oat",
            ]
        )

    for archive in patched_archives:
        local_oat = archive.parent / "oat"
        if local_oat not in oat_dirs_to_scrub:
            oat_dirs_to_scrub.append(local_oat)

    seen_files: set[Path] = set()
    for oat_dir in oat_dirs_to_scrub:
        if not oat_dir.is_dir():
            continue
        for ext in ("*.odex", "*.vdex", "*.art"):
            for stale in sorted(oat_dir.rglob(ext)):
                resolved = stale.resolve()
                if resolved in seen_files or not stale.is_file():
                    continue
                seen_files.add(resolved)
                rel = stale.relative_to(staging_dir).as_posix()
                removed_rel_paths.append(rel)
                if not dry_run:
                    stale.unlink()

    return removed_rel_paths


def patch_staging_rootfs(
    staging_dir: Path,
    work_dir: Path,
    *,
    dry_run: bool = False,
    report_out: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Orchestrates full Smali bytecode patching across `--staging-dir`, updates
    `FsMetadataRegistry` (`smali_fs_meta.json`), removes stale `oat/` artifacts,
    and writes `smali_patch_report.json`.
    """
    frost_env = load_frost_env()
    staging_dir = staging_dir.resolve()
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    if not staging_dir.is_dir():
        raise FileNotFoundError(f"Staging rootfs directory not found: {staging_dir}")

    targets = discover_staging_targets(staging_dir)
    if not targets:
        log_warn(
            f"No framework.jar / services.jar / SystemUI.apk found under {staging_dir}"
        )
        summary: Dict[str, Any] = {
            "device": frost_env.get("DEVICE_CODENAME", "frost"),
            "api_level": TARGET_API_LEVEL,
            "staging_dir": str(staging_dir),
            "work_dir": str(work_dir),
            "dry_run": dry_run,
            "targets_found": 0,
            "archives": [],
            "removed_stale_oat_files": [],
            "total_patched_methods": 0,
            "total_patched_archives": 0,
        }
        out_json = report_out or (work_dir / "smali_patch_report.json")
        write_text_lf(out_json, json.dumps(summary, indent=2, sort_keys=True) + "\n")
        return summary

    toolchain = resolve_smali_toolchain()
    archive_results: List[Dict[str, Any]] = []
    patched_archive_paths: List[Path] = []
    fs_registry = FsMetadataRegistry()

    for idx, (label, archive_path, rules) in enumerate(targets):
        rel_archive = archive_path.relative_to(staging_dir).as_posix()
        log_info(
            f"[{idx + 1}/{len(targets)}] Smali-patching {rel_archive} ({len(rules)} rules)..."
        )
        safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", rel_archive)
        archive_work = work_dir / "archives" / safe_slug

        res = patch_archive_on_vds(
            archive_path=archive_path,
            rules=rules,
            archive_work_dir=archive_work,
            toolchain=toolchain,
            dry_run=dry_run,
        )
        res["label"] = label
        res["rel_path"] = rel_archive
        archive_results.append(res)

        if res["patched_methods"] > 0:
            patched_archive_paths.append(archive_path)
            fs_registry.register(
                rel_path=rel_archive,
                uid=0,
                gid=0,
                mode=0o644,
                selinux_context="u:object_r:system_file:s0",
            )
            log_info(
                f"  -> {rel_archive}: patched {res['patched_methods']} method(s) "
                f"across {res['patched_dex_entries']} ({res['status']})"
            )
        else:
            log_info(f"  -> {rel_archive}: {res['status']}")

    removed_oat = cleanup_stale_oat_artifacts(
        staging_dir, patched_archive_paths, dry_run=dry_run
    )
    if removed_oat:
        log_info(
            f"Removed {len(removed_oat)} stale preopt (.odex/.vdex/.art) file(s)."
        )

    meta_json_path: Optional[str] = None
    if fs_registry.entries and not dry_run:
        saved_meta = fs_registry.save_json(
            staging_dir.parent / "meta", "smali_fs_meta.json"
        )
        meta_json_path = str(saved_meta)

    summary = {
        "device": frost_env.get("DEVICE_CODENAME", "frost"),
        "soc": frost_env.get("SOC_PLATFORM", "jr510"),
        "api_level": TARGET_API_LEVEL,
        "staging_dir": str(staging_dir),
        "work_dir": str(work_dir),
        "dry_run": dry_run,
        "targets_found": len(targets),
        "total_patched_archives": len(patched_archive_paths),
        "total_patched_methods": sum(r["patched_methods"] for r in archive_results),
        "fs_metadata_file": meta_json_path,
        "removed_stale_oat_files": removed_oat,
        "archives": archive_results,
    }

    out_json = report_out or (work_dir / "smali_patch_report.json")
    write_text_lf(out_json, json.dumps(summary, indent=2, sort_keys=True) + "\n")
    log_info(f"Wrote Smali patch report -> {out_json}")
    return summary


def _build_self_test_fixtures(root: Path) -> Dict[str, Path]:
    fixtures: Dict[str, str] = {
        "smali/android/util/apk/ApkSignatureVerifier.smali": """\
.class public Landroid/util/apk/ApkSignatureVerifier;
.super Ljava/lang/Object;

.method public static blacklist getMinimumSignatureSchemeVersionForTargetSdk(I)I
    .locals 2
    .param p0, "targetSdkVersion"    # I

    .line 508
    const/16 v0, 0x1e

    if-lt p0, v0, :cond_0

    const/4 v1, 0x2

    return v1

    :cond_0
    const/4 v1, 0x1

    return v1
.end method

.method public static blacklist helperKeepIntact()I
    .locals 1

    const/4 v0, 0x7

    return v0
.end method
""",
        "smali/android/util/jar/StrictJarVerifier.smali": """\
.class Landroid/util/jar/StrictJarVerifier;
.super Ljava/lang/Object;

.method private static blacklist verifyMessageDigest([B[B)Z
    .locals 2
    .param p0, "expected"    # [B
    .param p1, "actual"    # [B

    invoke-static {p0, p1}, Ljava/security/MessageDigest;->isEqual([B[B)Z

    move-result v0

    return v0
.end method
""",
        "smali_classes2/com/oplus/util/OplusRefreshRateManager.smali": """\
.class public Lcom/oplus/util/OplusRefreshRateManager;
.super Ljava/lang/Object;

.method public whitelist isHighFrameRateAllowed(Ljava/lang/String;)Z
    .locals 1
    .param p1, "pkg"    # Ljava/lang/String;

    const/4 v0, 0x0

    return v0
.end method
""",
        "smali/com/android/server/pm/PackageManagerServiceUtils.smali": """\
.class public Lcom/android/server/pm/PackageManagerServiceUtils;
.super Ljava/lang/Object;

.method public static whitelist checkDowngrade(Lcom/android/server/pm/parsing/pkg/AndroidPackage;Landroid/content/pm/PackageInfoLite;)V
    .locals 4
    .param p0, "before"    # Lcom/android/server/pm/parsing/pkg/AndroidPackage;
    .param p1, "after"    # Landroid/content/pm/PackageInfoLite;
    .annotation system Ldalvik/annotation/Throws;
        value = {
            Lcom/android/server/pm/PackageManagerException;
        }
    .end annotation

    new-instance v0, Lcom/android/server/pm/PackageManagerException;

    invoke-direct {v0}, Lcom/android/server/pm/PackageManagerException;-><init>()V

    throw v0
.end method

.method public static whitelist compareSignatures([Landroid/content/pm/Signature;[Landroid/content/pm/Signature;)I
    .locals 3
    .param p0, "s1"    # [Landroid/content/pm/Signature;
    .param p1, "s2"    # [Landroid/content/pm/Signature;

    const/4 v0, -0x3

    return v0
.end method
""",
        "smali_classes2/com/oplus/statistics/OplusTrack.smali": """\
.class public Lcom/oplus/statistics/OplusTrack;
.super Ljava/lang/Object;

.method public static whitelist onCommon(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Ljava/util/Map;)V
    .locals 3

    invoke-static {}, Lcom/oplus/statistics/OplusTrack;->uploadNow()V

    return-void
.end method

.method public abstract scheduleAbstractTask()V
.end method

.method public static getTrackVersion()I
    .locals 1

    const/4 v0, 0x5

    return v0
.end method
""",
        "smali_classes2/com/oplus/critical/CriticalLogUploader.smali": """\
.class public Lcom/oplus/critical/CriticalLogUploader;
.super Ljava/lang/Object;

.method public scheduleUploadJob(J)V
    .locals 2
    .param p1, "delayMs"    # J

    return-void
.end method
""",
        "smali/com/android/server/locksettings/LockSettingsService.smali": """\
.class public Lcom/android/server/locksettings/LockSettingsService;
.super Ljava/lang/Object;

.method private blacklist isWeaverAvailable()Z
    .locals 1

    const/4 v0, 0x1

    return v0
.end method

.method private blacklist initWeaverService()V
    .locals 2

    return-void
.end method
""",
        "smali/com/android/server/locksettings/SyntheticPasswordManager.smali": """\
.class public Lcom/android/server/locksettings/SyntheticPasswordManager;
.super Ljava/lang/Object;

.method private declared-synchronized blacklist getWeaverService()Landroid/hardware/weaver/V1_0/IWeaver;
    .locals 2

    const/4 v0, 0x0

    return-object v0
.end method
""",
        "smali/com/android/server/locksettings/SyntheticPasswordCrypto.smali": """\
.class public Lcom/android/server/locksettings/SyntheticPasswordCrypto;
.super Ljava/lang/Object;

.method public static blacklist createBlob(Ljava/lang/String;[B[BJ)[B
    .locals 4

    new-instance v0, Landroid/security/keystore/KeyProtection$Builder;

    const/4 v1, 0x3

    invoke-direct {v0, v1}, Landroid/security/keystore/KeyProtection$Builder;-><init>(I)V

    const/4 v2, 0x1

    invoke-virtual {v0, v2}, Landroid/security/keystore/KeyProtection$Builder;->setRollbackResistance(Z)Landroid/security/keystore/KeyProtection$Builder;

    move-result-object v3

    const/4 v0, 0x0

    return-object v0
.end method
""",
        "smali/com/android/systemui/statusbar/BlurUtils.smali": """\
.class public Lcom/android/systemui/statusbar/BlurUtils;
.super Ljava/lang/Object;

.method public supportsBlursOnWindows()Z
    .locals 2

    const/4 v0, 0x1

    return v0
.end method
""",
        "smali_classes2/com/oplusos/systemui/util/OplusBlurUtils.smali": """\
.class public Lcom/oplusos/systemui/util/OplusBlurUtils;
.super Ljava/lang/Object;

.method public static supportGaussBlur()Z
    .locals 1

    const/4 v0, 0x1

    return v0
.end method
""",
    }

    paths: Dict[str, Path] = {}
    for rel, body in fixtures.items():
        dest = root / rel
        write_text_lf(dest, body)
        paths[rel] = dest
    return paths


def run_self_test() -> bool:
    """
    Executes offline unit tests across all Smali rules, idempotency markers,
    annotation preservation, abstract-method safety, LF discipline, and
    `ZIP_STORED` 4-byte aligned archive repacking.
    """
    all_rules = get_all_rules()
    expected_rule_names = {r.name for r in all_rules}

    with tempfile.TemporaryDirectory(prefix="frost_smali_selftest_") as tmp:
        tmp_root = Path(tmp)
        smali_tree = tmp_root / "tree"
        paths = _build_self_test_fixtures(smali_tree)

        first = apply_rules_to_smali_tree(smali_tree, all_rules)
        missing_rules = expected_rule_names - set(first.matched_rules)
        if missing_rules:
            raise AssertionError(f"Self-test missed Smali rules: {sorted(missing_rules)}")

        if first.patched_files != len(paths):
            raise AssertionError(
                f"Expected {len(paths)} patched files, got {first.patched_files}"
            )

        apk_sig = paths["smali/android/util/apk/ApkSignatureVerifier.smali"].read_text(
            encoding="utf-8"
        )
        assert f"{IDEMPOTENCY_MARKER}: disable_apk_sig_v2_minimum" in apk_sig
        assert "const/4 v0, 0x1\n\n    return v0" in apk_sig
        assert "const/4 v0, 0x7" in apk_sig, "Unrelated method must stay untouched"

        jar_ver = paths["smali/android/util/jar/StrictJarVerifier.smali"].read_text(
            encoding="utf-8"
        )
        assert f"{IDEMPOTENCY_MARKER}: strict_jar_verifier_bypass" in jar_ver
        assert "const/4 v0, 0x1\n\n    return v0" in jar_ver

        pms_utils = paths[
            "smali/com/android/server/pm/PackageManagerServiceUtils.smali"
        ].read_text(encoding="utf-8")
        assert "Ldalvik/annotation/Throws;" in pms_utils, "@Throws must be preserved"
        assert "const/4 v0, 0x0\n\n    return v0" in pms_utils

        oplus_track = paths[
            "smali_classes2/com/oplus/statistics/OplusTrack.smali"
        ].read_text(encoding="utf-8")
        assert ".method public abstract scheduleAbstractTask()V\n.end method" in oplus_track
        assert "const/4 v0, 0x5" in oplus_track

        sp_crypto = paths[
            "smali/com/android/server/locksettings/SyntheticPasswordCrypto.smali"
        ].read_text(encoding="utf-8")
        assert "move-object/from16 v3, v0" in sp_crypto
        assert "setRollbackResistance" not in sp_crypto

        blur = paths["smali/com/android/systemui/statusbar/BlurUtils.smali"].read_text(
            encoding="utf-8"
        )
        assert f"{IDEMPOTENCY_MARKER}: force_disable_expensive_qs_blur" in blur
        assert "const/4 v0, 0x0\n\n    return v0" in blur

        # Verify strict LF (`\n`) endings and snapshot SHA-256 before pass #2
        digests_after_pass1: Dict[str, str] = {}
        for rel, p in paths.items():
            raw = p.read_bytes()
            if b"\r" in raw:
                raise AssertionError(f"CRLF detected in patched Smali file: {rel}")
            digests_after_pass1[rel] = sha256_file(p)

        # Pass #2: Idempotency check
        second = apply_rules_to_smali_tree(smali_tree, all_rules)
        if second.patched_methods != 0 or second.patched_files != 0:
            raise AssertionError(
                f"Idempotency violation on second pass: {second.to_dict()}"
            )
        if second.already_patched == 0:
            raise AssertionError("Expected already_patched > 0 on second pass")

        for rel, p in paths.items():
            if sha256_file(p) != digests_after_pass1[rel]:
                raise AssertionError(f"File mutated on idempotent pass #2: {rel}")

        # Verify ZIP_STORED + 4-byte alignment repacker on synthetic SystemUI.apk
        src_apk = tmp_root / "OplusSystemUI_orig.apk"
        out_apk = tmp_root / "OplusSystemUI_patched.apk"
        new_dex = tmp_root / "classes.dex"
        new_dex.write_bytes(b"dex\n039\x00" + (b"\xaa" * 128))

        with zipfile.ZipFile(src_apk, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("AndroidManifest.xml", b"<manifest/>")
            zf.writestr("resources.arsc", b"ARSC" + (b"\x01" * 64))
            zf.writestr("classes.dex", b"dex\n035\x00" + (b"\x00" * 120))
            zf.writestr("lib/arm64-v8a/liboplusblur.so", b"\x7fELF" + (b"\x02" * 60))

        repack_archive_with_updated_dex(
            source_archive=src_apk,
            updated_dex_map={"classes.dex": new_dex},
            dest_archive=out_apk,
            zipalign_bin=None,
        )

        with zipfile.ZipFile(out_apk, "r") as zf, open(out_apk, "rb") as raw_fh:
            for must_store in (
                "resources.arsc",
                "classes.dex",
                "lib/arm64-v8a/liboplusblur.so",
            ):
                zi = zf.getinfo(must_store)
                assert zi.compress_type == zipfile.ZIP_STORED, (
                    f"{must_store} must be ZIP_STORED"
                )
                raw_fh.seek(zi.header_offset + 26)
                fn_len, extra_len = struct.unpack("<HH", raw_fh.read(4))
                data_offset = zi.header_offset + 30 + fn_len + extra_len
                req_align = 4096 if must_store.endswith(".so") else 4
                assert data_offset % req_align == 0, (
                    f"{must_store} unaligned offset {data_offset} (expected %{req_align}==0)"
                )
            assert zf.read("classes.dex") == new_dex.read_bytes()

    log_info(
        f"Self-test PASSED: {len(all_rules)} rules verified ({first.patched_methods} "
        "method/instruction transforms, 100% idempotent, ZIP_STORED 4B/4KB aligned)."
    )
    return True


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "FROST OXYGEN/REALME FORGE — Automated Dalvik/Smali Bytecode Patcher "
            "(framework.jar, services.jar, OplusSystemUI.apk)"
        )
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        help="Path to extracted System-as-Root staging tree (e.g. work/staging_system)",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        help="Scratch directory for baksmali/smali work and smali_patch_report.json",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional explicit path for smali_patch_report.json",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Disassemble and evaluate rules without modifying files in --staging-dir",
    )
    parser.add_argument(
        "--run-self-test",
        action="store_true",
        help="Run built-in cross-platform Smali rule & ZIP_STORED alignment self-tests",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.run_self_test:
        run_self_test()
        return 0

    if not args.staging_dir or not args.work_dir:
        parser.error("--staging-dir and --work-dir are required unless --run-self-test is set.")

    patch_staging_rootfs(
        staging_dir=args.staging_dir,
        work_dir=args.work_dir,
        dry_run=args.dry_run,
        report_out=args.report,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
