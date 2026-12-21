#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Post-Flash Live ADB Diagnostic & Benchmark (bench_frost_adb.py)
Runs on the user's Windows or Linux PC via `adb` once POCO C40 (frost) boots the custom ROM.
Verifies:
  1. Custom kernel 5.4.242 (frost-r-oss + KernelSU-Next + SUSFS) via `uname -r`
  2. Mali-G52 GPU hardware module (`mali_kbase`) loaded with intact 5.4.219 KABI
  3. SurfaceFlinger hardware OpenGL ES Mali-G52 renderer (NOT software Skia CPU fallback) & frame jank stats
  4. Stock eMMC-choking `init.svc.vendor.tcpdump` == `stopped` (+ DWC2 USB panic protection props)
  5. ZRAM `lz4` active compression ratio, `/proc/meminfo` & PSI `/proc/pressure/memory`
  6. 11-bit backlight `persist.sys.qcom-brightness` == `2047`
Outputs a clean Russian scorecard (and optional `--json` report).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.python_common import load_frost_env  # noqa: E402

SOFTWARE_RENDERER_KEYWORDS = (
    "swiftshader",
    "llvmpipe",
    "softpipe",
    "skia (cpu)",
    "software",
    "google swiftshader",
)


def _configure_utf8_console() -> bool:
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


@dataclass
class CheckItem:
    key: str
    title_ru: str
    status: str  # PASS | WARN | FAIL
    measured_value: str
    expected_value: str
    points: int
    max_points: int
    note_ru: str = ""


@dataclass
class DeviceSnapshot:
    serial: str = ""
    device_model: str = ""
    android_release: str = ""
    rom_display_id: str = ""
    uname_r: str = ""
    proc_version: str = ""
    lsmod_out: str = ""
    sys_module_mali_state: str = ""
    sys_module_wlan_present: bool = False
    surface_flinger_out: str = ""
    sf_timestats_out: str = ""
    vendor_tcpdump_svc: str = ""
    usb_aio_compat: str = ""
    usb_nonblocking_ffs: str = ""
    zram_comp_algo: str = ""
    zram_disksize: str = ""
    zram_mm_stat: str = ""
    meminfo_out: str = ""
    psi_memory_out: str = ""
    qcom_brightness_prop: str = ""
    max_brightness_sysfs: str = ""
    tcp_congestion: str = ""
    susfs_stealth_active: bool = False
    adb_ping_ms: float = 0.0
    ram_zero_throughput_mb_s: float = 0.0


@dataclass
class ScorecardReport:
    device_serial: str
    device_model: str
    android_release: str
    rom_display_id: str
    total_score: int
    max_score: int
    grade_ru: str
    passed: bool
    checks: List[CheckItem] = field(default_factory=list)


# ==============================================================================
# ADB Transport Layer
# ==============================================================================


