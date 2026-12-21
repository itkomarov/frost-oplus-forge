#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Master VDS Build Orchestrator
# Target : POCO C40 (frost / JLQ JR510, 4GB/64GB)
# Output : OxygenOS 12.1 / RealmeUI 3.0 Custom Port + Linux 5.4.242 KSU-Next/SUSFS
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"

usage() {
    cat <<'EOF'
FROST OXYGEN/REALME FORGE — POCO C40 (frost / JLQ JR510 4GB/64GB) VDS Kitchen

Usage:
  ./forge.sh <command> [options]

Commands:
  setup-vds     Install all Ubuntu 22.04/24.04 VDS dependencies & Android image tools
  fetch         Download/verify stock frost firmware & OOS12/RealmeUI3 donor ROM
  kernel          Compile frost-r-oss 5.4.242 + KernelSU-Next + SUSFS + JR510 fixes
  prebuilt-kernel Download verified prebuilt 5.4.242 kernel from GitHub Releases
  hal-pack        Assemble frost JLQ JR510 HAL/sensor/BT/USB/IMS/backlight driver pack
  port-rom      Unpack stock + donor, flatten Oplus my_* partitions & bridge VNDK 30
  smali-patch   Patch framework.jar, services.jar & SystemUI bytecode for frost + perf
  tuning        Apply 4GB RAM ZRAM/PSI-LMKD, Mali-G52 GPU, Cortex-A55 ART & debloat
  media-dsp     Configure JR510 HW video codecs, SIA81xx DSP audio & Camera2 HAL3
  connectivity  Apply TCP BBR+FQ sysctl, qca_cld3 Wi-Fi, GNSS & RU/CIS VoLTE APNs
  power-thermal Configure 18W sgm4154x fast-charge, 6000mAh sh366101, JLQ tsens & Doze
  gaming        Install frost-gamed daemon for JR510 + Mali-G52 + nt36xxx touch IRQ
  stealth       Apply SUSFS v2.4.0 Verified Boot green spoof & banking stealth module
  custom-mods   Inject RealmeUI3/OOS12 flagship unlocks, frost RROs & KSU WebUI module
  ui-pack       Generate 60fps cyber bootanim, synth UI sounds & HiOS-style presets
  tui           Launch interactive Russian VDS Terminal Control Panel
  repack        Build sparse system.img, repacked boot.img (Header v3) & vbmeta.img
  package       Create final fastboot + TWRP release ZIPs with Windows/Linux scripts
  verify        Run offline static/unit verification suite (works on Windows & Linux)
  all           Execute full VDS build pipeline end-to-end (fetch -> package)

Options:
  --donor <path|url>     Path or URL to OxygenOS 12.1 / RealmeUI 3.0 / ColorOS 12.1 ZIP/IMG
  --stock <path|url>     Path or URL to POCO C40 V13.0.17.0.RGFRUXM fastboot/recovery package
  --profile <name>       Donor profile: realmeui3_max (default) | oxygenos12_clean | coloros12_full
  --jobs <N>             Parallel build jobs (default: nproc)
  --skip-kernel          Skip local kernel compile; auto-downloads prebuilt release if missing
  --prebuilt-kernel      Alias for --skip-kernel (uses prebuilt v1.0.0+ GitHub Release kernel)
  --skip-smali           Skip optional APK/JAR bytecode patching stage
EOF
}

DONOR_INPUT="${DONOR_INPUT:-}"
STOCK_INPUT="${STOCK_INPUT:-}"
DONOR_PROFILE="${DEFAULT_DONOR_PROFILE}"
BUILD_JOBS="${JOBS:-$(command -v nproc >/dev/null 2>&1 && nproc || echo 4)}"
SKIP_KERNEL=0
SKIP_SMALI=0

CMD="${1:-help}"
shift || true

