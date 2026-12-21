#!/usr/bin/env python3
"""
FROST OXYGEN/REALME FORGE — Automated Dalvik/Smali Bytecode Patching Package
"""
from __future__ import annotations

from .patch_framework import (
    PatchReport,
    RuleApplicationRecord,
    apply_rules_to_smali_text,
    apply_rules_to_smali_tree,
    cleanup_stale_oat_artifacts,
    discover_staging_targets,
    patch_archive_on_vds,
    patch_staging_rootfs,
    repack_archive_with_updated_dex,
    run_self_test,
)
from .rules import (
    ALL_SMALI_RULES,
    FRAMEWORK_RULES,
    IDEMPOTENCY_MARKER,
    SERVICES_RULES,
    SYSTEMUI_RULES,
    InstructionRewriteSpec,
    MethodReplacementSpec,
    SmaliRule,
    get_all_rules,
    get_framework_rules,
    get_services_rules,
    get_systemui_rules,
)

__all__ = [
    "IDEMPOTENCY_MARKER",
    "MethodReplacementSpec",
    "InstructionRewriteSpec",
    "SmaliRule",
    "RuleApplicationRecord",
    "PatchReport",
    "FRAMEWORK_RULES",
    "SERVICES_RULES",
    "SYSTEMUI_RULES",
    "ALL_SMALI_RULES",
    "get_framework_rules",
    "get_services_rules",
    "get_systemui_rules",
    "get_all_rules",
    "apply_rules_to_smali_text",
    "apply_rules_to_smali_tree",
    "discover_staging_targets",
    "cleanup_stale_oat_artifacts",
    "repack_archive_with_updated_dex",
    "patch_archive_on_vds",
    "patch_staging_rootfs",
    "run_self_test",
]
