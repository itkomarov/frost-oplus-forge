#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pure-Python 60fps Boot Animation Generator
Target: Xiaomi POCO C40 (frost), 720x1650 @ 60Hz

Generates a clean, industrial dark-mode Android bootanimation.zip using ONLY
Python stdlib (zlib, struct, math, zipfile) with analytic SDF anti-aliasing:
  - Pure #000000 matte OLED ground (zero glow, zero radial orbs, zero gradients)
  - Centerpiece: sculpted 3-plane beveled geometric 'F' monogram with precision
    negative-space seams in flat matte tones (#FFFFFF, #CFD4DC, #8E95A0)
  - part0/ : Three beveled planes slide along their geometric axes and lock in
  - part1/ : Crisp matte white Material indeterminate progress pill + subtle
    diagonal specular sweep across the monogram facets
  - Bottom lockup: authentic AOSP/Pixel-style 'powered by android' with Android
    head mark (#9AA0A6 / #3DDC84)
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
from typing import List, Optional, Sequence, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DET_ZIP_DATE = (2026, 1, 1, 0, 0, 0)

# Matte industrial monochrome palette + authentic Android green head accent
PURE_BLACK = (0, 0, 0)           # #000000
FACET_BRIGHT = (250, 250, 252)   # #FAFAFC
FACET_MID = (206, 211, 219)      # #CED3DB
FACET_SHADOW = (142, 149, 160)   # #8E95A0
TRACK_GRAY = (32, 33, 36)        # #202124
FOOTER_GRAY = (154, 160, 166)    # #9AA0A6 (7.9:1 on #000000, WCAG AAA)
ANDROID_GREEN = (61, 220, 132)   # #3DDC84 (official Android 12+ brand green)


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


def _sd_convex_poly(px: float, py: float, verts: Sequence[Tuple[float, float]]) -> float:
    """
    Exact signed distance to a clockwise convex polygon (in screen coords +x right, +y down).
    Negative inside, positive outside.
    """
    n = len(verts)
    d2_min = 1e18
    max_edge_d = -1e18
    for i in range(n):
        ax, ay = verts[i]
        bx, by = verts[(i + 1) % n]
        ex, ey = bx - ax, by - ay
        el2 = ex * ex + ey * ey
        if el2 <= 1e-12:
            continue
        el = math.sqrt(el2)
        # Outward unit normal for clockwise polygon in screen coords (+y down):
        # edge (ex, ey) -> inward is (-ey, ex), outward is (ey, -ex)
        nx, ny = ey / el, -ex / el
        edge_d = (px - ax) * nx + (py - ay) * ny
        if edge_d > max_edge_d:
            max_edge_d = edge_d
        # Closest point on segment
        t = _clamp01(((px - ax) * ex + (py - ay) * ey) / el2)
        dx = px - (ax + ex * t)
        dy = py - (ay + ey * t)
        d2 = dx * dx + dy * dy
        if d2 < d2_min:
            d2_min = d2
    return -math.sqrt(d2_min) if max_edge_d <= 0.0 else math.sqrt(d2_min)


def _sd_capsule(px: float, py: float, ax: float, ay: float, bx: float, by: float, r: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = 0.0 if denom == 0.0 else _clamp01((pax * bax + pay * bay) / denom)
    return math.hypot(pax - bax * h, pay - bay * h) - r


def _sd_box(px: float, py: float, cx: float, cy: float, hx: float, hy: float) -> float:
    dx = abs(px - cx) - hx
    dy = abs(py - cy) - hy
    return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0)


def _precompute_poly_pixels(
    width: int,
    height: int,
    verts: Sequence[Tuple[float, float]],
    cx: float,
    cy: float,
) -> List[Tuple[int, int, float, float]]:
    """
    Precomputes anti-aliased pixels of a convex polygon with exact SDF edges.
    Returns (x, y, alpha, diag_coord) where diag_coord is normalized diagonal position
    for subtle specular sweep.
    """
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    px0 = max(0, int(math.floor(min(xs) - 2)))
    px1 = min(width - 1, int(math.ceil(max(xs) + 2)))
    py0 = max(0, int(math.floor(min(ys) - 2)))
    py1 = min(height - 1, int(math.ceil(max(ys) + 2)))

    out: List[Tuple[int, int, float, float]] = []
    for y in range(py0, py1 + 1):
        py = y + 0.5
        for x in range(px0, px1 + 1):
            px = x + 0.5
            d = _sd_convex_poly(px, py, verts)
            if d <= 0.85:
                a = 1.0 - _smoothstep(-0.7, 0.7, d)
                if a > 0.005:
                    diag = ((px - cx) + (py - cy))
                    out.append((x, y, a, diag))
    return out


def _build_frost_facets(cx: float, cy: float, s: float) -> List[Tuple[List[Tuple[float, float]], Tuple[int, int, int]]]:
    """
    Constructs a sculpted 3-plane architectural 'F' monogram (clockwise screen coords)
    with sharp 45-degree beveled cuts and crisp negative-space precision seams.
    All coordinates are scaled by `s` (half-height ~ 1.0*s).
    """
    gap = 0.055 * s  # Clean precision negative-space seam between planes

    # Plane 1 (Top cantilevered wing — brightest matte white):
    # Spans full width at top, with crisp 45-deg bevel at right end and 45-deg miter at left
    top_wing = [
        (cx - 0.56 * s, cy - 0.86 * s),
        (cx + 0.64 * s, cy - 0.86 * s),
        (cx + 0.44 * s, cy - 0.52 * s),
        (cx - 0.22 * s, cy - 0.52 * s),
    ]

    # Plane 2 (Main vertical architectural pillar — mid silver-white):
    # Starts just below the 45-deg seam from the top wing, drops cleanly with 45-deg chamfered foot
    pillar = [
        (cx - 0.56 * s, cy - 0.86 * s + gap * 1.45),
        (cx - 0.22 * s - gap * 0.35, cy - 0.52 * s + gap * 0.9),
        (cx - 0.22 * s - gap * 0.35, cy + 0.62 * s),
        (cx - 0.56 * s, cy + 0.88 * s),
    ]

    # Plane 3 (Mid cantilevered crossbar — deeper matte slate-silver):
    # Separated cleanly from pillar by precision gap, angled 45-deg tips on both ends
    mid_bar = [
        (cx - 0.22 * s + gap * 1.15, cy - 0.14 * s),
        (cx + 0.42 * s, cy - 0.14 * s),
        (cx + 0.24 * s, cy + 0.17 * s),
        (cx - 0.22 * s + gap * 1.15, cy + 0.17 * s),
    ]

    return [
        (top_wing, FACET_BRIGHT),
        (pillar, FACET_MID),
        (mid_bar, FACET_SHADOW),
    ]


def _precompute_android_head(
    width: int,
    height: int,
    cx: float,
    cy: float,
    radius: float,
) -> List[Tuple[int, int, float]]:
    """
    Precomputes the authentic minimalist Android robot head silhouette
    (semicircle dome + two 30-deg antennae + two cutout eyes) via analytic SDF.
    """
    pad = int(math.ceil(radius * 1.65)) + 3
    px0 = max(0, int(cx) - pad)
    px1 = min(width - 1, int(cx) + pad)
    py0 = max(0, int(cy) - pad)
    py1 = min(height - 1, int(cy) + pad)

    ant_r = max(1.0, radius * 0.085)
    eye_r = max(1.1, radius * 0.095)
    eye_x = radius * 0.43
    eye_y = -radius * 0.42

    # Antenna endpoints (left and right at +-30 deg from vertical)
    a_rad = math.radians(30.0)
    sa, ca = math.sin(a_rad), math.cos(a_rad)
    ant_in = radius * 0.78
    ant_out = radius * 1.38
    ant_l = (-sa * ant_in, -ca * ant_in, -sa * ant_out, -ca * ant_out)
    ant_r_seg = (sa * ant_in, -ca * ant_in, sa * ant_out, -ca * ant_out)

    pixels: List[Tuple[int, int, float]] = []
    for y in range(py0, py1 + 1):
        dy = (y + 0.5) - cy
        for x in range(px0, px1 + 1):
            dx = (x + 0.5) - cx
            # Semicircle dome: inside circle AND dy <= 0
            d_dome = max(math.hypot(dx, dy) - radius, dy)
            # Antennae
            d_al = _sd_capsule(dx, dy, *ant_l, ant_r)
            d_ar = _sd_capsule(dx, dy, *ant_r_seg, ant_r)
            d_body = min(d_dome, d_al, d_ar)

            # Subtract two eyes
            d_el = math.hypot(dx + eye_x, dy - eye_y) - eye_r
            d_er = math.hypot(dx - eye_x, dy - eye_y) - eye_r
            d_final = max(d_body, -min(d_el, d_er))

            if d_final <= 0.85:
                a = 1.0 - _smoothstep(-0.65, 0.65, d_final)
                if a > 0.005:
                    pixels.append((x, y, a))
    return pixels


def _precompute_android_wordmark(
    width: int,
    height: int,
    cx: float,
    baseline_y: float,
    x_h: float,
) -> List[Tuple[int, int, float]]:
    """
    Precomputes crisp, flat-terminal geometric sans 'android' wordmark
    using exact analytic primitives (rings, rectangles, arcs — zero jagged polylines).
    """
    st = max(1.4, x_h * 0.145)  # Stroke thickness
    half_st = st * 0.5
    r_bowl = x_h * 0.50
    bowl_cy = baseline_y - r_bowl

    # Each glyph is a callable sdf(px, py) -> float in local coordinates [0..adv]
    def make_glyphs():
        g_list = []

        # 'a': circular ring + right vertical stem
        def sdf_a(px: float, py: float) -> float:
            d_ring = abs(math.hypot(px - r_bowl, py - bowl_cy) - (r_bowl - half_st)) - half_st
            d_stem = _sd_box(px, py, r_bowl * 2.0 - half_st, bowl_cy, half_st, r_bowl)
            return min(d_ring, d_stem)
        g_list.append((sdf_a, r_bowl * 2.0))

        # 'n': left stem + upper arch + right stem
        nw = x_h * 0.84
        nr = (nw - st) * 0.5
        n_acy = baseline_y - x_h + nr + half_st
        def sdf_n(px: float, py: float) -> float:
            d_l = _sd_box(px, py, half_st, bowl_cy, half_st, r_bowl)
            d_r = _sd_box(px, py, nw - half_st, (n_acy + baseline_y) * 0.5, half_st, (baseline_y - n_acy) * 0.5)
            d_arc = max(abs(math.hypot(px - nw * 0.5, py - n_acy) - nr) - half_st, py - n_acy)
            return min(d_l, d_r, d_arc)
        g_list.append((sdf_n, nw))

        # 'd': circular ring + right tall ascender stem
        asc_h = x_h * 1.42
        def sdf_d(px: float, py: float) -> float:
            d_ring = abs(math.hypot(px - r_bowl, py - bowl_cy) - (r_bowl - half_st)) - half_st
            d_stem = _sd_box(px, py, r_bowl * 2.0 - half_st, baseline_y - asc_h * 0.5, half_st, asc_h * 0.5)
            return min(d_ring, d_stem)
        g_list.append((sdf_d, r_bowl * 2.0))

        # 'r': left stem + top-left quarter arch
        rw = x_h * 0.56
        rr = rw - half_st
        r_acy = baseline_y - x_h + rr + half_st
        def sdf_r(px: float, py: float) -> float:
            d_l = _sd_box(px, py, half_st, bowl_cy, half_st, r_bowl)
            d_arc = max(
                abs(math.hypot(px - (half_st + rr), py - r_acy) - rr) - half_st,
                py - r_acy,
                px - (half_st + rr + half_st),
            )
            return min(d_l, d_arc)
        g_list.append((sdf_r, rw))

        # 'o': clean circular ring
        def sdf_o(px: float, py: float) -> float:
            return abs(math.hypot(px - r_bowl, py - bowl_cy) - (r_bowl - half_st)) - half_st
        g_list.append((sdf_o, r_bowl * 2.0))

        # 'i': vertical stem + round dot
        iw = st * 1.25
        def sdf_i(px: float, py: float) -> float:
            d_s = _sd_box(px, py, iw * 0.5, bowl_cy, half_st, r_bowl)
            d_dot = math.hypot(px - iw * 0.5, py - (baseline_y - x_h * 1.26)) - half_st * 1.12
            return min(d_s, d_dot)
        g_list.append((sdf_i, iw))

        # 'd': reuse
        g_list.append((sdf_d, r_bowl * 2.0))
        return g_list

    glyphs = make_glyphs()
    gap = x_h * 0.16
    total_w = sum(adv for _, adv in glyphs) + gap * (len(glyphs) - 1)
    start_x = cx - total_w * 0.5

    pixels: List[Tuple[int, int, float]] = []
    cursor_x = start_x
    for sdf_fn, adv in glyphs:
        px0 = max(0, int(math.floor(cursor_x - 2)))
        px1 = min(width - 1, int(math.ceil(cursor_x + adv + 2)))
        py0 = max(0, int(math.floor(baseline_y - x_h * 1.52)))
        py1 = min(height - 1, int(math.ceil(baseline_y + 2)))
        for y in range(py0, py1 + 1):
            py = y + 0.5
            for x in range(px0, px1 + 1):
                lx = (x + 0.5) - cursor_x
                d = sdf_fn(lx, py)
                if d <= 0.85:
                    a = 1.0 - _smoothstep(-0.65, 0.65, d)
                    if a > 0.005:
                        pixels.append((x, y, a))
        cursor_x += adv + gap

    return pixels


def _draw_pill_sdf(
    frame: bytearray,
    stride: int,
    width: int,
    height: int,
    x0: float,
    x1: float,
    cy: float,
    radius: float,
    rgb: Tuple[int, int, int],
    opacity: float = 1.0,
) -> None:
    if opacity <= 0.002 or x1 <= x0:
        return
    ax = x0 + radius
    bx = x1 - radius
    if bx < ax:
        mid = 0.5 * (x0 + x1)
        ax = bx = mid

    px0 = max(0, int(math.floor(x0 - 2.0)))
    px1 = min(width - 1, int(math.ceil(x1 + 2.0)))
    py0 = max(0, int(math.floor(cy - radius - 2.0)))
    py1 = min(height - 1, int(math.ceil(cy + radius + 2.0)))

    for y in range(py0, py1 + 1):
        dy = (y + 0.5) - cy
        row_base = y * stride + 1
        for x in range(px0, px1 + 1):
            px = x + 0.5
            cx_c = ax if px < ax else (bx if px > bx else px)
            dist = math.hypot(px - cx_c, dy) - radius
            if dist <= 0.8:
                cov = (1.0 - _smoothstep(-0.7, 0.7, dist)) * opacity
                _blend_pixel(frame, row_base + x * 3, rgb, cov)


def generate_bootanimation_zip(
    out_zip: Path,
    width: int = 720,
    height: int = 1650,
    fps: int = 60,
    intro_frames: int = 24,
    loop_frames: int = 44,
    preview_dir: Optional[Path] = None,
) -> dict:
    """
    Synthesizes a clean, sculpted dark-mode 60fps Android bootanimation.zip
    (pure Python stdlib, ZIP_STORED, deterministic timestamps).
    """
    t0 = time.perf_counter()
    if width < 64 or height < 64:
        raise ValueError(f"Resolution too small for bootanimation: {width}x{height}")
    if intro_frames < 1 or loop_frames < 1:
        raise ValueError("intro_frames and loop_frames must be >= 1")

    stride = 1 + width * 3
    black_template = bytearray(height * stride)
    unit = min(width, height)

    # Center monogram geometry
    cx = width * 0.5
    cy = height * 0.45
    mark_scale = unit * 0.145
    facets_full = _build_frost_facets(cx, cy, mark_scale)
    facets_pix = [
        (_precompute_poly_pixels(width, height, verts, cx, cy), rgb)
        for verts, rgb in facets_full
    ]
    diag_span = mark_scale * 1.9

    # Flat matte Material progress bar
    bar_w = width * 0.34
    bar_x0 = (width - bar_w) * 0.5
    bar_x1 = bar_x0 + bar_w
    bar_cy = height * 0.61
    bar_r = max(2.8, unit * 0.0046)

    # Authentic bottom AOSP/Pixel lockup: Android head + 'android' wordmark
    footer_y = height * 0.905
    head_r = max(10.0, unit * 0.022)
    word_xh = max(14.0, unit * 0.028)
    head_pix = _precompute_android_head(width, height, cx, footer_y - word_xh * 1.95, head_r)
    word_pix = _precompute_android_wordmark(width, height, cx, footer_y, word_xh)

    # Pre-bake static footer onto a base template for fast loop stamping
    loop_base = bytearray(black_template)
    for x, y, a in head_pix:
        _blend_pixel(loop_base, y * stride + 1 + x * 3, ANDROID_GREEN, a)
    for x, y, a in word_pix:
        _blend_pixel(loop_base, y * stride + 1 + x * 3, FOOTER_GRAY, a)

    # Intro slide vectors for the 3 facets (top wing from left, pillar from bottom, mid bar from right)
    slide_offsets = [
        (-mark_scale * 0.42, 0.0),
        (0.0, mark_scale * 0.42),
        (mark_scale * 0.38, 0.0),
    ]

    def render_intro(idx: int, total: int) -> bytes:
        frame = bytearray(black_template)
        t = (idx + 1) / total

        # Staggered lock-in of the 3 architectural facets
        for f_idx, ((verts, rgb), (sx, sy)) in enumerate(zip(facets_full, slide_offsets)):
            ft = _clamp01((t - f_idx * 0.12) / 0.68)
            fe = _ease_out_cubic(ft)
            if fe <= 0.005:
                continue
            ox, oy = sx * (1.0 - fe), sy * (1.0 - fe)
            if abs(ox) < 0.25 and abs(oy) < 0.25:
                pix = facets_pix[f_idx][0]
            else:
                shifted = [(vx + ox, vy + oy) for vx, vy in verts]
                pix = _precompute_poly_pixels(width, height, shifted, cx, cy)
            for x, y, a, _ in pix:
                _blend_pixel(frame, y * stride + 1 + x * 3, rgb, a * fe)

        # Fade in progress track and bottom lockup
        foot_a = _ease_out_cubic((t - 0.25) / 0.75)
        if foot_a > 0.01:
            for x, y, a in head_pix:
                _blend_pixel(frame, y * stride + 1 + x * 3, ANDROID_GREEN, a * foot_a)
            for x, y, a in word_pix:
                _blend_pixel(frame, y * stride + 1 + x * 3, FOOTER_GRAY, a * foot_a)

        tr_a = _ease_out_cubic((t - 0.40) / 0.60)
        if tr_a > 0.01:
            _draw_pill_sdf(frame, stride, width, height, bar_x0, bar_x1, bar_cy, bar_r, TRACK_GRAY, tr_a)

        return encode_rgb_png(width, height, frame, compress_level=1)

    def render_loop(idx: int, total: int) -> bytes:
        frame = bytearray(loop_base)
        t = idx / total

        # Subtle diagonal matte specular sheen sweeping across the 3 facets once per cycle
        sweep_pos = (-1.6 + 3.2 * _ease_in_out_cubic(t)) * diag_span
        band_w = diag_span * 0.34

        for pix, base_rgb in facets_pix:
            for x, y, a, diag in pix:
                d_band = abs(diag - sweep_pos)
                if d_band < band_w:
                    hl = (1.0 - d_band / band_w) ** 2.0 * 0.28
                    rgb = _lerp_rgb(base_rgb, FACET_BRIGHT, hl)
                else:
                    rgb = base_rgb
                _blend_pixel(frame, y * stride + 1 + x * 3, rgb, a)

        # Clean flat Material indeterminate pill
        _draw_pill_sdf(frame, stride, width, height, bar_x0, bar_x1, bar_cy, bar_r, TRACK_GRAY, 1.0)
        head = _ease_in_out_cubic(min(1.0, t * 1.25))
        tail = _ease_in_out_cubic(max(0.0, (t - 0.22) / 0.78))
        sx0 = bar_x0 + bar_w * tail
        sx1 = bar_x0 + bar_w * head
        if sx1 - sx0 < bar_r * 2.0:
            mid = 0.5 * (sx0 + sx1)
            sx0 = max(bar_x0, mid - bar_r)
            sx1 = min(bar_x1, mid + bar_r)
        _draw_pill_sdf(frame, stride, width, height, sx0, sx1, bar_cy, bar_r, FACET_BRIGHT, 1.0)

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
        description="Generate pure-Python 60fps sculpted Frost Android bootanimation.zip"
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
    parser.add_argument("--loop-frames", type=int, default=44, help="Frames in part1 loop (default: 44)")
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
