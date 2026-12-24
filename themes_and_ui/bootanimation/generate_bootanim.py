#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pure-Python 60fps Pixel-Style Boot Animation Generator
Target: Xiaomi POCO C40 (frost), 720x1650 @ 60Hz

Generates a clean, minimalist Google Pixel dark-mode Android bootanimation.zip
using ONLY Python stdlib (zlib, struct, math, zipfile) with analytic SDF
anti-aliasing and zero external dependencies:
  - Pure #000000 OLED black background
  - Centered anti-aliased 4-color Pixel "G" emblem (#4285F4, #EA4335, #FBBC05, #34A853)
  - part0/ : Smooth scale/sweep reveal of the emblem + pill track fade-in
  - part1/ : Seamless 60fps Pixel indeterminate 4-color Material pill loading bar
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
from typing import List, Optional, Sequence, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DET_ZIP_DATE = (2026, 1, 1, 0, 0, 0)

# Official Google Pixel / Material 4-color palette + dark track
GOOGLE_BLUE = (66, 133, 244)    # #4285F4
GOOGLE_RED = (234, 67, 53)      # #EA4335
GOOGLE_YELLOW = (251, 188, 5)   # #FBBC05
GOOGLE_GREEN = (52, 168, 83)    # #34A853
TRACK_GRAY = (32, 33, 36)       # #202124
PURE_BLACK = (0, 0, 0)          # #000000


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


def _g_emblem_pixel(
    dx: float,
    dy: float,
    r_outer: float,
    r_inner: float,
    bar_half_h: float,
) -> Tuple[float, Tuple[int, int, int]]:
    """
    Analytic anti-aliased SDF for the Google Pixel 4-color 'G' emblem.
    Coordinates (dx, dy) are relative to emblem center (+x right, +y down).
    Returns (alpha in [0..1], (r, g, b)).
    """
    dist = math.hypot(dx, dy)
    # Angle in degrees: 0 = right (+x), -90 = top (-y), 180 = left (-x), +90 = bottom (+y)
    ang = math.degrees(math.atan2(dy, dx))

    # 1. Ring SDF with 45-degree upper-right cutout (-44 deg .. 0 deg)
    # In screen coords (+y down), upper-right is -44 <= ang < -2.
    ring_sdf = max(dist - r_outer, r_inner - dist)

    # Cutout wedge: remove pixels where -44 < ang < -bar_top_angle
    # Use smooth angular AA along the -44 deg diagonal cut and the horizontal bar top
    # Diagonal normal at -44 deg (pointing into the cutout)
    cut_rad = math.radians(-44.0)
    # Signed distance to line through origin at -44 deg:
    # For pixels in upper-right (dx > 0 and dy < 0), distance above the -44 deg ray
    nx = -math.sin(cut_rad)  # ~ +0.6947
    ny = math.cos(cut_rad)   # ~ +0.7193
    # A point on the upper-right cutout has dy < -bar_half_h and (dx*nx + dy*ny) > 0
    # Wait: at ang = -22 deg (dx>0, dy<0): dx*sin(44) + dy*cos(44) > 0 (below the -44 ray, inside cutout!)
    # At ang = -60 deg (red top): dx*sin(44) + dy*cos(44) < 0 (above the -44 ray, kept!)
    cut_diag_dist = dx * nx + dy * ny  # > 0 means clockwise past -44 deg (into cutout)
    cut_horiz_dist = -(dy + bar_half_h)  # > 0 means above the top of the horizontal bar

    # The cutout region is where BOTH cut_diag_dist > 0 AND cut_horiz_dist > 0 AND dx > 0
    cut_sdf = min(cut_diag_dist, cut_horiz_dist, dx)
    ring_with_gap_sdf = max(ring_sdf, cut_sdf)

    # 2. Horizontal crossbar: from x = 0 to x = r_outer (clipped to outer circle), |dy| <= bar_half_h
    # Left edge of bar slightly past center (x >= 0.0), right edge follows outer circle
    bar_box_sdf = max(-dx, abs(dy) - bar_half_h, dist - r_outer)

    # Union of ring-with-gap and crossbar
    total_sdf = min(ring_with_gap_sdf, bar_box_sdf)
    alpha = 1.0 - _smoothstep(-0.75, 0.75, total_sdf)
    if alpha <= 0.0:
        return 0.0, PURE_BLACK

    # 3. Assign authentic 4-color Google 'G' sectors with smooth 1.5-degree AA transitions
    # Crossbar & right lower quadrant -> Blue
    # Bottom arc (35..145 deg) -> Green
    # Left arc (145..-145 deg) -> Yellow
    # Top arc (-145..-44 deg) -> Red
    # First check if pixel belongs primarily to the crossbar (right side, |dy| <= bar_half_h + 1)
    if dx >= -1.0 and abs(dy) <= bar_half_h + 1.5 and (bar_box_sdf <= ring_with_gap_sdf + 0.5):
        return alpha, GOOGLE_BLUE

    if -45.0 <= ang < 38.0:
        color = GOOGLE_BLUE
    elif 38.0 <= ang < 146.0:
        # Smooth blend at 38 deg (Blue -> Green) and 146 deg (Green -> Yellow)
        if ang < 40.0:
            color = _lerp_rgb(GOOGLE_BLUE, GOOGLE_GREEN, (ang - 38.0) / 2.0)
        elif ang > 144.0:
            color = _lerp_rgb(GOOGLE_GREEN, GOOGLE_YELLOW, (ang - 144.0) / 2.0)
        else:
            color = GOOGLE_GREEN
    elif ang >= 146.0 or ang < -144.0:
        if -146.0 <= ang < -144.0:
            color = _lerp_rgb(GOOGLE_YELLOW, GOOGLE_RED, (ang + 146.0) / 2.0)
        else:
            color = GOOGLE_YELLOW
    else:
        color = GOOGLE_RED

    return alpha, color


def _precompute_g_pixels(
    width: int,
    height: int,
    cx: float,
    cy: float,
    r_outer: float,
) -> List[Tuple[int, int, float, Tuple[int, int, int]]]:
    """
    Precomputes all non-zero anti-aliased pixels of the Pixel 'G' emblem
    within its tight bounding box for ultra-fast per-frame stamping.
    Returns list of (x, y, alpha, (r, g, b)).
    """
    r_inner = r_outer * 0.61
    bar_half_h = (r_outer - r_inner) * 0.48
    pad = int(math.ceil(r_outer)) + 3
    x0 = max(0, int(cx) - pad)
    x1 = min(width - 1, int(cx) + pad)
    y0 = max(0, int(cy) - pad)
    y1 = min(height - 1, int(cy) + pad)

    pixels: List[Tuple[int, int, float, Tuple[int, int, int]]] = []
    for y in range(y0, y1 + 1):
        dy = (y + 0.5) - cy
        for x in range(x0, x1 + 1):
            dx = (x + 0.5) - cx
            alpha, rgb = _g_emblem_pixel(dx, dy, r_outer, r_inner, bar_half_h)
            if alpha > 0.002:
                pixels.append((x, y, alpha, rgb))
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
    """Draws an anti-aliased horizontal capsule (pill) directly onto an RGB scanline buffer."""
    if opacity <= 0.002 or x1 <= x0:
        return
    # Clamp capsule centers so x_left <= x_right
    ax = x0 + radius
    bx = x1 - radius
    if bx < ax:
        mid = 0.5 * (x0 + x1)
        ax = bx = mid

    px0 = max(0, int(math.floor(x0 - 2.0)))
    px1 = min(width - 1, int(math.ceil(x1 + 2.0)))
    py0 = max(0, int(math.floor(cy - radius - 2.0)))
    py1 = min(height - 1, int(math.ceil(cy + radius + 2.0)))

    r_fg, g_fg, b_fg = rgb
    for y in range(py0, py1 + 1):
        dy = (y + 0.5) - cy
        row_base = y * stride + 1
        for x in range(px0, px1 + 1):
            px = x + 0.5
            cx_clamped = ax if px < ax else (bx if px > bx else px)
            dist = math.hypot(px - cx_clamped, dy) - radius
            cov = (1.0 - _smoothstep(-0.75, 0.75, dist)) * opacity
            if cov <= 0.002:
                continue
            off = row_base + x * 3
            if cov >= 0.998:
                frame[off] = r_fg
                frame[off + 1] = g_fg
                frame[off + 2] = b_fg
            else:
                inv = 1.0 - cov
                frame[off] = int(frame[off] * inv + r_fg * cov + 0.5)
                frame[off + 1] = int(frame[off + 1] * inv + g_fg * cov + 0.5)
                frame[off + 2] = int(frame[off + 2] * inv + b_fg * cov + 0.5)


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
    Synthesizes a clean, minimalist Google Pixel dark-mode 60fps Android bootanimation.zip
    (pure Python stdlib, ZIP_STORED, deterministic timestamps).
    """
    t0 = time.perf_counter()
    if width < 64 or height < 64:
        raise ValueError(f"Resolution too small for bootanimation: {width}x{height}")
    if intro_frames < 1 or loop_frames < 1:
        raise ValueError("intro_frames and loop_frames must be >= 1")

    stride = 1 + width * 3
    black_template = bytearray(height * stride)  # All zeros = pure #000000 + filter byte 0x00

    # Emblem geometry (centered slightly above vertical midpoint, matching Pixel layout)
    cx = width * 0.5
    cy = height * 0.455
    r_outer = min(width, height) * 0.125

    # Precompute full-scale 'G' emblem pixels once for part1 (loop)
    g_pixels_full = _precompute_g_pixels(width, height, cx, cy, r_outer)

    # Pixel horizontal pill progress bar geometry
    bar_w = width * 0.36
    bar_x0 = (width - bar_w) * 0.5
    bar_x1 = bar_x0 + bar_w
    bar_cy = height * 0.615
    bar_radius = max(3.0, min(width, height) * 0.0055)

    # 4-color sequence for the Pixel indeterminate progress pill
    pill_colors = (GOOGLE_BLUE, GOOGLE_RED, GOOGLE_YELLOW, GOOGLE_GREEN)

    def render_intro(idx: int, total: int) -> bytes:
        frame = bytearray(black_template)
        t = (idx + 1) / total
        ease = _ease_out_cubic(t)

        # Smooth subtle scale-in (0.86 -> 1.00) and opacity fade-in
        scale = 0.86 + 0.14 * ease
        alpha_mul = _clamp01(t * 1.45)
        if abs(scale - 1.0) < 0.003:
            g_pix = g_pixels_full
        else:
            g_pix = _precompute_g_pixels(width, height, cx, cy, r_outer * scale)

        for x, y, a, (r, g, b) in g_pix:
            cov = a * alpha_mul
            off = y * stride + 1 + x * 3
            frame[off] = int(r * cov + 0.5)
            frame[off + 1] = int(g * cov + 0.5)
            frame[off + 2] = int(b * cov + 0.5)

        # Fade in the dark pill track in the second half of intro
        track_alpha = _ease_out_cubic((t - 0.35) / 0.65)
        if track_alpha > 0.01:
            _draw_pill_sdf(
                frame,
                stride,
                width,
                height,
                bar_x0,
                bar_x1,
                bar_cy,
                bar_radius,
                TRACK_GRAY,
                opacity=track_alpha,
            )
            # Subtle emerging blue pill from left edge
            lead_t = _ease_out_cubic((t - 0.55) / 0.45)
            if lead_t > 0.01:
                pill_len = bar_w * 0.24 * lead_t
                _draw_pill_sdf(
                    frame,
                    stride,
                    width,
                    height,
                    bar_x0,
                    bar_x0 + max(bar_radius * 2.0, pill_len),
                    bar_cy,
                    bar_radius,
                    GOOGLE_BLUE,
                    opacity=lead_t,
                )

        return encode_rgb_png(width, height, frame, compress_level=1)

    def render_loop(idx: int, total: int) -> bytes:
        frame = bytearray(black_template)

        # Stamp crisp 4-color Pixel 'G' emblem
        for x, y, a, (r, g, b) in g_pixels_full:
            off = y * stride + 1 + x * 3
            if a >= 0.998:
                frame[off] = r
                frame[off + 1] = g
                frame[off + 2] = b
            else:
                frame[off] = int(r * a + 0.5)
                frame[off + 1] = int(g * a + 0.5)
                frame[off + 2] = int(b * a + 0.5)

        # Draw dark rounded track
        _draw_pill_sdf(
            frame,
            stride,
            width,
            height,
            bar_x0,
            bar_x1,
            bar_cy,
            bar_radius,
            TRACK_GRAY,
            opacity=1.0,
        )

        # Seamless 4-phase Pixel indeterminate pill: each pass glides left->right
        # with Material expand-then-contract motion and smooth color cycling
        phase = (idx / total) * len(pill_colors)
        color_idx = int(phase) % len(pill_colors)
        local_t = phase - math.floor(phase)

        # Head leads tail with cubic easing for authentic Material indeterminate bar feel
        head_frac = _ease_in_out_cubic(min(1.0, local_t * 1.25))
        tail_frac = _ease_in_out_cubic(max(0.0, (local_t - 0.20) / 0.80))

        seg_x0 = bar_x0 + bar_w * tail_frac
        seg_x1 = bar_x0 + bar_w * head_frac
        if seg_x1 - seg_x0 < bar_radius * 2.0:
            mid = 0.5 * (seg_x0 + seg_x1)
            seg_x0 = max(bar_x0, mid - bar_radius)
            seg_x1 = min(bar_x1, mid + bar_radius)

        # Smoothly blend into next Google color near the end of each pass
        c_cur = pill_colors[color_idx]
        c_next = pill_colors[(color_idx + 1) % len(pill_colors)]
        pill_rgb = _lerp_rgb(c_cur, c_next, _smoothstep(0.75, 1.0, local_t))

        _draw_pill_sdf(
            frame,
            stride,
            width,
            height,
            seg_x0,
            seg_x1,
            bar_cy,
            bar_radius,
            pill_rgb,
            opacity=1.0,
        )

        return encode_rgb_png(width, height, frame, compress_level=1)

    part0_pngs = [render_intro(i, intro_frames) for i in range(intro_frames)]
    part1_pngs = [render_loop(i, loop_frames) for i in range(loop_frames)]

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
        description="Generate pure-Python 60fps Pixel-style dark Android bootanimation.zip"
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
