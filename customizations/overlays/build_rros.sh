#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Static RRO Overlay Compiler & Signer (Linux VDS)
# Compiles FrostFrameworkOverlay and FrostSystemUIOverlay into aligned, v1+v2+v3
# signed APKs and installs them into ${STAGE_DIR}/system/product/overlay/.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../lib/common.sh
source "${SCRIPT_DIR}/../../lib/common.sh"

STAGE_DIR="${STAGE_DIR:-${STAGE_ROOTFS}}"
BUILD_WORK_DIR="${WORK_PATH}/rro_build"
KEY_PK8=""
KEY_PEM=""
ANDROID_JAR=""

usage() {
    cat <<'EOF'
Usage: build_rros.sh [options]

Options:
  --staging-dir <dir>   Target staging rootfs directory (default: work/staging_system)
  --work-dir <dir>      Temporary RRO compile directory (default: work/rro_build)
  --android-jar <path>  Explicit path to android.jar or framework-res.apk
  --key-pk8 <path>      Optional PKCS#8 DER private key (.pk8)
  --cert-pem <path>     Optional X.509 certificate (.x509.pem)
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --staging-dir) STAGE_DIR="${2:?Missing value for --staging-dir}"; shift 2 ;;
        --work-dir)    BUILD_WORK_DIR="${2:?Missing value for --work-dir}"; shift 2 ;;
        --android-jar) ANDROID_JAR="${2:?Missing value for --android-jar}"; shift 2 ;;
        --key-pk8)     KEY_PK8="${2:?Missing value for --key-pk8}"; shift 2 ;;
        --cert-pem)    KEY_PEM="${2:?Missing value for --cert-pem}"; shift 2 ;;
        -h|--help)     usage; exit 0 ;;
        *)             die "Unknown argument to build_rros.sh: $1" ;;
    esac
done

require_linux_vds

export PATH="${FORGE_ROOT}/toolchain/bin:${PATH}"

if ! command -v aapt2 >/dev/null 2>&1 && ! command -v aapt >/dev/null 2>&1; then
    die "Neither 'aapt2' nor 'aapt' found in PATH. Run './forge.sh setup-vds' first."
fi
require_cmd zipalign apksigner openssl

resolve_framework_jar() {
    if [[ -n "${ANDROID_JAR}" && -f "${ANDROID_JAR}" ]]; then
        printf '%s\n' "${ANDROID_JAR}"
        return 0
    fi

    local candidates=(
        "${FORGE_ROOT}/toolchain/android.jar"
        "/usr/lib/android-sdk/platforms/android-33/android.jar"
        "/usr/lib/android-sdk/platforms/android-32/android.jar"
        "/usr/lib/android-sdk/platforms/android-31/android.jar"
        "/usr/lib/android-sdk/platforms/android-30/android.jar"
        "/usr/lib/android-sdk/platforms/android-29/android.jar"
        "/usr/lib/android-sdk/platforms/android-28/android.jar"
        "/usr/share/android-framework-res/framework-res.apk"
        "${STAGE_DIR}/system/framework/framework-res.apk"
    )

    local candidate
    for candidate in "${candidates[@]}"; do
        if [[ -f "${candidate}" ]]; then
            printf '%s\n' "${candidate}"
            return 0
        fi
    done

    local sdk_glob
    for sdk_glob in /usr/lib/android-sdk/platforms/android-*/android.jar "${ANDROID_HOME:-/opt/android-sdk}"/platforms/android-*/android.jar; do
        if [[ -f "${sdk_glob}" ]]; then
            printf '%s\n' "${sdk_glob}"
            return 0
        fi
    done

    die "Could not locate android.jar or staged framework-res.apk. Install google-android-platform or stage system/framework/framework-res.apk first."
}

