#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Automated Linux 5.4.242 Kernel + KSU-Next Builder
# Target  : Xiaomi POCO C40 (frost / JLQ JR510, 4GB RAM)
# Outputs : out/kernel/Image.gz
#           out/kernel/AnyKernel3-frost-ksu.zip
#           out/kernel/SHA256SUMS.txt
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "${SCRIPT_DIR}/../lib/common.sh"

usage() {
    cat <<'EOF'
Usage:
  kernel/build_kernel.sh [--jobs <N>] [--clean]

Options:
  --jobs, -j <N>   Parallel compilation jobs (default: nproc)
  --clean          Wipe intermediate Kbuild output before compiling
  -h, --help       Show this help message
EOF
}

BUILD_JOBS="${JOBS:-$(command -v nproc >/dev/null 2>&1 && nproc || echo 4)}"
CLEAN_BUILD=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --jobs|-j)
            BUILD_JOBS="${2:?Missing value for $1}"
            shift 2
            ;;
        --clean)
            CLEAN_BUILD=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown argument to build_kernel.sh: $1"
            ;;
    esac
done

[[ "${BUILD_JOBS}" =~ ^[1-9][0-9]*$ ]] || die "Invalid --jobs count: '${BUILD_JOBS}'"

require_linux_vds
ensure_dirs
require_cmd git make bc bison flex cpio zip gzip tar curl sha256sum python3 sed awk grep find

KERNEL_SRC_DIR="${WORK_PATH}/kernel_src"
KERNEL_BUILD_OUT="${WORK_PATH}/kernel_out"
KSU_SRC_DIR="${WORK_PATH}/KernelSU-Next"
AK3_SRC_DIR="${WORK_PATH}/AnyKernel3"
AK3_STAGE_DIR="${WORK_PATH}/ak3_stage"
OUT_KERNEL_DIR="${OUT_PATH}/kernel"

CLANG_DIR="${FORGE_ROOT}/toolchain/${CLANG_REVISION}"
if [[ ! -x "${CLANG_DIR}/bin/clang" && -x "${WORK_PATH}/toolchain/${CLANG_REVISION}/bin/clang" ]]; then
    CLANG_DIR="${WORK_PATH}/toolchain/${CLANG_REVISION}"
fi

PATCH_0001="${SCRIPT_DIR}/patches/0001-pococ40-kernelsu-next-susfs.patch"
PATCH_0002="${SCRIPT_DIR}/patches/0002-kernelsu-next-susfs.patch"
PATCH_0003="${SCRIPT_DIR}/patches/0003-frost-jr510-hardware-fixes.patch"
FRAG_KSU="${SCRIPT_DIR}/configs/ksu_susfs.fragment"
FRAG_PERF="${SCRIPT_DIR}/configs/frost_perf_4gb.fragment"
AK3_SCRIPT="${SCRIPT_DIR}/anykernel/anykernel.sh"

for req_file in "${PATCH_0001}" "${PATCH_0002}" "${PATCH_0003}" "${FRAG_KSU}" "${FRAG_PERF}" "${AK3_SCRIPT}"; do
    [[ -f "${req_file}" ]] || die "Missing required kernel asset: ${req_file}"
done

setup_clang_toolchain() {
    if [[ -x "${CLANG_DIR}/bin/clang" && -x "${CLANG_DIR}/bin/ld.lld" ]]; then
        log_info "Using cached AOSP toolchain: ${CLANG_DIR}"
        return 0
    fi

    log_info "Provisioning AOSP ${CLANG_REVISION} toolchain -> ${CLANG_DIR}"
    mkdir -p "$(dirname "${CLANG_DIR}")"

    if clone_pinned_git "${CLANG_GIT_REPO}" "${CLANG_COMMIT}" "${CLANG_DIR}"; then
        log_ok "Cloned ${CLANG_REVISION} @ ${CLANG_COMMIT:0:12}"
    else
        log_warn "Git clone of ${CLANG_REVISION} failed; falling back to AOSP archive..."
        rm -rf "${CLANG_DIR}"
        mkdir -p "${CLANG_DIR}"
        local archive_path="${DOWNLOAD_PATH}/${CLANG_REVISION}.tar.gz"
        download_file "${CLANG_ARCHIVE_URL}" "${archive_path}"
        tar -xzf "${archive_path}" -C "${CLANG_DIR}"
    fi

    [[ -x "${CLANG_DIR}/bin/clang" ]] || die "clang binary missing in ${CLANG_DIR}/bin"
    [[ -x "${CLANG_DIR}/bin/ld.lld" ]] || die "ld.lld binary missing in ${CLANG_DIR}/bin"
}

