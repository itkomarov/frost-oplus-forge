#!/usr/bin/env bash
# ==============================================================================
# FROST OXYGEN/REALME FORGE — Idempotent Ubuntu 22.04 / 24.04 x86_64 VDS Setup
# Installs APT build dependencies and standalone Android partition/image tools
# into ${FORGE_ROOT}/toolchain/bin/ (and /usr/local/bin for global PATH reach).
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "${SCRIPT_DIR}/../lib/common.sh"

require_linux_vds
ensure_dirs

ARCH="$(uname -m)"
if [[ "${ARCH}" != "x86_64" ]]; then
    die "kitchen/setup_vds.sh requires an x86_64 Linux VDS (detected: ${ARCH})."
fi

TOOLCHAIN_DIR="${FORGE_ROOT}/toolchain"
TOOLCHAIN_BIN="${TOOLCHAIN_DIR}/bin"
TOOLCHAIN_SRC="${TOOLCHAIN_DIR}/src"
TOOLCHAIN_OPT="${TOOLCHAIN_DIR}/opt"
mkdir -p "${TOOLCHAIN_BIN}" "${TOOLCHAIN_SRC}" "${TOOLCHAIN_OPT}"

export PATH="${TOOLCHAIN_BIN}:/usr/local/bin:${PATH}"
export DEBIAN_FRONTEND=noninteractive

# ------------------------------------------------------------------------------
# 1. APT Repository & Core Package Installation (Ubuntu 22.04 / 24.04)
# ------------------------------------------------------------------------------
install_apt_packages() {
    log_info "Updating APT package indices on $(uname -sr)..."
    run_as_root apt-get update -y

    run_as_root apt-get install -y --no-install-recommends \
        ca-certificates \
        software-properties-common \
        gnupg

    # Ensure universe is enabled on minimal cloud VDS templates
    if command -v add-apt-repository >/dev/null 2>&1; then
        run_as_root add-apt-repository -y universe >/dev/null 2>&1 || true
        run_as_root apt-get update -y
    fi

    local core_pkgs=(
        git
        aria2
        curl
        wget
        jq
        python3
        python3-pip
        python3-venv
        python3-protobuf
        openjdk-17-jdk-headless
        build-essential
        clang
        cmake
        ninja-build
        pkg-config
        golang-go
        bc
        bison
        flex
        libssl-dev
        libelf-dev
        zlib1g-dev
        liblz4-dev
        libzstd-dev
        libpcre2-dev
        libselinux1-dev
        libgtest-dev
        libfmt-dev
        cpio
        lz4
        zstd
        brotli
        unzip
        zip
        p7zip-full
        erofs-utils
        android-sdk-libsparse-utils
        e2fsprogs
        openssl
        shellcheck
        rsync
        file
    )

    log_info "Installing core VDS build & filesystem packages..."
    run_as_root apt-get install -y --no-install-recommends "${core_pkgs[@]}"

    # Android APK/DEX utilities: install from APT when present on this Ubuntu release;
    # standalone fallbacks below guarantee availability on minimal / 24.04 mirrors.
    local optional_android_pkgs=(
        aapt
        apksigner
        zipalign
        apktool
        smali
    )
    local pkg
    for pkg in "${optional_android_pkgs[@]}"; do
        if apt-cache show "${pkg}" >/dev/null 2>&1; then
            run_as_root apt-get install -y --no-install-recommends "${pkg}" || \
                log_warn "APT install of '${pkg}' skipped; standalone binary will be provisioned."
        else
            log_info "Package '${pkg}' not in APT mirror; provisioning standalone tool."
        fi
    done
}

