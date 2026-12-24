#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pure-Python 60fps Flagship Minimalist Boot Animation
Target: Xiaomi POCO C40 (frost), 720x1650 @ 60Hz

Generates a flagship dark-mode Android bootanimation.zip in Pixel / OxygenOS
minimalist polish using ONLY Python stdlib (zlib, struct, math, zipfile) with
analytic SDF anti-aliasing and zero external dependencies:
  - Pure #000000 OLED black with subtle radial cryo-ambient halo behind emblem
  - Precision thin bezel ring with 6 crystalline 60-degree facets and dual
    smoothly orbiting light arcs
  - Anti-aliased Frost 'F' geometric monogram with subtle white->ice gradient
  - Material rounded pill progress bar with gradient head & soft bloom
  - Crisp anti-aliased vector-stroke 'F R O S T' wordmark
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

# Flagship OLED monochrome + cryo-ice palette
PURE_BLACK = (0, 0, 0)
PURE_WHITE = (246, 249, 255)
ICE_LIGHT = (186, 230, 253)     # #BAE6FD
ICE_CYAN = (125, 211, 252)      # #7DD3FC
ICE_DEEP = (56, 189, 248)       # #38BDF8
RING_MUTED = (34, 44, 58)       # #222C3A
FACET_MUTED = (54, 68, 86)      # #364456
TRACK_GRAY = (28, 33, 40)       # #1C2128
WORDMARK_GRAY = (118, 132, 152) # #768498

# Clean geometric vector-stroke glyphs in normalized [0..1] x [0..1] box
# Each glyph is a list of line segments (x0, y0, x1, y1) and arcs (cx, cy, rx, ry, a0, a1)
VECTOR_STROKES: Dict[str, List[Tuple[float, float, float, float]]] = {
    "F": [
        (0.15, 0.05, 0.15, 0.95),
        (0.15, 0.05, 0.85, 0.05),
        (0.15, 0.48, 0.72, 0.48),
    ],
    "R": [
        (0.15, 0.05, 0.15, 0.95),
        (0.15, 0.05, 0.68, 0.05),
        (0.68, 0.05, 0.85, 0.18),
        (0.85, 0.18, 0.85, 0.36),
        (0.85, 0.36, 0.68, 0.49),
        (0.68, 0.49, 0.15, 0.49),
        (0.50, 0.49, 0.86, 0.95),
    ],
    "O": [
        (0.32, 0.05, 0.68, 0.05),
        (0.68, 0.05, 0.86, 0.22),
        (0.86, 0.22, 0.86, 0.78),
        (0.86, 0.78, 0.68, 0.95),
        (0.68, 0.95, 0.32, 0.95),
        (0.32, 0.95, 0.14, 0.78),
        (0.14, 0.78, 0.14, 0.22),
        (0.14, 0.22, 0.32, 0.05),
    ],
    "S": [
        (0.82, 0.16, 0.68, 0.05),
        (0.68, 0.05, 0.32, 0.05),
        (0.32, 0.05, 0.16, 0.18),
        (0.16, 0.18, 0.16, 0.35),
        (0.16, 0.35, 0.30, 0.46),
        (0.30, 0.46, 0.70, 0.54),
        (0.70, 0.54, 0.84, 0.66),
        (0.84, 0.66, 0.84, 0.82),
        (0.84, 0.82, 0.68, 0.95),
        (0.68, 0.95, 0.32, 0.95),
        (0.32, 0.95, 0.16, 0.84),
    ],
    "T": [
        (0.08, 0.05, 0.92, 0.05),
        (0.50, 0.05, 0.50, 0.95),
    ],
}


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


def _lerp_rgb(
    c0: Tuple[int, int, int],
    c1: Tuple[int, int, int],
    t: float,
) -> Tuple[int, int, int]:
    t = _clamp01(t)
    return (
        int(c0[0] + (c1[0] - c0[0]) * t + 0.5),
        int(c0[1] + (c1[1] - c0[1]) * t + 0.5),
        int(c0[2] + (c1[2] - c0[2]) * t + 0.5),
    )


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


def _add_pixel(frame: bytearray, off: int, r: int, g: int, b: int) -> None:
    nr = frame[off] + r
    ng = frame[off + 1] + g
    nb = frame[off + 2] + b
    frame[off] = 255 if nr > 255 else nr
    frame[off + 1] = 255 if ng > 255 else ng
    frame[off + 2] = 255 if nb > 255 else nb


