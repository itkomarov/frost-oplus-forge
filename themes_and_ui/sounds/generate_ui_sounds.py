#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Pure-Python Futuristic UI Sound Synthesizer
Target: Xiaomi POCO C40 (frost / JLQ JR510 + SIA81xx Smart Amp)

Synthesizes crisp, zero-clipping, ultra-low-latency 48kHz 16-bit PCM .wav UI
assets using ONLY Python stdlib (wave, math, struct):
  - Lock.wav            : Cyber-mechanical latch drop + sub-transient click
  - Unlock.wav          : Crystalline rising harmonic chord + airy stereo shimmer
  - ChargingStarted.wav : Hyper-Forge 4-note neon arpeggio + warp-charge sweep
  - Effect_Tick.wav     : Instantaneous 18ms micro-tactile 60Hz touch tick
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import time
import wave
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

FORGE_ROOT = Path(__file__).resolve().parent.parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

DEFAULT_SAMPLE_RATE = 48000
TWO_PI = 2.0 * math.pi


def _clamp_i16(val: float) -> int:
    if val >= 32767.0:
        return 32767
    if val <= -32768.0:
        return -32768
    return int(round(val))


def _raised_cosine_fade(idx: int, total: int, attack_samples: int, release_samples: int) -> float:
    gain = 1.0
    if attack_samples > 0 and idx < attack_samples:
        gain *= 0.5 * (1.0 - math.cos(math.pi * idx / attack_samples))
    rem = total - 1 - idx
    if release_samples > 0 and rem < release_samples:
        gain *= 0.5 * (1.0 - math.cos(math.pi * max(0, rem) / release_samples))
    return gain