prepare_sources_and_patches() {
    log_info "Checking out Xiaomi frost-r-oss kernel @ ${KERNEL_COMMIT:0:12}..."
    clone_pinned_git "${KERNEL_REPO}" "${KERNEL_COMMIT}" "${KERNEL_SRC_DIR}" "${KERNEL_BRANCH}"
    git -C "${KERNEL_SRC_DIR}" reset --hard "${KERNEL_COMMIT}"
    git -C "${KERNEL_SRC_DIR}" clean -fdx

    log_info "Checking out KernelSU-Next @ ${KSU_COMMIT:0:12}..."
    clone_pinned_git "${KSU_REPO}" "${KSU_COMMIT}" "${KSU_SRC_DIR}"
    git -C "${KSU_SRC_DIR}" reset --hard "${KSU_COMMIT}"
    git -C "${KSU_SRC_DIR}" clean -fdx
    if [[ -f "${KSU_SRC_DIR}/.git/shallow" ]]; then
        git -C "${KSU_SRC_DIR}" fetch --unshallow --tags origin 2>/dev/null || true
    else
        git -C "${KSU_SRC_DIR}" fetch --tags origin 2>/dev/null || true
    fi
    git -C "${KSU_SRC_DIR}" checkout -f "${KSU_COMMIT}"

    log_info "Applying 0002-kernelsu-next-susfs.patch to KernelSU-Next..."
    git -C "${KSU_SRC_DIR}" apply --check "${PATCH_0002}"
    git -C "${KSU_SRC_DIR}" apply "${PATCH_0002}"

    log_info "Applying 0001-pococ40-kernelsu-next-susfs.patch to kernel tree..."
    git -C "${KERNEL_SRC_DIR}" apply --check "${PATCH_0001}"
    git -C "${KERNEL_SRC_DIR}" apply "${PATCH_0001}"

    log_info "Applying 0003-frost-jr510-hardware-fixes.patch to kernel tree..."
    git -C "${KERNEL_SRC_DIR}" apply --check "${PATCH_0003}"
    git -C "${KERNEL_SRC_DIR}" apply "${PATCH_0003}"

    log_info "Linking KernelSU-Next into drivers/kernelsu..."
    ln -sfn "${KSU_SRC_DIR}/kernel" "${KERNEL_SRC_DIR}/drivers/kernelsu"
    [[ -f "${KERNEL_SRC_DIR}/drivers/kernelsu/Kconfig" ]] || die "drivers/kernelsu/Kconfig link verification failed"

    # Verify Xiaomi staging rtmm/ktrace stubs & Kconfig/Makefile wiring
    local staging_kcfg="${KERNEL_SRC_DIR}/drivers/staging/Kconfig"
    local staging_mk="${KERNEL_SRC_DIR}/drivers/staging/Makefile"

    if ! grep -Fq 'source "drivers/staging/rtmm/Kconfig"' "${staging_kcfg}"; then
        sed -i '/^endif # STAGING/i source "drivers/staging/rtmm/Kconfig"' "${staging_kcfg}"
    fi
    if ! grep -Fq 'source "drivers/staging/ktrace/Kconfig"' "${staging_kcfg}"; then
        sed -i '/^endif # STAGING/i source "drivers/staging/ktrace/Kconfig"' "${staging_kcfg}"
    fi
    if ! grep -Eq 'obj-\$\(CONFIG_RTMM\)[[:space:]]*\+=[[:space:]]*rtmm/' "${staging_mk}"; then
        printf '\nobj-$(CONFIG_RTMM)\t\t+= rtmm/\n' >> "${staging_mk}"
    fi
    if ! grep -Eq 'obj-\$\(CONFIG_KTRACE\)[[:space:]]*\+=[[:space:]]*ktrace/' "${staging_mk}"; then
        printf 'obj-$(CONFIG_KTRACE)\t\t+= ktrace/\n' >> "${staging_mk}"
    fi

    for stub_path in \
        "${KERNEL_SRC_DIR}/drivers/staging/rtmm/Kconfig" \
        "${KERNEL_SRC_DIR}/drivers/staging/rtmm/Makefile" \
        "${KERNEL_SRC_DIR}/drivers/staging/ktrace/Kconfig" \
        "${KERNEL_SRC_DIR}/drivers/staging/ktrace/Makefile" \
        "${KERNEL_SRC_DIR}/include/linux/rtmm.h" \
        "${KERNEL_SRC_DIR}/include/linux/ktrace.h"; do
        [[ -f "${stub_path}" ]] || die "Missing expected Xiaomi staging stub after patching: ${stub_path}"
    done
    log_ok "Kernel & KernelSU-Next trees patched cleanly."
}

