#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — SystemUI.apk / OplusSystemUI.apk Smali Rules
Target: Android 12 (SDK 31) Oplus / AOSP SystemUI (`OplusSystemUI.apk` / `SystemUI.apk`)
"""
from __future__ import annotations

import re
from typing import List, Tuple

from . import MethodReplacementSpec, SmaliRule

FORCE_DISABLE_EXPENSIVE_QS_BLUR = SmaliRule(
    name="force_disable_expensive_qs_blur",
    target_archive="SystemUI.apk",
    description=(
        "Short-circuits BlurUtils / OplusBlur supportsBlursOnWindows()Z (and Oplus "
        "Gaussian/Kawase QS shade blur capability gates) to return false (0x0), "
        "preventing multi-pass GLES Kawase blur shaders from choking Mali-G52 MC1 "
        "while preserving fast translucent Oplus panel tinting at locked 60 FPS."
    ),
    class_pattern=re.compile(
        r"(?:^|/|L)(?:BlurUtils(?:Ext)?|OplusBlur[A-Za-z0-9_$]*|"
        r"QsBlur[A-Za-z0-9_$]*|GaussBlur[A-Za-z0-9_$]*)(?:;|\.smali$)"
    ),
    method_replacements=(
        MethodReplacementSpec.create(
            method_regex=(
                r"(?:supportsBlursOnWindows|isSupportBlur|isBlurEnabled|"
                r"canUseGaussBlur|supportGaussBlur)\(\)Z"
            ),
            locals_count=1,
            instructions=(
                "const/4 v0, 0x0",
                "",
                "return v0",
            ),
            summary="Disable expensive real-time window/QS Gaussian & Kawase blur shaders",
        ),
    ),
    required=True,
)

force_disable_expensive_qs_blur = FORCE_DISABLE_EXPENSIVE_QS_BLUR

SYSTEMUI_RULES: Tuple[SmaliRule, ...] = (FORCE_DISABLE_EXPENSIVE_QS_BLUR,)


def get_systemui_rules() -> List[SmaliRule]:
    return list(SYSTEMUI_RULES)