def _precompute_ambient_glow(
    width: int,
    height: int,
    cx: float,
    cy: float,
    radius: float,
) -> List[Tuple[int, int, int, int, int]]:
    """Precomputes a subtle, band-free OLED radial ambient glow behind the emblem."""
    r_int = int(math.ceil(radius))
    x0 = max(0, int(cx) - r_int)
    x1 = min(width - 1, int(cx) + r_int)
    y0 = max(0, int(cy) - r_int)
    y1 = min(height - 1, int(cy) + r_int)
    inv_r = 1.0 / max(1.0, radius)

    glow: List[Tuple[int, int, int, int, int]] = []
    for y in range(y0, y1 + 1):
        dy = (y + 0.5) - cy
        dy2 = dy * dy
        for x in range(x0, x1 + 1):
            dx = (x + 0.5) - cx
            d = math.sqrt(dx * dx + dy2) * inv_r
            if d >= 1.0:
                continue
            # Smooth Gaussian-like falloff, subtle max luminance (~22)
            fall = (1.0 - d) ** 2.6
            r = int(8.0 * fall + 0.5)
            g = int(20.0 * fall + 0.5)
            b = int(34.0 * fall + 0.5)
            if r or g or b:
                glow.append((x, y, r, g, b))
    return glow


def _precompute_ring_and_facets(
    width: int,
    height: int,
    cx: float,
    cy: float,
    r_ring: float,
) -> Tuple[
    List[Tuple[int, int, float, float]],  # ring pixels: (x, y, alpha, angle_rad)
    List[Tuple[int, int, float, int]],    # facet pixels: (x, y, alpha, facet_idx 0..5)
]:
    """
    Precomputes the precision orbital bezel ring and 6 crystalline 60-degree
    diamond/tick facets around the emblem.
    """
    ring_half_w = max(1.3, r_ring * 0.018)
    inner_tick = r_ring * 0.875
    outer_tick = r_ring * 0.945
    tick_r = max(1.2, r_ring * 0.015)

    # Precompute 6 facet segments at 60-degree intervals (starting at -90 deg / top)
    facets = []
    for k in range(6):
        ang = math.radians(-90.0 + k * 60.0)
        ca, sa = math.cos(ang), math.sin(ang)
        facets.append((k, ca * inner_tick, sa * inner_tick, ca * outer_tick, sa * outer_tick))

    pad = int(math.ceil(r_ring + ring_half_w)) + 4
    x0 = max(0, int(cx) - pad)
    x1 = min(width - 1, int(cx) + pad)
    y0 = max(0, int(cy) - pad)
    y1 = min(height - 1, int(cy) + pad)

    ring_pix: List[Tuple[int, int, float, float]] = []
    facet_pix: List[Tuple[int, int, float, int]] = []

    r_min = r_ring - ring_half_w - 1.5
    r_max = r_ring + ring_half_w + 1.5
    f_min = inner_tick - tick_r - 1.5
    f_max = outer_tick + tick_r + 1.5

    for y in range(y0, y1 + 1):
        dy = (y + 0.5) - cy
        dy2 = dy * dy
        for x in range(x0, x1 + 1):
            dx = (x + 0.5) - cx
            dist = math.sqrt(dx * dx + dy2)

            if r_min <= dist <= r_max:
                d_ring = abs(dist - r_ring) - ring_half_w
                a_ring = 1.0 - _smoothstep(-0.75, 0.75, d_ring)
                if a_ring > 0.005:
                    ang = math.atan2(dy, dx)
                    ring_pix.append((x, y, a_ring, ang))

            if f_min <= dist <= f_max:
                best_a = 0.0
                best_k = 0
                for k, ax, ay, bx, by in facets:
                    d_f = _sd_capsule(dx, dy, ax, ay, bx, by, tick_r)
                    af = 1.0 - _smoothstep(-0.75, 0.75, d_f)
                    if af > best_a:
                        best_a = af
                        best_k = k
                if best_a > 0.005:
                    facet_pix.append((x, y, best_a, best_k))

    return ring_pix, facet_pix


