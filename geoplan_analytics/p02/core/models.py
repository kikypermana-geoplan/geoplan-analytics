# -*- coding: utf-8 -*-
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

@dataclass(frozen=True)
class RunConfig:
    p01_run_folder: str
    output_folder: str
    selected_years: Tuple[int, ...]
    generate_ndvi: bool
    generate_ndbi: bool
    generate_mndwi: bool
    generate_savi: bool
    savi_l: float
    validity_mode: str
    generate_grid_statistics: bool
    analysis_zones_supplied: bool
    zone_id_field: Optional[str]
    zone_name_field: Optional[str]
    zone_pixel_rule: str
    urban_core_supplied: bool
    gradient_distances_m: Tuple[float, ...]
    build_index_mosaics: bool
    write_geotiff_mosaics: bool
    write_previews: bool
    build_dashboard: bool
    auto_load_mosaics: bool
    build_overviews: bool
    resume_existing: bool
    overwrite_existing: bool
    p01_run_id: str
    p01_config_hash: str
    project_name: str
    sensor: str
    sensor_code: str
    crs_authid: str
    resolution_m: float
    min_valid_coverage_percent: float
    zone_fingerprint: str = ''
    urban_core_fingerprint: str = ''
    source_mode: str = 'P01_RUN_FOLDER'
    observation_support_mode: str = 'TRUE_OBSERVATION_COUNT'
    source_reference: str = ''

    def selected_indices(self) -> Tuple[str, ...]:
        out = []
        if self.generate_ndvi: out.append('NDVI')
        if self.generate_ndbi: out.append('NDBI')
        if self.generate_mndwi: out.append('MNDWI')
        if self.generate_savi: out.append('SAVI')
        return tuple(out)

@dataclass(frozen=True)
class P01RunIdentity:
    tool_name: str
    tool_version: str
    run_id: str
    config_hash: str
    project_name: str
    sensor: str
    sensor_code: str
    crs_authid: str
    resolution_m: float
    min_valid_coverage_percent: float
    available_years: Tuple[int, ...]

@dataclass
class P01SourceRecord:
    grid_id: str
    row: int
    col: int
    year: int
    sensor: str
    sensor_code: str
    resolution_m: float
    spectral_path: str
    obscount_path: str
    source_status: str
    source_review_codes: Tuple[str, ...] = ()
    source_issue_codes: Tuple[str, ...] = ()
    source_valid_pct: Optional[float] = None
    source_nodata_pct: Optional[float] = None
    source_checksum: str = ''
    source_obs_checksum: str = ''
    first_date: str = ''
    last_date: str = ''
    months_represented: Optional[int] = None

@dataclass(frozen=True)
class GridGeometry:
    grid_id: str
    row: int
    col: int
    xmin: float
    ymin: float
    xmax: float
    ymax: float
    width_px: int
    height_px: int
    geotransform: Tuple[float, float, float, float, float, float]
    crs_wkt: str
    crs_authid: str
    wkt: str = ''

@dataclass
class SourceValidationResult:
    technical_pass: bool = False
    data_qc: str = 'NOT_ASSESSED'
    spectral_exists: bool = False
    spectral_readable: bool = False
    obscount_exists: bool = False
    obscount_readable: bool = False
    band_schema_ok: bool = False
    crs_ok: bool = False
    dimensions_ok: bool = False
    transform_ok: bool = False
    extent_ok: bool = False
    source_pair_alignment_ok: bool = False
    source_pair_logic_ok: bool = False
    checksum_ok: Optional[bool] = None
    spectral_checksum: str = ''
    obscount_checksum: str = ''
    width_px: Optional[int] = None
    height_px: Optional[int] = None
    pixel_size_x: Optional[float] = None
    pixel_size_y: Optional[float] = None
    issue_codes: List[str] = field(default_factory=list)
    review_codes: List[str] = field(default_factory=list)

@dataclass(frozen=True)
class IndexSpec:
    name: str
    required_bands: Tuple[str, ...]
    formula_text: str

