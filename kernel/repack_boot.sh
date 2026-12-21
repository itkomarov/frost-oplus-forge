#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — POCO C40 (frost) Boot Header v3 Repacker
# Swaps kernel Image.gz inside stock boot.img while keeping lz4_legacy ramdisk,
# cmdline, and OS version/patch-level metadata intact.
# Primary: magiskboot | Fallback 1: unpack_bootimg + mkbootimg | Fallback 2: Python v3
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "${SCRIPT_DIR}/../lib/common.sh"

usage() {
    cat <<'EOF'
Usage:
  kernel/repack_boot.sh --stock-boot <boot.img> --kernel-gz <Image.gz> --out-boot <out/boot.img>

Options:
  --stock-boot <path>   Path to stock POCO C40 (frost) Boot Header v3 boot.img
  --kernel-gz <path>    Path to compiled gzip-compressed arm64 Image.gz
  --out-boot <path>     Destination path for repacked boot.img (also writes <out-boot>.sha256)
  -h, --help            Show this help message
EOF
}

STOCK_BOOT=""
KERNEL_GZ=""
OUT_BOOT=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --stock-boot)
            STOCK_BOOT="${2:?Missing value for --stock-boot}"
            shift 2
            ;;
        --kernel-gz)
            KERNEL_GZ="${2:?Missing value for --kernel-gz}"
            shift 2
            ;;
        --out-boot)
            OUT_BOOT="${2:?Missing value for --out-boot}"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown option for repack_boot.sh: $1"
            ;;
    esac
done

[[ -n "${STOCK_BOOT}" ]] || die "Missing required --stock-boot <path>"
[[ -n "${KERNEL_GZ}" ]] || die "Missing required --kernel-gz <path>"
[[ -n "${OUT_BOOT}" ]]   || die "Missing required --out-boot <path>"

[[ -f "${STOCK_BOOT}" ]] || die "Stock boot image not found: ${STOCK_BOOT}"
[[ -f "${KERNEL_GZ}" ]]  || die "Kernel Image.gz not found: ${KERNEL_GZ}"

PYTHON_BIN=""
for py_cand in python3 python; do
    if command -v "${py_cand}" >/dev/null 2>&1 && "${py_cand}" -c "import sys" >/dev/null 2>&1; then
        PYTHON_BIN="${py_cand}"
        break
    fi
done
[[ -n "${PYTHON_BIN}" ]] || die "Missing working python3/python required for Boot Header v3 validation"
require_cmd gzip sha256sum

gzip -t "${KERNEL_GZ}" || die "Provided --kernel-gz is not a valid gzip stream: ${KERNEL_GZ}"

STOCK_BOOT_ABS="$(cd "$(dirname "${STOCK_BOOT}")" && pwd)/$(basename "${STOCK_BOOT}")"
KERNEL_GZ_ABS="$(cd "$(dirname "${KERNEL_GZ}")" && pwd)/$(basename "${KERNEL_GZ}")"
mkdir -p "$(dirname "${OUT_BOOT}")"
OUT_BOOT_ABS="$(cd "$(dirname "${OUT_BOOT}")" && pwd)/$(basename "${OUT_BOOT}")"

py_path() {
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -m "$1"
    else
        printf '%s\n' "$1"
    fi
}

STOCK_BOOT_PY="$(py_path "${STOCK_BOOT_ABS}")"
KERNEL_GZ_PY="$(py_path "${KERNEL_GZ_ABS}")"
OUT_BOOT_PY="$(py_path "${OUT_BOOT_ABS}")"

# Validate input stock boot.img header (ANDROID! + Header v3 + lz4_legacy ramdisk)
"${PYTHON_BIN}" - "${STOCK_BOOT_PY}" "${BOOT_HEADER_VERSION}" <<'PYEOF'
import struct
import sys

boot_path = sys.argv[1]
expected_ver = int(sys.argv[2])

with open(boot_path, "rb") as fh:
    hdr = fh.read(1580)

if len(hdr) < 1580:
    raise SystemExit(f"Invalid boot image (too short: {len(hdr)} bytes): {boot_path}")

magic, k_sz, r_sz, os_ver, hdr_sz, r0, r1, r2, r3, hdr_ver, cmdline = struct.unpack(
    "<8s4I4II1536s", hdr
)
if magic != b"ANDROID!":
    raise SystemExit(f"Invalid boot magic {magic!r} in {boot_path}")
if hdr_ver != expected_ver:
    raise SystemExit(
        f"Expected Boot Image Header v{expected_ver}, got v{hdr_ver} in {boot_path}"
    )

def align4096(n: int) -> int:
    return (n + 4095) & ~4095

if r_sz >= 4:
    ramdisk_off = 4096 + align4096(k_sz)
    with open(boot_path, "rb") as fh:
        fh.seek(ramdisk_off)
        rmagic = fh.read(4)
    if rmagic != b"\x02\x21\x4c\x18":
        raise SystemExit(
            f"Unexpected ramdisk magic {rmagic.hex()} at offset {ramdisk_off} "
            f"(expected lz4_legacy 02214c18)"
        )