def _precompute_emblem_pixels(
    width: int,
    height: int,
    cx: float,
    cy: float,
    size: float,
) -> List[Tuple[int, int, float, Tuple[int, int, int]]]:
    """
    Precomputes the layered geometric Frost 'F' monogram with subtle vertical
    white->ice-silver gradient and a crisp frost-cyan accent bar + diamond dot.
    """
    stroke_r = size * 0.145
    x_left = -size * 0.36
    x_top_right = size * 0.44
    x_mid_right = size * 0.26
    y_top = -size * 0.62
    y_bot = size * 0.62
    y_mid = size * 0.03

    pad = int(math.ceil(size * 0.95)) + 4
    x0 = max(0, int(cx) - pad)
    x1 = min(width - 1, int(cx) + pad)
    y0 = max(0, int(cy) - pad)
    y1 = min(height - 1, int(cy) + pad)

    pixels: List[Tuple[int, int, float, Tuple[int, int, int]]] = []
    for y in range(y0, y1 + 1):
        dy = (y + 0.5) - cy
        v_grad = _clamp01((dy - y_top) / max(1.0, y_bot - y_top))
        stem_rgb = _lerp_rgb(PURE_WHITE, ICE_LIGHT, v_grad * 0.35)
        for x in range(x0, x1 + 1):
            dx = (x + 0.5) - cx

            d_stem = _sd_capsule(dx, dy, x_left, y_top, x_left, y_bot, stroke_r)
            d_top = _sd_capsule(dx, dy, x_left, y_top, x_top_right, y_top, stroke_r)
            d_mid = _sd_capsule(dx, dy, x_left + stroke_r * 2.15, y_mid, x_mid_right, y_mid, stroke_r * 0.92)

            d_white = min(d_stem, d_top)
            a_white = 1.0 - _smoothstep(-0.75, 0.75, d_white)
            a_accent = 1.0 - _smoothstep(-0.75, 0.75, d_mid)

            alpha = max(a_white, a_accent)
            if alpha <= 0.005:
                continue
            if a_accent > a_white:
                h_grad = _clamp01((dx - x_left) / max(1.0, x_mid_right - x_left))
                rgb = _lerp_rgb(ICE_CYAN, ICE_DEEP, h_grad * 0.45)
            else:
                rgb = stem_rgb
            pixels.append((x, y, alpha, rgb))
    return pixels


def _precompute_wordmark_pixels(
    width: int,
    height: int,
    text: str,
    cy: float,
    char_h: float,
    tracking: float,
    stroke_r: float,
) -> List[Tuple[int, int, float]]:
    """Precomputes anti-aliased thin geometric vector-stroke wordmark pixels."""
    char_w = char_h * 0.68
    total_w = len(text) * char_w + max(0, len(text) - 1) * tracking
    start_x = (width - total_w) * 0.5
    top_y = cy - char_h * 0.5

    segs: List[Tuple[float, float, float, float]] = []
    for idx, ch in enumerate(text):
        gx = start_x + idx * (char_w + tracking)
        for sx0, sy0, sx1, sy1 in VECTOR_STROKES.get(ch, ()):
            segs.append((
                gx + sx0 * char_w,
                top_y + sy0 * char_h,
                gx + sx1 * char_w,
                top_y + sy1 * char_h,
            ))

    px0 = max(0, int(math.floor(start_x - stroke_r - 2)))
    px1 = min(width - 1, int(math.ceil(start_x + total_w + stroke_r + 2)))
    py0 = max(0, int(math.floor(top_y - stroke_r - 2)))
    py1 = min(height - 1, int(math.ceil(top_y + char_h + stroke_r + 2)))

    pixels: List[Tuple[int, int, float]] = []
    for y in range(py0, py1 + 1):
        py = y + 0.5
        for x in range(px0, px1 + 1):
            px = x + 0.5
            best_d = 1e9
            for ax, ay, bx, by in segs:
                d = _sd_capsule(px, py, ax, ay, bx, by, stroke_r)
                if d < best_d:
                    best_d = d
            a = 1.0 - _smoothstep(-0.75, 0.75, best_d)
            if a > 0.005:
                pixels.append((x, y, a))
    return pixels