@dataclass
class IndexArtifact:
    index_name: str
    grid_id: str
    year: int
    path: str
    valid_pixel_n: Optional[int] = None
    total_pixel_n: Optional[int] = None
    valid_pct: Optional[float] = None
    base_valid_n: Optional[int] = None
    denominator_invalid_n: int = 0
    denominator_invalid_pct: float = 0.0
    outside_nominal_range_n: int = 0
    outside_nominal_range_pct: float = 0.0
    index_min: Optional[float] = None
    index_max: Optional[float] = None
    technical_qc: str = 'NOT_ASSESSED'
    status: str = ''
    checksum: str = ''
    file_size_bytes: int = 0
    issue_codes: List[str] = field(default_factory=list)
    review_codes: List[str] = field(default_factory=list)

@dataclass
class NumericStatistics:
    count: int = 0
    mean: Optional[float] = None
    median: Optional[float] = None
    std: Optional[float] = None
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    p10: Optional[float] = None
    p25: Optional[float] = None
    p75: Optional[float] = None
    p90: Optional[float] = None

@dataclass
class ObservationStatistics:
    count: int = 0
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    mean: Optional[float] = None
    median: Optional[float] = None
    p10: Optional[float] = None
    p90: Optional[float] = None
    zero_n: int = 0
    zero_pct: float = 0.0
    one_n: int = 0
    one_pct: float = 0.0
    ge5_n: int = 0
    ge5_pct: float = 0.0

@dataclass
class GridYearResult:
    source: P01SourceRecord
    source_qc: SourceValidationResult
    artifacts: Dict[str, IndexArtifact] = field(default_factory=dict)
    index_stats: Dict[str, NumericStatistics] = field(default_factory=dict)
    observation_stats: Optional[ObservationStatistics] = None
    analysis_status: str = ''
    technical_qc: str = 'NOT_ASSESSED'
    data_qc: str = 'NOT_ASSESSED'
    review_required: bool = False
    issue_codes: List[str] = field(default_factory=list)
    review_codes: List[str] = field(default_factory=list)
    processing_seconds: Optional[float] = None

@dataclass
class ZoneSpec:
    zone_id: str
    zone_name: Optional[str]
    geometry: Any
    vector_area_m2: float
    geometry_valid: bool = True
    issue_codes: List[str] = field(default_factory=list)
    review_codes: List[str] = field(default_factory=list)

@dataclass
class ZoneYearResult:
    zone_id: str
    zone_name: Optional[str]
    year: int
    vector_area_m2: float
    raster_pixel_n: int
    raster_area_m2: float
    common_valid_n: int
    common_valid_area_m2: float
    common_valid_pct: float
    index_stats: Dict[str, NumericStatistics] = field(default_factory=dict)
    index_valid_n: Dict[str, int] = field(default_factory=dict)
    index_valid_pct: Dict[str, float] = field(default_factory=dict)
    observation_stats: Optional[ObservationStatistics] = None
    status: str = ''
    review_required: bool = False
    issue_codes: List[str] = field(default_factory=list)
    review_codes: List[str] = field(default_factory=list)
    geometry: Any = None

@dataclass
class GradientZone:
    gradient_id: str
    gradient_type: str
    distance_from_m: float
    distance_to_m: float
    geometry: Any

@dataclass
class GradientYearResult:
    gradient_id: str
    gradient_type: str
    distance_from_m: float
    distance_to_m: float
    year: int
    vector_area_m2: float
    raster_pixel_n: int
    raster_area_m2: float
    common_valid_n: int
    common_valid_pct: float
    index_stats: Dict[str, NumericStatistics] = field(default_factory=dict)
    observation_stats: Optional[ObservationStatistics] = None
    status: str = ''
    review_required: bool = False
    issue_codes: List[str] = field(default_factory=list)
    review_codes: List[str] = field(default_factory=list)
    geometry: Any = None

@dataclass
class ComparisonResult:
    entity_type: str
    entity_id: str
    index_name: str
    from_year: int
    to_year: int
    comparability_status: str
    comparability_codes: List[str]
    mean_from: Optional[float]
    mean_to: Optional[float]
    mean_difference: Optional[float]
    median_from: Optional[float]
    median_to: Optional[float]
    median_difference: Optional[float]

@dataclass
class RunSummary:
    p02_run_id: str
    config_hash: str
    p01_run_id: str
    p01_config_hash: str
    expected_grid_year_jobs: int
    completed_grid_year_jobs: int
    technical_pass_jobs: int
    review_jobs: int
    failed_jobs: int
    index_artifacts_valid: int
    index_artifacts_failed: int
    zones_processed: int
    gradients_processed: int
    mosaic_count: int
    run_status: str
    started_utc: str
    finished_utc: str
