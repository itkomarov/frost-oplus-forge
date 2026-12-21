#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — services.jar Smali Transformation Rules
Target: Android 12 (SDK 31) Oplus / AOSP `system/framework/services.jar`
        (and optional `oplus-services.jar` extension jar when present).
"""
from __future__ import annotations

import re
from typing import List, Tuple

from . import (
    IDEMPOTENCY_MARKER,
    InstructionRewriteSpec,
    MethodReplacementSpec,
    SmaliRule,
)

ALLOW_PACKAGE_DOWNGRADE_AND_SIG_MISMATCH = SmaliRule(
    name="allow_package_downgrade_and_sig_mismatch",
    target_archive="services.jar",
    description=(
        "Relaxes PackageManagerServiceUtils.checkDowngrade(...) to return-void and "
        "compareSignatures(...) to return PackageManager.SIGNATURE_MATCH (0x0) for "
        "seamless Oplus Theme Store, SystemUI plugin, and module modding."
    ),
    class_pattern=re.compile(
        r"(?:^|/|L)(?:Oplus)?PackageManagerServiceUtils(?:ExtImpl)?(?:;|\.smali$)"
    ),
    method_replacements=(
        MethodReplacementSpec.create(
            method_regex=r"checkDowngrade\([^)]*\)V",
            locals_count=0,
            instructions=("return-void",),
            summary="No-op versionCode downgrade enforcement",
        ),
        MethodReplacementSpec.create(
            method_regex=r"compareSignatures\([^)]*\)I",
            locals_count=1,
            instructions=(
                "const/4 v0, 0x0",
                "",
                "return v0",
            ),
            summary="Return SIGNATURE_MATCH (0x0) on signature comparison",
        ),
    ),
    required=True,
)

KILL_OPLUS_DCS_TELEMETRY_WAKELOCKS = SmaliRule(
    name="kill_oplus_dcs_telemetry_wakelocks",
    target_archive="services.jar",
    description=(
        "Short-circuits Oplus background DCS/Track/Horus/CriticalLog analytics and "
        "periodic log-upload void methods to return-void, eliminating background "
        "CPU/eMMC spikes and wakelock churn on JLQ JR510."
    ),
    class_pattern=re.compile(
        r"(?:^|/|L)(?:OplusTrack|DcsEvent|DcsUploader|DcsFingerPrint|OplusDcs|"
        r"Horus|OplusHorus|CriticalLog|OplusCriticalLog|OplusStatistics|NearMeStatistics)"
        r"[A-Za-z0-9_$]*(?:;|\.smali$)"
    ),
    method_replacements=(
        MethodReplacementSpec.create(
            method_regex=(
                r"(?:onCommon|report[A-Za-z0-9_]*|upload[A-Za-z0-9_]*|"
                r"schedule[A-Za-z0-9_]*|record[A-Za-z0-9_]*|sendEvent[A-Za-z0-9_]*|"
                r"logEvent[A-Za-z0-9_]*|writeLog[A-Za-z0-9_]*|enqueue[A-Za-z0-9_]*|"
                r"flush[A-Za-z0-9_]*|startUpload[A-Za-z0-9_]*|trig[A-Za-z0-9_]*)\([^)]*\)V"
            ),
            locals_count=0,
            instructions=("return-void",),
            summary="Short-circuit void telemetry/analytics scheduling and uploaders",
        ),
    ),
    required=False,
)

FIX_VNDK30_LOCKSETTINGS_SPBLOB = SmaliRule(
    name="fix_vndk30_locksettings_spblob",
    target_archive="services.jar",
    description=(
        "Guards Android 12 LockSettingsService / SyntheticPasswordManager / "
        "SyntheticPasswordCrypto when talking to POCO C40's Android 11 (VNDK 30) "
        "Gatekeeper 1.0 & Keymaster 4.0 HALs: disables non-existent Weaver HAL "
        "lookups and neutralizes unsupported KeyProtection.setRollbackResistance(true) "
        "calls that otherwise trigger KeyStoreException -68 during PIN/pattern setup."
    ),
    class_pattern=re.compile(
        r"(?:^|/|L)(?:LockSettingsService(?:ExtImpl)?|SyntheticPasswordManager|"
        r"SyntheticPasswordCrypto)(?:;|\.smali$)"
    ),
    method_replacements=(
        MethodReplacementSpec.create(
            method_regex=(
                r"(?:initWeaverService|initOplusWeaver|migrateSpBlobForVndk|"
                r"verifyHalWeaverState|clearGatekeeperInvalidHandle)\([^)]*\)V"
            ),
            locals_count=0,
            instructions=("return-void",),
            summary="Skip Weaver / legacy SpBlob HAL init on VNDK 30 Gatekeeper-only vendor",
        ),
        MethodReplacementSpec.create(
            method_regex=(
                r"(?:isWeaverAvailable|hasWeaverService|supportsWeaver|"
                r"isHardwareSpBlobRequired)\([^)]*\)Z"
            ),
            locals_count=1,
            instructions=(
                "const/4 v0, 0x0",
                "",
                "return v0",
            ),
            summary="Report Weaver secure-element unavailable (0x0) so Gatekeeper path is used",
        ),
        MethodReplacementSpec.create(
            method_regex=r"getWeaverService\([^)]*\)Landroid/hardware/weaver/[^;]+;",
            locals_count=1,
            instructions=(
                "const/4 v0, 0x0",
                "",
                "return-object v0",
            ),
            summary="Return null IWeaver handle without blocking on HIDL hwservicemanager",
        ),
    ),
    instruction_rewrites=(
        InstructionRewriteSpec.create(
            method_regex=r".*",
            instruction_regex=(
                r"(?m)^([ \t]*)invoke-virtual\s+\{([vp]\d+),\s*([vp]\d+)\},\s*"
                r"Landroid/security/keystore/KeyProtection\$Builder;->"
                r"setRollbackResistance\(Z\)Landroid/security/keystore/KeyProtection\$Builder;\s*\n"
                r"(?:[ \t]*(?:\.line\s+\d+|#[^\n]*)\s*\n)*"
                r"[ \t]*move-result-object\s+([vp]\d+)[ \t]*$"
            ),
            replacement_template=(
                rf"\1{IDEMPOTENCY_MARKER}: fix_vndk30_locksettings_spblob\n"
                r"\1move-object/from16 \4, \2"
            ),
            summary="Bypass chained KeyProtection.Builder.setRollbackResistance on Keymaster 4.0",
        ),
        InstructionRewriteSpec.create(
            method_regex=r".*",
            instruction_regex=(
                r"(?m)^([ \t]*)invoke-virtual\s+\{([vp]\d+),\s*([vp]\d+)\},\s*"
                r"Landroid/security/keystore/KeyProtection\$Builder;->"
                r"setRollbackResistance\(Z\)Landroid/security/keystore/KeyProtection\$Builder;[ \t]*$"
            ),
            replacement_template=(
                rf"\1{IDEMPOTENCY_MARKER}: fix_vndk30_locksettings_spblob\n"
                r"\1nop"
            ),
            summary="Bypass unchained KeyProtection.Builder.setRollbackResistance on Keymaster 4.0",
        ),
    ),
    required=False,
)

allow_package_downgrade_and_sig_mismatch = ALLOW_PACKAGE_DOWNGRADE_AND_SIG_MISMATCH
kill_oplus_dcs_telemetry_wakelocks = KILL_OPLUS_DCS_TELEMETRY_WAKELOCKS
fix_vndk30_locksettings_spblob = FIX_VNDK30_LOCKSETTINGS_SPBLOB

SERVICES_RULES: Tuple[SmaliRule, ...] = (
    ALLOW_PACKAGE_DOWNGRADE_AND_SIG_MISMATCH,
    KILL_OPLUS_DCS_TELEMETRY_WAKELOCKS,
    FIX_VNDK30_LOCKSETTINGS_SPBLOB,
)


def get_services_rules() -> List[SmaliRule]:
    return list(SERVICES_RULES)