def _draw_gradient_pill_sdf(
    frame: bytearray,
    stride: int,
    width: int,
    height: int,
    x0: float,
    x1: float,
    cy: float,
    radius: float,
    c_left: Tuple[int, int, int],
    c_right: Tuple[int, int, int],
    opacity: float = 1.0,
    with_bloom: bool = False,
) -> None:
    """Draws an anti-aliased horizontal capsule with optional gradient and soft bloom."""
    if opacity <= 0.002 or x1 <= x0:
        return
    ax = x0 + radius
    bx = x1 - radius
    if bx < ax:
        mid = 0.5 * (x0 + x1)
        ax = bx = mid

    bloom_pad = radius * 3.5 if with_bloom else 2.0
    px0 = max(0, int(math.floor(x0 - bloom_pad)))
    px1 = min(width - 1, int(math.ceil(x1 + bloom_pad)))
    py0 = max(0, int(math.floor(cy - radius - bloom_pad)))
    py1 = min(height - 1, int(math.ceil(cy + radius + bloom_pad)))
    span = max(1.0, x1 - x0)

    for y in range(py0, py1 + 1):
        dy = (y + 0.5) - cy
        row_base = y * stride + 1
        for x in range(px0, px1 + 1):
            px = x + 0.5
            cx_c = ax if px < ax else (bx if px > bx else px)
            dist = math.hypot(px - cx_c, dy) - radius
            off = row_base + x * 3

            if with_bloom and dist > 0.0 and dist < bloom_pad:
                bf = ((1.0 - dist / bloom_pad) ** 2.4) * 0.28 * opacity
                _add_pixel(frame, off, int(70 * bf), int(165 * bf), int(235 * bf))

            if dist <= 0.8:
                cov = (1.0 - _smoothstep(-0.75, 0.75, dist)) * opacity
                if cov > 0.002:
                    frac = _clamp01((px - x0) / span)
                    rgb = _lerp_rgb(c_left, c_right, frac)
                    _blend_pixel(frame, off, rgb, cov)


def _angular_dist(a: float, b: float) -> float:
    d = (a - b + math.pi) % (2.0 * math.pi) - math.pi
    return abs(d)


