#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Prebuilt Kernel Release Downloader
Downloads verified `Image.gz`, `AnyKernel3-frost-ksu.zip`, and `SHA256SUMS.txt`
from GitHub Releases (`itkomarov/frost-oplus-forge`) directly into `out/kernel/`
so VDS ROM builds can use `./forge.sh all --skip-kernel` and save ~10 minutes.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

FORGE_ROOT = Path(__file__).resolve().parent.parent
if str(FORGE_ROOT) not in sys.path:
    sys.path.insert(0, str(FORGE_ROOT))

from lib.python_common import load_frost_env, log_info, sha256_file  # noqa: E402

DEFAULT_REPO = "itkomarov/frost-oplus-forge"


def fetch_latest_release(repo: str, tag: str | None = None) -> dict:
    endpoint = (
        f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
        if tag
        else f"https://api.github.com/repos/{repo}/releases/latest"
    )
    req = urllib.request.Request(
        endpoint,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "frost-oplus-forge-downloader/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_asset(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    log_info(f"Downloading {url} -> {dest}")
    req = urllib.request.Request(url, headers={"User-Agent": "frost-oplus-forge-downloader/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out_fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out_fh.write(chunk)


def verify_sums_file(out_dir: Path, sums_file: Path) -> int:
    verified = 0
    for raw in sums_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        expected = parts[0].lower()
        fname = parts[1].lstrip("*")
        fpath = out_dir / fname
        if fpath.is_file():
            actual = sha256_file(fpath)
            if actual != expected:
                raise RuntimeError(f"SHA-256 mismatch on {fname}: expected {expected}, got {actual}")
            log_info(f"Verified SHA-256 OK: {fname} ({actual[:16]}...)")
            verified += 1
    return verified


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download prebuilt POCO C40 (frost) Linux 5.4.242 KSU-Next + SUSFS kernel from GitHub Releases."
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help=f"GitHub owner/repo (default: {DEFAULT_REPO})")
    parser.add_argument("--tag", default=None, help="Specific release tag (default: latest release)")
    parser.add_argument("--out-dir", default=None, help="Output directory (default: out/kernel)")
    parser.add_argument("--check", action="store_true", help="Offline self-check of SHA-256 verifier")
    args = parser.parse_args()

    if args.check:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            dummy = tp / "Image.gz"
            dummy.write_bytes(b"\x1f\x8b\x08\x00FROST_TEST")
            digest = sha256_file(dummy)
            sums = tp / "SHA256SUMS.txt"
            sums.write_text(f"{digest}  Image.gz\n", encoding="utf-8", newline="\n")
            assert verify_sums_file(tp, sums) == 1
        print("[PREBUILT-KERNEL-CHECK] OK: SHA-256 verification self-test passed.")
        return 0

    env = load_frost_env()
    out_dir = Path(args.out_dir) if args.out_dir else (FORGE_ROOT / env.get("FORGE_OUT_DIR", "out") / "kernel")
    release = fetch_latest_release(args.repo, args.tag)
    assets = {a["name"]: a["browser_download_url"] for a in release.get("assets", [])}

    wanted = ("Image.gz", "AnyKernel3-frost-ksu.zip", "SHA256SUMS.txt")
    missing = [w for w in wanted if w not in assets]
    if missing:
        raise RuntimeError(f"Release '{release.get('tag_name')}' missing expected assets: {missing}")

    for name in wanted:
        download_asset(assets[name], out_dir / name)

    count = verify_sums_file(out_dir, out_dir / "SHA256SUMS.txt")
    log_info(f"Prebuilt kernel ready in {out_dir} ({count} artifacts verified). Run './forge.sh all --skip-kernel ...'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