assert_cfg_exact() {
    local cfg_file="$1"
    local expected_line="$2"
    if ! grep -Fxq "${expected_line}" "${cfg_file}"; then
        local sym="${expected_line%%=*}"
        sym="${sym#\# }"
        sym="${sym%% *}"
        local actual
        actual="$(grep -E "^(${sym}=|# ${sym} is not set)" "${cfg_file}" || echo "<absent>")"
        die "Kernel .config assertion failed: expected '${expected_line}', found '${actual}'"
    fi
}

configure_and_verify_dotconfig() {
    if [[ "${CLEAN_BUILD}" -eq 1 && -d "${KERNEL_BUILD_OUT}" ]]; then
        log_info "Cleaning previous kernel build directory: ${KERNEL_BUILD_OUT}"
        rm -rf "${KERNEL_BUILD_OUT}"
    fi
    mkdir -p "${KERNEL_BUILD_OUT}"

    local -a vendor_frag_paths=()
    local rel_frag
    for rel_frag in ${KERNEL_VENDOR_FRAGMENTS}; do
        [[ -f "${KERNEL_SRC_DIR}/${rel_frag}" ]] || die "Vendor config fragment not found: ${KERNEL_SRC_DIR}/${rel_frag}"
        vendor_frag_paths+=("${KERNEL_SRC_DIR}/${rel_frag}")
    done

    log_info "Generating base defconfig (${KERNEL_DEFCONFIG_BASE})..."
    make -C "${KERNEL_SRC_DIR}" "${MAKE_ARGS[@]}" "${KERNEL_DEFCONFIG_BASE}"

    log_info "Merging JR510 JGKI vendor fragments + KSU/SUSFS + 4GB perf fragments..."
    (
        cd "${KERNEL_BUILD_OUT}"
        KCONFIG_CONFIG="${KERNEL_BUILD_OUT}/.config" \
            bash "${KERNEL_SRC_DIR}/scripts/kconfig/merge_config.sh" \
            -m -O "${KERNEL_BUILD_OUT}" \
            "${KERNEL_BUILD_OUT}/.config" \
            "${vendor_frag_paths[@]}" \
            "${FRAG_KSU}" \
            "${FRAG_PERF}"
    )

    log_info "Resolving final Kconfig dependencies via olddefconfig..."
    make -C "${KERNEL_SRC_DIR}" "${MAKE_ARGS[@]}" olddefconfig

    local dotconfig="${KERNEL_BUILD_OUT}/.config"
    local -a required_lines=(
        "CONFIG_ARCH_JLQ=y"
        "CONFIG_CC_IS_CLANG=y"
        "CONFIG_LD_IS_LLD=y"
        "CONFIG_MODULES=y"
        "CONFIG_MODVERSIONS=y"
        "CONFIG_SHADOW_CALL_STACK=y"
        "CONFIG_SHADOW_CALL_STACK_VMAP=y"
        "CONFIG_KSU=y"
        "CONFIG_KSU_MANUAL_HOOK=y"
        "# CONFIG_KSU_DEBUG is not set"
        "CONFIG_KSU_SUSFS=y"
        "CONFIG_KSU_SUSFS_SUS_PATH=y"
        "CONFIG_KSU_SUSFS_SUS_MOUNT=y"
        "CONFIG_KSU_SUSFS_SUS_KSTAT=y"
        "CONFIG_KSU_SUSFS_SPOOF_UNAME=y"
        "# CONFIG_KSU_SUSFS_ENABLE_LOG is not set"
        "CONFIG_KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS=y"
        "CONFIG_KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG=y"
        "CONFIG_KSU_SUSFS_OPEN_REDIRECT=y"
        "CONFIG_KSU_SUSFS_SUS_MAP=y"
        "CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER=y"
        "CONFIG_OVERLAY_FS=y"
        "CONFIG_TMPFS_XATTR=y"
        "CONFIG_TMPFS_POSIX_ACL=y"
        "CONFIG_TCP_CONG_ADVANCED=y"
        "CONFIG_TCP_CONG_BBR=y"
        "CONFIG_DEFAULT_BBR=y"
        "CONFIG_DEFAULT_TCP_CONG=\"bbr\""
        "CONFIG_NET_SCHED=y"
        "CONFIG_NET_SCH_DEFAULT=y"
        "CONFIG_DEFAULT_FQ=y"
        "CONFIG_DEFAULT_NET_SCH=\"fq\""
        "CONFIG_NET_SCH_FQ=y"
        "CONFIG_NET_SCH_FQ_CODEL=y"
        "CONFIG_ZRAM=y"
        "CONFIG_ZRAM_WRITEBACK=y"
        "CONFIG_CRYPTO_LZ4=y"
        "CONFIG_CRYPTO_LZ4HC=y"
        "CONFIG_CRYPTO_ZSTD=y"
    )

    local line
    for line in "${required_lines[@]}"; do
        assert_cfg_exact "${dotconfig}" "${line}"
    done
    log_ok "Verified all ${#required_lines[@]} critical KABI, KSU-Next, SUSFS & 4GB perf symbols in .config"
}

package_anykernel_zip() {
    local built_image_gz="$1"
    local out_zip="$2"

    log_info "Checking out AnyKernel3 @ ${AK3_COMMIT:0:12}..."
    clone_pinned_git "${AK3_REPO}" "${AK3_COMMIT}" "${AK3_SRC_DIR}"
    git -C "${AK3_SRC_DIR}" reset --hard "${AK3_COMMIT}"
    git -C "${AK3_SRC_DIR}" clean -fdx

    rm -rf "${AK3_STAGE_DIR}"
    mkdir -p "${AK3_STAGE_DIR}"
    cp -a "${AK3_SRC_DIR}/." "${AK3_STAGE_DIR}/"
    rm -rf "${AK3_STAGE_DIR}/.git" \
           "${AK3_STAGE_DIR}/.github" \
           "${AK3_STAGE_DIR}/.gitignore" \
           "${AK3_STAGE_DIR}/README.md" \
           "${AK3_STAGE_DIR}/modules" \
           "${AK3_STAGE_DIR}/patch" \
           "${AK3_STAGE_DIR}/ramdisk"

    cp -f "${AK3_SCRIPT}" "${AK3_STAGE_DIR}/anykernel.sh"
    chmod 0644 "${AK3_STAGE_DIR}/anykernel.sh"

    # Bypass mount_apex loop device probing that hangs TWRP on POCO C40 (frost)
    local ak3_updater="${AK3_STAGE_DIR}/META-INF/com/google/android/update-binary"
    [[ -f "${ak3_updater}" ]] || die "AnyKernel3 update-binary missing at ${ak3_updater}"
    sed -i 's/^[[:space:]]*mount_apex;$/    : # mount_apex skipped (avoids TWRP losetup hang on frost)/' "${ak3_updater}"
    if [[ -f "${AK3_STAGE_DIR}/tools/ak3-core.sh" ]]; then
        sed -i 's/^mount_apex() {/mount_apex() { return 0;/' "${AK3_STAGE_DIR}/tools/ak3-core.sh" || true
    fi
    grep -Fq 'mount_apex skipped' "${ak3_updater}" \
        || die "Failed to apply mount_apex TWRP losetup hang fix to AnyKernel3 update-binary"

    cp -f "${built_image_gz}" "${AK3_STAGE_DIR}/Image.gz"
    rm -f "${out_zip}"
    (
        cd "${AK3_STAGE_DIR}"
        zip -r9 -q "${out_zip}" . -x '*.git*'
    )
    [[ -s "${out_zip}" ]] || die "Failed to create AnyKernel3 archive: ${out_zip}"
}

setup_clang_toolchain
export PATH="${CLANG_DIR}/bin:${PATH}"
log_info "Active compiler: $(clang --version | head -n 1)"

MAKE_ARGS=(
    "O=${KERNEL_BUILD_OUT}"
    "ARCH=arm64"
    "SUBARCH=arm64"
    "CC=clang"
    "LD=ld.lld"
    "AR=llvm-ar"
    "NM=llvm-nm"
    "OBJCOPY=llvm-objcopy"
    "OBJDUMP=llvm-objdump"
    "STRIP=llvm-strip"
    "LLVM=1"
    "LLVM_IAS=1"
    "CROSS_COMPILE=aarch64-linux-gnu-"
    "CLANG_TRIPLE=aarch64-linux-gnu-"
    "KBUILD_BUILD_USER=frost"
    "KBUILD_BUILD_HOST=forge"
    "KCFLAGS=-D__ANDROID_COMMON_KERNEL__ -Wno-error -Wno-strict-prototypes -Wno-vla-extension"
)
if command -v arm-linux-gnueabi-as >/dev/null 2>&1; then
    MAKE_ARGS+=("CROSS_COMPILE_COMPAT=arm-linux-gnueabi-")
fi

prepare_sources_and_patches
configure_and_verify_dotconfig

log_info "Compiling Linux ${KERNEL_VERSION} Image.gz with ${BUILD_JOBS} parallel jobs..."
make -C "${KERNEL_SRC_DIR}" "${MAKE_ARGS[@]}" -j"${BUILD_JOBS}" Image.gz

BUILT_IMAGE_GZ="${KERNEL_BUILD_OUT}/arch/arm64/boot/Image.gz"
[[ -s "${BUILT_IMAGE_GZ}" ]] || die "Expected kernel output missing: ${BUILT_IMAGE_GZ}"
gzip -t "${BUILT_IMAGE_GZ}" || die "Built Image.gz failed gzip integrity verification"

mkdir -p "${OUT_KERNEL_DIR}"
cp -f "${BUILT_IMAGE_GZ}" "${OUT_KERNEL_DIR}/Image.gz"

OUT_AK3_ZIP="${OUT_KERNEL_DIR}/AnyKernel3-frost-ksu.zip"
package_anykernel_zip "${OUT_KERNEL_DIR}/Image.gz" "${OUT_AK3_ZIP}"

(
    cd "${OUT_KERNEL_DIR}"
    sha256sum Image.gz AnyKernel3-frost-ksu.zip > SHA256SUMS.txt
)

log_ok "Kernel artifacts ready in ${OUT_KERNEL_DIR}:"
while IFS= read -r sum_line; do
    log_ok "  ${sum_line}"
done < "${OUT_KERNEL_DIR}/SHA256SUMS.txt"
