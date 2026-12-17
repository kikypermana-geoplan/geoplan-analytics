# -*- coding: utf-8 -*-
from .constants import (
    DATA_NOT_ASSESSED,
    DATA_OK,
    DATA_REVIEW,
    RUN_CANCELLED,
    RUN_OK,
    RUN_OK_WITH_REVIEW,
    RUN_PARTIAL,
    STATUS_BAND_SCHEMA_FAILED,
    STATUS_GRID_ALIGNMENT_FAILED,
    STATUS_INDEX_CALCULATION_FAILED,
    STATUS_LOW_VALID_COVERAGE,
    STATUS_OK,
    STATUS_OK_WARNING,
    STATUS_SOURCE_OBSCOUNT_INVALID,
    STATUS_SOURCE_OBSCOUNT_MISSING,
    STATUS_SOURCE_PAIR_LOGIC_FAILED,
    STATUS_SOURCE_PAIR_MISMATCH,
    STATUS_SOURCE_RASTER_INVALID,
    STATUS_SOURCE_RASTER_MISSING,
    TECH_FAIL,
    TECH_SUCCESS,
)

class StatusEngine:
    @staticmethod
    def source_failure_status(qc):
        issues=set(qc.issue_codes)
        if 'SOURCE_RASTER_MISSING' in issues: return STATUS_SOURCE_RASTER_MISSING
        if 'SOURCE_OBSCOUNT_MISSING' in issues: return STATUS_SOURCE_OBSCOUNT_MISSING
        if 'BAND_SCHEMA_FAILED' in issues: return STATUS_BAND_SCHEMA_FAILED
        if 'SOURCE_PAIR_MISMATCH' in issues: return STATUS_SOURCE_PAIR_MISMATCH
        if 'SOURCE_PAIR_LOGIC_FAILED' in issues: return STATUS_SOURCE_PAIR_LOGIC_FAILED
        if 'GRID_ALIGNMENT_FAILED' in issues: return STATUS_GRID_ALIGNMENT_FAILED
        if 'SOURCE_OBSCOUNT_INVALID' in issues: return STATUS_SOURCE_OBSCOUNT_INVALID
        return STATUS_SOURCE_RASTER_INVALID

    @staticmethod
    def determine_grid_result(result, selected_indices, min_cov):
        if not result.source_qc.technical_pass:
            result.technical_qc=TECH_FAIL; result.data_qc=DATA_NOT_ASSESSED
            result.analysis_status=StatusEngine.source_failure_status(result.source_qc)
            result.issue_codes=list(dict.fromkeys(result.source_qc.issue_codes)); result.review_codes=list(dict.fromkeys(result.source_qc.review_codes)); result.review_required=bool(result.review_codes)
            return result
        result.technical_qc=TECH_SUCCESS
        issues=[]; reviews=list(result.source_qc.review_codes)
        missing=[]
        low=False
        for idx in selected_indices:
            art=result.artifacts.get(idx)
            if not art:
                missing.append(idx); continue
            issues.extend(art.issue_codes); reviews.extend(art.review_codes)
            if art.technical_qc != TECH_SUCCESS: missing.append(idx)
            if art.valid_pct is not None and art.valid_pct < float(min_cov): low=True
        if len(missing)==len(selected_indices):
            result.analysis_status=STATUS_INDEX_CALCULATION_FAILED; result.technical_qc=TECH_FAIL; issues.append('INDEX_CALCULATION_FAILED')
        elif missing:
            result.analysis_status=STATUS_OK_WARNING; reviews.append('MANUAL_INSPECTION_RECOMMENDED')
        elif low:
            result.analysis_status=STATUS_LOW_VALID_COVERAGE; reviews.append('INDEX_LOW_VALID_COVERAGE')
        elif reviews:
            result.analysis_status=STATUS_OK_WARNING
        else:
            result.analysis_status=STATUS_OK
        result.issue_codes=list(dict.fromkeys(issues)); result.review_codes=list(dict.fromkeys(reviews)); result.review_required=bool(result.review_codes)
        result.data_qc=DATA_REVIEW if result.review_codes else DATA_OK
        return result

    @staticmethod
    def zone_status(valid_pct, min_cov, has_data, issues=None, reviews=None):
        issues=list(issues or []); reviews=list(reviews or [])
        if 'ZONE_GEOMETRY_INVALID' in issues: return 'ZONE_GEOMETRY_INVALID',issues,reviews
        if not has_data:
            reviews.append('ZONE_NO_DATA'); return 'ZONE_NO_DATA',issues,list(dict.fromkeys(reviews))
        if valid_pct < float(min_cov):
            reviews.append('ZONE_PARTIAL_COVERAGE'); return 'ZONE_PARTIAL_COVERAGE',issues,list(dict.fromkeys(reviews))
        return (STATUS_OK_WARNING if reviews else STATUS_OK),issues,list(dict.fromkeys(reviews))

    @staticmethod
    def determine_run(grid_results, dashboard_failed=False, gpkg_failed=False, cancelled=False):
        if cancelled: return RUN_CANCELLED
        failures=sum(1 for r in grid_results if r.technical_qc==TECH_FAIL)
        reviews=sum(1 for r in grid_results if r.review_required or r.analysis_status in (STATUS_OK_WARNING,STATUS_LOW_VALID_COVERAGE))
        if failures or gpkg_failed: return RUN_PARTIAL
        if reviews or dashboard_failed: return RUN_OK_WITH_REVIEW
        return RUN_OK