def _write_pcm16_wav(
    out_path: Path,
    sample_rate: int,
    channels: int,
    frames_float: List[float],
    peak_dbfs: float = -2.0,
) -> dict:
    """Normalizes floating-point samples to target peak dBFS and writes RIFF WAVE PCM16."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    max_abs = max((abs(s) for s in frames_float), default=0.0)
    target_amp = 32767.0 * (10.0 ** (peak_dbfs / 20.0))
    scale = (target_amp / max_abs) if max_abs > 1e-9 else 0.0

    pcm_ints = [_clamp_i16(s * scale) for s in frames_float]
    raw_bytes = struct.pack(f"<{len(pcm_ints)}h", *pcm_ints)

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(raw_bytes)

    num_frames = len(pcm_ints) // channels
    return {
        "file": out_path.name,
        "path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "sample_rate_hz": sample_rate,
        "channels": channels,
        "sample_width_bytes": 2,
        "num_frames": num_frames,
        "duration_ms": round((num_frames / sample_rate) * 1000.0, 2),
    }


def _synth_effect_tick(sample_rate: int) -> Tuple[int, List[float]]:
    """18ms crisp tactile UI tick tuned for zero AudioFlinger/SoundPool perceived lag."""
    duration_s = 0.018
    total = max(64, int(sample_rate * duration_s))
    attack = max(4, int(sample_rate * 0.0007))
    release = max(12, int(sample_rate * 0.004))

    samples: List[float] = [0.0] * total
    phase_main = 0.0
    phase_hi = 0.0

    for i in range(total):
        t = i / sample_rate
        # Fast pitch drop from 2100 Hz -> 820 Hz for crisp ceramic-tactile snap
        f_main = 820.0 + 1280.0 * math.exp(-t / 0.0032)
        f_hi = 3850.0
        phase_main += TWO_PI * f_main / sample_rate
        phase_hi += TWO_PI * f_hi / sample_rate

        env_main = math.exp(-t / 0.0038)
        env_hi = math.exp(-t / 0.0014)
        win = _raised_cosine_fade(i, total, attack, release)

        val = (0.78 * math.sin(phase_main) * env_main + 0.32 * math.sin(phase_hi) * env_hi) * win
        samples[i] = val

    return 1, samples


def _synth_lock(sample_rate: int) -> Tuple[int, List[float]]:
    """92ms cyber-mechanical downward lock click + tight Sia81xx-safe punch."""
    duration_s = 0.092
    total = int(sample_rate * duration_s)
    attack = int(sample_rate * 0.0012)
    release = int(sample_rate * 0.008)

    samples: List[float] = [0.0] * total
    ph_click = 0.0
    ph_body = 0.0
    ph_metal = 0.0

    for i in range(total):
        t = i / sample_rate
        # Initial precision bolt click (0..18ms) + downward locking resonance (12ms..92ms)
        f_click = 1950.0 * math.exp(-t / 0.012) + 320.0
        f_body = 520.0 * math.exp(-t / 0.032) + 155.0
        f_metal = 2740.0

        ph_click += TWO_PI * f_click / sample_rate
        ph_body += TWO_PI * f_body / sample_rate
        ph_metal += TWO_PI * f_metal / sample_rate

        env_click = math.exp(-t / 0.009)
        # Delayed secondary latch detent at t = 22ms
        dt = max(0.0, t - 0.022)
        detent_gate = 1.0 if t >= 0.022 else 0.0
        env_detent = detent_gate * (1.0 - math.exp(-dt / 0.0015)) * math.exp(-dt / 0.020)

        win = _raised_cosine_fade(i, total, attack, release)
        sig = (
            0.55 * math.sin(ph_click) * env_click
            + 0.22 * math.sin(ph_metal) * math.exp(-t / 0.004)
            + 0.65 * math.sin(ph_body) * (0.35 * math.exp(-t / 0.028) + 0.75 * env_detent)
        )
        samples[i] = sig * win

    return 1, samples


def _synth_unlock(sample_rate: int) -> Tuple[int, List[float]]:
    """145ms bright futuristic dual-note crystalline rising fifth + stereo shimmer."""
    duration_s = 0.145
    total = int(sample_rate * duration_s)
    attack = int(sample_rate * 0.0018)
    release = int(sample_rate * 0.016)

    interleaved: List[float] = [0.0] * (total * 2)
    ph1_l = 0.0
    ph1_r = 0.0
    ph2_l = 0.0
    ph2_r = 0.0
    ph_air = 0.0

    # Note 1: F5 (698.46 Hz) at t=0ms -> Note 2: C6 (1046.50 Hz) at t=34ms
    for i in range(total):
        t = i / sample_rate
        f1 = 698.46 * (1.0 + 0.06 * math.exp(-t / 0.008))
        ph1_l += TWO_PI * f1 / sample_rate
        ph1_r += TWO_PI * (f1 + 1.8) / sample_rate
        env1 = math.exp(-t / 0.042)

        sig_l = 0.52 * (math.sin(ph1_l) + 0.25 * math.sin(2.0 * ph1_l)) * env1
        sig_r = 0.52 * (math.sin(ph1_r) + 0.25 * math.sin(2.0 * ph1_r)) * env1

        if t >= 0.034:
            t2 = t - 0.034
            att2 = 1.0 - math.exp(-t2 / 0.002)
            env2 = att2 * math.exp(-t2 / 0.052)
            f2 = 1046.50
            ph2_l += TWO_PI * f2 / sample_rate
            ph2_r += TWO_PI * (f2 - 1.8) / sample_rate
            ph_air += TWO_PI * (f2 * 2.0) / sample_rate

            bell_l = math.sin(ph2_l + 0.35 * math.sin(2.0 * ph2_l) * env2)
            bell_r = math.sin(ph2_r + 0.35 * math.sin(2.0 * ph2_r) * env2)
            air = 0.20 * math.sin(ph_air) * math.exp(-t2 / 0.028)

            sig_l += 0.68 * bell_l * env2 + air
            sig_r += 0.68 * bell_r * env2 + air

        win = _raised_cosine_fade(i, total, attack, release)
        interleaved[i * 2] = sig_l * win
        interleaved[i * 2 + 1] = sig_r * win

    return 2, interleaved


def _synth_charging_started(sample_rate: int) -> Tuple[int, List[float]]:
    """420ms Cyber-GT / Hyper-Forge warp-charge 4-note neon arpeggio + harmonic sweep."""
    duration_s = 0.420
    total = int(sample_rate * duration_s)
    attack = int(sample_rate * 0.003)
    release = int(sample_rate * 0.035)

    # Neon arpeggio notes: (onset_sec, freq_hz, decay_tau_sec, gain)
    notes = (
        (0.000, 523.25, 0.130, 0.44),  # C5
        (0.055, 659.25, 0.140, 0.46),  # E5
        (0.110, 783.99, 0.155, 0.50),  # G5
        (0.170, 1046.50, 0.195, 0.62),  # C6
    )

    interleaved: List[float] = [0.0] * (total * 2)
    ph_sweep = 0.0

    for i in range(total):
        t = i / sample_rate
        # Smooth rising energy sweep (220 Hz -> 880 Hz) in the background
        sweep_prog = min(1.0, t / 0.26)
        f_sweep = 220.0 * (4.0 ** sweep_prog)
        ph_sweep += TWO_PI * f_sweep / sample_rate
        env_sweep = math.sin(math.pi * min(1.0, t / 0.30)) * 0.18
        sweep_sig = math.sin(ph_sweep) * env_sweep

        acc_l = sweep_sig
        acc_r = sweep_sig

        for idx_n, (t_on, freq, tau, gain) in enumerate(notes):
            if t >= t_on:
                tn = t - t_on
                n_att = 1.0 - math.exp(-tn / 0.0035)
                n_env = n_att * math.exp(-tn / tau) * gain
                # Slight stereo detune that remains phase-coherent on mono speakers
                detune = 1.2 if (idx_n % 2 == 0) else -1.2
                w_l = TWO_PI * freq * tn
                w_r = TWO_PI * (freq + detune) * tn
                mod = 0.45 * math.exp(-tn / 0.035)
                tone_l = math.sin(w_l + mod * math.sin(2.0 * w_l)) + 0.18 * math.sin(2.0 * w_l)
                tone_r = math.sin(w_r + mod * math.sin(2.0 * w_r)) + 0.18 * math.sin(2.0 * w_r)
                acc_l += tone_l * n_env
                acc_r += tone_r * n_env

        win = _raised_cosine_fade(i, total, attack, release)
        interleaved[i * 2] = acc_l * win
        interleaved[i * 2 + 1] = acc_r * win

    return 2, interleaved


def generate_all_ui_sounds(out_dir: Path, sample_rate: int = DEFAULT_SAMPLE_RATE) -> Dict[str, dict]:
    """Generates all 4 Cyber-GT PCM WAV UI sound assets into out_dir."""
    if sample_rate < 16000 or sample_rate > 96000:
        raise ValueError(f"Unsupported sample_rate: {sample_rate}")

    out_dir.mkdir(parents=True, exist_ok=True)
    builders = {
        "Lock.wav": (_synth_lock, -2.0),
        "Unlock.wav": (_synth_unlock, -2.0),
        "ChargingStarted.wav": (_synth_charging_started, -1.8),
        "Effect_Tick.wav": (_synth_effect_tick, -3.0),
    }

    manifest: Dict[str, dict] = {}
    for filename, (synth_fn, peak_db) in builders.items():
        channels, samples = synth_fn(sample_rate)
        target = out_dir / filename
        manifest[filename] = _write_pcm16_wav(
            out_path=target,
            sample_rate=sample_rate,
            channels=channels,
            frames_float=samples,
            peak_dbfs=peak_db,
        )
    return manifest


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Synthesize pure-Python 48kHz PCM WAV UI sounds for POCO C40 (frost)"
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Destination directory for Lock.wav, Unlock.wav, ChargingStarted.wav, Effect_Tick.wav",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=DEFAULT_SAMPLE_RATE,
        help=f"PCM sample rate in Hz (default: {DEFAULT_SAMPLE_RATE})",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    t0 = time.perf_counter()
    args = parse_args(argv)
    manifest = generate_all_ui_sounds(out_dir=args.out_dir, sample_rate=args.sample_rate)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    print(
        f"[FROST-SOUNDS] Generated {len(manifest)} PCM WAV assets in {elapsed_ms} ms: "
        f"{json.dumps(list(manifest.keys()))}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
