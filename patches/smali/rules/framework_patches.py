#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — framework.jar Smali Transformation Rules
Target: Android 12 (SDK 31) Oplus / AOSP `system/framework/framework.jar`
"""
from __future__ import annotations

import re
from typing import List, Tuple

from . import MethodReplacementSpec, SmaliRule

DISABLE_APK_SIG_V2_MINIMUM = SmaliRule(
    name="disable_apk_sig_v2_minimum",
    target_archive="framework.jar",
    description=(
        "Forces ApkSignatureVerifier.getMinimumSignatureSchemeVersionForTargetSdk(int) "
        "to return SignatureSchemeVersion.JAR (0x1) so modded, repacked, or downgraded "
        "system APKs, themes, and RRO overlays install cleanly on Android 12."
    ),
    class_pattern=re.compile(
        r"(?:^|/|L)(?:Oplus)?ApkSignatureVerifier(?:ExtImpl)?(?:;|\.smali$)"
    ),
    method_replacements=(
        MethodReplacementSpec.create(
            method_regex=r"getMinimumSignatureSchemeVersionForTargetSdk\(I\)I",
            locals_count=1,
            instructions=(
                "const/4 v0, 0x1",
                "",
                "return v0",
            ),
            summary="Return v1 JAR signature minimum scheme (0x1) for all target SDKs",
        ),
    ),
    required=True,
)

STRICT_JAR_VERIFIER_BYPASS = SmaliRule(
    name="strict_jar_verifier_bypass",
    target_archive="framework.jar",
    description=(
        "Relaxes StrictJarVerifier.verifyMessageDigest(byte[], byte[]) to return true (0x1) "
        "so bytecode-patched system APKs/JARs and RROs with original META-INF digests "
        "load cleanly across boot and OTA/theme sessions with zero bootloop risk."
    ),
    class_pattern=re.compile(r"(?:^|/|L)StrictJarVerifier(?:;|\.smali$)"),
    method_replacements=(
        MethodReplacementSpec.create(
            method_regex=r"verifyMessageDigest\(\[B\[B\)Z",
            locals_count=1,
            instructions=(
                "const/4 v0, 0x1",
                "",
                "return v0",
            ),
            summary="Always succeed META-INF manifest entry digest check (0x1)",
        ),
    ),
    required=True,
)

SPOOF_HIGH_FPS_PROPS_HOOK = SmaliRule(
    name="spoof_high_fps_props_hook",
    target_archive="framework.jar",
    description=(
        "Unlocks Oplus framework high-FPS / Game Space frame-rate eligibility checks "
        "(OplusRefreshRate / OplusGameOpt / OplusHighFrameRate) by returning true (0x1) "
        "when queried by Oplus HyperBoost and game overlays."
    ),
    class_pattern=re.compile(
        r"(?:^|/|L)(?:OplusRefreshRate|OplusGameFrameRate|OplusHighFrameRate|OplusGameOpt)[A-Za-z0-9_$]*(?:;|\.smali$)"
    ),
    method_replacements=(
        MethodReplacementSpec.create(
            method_regex=r"(?:isSupportHighFrameRate|isHighFrameRateAllowed|isGameHighFpsSupported)\([^)]*\)Z",
            locals_count=1,
            instructions=(
                "const/4 v0, 0x1",
                "",
                "return v0",
            ),
            summary="Allow Oplus high-FPS game profile unlocks",
        ),
    ),
    required=False,
)

# Lowercase symbol aliases matching specification names for direct imports in tests
disable_apk_sig_v2_minimum = DISABLE_APK_SIG_V2_MINIMUM
strict_jar_verifier_bypass = STRICT_JAR_VERIFIER_BYPASS
spoof_high_fps_props_hook = SPOOF_HIGH_FPS_PROPS_HOOK

FRAMEWORK_RULES: Tuple[SmaliRule, ...] = (
    DISABLE_APK_SIG_V2_MINIMUM,
    STRICT_JAR_VERIFIER_BYPASS,
    SPOOF_HIGH_FPS_PROPS_HOOK,
)


def get_framework_rules() -> List[SmaliRule]:
    return list(FRAMEWORK_RULES)
