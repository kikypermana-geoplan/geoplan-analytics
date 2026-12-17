# -*- coding: utf-8 -*-
"""
Unified public Processing interface for PWK-GEE Regional & Urban Spatial Analytics.

Only this algorithm is registered by the provider. The proven P02 legacy/local
engine and the complete-package engine remain internal implementation adapters so
existing behaviour is preserved while users see a single P02 tool.
"""
import logging as _geoplan_logging
import os
import re
from pathlib import Path

from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    Qgis,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFile,
    QgsProcessingParameterString,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterNumber,
    QgsProcessingParameterCrs,
    QgsProcessingParameterVectorLayer,
    QgsProcessingParameterField,
    QgsProcessingParameterFolderDestination,
    QgsProcessingOutputFile,
    QgsProcessingOutputFolder,
    QgsProcessingOutputString,
    QgsProcessingParameterDefinition,
)

from .p02_regional_urban_analytics import PWKGEERegionalUrbanAnalytics
from .p02b_gee_package_urban_analytics import PWKGEEPackageRegionalUrbanAnalytics


class PWKGEEUnifiedRegionalUrbanAnalytics(QgsProcessingAlgorithm):
    """One visible P02 interface with input-aware internal adapters."""

    VERSION = "1.2.2"

    INPUT_MODE = "INPUT_MODE"
    INPUT_FILE = "INPUT_FILE"
    INPUT_FOLDER = "INPUT_FOLDER"
    LOCAL_OBS = "LOCAL_OBSERVATION_COUNT_RASTER"
    YEAR_SELECTION = "YEAR_SELECTION"
    OUT = "OUTPUT_FOLDER"

    ZONES = "ADMIN_ZONES"
    ZONE_ID = "ZONE_ID_FIELD"
    ZONE_NAME = "ZONE_NAME_FIELD"
    CORE = "URBAN_CORE_LAYER"
    GRADIENTS = "GRADIENT_DISTANCES_M"
    CRS_MODE = "ANALYSIS_CRS_MODE"
    USER_CRS = "ANALYSIS_CRS"
    RESOLUTION = "TARGET_RESOLUTION_M"
    SAVI_L = "SAVI_L"

    LOCAL_PROJECT = "LOCAL_PROJECT_NAME"
    LOCAL_SENSOR = "LOCAL_SENSOR_NAME"
    LOCAL_SENSOR_CODE = "LOCAL_SENSOR_CODE"
    LOCAL_BANDS = "LOCAL_BAND_MAP"
    LOCAL_SOURCE_CRS = "LOCAL_SOURCE_CRS_OVERRIDE"

    GEN_NDVI = "GENERATE_NDVI"
    GEN_NDBI = "GENERATE_NDBI"
    GEN_MNDWI = "GENERATE_MNDWI"
    GEN_SAVI = "GENERATE_SAVI"
    INDEX_VALIDITY = "INDEX_VALIDITY_MODE"
    GRID_STATS = "GENERATE_GRID_STATISTICS"
    ZONE_PIXEL_RULE = "ZONE_PIXEL_RULE"
    BUILD_MOSAICS = "BUILD_INDEX_MOSAICS"
    WRITE_MOSAIC_TIF = "WRITE_GEOTIFF_MOSAICS"
    WRITE_PREVIEWS = "WRITE_PREVIEWS"
    BUILD_DASHBOARD = "BUILD_DASHBOARD"
    BUILD_OVERVIEWS = "BUILD_OVERVIEWS"

    GRID_SIZES = "ANALYTICAL_GRID_SIZES_M"
    EVID_INSUF_MAX = "EVIDENCE_INSUFFICIENT_MAX"
    EVID_MOD_START = "EVIDENCE_MODERATE_START"
    EVID_HIGH_START = "EVIDENCE_HIGH_START"
    TYPO_VEG = "TYPOLOGY_NDVI_VEGETATED"
    TYPO_BUILT = "TYPOLOGY_NDBI_BUILT"
    TYPO_BUILT_NDVI_MAX = "TYPOLOGY_BUILT_NDVI_MAX"
    TYPO_WATER = "TYPOLOGY_MNDWI_WATER"
    TYPO_BARE = "TYPOLOGY_BSI_BARE"
    WRITE_MAPS = "WRITE_MAPS"
    WRITE_XLSX = "WRITE_XLSX"
    WRITE_FINAL_ZIP = "WRITE_FINAL_ZIP"
    VECTOR_MODE = "VECTOR_OUTPUT_MODE"
    VECTOR_MIN_AREA = "VECTOR_MIN_AREA_M2"
    KEEP_VECTOR_CLASS_RASTERS = "KEEP_VECTOR_CLASS_RASTERS"

    RESUME = "RESUME_EXISTING"
    OVERWRITE = "OVERWRITE_EXISTING"
    AUTOLOAD = "AUTO_LOAD_RESULTS"

    OUT_FOLDER = "ANALYSIS_FOLDER"
    OUT_HTML = "HTML_REPORT"
    OUT_GPKG = "ANALYSIS_GPKG"
    OUT_XLSX = "ANALYSIS_XLSX"
    OUT_ZIP = "FINAL_ZIP"
    OUT_ENGINE = "ENGINE_MODE_USED"
    OUT_VECTOR_GPKG = "VECTOR_PLANNING_GPKG"

    MODES = (
        "AUTO_DETECT — Recommended",
        "PWK-GEE Package ZIP",
        "PWK-GEE Run Folder",
        "Local Multiband GeoTIFF",
        "Legacy P01 Run Folder",
    )
    CRS_MODES = ("AUTO_UTM", "KEEP_SOURCE", "USER_DEFINED")

    def tr(self, text):
        return QCoreApplication.translate("PWKGEEUnifiedRegionalUrbanAnalytics", text)

    def createInstance(self):
        return PWKGEEUnifiedRegionalUrbanAnalytics()

    def flags(self):
        # Preserve the runtime-proven RC3.2 architecture: no worker-thread QGIS project/layout access.
        base = super().flags()
        try:
            return base | Qgis.ProcessingAlgorithmFlag.NoThreading
        except AttributeError:
            return base | QgsProcessingAlgorithm.FlagNoThreading

    def name(self):
        return "pwk_gee_regional_urban_spatial_analytics"

    def displayName(self):
        return "P02 — Regional–Urban Spatial Analytics"

    def group(self):
        return "P02 — Regional & Urban Analytics"

    def groupId(self):
        return "pwk_gee_regional_urban_analytics"

    def shortHelpString(self):
        return self.tr(
            "One P02 interface for all local PWK-GEE sources. AUTO_DETECT recognizes PWK-GEE ZIP packages, "
            "complete PWK-GEE run folders, local multiband GeoTIFFs, or legacy P01 folders. Complete PWK-GEE packages "
            "use the full analytical engine (NDVI/NDBI/MNDWI/SAVI/NDMI/BSI, observation evidence, temporal QA, "
            "multi-scale grid/zonal statistics, urban–regional gradient, exploratory typology+sensitivity, planning-grade raster-to-vector outputs, maps, "
            "HTML, XLSX, GeoPackage, manifest/checksum, final ZIP). Legacy GeoTIFF/P01 sources use a compatibility adapter "
            "that preserves earlier P02 features. Raw sources are not modified. NoData != zero; observation count != condition; "
            "NDBI is not built-up ground truth; a one-year composite does not establish change. Execution uses NoThreading and "
            "single-threaded GDAL in the package engine for Windows/QGIS 3.40 stability."
        )

    @staticmethod
    def _advanced(param):
        try:
            param.setFlags(param.flags() | QgsProcessingParameterDefinition.FlagAdvanced)
        except Exception:
            _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 158); fallback retained")
        return param

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterEnum(
            self.INPUT_MODE, "Input source mode", options=list(self.MODES), defaultValue=0))
        self.addParameter(QgsProcessingParameterFile(
            self.INPUT_FILE, "Input file — PWK-GEE ZIP or local GeoTIFF",
            behavior=QgsProcessingParameterFile.File,
            fileFilter="PWK-GEE ZIP / GeoTIFF (*.zip *.tif *.tiff);;ZIP (*.zip);;GeoTIFF (*.tif *.tiff);;All files (*.*)",
            optional=True))
        self.addParameter(QgsProcessingParameterFile(
            self.INPUT_FOLDER, "Input folder — PWK-GEE run or legacy P01 run",
            behavior=QgsProcessingParameterFile.Folder, optional=True))
        self.addParameter(self._advanced(QgsProcessingParameterFile(
            self.LOCAL_OBS, "Local observation-count raster (optional; GeoTIFF mode)",
            behavior=QgsProcessingParameterFile.File,
            fileFilter="GeoTIFF (*.tif *.tiff);;All files (*.*)", optional=True)))
        self.addParameter(QgsProcessingParameterString(
            self.YEAR_SELECTION,
            "Year selection (blank = auto; package mode accepts one year; legacy may accept ranges)",
            defaultValue="", optional=True))

        self.addParameter(QgsProcessingParameterVectorLayer(
            self.ZONES, "Administrative/zonal polygons (optional)",
            types=[QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterField(
            self.ZONE_ID, "Zone ID field", parentLayerParameterName=self.ZONES, optional=True))
        self.addParameter(QgsProcessingParameterField(
            self.ZONE_NAME, "Zone name field", parentLayerParameterName=self.ZONES, optional=True))
        self.addParameter(QgsProcessingParameterVectorLayer(
            self.CORE, "Urban core/reference point or polygon (optional)",
            types=[QgsProcessing.TypeVectorPoint, QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterString(
            self.GRADIENTS, "Urban gradient distances (m)", defaultValue="2000,5000,10000,15000"))
        self.addParameter(QgsProcessingParameterEnum(
            self.CRS_MODE, "Analysis CRS mode", options=list(self.CRS_MODES), defaultValue=0))
        self.addParameter(QgsProcessingParameterCrs(
            self.USER_CRS, "User-defined analysis CRS (USER_DEFINED only)", optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.RESOLUTION, "Target resolution in metres (0 = preserve/source scale)",
            QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0, maxValue=100000.0))
        self.addParameter(QgsProcessingParameterNumber(
            self.SAVI_L, "SAVI soil adjustment factor (L)", QgsProcessingParameterNumber.Double,
            defaultValue=0.5, minValue=0.0, maxValue=1.0))

        # Package/full-analysis options
        self.addParameter(self._advanced(QgsProcessingParameterString(
            self.GRID_SIZES, "Analytical grid sizes in metres (full PWK-GEE package mode)", defaultValue="300,500,1000")))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.EVID_INSUF_MAX, "Evidence: insufficient maximum observation count",
            QgsProcessingParameterNumber.Integer, defaultValue=2, minValue=1, maxValue=1000)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.EVID_MOD_START, "Evidence: moderate starts at observation count",
            QgsProcessingParameterNumber.Integer, defaultValue=5, minValue=2, maxValue=1000)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.EVID_HIGH_START, "Evidence: high starts at observation count",
            QgsProcessingParameterNumber.Integer, defaultValue=10, minValue=3, maxValue=1000)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.TYPO_VEG, "Typology: vegetated NDVI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.50, minValue=-1.0, maxValue=1.5)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.TYPO_BUILT, "Typology: built-up spectral NDBI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.10, minValue=-1.0, maxValue=1.5)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.TYPO_BUILT_NDVI_MAX, "Typology: built-up spectral maximum NDVI",
            QgsProcessingParameterNumber.Double, defaultValue=0.45, minValue=-1.0, maxValue=1.5)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.TYPO_WATER, "Typology: water/wet MNDWI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.20, minValue=-1.0, maxValue=1.5)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.TYPO_BARE, "Typology: bare/dry BSI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.10, minValue=-1.0, maxValue=1.5)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.WRITE_MAPS, "Write PNG maps", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.WRITE_XLSX, "Write XLSX_SAFE workbook", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.WRITE_FINAL_ZIP, "Write final ZIP package", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterEnum(
            self.VECTOR_MODE, "Vector planning outputs",
            options=["ALL_PLANNING_CLASSES — Recommended", "CATEGORICAL_ONLY", "OFF"], defaultValue=0)))
        self.addParameter(self._advanced(QgsProcessingParameterNumber(
            self.VECTOR_MIN_AREA, "Vector minimum mapping unit (m²; 0 = retain all polygon patches)",
            QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0, maxValue=1000000000.0)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(
            self.KEEP_VECTOR_CLASS_RASTERS, "Keep intermediate planning-class rasters", defaultValue=True)))

        # Local/legacy compatibility options
        self.addParameter(self._advanced(QgsProcessingParameterString(
            self.LOCAL_PROJECT, "Local project name", defaultValue="LOCAL_PROJECT", optional=True)))
        self.addParameter(self._advanced(QgsProcessingParameterString(
            self.LOCAL_SENSOR, "Local sensor/source label", defaultValue="LOCAL_6B_SR", optional=True)))
        self.addParameter(self._advanced(QgsProcessingParameterString(
            self.LOCAL_SENSOR_CODE, "Local sensor code", defaultValue="LOCAL6B", optional=True)))
        self.addParameter(self._advanced(QgsProcessingParameterString(
            self.LOCAL_BANDS, "Local band map: BLUE,GREEN,RED,NIR,SWIR1,SWIR2", defaultValue="1,2,3,4,5,6")))
        self.addParameter(self._advanced(QgsProcessingParameterCrs(
            self.LOCAL_SOURCE_CRS, "Source CRS override (only if local raster CRS is missing/wrong)", optional=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.GEN_NDVI, "Generate NDVI (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.GEN_NDBI, "Generate NDBI (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.GEN_MNDWI, "Generate MNDWI (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.GEN_SAVI, "Generate SAVI (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterEnum(
            self.INDEX_VALIDITY, "Index validity mode (legacy/local)",
            options=["COMMON_SIX_BAND", "INDEX_SPECIFIC_BANDS"], defaultValue=0)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.GRID_STATS, "Generate acquisition-grid statistics (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterEnum(
            self.ZONE_PIXEL_RULE, "Zone pixel rule (legacy/local)",
            options=["PIXEL_CENTER", "ALL_TOUCHED"], defaultValue=0)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.BUILD_MOSAICS, "Build annual index VRT mosaics (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.WRITE_MOSAIC_TIF, "Write annual GeoTIFF mosaics (legacy/local)", defaultValue=False)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.WRITE_PREVIEWS, "Write PNG previews (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.BUILD_DASHBOARD, "Build offline dashboard (legacy/local)", defaultValue=True)))
        self.addParameter(self._advanced(QgsProcessingParameterBoolean(self.BUILD_OVERVIEWS, "Build raster overviews", defaultValue=True)))

        self.addParameter(QgsProcessingParameterBoolean(self.RESUME, "Resume compatible run", defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.OVERWRITE, "Overwrite derived outputs", defaultValue=False))
        self.addParameter(QgsProcessingParameterBoolean(self.AUTOLOAD, "Auto-load selected results", defaultValue=True))
        self.addParameter(QgsProcessingParameterFolderDestination(self.OUT, "Output folder / parent folder"))

        self.addOutput(QgsProcessingOutputFolder(self.OUT_FOLDER, "Analysis folder"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_HTML, "HTML report/dashboard"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_GPKG, "Analysis GeoPackage"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_XLSX, "XLSX workbook (full package mode)"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_ZIP, "Final ZIP (full package mode)"))
        self.addOutput(QgsProcessingOutputString(self.OUT_ENGINE, "Resolved input/engine mode"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_VECTOR_GPKG, "Vector Planning GeoPackage"))

    @staticmethod
    def _is_tiff(path):
        return str(path or "").lower().endswith((".tif", ".tiff"))

    @staticmethod
    def _is_zip(path):
        return str(path or "").lower().endswith(".zip")

    @staticmethod
    def _looks_like_full_package(folder):
        p = Path(folder)
        return (
            (p / "project" / "run_configuration.json").exists()
            and (p / "metadata" / "run_manifest.csv").exists()
            and (p / "metadata" / "grid_metadata.csv").exists()
            and (p / "metadata" / "scene_catalog.csv").exists()
            and (p / "vector" / "acquisition_grid.gpkg").exists()
            and (p / "rasters").is_dir()
        )

    @staticmethod
    def _looks_like_p01(folder):
        p = Path(folder)
        return (
            (p / "project" / "run_configuration.json").exists()
            and (p / "metadata" / "run_manifest.csv").exists()
            and (p / "vector" / "acquisition_grid.gpkg").exists()
        )

    def _resolve_mode(self, parameters, context):
        idx = self.parameterAsEnum(parameters, self.INPUT_MODE, context)
        selected = self.MODES[idx]
        input_file = (self.parameterAsFile(parameters, self.INPUT_FILE, context) or "").strip()
        input_folder = (self.parameterAsFile(parameters, self.INPUT_FOLDER, context) or "").strip()

        if idx == 0:  # auto
            if input_file:
                if self._is_zip(input_file):
                    return "GEE_RUN_ZIP", input_file
                if self._is_tiff(input_file):
                    return "LOCAL_MULTIBAND_GEOTIFF", input_file
                raise QgsProcessingException("AUTO_DETECT: INPUT_FILE must be a .zip, .tif or .tiff file.")
            if input_folder:
                if self._looks_like_full_package(input_folder):
                    return "GEE_RUN_FOLDER", input_folder
                if self._looks_like_p01(input_folder):
                    return "P01_RUN_FOLDER", input_folder
                raise QgsProcessingException("AUTO_DETECT: folder does not match a PWK-GEE full package or legacy P01 run structure.")
            raise QgsProcessingException("AUTO_DETECT requires INPUT_FILE or INPUT_FOLDER.")

        if idx == 1:
            if not input_file or not self._is_zip(input_file):
                raise QgsProcessingException("PWK-GEE Package ZIP mode requires INPUT_FILE=.zip")
            return "GEE_RUN_ZIP", input_file
        if idx == 2:
            if not input_folder:
                raise QgsProcessingException("PWK-GEE Run Folder mode requires INPUT_FOLDER.")
            if not self._looks_like_full_package(input_folder):
                raise QgsProcessingException("INPUT_FOLDER is not a complete PWK-GEE package (grid_metadata/scene_catalog/final rasters not found).")
            return "GEE_RUN_FOLDER", input_folder
        if idx == 3:
            if not input_file or not self._is_tiff(input_file):
                raise QgsProcessingException("Local Multiband GeoTIFF mode requires INPUT_FILE=.tif/.tiff")
            return "LOCAL_MULTIBAND_GEOTIFF", input_file
        if idx == 4:
            if not input_folder or not self._looks_like_p01(input_folder):
                raise QgsProcessingException("Legacy P01 Run Folder mode requires a valid P01 run folder.")
            return "P01_RUN_FOLDER", input_folder
        raise QgsProcessingException(f"Unsupported input mode: {selected}")

    def _single_package_year(self, parameters, context):
        raw = (self.parameterAsString(parameters, self.YEAR_SELECTION, context) or "").strip()
        if not raw or raw.lower() in ("auto", "all"):
            return 0
        years = [int(x) for x in re.findall(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)", raw)]
        years = sorted(set(years))
        if len(years) != 1:
            raise QgsProcessingException(
                "Full PWK-GEE package mode accepts one analysis year per run. Leave blank for auto-detect or enter one 4-digit year."
            )
        return years[0]

    def _full_package_params(self, parameters, context, mode, source):
        crs_idx = self.parameterAsEnum(parameters, self.CRS_MODE, context)
        zones = self.parameterAsVectorLayer(parameters, self.ZONES, context)
        core = self.parameterAsVectorLayer(parameters, self.CORE, context)
        return {
            "INPUT_MODE": 1 if mode == "GEE_RUN_ZIP" else 0,
            "GEE_RUN_FOLDER": source if mode == "GEE_RUN_FOLDER" else "",
            "GEE_RUN_ZIP": source if mode == "GEE_RUN_ZIP" else "",
            "YEAR": self._single_package_year(parameters, context),
            "ANALYSIS_CRS_MODE": crs_idx,
            "ANALYSIS_CRS": self.parameterAsCrs(parameters, self.USER_CRS, context),
            "TARGET_RESOLUTION_M": self.parameterAsDouble(parameters, self.RESOLUTION, context),
            "ANALYTICAL_GRID_SIZES_M": self.parameterAsString(parameters, self.GRID_SIZES, context),
            "ADMIN_ZONES": zones,
            "ZONE_ID_FIELD": self.parameterAsString(parameters, self.ZONE_ID, context),
            "ZONE_NAME_FIELD": self.parameterAsString(parameters, self.ZONE_NAME, context),
            "URBAN_CORE_LAYER": core,
            "GRADIENT_DISTANCES_M": self.parameterAsString(parameters, self.GRADIENTS, context),
            "SAVI_L": self.parameterAsDouble(parameters, self.SAVI_L, context),
            "EVIDENCE_INSUFFICIENT_MAX": self.parameterAsInt(parameters, self.EVID_INSUF_MAX, context),
            "EVIDENCE_MODERATE_START": self.parameterAsInt(parameters, self.EVID_MOD_START, context),
            "EVIDENCE_HIGH_START": self.parameterAsInt(parameters, self.EVID_HIGH_START, context),
            "TYPOLOGY_NDVI_VEGETATED": self.parameterAsDouble(parameters, self.TYPO_VEG, context),
            "TYPOLOGY_NDBI_BUILT": self.parameterAsDouble(parameters, self.TYPO_BUILT, context),
            "TYPOLOGY_BUILT_NDVI_MAX": self.parameterAsDouble(parameters, self.TYPO_BUILT_NDVI_MAX, context),
            "TYPOLOGY_MNDWI_WATER": self.parameterAsDouble(parameters, self.TYPO_WATER, context),
            "TYPOLOGY_BSI_BARE": self.parameterAsDouble(parameters, self.TYPO_BARE, context),
            "RESUME_EXISTING": self.parameterAsBool(parameters, self.RESUME, context),
            "OVERWRITE_EXISTING": self.parameterAsBool(parameters, self.OVERWRITE, context),
            "WRITE_MAPS": self.parameterAsBool(parameters, self.WRITE_MAPS, context),
            "WRITE_XLSX": self.parameterAsBool(parameters, self.WRITE_XLSX, context),
            "WRITE_FINAL_ZIP": self.parameterAsBool(parameters, self.WRITE_FINAL_ZIP, context),
            "VECTOR_OUTPUT_MODE": self.parameterAsEnum(parameters, self.VECTOR_MODE, context),
            "VECTOR_MIN_AREA_M2": self.parameterAsDouble(parameters, self.VECTOR_MIN_AREA, context),
            "KEEP_VECTOR_CLASS_RASTERS": self.parameterAsBool(parameters, self.KEEP_VECTOR_CLASS_RASTERS, context),
            "AUTO_LOAD_RESULTS": self.parameterAsBool(parameters, self.AUTOLOAD, context),
            "OUTPUT_PARENT": self.parameterAsString(parameters, self.OUT, context),
        }

    def _legacy_params(self, parameters, context, mode, source):
        crs_idx = self.parameterAsEnum(parameters, self.CRS_MODE, context)
        zones = self.parameterAsVectorLayer(parameters, self.ZONES, context)
        core = self.parameterAsVectorLayer(parameters, self.CORE, context)
        mapped = {
            "INPUT_MODE": 0 if mode == "P01_RUN_FOLDER" else 1,
            "P01_RUN_FOLDER": source if mode == "P01_RUN_FOLDER" else "",
            "LOCAL_SPECTRAL_RASTER": source if mode == "LOCAL_MULTIBAND_GEOTIFF" else "",
            "LOCAL_OBSERVATION_COUNT_RASTER": self.parameterAsFile(parameters, self.LOCAL_OBS, context),
            "LOCAL_PROJECT_NAME": self.parameterAsString(parameters, self.LOCAL_PROJECT, context),
            "LOCAL_SENSOR_NAME": self.parameterAsString(parameters, self.LOCAL_SENSOR, context),
            "LOCAL_SENSOR_CODE": self.parameterAsString(parameters, self.LOCAL_SENSOR_CODE, context),
            "LOCAL_BAND_MAP": self.parameterAsString(parameters, self.LOCAL_BANDS, context),
            "LOCAL_SOURCE_CRS_OVERRIDE": self.parameterAsCrs(parameters, self.LOCAL_SOURCE_CRS, context),
            "LOCAL_ANALYSIS_CRS_MODE": crs_idx,
            "LOCAL_ANALYSIS_CRS": self.parameterAsCrs(parameters, self.USER_CRS, context),
            "LOCAL_TARGET_RESOLUTION_M": self.parameterAsDouble(parameters, self.RESOLUTION, context),
            "YEAR_SELECTION": self.parameterAsString(parameters, self.YEAR_SELECTION, context),
            "GENERATE_NDVI": self.parameterAsBool(parameters, self.GEN_NDVI, context),
            "GENERATE_NDBI": self.parameterAsBool(parameters, self.GEN_NDBI, context),
            "GENERATE_MNDWI": self.parameterAsBool(parameters, self.GEN_MNDWI, context),
            "GENERATE_SAVI": self.parameterAsBool(parameters, self.GEN_SAVI, context),
            "SAVI_L": self.parameterAsDouble(parameters, self.SAVI_L, context),
            "INDEX_VALIDITY_MODE": self.parameterAsEnum(parameters, self.INDEX_VALIDITY, context),
            "GENERATE_GRID_STATISTICS": self.parameterAsBool(parameters, self.GRID_STATS, context),
            "ANALYSIS_ZONES": zones,
            "ZONE_ID_FIELD": self.parameterAsString(parameters, self.ZONE_ID, context),
            "ZONE_NAME_FIELD": self.parameterAsString(parameters, self.ZONE_NAME, context),
            "ZONE_PIXEL_RULE": self.parameterAsEnum(parameters, self.ZONE_PIXEL_RULE, context),
            "URBAN_CORE_LAYER": core,
            "GRADIENT_DISTANCES_M": self.parameterAsString(parameters, self.GRADIENTS, context),
            "BUILD_INDEX_MOSAICS": self.parameterAsBool(parameters, self.BUILD_MOSAICS, context),
            "WRITE_GEOTIFF_MOSAICS": self.parameterAsBool(parameters, self.WRITE_MOSAIC_TIF, context),
            "WRITE_PREVIEWS": self.parameterAsBool(parameters, self.WRITE_PREVIEWS, context),
            "BUILD_DASHBOARD": self.parameterAsBool(parameters, self.BUILD_DASHBOARD, context),
            "AUTO_LOAD_INDEX_MOSAICS": self.parameterAsBool(parameters, self.AUTOLOAD, context),
            "BUILD_OVERVIEWS": self.parameterAsBool(parameters, self.BUILD_OVERVIEWS, context),
            "RESUME_EXISTING": self.parameterAsBool(parameters, self.RESUME, context),
            "OVERWRITE_EXISTING": self.parameterAsBool(parameters, self.OVERWRITE, context),
            "OUTPUT_FOLDER": self.parameterAsString(parameters, self.OUT, context),
        }
        return mapped

    @staticmethod
    def _run_internal(algorithm, mapped, context, feedback):
        # Internal engines are intentionally not registered with the provider.
        # Initialize their definitions so parameterAs* works, then execute in the
        # current main thread under the unified algorithm's NoThreading flag.
        algorithm.initAlgorithm()
        return algorithm.processAlgorithm(mapped, context, feedback)

    def processAlgorithm(self, parameters, context, feedback):
        mode, source = self._resolve_mode(parameters, context)
        feedback.pushInfo(f"Unified P02 resolved input mode: {mode}")
        feedback.pushInfo("One visible interface; internal adapter selected without modifying raw source.")

        if mode in ("GEE_RUN_ZIP", "GEE_RUN_FOLDER"):
            feedback.pushInfo("Engine profile: FULL_PWK_GEE_PACKAGE — multisensor Landsat/Sentinel-2 evidence/temporal/multi-scale analytics.")
            child = PWKGEEPackageRegionalUrbanAnalytics()
            result = self._run_internal(child, self._full_package_params(parameters, context, mode, source), context, feedback)
            return {
                self.OUT_FOLDER: result.get("ANALYSIS_FOLDER", ""),
                self.OUT_HTML: result.get("HTML_REPORT", ""),
                self.OUT_GPKG: result.get("ANALYSIS_GPKG", ""),
                self.OUT_XLSX: result.get("ANALYSIS_XLSX", ""),
                self.OUT_ZIP: result.get("FINAL_ZIP", ""),
                self.OUT_VECTOR_GPKG: result.get("VECTOR_PLANNING_GPKG", ""),
                self.OUT_ENGINE: mode + ":FULL_PWK_GEE_PACKAGE",
            }

        feedback.pushInfo(
            "Engine profile: LEGACY_LOCAL_COMPATIBILITY — preserves P02 local/P01 workflow. "
            "Full temporal provenance/typology/XLSX/final ZIP require a complete PWK-GEE package."
        )
        child = PWKGEERegionalUrbanAnalytics()
        result = self._run_internal(child, self._legacy_params(parameters, context, mode, source), context, feedback)
        return {
            self.OUT_FOLDER: result.get("P02_OUTPUT_FOLDER", ""),
            self.OUT_HTML: result.get("DASHBOARD_HTML", ""),
            self.OUT_GPKG: result.get("ANALYSIS_GPKG", ""),
            self.OUT_XLSX: "",
            self.OUT_ZIP: "",
            self.OUT_VECTOR_GPKG: "",
            self.OUT_ENGINE: mode + ":LEGACY_LOCAL_COMPATIBILITY",
        }