while [[ $# -gt 0 ]]; do
    case "$1" in
        --donor)       DONOR_INPUT="${2:?Missing value for --donor}"; shift 2 ;;
        --stock)       STOCK_INPUT="${2:?Missing value for --stock}"; shift 2 ;;
        --profile)     DONOR_PROFILE="${2:?Missing value for --profile}"; shift 2 ;;
        --jobs|-j)     BUILD_JOBS="${2:?Missing value for --jobs}"; shift 2 ;;
        --skip-kernel|--prebuilt-kernel) SKIP_KERNEL=1; shift ;;
        --skip-smali)  SKIP_SMALI=1; shift ;;
        -h|--help)     usage; exit 0 ;;
        *)             die "Unknown option: $1 (see ./forge.sh --help)" ;;
    esac
done

export DONOR_INPUT STOCK_INPUT DONOR_PROFILE JOBS="${BUILD_JOBS}"

run_setup_vds()   { require_linux_vds; bash "${FORGE_ROOT}/kitchen/setup_vds.sh"; }
run_fetch()       { require_linux_vds; ensure_dirs; bash "${FORGE_ROOT}/kitchen/fetch_sources.sh" --profile "${DONOR_PROFILE}" ${DONOR_INPUT:+--donor "${DONOR_INPUT}"} ${STOCK_INPUT:+--stock "${STOCK_INPUT}"}; }
run_kernel()          { require_linux_vds; ensure_dirs; bash "${FORGE_ROOT}/kernel/build_kernel.sh" --jobs "${BUILD_JOBS}"; }
run_prebuilt_kernel() { ensure_dirs; python3 "${FORGE_ROOT}/tools/download_prebuilt_kernel.py"; }
run_hal_pack()    { ensure_dirs; bash "${FORGE_ROOT}/device/frost/hal/build_hal_pack.sh" --stock-dir "${STOCK_EXTRACTED}" --out-dir "${OUT_PATH}/hal_pack"; }
run_port_rom()    { require_linux_vds; ensure_dirs; python3 "${FORGE_ROOT}/kitchen/port_oplus.py" --stock-dir "${STOCK_EXTRACTED}" --donor-dir "${DONOR_EXTRACTED}" --staging-dir "${STAGE_ROOTFS}" --hal-dir "${OUT_PATH}/hal_pack" --profile "${DONOR_PROFILE}"; }
run_smali_patch() { require_linux_vds; ensure_dirs; python3 "${FORGE_ROOT}/patches/smali/patch_framework.py" --staging-dir "${STAGE_ROOTFS}" --work-dir "${WORK_PATH}/smali_work"; }
run_tuning()      { ensure_dirs; python3 "${FORGE_ROOT}/tuning/apply_tuning.py" --staging-dir "${STAGE_ROOTFS}" --profile "4gb"; }
run_media_dsp()   { ensure_dirs; python3 "${FORGE_ROOT}/media_dsp/inject_media_dsp.py" --staging-dir "${STAGE_ROOTFS}" --profile "${DONOR_PROFILE}"; }
run_connectivity(){ ensure_dirs; python3 "${FORGE_ROOT}/connectivity/inject_connectivity.py" --staging-dir "${STAGE_ROOTFS}" --profile "${DONOR_PROFILE}"; }
run_power_thermal(){ ensure_dirs; python3 "${FORGE_ROOT}/power_thermal/inject_power_thermal.py" --staging-dir "${STAGE_ROOTFS}" --profile "${DONOR_PROFILE}"; }
run_gaming()      { ensure_dirs; python3 "${FORGE_ROOT}/gaming_engine/inject_gaming.py" --staging-dir "${STAGE_ROOTFS}" --profile "${DONOR_PROFILE}"; }
run_stealth()     { ensure_dirs; python3 "${FORGE_ROOT}/security_spoof/inject_spoof.py" --staging-dir "${STAGE_ROOTFS}" --profile "${DONOR_PROFILE}"; }
run_custom_mods() { ensure_dirs; python3 "${FORGE_ROOT}/customizations/inject_customizations.py" --staging-dir "${STAGE_ROOTFS}" --profile "${DONOR_PROFILE}"; }
run_ui_pack()     { ensure_dirs; python3 "${FORGE_ROOT}/themes_and_ui/inject_ui_pack.py" --staging-dir "${STAGE_ROOTFS}" --profile "${DONOR_PROFILE}"; }
run_tui()         { python3 "${FORGE_ROOT}/tools/frost_tui.py"; }
run_repack()      {
    require_linux_vds
    ensure_dirs
    if [[ ! -s "${OUT_PATH}/kernel/Image.gz" ]]; then
        log_warn "out/kernel/Image.gz missing before repack; fetching prebuilt kernel release..."
        run_prebuilt_kernel
    fi
    if [[ -f "${STOCK_EXTRACTED}/boot.img" ]]; then
        bash "${FORGE_ROOT}/kernel/repack_boot.sh" \
            --stock-boot "${STOCK_EXTRACTED}/boot.img" \
            --kernel-gz "${OUT_PATH}/kernel/Image.gz" \
            --out-boot "${OUT_PATH}/boot.img"
        [[ -s "${OUT_PATH}/boot.img" ]] || die "repack_boot.sh failed to produce ${OUT_PATH}/boot.img"
    else
        die "Missing ${STOCK_EXTRACTED}/boot.img — run './forge.sh fetch' before './forge.sh repack'."
    fi
    python3 "${FORGE_ROOT}/flasher/vbmeta/make_vbmeta.py" --out "${OUT_PATH}/vbmeta.img"
    bash "${FORGE_ROOT}/kitchen/repack_images.sh" --staging-dir "${STAGE_ROOTFS}" --out-dir "${OUT_PATH}"
}
run_package()     {
    ensure_dirs
    python3 "${FORGE_ROOT}/flasher/package_release.py" --out-dir "${OUT_PATH}" --dist-dir "${DIST_PATH}" --profile "${DONOR_PROFILE}"
    if [[ -f "${FORGE_ROOT}/ota_recovery/make_twrp_zip.py" ]]; then
        python3 "${FORGE_ROOT}/ota_recovery/make_twrp_zip.py" --out-dir "${OUT_PATH}" --dist-dir "${DIST_PATH}" --profile "${DONOR_PROFILE}"
    fi
}
run_verify()      { python3 "${FORGE_ROOT}/tests/run_all_checks.py"; }

