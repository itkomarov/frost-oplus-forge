### AnyKernel3 Ramdisk Mod Script
## osm0sis @ xda-developers
## Frost Oxygen/Realme Forge — POCO C40 (frost / JLQ JR510)
# shellcheck shell=sh disable=SC2034,SC2289,SC1091

### AnyKernel setup
properties() { '
kernel.string=POCO C40 (frost) Linux 5.4.242 KernelSU-Next + SUSFS v2.4.0
do.devicecheck=1
do.modules=0
do.systemless=0
do.cleanup=1
do.cleanuponabort=0
device.name1=frost
device.name2=frost_ru
device.name3=frost_global
device.name4=frost_eea
device.name5=frost_id
device.name6=frost_in
device.name7=frost_tw
device.name8=frost_tr
device.name9=220333QPG
device.name10=220333QPI
device.name11=220333QL
supported.versions=11-16
supported.patchlevels=
supported.vendorpatchlevels=
'; } # end properties

### AnyKernel install
BLOCK=boot;
IS_SLOT_DEVICE=1;
RAMDISK_COMPRESSION=auto;
PATCH_VBMETA_FLAG=auto;

# import functions/variables and setup patching - see for reference (DO NOT REMOVE)
. tools/ak3-core.sh;

# boot install (Boot Header v3 / A/B: swap Image.gz only, preserve lz4_legacy ramdisk)
split_boot;
flash_boot;
## end boot install
