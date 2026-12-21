#!/system/bin/sh
# ==============================================================================
# FROST OXYGEN/REALME FORGE — First-Boot HiOS / Cyber-GT UI Customization Script
# Installed to : /system/bin/frost-firstboot-ui.sh
# Triggered by : init.frost.uipack.rc (on property:sys.boot_completed=1)
# Target       : Xiaomi POCO C40 (frost / JLQ JR510, 720x1650 @ 60Hz)
# ==============================================================================

if [ "$(getprop persist.frost.uipack.applied)" = "1" ]; then
    exit 0
fi

# Wait until system_server SettingsProvider is ready to accept Binder calls
wait_sec=0
while [ "${wait_sec}" -lt 25 ]; do
    if /system/bin/settings get global device_provisioned >/dev/null 2>&1; then
        break
    fi
    sleep 1
    wait_sec=$((wait_sec + 1))
done

put_cfg() {
    # Usage: put_cfg <global|secure|system> <key> <value>
    /system/bin/settings put "$1" "$2" "$3" >/dev/null 2>&1 || true
}

# 1. Ultra-snappy 0.5x window / transition / animator duration scales for 60Hz fluidity
put_cfg global window_animation_scale 0.5
put_cfg global transition_animation_scale 0.5
put_cfg global animator_duration_scale 0.5

# 2. Dark Mode enabled out-of-the-box (Android 12 UiMode + Oplus Dark Engine)
put_cfg secure ui_night_mode 2
put_cfg system dark_mode_enable 1
put_cfg system oplus_customize_dark_mode_style 0
/system/bin/cmd uimode night yes >/dev/null 2>&1 || true

# 3. Statusbar real-time network speed & clean battery percentage inside/next to icon
put_cfg system show_network_speed 1
put_cfg secure status_bar_show_network_speed 1
put_cfg system oplus_customize_status_bar_enable_network_speed 1
put_cfg system network_speed 1

put_cfg system status_bar_show_battery_percent 1
put_cfg secure status_bar_show_battery_percent 1
put_cfg system display_power_percent 1
put_cfg system oplus_customize_battery_style 1
put_cfg system status_bar_battery_style 0

# 4. Full-screen Gesture Navigation by default
put_cfg secure navigation_mode 2
put_cfg secure hide_navigationbar_enable 3
put_cfg system oplus_customize_navbar_type 2
/system/bin/cmd overlay enable com.android.internal.systemui.navbar.gestural >/dev/null 2>&1 || true

# 5. RealmeUI 3.0 / OxygenOS 12.1 Smart Sidebar & Floating Assistant enabled
put_cfg secure smart_sidebar_switch 1
put_cfg system oplus_customize_smart_sidebar_switch 1
put_cfg secure float_assistant_switch 1
put_cfg secure edge_panel_toggle 1

# 6. Edge Lighting / Horizon Light pulse on incoming notifications & calls
put_cfg secure edge_lighting_switch 1
put_cfg system oplus_customize_aod_curved_display_notification_switch 1
put_cfg system oplus_customize_curved_display_call_switch 1
put_cfg system breathing_light_color 1

# 7. Compact HiOS-style icon labels & crisp launcher layout
put_cfg system oplus_customize_icon_label_compact 1
put_cfg system launcher_icon_size_mode 1
put_cfg secure icon_art_plus_switch 1
put_cfg secure icon_label_hide 0

# 8. High touch responsiveness + Cyber-GT low-latency UI audio & haptics
put_cfg secure long_press_timeout 300
put_cfg secure multi_press_timeout 250
put_cfg system pointer_speed 2
put_cfg secure game_touch_optimization 1
put_cfg system oplus_customize_high_touch_sampling 1

put_cfg system sound_effects_enabled 1
put_cfg system lockscreen_sounds_enabled 1
put_cfg global charging_sounds_enabled 1
put_cfg system haptic_feedback_enabled 1

# Commit one-shot completion marker (signaling init via debug.frost.uipack.done)
setprop persist.frost.uipack.applied 1 >/dev/null 2>&1 || true
setprop debug.frost.uipack.done 1 >/dev/null 2>&1 || true

exit 0