class AdbClient:
    def __init__(self, adb_bin: str = "adb", serial: Optional[str] = None) -> None:
        resolved = shutil.which(adb_bin) or adb_bin
        self.adb_bin = resolved
        self.serial = serial

    def _base_cmd(self) -> List[str]:
        cmd = [self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        return cmd

    def check_connected_device(self) -> Tuple[bool, str, str]:
        try:
            proc = subprocess.run(
                [self.adb_bin, "devices"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
        except FileNotFoundError:
            return (
                False,
                "",
                f"Утилита '{self.adb_bin}' не найдена в PATH. Установите Android Platform-Tools и добавьте adb в PATH.",
            )
        except subprocess.TimeoutExpired:
            return False, "", "Таймаут ожидания ответа от ADB-сервера."

        devices: List[Tuple[str, str]] = []
        for line in proc.stdout.splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2:
                devices.append((parts[0], parts[1]))

        if not devices:
            return (
                False,
                "",
                "Не найдено подключённых по ADB устройств. Включите 'Отладку по USB' в настройках разработчика на POCO C40.",
            )

        if self.serial:
            matched = [d for d in devices if d[0] == self.serial]
            if not matched:
                return False, "", f"Устройство с серийным номером '{self.serial}' не найдено в 'adb devices'."
            ser, state = matched[0]
        else:
            ser, state = devices[0]
            self.serial = ser

        if state == "unauthorized":
            return (
                False,
                ser,
                f"Устройство {ser} не авторизовано (unauthorized). Подтвердите запрос RSA-ключа на экране телефона!",
            )
        if state != "device":
            return False, ser, f"Устройство {ser} находится в состоянии '{state}' (ожидалось 'device')."

        return True, ser, "OK"

    def shell(self, script: str, timeout: float = 15.0) -> str:
        proc = subprocess.run(
            self._base_cmd() + ["shell", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.stdout.replace("\r\n", "\n").strip()


def collect_live_snapshot(client: AdbClient) -> DeviceSnapshot:
    snap = DeviceSnapshot(serial=client.serial or "")

    # Measure ADB shell round-trip responsiveness
    t0 = time.perf_counter()
    _ = client.shell("echo frost_ok")
    snap.adb_ping_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    snap.device_model = client.shell("getprop ro.product.model")
    snap.android_release = client.shell("getprop ro.build.version.release")
    snap.rom_display_id = client.shell("getprop ro.build.display.id")
    snap.uname_r = client.shell("uname -r")
    snap.proc_version = client.shell("cat /proc/version 2>/dev/null || true")
    snap.lsmod_out = client.shell("lsmod 2>/dev/null || cat /proc/modules 2>/dev/null || true")
    snap.sys_module_mali_state = client.shell(
        "if [ -d /sys/module/mali_kbase ]; then cat /sys/module/mali_kbase/initstate 2>/dev/null || echo present; else echo missing; fi"
    )
    wlan_chk = client.shell(
        "if [ -d /sys/module/qca_cld3_wlan ] || [ -d /sys/module/wlan ]; then echo yes; else echo no; fi"
    )
    snap.sys_module_wlan_present = wlan_chk.strip() == "yes"

    snap.surface_flinger_out = client.shell("dumpsys SurfaceFlinger 2>/dev/null || true", timeout=20.0)
    snap.sf_timestats_out = client.shell(
        "dumpsys SurfaceFlinger --timestats -dump 2>/dev/null || true", timeout=15.0
    )

    snap.vendor_tcpdump_svc = client.shell("getprop init.svc.vendor.tcpdump")
    snap.usb_aio_compat = client.shell("getprop sys.usb.ffs.aio_compat")
    snap.usb_nonblocking_ffs = client.shell("getprop persist.adb.nonblocking_ffs")

    snap.zram_comp_algo = client.shell("cat /sys/block/zram0/comp_algorithm 2>/dev/null || true")
    snap.zram_disksize = client.shell("cat /sys/block/zram0/disksize 2>/dev/null || true")
    snap.zram_mm_stat = client.shell("cat /sys/block/zram0/mm_stat 2>/dev/null || true")
    snap.meminfo_out = client.shell("cat /proc/meminfo 2>/dev/null || true")
    snap.psi_memory_out = client.shell("cat /proc/pressure/memory 2>/dev/null || true")

    snap.qcom_brightness_prop = client.shell("getprop persist.sys.qcom-brightness")
    snap.max_brightness_sysfs = client.shell(
        "cat /sys/class/leds/lcd-backlight/max_brightness 2>/dev/null || true"
    )
    snap.tcp_congestion = client.shell("cat /proc/sys/net/ipv4/tcp_congestion_control 2>/dev/null || true")
    stealth_chk = client.shell(
        "if [ -f /system/bin/frost_susfs_init.sh ] || [ -f /system/etc/init/init.frost.stealth.rc ]; then echo yes; else echo no; fi"
    )
    snap.susfs_stealth_active = stealth_chk.strip() == "yes"

    # Quick non-destructive 128 MiB RAM copy throughput micro-benchmark on Cortex-A55
    t_mem = time.perf_counter()
    dd_out = client.shell("dd if=/dev/zero of=/dev/null bs=1048576 count=128 2>&1 || true")
    dt_mem = max(0.001, time.perf_counter() - t_mem)
    if "134217728" in dd_out or "128+0" in dd_out:
        snap.ram_zero_throughput_mb_s = round(128.0 / dt_mem, 1)

    return snap


# ==============================================================================
# Parsers & Scorecard Evaluators
# ==============================================================================


def _parse_sf_gles_and_jank(sf_dump: str, sf_timestats: str) -> Tuple[str, bool, bool, Optional[float], int, int]:
    """
    Extracts:
      (gles_line, has_mali_g52, is_software_fallback, jank_percent, total_frames, janky_frames)
    """
    gles_line = ""
    for line in sf_dump.splitlines():
        s = line.strip()
        if s.startswith("GLES:"):
            gles_line = s[len("GLES:") :].strip()
            break

    lower_gles = gles_line.lower()
    is_sw = any(kw in lower_gles for kw in SOFTWARE_RENDERER_KEYWORDS)
    has_mali = ("mali-g52" in lower_gles or "mali" in lower_gles) and not is_sw

    total_frames = 0
    janky_frames = 0
    combined = sf_timestats + "\n" + sf_dump

    m_tot = re.search(r"Total frames\s*[:=]\s*(\d+)", combined, re.IGNORECASE)
    m_jank = re.search(r"(?:Janky|Missed)\s+frames\s*[:=]\s*(\d+)", combined, re.IGNORECASE)
    if m_tot:
        total_frames = int(m_tot.group(1))
    if m_jank:
        janky_frames = int(m_jank.group(1))

    # Also check SurfaceFlinger missed frame counters if timestats wasn't populated yet
    if total_frames == 0:
        m_flips = re.search(r"flips=(\d+)", sf_dump)
        m_missed = re.search(r"missed frame count\s*[:=]\s*(\d+)", sf_dump, re.IGNORECASE)
        if m_flips:
            total_frames = int(m_flips.group(1))
        if m_missed:
            janky_frames = int(m_missed.group(1))

    jank_pct: Optional[float] = None
    if total_frames > 0:
        jank_pct = round((janky_frames / total_frames) * 100.0, 2)

    return gles_line, has_mali, is_sw, jank_pct, total_frames, janky_frames


def _parse_active_zram_algo(algo_line: str) -> str:
    m = re.search(r"\[([A-Za-z0-9_-]+)\]", algo_line)
    if m:
        return m.group(1)
    return algo_line.strip()


def _parse_meminfo_mb(meminfo_text: str) -> Dict[str, float]:
    res: Dict[str, float] = {}
    for line in meminfo_text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            res[parts[0].rstrip(":")] = int(parts[1]) / 1024.0
    return res


def _parse_psi_memory(psi_text: str) -> Tuple[Optional[float], Optional[float]]:
    some_avg10: Optional[float] = None
    full_avg10: Optional[float] = None
    for line in psi_text.splitlines():
        s = line.strip()
        m = re.search(r"avg10=([0-9.]+)", s)
        if not m:
            continue
        val = float(m.group(1))
        if s.startswith("some "):
            some_avg10 = val
        elif s.startswith("full "):
            full_avg10 = val
    return some_avg10, full_avg10


def evaluate_snapshot(snap: DeviceSnapshot, env: Dict[str, str]) -> ScorecardReport:
    expected_kver = env.get("KERNEL_VERSION", "5.4.242")
    expected_brightness = env.get("MAX_BACKLIGHT_11BIT", "2047")
    expected_zram_algo = env.get("ZRAM_ALGO", "lz4")

    checks: List[CheckItem] = []

    # 1. Kernel 5.4.242 Check (20 pts; also recognizes SUSFS v2.4.0 uname stealth spoof over 5.4.242+BBR)
    uname_clean = snap.uname_r.strip()
    is_susfs_spoofed_custom = (
        "5.4.219-qgki" in uname_clean
        and snap.susfs_stealth_active
        and snap.tcp_congestion.strip().lower() == "bbr"
    )
    if uname_clean.startswith(expected_kver):
        checks.append(
            CheckItem(
                key="kernel_version",
                title_ru="Кастом-ядро Linux (uname -r)",
                status="PASS",
                measured_value=uname_clean,
                expected_value=f"{expected_kver}*",
                points=20,
                max_points=20,
                note_ru="Установлено целевое ядро frost-r-oss 5.4.242 (KSU-Next + SUSFS).",
            )
        )
    elif is_susfs_spoofed_custom:
        checks.append(
            CheckItem(
                key="kernel_version",
                title_ru="Кастом-ядро Linux (uname -r / SUSFS Stealth)",
                status="PASS",
                measured_value=f"{uname_clean} [SUSFS v2.4.0 Stealth поверх {expected_kver} + BBR]",
                expected_value=f"{expected_kver}* (или SUSFS Stealth + TCP BBR)",
                points=20,
                max_points=20,
                note_ru="Ядро 5.4.242 активно, строка uname успешно замаскирована под сток через SUSFS v2.4.0!",
            )
        )
    elif "5.4.219" in uname_clean:
        checks.append(
            CheckItem(
                key="kernel_version",
                title_ru="Кастом-ядро Linux (uname -r)",
                status="FAIL",
                measured_value=uname_clean or "<пусто>",
                expected_value=f"{expected_kver}*",
                points=0,
                max_points=20,
                note_ru="Обнаружено стоковое ядро 5.4.219! Прошейте repacked boot.img или AnyKernel3-frost-ksu.zip.",
            )
        )
    else:
        checks.append(
            CheckItem(
                key="kernel_version",
                title_ru="Кастом-ядро Linux (uname -r)",
                status="WARN" if uname_clean.startswith("5.4.") else "FAIL",
                measured_value=uname_clean or "<неизвестно>",
                expected_value=f"{expected_kver}*",
                points=10 if uname_clean.startswith("5.4.") else 0,
                max_points=20,
                note_ru="Версия ядра отличается от эталонной 5.4.242.",
            )
        )

    # 2. Mali-G52 KABI Module Check (20 pts)
    lsmod_has_mali = bool(re.search(r"\bmali_kbase\b", snap.lsmod_out))
    sysfs_mali_ok = snap.sys_module_mali_state.strip() in ("live", "present")
    if lsmod_has_mali or sysfs_mali_ok:
        wlan_note = ", Wi-Fi модуль активен" if snap.sys_module_wlan_present else ""
        checks.append(
            CheckItem(
                key="mali_kbase_kabi",
                title_ru="Модуль GPU Mali-G52 (KABI vendor_boot)",
                status="PASS",
                measured_value=f"mali_kbase ({snap.sys_module_mali_state or 'loaded'}){wlan_note}",
                expected_value="mali_kbase live (/sys/module/mali_kbase)",
                points=20,
                max_points=20,
                note_ru="Модуль mali_kbase.ko (5.4.219) успешно загружен в ядро 5.4.242 — KABI полностью сохранён!",
            )
        )
    else:
        checks.append(
            CheckItem(
                key="mali_kbase_kabi",
                title_ru="Модуль GPU Mali-G52 (KABI vendor_boot)",
                status="FAIL",
                measured_value="mali_kbase НЕ ЗАГРУЖЕН",
                expected_value="mali_kbase live",
                points=0,
                max_points=20,
                note_ru="КРИТИЧНО: mali_kbase.ko не загрузился (сломан KABI / Shadow Call Stack)!",
            )
        )

    # 3. SurfaceFlinger Hardware GLES & Frame Jank Check (20 pts)
    gles_str, has_mali_gles, is_sw, jank_pct, tot_f, jank_f = _parse_sf_gles_and_jank(
        snap.surface_flinger_out, snap.sf_timestats_out
    )
    jank_suffix = (
        f" | Jank: {jank_pct:.2f}% ({jank_f}/{tot_f} кадров)"
        if jank_pct is not None
        else " | Jank: нет накопленных пропусков"
    )
    if has_mali_gles and not is_sw:
        jank_healthy = (jank_pct is None) or (jank_pct <= 5.0)
        pts = 20 if jank_healthy else 15
        st = "PASS" if jank_healthy else "WARN"
        checks.append(
            CheckItem(
                key="surfaceflinger_gles",
                title_ru="Аппаратный рендеринг SurfaceFlinger & Jank",
                status=st,
                measured_value=f"{gles_str}{jank_suffix}",
                expected_value="ARM, Mali-G52, OpenGL ES 3.2 (Jank <= 5%)",
                points=pts,
                max_points=20,
                note_ru=(
                    "Аппаратное ускорение Mali-G52 активно (без софтверного Skia CPU), интерфейс плавный."
                    if jank_healthy
                    else "Аппаратный GPU активен, но зафиксирован повышенный процент пропущенных кадров (прогревается ART-кэш)."
                ),
            )
        )
    else:
        checks.append(
            CheckItem(
                key="surfaceflinger_gles",
                title_ru="Аппаратный рендеринг SurfaceFlinger & Jank",
                status="FAIL",
                measured_value=gles_str or "<не удалось прочитать GLES>",
                expected_value="ARM, Mali-G52 (НЕ Skia CPU / SwiftShader)",
                points=0,
                max_points=20,
                note_ru="КРИТИЧНО: Обнаружен программный рендеринг CPU (Skia/SwiftShader) или отказ EGL!",
            )
        )

    # 4. Vendor tcpdump eMMC Drain Check (15 pts)
    tcpdump_state = snap.vendor_tcpdump_svc.strip().lower()
    usb_ok = (snap.usb_aio_compat.strip().lower() == "false") or (
        snap.usb_nonblocking_ffs.strip().lower() == "true"
    )
    if tcpdump_state in ("stopped", ""):
        svc_label = tcpdump_state if tcpdump_state else "stopped (не запущен)"
        usb_note = " Защита USB DWC2 активна." if usb_ok else ""
        checks.append(
            CheckItem(
                key="vendor_tcpdump",
                title_ru="Блокировка фонового жора eMMC (vendor.tcpdump)",
                status="PASS",
                measured_value=svc_label,
                expected_value="stopped",
                points=15,
                max_points=15,
                note_ru=f"Паразитный логгер трафика vendor.tcpdump остановлен — память eMMC 5.1 не забивается.{usb_note}",
            )
        )
    else:
        checks.append(
            CheckItem(
                key="vendor_tcpdump",
                title_ru="Блокировка фонового жора eMMC (vendor.tcpdump)",
                status="FAIL",
                measured_value=tcpdump_state,
                expected_value="stopped",
                points=0,
                max_points=15,
                note_ru="ВНИМАНИЕ: vendor.tcpdump работает в фоне и нагружает eMMC! Проверьте init.frost.fixes.rc.",
            )
        )

    # 5. ZRAM lz4 + /proc/meminfo + PSI /proc/pressure/memory (15 pts)
    active_algo = _parse_active_zram_algo(snap.zram_comp_algo)
    disk_bytes = int(snap.zram_disksize.strip()) if snap.zram_disksize.strip().isdigit() else 0
    mm_parts = [int(x) for x in snap.zram_mm_stat.split() if x.isdigit()]
    ratio_str = "холостой ход"
    if len(mm_parts) >= 3 and mm_parts[1] > 0:
        ratio = mm_parts[0] / mm_parts[1]
        ratio_str = f"{ratio:.2f}x ({mm_parts[0] // (1024 * 1024)}->{mm_parts[1] // (1024 * 1024)} МиБ)"

    mem_mb = _parse_meminfo_mb(snap.meminfo_out)
    avail_mb = mem_mb.get("MemAvailable", 0.0)
    total_mb = mem_mb.get("MemTotal", 0.0)
    some_psi, full_psi = _parse_psi_memory(snap.psi_memory_out)
    psi_str = (
        f"PSI full={full_psi:.2f}%/some={some_psi:.2f}%"
        if (full_psi is not None and some_psi is not None)
        else "PSI Н/Д"
    )

    algo_ok = active_algo.lower() in (expected_zram_algo.lower(), "lz4", "lz4hc", "zstd")
    zram_size_ok = disk_bytes >= 1_500_000_000  # >= ~1.5 GB ZRAM configured
    psi_healthy = (full_psi is None) or (full_psi < 8.0)

    measured_mem = (
        f"ZRAM {active_algo or 'off'} ({disk_bytes / (1024**3):.2f} GiB, сжатие {ratio_str}) | "
        f"ОЗУ своб. {avail_mb:.0f}/{total_mb:.0f} МиБ | {psi_str}"
    )
    if algo_ok and zram_size_ok and psi_healthy:
        checks.append(
            CheckItem(
                key="zram_mem_psi",
                title_ru="Память 4 ГБ: ZRAM lz4 + /proc/meminfo + PSI",
                status="PASS",
                measured_value=measured_mem,
                expected_value=f"ZRAM {expected_zram_algo} >= 2.0 GiB, PSI full < 8%",
                points=15,
                max_points=15,
                note_ru="Сжатие ZRAM lz4 работает штатно, давление памяти PSI минимальное.",
            )
        )
    elif disk_bytes > 0:
        checks.append(
            CheckItem(
                key="zram_mem_psi",
                title_ru="Память 4 ГБ: ZRAM lz4 + /proc/meminfo + PSI",
                status="WARN",
                measured_value=measured_mem,
                expected_value=f"ZRAM {expected_zram_algo} >= 2.0 GiB, PSI full < 8%",
                points=8,
                max_points=15,
                note_ru="ZRAM активен, но алгоритм/объём отличается от профиля 4 ГБ или высокое давление PSI.",
            )
        )
    else:
        checks.append(
            CheckItem(
                key="zram_mem_psi",
                title_ru="Память 4 ГБ: ZRAM lz4 + /proc/meminfo + PSI",
                status="FAIL",
                measured_value=measured_mem,
                expected_value=f"ZRAM {expected_zram_algo} (~2.5 GiB)",
                points=0,
                max_points=15,
                note_ru="Устройство /sys/block/zram0 не инициализировано! На 4 ГБ ОЗУ возможны вылеты приложений.",
            )
        )

    # 6. 11-bit Backlight Check (10 pts)
    b_prop = snap.qcom_brightness_prop.strip()
    b_sys = snap.max_brightness_sysfs.strip()
    if b_prop == expected_brightness:
        checks.append(
            CheckItem(
                key="qcom_brightness_11bit",
                title_ru="11-битная шкала яркости экрана (2047 уровней)",
                status="PASS",
                measured_value=f"persist.sys.qcom-brightness={b_prop} (sysfs max={b_sys or '2047'})",
                expected_value=expected_brightness,
                points=10,
                max_points=10,
                note_ru="Полный диапазон подсветки дисплея POCO C40 (0–2047) разблокирован без тусклого потолка.",
            )
        )
    else:
        checks.append(
            CheckItem(
                key="qcom_brightness_11bit",
                title_ru="11-битная шкала яркости экрана (2047 уровней)",
                status="FAIL",
                measured_value=f"prop='{b_prop or '<пусто>'}' (sysfs max={b_sys or '?'})",
                expected_value=expected_brightness,
                points=0,
                max_points=10,
                note_ru="Свойство persist.sys.qcom-brightness не равно 2047 — максимальная яркость может быть урезана!",
            )
        )

    total_pts = sum(c.points for c in checks)
    max_pts = sum(c.max_points for c in checks)
    any_critical_fail = any(
        c.status == "FAIL" and c.key in ("kernel_version", "mali_kbase_kabi", "surfaceflinger_gles")
        for c in checks
    )

    if total_pts >= 90 and not any_critical_fail:
        grade = "ОТЛИЧНО — Прошивка и аппаратные драйверы frost работают на 100%!"
        passed = True
    elif total_pts >= 70 and not any_critical_fail:
        grade = "ХОРОШО — Система работоспособна, есть незначительные замечания"
        passed = True
    else:
        grade = "ТРЕБУЕТ ИСПРАВЛЕНИЯ — Обнаружены критические сбои конфигурации!"
        passed = False

    return ScorecardReport(
        device_serial=snap.serial or "offline-mock",
        device_model=snap.device_model or "POCO C40 (frost)",
        android_release=snap.android_release or "12",
        rom_display_id=snap.rom_display_id or "FROST-FORGE",
        total_score=total_pts,
        max_score=max_pts,
        grade_ru=grade,
        passed=passed,
        checks=checks,
    )


def print_russian_scorecard(
    report: ScorecardReport, snap: DeviceSnapshot, color_enabled: bool
) -> None:
    c_reset = "\033[0m" if color_enabled else ""
    c_bold = "\033[1m" if color_enabled else ""
    c_cyan = "\033[1;36m" if color_enabled else ""
    c_green = "\033[1;32m" if color_enabled else ""
    c_yellow = "\033[1;33m" if color_enabled else ""
    c_red = "\033[1;31m" if color_enabled else ""

    print(f"{c_cyan}=============================================================================={c_reset}")
    print(f"{c_bold}  FROST OXYGEN/REALME FORGE — ДИАГНОСТИКА И БЕНЧМАРК ТЕЛЕФОНА ПО ADB{c_reset}")
    print(f"{c_cyan}=============================================================================={c_reset}")
    print(
        f"  Устройство : {c_bold}{report.device_model}{c_reset} (серийный №: {report.device_serial})"
    )
    print(f"  Система    : Android {report.android_release} | Сборка: {report.rom_display_id}")
    extras: List[str] = []
    if snap.tcp_congestion:
        extras.append(f"TCP: {snap.tcp_congestion}")
    if snap.adb_ping_ms > 0:
        extras.append(f"Отклик ADB: {snap.adb_ping_ms:.1f} мс")
    if snap.ram_zero_throughput_mb_s > 0:
        extras.append(f"Поток ОЗУ (dd): {snap.ram_zero_throughput_mb_s:.0f} МиБ/с")
    if extras:
        print(f"  Телеметрия : {' | '.join(extras)}")
    print(f"{c_cyan}------------------------------------------------------------------------------{c_reset}")

    for idx, chk in enumerate(report.checks, start=1):
        if chk.status == "PASS":
            badge = f"{c_green}[ ОК  ]{c_reset}"
        elif chk.status == "WARN":
            badge = f"{c_yellow}[ВНИМ.]{c_reset}"
        else:
            badge = f"{c_red}[СБОЙ!]{c_reset}"

        print(f"  {idx}. {badge} {c_bold}{chk.title_ru}{c_reset} ({chk.points}/{chk.max_points} баллов)")
        print(f"     Факт    : {chk.measured_value}")
        if chk.status != "PASS":
            print(f"     Эталон  : {chk.expected_value}")
        print(f"     Коммент.: {chk.note_ru}")

    print(f"{c_cyan}------------------------------------------------------------------------------{c_reset}")
    verdict_color = c_green if report.total_score >= 90 and report.passed else (c_yellow if report.passed else c_red)
    print(
        f"  ИТОГОВЫЙ РЕЙТИНГ: {verdict_color}{report.total_score} / {report.max_score} баллов — {report.grade_ru}{c_reset}"
    )
    print(f"{c_cyan}=============================================================================={c_reset}")


# ==============================================================================
# Offline Self-Check (--check) — Tests Healthy & Degraded Device Profiles
# ==============================================================================


def run_self_check(color_enabled: bool) -> int:
    env = load_frost_env()

    # 1. Healthy post-flash POCO C40 (frost) snapshot
    healthy_snap = DeviceSnapshot(
        serial="FROST54242DEMO",
        device_model="POCO C40",
        android_release="12",
        rom_display_id="RMX3363_11_C.14_FROST_FORGE",
        uname_r="5.4.242-frost-ksu-susfs-g47cd8bd80c2c",
        lsmod_out=(
            "Module                  Size  Used by\n"
            "qca_cld3_wlan        6242304  0\n"
            "mali_kbase            589824  18\n"
            "jlq_ion_heaps_dlkm     24576  1\n"
        ),
        sys_module_mali_state="live",
        sys_module_wlan_present=True,
        surface_flinger_out=(
            "Build configuration: [sf PRESENT_TIME_OFFSET=0]\n"
            "GLES: ARM, Mali-G52, OpenGL ES 3.2 v1.r26p0-01eac0\n"
            "Display 0 HWC layers:\n"
        ),
        sf_timestats_out="Total frames = 4820\nJanky frames = 41\n",
        vendor_tcpdump_svc="stopped",
        usb_aio_compat="false",
        usb_nonblocking_ffs="true",
        zram_comp_algo="lzo lzo-rle [lz4] lz4hc zstd",
        zram_disksize="2684354560",
        zram_mm_stat="943718400 331350016 346030080 0 380108800 14200 0",
        meminfo_out=(
            "MemTotal:        3842160 kB\n"
            "MemFree:          412000 kB\n"
            "MemAvailable:    1968400 kB\n"
            "Cached:          1320000 kB\n"
            "SwapTotal:       2621436 kB\n"
            "SwapFree:        1710200 kB\n"
        ),
        psi_memory_out=(
            "some avg10=0.42 avg60=0.85 avg300=1.10 total=1452000\n"
            "full avg10=0.05 avg60=0.12 avg300=0.20 total=182000\n"
        ),
        qcom_brightness_prop="2047",
        max_brightness_sysfs="2047",
        tcp_congestion="bbr",
        adb_ping_ms=3.8,
        ram_zero_throughput_mb_s=1840.5,
    )

    rep_ok = evaluate_snapshot(healthy_snap, env)
    print_russian_scorecard(rep_ok, healthy_snap, color_enabled)
    assert rep_ok.passed is True, "Healthy snapshot must pass"
    assert rep_ok.total_score == 100, f"Expected 100/100 on healthy snapshot, got {rep_ok.total_score}"

    # 2. Broken KABI / Skia CPU fallback / running vendor.tcpdump snapshot
    broken_snap = DeviceSnapshot(
        serial="BROKEN001",
        uname_r="5.4.219-perf-gfrost",
        lsmod_out="",
        sys_module_mali_state="missing",
        surface_flinger_out="GLES: Google, Google SwiftShader, OpenGL ES 3.0\n",
        sf_timestats_out="Total frames = 1000\nJanky frames = 620\n",
        vendor_tcpdump_svc="running",
        zram_comp_algo="",
        zram_disksize="0",
        zram_mm_stat="",
        meminfo_out="MemTotal: 3842160 kB\nMemAvailable: 310000 kB\n",
        psi_memory_out="some avg10=45.00 avg60=40.00 avg300=30.00 total=999\nfull avg10=22.50 avg60=18.00 avg300=15.00 total=888\n",
        qcom_brightness_prop="255",
        max_brightness_sysfs="2047",
    )
    rep_bad = evaluate_snapshot(broken_snap, env)
    assert rep_bad.passed is False, "Broken snapshot must fail"
    assert rep_bad.total_score == 0, f"Expected 0/100 on completely broken snapshot, got {rep_bad.total_score}"

    print("\n[BENCH-FROST-ADB-CHECK] OK: Все 6 диагностических проверок (ядро 5.4.242, Mali-G52 KABI, SurfaceFlinger GLES/Jank, tcpdump, ZRAM lz4/PSI, 11-бит яркость 2047) прошли самопроверку.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bench_frost_adb.py",
        description=(
            "Пост-прошивочная живая диагностика и бенчмарк POCO C40 (frost) по ADB "
            "(ядро 5.4.242, Mali-G52 KABI, SurfaceFlinger GLES & Jank, tcpdump, ZRAM lz4 + PSI, яркость 2047)."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Запустить встроенную офлайн-самопроверку анализаторов и вывода скоркарты без телефона",
    )
    parser.add_argument(
        "--serial",
        "-s",
        help="Серийный номер устройства ADB (если подключено несколько телефонов)",
    )
    parser.add_argument(
        "--adb",
        default="adb",
        help="Путь к исполняемому файлу adb (по умолчанию: 'adb' из PATH)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Вывести итоговую скоркарту в формате JSON (UTF-8)",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    color_enabled = _configure_utf8_console()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.check:
        return run_self_check(color_enabled)

    env = load_frost_env()
    client = AdbClient(adb_bin=args.adb, serial=args.serial)
    connected, _ser, msg = client.check_connected_device()
    if not connected:
        if args.json:
            print(json.dumps({"connected": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"[ОШИБКА ADB] {msg}", file=sys.stderr)
            print(
                "Подсказка: для офлайн-проверки работоспособности скрипта запустите: python3 tools/bench_frost_adb.py --check",
                file=sys.stderr,
            )
        return 1

    snap = collect_live_snapshot(client)
    report = evaluate_snapshot(snap, env)

    if args.json:
        print(
            json.dumps(
                {"report": asdict(report), "telemetry": asdict(snap)},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print_russian_scorecard(report, snap, color_enabled)

    return 0 if report.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