# ------------------------------------------------------------------------------
# 2. Standalone payload-dumper-go (OTA payload.bin extractor)
# ------------------------------------------------------------------------------
install_payload_dumper_go() {
    if [[ -x "${TOOLCHAIN_BIN}/payload-dumper-go" ]]; then
        log_ok "payload-dumper-go already installed: ${TOOLCHAIN_BIN}/payload-dumper-go"
        return 0
    fi

    local ver="1.2.2"
    local archive="${DOWNLOAD_PATH}/tools/payload-dumper-go_${ver}_linux_amd64.tar.gz"
    local url="https://github.com/ssut/payload-dumper-go/releases/download/${ver}/payload-dumper-go_${ver}_linux_amd64.tar.gz"
    local tmp_extract="${TOOLCHAIN_SRC}/payload-dumper-go-extract"

    rm -rf "${tmp_extract}"
    mkdir -p "${tmp_extract}"

    if download_file "${url}" "${archive}"; then
        tar -xzf "${archive}" -C "${tmp_extract}"
        if [[ -f "${tmp_extract}/payload-dumper-go" ]]; then
            install -m 0755 "${tmp_extract}/payload-dumper-go" "${TOOLCHAIN_BIN}/payload-dumper-go"
            rm -rf "${tmp_extract}"
            log_ok "Installed payload-dumper-go v${ver}"
            return 0
        fi
    fi

    log_warn "Release archive unavailable; compiling payload-dumper-go from source via Go..."
    GOBIN="${TOOLCHAIN_BIN}" go install github.com/ssut/payload-dumper-go@latest
    [[ -x "${TOOLCHAIN_BIN}/payload-dumper-go" ]] || die "Failed to build payload-dumper-go"
    log_ok "Compiled payload-dumper-go into ${TOOLCHAIN_BIN}/payload-dumper-go"
}

