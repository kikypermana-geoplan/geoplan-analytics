# -*- coding: utf-8 -*-
"""Normative project-package contract for GeoPlan Analytics.

This module intentionally has no QGIS dependency so it can be unit tested in CI.
It defines the target package schema used by P01-P04. Analytical modules may
support legacy P01 packages through explicit adapters, but must not silently
invent missing capabilities.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Tuple

SCHEMA_ID = "GEOPLAN_PROJECT"
SCHEMA_VERSION = "1.1"

PROFILE_PLANNING_ANNUAL = "PLANNING_ANNUAL"
PROFILE_AGRI_TEMPORAL = "AGRI_TEMPORAL"
PROFILE_FULL = "FULL_PLANNING_AGRI"
VALID_PROFILES = {PROFILE_PLANNING_ANNUAL, PROFILE_AGRI_TEMPORAL, PROFILE_FULL}

EVIDENCE_GRADES = {"A", "B", "C", "D", "X"}

MODULE_CAPABILITIES = {
    "P02": {PROFILE_PLANNING_ANNUAL, PROFILE_FULL},
    "P03": {PROFILE_PLANNING_ANNUAL, PROFILE_FULL},
    "P04_FULL": {PROFILE_AGRI_TEMPORAL, PROFILE_FULL},
    "P04_SCREENING": {PROFILE_PLANNING_ANNUAL, PROFILE_AGRI_TEMPORAL, PROFILE_FULL},
}

REQUIRED_BASE_KEYS = {
    "schema", "schema_version", "project_id", "run_id", "project_name",
    "analysis_year", "profile", "crs", "aoi_hash", "created_at",
}

@dataclass(frozen=True)
class ContractIssue:
    level: str  # ERROR | WARN
    code: str
    message: str


def validate_manifest(m: Dict[str, Any]) -> List[ContractIssue]:
    issues: List[ContractIssue] = []
    missing = sorted(REQUIRED_BASE_KEYS - set(m))
    if missing:
        issues.append(ContractIssue("ERROR", "MISSING_REQUIRED_KEYS", ", ".join(missing)))
    if m.get("schema") != SCHEMA_ID:
        issues.append(ContractIssue("ERROR", "SCHEMA_ID_MISMATCH", str(m.get("schema"))))
    if str(m.get("schema_version", "")) != SCHEMA_VERSION:
        issues.append(ContractIssue("WARN", "SCHEMA_VERSION_DIFFERENT", str(m.get("schema_version"))))
    if m.get("profile") not in VALID_PROFILES:
        issues.append(ContractIssue("ERROR", "UNKNOWN_PROFILE", str(m.get("profile"))))
    try:
        y = int(m.get("analysis_year"))
        if y < 1984 or y > 2100:
            raise ValueError
    except Exception:
        issues.append(ContractIssue("ERROR", "INVALID_ANALYSIS_YEAR", str(m.get("analysis_year"))))
    return issues


def module_mode(module: str, profile: str, flags: Dict[str, bool] | None = None) -> Tuple[str, List[ContractIssue]]:
    """Return FULL/SCREENING/INCOMPATIBLE without silently fabricating inputs."""
    flags = flags or {}
    issues: List[ContractIssue] = []
    if module == "P02":
        return ("FULL", issues) if profile in MODULE_CAPABILITIES["P02"] else ("INCOMPATIBLE", [ContractIssue("ERROR", "P02_PROFILE_INCOMPATIBLE", profile)])
    if module == "P03":
        return ("FULL", issues) if profile in MODULE_CAPABILITIES["P03"] else ("INCOMPATIBLE", [ContractIssue("ERROR", "P03_PROFILE_INCOMPATIBLE", profile)])
    if module == "P04":
        if profile == PROFILE_PLANNING_ANNUAL:
            return "SCREENING", [ContractIssue("WARN", "P04_TEMPORAL_DATA_MISSING", "Commodity-specific classification disabled; proxy screening only.")]
        s2 = bool(flags.get("s2_timeseries_available"))
        s1 = bool(flags.get("s1_timeseries_available"))
        if s2 and s1:
            return "FULL", issues
        if s2:
            return "OPTICAL_ONLY", [ContractIssue("WARN", "P04_S1_MISSING", "SAR evidence unavailable; confidence ceiling applies.")]
        return "SCREENING", [ContractIssue("WARN", "P04_TIMESERIES_INCOMPLETE", "Temporal evidence incomplete; proxy screening only.")]
    return "INCOMPATIBLE", [ContractIssue("ERROR", "UNKNOWN_MODULE", module)]
