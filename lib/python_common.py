#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Shared Python Infrastructure Library
Provides deterministic LF writing, frost.env parsing, fs_config & file_contexts
tracking for Android rootfs repacking, build.prop patching, and SHA-256 helpers.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent


def log_info(msg: str) -> None:
    print(f"[FROST-PY] {msg}", flush=True)


def log_warn(msg: str) -> None:
    print(f"[FROST-WARN] {msg}", flush=True)


def write_text_lf(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(normalized)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def load_frost_env(env_path: Optional[Path] = None) -> Dict[str, str]:
    target = env_path or (FORGE_ROOT / "configs" / "frost.env")
    env: Dict[str, str] = {}
    var_pattern = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-([^}]*))?\}")

    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]

        def _expand(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default_val = match.group(2) or ""
            return os.environ.get(var_name, env.get(var_name, default_val))

        env[key] = var_pattern.sub(_expand, val)
    return env


def load_partition_spec() -> dict:
    spec_path = FORGE_ROOT / "configs" / "partitions_frost.json"
    return json.loads(spec_path.read_text(encoding="utf-8"))


def parse_prop_lines(lines: Iterable[str]) -> Dict[str, str]:
    props: Dict[str, str] = {}
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        props[k.strip()] = v.strip()
    return props


def apply_prop_overrides(
    prop_file: Path,
    overrides: Dict[str, str],
    delete_keys: Iterable[str] = (),
    banner: str = "FROST-FORGE OVERRIDES",
) -> int:
    """
    Idempotently updates an Android build.prop / prop.default file in-place:
    - Removes keys in delete_keys
    - Updates existing keys or appends missing keys under banner
    Returns total number of changed/added/deleted keys.
    """
    delete_set = set(delete_keys)
    existing_lines: List[str] = []
    if prop_file.exists():
        existing_lines = prop_file.read_text(encoding="utf-8", errors="replace").splitlines()

    seen_keys: set[str] = set()
    new_lines: List[str] = []
    changes = 0

    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k, old_v = stripped.split("=", 1)
            k = k.strip()
            if k in delete_set:
                changes += 1
                continue
            if k in overrides:
                seen_keys.add(k)
                new_v = overrides[k]
                if old_v.strip() != new_v:
                    changes += 1
                new_lines.append(f"{k}={new_v}")
                continue
        new_lines.append(line)

    missing = [(k, v) for k, v in overrides.items() if k not in seen_keys]
    if missing:
        if new_lines and new_lines[-1].strip() != "":
            new_lines.append("")
        new_lines.append(f"# --- BEGIN {banner} ---")
        for k, v in missing:
            new_lines.append(f"{k}={v}")
            changes += 1
        new_lines.append(f"# --- END {banner} ---")

    write_text_lf(prop_file, "\n".join(new_lines) + "\n")
    return changes


@dataclass
class FsEntry:
    rel_path: str
    uid: int = 0
    gid: int = 0
    mode: int = 0o644
    selinux_context: str = "u:object_r:system_file:s0"
    capabilities: int = 0
    symlink_target: Optional[str] = None


@dataclass
class FsMetadataRegistry:
    """
    Tracks exact fs_config (uid, gid, mode, capabilities, symlink) and SELinux
    file_contexts entries across extracted & injected files so e2fsdroid / mkfs.erofs
    builds bootable Android images without losing SELinux labels.
    """
    entries: Dict[str, FsEntry] = field(default_factory=dict)

    def register(
        self,
        rel_path: str,
        uid: int = 0,
        gid: int = 0,
        mode: int = 0o644,
        selinux_context: str = "u:object_r:system_file:s0",
        capabilities: int = 0,
        symlink_target: Optional[str] = None,
    ) -> None:
        clean = rel_path.strip("/")
        self.entries[clean] = FsEntry(
            rel_path=clean,
            uid=uid,
            gid=gid,
            mode=mode,
            selinux_context=selinux_context,
            capabilities=capabilities,
            symlink_target=symlink_target,
        )

    def register_executable(
        self,
        rel_path: str,
        selinux_context: str = "u:object_r:system_file:s0",
        gid: int = 2000,
    ) -> None:
        self.register(rel_path, uid=0, gid=gid, mode=0o755, selinux_context=selinux_context)

    def save_json(self, meta_dir: Path, name: str = "injected_fs_meta.json") -> Path:
        meta_dir.mkdir(parents=True, exist_ok=True)
        out = meta_dir / name
        existing: Dict[str, dict] = {}
        if out.exists():
            existing = json.loads(out.read_text(encoding="utf-8"))
        for k, v in self.entries.items():
            existing[k] = {
                "uid": v.uid,
                "gid": v.gid,
                "mode": oct(v.mode),
                "selinux_context": v.selinux_context,
                "capabilities": hex(v.capabilities),
                "symlink_target": v.symlink_target,
            }
        write_text_lf(out, json.dumps(existing, indent=2, sort_keys=True) + "\n")
        return out

    def export_fs_config_and_contexts(
        self, fs_config_out: Path, file_contexts_out: Path, mount_prefix: str = ""
    ) -> Tuple[int, int]:
        fs_lines: List[str] = []
        fc_lines: List[str] = []
        prefix = mount_prefix.strip("/")

        for clean in sorted(self.entries.keys()):
            e = self.entries[clean]
            fs_path = f"{prefix}/{clean}".strip("/") if prefix else clean
            cap_str = f" capabilities=0x{e.capabilities:x}" if e.capabilities else ""
            link_str = f" {e.symlink_target}" if e.symlink_target else ""
            fs_lines.append(f"{fs_path} {e.uid} {e.gid} {e.mode:04o}{cap_str}{link_str}")

            escaped = re.escape("/" + fs_path) if fs_path else "/"
            fc_lines.append(f"{escaped} {e.selinux_context}")

        write_text_lf(fs_config_out, "\n".join(fs_lines) + ("\n" if fs_lines else ""))
        write_text_lf(file_contexts_out, "\n".join(fc_lines) + ("\n" if fc_lines else ""))
        return len(fs_lines), len(fc_lines)


def run_checked(cmd: List[str], cwd: Optional[Path] = None, env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    log_info("$ " + " ".join(shlex.quote(c) for c in cmd))
    return subprocess.run(cmd, cwd=cwd, env=merged_env, check=True, text=True)
