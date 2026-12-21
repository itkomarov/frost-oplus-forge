# FROST OXYGEN/REALME FORGE — Architecture & Swarm Module Contract

## Target Hardware & Software Baseline
- **Device**: Xiaomi POCO C40 (`frost`), 4 GB LPDDR4x RAM / 64 GB eMMC 5.1
- **SoC**: JLQ JR510 (`aarch64`, 4x Cortex-A55 @ 2.0 GHz + 4x Cortex-A55 @ 1.5 GHz, ARM Mali-G52 MC1 Bifrost GPU)
- **Stock Vendor**: MIUI 13 Android 11 (`R`, `VNDK 30`), `V13.0.17.0.RGFRUXM`, A/B dynamic `super` (`9,797,894,144` bytes), Boot Image Header v3 (`lz4_legacy` ramdisk, **no `fastboot boot` support** in bootloader, `-S 4M` sparse chunks required in `fastbootd`).
- **Kernel**: `MiCode/Xiaomi_Kernel_OpenSource` (`frost-r-oss` @ `47cd8bd80c2c910ed35feadf16e41785fd114603`, Linux `5.4.242`), compiled with AOSP `clang-r416183b`, preserving full KABI compatibility (`CONFIG_SHADOW_CALL_STACK=y`, `CONFIG_SHADOW_CALL_STACK_VMAP=y`, module vermagic/CRC compat) with prebuilt stock `5.4.219` `vendor_boot` `.ko` modules (`mali_kbase.ko`, `jlq_ion_heaps_dlkm.ko`, `qca_cld3_wlan.ko`), plus **KernelSU-Next** (Manual Hooks), **SUSFS v2.4.0**, **TCP BBR + FQ**, **LZ4/LZ4HC/ZSTD ZRAM**, `icnss2` Wi-Fi probe retry, CPU cooling fix, DWC2 USB FunctionFS aligned transfer fix, and APR audio UAF fix.
- **ROM Payload**: Automated VDS OEM-Port Kitchen for **RealmeUI 3.0 / OxygenOS 12.1 / ColorOS 12.1** (Android 12 / SDK 31 on VNDK 30 vendor), flattening `system` + `system_ext` + `product` + Oplus `my_*` (`my_product`, `my_stock`, `my_heytap`, `my_region`, `my_bigball`, `my_manifest`, `my_carrier`, `my_company`, `my_engineering`) into a deduplicated System-as-Root (`SAS`) `system.img` while leaving stock `vendor_a/b` untouched.

## Shared Contracts & Rules for All Modules
1. **Configuration & Libraries**:
   - Shell scripts source `${FORGE_ROOT}/lib/common.sh` (which sources `configs/frost.env`).
   - Python scripts import from `lib.python_common` (`load_frost_env`, `load_partition_spec`, `write_text_lf`, `apply_prop_overrides`, `FsMetadataRegistry`, `sha256_file`).
   - Whenever any stage writes or modifies files inside `--staging-dir` (`work/staging_system`), register custom permissions/SELinux contexts via `FsMetadataRegistry.save_json(staging_dir.parent / "meta", "<stage>_fs_meta.json")` so `kitchen/repack_images.sh` merges them into `fs_config` + `file_contexts` when building `system.img` via `mkfs.erofs` / `mke2fs` + `e2fsdroid`.
2. **Line Endings**:
   - Every `.sh`, `.py`, `.patch`, `.fragment`, `.rc`, `.prop`, `.xml`, `.kl`, `.yml` file MUST be written with UTF-8 (no BOM) and LF (`\n`) line endings so scripts execute natively on Linux VDS without `^M` errors. Only `.ps1`/`.bat` use CRLF.
3. **CLI Interfaces Called by `forge.sh`**:
   - `kitchen/setup_vds.sh` (no args required)
   - `kitchen/fetch_sources.sh --profile <name> [--donor <path|url>] [--stock <path|url>]`
   - `kernel/build_kernel.sh [--jobs <N>]` -> outputs `out/kernel/Image.gz` and `out/kernel/AnyKernel3-frost-ksu.zip` + `out/kernel/SHA256SUMS.txt`
   - `kernel/repack_boot.sh --stock-boot <boot.img> --kernel-gz <Image.gz> --out-boot <out/boot.img>`
   - `device/frost/hal/build_hal_pack.sh --stock-dir <dir> --out-dir <out/hal_pack>`
   - `kitchen/port_oplus.py --stock-dir <dir> --donor-dir <dir> --staging-dir <dir> --hal-dir <out/hal_pack> --profile <name>`
   - `patches/smali/patch_framework.py --staging-dir <dir> --work-dir <dir>`
   - `tuning/apply_tuning.py --staging-dir <dir> --profile 4gb`
   - `media_dsp/inject_media_dsp.py --staging-dir <dir> --profile <name>`
   - `connectivity/inject_connectivity.py --staging-dir <dir> --profile <name>`
   - `customizations/inject_customizations.py --staging-dir <dir> --profile <name>`
   - `themes_and_ui/inject_ui_pack.py --staging-dir <dir> --profile <name>`
   - `tools/frost_tui.py` (interactive Russian VDS SSH dashboard), `tools/verify_donor.py`, `tools/bench_frost_adb.py`
   - `kitchen/repack_images.sh --staging-dir <dir> --out-dir <out>` -> outputs `out/system.img` (sparse, 4M chunk friendly)
   - `flasher/vbmeta/make_vbmeta.py --out <out/vbmeta.img>`
   - `flasher/package_release.py --out-dir <out> --dist-dir <dist> --profile <name>`
   - `tests/run_all_checks.py` -> runs comprehensive offline validation on both Windows and Linux.
4. **Git Policy**:
   - Worker agents MUST NOT run `git add`, `git commit`, `git reset`, or `git checkout` in `z:\zenincrack`. Coordinator handles all Git operations and GitHub pushes.
5. **Reference Assets**:
   - Reference files downloaded from upstream are also stored in `C:\Users\panchan\.gemini\antigravity\brain\553249a0-fd9d-4711-a92f-3419a0e46890\scratch\refs\` (`ksu_0001.patch`, `ksu_0002.patch`, `0003-frost-jr510-hardware-fixes.patch`, `ksu_fragment.config`, `anykernel.sh`, `Vendor_0666_Product_0888.kl`, `frost_ims_prop.json`, `frost_fm_prop.json`, `frost_vintf_matrix.xml`, `frost_wifi_config.xml`, `frost_ims_config.xml`, `lineage_frost_kernel1.config`, `libhubconnection-flush-fixed.so`).
