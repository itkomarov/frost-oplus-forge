#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Interactive Russian VDS Terminal Control Panel (frost_tui.py)
Designed to run over SSH on a rented Ubuntu 22.04/24.04 Linux VDS (or locally).
Pure Python 3.10+ standard library — zero external pip dependencies required.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import html
import http.server
import json
import os
import platform
import re
import secrets
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.python_common import (  # noqa: E402
    FORGE_ROOT,
    load_frost_env,
    sha256_file,
    write_text_lf,
)

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")

REQUIRED_ROM_DISK_GB = 50.0
REQUIRED_KERNEL_DISK_GB = 15.0

PROFILES: Dict[str, str] = {
    "realmeui3_max": "RealmeUI 3.0 — Максимальный кастом (все фишки Oplus, темы, GT-режим)",
    "coloros12_full": "ColorOS 12.1 — Полный флагманский пакет функций Oplus",
    "oxygenos12_clean": "OxygenOS 12.1 — Чистый и лёгкий профиль (агрессивный деблоат под 4 ГБ ОЗУ)",
}


def _configure_terminal() -> bool:
    """Enables UTF-8 output and VT100 ANSI colors on Linux SSH & Windows terminals."""
    for sname in ("stdout", "stderr"):
        stream = getattr(sys, sname, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    if os.environ.get("NO_COLOR"):
        return False

    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                return True
        except Exception:
            pass
        return bool(os.environ.get("WT_SESSION") or os.environ.get("TERM"))

    return sys.stdout.isatty() or os.environ.get("TERM", "") not in ("", "dumb")


class Palette:
    def __init__(self, enabled: bool) -> None:
        self.reset = "\033[0m" if enabled else ""
        self.bold = "\033[1m" if enabled else ""
        self.dim = "\033[2m" if enabled else ""
        self.cyan = "\033[1;36m" if enabled else ""
        self.blue = "\033[1;34m" if enabled else ""
        self.green = "\033[1;32m" if enabled else ""
        self.yellow = "\033[1;33m" if enabled else ""
        self.red = "\033[1;31m" if enabled else ""
        self.magenta = "\033[1;35m" if enabled else ""
        self.white = "\033[1;37m" if enabled else ""


# ==============================================================================
# Unicode-Aware ANSI Box Drawing Engine
# ==============================================================================


def visible_width(text: str) -> int:
    clean = ANSI_ESCAPE_RE.sub("", text)
    width = 0
    for ch in clean:
        if unicodedata.combining(ch):
            continue
        eaw = unicodedata.east_asian_width(ch)
        width += 2 if eaw in ("W", "F") else 1
    return width


def truncate_visible(text: str, max_width: int) -> str:
    if visible_width(text) <= max_width:
        return text
    clean = ANSI_ESCAPE_RE.sub("", text)
    out: List[str] = []
    cur = 0
    limit = max(0, max_width - 1)
    for ch in clean:
        w = 0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
        if cur + w > limit:
            break
        out.append(ch)
        cur += w
    return "".join(out) + "…"


def box_line(content: str, inner_width: int, pal: Palette) -> str:
    vis = visible_width(content)
    if vis > inner_width:
        content = truncate_visible(content, inner_width)
        vis = visible_width(content)
    pad = " " * max(0, inner_width - vis)
    return f"{pal.cyan}║{pal.reset} {content}{pad} {pal.cyan}║{pal.reset}"


def box_top(inner_width: int, pal: Palette) -> str:
    return f"{pal.cyan}╔{'═' * (inner_width + 2)}╗{pal.reset}"


def box_sep(inner_width: int, pal: Palette) -> str:
    return f"{pal.cyan}╠{'═' * (inner_width + 2)}╣{pal.reset}"


def box_thin_sep(inner_width: int, pal: Palette) -> str:
    return f"{pal.cyan}╟{'─' * (inner_width + 2)}╢{pal.reset}"


def box_bottom(inner_width: int, pal: Palette) -> str:
    return f"{pal.cyan}╚{'═' * (inner_width + 2)}╝{pal.reset}"


# ==============================================================================
# Host System Telemetry & Artifact Scanner
# ==============================================================================


@dataclass
class HostStats:
    os_pretty: str
    is_linux: bool
    arch: str
    cpu_cores: int
    cpu_model: str
    ram_free_gb: float
    ram_total_gb: float
    disk_free_gb: float
    disk_total_gb: float


@dataclass
class ArtifactStatus:
    label: str
    rel_hint: str
    present: bool
    size_bytes: int = 0
    mtime_str: str = ""
    resolved_name: str = ""


@dataclass
class TuiSessionConfig:
    profile: str = "realmeui3_max"
    donor: str = ""
    stock: str = ""
    jobs: int = 4
    skip_kernel: bool = False
    skip_smali: bool = False

    @classmethod
    def load(cls, session_file: Path, default_profile: str) -> "TuiSessionConfig":
        default_jobs = os.cpu_count() or 4
        cfg = cls(profile=default_profile, jobs=default_jobs)
        if session_file.is_file():
            try:
                data = json.loads(session_file.read_text(encoding="utf-8"))
                if data.get("profile") in PROFILES:
                    cfg.profile = str(data["profile"])
                cfg.donor = str(data.get("donor", ""))
                cfg.stock = str(data.get("stock", ""))
                if int(data.get("jobs", default_jobs)) > 0:
                    cfg.jobs = int(data["jobs"])
                cfg.skip_kernel = bool(data.get("skip_kernel", False))
                cfg.skip_smali = bool(data.get("skip_smali", False))
            except Exception:
                pass
        return cfg

    def save(self, session_file: Path) -> None:
        write_text_lf(session_file, json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n")


def _detect_os_pretty() -> Tuple[str, bool]:
    sys_name = platform.system()
    is_linux = sys_name == "Linux"
    if is_linux:
        os_rel = Path("/etc/os-release")
        if os_rel.is_file():
            for line in os_rel.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("PRETTY_NAME="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    return f"{val} (ядро {platform.release()})", True
        return f"Linux {platform.release()}", True
    if sys_name == "Windows":
        return f"Windows {platform.release()} ({platform.version()})", False
    return f"{sys_name} {platform.release()}", False


def _detect_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        try:
            for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ":" in line and line.lower().startswith(("model name", "hardware", "processor")):
                    val = line.split(":", 1)[1].strip()
                    if val and not val.isdigit():
                        return val
        except OSError:
            pass
    proc = platform.processor().strip()
    return proc or platform.machine()


def _detect_ram_gb() -> Tuple[float, float]:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            vals: Dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    vals[parts[0].rstrip(":")] = int(parts[1]) * 1024
            total = vals.get("MemTotal", 0)
            avail = vals.get("MemAvailable", vals.get("MemFree", 0) + vals.get("Cached", 0))
            if total > 0:
                return avail / (1024**3), total / (1024**3)
        except OSError:
            pass

    if os.name == "nt":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return stat.ullAvailPhys / (1024**3), stat.ullTotalPhys / (1024**3)
        except Exception:
            pass

    return 0.0, 0.0


def collect_host_stats(workspace: Path) -> HostStats:
    os_pretty, is_linux = _detect_os_pretty()
    cores = os.cpu_count() or 1
    cpu_model = _detect_cpu_model()
    ram_free, ram_total = _detect_ram_gb()
    target_dir = workspace if workspace.exists() else Path.cwd()
    usage = shutil.disk_usage(target_dir)
    # Use GiB (1024^3) so VDS storage matches df -h expectations
    disk_free = usage.free / (1024**3)
    disk_total = usage.total / (1024**3)
    return HostStats(
        os_pretty=os_pretty,
        is_linux=is_linux,
        arch=platform.machine(),
        cpu_cores=cores,
        cpu_model=cpu_model,
        ram_free_gb=ram_free,
        ram_total_gb=ram_total,
        disk_free_gb=disk_free,
        disk_total_gb=disk_total,
    )


def _dir_payload_size(path: Path) -> Tuple[int, float]:
    total = 0
    latest_mtime = 0.0
    for dp, _dn, fnames in os.walk(path):
        for fn in fnames:
            fp = Path(dp) / fn
            try:
                st = fp.lstat()
                total += st.st_size
                if st.st_mtime > latest_mtime:
                    latest_mtime = st.st_mtime
            except OSError:
                continue
    return total, latest_mtime


def _fmt_mtime(ts: float) -> str:
    if ts <= 0:
        return ""
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _fmt_size_short(num_bytes: int) -> str:
    if num_bytes >= 1024**3:
        return f"{num_bytes / (1024**3):.2f} GiB"
    if num_bytes >= 1024**2:
        return f"{num_bytes / (1024**2):.1f} MiB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KiB"
    return f"{num_bytes} B"


def collect_artifact_statuses(out_dir: Path, dist_dir: Path) -> List[ArtifactStatus]:
    statuses: List[ArtifactStatus] = []

    # 1. Image.gz
    img_gz = out_dir / "kernel" / "Image.gz"
    if img_gz.is_file():
        st = img_gz.stat()
        statuses.append(
            ArtifactStatus("Image.gz", "out/kernel/Image.gz", True, st.st_size, _fmt_mtime(st.st_mtime), img_gz.name)
        )
    else:
        statuses.append(ArtifactStatus("Image.gz", "out/kernel/Image.gz", False))

    # 2. AnyKernel3
    ak3_candidates = sorted((out_dir / "kernel").glob("AnyKernel3*.zip")) if (out_dir / "kernel").is_dir() else []
    if ak3_candidates:
        ak3 = ak3_candidates[-1]
        st = ak3.stat()
        statuses.append(
            ArtifactStatus("AnyKernel3", f"out/kernel/{ak3.name}", True, st.st_size, _fmt_mtime(st.st_mtime), ak3.name)
        )
    else:
        statuses.append(ArtifactStatus("AnyKernel3", "out/kernel/AnyKernel3-frost-ksu.zip", False))

    # 3. hal_pack
    hal_dir = out_dir / "hal_pack"
    if hal_dir.is_dir() and any(hal_dir.iterdir()):
        sz, mtime = _dir_payload_size(hal_dir)
        statuses.append(
            ArtifactStatus("hal_pack", "out/hal_pack/", sz > 0, sz, _fmt_mtime(mtime), "hal_pack")
        )
    else:
        statuses.append(ArtifactStatus("hal_pack", "out/hal_pack/", False))

    # 4. system.img
    for label, fname in (("system.img", "system.img"), ("boot.img", "boot.img"), ("vbmeta.img", "vbmeta.img")):
        fpath = out_dir / fname
        if fpath.is_file():
            st = fpath.stat()
            statuses.append(
                ArtifactStatus(label, f"out/{fname}", True, st.st_size, _fmt_mtime(st.st_mtime), fname)
            )
        else:
            statuses.append(ArtifactStatus(label, f"out/{fname}", False))

    # 7. dist/*.zip
    zips = sorted(dist_dir.glob("*.zip"), key=lambda p: p.stat().st_mtime) if dist_dir.is_dir() else []
    if zips:
        latest = zips[-1]
        st = latest.stat()
        statuses.append(
            ArtifactStatus("dist/*.zip", f"dist/{latest.name}", True, st.st_size, _fmt_mtime(st.st_mtime), latest.name)
        )
    else:
        statuses.append(ArtifactStatus("dist/*.zip", "dist/*.zip", False))

    return statuses


# ==============================================================================
# Dashboard Renderer
# ==============================================================================


def render_dashboard(
    env: Dict[str, str],
    host: HostStats,
    artifacts: List[ArtifactStatus],
    session: TuiSessionConfig,
    pal: Palette,
) -> str:
    term_cols = shutil.get_terminal_size((100, 32)).columns
    inner_w = max(84, min(106, term_cols - 4))
    lines: List[str] = []

    lines.append(box_top(inner_w, pal))
    title = (
        f"{pal.bold}{pal.white}FROST OXYGEN/REALME FORGE{pal.reset} — "
        f"{pal.cyan}Панель управления сборкой VDS (POCO C40 / frost){pal.reset}"
    )
    subtitle = (
        f"Целевое устройство: {pal.bold}{env.get('DEVICE_MODEL', 'POCO C40')} ({env.get('DEVICE_CODENAME', 'frost')}){pal.reset} | "
        f"JLQ JR510 | Ядро {env.get('KERNEL_VERSION', '5.4.242')} KSU-Next + SUSFS | VNDK {env.get('TARGET_VNDK_VERSION', '30')}"
    )
    lines.append(box_line(title, inner_w, pal))
    lines.append(box_line(subtitle, inner_w, pal))
    lines.append(box_sep(inner_w, pal))

    # Section 1: System Telemetry
    os_badge = (
        f"{pal.green}[Linux VDS OK]{pal.reset}"
        if host.is_linux
        else f"{pal.yellow}[Локальный ПК — для полной сборки нужен Linux VDS]{pal.reset}"
    )
    lines.append(box_line(f"{pal.bold}СИСТЕМНЫЕ РЕСУРСЫ СЕРВЕРА:{pal.reset}", inner_w, pal))
    lines.append(box_line(f"  ОС / Архитектура : {host.os_pretty} [{host.arch}] {os_badge}", inner_w, pal))
    lines.append(
        box_line(
            f"  Процессор (CPU)  : {pal.bold}{host.cpu_cores} потоков{pal.reset} ({host.cpu_model}) | Сборка: -j{session.jobs}",
            inner_w,
            pal,
        )
    )
    ram_str = (
        f"{host.ram_free_gb:.1f} GiB свободно из {host.ram_total_gb:.1f} GiB"
        if host.ram_total_gb > 0
        else "Н/Д"
    )
    ram_badge = (
        f"{pal.green}[OK]{pal.reset}"
        if host.ram_total_gb >= 3.5
        else f"{pal.yellow}[Рекомендуется >= 4 ГБ ОЗУ + swap]{pal.reset}"
    )
    lines.append(box_line(f"  Оперативная пам. : {ram_str} {ram_badge}", inner_w, pal))

    rom_disk_ok = host.disk_free_gb >= REQUIRED_ROM_DISK_GB
    kern_disk_ok = host.disk_free_gb >= REQUIRED_KERNEL_DISK_GB
    rom_badge = (
        f"{pal.green}[ROM >=50 ГБ: OK]{pal.reset}"
        if rom_disk_ok
        else f"{pal.red}[ROM: нужно ~50 ГБ!]{pal.reset}"
    )
    kern_badge = (
        f"{pal.green}[Ядро >=15 ГБ: OK]{pal.reset}"
        if kern_disk_ok
        else f"{pal.red}[Ядро: нужно ~15 ГБ!]{pal.reset}"
    )
    lines.append(
        box_line(
            f"  Свободно на диске: {pal.bold}{host.disk_free_gb:.1f} GiB{pal.reset} из {host.disk_total_gb:.1f} GiB  {rom_badge} {kern_badge}",
            inner_w,
            pal,
        )
    )
    lines.append(box_thin_sep(inner_w, pal))

    # Section 2: Current Build Config
    prof_desc = PROFILES.get(session.profile, session.profile)
    donor_disp = session.donor if session.donor else "<не задан — положите в downloads/ или укажите в п.3>"
    stock_disp = session.stock if session.stock else f"<авто / сток {env.get('STOCK_VENDOR_BASE', 'V13.0.17.0.RGFRUXM')}>"
    lines.append(box_line(f"{pal.bold}ТЕКУЩИЕ ПАРАМЕТРЫ СЕССИИ:{pal.reset}", inner_w, pal))
    lines.append(box_line(f"  Профиль сборки   : {pal.magenta}{session.profile}{pal.reset} ({prof_desc})", inner_w, pal))
    lines.append(box_line(f"  Донор (--donor)  : {donor_disp}", inner_w, pal))
    lines.append(box_line(f"  Сток  (--stock)  : {stock_disp}", inner_w, pal))
    lines.append(box_thin_sep(inner_w, pal))

    # Section 3: Build Artifacts Status
    lines.append(box_line(f"{pal.bold}СТАТУС АРТЕФАКТОВ СБОРКИ:{pal.reset}", inner_w, pal))
    for art in artifacts:
        if art.present:
            badge = f"{pal.green}[ГОТОВО]{pal.reset}"
            meta = f"{_fmt_size_short(art.size_bytes):>10} | {art.mtime_str} | {art.rel_hint}"
        else:
            badge = f"{pal.dim}[ нет  ]{pal.reset}"
            meta = f"{'—':>10} | ожидает сборки ({art.rel_hint})"
        lines.append(box_line(f"  {art.label:<12} {badge}  {meta}", inner_w, pal))

    lines.append(box_sep(inner_w, pal))

    # Section 4: Interactive Russian Menu
    lines.append(box_line(f"{pal.bold}МЕНЮ ДЕЙСТВИЙ (выберите номер 1–8 или 0 для выхода):{pal.reset}", inner_w, pal))
    menu_rows = [
        ("1", "Подготовить VDS", "./forge.sh setup-vds"),
        ("2", "Проверить донорскую прошивку перед сборкой", "tools/verify_donor.py"),
        ("3", "Выбрать профиль (realmeui3_max / coloros12_full / oxygenos12_clean) и задать --donor / --stock", ""),
        ("4", "Собрать ТОЛЬКО кастом-ядро frost-r-oss 5.4.242 + KernelSU-Next + SUSFS", "./forge.sh kernel"),
        ("5", "ПОЛНАЯ СБОРКА ПРОШИВКИ ПОД КЛЮЧ", "./forge.sh all"),
        ("6", "Прогнать автотесты репозитория", "./forge.sh verify"),
        ("7", "Поднять HTTP-сервер раздачи dist/ с одноразовым токеном в URL (скачать в браузере на ПК)", ""),
        ("8", "Скачать готовое ядро 5.4.242 из GitHub Releases (включает --skip-kernel)", "tools/download_prebuilt_kernel.py"),
        ("0", "Выход из панели управления", "q / exit"),
    ]
    for num, label, cmd_hint in menu_rows:
        num_col = f"{pal.cyan}[{num}]{pal.reset}"
        if num == "5":
            label_col = f"{pal.bold}{pal.green}{label}{pal.reset}"
        elif num == "7":
            label_col = f"{pal.bold}{pal.yellow}{label}{pal.reset}"
        else:
            label_col = label
        suffix = f" {pal.dim}({cmd_hint}){pal.reset}" if cmd_hint else ""
        lines.append(box_line(f"  {num_col} {label_col}{suffix}", inner_w, pal))

    lines.append(box_bottom(inner_w, pal))
    return "\n".join(lines)


# ==============================================================================
# One-Time Token HTTP Server for Downloading dist/ Archives Over Browser
# ==============================================================================


class OneTimeDistState:
    def __init__(self, dist_dir: Path, token: str, auto_shutdown: bool = True) -> None:
        self.dist_dir = dist_dir.resolve()
        self.token = token
        self.auto_shutdown = auto_shutdown
        self.lock = threading.Lock()
        self.consumed = False
        self.active_client_ip: Optional[str] = None
        self.downloaded_file: Optional[str] = None
        self.sha_cache: Dict[str, str] = {}

    def list_release_files(self) -> List[Path]:
        if not self.dist_dir.is_dir():
            return []
        files = [
            p
            for p in sorted(self.dist_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)
            if p.is_file() and not p.name.startswith(".")
        ]
        return files

    def get_cached_sha256(self, path: Path) -> str:
        key = f"{path.name}:{path.stat().st_size}:{int(path.stat().st_mtime)}"
        if key not in self.sha_cache:
            # Only pre-hash files <= 512 MiB synchronously on index view; larger files show on demand or via SHA256SUMS
            sums_file = self.dist_dir / "SHA256SUMS.txt"
            if sums_file.is_file():
                for line in sums_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2 and parts[1].lstrip("*") == path.name:
                        self.sha_cache[key] = parts[0]
                        break
            if key not in self.sha_cache:
                if path.stat().st_size <= 512 * 1024 * 1024:
                    self.sha_cache[key] = sha256_file(path)
                else:
                    self.sha_cache[key] = "см. SHA256SUMS.txt"
        return self.sha_cache[key]


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_dist_handler(state: OneTimeDistState):
    class OneTimeDistHandler(http.server.BaseHTTPRequestHandler):
        server_version = "FrostForgeVDS/1.0"

        def log_message(self, fmt: str, *args: object) -> None:
            ts = dt.datetime.now().strftime("%H:%M:%S")
            print(f"  [HTTP {ts}] {self.address_string()} -> {fmt % args}", flush=True)

        def _send_error_ru(self, code: int, title: str, detail: str) -> None:
            body = (
                "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
                f"<title>{code} {html.escape(title)}</title>"
                "<style>body{background:#0f172a;color:#e2e8f0;font-family:system-ui,sans-serif;padding:3rem;}"
                ".card{max-width:640px;margin:auto;background:#1e293b;padding:2rem;border-radius:12px;border:1px solid #334155;}"
                "h1{color:#f87171;margin-top:0;}</style></head><body>"
                f"<div class='card'><h1>{code} — {html.escape(title)}</h1><p>{html.escape(detail)}</p></div></body></html>"
            ).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _validate_request_path(self) -> Optional[str]:
            parsed = urllib.parse.urlsplit(self.path)
            raw_parts = [p for p in parsed.path.split("/") if p]
            if not raw_parts:
                self._send_error_ru(403, "Доступ запрещён", "Отсутствует одноразовый токен доступа в URL.")
                return None

            supplied_token = urllib.parse.unquote(raw_parts[0])
            if not secrets.compare_digest(supplied_token, state.token):
                self._send_error_ru(403, "Неверный токен", "Указан недействительный токен скачивания.")
                return None

            with state.lock:
                if state.consumed:
                    self._send_error_ru(
                        410,
                        "Одноразовая ссылка уже использована",
                        "Скачивание архива уже завершено, одноразовый токен автоматически аннулирован.",
                    )
                    return None

            rel_subpath = "/".join(urllib.parse.unquote(p) for p in raw_parts[1:])
            return rel_subpath

        def do_HEAD(self) -> None:
            self._handle_request(send_body=False)

        def do_GET(self) -> None:
            self._handle_request(send_body=True)

        def _handle_request(self, send_body: bool) -> None:
            rel_subpath = self._validate_request_path()
            if rel_subpath is None:
                return

            # Landing page: /<token>/
            if rel_subpath == "":
                files = state.list_release_files()
                rows_html: List[str] = []
                for f in files:
                    st = f.stat()
                    href = f"/{urllib.parse.quote(state.token)}/{urllib.parse.quote(f.name)}"
                    sha_txt = state.get_cached_sha256(f)
                    rows_html.append(
                        f"<tr><td><a class='dl' href='{href}'>⬇ {html.escape(f.name)}</a></td>"
                        f"<td>{_fmt_size_short(st.st_size)}</td>"
                        f"<td><code>{html.escape(sha_txt)}</code></td></tr>"
                    )
                table_html = (
                    "<table><thead><tr><th>Файл релиза</th><th>Размер</th><th>SHA-256</th></tr></thead>"
                    f"<tbody>{''.join(rows_html)}</tbody></table>"
                    if rows_html
                    else "<p>Каталог dist/ пока пуст.</p>"
                )
                page = (
                    "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
                    "<title>FROST FORGE — Скачивание прошивки POCO C40</title>"
                    "<style>"
                    "body{background:#0b1120;color:#e2e8f0;font-family:system-ui,-apple-system,sans-serif;padding:2rem;}"
                    ".wrap{max-width:920px;margin:auto;background:#111827;border:1px solid #1f2937;border-radius:14px;padding:2rem;}"
                    "h1{color:#38bdf8;margin-top:0;font-size:1.5rem;}"
                    ".note{background:#1e293b;border-left:4px solid #fbbf24;padding:0.8rem 1rem;border-radius:6px;margin-bottom:1.5rem;}"
                    "table{width:100%;border-collapse:collapse;}th,td{text-align:left;padding:0.75rem;border-bottom:1px solid #1f2937;}"
                    "a.dl{display:inline-block;background:#0284c7;color:#fff;text-decoration:none;padding:0.45rem 0.9rem;border-radius:6px;font-weight:600;}"
                    "a.dl:hover{background:#0369a1;}code{font-size:0.82rem;color:#94a3b8;word-break:break-all;}"
                    "</style></head><body><div class='wrap'>"
                    "<h1>FROST OXYGEN/REALME FORGE — Раздача готовой прошивки (POCO C40 / frost)</h1>"
                    "<div class='note'>Внимание: ссылка защищена <b>одноразовым токеном</b>. "
                    "После успешного скачивания архива токен автоматически аннулируется, а HTTP-сервер завершит работу.</div>"
                    f"{table_html}</div></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if send_body:
                    self.wfile.write(page)
                return

            # Strict path traversal check inside dist/
            candidate = (state.dist_dir / rel_subpath).resolve()
            try:
                candidate.relative_to(state.dist_dir)
            except ValueError:
                self._send_error_ru(403, "Недопустимый путь", "Попытка выхода за пределы каталога dist/ заблокирована.")
                return

            if not candidate.is_file():
                self._send_error_ru(404, "Файл не найден", f"Архив '{rel_subpath}' отсутствует в каталоге dist/.")
                return

            client_ip = self.client_address[0]
            with state.lock:
                if state.active_client_ip is None:
                    state.active_client_ip = client_ip
                elif state.active_client_ip != client_ip:
                    self._send_error_ru(
                        403,
                        "Токен уже привязан",
                        "Скачивание по этому одноразовому токену уже выполняется с другого IP-адреса.",
                    )
                    return

            file_size = candidate.stat().st_size
            start_byte = 0
            end_byte = file_size - 1 if file_size > 0 else 0
            is_partial = False

            range_hdr = self.headers.get("Range", "")
            if range_hdr.startswith("bytes=") and file_size > 0:
                m = re.match(r"^bytes=(\d*)-(\d*)$", range_hdr.strip())
                if m:
                    s_str, e_str = m.group(1), m.group(2)
                    if s_str:
                        start_byte = int(s_str)
                        end_byte = int(e_str) if e_str else (file_size - 1)
                    elif e_str:
                        suffix_len = int(e_str)
                        start_byte = max(0, file_size - suffix_len)
                        end_byte = file_size - 1
                    end_byte = min(end_byte, file_size - 1)
                    if 0 <= start_byte <= end_byte:
                        is_partial = True
                    else:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.end_headers()
                        return

            content_len = (end_byte - start_byte + 1) if file_size > 0 else 0
            self.send_response(206 if is_partial else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{candidate.name}"',
            )
            self.send_header("Accept-Ranges", "bytes")
            if is_partial:
                self.send_header("Content-Range", f"bytes {start_byte}-{end_byte}/{file_size}")
            self.send_header("Content-Length", str(content_len))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            if not send_body:
                return

            completed_final_byte = False
            try:
                with open(candidate, "rb") as fh:
                    fh.seek(start_byte)
                    remaining = content_len
                    if file_size == 0:
                        with state.lock:
                            state.consumed = True
                            state.downloaded_file = candidate.name
                        completed_final_byte = True
                    while remaining > 0:
                        chunk = fh.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        if len(chunk) >= remaining and end_byte == file_size - 1:
                            with state.lock:
                                state.consumed = True
                                state.downloaded_file = candidate.name
                            completed_final_byte = True
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                return

            if completed_final_byte:
                print(
                    f"\n  [OK] Файл '{candidate.name}' полностью передан клиенту ({client_ip})! Одноразовый токен закрыт.",
                    flush=True,
                )
                if state.auto_shutdown:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()

    return OneTimeDistHandler


def detect_external_ipv4() -> str:
    """Detects public/external IPv4 of the VDS (via ipify fallback -> UDP route interface IP)."""
    try:
        req = urllib.request.Request(
            "https://api.ipify.org",
            headers={"User-Agent": "FrostForge-TUI/1.0"},
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            ip = resp.read(64).decode("ascii", errors="ignore").strip()
            if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
                return ip
    except Exception:
        pass

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def serve_dist_one_time(dist_dir: Path, port: int, pal: Palette) -> int:
    dist_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    state = OneTimeDistState(dist_dir=dist_dir, token=token, auto_shutdown=True)
    files = state.list_release_files()

    if not files:
        print(
            f"\n{pal.yellow}[ВНИМАНИЕ]{pal.reset} В каталоге {dist_dir} пока нет готовых архивов прошивки (*.zip)."
        )
        print("  Сначала выполните пункт [5] ПОЛНАЯ СБОРКА ПРОШИВКИ ПОД КЛЮЧ (./forge.sh all).")
        return 1

    handler_cls = _make_dist_handler(state)
    server = ThreadedHTTPServer(("0.0.0.0", port), handler_cls)
    actual_port = server.server_address[1]
    ext_ip = detect_external_ipv4()

    primary_file = files[0]
    index_url = f"http://{ext_ip}:{actual_port}/{token}/"
    direct_url = f"http://{ext_ip}:{actual_port}/{token}/{urllib.parse.quote(primary_file.name)}"

    print(f"\n{pal.cyan}=============================================================================={pal.reset}")
    print(f"{pal.bold}{pal.green}  ОДНОРАЗОВЫЙ HTTP-СЕРВЕР РАЗДАЧИ ПРОШИВКИ ЗАПУЩЕН!{pal.reset}")
    print(f"{pal.cyan}=============================================================================={pal.reset}")
    print(f"  Каталог раздачи    : {dist_dir}")
    print(f"  Основной архив     : {primary_file.name} ({_fmt_size_short(primary_file.stat().st_size)})")
    print(f"  Порт прослушивания : 0.0.0.0:{actual_port} (TCP)")
    print(f"{pal.cyan}------------------------------------------------------------------------------{pal.reset}")
    print(f"  {pal.bold}1) Откройте страницу скачивания в браузере на вашем ПК:{pal.reset}")
    print(f"     {pal.yellow}{index_url}{pal.reset}\n")
    print(f"  {pal.bold}2) Или прямая ссылка на ZIP-архив (поддерживает докачку Range):{pal.reset}")
    print(f"     {pal.green}{direct_url}{pal.reset}\n")
    print(f"  {pal.bold}3) Или скачайте через PowerShell / терминал на ПК:{pal.reset}")
    print(f'     curl.exe -fLO "{direct_url}"')
    print(f"{pal.cyan}------------------------------------------------------------------------------{pal.reset}")
    print(
        f"  {pal.dim}Подсказка: если на VDS включён файрвол UFW, разрешите порт: sudo ufw allow {actual_port}/tcp{pal.reset}"
    )
    print("  Сервер автоматически выключится сразу после завершения скачивания (или нажмите Ctrl+C).")
    print(f"{pal.cyan}=============================================================================={pal.reset}\n")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(f"\n{pal.yellow}[СТОП]{pal.reset} HTTP-сервер остановлен пользователем.")
    finally:
        server.server_close()
    return 0


# ==============================================================================
# Menu Command Runners
# ==============================================================================


def _run_forge_command(subcmd: str, extra_args: List[str], pal: Palette) -> int:
    forge_sh = FORGE_ROOT / "forge.sh"
    if os.name == "nt" and subcmd == "verify":
        # Native cross-platform fallback on Windows when bash isn't needed
        cmd = [sys.executable, str(FORGE_ROOT / "tests" / "run_all_checks.py")]
    else:
        bash_bin = shutil.which("bash")
        if not bash_bin:
            print(
                f"{pal.red}[ОШИБКА]{pal.reset} Команда 'bash' не найдена. Запустите панель на арендованном Ubuntu Linux VDS!"
            )
            return 1
        cmd = [bash_bin, str(forge_sh), subcmd] + extra_args

    print(f"\n{pal.cyan}>>> Выполняется:{pal.reset} {' '.join(cmd)}\n", flush=True)
    start_t = time.monotonic()
    proc = subprocess.run(cmd, cwd=FORGE_ROOT)
    elapsed = time.monotonic() - start_t
    if proc.returncode == 0:
        print(f"\n{pal.green}[УСПЕХ]{pal.reset} Команда завершилась успешно за {elapsed:.1f} сек.")
    else:
        print(f"\n{pal.red}[СБОЙ]{pal.reset} Команда завершилась с кодом {proc.returncode} (через {elapsed:.1f} сек).")
    return proc.returncode


def _interactive_configure_session(session: TuiSessionConfig, session_file: Path, pal: Palette) -> None:
    print(f"\n{pal.bold}--- Выбор профиля прошивки для POCO C40 (frost) ---{pal.reset}")
    prof_keys = list(PROFILES.keys())
    for idx, key in enumerate(prof_keys, start=1):
        mark = " (текущий)" if key == session.profile else ""
        print(f"  [{idx}] {pal.magenta}{key}{pal.reset}{mark} — {PROFILES[key]}")

    raw_p = input(f"Выберите профиль [1-{len(prof_keys)}, Enter = оставить '{session.profile}']: ").strip()
    if raw_p in ("1", "2", "3"):
        session.profile = prof_keys[int(raw_p) - 1]
    elif raw_p in PROFILES:
        session.profile = raw_p

    raw_donor = input(
        f"Путь или прямая URL-ссылка на ДОНОР (--donor) [Enter = '{session.donor or 'без изменений'}', '-' = очистить]: "
    ).strip()
    if raw_donor == "-":
        session.donor = ""
    elif raw_donor:
        session.donor = raw_donor

    raw_stock = input(
        f"Путь или URL на СТОК POCO C40 (--stock) [Enter = '{session.stock or 'авто'}', '-' = очистить]: "
    ).strip()
    if raw_stock == "-":
        session.stock = ""
    elif raw_stock:
        session.stock = raw_stock

    raw_jobs = input(f"Потоки компиляции (-j) [Enter = {session.jobs}]: ").strip()
    if raw_jobs.isdigit() and int(raw_jobs) > 0:
        session.jobs = int(raw_jobs)

    session.save(session_file)
    print(f"{pal.green}[СОХРАНЕНО]{pal.reset} Настройки сессии записаны в {session_file}.")


def _interactive_verify_donor(session: TuiSessionConfig, pal: Palette) -> int:
    default_target = session.donor
    prompt = (
        f"Укажите путь к ZIP/IMG/папке донора [Enter = '{default_target}']: "
        if default_target
        else "Укажите путь к ZIP/IMG/папке донора для проверки: "
    )
    entered = input(prompt).strip() or default_target
    if not entered:
        print(f"{pal.yellow}[ОТМЕНА]{pal.reset} Путь к донорской прошивке не указан.")
        return 1
    cmd = [sys.executable, str(FORGE_ROOT / "tools" / "verify_donor.py"), entered]
    return subprocess.run(cmd, cwd=FORGE_ROOT).returncode


def _pause_return() -> None:
    try:
        input("\nНажмите Enter, чтобы вернуться в главное меню...")
    except EOFError:
        pass


def interactive_loop(session_file: Path, pal: Palette, http_port: int) -> int:
    env = load_frost_env()
    out_dir = FORGE_ROOT / env.get("FORGE_OUT_DIR", "out")
    dist_dir = FORGE_ROOT / env.get("FORGE_DIST_DIR", "dist")
    session = TuiSessionConfig.load(session_file, env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max"))

    while True:
        if sys.stdout.isatty():
            print("\033[2J\033[H", end="")
        host = collect_host_stats(FORGE_ROOT)
        artifacts = collect_artifact_statuses(out_dir, dist_dir)
        print(render_dashboard(env, host, artifacts, session, pal))

        try:
            choice = input(f"\n{pal.cyan}FROST-VDS>{pal.reset} Ваш выбор [1-8, 0=выход]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nВыход из панели управления.")
            return 0

        if choice in ("0", "q", "quit", "exit"):
            print("До встречи! Удачной прошивки POCO C40 (frost).")
            return 0
        elif choice == "1":
            _run_forge_command("setup-vds", [], pal)
            _pause_return()
        elif choice == "2":
            _interactive_verify_donor(session, pal)
            _pause_return()
        elif choice == "3":
            _interactive_configure_session(session, session_file, pal)
            _pause_return()
        elif choice == "4":
            _run_forge_command("kernel", ["--jobs", str(session.jobs)], pal)
            _pause_return()
        elif choice == "5":
            extra = ["--profile", session.profile, "--jobs", str(session.jobs)]
            if session.donor:
                extra += ["--donor", session.donor]
            if session.stock:
                extra += ["--stock", session.stock]
            if session.skip_kernel:
                extra.append("--skip-kernel")
            if session.skip_smali:
                extra.append("--skip-smali")
            _run_forge_command("all", extra, pal)
            _pause_return()
        elif choice == "6":
            _run_forge_command("verify", [], pal)
            _pause_return()
        elif choice == "7":
            raw_port = input(f"Порт HTTP-раздачи [Enter = {http_port}]: ").strip()
            chosen_port = int(raw_port) if raw_port.isdigit() and 1 <= int(raw_port) <= 65535 else http_port
            serve_dist_one_time(dist_dir, chosen_port, pal)
            _pause_return()
        elif choice == "8":
            rc = subprocess.call([sys.executable, str(FORGE_ROOT / "tools" / "download_prebuilt_kernel.py")], cwd=str(FORGE_ROOT))
            if rc == 0:
                session.skip_kernel = True
                session.save(session_file)
                print(f"{pal.green}[OK] Предсобранное ядро загружено; режим --skip-kernel включён для п.5!{pal.reset}")
            _pause_return()
        else:
            print(f"{pal.yellow}Неизвестный пункт '{choice}'. Введите цифру от 0 до 8.{pal.reset}")
            time.sleep(0.9)


# ==============================================================================
# CI Self-Test (--check) — Dashboard Alignment + One-Time HTTP Server Security
# ==============================================================================


def run_self_check(pal: Palette) -> int:
    env = load_frost_env()
    host = collect_host_stats(FORGE_ROOT)
    out_dir = FORGE_ROOT / env.get("FORGE_OUT_DIR", "out")
    dist_dir = FORGE_ROOT / env.get("FORGE_DIST_DIR", "dist")
    artifacts = collect_artifact_statuses(out_dir, dist_dir)

    with tempfile.TemporaryDirectory(prefix="frost_tui_chk_") as tmp:
        tmp_path = Path(tmp)
        sess_file = tmp_path / "tui_session.json"
        sess = TuiSessionConfig(profile="realmeui3_max", donor="/srv/RealmeUI3.zip", jobs=8)
        sess.save(sess_file)
        loaded = TuiSessionConfig.load(sess_file, "oxygenos12_clean")
        assert loaded.profile == "realmeui3_max" and loaded.donor == "/srv/RealmeUI3.zip" and loaded.jobs == 8

        # 1. Render dashboard and assert every box line has identical visible width!
        rendered = render_dashboard(env, host, artifacts, loaded, pal)
        print(rendered)
        widths = [visible_width(line) for line in rendered.splitlines() if line.strip()]
        assert len(set(widths)) == 1, f"Box alignment mismatch across lines: {set(widths)}"

        # 2. Verify all 7 required menu items and artifact names appear in rendered output
        plain = ANSI_ESCAPE_RE.sub("", rendered)
        for expected_snippet in (
            "setup-vds",
            "verify_donor.py",
            "realmeui3_max",
            "./forge.sh kernel",
            "./forge.sh all",
            "./forge.sh verify",
            "HTTP-сервер",
            "Image.gz",
            "AnyKernel3",
            "hal_pack",
            "system.img",
            "boot.img",
            "vbmeta.img",
            "dist/*.zip",
        ):
            assert expected_snippet in plain, f"Missing '{expected_snippet}' in TUI dashboard"

        # 3. End-to-end test of One-Time Token HTTP Server on ephemeral loopback port
        mock_dist = tmp_path / "dist"
        mock_dist.mkdir()
        payload_data = b"FROST_RELEASE_ZIP_PAYLOAD_" * 4096
        sample_zip = mock_dist / "frost-realmeui3_max-release.zip"
        sample_zip.write_bytes(payload_data)

        token = secrets.token_urlsafe(18)
        state = OneTimeDistState(dist_dir=mock_dist, token=token, auto_shutdown=False)
        srv = ThreadedHTTPServer(("127.0.0.1", 0), _make_dist_handler(state))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # Invalid token -> 403
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/wrong_token/{sample_zip.name}", timeout=3)
                raise AssertionError("Expected HTTP 403 on wrong token")
            except urllib.error.HTTPError as e:
                assert e.code == 403, f"Expected 403, got {e.code}"

            # Landing page -> 200 and lists filename
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/{token}/", timeout=3) as resp:
                assert resp.status == 200
                html_body = resp.read().decode("utf-8")
                assert sample_zip.name in html_body

            # Range request -> 206 Partial Content (does NOT consume token if not ending at EOF)
            req_part = urllib.request.Request(
                f"http://127.0.0.1:{port}/{token}/{sample_zip.name}",
                headers={"Range": "bytes=0-63"},
            )
            with urllib.request.urlopen(req_part, timeout=3) as resp:
                assert resp.status == 206
                assert resp.read() == payload_data[:64]
            assert not state.consumed

            # Full download -> 200 OK & consumes one-time token!
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/{token}/{sample_zip.name}", timeout=3) as resp:
                assert resp.status == 200
                downloaded = resp.read()
                assert downloaded == payload_data
            assert state.consumed

            # Subsequent attempt with same token -> 410 Gone!
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/{token}/{sample_zip.name}", timeout=3)
                raise AssertionError("Expected HTTP 410 after one-time token consumption")
            except urllib.error.HTTPError as e:
                assert e.code == 410, f"Expected 410, got {e.code}"
        finally:
            srv.shutdown()
            srv.server_close()

    print("\n[FROST-TUI-CHECK] OK: Панель управления, выравнивание ANSI-рамок и одноразовый HTTP-сервер проверены.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="frost_tui.py",
        description=(
            "Интерактивная русскоязычная терминальная панель управления сборкой "
            "FROST OXYGEN/REALME FORGE (POCO C40 / frost) для Linux VDS."
        ),
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Отрисовать сводную панель статуса и завершить работу без ожидания ввода",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Запустить CI-самопроверку рендеринга панели, рамок и одноразового HTTP-сервера",
    )
    parser.add_argument(
        "--serve-dist",
        action="store_true",
        help="Сразу поднять одноразовый HTTP-сервер раздачи готового архива из dist/",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="TCP-порт для HTTP-сервера раздачи dist/ (по умолчанию: 8765)",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    color_enabled = _configure_terminal()
    pal = Palette(enabled=color_enabled)
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    env = load_frost_env()
    work_dir = FORGE_ROOT / env.get("FORGE_WORK_DIR", "work")
    session_file = work_dir / "tui_session.json"

    if args.check:
        return run_self_check(pal)

    if args.serve_dist:
        dist_dir = FORGE_ROOT / env.get("FORGE_DIST_DIR", "dist")
        return serve_dist_one_time(dist_dir, args.port, pal)

    if args.non_interactive:
        host = collect_host_stats(FORGE_ROOT)
        out_dir = FORGE_ROOT / env.get("FORGE_OUT_DIR", "out")
        dist_dir = FORGE_ROOT / env.get("FORGE_DIST_DIR", "dist")
        artifacts = collect_artifact_statuses(out_dir, dist_dir)
        session = TuiSessionConfig.load(session_file, env.get("DEFAULT_DONOR_PROFILE", "realmeui3_max"))
        print(render_dashboard(env, host, artifacts, session, pal))
        return 0

    return interactive_loop(session_file, pal, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
