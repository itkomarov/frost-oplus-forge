#!/system/bin/sh
# Frost Stealth Guard — KernelSU-Next / Magisk Module Customizer
export SKIPUNZIP=0

ui_print "- Installing Frost Stealth Guard (SUSFS v2.4.0 + Verified Boot Green)"
ui_print "- Target Device: Xiaomi POCO C40 (frost / JLQ JR510)"

set_perm_recursive "$MODPATH" 0 0 0755 0644
set_perm "$MODPATH/post-fs-data.sh" 0 0 0755
set_perm "$MODPATH/service.sh" 0 0 0755

ui_print "- Configured SUSFS v2.4.0 & Play Integrity green state hooks"