def generate_bootanimation_zip(
    out_zip: Path,
    width: int = 720,
    height: int = 1650,
    fps: int = 60,
    intro_frames: int = 24,
    loop_frames: int = 40,
    preview_dir: Optional[Path] = None,
) -> dict:
    """
    Synthesizes a flagship minimalist dark-mode 60fps Android bootanimation.zip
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
    r_ring = min(width, height) * 0.165
    emblem_size = r_ring * 0.62

    ambient_glow = _precompute_ambient_glow(width, height, cx, cy, r_ring * 1.95)
    ring_pix, facet_pix = _precompute_ring_and_facets(width, height, cx, cy, r_ring)
    emblem_full = _precompute_emblem_pixels(width, height, cx, cy, emblem_size)

    # Material horizontal pill progress bar geometry
    bar_w = width * 0.36
    bar_x0 = (width - bar_w) * 0.5
    bar_x1 = bar_x0 + bar_w
    bar_cy = height * 0.615
    bar_radius = max(3.0, min(width, height) * 0.0052)

    # Clean geometric vector wordmark below the pill bar
    wordmark_pix = _precompute_wordmark_pixels(
        width=width,
        height=height,
        text="FROST",
        cy=height * 0.665,
        char_h=max(14.0, min(width, height) * 0.024),
        tracking=max(6.0, min(width, height) * 0.018),
        stroke_r=max(1.05, min(width, height) * 0.0018),
    )

    facet_angles = [math.radians(-90.0 + k * 60.0) for k in range(6)]

    def stamp_scene(
        frame: bytearray,
        emblem_pix: List[Tuple[int, int, float, Tuple[int, int, int]]],
        emblem_alpha: float,
        ring_alpha: float,
        orbit_angle: float,
        glow_scale: float,
        wordmark_alpha: float,
    ) -> None:
        # 1. Subtle radial ambient glow
        if glow_scale > 0.01:
            for x, y, r, g, b in ambient_glow:
                off = y * stride + 1 + x * 3
                frame[off] = int(r * glow_scale + 0.5)
                frame[off + 1] = int(g * glow_scale + 0.5)
                frame[off + 2] = int(b * glow_scale + 0.5)

        # 2. Precision orbital ring with dual opposing light arcs
        if ring_alpha > 0.01:
            opp_angle = orbit_angle + math.pi
            for x, y, a, ang in ring_pix:
                d1 = _angular_dist(ang, orbit_angle)
                d2 = _angular_dist(ang, opp_angle)
                arc1 = max(0.0, 1.0 - d1 / 0.85) ** 2.0
                arc2 = max(0.0, 1.0 - d2 / 0.55) ** 2.2
                rgb = _lerp_rgb(RING_MUTED, ICE_CYAN, arc1 * 0.9)
                rgb = _lerp_rgb(rgb, PURE_WHITE, max(arc1 * arc1 * 0.75, arc2 * 0.55))
                _blend_pixel(frame, y * stride + 1 + x * 3, rgb, a * ring_alpha)

            # 3. 6 crystalline bezel facets that shimmer when orbital light passes
            facet_colors = []
            for fa in facet_angles:
                d1 = _angular_dist(fa, orbit_angle)
                d2 = _angular_dist(fa, opp_angle)
                hl = max(max(0.0, 1.0 - d1 / 0.75) ** 1.8, max(0.0, 1.0 - d2 / 0.55) ** 2.0 * 0.65)
                facet_colors.append(_lerp_rgb(FACET_MUTED, PURE_WHITE, hl))

            for x, y, a, k in facet_pix:
                _blend_pixel(frame, y * stride + 1 + x * 3, facet_colors[k], a * ring_alpha)

        # 4. Crisp layered Frost monogram
        if emblem_alpha > 0.01:
            for x, y, a, rgb in emblem_pix:
                _blend_pixel(frame, y * stride + 1 + x * 3, rgb, a * emblem_alpha)

        # 5. Subtle wide-tracked vector wordmark
        if wordmark_alpha > 0.01:
            for x, y, a in wordmark_pix:
                _blend_pixel(frame, y * stride + 1 + x * 3, WORDMARK_GRAY, a * wordmark_alpha)

    def render_intro(idx: int, total: int) -> bytes:
        frame = bytearray(black_template)
        t = (idx + 1) / total
        ease = _ease_out_cubic(t)

        scale = 0.88 + 0.12 * ease
        pix = emblem_full if abs(scale - 1.0) < 0.003 else _precompute_emblem_pixels(
            width, height, cx, cy, emblem_size * scale
        )
        orbit = -math.pi * 0.5 + (ease - 1.0) * 1.1

        stamp_scene(
            frame=frame,
            emblem_pix=pix,
            emblem_alpha=_clamp01(t * 1.45),
            ring_alpha=_ease_out_cubic((t - 0.15) / 0.85),
            orbit_angle=orbit,
            glow_scale=ease,
            wordmark_alpha=_ease_out_cubic((t - 0.35) / 0.65),
        )

        track_alpha = _ease_out_cubic((t - 0.30) / 0.70)
        if track_alpha > 0.01:
            _draw_gradient_pill_sdf(
                frame, stride, width, height,
                bar_x0, bar_x1, bar_cy, bar_radius,
                TRACK_GRAY, TRACK_GRAY, opacity=track_alpha,
            )
            lead_t = _ease_out_cubic((t - 0.55) / 0.45)
            if lead_t > 0.01:
                pill_len = max(bar_radius * 2.0, bar_w * 0.24 * lead_t)
                _draw_gradient_pill_sdf(
                    frame, stride, width, height,
                    bar_x0, bar_x0 + pill_len, bar_cy, bar_radius,
                    ICE_DEEP, PURE_WHITE, opacity=lead_t, with_bloom=True,
                )

        return encode_rgb_png(width, height, frame, compress_level=1)

    def render_loop(idx: int, total: int) -> bytes:
        frame = bytearray(black_template)
        local_t = idx / total
        orbit = -math.pi * 0.5 + local_t * 2.0 * math.pi
        glow_pulse = 0.88 + 0.12 * math.sin(local_t * 2.0 * math.pi)

        stamp_scene(
            frame=frame,
            emblem_pix=emblem_full,
            emblem_alpha=1.0,
            ring_alpha=1.0,
            orbit_angle=orbit,
            glow_scale=glow_pulse,
            wordmark_alpha=1.0,
        )

        _draw_gradient_pill_sdf(
            frame, stride, width, height,
            bar_x0, bar_x1, bar_cy, bar_radius,
            TRACK_GRAY, TRACK_GRAY, opacity=1.0,
        )

        head_frac = _ease_in_out_cubic(min(1.0, local_t * 1.25))
        tail_frac = _ease_in_out_cubic(max(0.0, (local_t - 0.20) / 0.80))
        seg_x0 = bar_x0 + bar_w * tail_frac
        seg_x1 = bar_x0 + bar_w * head_frac
        if seg_x1 - seg_x0 < bar_radius * 2.0:
            mid = 0.5 * (seg_x0 + seg_x1)
            seg_x0 = max(bar_x0, mid - bar_radius)
            seg_x1 = min(bar_x1, mid + bar_radius)

        _draw_gradient_pill_sdf(
            frame, stride, width, height,
            seg_x0, seg_x1, bar_cy, bar_radius,
            ICE_DEEP, PURE_WHITE, opacity=1.0, with_bloom=True,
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
        description="Generate pure-Python 60fps flagship minimalist Frost Android bootanimation.zip"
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
    parser.add_argument("--loop-frames", type=int, default=40, help="Frames in part1 loop (default: 40)")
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
