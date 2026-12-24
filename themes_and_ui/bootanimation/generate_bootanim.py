#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pure-Python 60fps Kinetic Matte Boot Animation
Target: Xiaomi POCO C40 (frost), 720x1650 @ 60Hz

Generates a matte, high-contrast OLED dark Android bootanimation.zip using ONLY
Python stdlib (zlib, struct, math, zipfile) with analytic SDF anti-aliasing:
  - Pure #000000 matte OLED ground (zero glow, zero radial orbs, zero gradients)
  - Palette: #F5F5F5 crisp white + #262626 track + #EB0028 single OxygenOS red accent
  - Centerpiece: tactile kinetic mark — central solid red core surrounded by four
    weighted orbiting white geometric capsules that expand, rotate 90 deg, and snap
    into an interlocking architectural cross/diamond rhythm
  - Tightly kerned geometric lowercase 'frost' wordmark (#D4D4D8, WCAG AAA contrast)
  - Flat matte indeterminate progress bar underneath
  - desc.txt + part0/* + part1/* packed strictly with ZIP_STORED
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

# Restrained matte palette: neutral ground + white + 1 single OxygenOS red accent
PURE_BLACK = (0, 0, 0)          # #000000
CRISP_WHITE = (245, 245, 245)   # #F5F5F5
MUTED_WHITE = (212, 212, 216)   # #D4D4D8 (13.8:1 contrast on #000000)
SOFT_GRAY = (113, 113, 122)     # #71717A
TRACK_GRAY = (38, 38, 42)       # #26262A
OXYGEN_RED = (235, 0, 40)       # #EB0028


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def encode_rgb_png(
    width: int,
    height: int,
    raw_scanlines: bytearray | bytes,
    compress_level: int = 1,
) -> bytes:
    """Encodes pre-filtered RGB scanlines (filter byte 0x00 per row) into a valid PNG."""
    expected_len = height * (1 + width * 3)
    if len(raw_scanlines) != expected_len:
        raise ValueError(
            f"Scanline buffer mismatch: expected {expected_len}, got {len(raw_scanlines)}"
        )
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = zlib.compress(memoryview(raw_scanlines), compress_level)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _clamp01(x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x


def _ease_out_cubic(t: float) -> float:
    u = 1.0 - _clamp01(t)
    return 1.0 - u * u * u


def _ease_in_out_cubic(t: float) -> float:
    t = _clamp01(t)
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def _ease_out_back(t: float) -> float:
    t = _clamp01(t)
    c1 = 1.35
    c3 = c1 + 1.0
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 == edge0:
        return 0.0 if x < edge0 else 1.0
    t = _clamp01((x - edge0) / (edge1 - edge0))
    return t * t * (3.0 - 2.0 * t)


def _sd_capsule(px: float, py: float, ax: float, ay: float, bx: float, by: float, r: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = 0.0 if denom == 0.0 else _clamp01((pax * bax + pay * bay) / denom)
    return math.hypot(pax - bax * h, pay - bay * h) - r


def _sd_rounded_box(px: float, py: float, hx: float, hy: float, r: float) -> float:
    qx = abs(px) - (hx - r)
    qy = abs(py) - (hy - r)
    out_d = math.hypot(max(qx, 0.0), max(qy, 0.0))
    in_d = min(max(qx, qy), 0.0)
    return out_d + in_d - r


def _blend_pixel(frame: bytearray, off: int, rgb: Tuple[int, int, int], alpha: float) -> None:
    if alpha <= 0.002:
        return
    if alpha >= 0.998:
        frame[off] = rgb[0]
        frame[off + 1] = rgb[1]
        frame[off + 2] = rgb[2]
    else:
        inv = 1.0 - alpha
        frame[off] = int(frame[off] * inv + rgb[0] * alpha + 0.5)
        frame[off + 1] = int(frame[off + 1] * inv + rgb[1] * alpha + 0.5)
        frame[off + 2] = int(frame[off + 2] * inv + rgb[2] * alpha + 0.5)


def _draw_circle_sdf(
    frame: bytearray,
    stride: int,
    width: int,
    height: int,
    cx: float,
    cy: float,
    radius: float,
    rgb: Tuple[int, int, int],
    opacity: float = 1.0,
) -> None:
    if opacity <= 0.002 or radius <= 0.1:
        return
    px0 = max(0, int(math.floor(cx - radius - 2.0)))
    px1 = min(width - 1, int(math.ceil(cx + radius + 2.0)))
    py0 = max(0, int(math.floor(cy - radius - 2.0)))
    py1 = min(height - 1, int(math.ceil(cy + radius + 2.0)))
    for y in range(py0, py1 + 1):
        dy = (y + 0.5) - cy
        row_base = y * stride + 1
        for x in range(px0, px1 + 1):
            dx = (x + 0.5) - cx
            dist = math.hypot(dx, dy) - radius
            if dist <= 0.8:
                cov = (1.0 - _smoothstep(-0.75, 0.75, dist)) * opacity
                _blend_pixel(frame, row_base + x * 3, rgb, cov)


def _draw_capsule_sdf(
    frame: bytearray,
    stride: int,
    width: int,
    height: int,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    radius: float,
    rgb: Tuple[int, int, int],
    opacity: float = 1.0,
) -> None:
    if opacity <= 0.002 or radius <= 0.1:
        return
    px0 = max(0, int(math.floor(min(ax, bx) - radius - 2.0)))
    px1 = min(width - 1, int(math.ceil(max(ax, bx) + radius + 2.0)))
    py0 = max(0, int(math.floor(min(ay, by) - radius - 2.0)))
    py1 = min(height - 1, int(math.ceil(max(ay, by) + radius + 2.0)))
    for y in range(py0, py1 + 1):
        py = y + 0.5
        row_base = y * stride + 1
        for x in range(px0, px1 + 1):
            px = x + 0.5
            dist = _sd_capsule(px, py, ax, ay, bx, by, radius)
            if dist <= 0.8:
                cov = (1.0 - _smoothstep(-0.75, 0.75, dist)) * opacity
                _blend_pixel(frame, row_base + x * 3, rgb, cov)


def _draw_ring_frame_sdf(
    frame: bytearray,
    stride: int,
    width: int,
    height: int,
    cx: float,
    cy: float,
    half_size: float,
    corner_r: float,
    stroke_half: float,
    angle_rad: float,
    rgb: Tuple[int, int, int],
    opacity: float = 1.0,
) -> None:
    """Draws a crisp matte rotated rounded-square frame (architectural outline)."""
    if opacity <= 0.002 or half_size <= 1.0:
        return
    bound = half_size * 1.45 + stroke_half + 3.0
    px0 = max(0, int(math.floor(cx - bound)))
    px1 = min(width - 1, int(math.ceil(cx + bound)))
    py0 = max(0, int(math.floor(cy - bound)))
    py1 = min(height - 1, int(math.ceil(cy + bound)))
    ca, sa = math.cos(-angle_rad), math.sin(-angle_rad)

    for y in range(py0, py1 + 1):
        dy = (y + 0.5) - cy
        row_base = y * stride + 1
        for x in range(px0, px1 + 1):
            dx = (x + 0.5) - cx
            rx = dx * ca - dy * sa
            ry = dx * sa + dy * ca
            d_box = _sd_rounded_box(rx, ry, half_size, half_size, corner_r)
            d_stroke = abs(d_box) - stroke_half
            if d_stroke <= 0.8:
                cov = (1.0 - _smoothstep(-0.75, 0.75, d_stroke)) * opacity
                _blend_pixel(frame, row_base + x * 3, rgb, cov)


def _precompute_lowercase_frost(
    width: int,
    height: int,
    cy: float,
    x_height: float,
    stroke_r: float,
) -> List[Tuple[int, int, float]]:
    """
    Precomputes a clean, tightly kerned geometric sans lowercase 'frost' wordmark
    using analytic capsule & circular arc SDFs (no blocky bitmap font, no wide tracking).
    """
    # Baseline at cy + x_height*0.42, x-height top at cy - x_height*0.58
    base_y = cy + x_height * 0.42
    mid_y = base_y - x_height
    asc_y = base_y - x_height * 1.42

    # Advance widths and kerning for balanced geometric sans typography
    # Glyph definitions as (kind, params):
    #   'seg': (ax, ay, bx, by)
    #   'arc': (cx, cy, r, a0_deg, a1_deg)  # screen coords: 0=+x, 90=+y, -90=-y
    def sample_arc(acx: float, acy: float, ar: float, a0: float, a1: float, steps: int = 12) -> List[Tuple[float, float, float, float]]:
        pts = [
            (
                acx + ar * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
                acy + ar * math.sin(math.radians(a0 + (a1 - a0) * i / steps)),
            )
            for i in range(steps + 1)
        ]
        return [(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) for i in range(steps)]

    # Build glyphs in local x starting from 0, returning (segments, advance_w)
    h = x_height
    r_o = h * 0.48
    glyph_specs: List[Tuple[List[Tuple[float, float, float, float]], float]] = []

    # 'f': stem + top hook arc + crossbar
    f_x = h * 0.28
    f_hook_r = h * 0.24
    f_segs = [
        (f_x, asc_y + f_hook_r, f_x, base_y),
        (f_x - h * 0.24, mid_y + h * 0.04, f_x + h * 0.30, mid_y + h * 0.04),
    ] + sample_arc(f_x + f_hook_r, asc_y + f_hook_r, f_hook_r, 180.0, 275.0, 10)
    glyph_specs.append((f_segs, h * 0.66))

    # 'r': vertical stem + clean shoulder arc
    r_x = h * 0.14
    r_sh = h * 0.32
    r_segs = [
        (r_x, mid_y, r_x, base_y),
    ] + sample_arc(r_x + r_sh, mid_y + r_sh, r_sh, 180.0, 268.0, 10)
    glyph_specs.append((r_segs, h * 0.62))

    # 'o': clean geometric circle
    o_cx = r_o + h * 0.04
    o_cy = base_y - r_o
    o_segs = sample_arc(o_cx, o_cy, r_o, 0.0, 360.0, 24)
    glyph_specs.append((o_segs, r_o * 2.0 + h * 0.14))

    # 's': smooth double-curve geometric lowercase s
    s_w = h * 0.68
    s_cx = s_w * 0.5 + h * 0.04
    s_r = h * 0.25
    s_segs = (
        sample_arc(s_cx, mid_y + s_r, s_r, -25.0, -250.0, 12)
        + [(s_cx - s_r * 0.35, mid_y + s_r * 1.92, s_cx + s_r * 0.35, base_y - s_r * 1.92)]
        + sample_arc(s_cx, base_y - s_r, s_r, -70.0, 155.0, 12)
    )
    glyph_specs.append((s_segs, s_w + h * 0.12))

    # 't': stem + bottom hook + crossbar
    t_x = h * 0.26
    t_hr = h * 0.22
    t_segs = [
        (t_x, asc_y + h * 0.18, t_x, base_y - t_hr),
        (t_x - h * 0.22, mid_y + h * 0.04, t_x + h * 0.28, mid_y + h * 0.04),
    ] + sample_arc(t_x + t_hr, base_y - t_hr, t_hr, 180.0, 88.0, 10)
    glyph_specs.append((t_segs, h * 0.58))

    gap = h * 0.14
    total_w = sum(adv for _, adv in glyph_specs) + gap * (len(glyph_specs) - 1)
    cursor_x = (width - total_w) * 0.5

    all_segs: List[Tuple[float, float, float, float]] = []
    for segs, adv in glyph_specs:
        for ax, ay, bx, by in segs:
            all_segs.append((cursor_x + ax, ay, cursor_x + bx, by))
        cursor_x += adv + gap

    px0 = max(0, int(math.floor((width - total_w) * 0.5 - stroke_r - 3)))
    px1 = min(width - 1, int(math.ceil((width + total_w) * 0.5 + stroke_r + 3)))
    py0 = max(0, int(math.floor(asc_y - stroke_r - 3)))
    py1 = min(height - 1, int(math.ceil(base_y + stroke_r + 3)))

    pixels: List[Tuple[int, int, float]] = []
    for y in range(py0, py1 + 1):
        py = y + 0.5
        for x in range(px0, px1 + 1):
            px = x + 0.5
            best_d = 1e9
            for ax, ay, bx, by in all_segs:
                d = _sd_capsule(px, py, ax, ay, bx, by, stroke_r)
                if d < best_d:
                    best_d = d
            a = 1.0 - _smoothstep(-0.75, 0.75, best_d)
            if a > 0.005:
                pixels.append((x, y, a))
    return pixels


def generate_bootanimation_zip(
    out_zip: Path,
    width: int = 720,
    height: int = 1650,
    fps: int = 60,
    intro_frames: int = 24,
    loop_frames: int = 48,
    preview_dir: Optional[Path] = None,
) -> dict:
    """
    Synthesizes a matte, high-contrast 60fps Android bootanimation.zip
    (pure Python stdlib, ZIP_STORED, deterministic timestamps).
    """
    t0 = time.perf_counter()
    if width < 64 or height < 64:
        raise ValueError(f"Resolution too small for bootanimation: {width}x{height}")
    if intro_frames < 1 or loop_frames < 1:
        raise ValueError("intro_frames and loop_frames must be >= 1")

    stride = 1 + width * 3
    black_template = bytearray(height * stride)

    cx = width * 0.5
    cy = height * 0.445
    unit = min(width, height)

    # Geometric emblem dimensions
    core_r = unit * 0.028
    orbit_r_base = unit * 0.095
    petal_len_base = unit * 0.052
    petal_r = unit * 0.0145
    frame_half = unit * 0.145
    frame_corner = unit * 0.036
    frame_stroke = max(1.6, unit * 0.0026)

    # Flat matte progress pill dimensions
    bar_w = width * 0.34
    bar_x0 = (width - bar_w) * 0.5
    bar_x1 = bar_x0 + bar_w
    bar_cy = height * 0.615
    bar_r = max(2.8, unit * 0.0045)

    # Clean geometric lowercase 'frost' wordmark
    wordmark_pix = _precompute_lowercase_frost(
        width=width,
        height=height,
        cy=height * 0.672,
        x_height=max(16.0, unit * 0.030),
        stroke_r=max(1.6, unit * 0.0028),
    )

    def draw_kinetic_emblem(
        frame: bytearray,
        rot_rad: float,
        spread: float,
        petal_scale: float,
        frame_alpha: float,
        core_scale: float,
        opacity: float,
    ) -> None:
        # 1. Subtle matte architectural rounded-square outer frame (rotates counter-phase)
        if frame_alpha > 0.01:
            _draw_ring_frame_sdf(
                frame, stride, width, height,
                cx, cy,
                half_size=frame_half,
                corner_r=frame_corner,
                stroke_half=frame_stroke,
                angle_rad=-rot_rad * 0.5 + math.pi * 0.25,
                rgb=TRACK_GRAY,
                opacity=frame_alpha * opacity,
            )

        # 2. Four weighted matte white geometric capsules orbiting the crimson core
        r_orb = orbit_r_base * spread
        p_half = petal_len_base * 0.5 * petal_scale
        for k in range(4):
            ang = rot_rad + k * (math.pi * 0.5)
            # Capsule center lies on orbit circle, oriented tangentially for sleek kinetic flow
            px_c = cx + math.cos(ang) * r_orb
            py_c = cy + math.sin(ang) * r_orb
            tx = -math.sin(ang)
            ty = math.cos(ang)
            ax = px_c - tx * p_half
            ay = py_c - ty * p_half
            bx = px_c + tx * p_half
            by = py_c + ty * p_half
            # Alternate crisp white and subtle soft-white for tactile depth without gradients
            col = CRISP_WHITE if (k % 2 == 0) else MUTED_WHITE
            _draw_capsule_sdf(
                frame, stride, width, height,
                ax, ay, bx, by, petal_r, col, opacity=opacity,
            )

        # 3. Single deliberate brand accent: matte OxygenOS crimson core
        _draw_circle_sdf(
            frame, stride, width, height,
            cx, cy, core_r * core_scale, OXYGEN_RED, opacity=opacity,
        )

    def render_intro(idx: int, total: int) -> bytes:
        frame = bytearray(black_template)
        t = (idx + 1) / total
        ease = _ease_out_cubic(t)
        spring = _ease_out_back(t)

        draw_kinetic_emblem(
            frame=frame,
            rot_rad=(1.0 - ease) * (-math.pi * 0.5),
            spread=0.35 + 0.65 * spring,
            petal_scale=0.30 + 0.70 * ease,
            frame_alpha=_ease_out_cubic((t - 0.25) / 0.75),
            core_scale=spring,
            opacity=_clamp01(t * 1.6),
        )

        # Wordmark fades in cleanly once mark settles
        wm_alpha = _ease_out_cubic((t - 0.30) / 0.70)
        if wm_alpha > 0.01:
            for x, y, a in wordmark_pix:
                _blend_pixel(frame, y * stride + 1 + x * 3, MUTED_WHITE, a * wm_alpha)

        # Matte track fades in
        tr_alpha = _ease_out_cubic((t - 0.40) / 0.60)
        if tr_alpha > 0.01:
            _draw_capsule_sdf(
                frame, stride, width, height,
                bar_x0 + bar_r, bar_cy, bar_x1 - bar_r, bar_cy,
                bar_r, TRACK_GRAY, opacity=tr_alpha,
            )

        return encode_rgb_png(width, height, frame, compress_level=1)

    def render_loop(idx: int, total: int) -> bytes:
        frame = bytearray(black_template)
        t = idx / total

        # Two crisp 90-degree weighted quarter-turns per loop (total 180 deg = seamless symmetry)
        half_phase = (t * 2.0) % 1.0
        half_idx = int(t * 2.0)
        step_ease = _ease_in_out_cubic(half_phase)
        rot = (half_idx + step_ease) * (math.pi * 0.5)

        # Capsules smoothly expand outward mid-turn and snap back inward on settle
        breath = math.sin(half_phase * math.pi)
        spread = 1.0 + 0.16 * breath
        petal_scale = 1.0 + 0.22 * breath
        core_scale = 1.0 - 0.10 * breath

        draw_kinetic_emblem(
            frame=frame,
            rot_rad=rot,
            spread=spread,
            petal_scale=petal_scale,
            frame_alpha=1.0,
            core_scale=core_scale,
            opacity=1.0,
        )

        for x, y, a in wordmark_pix:
            _blend_pixel(frame, y * stride + 1 + x * 3, MUTED_WHITE, a)

        # Matte flat progress track + crisp white moving pill
        _draw_capsule_sdf(
            frame, stride, width, height,
            bar_x0 + bar_r, bar_cy, bar_x1 - bar_r, bar_cy,
            bar_r, TRACK_GRAY, opacity=1.0,
        )
        head = _ease_in_out_cubic(min(1.0, t * 1.25))
        tail = _ease_in_out_cubic(max(0.0, (t - 0.22) / 0.78))
        sx0 = bar_x0 + bar_w * tail + bar_r
        sx1 = bar_x0 + bar_w * head - bar_r
        if sx1 < sx0:
            mid = 0.5 * (sx0 + sx1)
            sx0 = sx1 = max(bar_x0 + bar_r, min(bar_x1 - bar_r, mid))
        _draw_capsule_sdf(
            frame, stride, width, height,
            sx0, bar_cy, sx1, bar_cy,
            bar_r, CRISP_WHITE, opacity=1.0,
        )

        return encode_rgb_png(width, height, frame, compress_level=1)

    part0_pngs = [render_intro(i, intro_frames) for i in range(intro_frames)]
    part1_pngs = [render_loop(i, loop_frames) for i in range(loop_frames)]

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
        description="Generate pure-Python 60fps matte kinetic Frost Android bootanimation.zip"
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
    parser.add_argument("--intro-frames", type=int, default=24, help="Frames in part0 intro (default: 24)")
    parser.add_argument("--loop-frames", type=int, default=48, help="Frames in part1 loop (default: 48)")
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