case "${CMD}" in
    setup-vds)   run_setup_vds ;;
    fetch)           run_fetch ;;
    kernel)          run_kernel ;;
    prebuilt-kernel) run_prebuilt_kernel ;;
    hal-pack)        run_hal_pack ;;
    port-rom)    run_port_rom ;;
    smali-patch) run_smali_patch ;;
    tuning)      run_tuning ;;
    media-dsp)   run_media_dsp ;;
    connectivity)run_connectivity ;;
    power-thermal)run_power_thermal ;;
    gaming)      run_gaming ;;
    stealth)     run_stealth ;;
    custom-mods) run_custom_mods ;;
    ui-pack)     run_ui_pack ;;
    tui)         run_tui ;;
    repack)      run_repack ;;
    package)     run_package ;;
    verify)      run_verify ;;
    all)
        require_linux_vds
        ensure_dirs
        log_info "=== STARTING FULL FROST OOS12/REALMEUI3 VDS BUILD (Profile: ${DONOR_PROFILE}, Jobs: ${BUILD_JOBS}) ==="
        run_fetch
        if [[ "${SKIP_KERNEL}" -eq 0 ]]; then
            run_kernel
        elif [[ -s "${OUT_PATH}/kernel/Image.gz" ]]; then
            log_info "Reusing existing prebuilt kernel at ${OUT_PATH}/kernel/Image.gz (--skip-kernel)"
        else
            log_info "Downloading prebuilt kernel from GitHub Releases (--skip-kernel)..."
            run_prebuilt_kernel
        fi
        run_hal_pack
        run_port_rom
        if [[ "${SKIP_SMALI}" -eq 0 ]]; then
            run_smali_patch
        fi
        run_tuning
        run_media_dsp
        run_connectivity
        run_power_thermal
        run_gaming
        run_stealth
        run_custom_mods
        run_ui_pack
        run_repack
        run_package
        log_ok "=== FULL RELEASE BUNDLE READY IN ${DIST_PATH} ==="
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        die "Unknown command '${CMD}'. Run './forge.sh --help'."
        ;;
esac
