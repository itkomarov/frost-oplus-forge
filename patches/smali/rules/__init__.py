#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Dalvik/Smali Rule Primitives & Registry
Deterministic rule definitions for framework.jar, services.jar, and SystemUI.apk.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Pattern, Sequence, Tuple

IDEMPOTENCY_MARKER = "# patched-by-frost-forge"


@dataclass(frozen=True)
class MethodReplacementSpec:
    """
    Replaces the executable body of any non-abstract, non-native Smali method
    whose `<name>(<params>)<ret>` descriptor full-matches `method_pattern`,
    while preserving method-level `.annotation ... .end annotation` metadata
    (such as `@Throws` and `@UnsupportedAppUsage`).
    """

    method_pattern: Pattern[str]
    locals_count: int
    instructions: Tuple[str, ...]
    allow_constructors: bool = False
    summary: str = ""

    @classmethod
    def create(
        cls,
        method_regex: str,
        locals_count: int,
        instructions: Sequence[str],
        *,
        allow_constructors: bool = False,
        summary: str = "",
    ) -> "MethodReplacementSpec":
        return cls(
            method_pattern=re.compile(method_regex),
            locals_count=locals_count,
            instructions=tuple(instructions),
            allow_constructors=allow_constructors,
            summary=summary,
        )


@dataclass(frozen=True)
class InstructionRewriteSpec:
    """
    Applies a deterministic regex rewrite inside matched non-abstract, non-native
    Smali method bodies when whole-method replacement is undesirable (for example,
    neutralizing a single unsupported Keymaster 4.0 builder call).
    """

    method_pattern: Pattern[str]
    instruction_pattern: Pattern[str]
    replacement_template: str
    summary: str = ""

    @classmethod
    def create(
        cls,
        method_regex: str,
        instruction_regex: str,
        replacement_template: str,
        *,
        summary: str = "",
    ) -> "InstructionRewriteSpec":
        return cls(
            method_pattern=re.compile(method_regex),
            instruction_pattern=re.compile(instruction_regex),
            replacement_template=replacement_template,
            summary=summary,
        )


@dataclass(frozen=True)
class SmaliRule:
    """
    Single named, deterministic Smali transformation rule scoped to a target
    Android archive (`framework.jar`, `services.jar`, or `SystemUI.apk`) and
    anchored on class descriptors / relative `.smali` paths.
    """

    name: str
    target_archive: str
    description: str
    class_pattern: Pattern[str]
    method_replacements: Tuple[MethodReplacementSpec, ...] = field(default_factory=tuple)
    instruction_rewrites: Tuple[InstructionRewriteSpec, ...] = field(default_factory=tuple)
    required: bool = False

    def matches_file(self, rel_posix_path: str, class_descriptor: str) -> bool:
        if class_descriptor and self.class_pattern.search(class_descriptor):
            return True
        return bool(self.class_pattern.search(rel_posix_path))


from .framework_patches import (  # noqa: E402
    DISABLE_APK_SIG_V2_MINIMUM,
    FRAMEWORK_RULES,
    SPOOF_HIGH_FPS_PROPS_HOOK,
    STRICT_JAR_VERIFIER_BYPASS,
    disable_apk_sig_v2_minimum,
    get_framework_rules,
    spoof_high_fps_props_hook,
    strict_jar_verifier_bypass,
)
from .services_patches import (  # noqa: E402
    ALLOW_PACKAGE_DOWNGRADE_AND_SIG_MISMATCH,
    FIX_VNDK30_LOCKSETTINGS_SPBLOB,
    KILL_OPLUS_DCS_TELEMETRY_WAKELOCKS,
    SERVICES_RULES,
    allow_package_downgrade_and_sig_mismatch,
    fix_vndk30_locksettings_spblob,
    get_services_rules,
    kill_oplus_dcs_telemetry_wakelocks,
)
from .systemui_patches import (  # noqa: E402
    FORCE_DISABLE_EXPENSIVE_QS_BLUR,
    SYSTEMUI_RULES,
    force_disable_expensive_qs_blur,
    get_systemui_rules,
)

ALL_SMALI_RULES: Tuple[SmaliRule, ...] = (
    *FRAMEWORK_RULES,
    *SERVICES_RULES,
    *SYSTEMUI_RULES,
)


def get_all_rules() -> List[SmaliRule]:
    return list(ALL_SMALI_RULES)


__all__ = [
    "IDEMPOTENCY_MARKER",
    "MethodReplacementSpec",
    "InstructionRewriteSpec",
    "SmaliRule",
    "DISABLE_APK_SIG_V2_MINIMUM",
    "STRICT_JAR_VERIFIER_BYPASS",
    "SPOOF_HIGH_FPS_PROPS_HOOK",
    "disable_apk_sig_v2_minimum",
    "strict_jar_verifier_bypass",
    "spoof_high_fps_props_hook",
    "FRAMEWORK_RULES",
    "get_framework_rules",
    "ALLOW_PACKAGE_DOWNGRADE_AND_SIG_MISMATCH",
    "KILL_OPLUS_DCS_TELEMETRY_WAKELOCKS",
    "FIX_VNDK30_LOCKSETTINGS_SPBLOB",
    "allow_package_downgrade_and_sig_mismatch",
    "kill_oplus_dcs_telemetry_wakelocks",
    "fix_vndk30_locksettings_spblob",
    "SERVICES_RULES",
    "get_services_rules",
    "FORCE_DISABLE_EXPENSIVE_QS_BLUR",
    "force_disable_expensive_qs_blur",
    "SYSTEMUI_RULES",
    "get_systemui_rules",
    "ALL_SMALI_RULES",
    "get_all_rules",
]