PYEOF

find_tool() {
    local name="$1"
    if [[ -x "${FORGE_ROOT}/toolchain/bin/${name}" ]]; then
        printf '%s\n' "${FORGE_ROOT}/toolchain/bin/${name}"
        return 0
    fi
    if command -v "${name}" >/dev/null 2>&1; then
        command -v "${name}"
        return 0
    fi
    return 1
}

TMP_WORK="$(mktemp -d)"
cleanup() {
    rm -rf "${TMP_WORK}"
}
trap cleanup EXIT

repack_with_magiskboot() {
    local mb_bin="$1"
    local work_sub="${TMP_WORK}/mb"
    mkdir -p "${work_sub}"
    cp -f "${STOCK_BOOT_ABS}" "${work_sub}/boot.img"

    (
        cd "${work_sub}"
        if ! "${mb_bin}" unpack -n -h boot.img >/dev/null 2>&1; then
            rm -f kernel ramdisk.cpio header
            "${mb_bin}" unpack -h boot.img >/dev/null 2>&1
        fi
        [[ -f kernel ]] || exit 1
        [[ -f ramdisk.cpio ]] || exit 1
        cp -f "${KERNEL_GZ_ABS}" kernel
        "${mb_bin}" repack boot.img new-boot.img >/dev/null 2>&1
        [[ -s new-boot.img ]] || exit 1
    )
    cp -f "${work_sub}/new-boot.img" "${OUT_BOOT_ABS}"
}

repack_with_mkbootimg_tools() {
    local unpack_bin="$1"
    local mkboot_bin="$2"
    local work_sub="${TMP_WORK}/aosp"
    mkdir -p "${work_sub}/out"

    local -a mk_args=()
    if "${unpack_bin}" --boot_img "${STOCK_BOOT_ABS}" --out "${work_sub}/out" --format=mkbootimg -0 > "${work_sub}/args.bin" 2>/dev/null; then
        while IFS= read -r -d '' token; do
            mk_args+=("${token}")
        done < "${work_sub}/args.bin"

        local -a patched_args=()
        local idx=0
        while [[ "${idx}" -lt "${#mk_args[@]}" ]]; do
            case "${mk_args[${idx}]}" in
                --kernel)
                    patched_args+=("--kernel" "${KERNEL_GZ_ABS}")
                    idx=$((idx + 2))
                    ;;
                --output|-o)
                    idx=$((idx + 2))
                    ;;
                *)
                    patched_args+=("${mk_args[${idx}]}")
                    idx=$((idx + 1))
                    ;;
            esac
        done
        "${mkboot_bin}" "${patched_args[@]}" --output "${work_sub}/new-boot.img"
    else
        "${unpack_bin}" --boot_img "${STOCK_BOOT_ABS}" --out "${work_sub}/out" >/dev/null
        [[ -f "${work_sub}/out/ramdisk" ]] || return 1
        local cmdline=""
        cmdline="$("${PYTHON_BIN}" -c '
import struct, sys
with open(sys.argv[1], "rb") as f:
    raw = struct.unpack("<8s4I4II1536s", f.read(1580))[10]
print(raw.split(b"\x00", 1)[0].decode("utf-8", errors="surrogateescape"))
' "${STOCK_BOOT_PY}")"
        "${mkboot_bin}" \
            --header_version "${BOOT_HEADER_VERSION}" \
            --kernel "${KERNEL_GZ_ABS}" \
            --ramdisk "${work_sub}/out/ramdisk" \
            --cmdline "${cmdline}" \
            --output "${work_sub}/new-boot.img"
    fi

    [[ -s "${work_sub}/new-boot.img" ]] || return 1
    cp -f "${work_sub}/new-boot.img" "${OUT_BOOT_ABS}"
}