# ------------------------------------------------------------------------------
# 3. Standalone lpunpack & lpmake (Android Dynamic Super Partition tools)
# ------------------------------------------------------------------------------
install_lpunpack_lpmake() {
    if [[ -x "${TOOLCHAIN_BIN}/lpunpack" && -x "${TOOLCHAIN_BIN}/lpmake" ]]; then
        log_ok "lpunpack & lpmake already installed in ${TOOLCHAIN_BIN}"
        return 0
    fi

    local repo_dir="${TOOLCHAIN_SRC}/lpunpack_and_lpmake"
    local repo_url="https://github.com/LonelyFool/lpunpack_and_lpmake.git"

    log_info "Building lpunpack & lpmake from ${repo_url}..."
    if [[ ! -d "${repo_dir}/.git" ]]; then
        rm -rf "${repo_dir}"
        git clone --depth=1 --recurse-submodules "${repo_url}" "${repo_dir}"
    else
        git -C "${repo_dir}" submodule update --init --recursive
    fi

    # LonelyFool/lpunpack_and_lpmake uses a custom shell build (no CMakeLists.txt).
    # Build only the required AOSP static libs + lpunpack/lpmake against system libcrypto.
    (
        cd "${repo_dir}"
        mkdir -p lib/lib bin
        local cc="clang"
        local cxx="clang++"
        local ar="ar"
        local cflags=(-O2 -fPIC)
        local cxxflags=(-std=c++17 -O2 -fPIC -include cstdint -include cstring -Wno-deprecated-declarations)

        (
            cd lib/liblog
            rm -f ./*.o
            "${cxx}" "${cxxflags[@]}" -I../include -Iinclude -I../base/include \
                -DLIBLOG_LOG_TAG=1006 -DSNET_EVENT_LOG_TAG=1397638484 \
                -c log_event_list.cpp log_event_write.cpp logger_name.cpp logger_read.cpp \
                   logger_write.cpp logprint.cpp properties.cpp event_tag_map.cpp
            "${ar}" rcs ../lib/liblog.a ./*.o
            rm -f ./*.o
        )
        (
            cd lib/zlib
            rm -f ./*.o
            "${cc}" "${cflags[@]}" -I. -DHAVE_HIDDEN -DZLIB_CONST \
                -c adler32.c compress.c cpu_features.c crc32.c deflate.c gzclose.c \
                   gzlib.c gzread.c gzwrite.c infback.c inflate.c inftrees.c inffast.c \
                   trees.c uncompr.c zutil.c
            "${ar}" rcs ../lib/libz.a ./*.o
            rm -f ./*.o
        )
        (
            cd lib/base
            rm -f ./*.o
            "${cxx}" "${cxxflags[@]}" -I../include \
                -c abi_compatibility.cpp chrono_utils.cpp file.cpp liblog_symbols.cpp \
                   logging.cpp mapped_file.cpp parsebool.cpp parsenetaddress.cpp \
                   process.cpp properties.cpp stringprintf.cpp strings.cpp threads.cpp \
                   test_utils.cpp errors_unix.cpp
            "${ar}" rcs ../lib/libbase.a ./*.o
            rm -f ./*.o
        )
        (
            cd lib/libsparse
            rm -f ./*.o
            "${cxx}" "${cxxflags[@]}" -I../include \
                -c backed_block.cpp output_file.cpp sparse.cpp sparse_crc32.cpp \
                   sparse_err.cpp sparse_read.cpp
            "${ar}" rcs ../lib/libsparse.a ./*.o
            rm -f ./*.o
        )
        (
            cd lib/fmtlib
            rm -f ./*.o
            "${cxx}" "${cxxflags[@]}" -Iinclude -c src/format.cc
            "${ar}" rcs ../lib/fmtlib.a ./*.o
            rm -f ./*.o
        )
        (
            cd lib/liblp
            rm -f ./*.o
            "${cxx}" "${cxxflags[@]}" -I../include -D_FILE_OFFSET_BITS=64 \
                -c builder.cpp images.cpp partition_opener.cpp property_fetcher.cpp \
                   reader.cpp utility.cpp writer.cpp
            "${ar}" rcs ../lib/liblp.a ./*.o
            rm -f ./*.o
        )
        (
            cd lib/ext4_utils
            rm -f ./*.o
            "${cxx}" "${cxxflags[@]}" -I../include -fno-strict-aliasing \
                -c ext4_utils.cpp wipe.cpp ext4_sb.cpp
            "${ar}" rcs ../lib/libext4_utils.a ./*.o
            rm -f ./*.o
        )
        (
            cd partition_tools
            local link_libs=(
                ../lib/lib/liblp.a
                ../lib/lib/libsparse.a
                ../lib/lib/libext4_utils.a
                ../lib/lib/libz.a
                ../lib/lib/libbase.a
                ../lib/lib/fmtlib.a
                ../lib/lib/liblog.a
                -lcrypto
                -lpthread
            )
            "${cxx}" "${cxxflags[@]}" -I../lib/include -D_FILE_OFFSET_BITS=64 \
                -o ../bin/lpmake lpmake.cc "${link_libs[@]}"
            "${cxx}" "${cxxflags[@]}" -I../lib/include -D_FILE_OFFSET_BITS=64 \
                -o ../bin/lpunpack lpunpack.cc "${link_libs[@]}"
        )
    )

    local bin_name
    for bin_name in lpunpack lpmake; do
        local found_bin="${repo_dir}/bin/${bin_name}"
        [[ -x "${found_bin}" ]] || die "Failed to locate compiled ${bin_name} at ${found_bin}"
        install -m 0755 "${found_bin}" "${TOOLCHAIN_BIN}/${bin_name}"
    done
    log_ok "Installed lpunpack & lpmake into ${TOOLCHAIN_BIN}"
}

# ------------------------------------------------------------------------------
# 4. Standalone magiskboot (Boot Image Header v3 / lz4_legacy unpacker)
# ------------------------------------------------------------------------------
install_magiskboot() {
    if [[ -x "${TOOLCHAIN_BIN}/magiskboot" ]]; then
        log_ok "magiskboot already installed: ${TOOLCHAIN_BIN}/magiskboot"
        return 0
    fi

    local magisk_ver="v28.1"
    local apk_path="${DOWNLOAD_PATH}/tools/Magisk-${magisk_ver}.apk"
    local url="https://github.com/topjohnwu/Magisk/releases/download/${magisk_ver}/Magisk-${magisk_ver}.apk"
    local fallback_url="https://github.com/topjohnwu/Magisk/releases/download/v27.0/Magisk-v27.0.apk"

    if ! download_file "${url}" "${apk_path}"; then
        apk_path="${DOWNLOAD_PATH}/tools/Magisk-v27.0.apk"
        download_file "${fallback_url}" "${apk_path}"
    fi

    local tmp_dir="${TOOLCHAIN_SRC}/magisk-extract"
    rm -rf "${tmp_dir}"
    mkdir -p "${tmp_dir}"
    unzip -qo "${apk_path}" "lib/x86_64/libmagiskboot.so" -d "${tmp_dir}"
    [[ -f "${tmp_dir}/lib/x86_64/libmagiskboot.so" ]] || die "libmagiskboot.so missing from Magisk APK"

    install -m 0755 "${tmp_dir}/lib/x86_64/libmagiskboot.so" "${TOOLCHAIN_BIN}/magiskboot"
    rm -rf "${tmp_dir}"
    log_ok "Installed standalone Linux x86_64 magiskboot"
}

# ------------------------------------------------------------------------------
# 5. Android e2fsdroid & Build-Tools (aapt, aapt2, zipalign, apksigner)
# ------------------------------------------------------------------------------
install_android_sdk_tools() {
    # Google Platform-Tools r33.0.2 is the last official Linux x86_64 release
    # bundling prebuilt e2fsdroid + Android mke2fs with matching lib64/ RPATH.
    if [[ ! -x "${TOOLCHAIN_BIN}/e2fsdroid" ]]; then
        local pt_zip="${DOWNLOAD_PATH}/tools/platform-tools_r33.0.2-linux.zip"
        local pt_url="https://dl.google.com/android/repository/platform-tools_r33.0.2-linux.zip"
        local pt_dest="${TOOLCHAIN_OPT}/platform-tools-r33.0.2"

        download_file "${pt_url}" "${pt_zip}"
        rm -rf "${pt_dest}"
        mkdir -p "${pt_dest}"
        unzip -qo "${pt_zip}" -d "${pt_dest}"

        local pt_root="${pt_dest}/platform-tools"
        [[ -x "${pt_root}/e2fsdroid" ]] || die "e2fsdroid not found in platform-tools_r33.0.2"

        cat > "${TOOLCHAIN_BIN}/e2fsdroid" <<EOF
#!/usr/bin/env bash
export LD_LIBRARY_PATH="${pt_root}/lib64\${LD_LIBRARY_PATH:+:\${LD_LIBRARY_PATH}}"
exec "${pt_root}/e2fsdroid" "\$@"
EOF
        chmod 0755 "${TOOLCHAIN_BIN}/e2fsdroid"

        if [[ -x "${pt_root}/mke2fs" ]]; then
            cat > "${TOOLCHAIN_BIN}/mke2fs.android" <<EOF
#!/usr/bin/env bash
export LD_LIBRARY_PATH="${pt_root}/lib64\${LD_LIBRARY_PATH:+:\${LD_LIBRARY_PATH}}"
export MKE2FS_CONFIG="${pt_root}/mke2fs.conf"
exec "${pt_root}/mke2fs" "\$@"
EOF
            chmod 0755 "${TOOLCHAIN_BIN}/mke2fs.android"
        fi
        log_ok "Installed official Android e2fsdroid + mke2fs.android"
    else
        log_ok "e2fsdroid already installed: ${TOOLCHAIN_BIN}/e2fsdroid"
    fi

    # Official Android SDK Build-Tools r34.0.0 (aapt2, aapt, zipalign, apksigner)
    if [[ ! -x "${TOOLCHAIN_BIN}/aapt2" ]]; then
        local bt_zip="${DOWNLOAD_PATH}/tools/build-tools_r34-linux.zip"
        local bt_url="https://dl.google.com/android/repository/build-tools_r34-linux.zip"
        local bt_dest="${TOOLCHAIN_OPT}/build-tools-r34"

        download_file "${bt_url}" "${bt_zip}"
        rm -rf "${bt_dest}"
        mkdir -p "${bt_dest}"
        unzip -qo "${bt_zip}" -d "${bt_dest}"

        local bt_root
        bt_root="$(find "${bt_dest}" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
        [[ -n "${bt_root}" && -x "${bt_root}/aapt2" ]] || die "aapt2 not found in build-tools_r34"

        local tool
        for tool in aapt aapt2 zipalign; do
            if [[ -x "${bt_root}/${tool}" ]]; then
                cat > "${TOOLCHAIN_BIN}/${tool}" <<EOF
#!/usr/bin/env bash
export LD_LIBRARY_PATH="${bt_root}/lib64\${LD_LIBRARY_PATH:+:\${LD_LIBRARY_PATH}}"
exec "${bt_root}/${tool}" "\$@"
EOF
                chmod 0755 "${TOOLCHAIN_BIN}/${tool}"
            fi
        done

        if [[ -f "${bt_root}/lib/apksigner.jar" ]]; then
            cat > "${TOOLCHAIN_BIN}/apksigner" <<EOF
#!/usr/bin/env bash
exec java -Xmx1024M -jar "${bt_root}/lib/apksigner.jar" "\$@"
EOF
            chmod 0755 "${TOOLCHAIN_BIN}/apksigner"
        fi
        log_ok "Installed Android SDK Build-Tools r34 (aapt2, aapt, zipalign, apksigner)"
    else
        log_ok "Android Build-Tools (aapt2) already installed: ${TOOLCHAIN_BIN}/aapt2"
    fi
}

# ------------------------------------------------------------------------------
# 6. Standalone smali / baksmali / apktool JAR wrappers (SDK 31+ safe)
# ------------------------------------------------------------------------------
install_smali_apktool() {
    local jar_dir="${TOOLCHAIN_OPT}/jars"
    mkdir -p "${jar_dir}"

    if ! command -v smali >/dev/null 2>&1 || ! command -v baksmali >/dev/null 2>&1; then
        local smali_ver="2.5.2"
        local smali_jar="${jar_dir}/smali-${smali_ver}.jar"
        local baksmali_jar="${jar_dir}/baksmali-${smali_ver}.jar"

        download_file \
            "https://repo1.maven.org/maven2/org/jf/smali/${smali_ver}/smali-${smali_ver}.jar" \
            "${smali_jar}" \
            "c12302ffbe4dfbe3ff8be5cb4cd8df0f258a92c27ff0d2f0f2e61d7eb1bb60bc" || \
            download_file "https://bitbucket.org/JesusFreke/smali/downloads/smali-${smali_ver}.jar" "${smali_jar}"

        download_file \
            "https://repo1.maven.org/maven2/org/jf/baksmali/${smali_ver}/baksmali-${smali_ver}.jar" \
            "${baksmali_jar}" || \
            download_file "https://bitbucket.org/JesusFreke/smali/downloads/baksmali-${smali_ver}.jar" "${baksmali_jar}"

        cat > "${TOOLCHAIN_BIN}/smali" <<EOF
#!/usr/bin/env bash
exec java -Xmx2048M -jar "${smali_jar}" "\$@"
EOF
        cat > "${TOOLCHAIN_BIN}/baksmali" <<EOF
#!/usr/bin/env bash
exec java -Xmx2048M -jar "${baksmali_jar}" "\$@"
EOF
        chmod 0755 "${TOOLCHAIN_BIN}/smali" "${TOOLCHAIN_BIN}/baksmali"
        log_ok "Installed standalone smali & baksmali v${smali_ver}"
    fi

    if ! command -v apktool >/dev/null 2>&1; then
        local apktool_ver="2.9.3"
        local apktool_jar="${jar_dir}/apktool_${apktool_ver}.jar"
        download_file \
            "https://github.com/iBotPeaches/Apktool/releases/download/v${apktool_ver}/apktool_${apktool_ver}.jar" \
            "${apktool_jar}"
        cat > "${TOOLCHAIN_BIN}/apktool" <<EOF
#!/usr/bin/env bash
exec java -Xmx2048M -jar "${apktool_jar}" "\$@"
EOF
        chmod 0755 "${TOOLCHAIN_BIN}/apktool"
        log_ok "Installed standalone apktool v${apktool_ver}"
    fi
}

# ------------------------------------------------------------------------------
# 7. Expose ${FORGE_ROOT}/toolchain/bin tools in /usr/local/bin & verify all
# ------------------------------------------------------------------------------
expose_and_verify() {
    local bin_file
    for bin_file in "${TOOLCHAIN_BIN}"/*; do
        [[ -x "${bin_file}" ]] || continue
        local base
        base="$(basename "${bin_file}")"
        if [[ ! -e "/usr/local/bin/${base}" || -L "/usr/local/bin/${base}" ]]; then
            run_as_root ln -sf "${bin_file}" "/usr/local/bin/${base}"
        fi
    done

    local required_cmds=(
        git aria2c curl wget jq python3 java bc bison flex cpio lz4 zstd brotli
        unzip zip 7z simg2img img2simg mke2fs e2fsck resize2fs debugfs
        payload-dumper-go lpunpack lpmake magiskboot e2fsdroid
        aapt aapt2 zipalign apksigner apktool smali baksmali shellcheck
    )
    require_cmd "${required_cmds[@]}"

    if command -v extract.erofs >/dev/null 2>&1; then
        log_ok "EROFS extractor detected: $(command -v extract.erofs)"
    elif command -v fsck.erofs >/dev/null 2>&1; then
        log_ok "EROFS fsck extractor detected: $(command -v fsck.erofs)"
    else
        log_warn "extract.erofs not present in erofs-utils version; 7z/loop fallback will handle EROFS images."
    fi

    log_ok "VDS setup complete. Toolchain ready at ${TOOLCHAIN_BIN}"
}

install_apt_packages
install_payload_dumper_go
install_lpunpack_lpmake
install_magiskboot
install_android_sdk_tools
install_smali_apktool
expose_and_verify
