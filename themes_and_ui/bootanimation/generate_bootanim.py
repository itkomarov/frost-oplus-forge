#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pure-Python 60fps Boot Animation Generator
Target: Xiaomi POCO C40 (frost), 720x1650 @ 60Hz

Generates a genuine 720x1650 @ 60fps dark cyber-neon "FROST // HYPER-FORGE"
Android bootanimation.zip using ONLY Python stdlib (zlib, struct, math, zipfile)
with zero Pillow/PIL or external dependencies in < 2 seconds:
  - Valid 8-bit Truecolor RGB PNG frames (IHDR + IDAT + IEND with CRC32)
  - part0/ : Smooth cyber-reactor power-on, text reveal & energy bar charge
  - part1/ : Seamless 60fps pulsing neon ring, rotating tach segments & scanline loop
  - desc.txt + part0/* + part1/* packed strictly with ZIP_STORED (uncompressed)
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import time
import zipfile
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DET_ZIP_DATE = (2026, 1, 1, 0, 0, 0)

# Crisp 5x7 HUD pixel-vector font (5 columns wide x 7 rows tall)
FONT_5X7: Dict[str, Tuple[str, ...]] = {
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
    "/": ("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    "_": ("00000", "00000", "00000", "00000", "00000", "00000", "11111"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    ":": ("00000", "01100", "01100", "00000", "01100", "01100", "00000"),
    "@": ("01110", "10001", "10111", "10101", "10111", "10000", "01110"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
}

# Group IDs for precomputed horizontal span geometry:
#   0..23 : 24 angular segments of the middle Cyber-GT pulse ring
#   24    : Outer precision Frost Cyan ring
#   25    : Outer cardinal crosshair notches
#   26    : Inner cryo-crystal edge
#   27    : Inner cryo-crystal core
NUM_RING_SEGMENTS = 24
GID_OUTER_RING = 24
GID_CARDINAL_NOTCH = 25
GID_CORE_EDGE = 26
GID_CORE_FILL = 27
TOTAL_GROUPS = 28


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def encode_rgb_png(width: int, height: int, raw_scanlines: bytearray | bytes, compress_level: int = 1) -> bytes:
    """Encodes pre-filtered RGB scanlines (filter byte 0x00 per row) into a valid PNG."""
    expected_len = height * (1 + width * 3)
    if len(raw_scanlines) != expected_len:
        raise ValueError(f"Scanline buffer mismatch: expected {expected_len}, got {len(raw_scanlines)}")
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = zlib.compress(memoryview(raw_scanlines), compress_level)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _clamp_u8(val: float) -> int:
    if val <= 0.0:
        return 0
    if val >= 255.0:
        return 255
    return int(val + 0.5)


def _lerp_rgb(c0: Tuple[int, int, int], c1: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    if t <= 0.0:
        return c0
    if t >= 1.0:
        return c1
    return (
        _clamp_u8(c0[0] + (c1[0] - c0[0]) * t),
        _clamp_u8(c0[1] + (c1[1] - c0[1]) * t),
        _clamp_u8(c0[2] + (c1[2] - c0[2]) * t),
    )


def _scale_lut(gain: float) -> bytes:
    return bytes(_clamp_u8(i * gain) for i in range(256))


def _build_base_background(width: int, height: int, cx: int, cy: int) -> bytearray:
    """Builds the dark obsidian + subtle scanline + HUD corner bracket base buffer."""
    stride = 1 + width * 3
    buf = bytearray(height * stride)

    for y in range(height):
        dist = abs(y - cy) / max(1.0, height * 0.55)
        glow = max(0.0, 1.0 - dist)
        r = _clamp_u8(3.0 + 4.0 * glow)
        g = _clamp_u8(5.0 + 9.0 * glow)
        b = _clamp_u8(10.0 + 18.0 * glow)
        if (y & 3) == 0:
            # Crisp dark scanline every 4 vertical pixels
            r = max(2, r - 2)
            g = max(3, g - 3)
            b = max(6, b - 4)
        row_start = y * stride
        buf[row_start] = 0
        buf[row_start + 1 : row_start + stride] = bytes((r, g, b)) * width

    # Draw sleek cyber HUD corner brackets if viewport allows
    margin_x = max(16, int(width * 0.09))
    hud_top = max(12, cy - int(min(width, height) * 0.48))
    hud_bot = min(height - 13, cy + int(min(width, height) * 0.68))
    arm = max(12, int(width * 0.055))
    thick = max(2, width // 240)
    bracket_rgb = bytes((0, 130, 165))

    def fill_rect(x0: int, y0: int, x1: int, y1: int, color_rgb: bytes) -> None:
        xa = max(0, min(width, x0))
        xb = max(0, min(width, x1))
        ya = max(0, min(height, y0))
        yb = max(0, min(height, y1))
        if xb <= xa or yb <= ya:
            return
        span_bytes = color_rgb * (xb - xa)
        b0 = 1 + xa * 3
        b1 = 1 + xb * 3
        for yy in range(ya, yb):
            rs = yy * stride
            buf[rs + b0 : rs + b1] = span_bytes

    left_x = margin_x
    right_x = width - margin_x
    # Top-left & top-right brackets
    fill_rect(left_x, hud_top, left_x + arm, hud_top + thick, bracket_rgb)
    fill_rect(left_x, hud_top, left_x + thick, hud_top + arm, bracket_rgb)
    fill_rect(right_x - arm, hud_top, right_x, hud_top + thick, bracket_rgb)
    fill_rect(right_x - thick, hud_top, right_x, hud_top + arm, bracket_rgb)
    # Bottom-left & bottom-right brackets
    fill_rect(left_x, hud_bot - thick, left_x + arm, hud_bot, bracket_rgb)
    fill_rect(left_x, hud_bot - arm, left_x + thick, hud_bot, bracket_rgb)
    fill_rect(right_x - arm, hud_bot - thick, right_x, hud_bot, bracket_rgb)
    fill_rect(right_x - thick, hud_bot - arm, right_x, hud_bot, bracket_rgb)

    return buf


def _precompute_reactor_spans(
    width: int, height: int, cx: int, cy: int
) -> List[Tuple[int, int, int, int]]:
    """
    Precomputes contiguous horizontal byte spans (byte_start, byte_end, px_count, group_id)
    for the central FROST Cyber-GT reactor so per-frame rendering runs in C-slice speed.
    """
    stride = 1 + width * 3
    scale = min(width, height) / 720.0

    r_outer_min = 146.0 * scale
    r_outer_max = 153.0 * scale
    r_notch_min = 136.0 * scale
    r_notch_max = 162.0 * scale

    r_mid_min = 108.0 * scale
    r_mid_max = 126.0 * scale

    r_core_max = 56.0 * scale
    r_core_edge_min = 48.0 * scale

    bound = int(math.ceil(r_notch_max)) + 2
    y_min = max(0, cy - bound)
    y_max = min(height - 1, cy + bound)
    x_min = max(0, cx - bound)
    x_max = min(width - 1, cx + bound)

    spans: List[Tuple[int, int, int, int]] = []
    two_pi = 2.0 * math.pi
    notch_half_w = max(1.5, 3.0 * scale)

    for y in range(y_min, y_max + 1):
        dy = y - cy
        dy2 = dy * dy
        row_base = y * stride + 1

        cur_gid = -1
        run_x0 = 0

        for x in range(x_min, x_max + 1):
            dx = x - cx
            r = math.sqrt(dx * dx + dy2)
            gid = -1

            if r_notch_min <= r <= r_notch_max and (abs(dx) <= notch_half_w or abs(dy) <= notch_half_w):
                gid = GID_CARDINAL_NOTCH
            elif r_outer_min <= r <= r_outer_max:
                gid = GID_OUTER_RING
            elif r_mid_min <= r <= r_mid_max:
                angle = math.atan2(dy, dx)
                if angle < 0.0:
                    angle += two_pi
                seg_pos = (angle / two_pi) * NUM_RING_SEGMENTS
                seg_idx = int(seg_pos) % NUM_RING_SEGMENTS
                seg_frac = seg_pos - int(seg_pos)
                # Leave crisp dark architectural gaps between the 24 segments
                if 0.10 <= seg_frac <= 0.90:
                    gid = seg_idx
            else:
                # Hexagonal / diamond cryo-core metric
                hex_r = max(abs(dx) * 0.866025 + abs(dy) * 0.5, abs(dy))
                if hex_r <= r_core_max:
                    gid = GID_CORE_EDGE if hex_r >= r_core_edge_min else GID_CORE_FILL

            if gid != cur_gid:
                if cur_gid != -1:
                    cnt = x - run_x0
                    b_start = row_base + run_x0 * 3
                    spans.append((b_start, b_start + cnt * 3, cnt, cur_gid))
                cur_gid = gid
                run_x0 = x

        if cur_gid != -1:
            cnt = (x_max + 1) - run_x0
            b_start = row_base + run_x0 * 3
            spans.append((b_start, b_start + cnt * 3, cnt, cur_gid))

    return spans


def _prerender_text_stamps(
    base_bg: bytearray,
    width: int,
    height: int,
    y_top: int,
    text: str,
    scale: int,
    fg_left: Tuple[int, int, int],
    fg_right: Tuple[int, int, int],
) -> List[Tuple[int, int, bytes, bytes]]:
    """
    Pre-renders a centered 5x7 pixel-vector string into row slices:
    returns list of (byte_start, byte_end, bg_slice_bytes, lit_slice_bytes).
    """
    clean = text.upper()
    if not clean or scale < 1:
        return []

    glyph_w = 5 * scale
    gap_w = 1 * scale
    total_w = len(clean) * glyph_w + (len(clean) - 1) * gap_w
    if total_w > width - 8:
        scale = max(1, (width - 8) // max(1, len(clean) * 6))
        glyph_w = 5 * scale
        gap_w = 1 * scale
        total_w = len(clean) * glyph_w + (len(clean) - 1) * gap_w

    if total_w > width or y_top < 0 or y_top + 7 * scale > height:
        return []

    x_left = (width - total_w) // 2
    stride = 1 + width * 3

    # Build mask of lit columns for each of the 7 font rows
    lit_cols_per_row: List[List[bool]] = [[False] * total_w for _ in range(7)]
    for ch_idx, ch in enumerate(clean):
        glyph = FONT_5X7.get(ch, FONT_5X7[" "])
        col_base = ch_idx * (glyph_w + gap_w)
        for gy in range(7):
            grow = glyph[gy]
            for gx in range(5):
                if grow[gx] == "1":
                    for sx in range(scale):
                        px = col_base + gx * scale + sx
                        if px < total_w:
                            lit_cols_per_row[gy][px] = True

    stamps: List[Tuple[int, int, bytes, bytes]] = []
    for gy in range(7):
        mask = lit_cols_per_row[gy]
        if not any(mask):
            continue
        for sy in range(scale):
            y = y_top + gy * scale + sy
            b_start = y * stride + 1 + x_left * 3
            b_end = b_start + total_w * 3
            bg_slice = bytes(base_bg[b_start:b_end])
            row_buf = bytearray(bg_slice)
            for px, is_lit in enumerate(mask):
                if is_lit:
                    t = px / max(1, total_w - 1)
                    rgb = _lerp_rgb(fg_left, fg_right, t)
                    row_buf[px * 3 : px * 3 + 3] = bytes(rgb)
            stamps.append((b_start, b_end, bg_slice, bytes(row_buf)))

    return stamps


def _stamp_text_with_alpha(
    frame: bytearray,
    stamps: Sequence[Tuple[int, int, bytes, bytes]],
    alpha: float,
) -> None:
    if alpha <= 0.01 or not stamps:
        return
    if alpha >= 0.995:
        for b_start, b_end, _bg, lit in stamps:
            frame[b_start:b_end] = lit
        return

    fg_lut = _scale_lut(alpha)
    bg_lut = _scale_lut(1.0 - alpha)
    for b_start, b_end, bg_bytes, lit_bytes in stamps:
        fg_scaled = lit_bytes.translate(fg_lut)
        bg_scaled = bg_bytes.translate(bg_lut)
        frame[b_start:b_end] = bytes(a + b for a, b in zip(fg_scaled, bg_scaled))


def generate_bootanimation_zip(
    out_zip: Path,
    width: int = 720,
    height: int = 1650,
    fps: int = 60,
    intro_frames: int = 12,
    loop_frames: int = 16,
    preview_dir: Optional[Path] = None,
) -> dict:
    """
    Synthesizes part0 (intro fade-in) and part1 (pulsing neon cyber loop) RGB PNG frames
    and writes an Android-compliant uncompressed (ZIP_STORED) bootanimation.zip.
    """
    t0 = time.perf_counter()
    if width < 64 or height < 64:
        raise ValueError(f"Dimensions must be >= 64x64, got {width}x{height}")
    if intro_frames < 1 or loop_frames < 1:
        raise ValueError("intro_frames and loop_frames must be >= 1")

    stride = 1 + width * 3
    cx = width // 2
    cy = int(height * 0.435)

    base_bg = _build_base_background(width, height, cx, cy)
    reactor_spans = _precompute_reactor_spans(width, height, cx, cy)

    title_scale = max(1, min(4, width // 175))
    sub_scale = max(1, min(2, width // 340))

    reactor_radius_px = int(min(width, height) * (168.0 / 720.0))
    title_y = min(height - 32 * title_scale, cy + reactor_radius_px + int(height * 0.032))
    sub_y = min(height - 16 * sub_scale, title_y + 7 * title_scale + int(height * 0.016))
    bar_y = min(height - 12, sub_y + 7 * sub_scale + int(height * 0.022))
    footer_y = min(height - 9 * sub_scale, cy + int(min(width, height) * 0.62))

    title_stamps = _prerender_text_stamps(
        base_bg,
        width,
        height,
        title_y,
        "FROST // HYPER-FORGE",
        title_scale,
        fg_left=(0, 242, 255),
        fg_right=(210, 95, 255),
    )
    sub_stamps = _prerender_text_stamps(
        base_bg,
        width,
        height,
        sub_y,
        "HIOS CYBER-GT // POCO C40",
        sub_scale,
        fg_left=(110, 215, 255),
        fg_right=(0, 240, 200),
    )
    footer_stamps = _prerender_text_stamps(
        base_bg,
        width,
        height,
        footer_y,
        f"{width}X{height} @ {fps}HZ // KSU-NEXT",
        sub_scale,
        fg_left=(60, 145, 190),
        fg_right=(130, 110, 210),
    )

    # Cyber-GT color palette
    cyan_hi = (0, 245, 255)
    magenta_hi = (255, 34, 145)
    violet_mid = (95, 48, 220)
    obsidian_dim = (10, 24, 42)
    ice_white = (215, 252, 255)

    bar_w = max(32, int(width * 0.46))
    bar_x0 = (width - bar_w) // 2
    bar_h = max(3, height // 240)

    hud_scan_x0 = max(8, int(width * 0.12))
    hud_scan_x1 = min(width - 8, width - hud_scan_x0)
    hud_scan_top = max(8, cy - reactor_radius_px - 10)
    hud_scan_bot = min(height - 8, bar_y + bar_h + 16)

    def render_frame(is_intro: bool, idx: int, total: int) -> bytes:
        frame = bytearray(base_bg)

        if is_intro:
            # Smooth cubic ease-out power-up from dark to full neon glow
            u = (idx + 1) / total
            ease = 1.0 - (1.0 - u) ** 3
            head_pos = u * NUM_RING_SEGMENTS
            pulse = 0.55 + 0.45 * ease
        else:
            phase = (idx / total) * (2.0 * math.pi)
            ease = 1.0
            head_pos = (idx / total) * NUM_RING_SEGMENTS
            pulse = 0.72 + 0.28 * math.sin(phase)

        # Compute RGB bytes for each of the 28 precomputed reactor geometry groups
        group_bytes: List[bytes] = [b"\x00\x00\x00"] * TOTAL_GROUPS

        for seg in range(NUM_RING_SEGMENTS):
            if is_intro:
                lit_amt = max(0.0, min(1.0, (head_pos - seg) * 0.5)) * ease
                rgb = _lerp_rgb(obsidian_dim, cyan_hi if seg < 16 else magenta_hi, lit_amt)
            else:
                # Dual opposing chase waves (Frost Cyan primary + Cyber Magenta counter-harmonic)
                dist1 = (head_pos - seg) % NUM_RING_SEGMENTS
                wave1 = max(0.0, 1.0 - dist1 / 9.5)
                dist2 = (seg - head_pos) % NUM_RING_SEGMENTS
                wave2 = max(0.0, 1.0 - dist2 / 6.0)
                base_c = _lerp_rgb(obsidian_dim, violet_mid, 0.35 * pulse)
                c1 = _lerp_rgb(base_c, cyan_hi, wave1 ** 1.4)
                rgb = _lerp_rgb(c1, magenta_hi, (wave2 ** 1.7) * 0.75)
            group_bytes[seg] = bytes(rgb)

        group_bytes[GID_OUTER_RING] = bytes(_lerp_rgb((6, 16, 28), (0, 215, 245), ease * (0.78 + 0.22 * pulse)))
        group_bytes[GID_CARDINAL_NOTCH] = bytes(_lerp_rgb((10, 24, 38), ice_white, ease))
        group_bytes[GID_CORE_EDGE] = bytes(_lerp_rgb((8, 18, 34), cyan_hi, ease * pulse))
        group_bytes[GID_CORE_FILL] = bytes(
            _lerp_rgb((5, 12, 24), (24, 150, 215), ease * (0.45 + 0.55 * pulse))
        )

        # Stamp reactor spans in single slice writes
        for b_start, b_end, cnt, gid in reactor_spans:
            frame[b_start:b_end] = group_bytes[gid] * cnt

        # Stamp crisp pixel-vector typography
        _stamp_text_with_alpha(frame, title_stamps, ease)
        _stamp_text_with_alpha(frame, sub_stamps, max(0.0, (ease - 0.15) / 0.85))
        _stamp_text_with_alpha(frame, footer_stamps, max(0.0, (ease - 0.25) / 0.75))

        # Draw progress / scanner energy bar
        if bar_y + bar_h < height:
            track_rgb = bytes((14, 28, 46)) * bar_w
            tb0 = 1 + bar_x0 * 3
            tb1 = tb0 + bar_w * 3
            for yy in range(bar_y, bar_y + bar_h):
                rs = yy * stride
                frame[rs + tb0 : rs + tb1] = track_rgb

            if is_intro:
                fill_px = max(1, int(bar_w * ease))
                fill_x0 = bar_x0
            else:
                fill_px = max(8, int(bar_w * 0.32))
                sweep = 0.5 + 0.5 * math.sin((idx / total) * 2.0 * math.pi)
                fill_x0 = bar_x0 + int((bar_w - fill_px) * sweep)

            bar_active_rgb = bytes(_lerp_rgb(cyan_hi, magenta_hi, 0.35 if not is_intro else 0.15)) * fill_px
            fb0 = 1 + fill_x0 * 3
            fb1 = fb0 + fill_px * 3
            for yy in range(bar_y, bar_y + bar_h):
                rs = yy * stride
                frame[rs + fb0 : rs + fb1] = bar_active_rgb

        # Subtle holographic scanline sweep across central HUD during loop
        scan_frac = (idx / total) if not is_intro else ease
        scan_y = int(hud_scan_top + (hud_scan_bot - hud_scan_top) * scan_frac)
        scan_span_w = hud_scan_x1 - hud_scan_x0
        if scan_span_w > 0 and 2 <= scan_y < height - 2:
            sb0 = 1 + hud_scan_x0 * 3
            sb1 = 1 + hud_scan_x1 * 3
            rs = scan_y * stride
            # Additive subtle cyan laser line over existing pixels
            cur = frame[rs + sb0 : rs + sb1]
            tinted = bytearray(len(cur))
            tinted[0::3] = bytes(min(255, b + 12) for b in cur[0::3])
            tinted[1::3] = bytes(min(255, b + 46) for b in cur[1::3])
            tinted[2::3] = bytes(min(255, b + 64) for b in cur[2::3])
            frame[rs + sb0 : rs + sb1] = tinted

        return encode_rgb_png(width, height, frame, compress_level=1)

    part0_pngs = [render_frame(True, i, intro_frames) for i in range(intro_frames)]
    part1_pngs = [render_frame(False, i, loop_frames) for i in range(loop_frames)]

    # Android BootAnimation specification: strict LF endings + trailing newline
    desc_txt = f"{width} {height} {fps}\nc 1 0 part0\np 0 0 part1\n".encode("ascii")

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if preview_dir is not None:
        (preview_dir / "part0").mkdir(parents=True, exist_ok=True)
        (preview_dir / "part1").mkdir(parents=True, exist_ok=True)
        (preview_dir / "desc.txt").write_bytes(desc_txt)

    def _add_stored_entry(zf: zipfile.ZipFile, arcname: str, payload: bytes) -> None:
        zinfo = zipfile.ZipInfo(filename=arcname, date_time=DET_ZIP_DATE)
        zinfo.compress_type = zipfile.ZIP_STORED
        zinfo.external_attr = 0o100644 << 16
        zf.writestr(zinfo, payload, compress_type=zipfile.ZIP_STORED)

    with zipfile.ZipFile(out_zip, mode="w", compression=zipfile.ZIP_STORED) as zf:
        _add_stored_entry(zf, "desc.txt", desc_txt)
        for idx, png_bytes in enumerate(part0_pngs):
            rel = f"part0/{idx:05d}.png"
            _add_stored_entry(zf, rel, png_bytes)
            if preview_dir is not None:
                (preview_dir / rel).write_bytes(png_bytes)
        for idx, png_bytes in enumerate(part1_pngs):
            rel = f"part1/{idx:05d}.png"
            _add_stored_entry(zf, rel, png_bytes)
            if preview_dir is not None:
                (preview_dir / rel).write_bytes(png_bytes)

    elapsed_s = round(time.perf_counter() - t0, 4)
    return {
        "out_zip": str(out_zip),
        "size_bytes": out_zip.stat().st_size,
        "resolution": f"{width}x{height}",
        "fps": fps,
        "part0_frames": intro_frames,
        "part1_frames": loop_frames,
        "total_frames": intro_frames + loop_frames,
        "zip_compression": "ZIP_STORED",
        "elapsed_seconds": elapsed_s,
    }


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate pure-Python 60fps FROST // HYPER-FORGE Android bootanimation.zip"
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output path for bootanimation.zip",
    )
    parser.add_argument("--width", type=int, default=720, help="Frame width in px (default: 720)")
    parser.add_argument("--height", type=int, default=1650, help="Frame height in px (default: 1650)")
    parser.add_argument("--fps", type=int, default=60, help="Playback framerate (default: 60)")
    parser.add_argument("--intro-frames", type=int, default=12, help="Frames in part0 intro (default: 12)")
    parser.add_argument("--loop-frames", type=int, default=16, help="Frames in part1 loop (default: 16)")
    parser.add_argument(
        "--preview-dir",
        type=Path,
        default=None,
        help="Optional directory to also write extracted desc.txt + PNG frames",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    meta = generate_bootanimation_zip(
        out_zip=args.out,
        width=args.width,
        height=args.height,
        fps=args.fps,
        intro_frames=args.intro_frames,
        loop_frames=args.loop_frames,
        preview_dir=args.preview_dir,
    )
    print(f"[FROST-BOOTANIM] Generated {json.dumps(meta)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