repack_with_python_v3() {
    "${PYTHON_BIN}" - "${STOCK_BOOT_PY}" "${KERNEL_GZ_PY}" "${OUT_BOOT_PY}" <<'PYEOF'
import struct
import sys

stock_path, kernel_gz_path, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
PAGE_SIZE = 4096
HDR_FMT = "<8s4I4II1536s"
HDR_LEN = struct.calcsize(HDR_FMT)

def pad_page(blob: bytes) -> bytes:
    rem = len(blob) % PAGE_SIZE
    return blob if rem == 0 else blob + (b"\x00" * (PAGE_SIZE - rem))

with open(stock_path, "rb") as fh:
    stock_bytes = fh.read()

magic, old_k_sz, r_sz, os_ver, hdr_sz, r0, r1, r2, r3, hdr_ver, cmdline = struct.unpack(
    HDR_FMT, stock_bytes[:HDR_LEN]
)
if magic != b"ANDROID!" or hdr_ver != 3:
    raise SystemExit(f"Unsupported boot header for v3 repacker: magic={magic!r}, v={hdr_ver}")

ramdisk_off = PAGE_SIZE + ((old_k_sz + PAGE_SIZE - 1) & ~(PAGE_SIZE - 1))
ramdisk_end = ramdisk_off + r_sz
if len(stock_bytes) < ramdisk_end:
    raise SystemExit("Truncated stock boot.img: ramdisk extends past EOF")
ramdisk_raw = stock_bytes[ramdisk_off:ramdisk_end]

with open(kernel_gz_path, "rb") as fh:
    new_kernel = fh.read()

new_hdr = struct.pack(
    HDR_FMT,
    b"ANDROID!",
    len(new_kernel),
    len(ramdisk_raw),
    os_ver,
    HDR_LEN,
    r0,
    r1,
    r2,
    r3,
    3,
    cmdline,
)

with open(out_path, "wb") as out_fh:
    out_fh.write(pad_page(new_hdr))
    out_fh.write(pad_page(new_kernel))
    if ramdisk_raw:
        out_fh.write(pad_page(ramdisk_raw))
PYEOF
}

REPACK_ENGINE=""
if MAGISKBOOT_BIN="$(find_tool magiskboot)" && repack_with_magiskboot "${MAGISKBOOT_BIN}"; then
    REPACK_ENGINE="magiskboot (${MAGISKBOOT_BIN})"
elif UNPACK_BIN="$(find_tool unpack_bootimg)" && MKBOOT_BIN="$(find_tool mkbootimg)" \
    && repack_with_mkbootimg_tools "${UNPACK_BIN}" "${MKBOOT_BIN}"; then
    REPACK_ENGINE="unpack_bootimg+mkbootimg"
else
    log_warn "magiskboot and unpack_bootimg/mkbootimg unavailable or failed; using built-in Boot Header v3 repacker..."
    repack_with_python_v3
    REPACK_ENGINE="python-bootimg-v3"
fi

# Verify output boot.img integrity, Header v3, swapped Image.gz, and preserved lz4_legacy ramdisk
"${PYTHON_BIN}" - "${STOCK_BOOT_PY}" "${KERNEL_GZ_PY}" "${OUT_BOOT_PY}" "${BOOT_HEADER_VERSION}" <<'PYEOF'
import struct
import sys

stock_path, kernel_path, out_path, expected_ver = (
    sys.argv[1],
    sys.argv[2],
    sys.argv[3],
    int(sys.argv[4]),
)
HDR_FMT = "<8s4I4II1536s"

def align4096(n: int) -> int:
    return (n + 4095) & ~4095

with open(stock_path, "rb") as fh:
    s_hdr = struct.unpack(HDR_FMT, fh.read(1580))
    s_ram_off = 4096 + align4096(s_hdr[1])
    fh.seek(s_ram_off)
    s_ram_head = fh.read(min(4, s_hdr[2]))

with open(kernel_path, "rb") as fh:
    expected_kernel = fh.read()

with open(out_path, "rb") as fh:
    out_data = fh.read()

if len(out_data) < 4096:
    raise SystemExit("Repacked boot.img is smaller than 1 page")

magic, k_sz, r_sz, os_ver, hdr_sz, r0, r1, r2, r3, hdr_ver, cmdline = struct.unpack(
    HDR_FMT, out_data[:1580]
)
if magic != b"ANDROID!":
    raise SystemExit(f"Repacked boot.img has invalid magic: {magic!r}")
if hdr_ver != expected_ver:
    raise SystemExit(f"Repacked boot.img header_version={hdr_ver}, expected {expected_ver}")
if k_sz != len(expected_kernel):
    raise SystemExit(
        f"Repacked kernel_size={k_sz} does not match Image.gz ({len(expected_kernel)} bytes)"
    )
if out_data[4096 : 4096 + k_sz] != expected_kernel:
    raise SystemExit("Repacked kernel payload mismatch against Image.gz")

if s_hdr[2] >= 4:
    r_off = 4096 + align4096(k_sz)
    out_ram_head = out_data[r_off : r_off + 4]
    if out_ram_head != b"\x02\x21\x4c\x18":
        raise SystemExit(
            f"Repacked ramdisk lost lz4_legacy header (got {out_ram_head.hex()})"
        )
PYEOF

BOOT_SHA256="$(sha256_of "${OUT_BOOT_ABS}")"
printf '%s  %s\n' "${BOOT_SHA256}" "$(basename "${OUT_BOOT_ABS}")" > "${OUT_BOOT_ABS}.sha256"

log_ok "Repacked Boot Header v${BOOT_HEADER_VERSION} image via ${REPACK_ENGINE}:"
log_ok "  Output : ${OUT_BOOT_ABS}"
log_ok "  SHA256 : ${BOOT_SHA256}"