prepare_signing_keys() {
    local key_dir="${BUILD_WORK_DIR}/keys"
    mkdir -p "${key_dir}"

    if [[ -n "${KEY_PK8}" && -f "${KEY_PK8}" && -n "${KEY_PEM}" && -f "${KEY_PEM}" ]]; then
        log_info "Using provided RRO signing certificate: ${KEY_PEM}"
        return 0
    fi

    KEY_PK8="${key_dir}/frost_rro_ephemeral.pk8"
    KEY_PEM="${key_dir}/frost_rro_ephemeral.x509.pem"
    local raw_key="${key_dir}/frost_rro_ephemeral.key.pem"

    if [[ ! -f "${KEY_PK8}" || ! -f "${KEY_PEM}" ]]; then
        log_info "Generating ephemeral RSA-2048 PKCS#8 + X.509 signing key via openssl..."
        openssl genrsa -out "${raw_key}" 2048 >/dev/null 2>&1
        openssl req -new -x509 -key "${raw_key}" -out "${KEY_PEM}" -days 10000 \
            -subj "/C=US/ST=California/L=MountainView/O=FrostForge/OU=POCO_C40/CN=org.frost.overlay" >/dev/null 2>&1
        openssl pkcs8 -topk8 -inform PEM -outform DER -in "${raw_key}" -out "${KEY_PK8}" -nocrypt >/dev/null 2>&1
        rm -f "${raw_key}"
    fi
}

compile_single_overlay() {
    local overlay_name="$1"
    local framework_jar="$2"
    local src_dir="${SCRIPT_DIR}/${overlay_name}"
    local out_overlay_dir="${STAGE_DIR}/system/product/overlay/${overlay_name}"
    local obj_dir="${BUILD_WORK_DIR}/${overlay_name}"

    [[ -d "${src_dir}" ]] || die "Overlay source directory missing: ${src_dir}"
    rm -rf "${obj_dir}"
    mkdir -p "${obj_dir}" "${out_overlay_dir}"

    local unsigned_apk="${obj_dir}/${overlay_name}-unaligned.apk"
    local aligned_apk="${obj_dir}/${overlay_name}-aligned.apk"
    local final_apk="${STAGE_DIR}/system/product/overlay/${overlay_name}.apk"
    rm -rf "${out_overlay_dir}"

    log_info "Compiling RRO overlay: ${overlay_name}..."
    if command -v aapt2 >/dev/null 2>&1; then
        local compiled_zip="${obj_dir}/compiled_res.zip"
        aapt2 compile --dir "${src_dir}/res" -o "${compiled_zip}"
        aapt2 link \
            -o "${unsigned_apk}" \
            -I "${framework_jar}" \
            --manifest "${src_dir}/AndroidManifest.xml" \
            --min-sdk-version 30 \
            --target-sdk-version 31 \
            "${compiled_zip}"
    else
        aapt package -f \
            -M "${src_dir}/AndroidManifest.xml" \
            -S "${src_dir}/res" \
            -I "${framework_jar}" \
            --min-sdk-version 30 \
            --target-sdk-version 31 \
            --auto-add-overlay \
            -F "${unsigned_apk}"
    fi

    zipalign -f -p 4 "${unsigned_apk}" "${aligned_apk}"

    apksigner sign \
        --key "${KEY_PK8}" \
        --cert "${KEY_PEM}" \
        --v1-signing-enabled true \
        --v2-signing-enabled true \
        --v3-signing-enabled true \
        --out "${final_apk}" \
        "${aligned_apk}"

    apksigner verify "${final_apk}"
    chmod 0644 "${final_apk}"
    log_ok "Installed signed RRO -> ${final_apk} ($(sha256_of "${final_apk}" | cut -c1-12)...)"
}

mkdir -p "${BUILD_WORK_DIR}" "${STAGE_DIR}/system/product/overlay"
FRAMEWORK_REF="$(resolve_framework_jar)"
log_info "Resolved Android framework reference: ${FRAMEWORK_REF}"
prepare_signing_keys

compile_single_overlay "FrostFrameworkOverlay" "${FRAMEWORK_REF}"
compile_single_overlay "FrostSystemUIOverlay" "${FRAMEWORK_REF}"

log_ok "All Frost static RRO overlays compiled and installed into ${STAGE_DIR}/system/product/overlay/"
