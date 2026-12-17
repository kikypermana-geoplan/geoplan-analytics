# -*- coding: utf-8 -*-
"""
PWK-GEE Regional–Urban Spatial Analytics v1.2.2 PATHSAFE MAPCRS HOTFIX
Standalone QGIS Processing algorithm for QGIS 3.40.x / Python 3.12 / GDAL 3.12.

Primary use case: analysis of a completed PWK-GEE annual multisensor package
(Landsat 8/9 or Sentinel-2) or its extracted root folder.

Scientific safeguards:
- raw GEE outputs are read-only evidence;
- source CRS is never relabelled; analytical copies are warped;
- NoData != zero;
- observation count != condition;
- spectral condition != confidence;
- NDBI/BSI are spectral tendencies, not built-up ground truth;
- one-year composite is not temporal change detection.
"""

import logging as _geoplan_logging
import os
import re
import csv
import io
import json
import math
import time
import base64
import shutil
import zipfile
import hashlib
import traceback
import statistics
import gc
from pathlib import Path
from datetime import datetime, timezone
from collections import defaultdict, Counter

import numpy as np

from qgis.PyQt.QtCore import QCoreApplication, QSizeF
from qgis.PyQt.QtGui import QColor, QFont
from qgis.core import (
    Qgis,
    QgsApplication,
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
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
    QgsVectorLayer,
    QgsRasterLayer,
    QgsGeometry,
    QgsFeature,
    QgsVectorFileWriter,
    QgsWkbTypes,
    QgsPrintLayout,
    QgsLayoutItemMap,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemScaleBar,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsUnitTypes,
    QgsLayoutExporter,
    QgsMultiBandColorRenderer,
    QgsSingleBandPseudoColorRenderer,
    QgsRasterShader,
    QgsColorRampShader,
    QgsContrastEnhancement,
    QgsRectangle,
    QgsFillSymbol,
    QgsSingleSymbolRenderer,
)

try:
    from osgeo import gdal, ogr, osr
except Exception as e:  # resolved in QGIS runtime
    gdal = ogr = osr = None


TOOL_NAME = "PWK-GEE Regional–Urban Spatial Analytics"
TOOL_VERSION = "1.2.2"
NODATA_FLOAT = -9999.0
COMMON_BANDS = ("blue", "green", "red", "nir", "swir1", "swir2")
INDEX_ORDER = ("NDVI", "NDBI", "MNDWI", "SAVI", "NDMI", "BSI")
AUTHOR_NAME = "Kiky Permana Setiawan"
GTIFF_OPTIONS = [
    "TILED=YES", "COMPRESS=LZW", "BLOCKXSIZE=256", "BLOCKYSIZE=256", "BIGTIFF=IF_SAFER"
]
OVERVIEWS = [2, 4, 8, 16]


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def safe_name(text):
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "").strip())
    return s.strip("_-") or "project"


def _sensor_key(cfg):
    return str((cfg or {}).get("sensor") or (cfg or {}).get("sensor_code") or "UNKNOWN").strip().upper().replace("-", "_").replace(" ", "_")


def _sensor_label(cfg):
    key = _sensor_key(cfg)
    if key in ("LANDSAT", "L89", "LANDSAT_8_9", "LANDSAT8_9"):
        return "Landsat 8/9 Collection 2 Level-2"
    if key in ("SENTINEL_2", "SENTINEL2", "S2", "S2_SR", "SENTINEL_2_SR"):
        return "Sentinel-2 MSI Surface Reflectance"
    return str((cfg or {}).get("sensor") or (cfg or {}).get("sensor_code") or "PWK-GEE multisensor")


def _source_collections(cfg):
    cfg = cfg or {}
    raw = cfg.get("collections") or cfg.get("source_collections") or cfg.get("collection")
    if isinstance(raw, (list, tuple)):
        return " + ".join(str(x) for x in raw if x)
    if raw:
        return str(raw)
    key = _sensor_key(cfg)
    if key in ("LANDSAT", "L89", "LANDSAT_8_9", "LANDSAT8_9"):
        return "LANDSAT/LC08/C02/T1_L2 + LANDSAT/LC09/C02/T1_L2"
    if key in ("SENTINEL_2", "SENTINEL2", "S2", "S2_SR", "SENTINEL_2_SR"):
        return "COPERNICUS/S2_SR_HARMONIZED"
    return "See source run configuration / scene catalog"


def _canonical_band_name(name, sensor_key=""):
    n = str(name or "").strip().lower().replace("-", "").replace("_", "")
    direct = {"blue":"blue", "green":"green", "red":"red", "nir":"nir", "swir1":"swir1", "swir2":"swir2"}
    if n in direct:
        return direct[n]
    sk = str(sensor_key or "").upper()
    if "SENTINEL" in sk or sk.startswith("S2"):
        return {"b2":"blue", "b3":"green", "b4":"red", "b8":"nir", "b8a":"nir", "b11":"swir1", "b12":"swir2"}.get(n, n)
    if "LANDSAT" in sk or sk in ("L89", "LANDSAT8_9", "LANDSAT_8_9"):
        return {"b2":"blue", "b3":"green", "b4":"red", "b5":"nir", "b6":"swir1", "b7":"swir2"}.get(n, n)
    return n


def sha256_file(path, block=1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def md5_file(path, block=1024 * 1024):
    h = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def canonical_json_hash(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def atomic_replace_retry(src, dst, retries=12, base_delay=0.08):
    """Windows-safe atomic replacement after GDAL writers have been released."""
    src, dst = str(src), str(dst)
    last = None
    for attempt in range(max(1, int(retries))):
        try:
            gc.collect()
            os.replace(src, dst)
            # GDAL/QGIS may create a PAM sidecar for the temporary filename.
            # It is not valid provenance after the raster has been finalized.
            for sidecar in (src + ".aux.xml", src + ".ovr"):
                try:
                    if os.path.exists(sidecar):
                        os.remove(sidecar)
                except Exception:
                    _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 195); fallback retained")
            return
        except PermissionError as e:
            last = e
            if attempt + 1 >= max(1, int(retries)):
                break
            time.sleep(base_delay * (attempt + 1))
    if last is not None:
        raise last
    os.replace(src, dst)


def atomic_write_text(path, text, encoding="utf-8"):
    path = str(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".partial"
    with open(tmp, "w", encoding=encoding, newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def atomic_json(path, obj):
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def write_csv(path, rows, fields=None):
    rows = list(rows)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if fields is None:
        fields = []
        seen = set()
        for row in rows:
            for k in row.keys():
                if k not in seen:
                    fields.append(k)
                    seen.add(k)
    tmp = path + ".partial"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow(row)
    os.replace(tmp, path)


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def ffloat(v, default=None):
    try:
        if v is None or str(v).strip() == "":
            return default
        return float(v)
    except Exception:
        return default


def fint(v, default=None):
    try:
        if v is None or str(v).strip() == "":
            return default
        return int(float(v))
    except Exception:
        return default


def unique_ordered(items):
    out = []
    seen = set()
    for x in items:
        if x not in seen:
            out.append(x)
            seen.add(x)
    return out


def pct(n, d):
    return 100.0 * float(n) / float(d) if d else 0.0


def html_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


class PWKGEEPackageRegionalUrbanAnalytics(QgsProcessingAlgorithm):
    INPUT_MODE = "INPUT_MODE"
    GEE_FOLDER = "GEE_RUN_FOLDER"
    GEE_ZIP = "GEE_RUN_ZIP"
    YEAR = "YEAR"
    CRS_MODE = "ANALYSIS_CRS_MODE"
    USER_CRS = "ANALYSIS_CRS"
    RESOLUTION = "TARGET_RESOLUTION_M"
    GRID_SIZES = "ANALYTICAL_GRID_SIZES_M"
    ZONES = "ADMIN_ZONES"
    ZONE_ID = "ZONE_ID_FIELD"
    ZONE_NAME = "ZONE_NAME_FIELD"
    CORE = "URBAN_CORE_LAYER"
    GRADIENTS = "GRADIENT_DISTANCES_M"
    SAVI_L = "SAVI_L"
    EVID_INSUF_MAX = "EVIDENCE_INSUFFICIENT_MAX"
    EVID_MOD_START = "EVIDENCE_MODERATE_START"
    EVID_HIGH_START = "EVIDENCE_HIGH_START"
    TYPO_VEG = "TYPOLOGY_NDVI_VEGETATED"
    TYPO_BUILT = "TYPOLOGY_NDBI_BUILT"
    TYPO_BUILT_NDVI_MAX = "TYPOLOGY_BUILT_NDVI_MAX"
    TYPO_WATER = "TYPOLOGY_MNDWI_WATER"
    TYPO_BARE = "TYPOLOGY_BSI_BARE"
    OVERWRITE = "OVERWRITE_EXISTING"
    RESUME = "RESUME_EXISTING"
    MAPS = "WRITE_MAPS"
    XLSX = "WRITE_XLSX"
    ZIP_FINAL = "WRITE_FINAL_ZIP"
    VECTOR_MODE = "VECTOR_OUTPUT_MODE"
    VECTOR_MIN_AREA = "VECTOR_MIN_AREA_M2"
    KEEP_VECTOR_CLASS_RASTERS = "KEEP_VECTOR_CLASS_RASTERS"
    AUTOLOAD = "AUTO_LOAD_RESULTS"
    OUT = "OUTPUT_PARENT"

    OUT_FOLDER = "ANALYSIS_FOLDER"
    OUT_HTML = "HTML_REPORT"
    OUT_GPKG = "ANALYSIS_GPKG"
    OUT_XLSX = "ANALYSIS_XLSX"
    OUT_ZIP = "FINAL_ZIP"
    OUT_VECTOR_GPKG = "VECTOR_PLANNING_GPKG"

    def tr(self, s):
        return QCoreApplication.translate("PWKGEEPackageRegionalUrbanAnalytics", s)

    def createInstance(self):
        return PWKGEEPackageRegionalUrbanAnalytics()

    def flags(self):
        """Force main-thread execution for QGIS project/layout and external native dependencies."""
        base = super().flags()
        try:
            return base | Qgis.ProcessingAlgorithmFlag.NoThreading
        except AttributeError:
            return base | QgsProcessingAlgorithm.FlagNoThreading

    def name(self):
        return "pwk_gee_package_regional_urban_spatial_analytics_rc3"

    def displayName(self):
        return "P02B — PWK-GEE Package Regional–Urban Spatial Analytics v1.2.2 PATHSAFE MAPCRS"

    def group(self):
        return "PWK-GEE Analytics"

    def groupId(self):
        return "pwk_gee_analytics"

    def shortHelpString(self):
        return self.tr(
            "Local analysis of final multisensor PWK-GEE packages (Landsat/Sentinel-2): folder or ZIP input; audit metadata/provenance/CRS; "
            "rebuild VRT; warp analytical copy; NDVI/NDBI/MNDWI/SAVI/NDMI/BSI; observation evidence; "
            "multi-scale grid statistics; optional admin zonal statistics; urban–regional gradient; typology; "
            "planning-grade vector outputs, maps, HTML, XLSX, GeoPackage, manifest, checksums, and ZIP. Raw GEE data are never modified."
        )

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterEnum(
            self.INPUT_MODE, "Input mode", options=["GEE_RUN_FOLDER", "GEE_RUN_ZIP"], defaultValue=0))
        self.addParameter(QgsProcessingParameterFile(
            self.GEE_FOLDER, "Extracted PWK-GEE run folder", behavior=QgsProcessingParameterFile.Folder, optional=True))
        self.addParameter(QgsProcessingParameterFile(
            self.GEE_ZIP, "PWK-GEE run ZIP", behavior=QgsProcessingParameterFile.File,
            fileFilter="ZIP (*.zip);;All files (*.*)", optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.YEAR, "Analysis year (0 = auto from run_configuration)", QgsProcessingParameterNumber.Integer,
            defaultValue=0, minValue=0, maxValue=2200))
        self.addParameter(QgsProcessingParameterEnum(
            self.CRS_MODE, "Analysis CRS mode",
            options=["AUTO_UTM_FROM_AOI", "KEEP_SOURCE", "USER_DEFINED"], defaultValue=0))
        self.addParameter(QgsProcessingParameterCrs(
            self.USER_CRS, "User-defined analysis CRS (USER_DEFINED only)", optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.RESOLUTION, "Target resolution (metres; 0 = source scale)", QgsProcessingParameterNumber.Double,
            defaultValue=0.0, minValue=0.0, maxValue=10000.0))
        self.addParameter(QgsProcessingParameterString(
            self.GRID_SIZES, "Analytical grid sizes in metres", defaultValue="300,500,1000"))
        self.addParameter(QgsProcessingParameterVectorLayer(
            self.ZONES, "Administrative/zonal polygons (optional)", types=[QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterField(
            self.ZONE_ID, "Zone ID field", parentLayerParameterName=self.ZONES, optional=True))
        self.addParameter(QgsProcessingParameterField(
            self.ZONE_NAME, "Zone name field", parentLayerParameterName=self.ZONES, optional=True))
        self.addParameter(QgsProcessingParameterVectorLayer(
            self.CORE, "Urban core/reference point or polygon (optional)",
            types=[QgsProcessing.TypeVectorPoint, QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterString(
            self.GRADIENTS, "Urban gradient distances (m)", defaultValue="2000,5000,10000,15000"))
        self.addParameter(QgsProcessingParameterNumber(
            self.SAVI_L, "SAVI L", QgsProcessingParameterNumber.Double, defaultValue=0.5, minValue=0.0, maxValue=1.0))
        self.addParameter(QgsProcessingParameterNumber(
            self.EVID_INSUF_MAX, "Evidence: insufficient maximum observation count",
            QgsProcessingParameterNumber.Integer, defaultValue=2, minValue=1, maxValue=1000))
        self.addParameter(QgsProcessingParameterNumber(
            self.EVID_MOD_START, "Evidence: moderate starts at observation count",
            QgsProcessingParameterNumber.Integer, defaultValue=5, minValue=2, maxValue=1000))
        self.addParameter(QgsProcessingParameterNumber(
            self.EVID_HIGH_START, "Evidence: high starts at observation count",
            QgsProcessingParameterNumber.Integer, defaultValue=10, minValue=3, maxValue=1000))
        self.addParameter(QgsProcessingParameterNumber(
            self.TYPO_VEG, "Typology: vegetated NDVI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.50, minValue=-1.0, maxValue=1.5))
        self.addParameter(QgsProcessingParameterNumber(
            self.TYPO_BUILT, "Typology: built-up spectral NDBI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.10, minValue=-1.0, maxValue=1.5))
        self.addParameter(QgsProcessingParameterNumber(
            self.TYPO_BUILT_NDVI_MAX, "Typology: built-up spectral maximum NDVI",
            QgsProcessingParameterNumber.Double, defaultValue=0.45, minValue=-1.0, maxValue=1.5))
        self.addParameter(QgsProcessingParameterNumber(
            self.TYPO_WATER, "Typology: water/wet MNDWI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.20, minValue=-1.0, maxValue=1.5))
        self.addParameter(QgsProcessingParameterNumber(
            self.TYPO_BARE, "Typology: bare/dry BSI threshold",
            QgsProcessingParameterNumber.Double, defaultValue=0.10, minValue=-1.0, maxValue=1.5))
        self.addParameter(QgsProcessingParameterBoolean(self.RESUME, "Resume compatible run", defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.OVERWRITE, "Overwrite derived outputs", defaultValue=False))
        self.addParameter(QgsProcessingParameterBoolean(self.MAPS, "Write PNG maps", defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.XLSX, "Write XLSX_SAFE workbook", defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.ZIP_FINAL, "Write final ZIP package", defaultValue=True))
        self.addParameter(QgsProcessingParameterEnum(
            self.VECTOR_MODE, "Vector planning outputs",
            options=["ALL_PLANNING_CLASSES — Recommended", "CATEGORICAL_ONLY", "OFF"], defaultValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            self.VECTOR_MIN_AREA, "Vector minimum mapping unit (m²; 0 = retain all polygon patches)",
            QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0, maxValue=1000000000.0))
        self.addParameter(QgsProcessingParameterBoolean(
            self.KEEP_VECTOR_CLASS_RASTERS, "Keep intermediate planning-class rasters", defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.AUTOLOAD, "Auto-load selected results", defaultValue=True))
        self.addParameter(QgsProcessingParameterFolderDestination(self.OUT, "Output parent folder"))

        self.addOutput(QgsProcessingOutputFolder(self.OUT_FOLDER, "Analysis folder"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_HTML, "HTML report"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_GPKG, "Analysis GeoPackage"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_XLSX, "XLSX workbook"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_ZIP, "Final ZIP"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_VECTOR_GPKG, "Vector Planning GeoPackage"))

    # -------------------------- logging / checks --------------------------
    def _need_gdal(self):
        if gdal is None or ogr is None or osr is None:
            raise QgsProcessingException("GDAL/OGR Python bindings are required in the QGIS runtime.")
        gdal.UseExceptions()

    def _cancel(self, feedback):
        if feedback and feedback.isCanceled():
            raise InterruptedError("Processing cancelled by user.")

    def _log(self, message, level="INFO"):
        line = f"{utc_now()} [{level}] {message}"
        self._log_rows.append({"utc": utc_now(), "level": level, "message": str(message)})
        if getattr(self, "_log_path", None):
            try:
                with open(self._log_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 466); fallback retained")
        fb = getattr(self, "_feedback", None)
        if fb:
            if level == "WARNING":
                fb.pushWarning(str(message))
            else:
                fb.pushInfo(str(message))

    def _flag(self, code, severity="REVIEW", message="", stage=""):
        self._qa_flags.append({
            "code": code, "severity": severity, "stage": stage, "message": message, "utc": utc_now()
        })
        self._log(f"{code}: {message}", "WARNING" if severity != "PASS" else "INFO")

    # -------------------------- input discovery --------------------------
    def _find_root(self, candidate):
        p = Path(candidate)
        if (p / "project" / "run_configuration.json").exists():
            return p
        matches = list(p.glob("*/project/run_configuration.json"))
        if len(matches) == 1:
            return matches[0].parent.parent
        raise QgsProcessingException(
            f"Cannot identify PWK-GEE run root under: {candidate}. Expected project/run_configuration.json")

    def _extract_zip_selective(self, zip_path, cache_parent, feedback):
        zip_hash = sha256_file(zip_path)
        # PATHSAFE: keep the extraction cache name deliberately short.
        # On Windows, the previous <zip-stem>_<hash> cache name could push
        # deeply nested P01 raster sidecars to the classic MAX_PATH boundary.
        cache = Path(cache_parent) / f"pkg_{zip_hash[:12]}"
        marker = cache / ".extract_complete.json"
        if marker.exists():
            m = read_json(marker, {})
            if m.get("zip_sha256") == zip_hash:
                self._log(f"Reuse verified ZIP extraction cache: {cache}")
                return self._find_root(cache), zip_hash
        if cache.exists():
            shutil.rmtree(cache, ignore_errors=True)
        cache.mkdir(parents=True, exist_ok=True)
        allowed = ("project/", "metadata/", "rasters/", "mosaic/", "vector/", "logs/", "reports/")
        extracted = 0
        with zipfile.ZipFile(zip_path, "r") as z:
            members = z.infolist()
            for i, info in enumerate(members):
                self._cancel(feedback)
                norm = info.filename.replace("\\", "/")
                # GDAL PAM sidecars are non-essential for P02 package analytics
                # and can make otherwise valid Windows paths exceed MAX_PATH.
                # Core GeoTIFF pixels/georeferencing remain in the .tif itself.
                if norm.lower().endswith(".aux.xml"):
                    continue
                parts = [x for x in norm.split("/") if x]
                if not parts:
                    continue
                rel = "/".join(parts[1:]) if len(parts) > 1 else ""
                if not rel or not any(rel.startswith(a) for a in allowed):
                    continue
                if rel.startswith("temp/") or "/temp/" in rel:
                    continue
                target = (cache / norm).resolve()
                if not str(target).startswith(str(cache.resolve())):
                    raise QgsProcessingException("Unsafe path detected in ZIP archive.")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info, "r") as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    extracted += 1
                if feedback and i % 20 == 0:
                    feedback.setProgress(min(8.0, 8.0 * (i + 1) / max(1, len(members))))
        root = self._find_root(cache)
        atomic_json(marker, {"zip": os.path.abspath(zip_path), "zip_sha256": zip_hash,
                             "extracted_files": extracted, "root": str(root), "utc": utc_now()})
        self._log(f"Selective ZIP extraction complete: {extracted} files; temp/ excluded.")
        return root, zip_hash

    def _audit_package(self, root, year_requested):
        required = [
            "project/run_configuration.json", "project/project_summary.json", "project/RUN_COMPLETE.json",
            "metadata/run_manifest.csv", "metadata/grid_metadata.csv", "metadata/grid_scene_manifest.csv",
            "metadata/scene_catalog.csv", "metadata/chunk_manifest.csv", "vector/acquisition_grid.gpkg"
        ]
        missing = [x for x in required if not (root / x).exists()]
        if missing:
            raise QgsProcessingException("PWK-GEE package incomplete. Missing: " + ", ".join(missing))
        cfg = read_json(root / "project/run_configuration.json", {}) or {}
        summary = read_json(root / "project/project_summary.json", {}) or {}
        complete = read_json(root / "project/RUN_COMPLETE.json", {}) or {}
        years = [int(y) for y in cfg.get("years", [])]
        if year_requested and int(year_requested) > 0:
            year = int(year_requested)
            if year not in years:
                raise QgsProcessingException(f"Requested year {year} not present in package years {years}.")
        elif len(years) == 1:
            year = years[0]
        else:
            raise QgsProcessingException("Package has multiple/no years. Specify YEAR explicitly.")
        raster_root = root / "rasters" / str(year)
        if not raster_root.exists():
            raise QgsProcessingException(f"Raster year folder not found: {raster_root}")
        method = str(cfg.get("method") or "MEDIAN").strip().upper()
        try:
            expected_scale = int(round(float(cfg.get("scale")))) if cfg.get("scale") not in (None, "") else 0
        except Exception:
            expected_scale = 0
        s_by_grid, o_by_grid = {}, {}
        discovery_rows = []
        for grid_dir in sorted([x for x in raster_root.iterdir() if x.is_dir()]):
            tifs = sorted(grid_dir.glob("*.tif"))
            obs_candidates = [x for x in tifs if "_OBSCOUNT_" in x.name.upper()]
            spec_candidates = [x for x in tifs if "_OBSCOUNT_" not in x.name.upper()]
            if method:
                preferred = [x for x in spec_candidates if f"_{method}_" in x.name.upper()]
                if preferred:
                    spec_candidates = preferred
            if expected_scale > 0:
                token = f"_{expected_scale}M.TIF"
                preferred_spec = [x for x in spec_candidates if x.name.upper().endswith(token)]
                preferred_obs = [x for x in obs_candidates if x.name.upper().endswith(token)]
                if preferred_spec:
                    spec_candidates = preferred_spec
                if preferred_obs:
                    obs_candidates = preferred_obs
            if len(spec_candidates) == 1 and len(obs_candidates) == 1:
                gid = grid_dir.name
                s_by_grid[gid] = spec_candidates[0]
                o_by_grid[gid] = obs_candidates[0]
                discovery_rows.append({"grid_id":gid,"spectral":spec_candidates[0].name,"obscount":obs_candidates[0].name})
            elif spec_candidates or obs_candidates:
                raise QgsProcessingException(
                    f"Ambiguous/incomplete final raster pair in {grid_dir}: "
                    f"spectral={[x.name for x in spec_candidates]}, obscount={[x.name for x in obs_candidates]}. "
                    f"Expected sensor={cfg.get('sensor')}, method={method}, scale={expected_scale or 'AUTO'} m."
                )
        if not s_by_grid or not o_by_grid:
            raise QgsProcessingException(
                f"Final spectral/observation rasters not found under {raster_root}. "
                f"Discovery is sensor-agnostic and resolution-aware; expected method={method}, scale={expected_scale or 'AUTO'} m."
            )
        if set(s_by_grid) != set(o_by_grid):
            raise QgsProcessingException("Spectral and observation-count grid IDs do not match.")
        spectral = list(s_by_grid.values())
        obscount = list(o_by_grid.values())
        grid_metadata = read_csv(root / "metadata/grid_metadata.csv")
        scene_catalog = read_csv(root / "metadata/scene_catalog.csv")
        grid_scene = read_csv(root / "metadata/grid_scene_manifest.csv")
        if len(grid_metadata) != len(spectral):
            self._flag("GRID_METADATA_COUNT_MISMATCH", "REVIEW",
                       f"grid_metadata rows={len(grid_metadata)}, final raster grids={len(spectral)}", "INPUT_AUDIT")
        return {
            "cfg": cfg, "summary": summary, "complete": complete, "year": year,
            "spectral": s_by_grid, "obscount": o_by_grid, "grid_metadata": grid_metadata,
            "scene_catalog": scene_catalog, "grid_scene": grid_scene,
            "gpkg": root / "vector/acquisition_grid.gpkg",
            "sensor_key": _sensor_key(cfg), "sensor_label": _sensor_label(cfg),
            "source_collections": _source_collections(cfg),
            "expected_band_schema": tuple(str(x).strip().lower() for x in (cfg.get("band_schema") or COMMON_BANDS)),
            "source_scale_m": expected_scale or cfg.get("scale"), "discovery_rows": discovery_rows
        }

    # -------------------------- vector / CRS helpers --------------------------
    def _open_aoi(self, gpkg):
        ds = ogr.Open(str(gpkg), 0)
        if ds is None:
            raise QgsProcessingException("Cannot open acquisition_grid.gpkg")
        ly = ds.GetLayerByName("aoi_reference")
        if ly is None:
            ds = None
            raise QgsProcessingException("Layer aoi_reference not found in acquisition_grid.gpkg")
        srs = ly.GetSpatialRef()
        if srs is None:
            ds = None
            raise QgsProcessingException("aoi_reference has no CRS.")
        geom_union = None
        for ft in ly:
            g = ft.GetGeometryRef()
            if g is None:
                continue
            gc = g.Clone()
            geom_union = gc if geom_union is None else geom_union.Union(gc)
        if geom_union is None or geom_union.IsEmpty():
            ds = None
            raise QgsProcessingException("aoi_reference contains no valid geometry.")
        srs2 = srs.Clone()
        ds = None
        return geom_union, srs2

    def _authid_from_srs(self, srs):
        try:
            s = srs.Clone()
            s.AutoIdentifyEPSG()
            code = s.GetAuthorityCode(None)
            name = s.GetAuthorityName(None)
            if name and code:
                return f"{name}:{code}"
        except Exception:
            _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 664); fallback retained")
        return ""

    def _transform_geom(self, geom, src_srs, dst_srs):
        src = src_srs.Clone(); dst = dst_srs.Clone()
        try:
            src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        except Exception:
            _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 673); fallback retained")
        tr = osr.CoordinateTransformation(src, dst)
        g = geom.Clone()
        g.Transform(tr)
        return g

    def _auto_utm(self, geom, src_srs):
        wgs = osr.SpatialReference(); wgs.ImportFromEPSG(4326)
        g = self._transform_geom(geom, src_srs, wgs)
        c = g.Centroid(); lon, lat = c.GetX(), c.GetY()
        zone = int(math.floor((lon + 180.0) / 6.0) + 1)
        zone = max(1, min(60, zone))
        epsg = (32600 if lat >= 0 else 32700) + zone
        s = osr.SpatialReference(); s.ImportFromEPSG(epsg)
        return s, epsg, lon, lat

    def _write_aoi_analysis(self, out_gpkg, aoi_geom, src_srs, dst_srs, metadata):
        if os.path.exists(out_gpkg):
            try: os.remove(out_gpkg)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 693); fallback retained")
        drv = ogr.GetDriverByName("GPKG")
        ds = drv.CreateDataSource(out_gpkg)
        ly = ds.CreateLayer("aoi_analysis", srs=dst_srs, geom_type=ogr.wkbMultiPolygon)
        for name, width in [("project", 128), ("run_id", 80), ("src_crs", 64), ("analysis_crs", 64)]:
            fd = ogr.FieldDefn(name, ogr.OFTString); fd.SetWidth(width); ly.CreateField(fd)
        ly.CreateField(ogr.FieldDefn("area_km2", ogr.OFTReal))
        g = self._transform_geom(aoi_geom, src_srs, dst_srs)
        if g.GetGeometryType() in (ogr.wkbPolygon, ogr.wkbPolygon25D):
            mg = ogr.Geometry(ogr.wkbMultiPolygon); mg.AddGeometry(g); g = mg
        ft = ogr.Feature(ly.GetLayerDefn())
        ft.SetField("project", str(metadata.get("project", "")))
        ft.SetField("run_id", str(metadata.get("run_id", "")))
        ft.SetField("src_crs", self._authid_from_srs(src_srs))
        ft.SetField("analysis_crs", self._authid_from_srs(dst_srs))
        ft.SetField("area_km2", float(g.GetArea()) / 1e6)
        ft.SetGeometry(g); ly.CreateFeature(ft)
        ft = None; ds = None
        return g

    def _delete_layer_by_name(self, ds, layer_name):
        for i in range(ds.GetLayerCount()):
            ly = ds.GetLayer(i)
            if ly is not None and ly.GetName() == layer_name:
                ds.DeleteLayer(i)
                return True
        return False

    def _append_layer_from_ogr(self, target_gpkg, layer_name, source_records, srs, geom_type, field_defs):
        drv = ogr.GetDriverByName("GPKG")
        ds = ogr.Open(target_gpkg, 1)
        if ds is None:
            raise QgsProcessingException(f"Cannot update GeoPackage: {target_gpkg}")
        self._delete_layer_by_name(ds, layer_name)
        ly = ds.CreateLayer(layer_name, srs=srs if geom_type != ogr.wkbNone else None, geom_type=geom_type)
        for name, typ, width in field_defs:
            fd = ogr.FieldDefn(name, typ)
            if width: fd.SetWidth(width)
            ly.CreateField(fd)
        for rec in source_records:
            ft = ogr.Feature(ly.GetLayerDefn())
            for name, _, _ in field_defs:
                if name in rec and rec[name] is not None:
                    try: ft.SetField(name, rec[name])
                    except Exception: ft.SetField(name, str(rec[name]))
            g = rec.get("_geometry")
            if g is not None:
                ft.SetGeometry(g)
            ly.CreateFeature(ft); ft = None
        ds = None

    # -------------------------- raster QA / normalization --------------------------
    def _raster_info(self, path):
        ds = gdal.Open(str(path), gdal.GA_ReadOnly)
        if ds is None:
            raise QgsProcessingException(f"Cannot open raster: {path}")
        gt = ds.GetGeoTransform(can_return_null=True)
        info = {
            "path": str(path), "width": ds.RasterXSize, "height": ds.RasterYSize,
            "bands": ds.RasterCount, "projection": ds.GetProjectionRef() or "", "gt": gt,
            "pixel_x": abs(gt[1]) if gt else None, "pixel_y": abs(gt[5]) if gt else None,
            "descriptions": [], "types": [], "nodata": []
        }
        for i in range(1, ds.RasterCount + 1):
            b = ds.GetRasterBand(i)
            info["descriptions"].append((b.GetDescription() or "").strip().lower())
            info["types"].append(gdal.GetDataTypeName(b.DataType))
            info["nodata"].append(b.GetNoDataValue())
        ds = None
        return info

    def _audit_source_tiles(self, package):
        records = []
        ref_s = ref_o = None
        for gid in sorted(package["spectral"]):
            sp = package["spectral"][gid]; op = package["obscount"][gid]
            si = self._raster_info(sp); oi = self._raster_info(op)
            status = "PASS"; issues = []
            expected = tuple(package.get("expected_band_schema") or COMMON_BANDS)
            expected = tuple(_canonical_band_name(x, package.get("sensor_key", "")) for x in expected)
            actual = tuple(_canonical_band_name(x, package.get("sensor_key", "")) for x in si["descriptions"])
            if si["bands"] != 6:
                status = "FAIL"; issues.append("BAND_COUNT_MISMATCH")
            elif actual != COMMON_BANDS:
                # A PWK-GEE package may carry empty raster descriptions while its
                # run configuration contains the authoritative canonical band_schema.
                if all(not x for x in si["descriptions"]) and expected == COMMON_BANDS:
                    issues.append("BAND_DESCRIPTIONS_RECOVERED_FROM_RUN_CONFIG")
                    self._flag("BAND_DESCRIPTIONS_RECOVERED_FROM_RUN_CONFIG", "REVIEW", f"{gid}: raster band descriptions empty; canonical order recovered from run_configuration.band_schema.", "INPUT_AUDIT")
                else:
                    status = "FAIL"; issues.append("BAND_SCHEMA_MISMATCH")
            if any(x is None or abs(float(x) - NODATA_FLOAT) > 1e-6 for x in si["nodata"]):
                status = "FAIL"; issues.append("SPECTRAL_NODATA_MISMATCH")
            if oi["bands"] != 1 or oi["types"][0] != "UInt16" or oi["descriptions"][0] != "observation_count":
                status = "FAIL"; issues.append("OBSCOUNT_SCHEMA_MISMATCH")
            if si["width"] != oi["width"] or si["height"] != oi["height"] or si["gt"] != oi["gt"] or si["projection"] != oi["projection"]:
                status = "FAIL"; issues.append("PAIR_ALIGNMENT_MISMATCH")
            if ref_s is None:
                ref_s = si; ref_o = oi
            else:
                if si["projection"] != ref_s["projection"] or abs(si["pixel_x"] - ref_s["pixel_x"]) > 1e-6:
                    status = "FAIL"; issues.append("SPECTRAL_GRID_INCONSISTENT")
            records.append({"grid_id": gid, "status": status, "issues": ";".join(issues),
                            "spectral": str(sp), "obscount": str(op),
                            "spectral_sha256": sha256_file(sp), "obscount_sha256": sha256_file(op),
                            "width": si["width"], "height": si["height"], "pixel_m": si["pixel_x"]})
        failed = [r for r in records if r["status"] == "FAIL"]
        if failed:
            raise QgsProcessingException("Source raster QA failed: " + json.dumps(failed[:3], ensure_ascii=False))
        return records, ref_s

    def _source_vrt_valid(self, vrt_path):
        if not os.path.exists(vrt_path):
            return False
        try:
            ds = gdal.Open(vrt_path, gdal.GA_ReadOnly)
            if ds is None:
                return False
            ok = ds.RasterXSize > 0 and ds.RasterYSize > 0
            ds = None
            return ok
        except Exception:
            return False

    def _make_vrt_relative(self, vrt_path):
        from defusedxml import ElementTree as ET
        from defusedxml.common import DefusedXmlException
        try:
            tree = ET.parse(vrt_path, forbid_dtd=True, forbid_entities=True, forbid_external=True); root = tree.getroot(); base = os.path.dirname(os.path.abspath(vrt_path))
            changed = False
            for node in root.iter("SourceFilename"):
                txt = node.text or ""
                if txt and os.path.isabs(txt):
                    node.text = os.path.relpath(txt, base).replace("\\", "/")
                    node.set("relativeToVRT", "1"); changed = True
            if changed:
                tree.write(vrt_path, encoding="UTF-8", xml_declaration=True)
        except DefusedXmlException as exc:
            raise QgsProcessingException("Unsafe XML rejected in generated VRT.") from exc
        except Exception as e:
            self._flag("VRT_RELATIVE_PATH_REWRITE_FAILED", "REVIEW", str(e), "MOSAIC")

    def _build_vrt(self, files, out_vrt, nodata, band_descs=None):
        os.makedirs(os.path.dirname(out_vrt), exist_ok=True)
        tmp = out_vrt + ".partial.vrt"
        try:
            if os.path.exists(tmp): os.remove(tmp)
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 837); fallback retained")
        opts = gdal.BuildVRTOptions(resolution="highest", srcNodata=nodata, VRTNodata=nodata)
        ds = gdal.BuildVRT(tmp, [str(x) for x in files], options=opts)
        if ds is None:
            raise QgsProcessingException(f"gdal.BuildVRT failed: {out_vrt}")
        ds.FlushCache(); ds = None
        atomic_replace_retry(tmp, out_vrt)
        self._make_vrt_relative(out_vrt)
        if band_descs:
            ds = gdal.Open(out_vrt, gdal.GA_Update)
            if ds:
                for i, d in enumerate(band_descs, 1):
                    if i <= ds.RasterCount: ds.GetRasterBand(i).SetDescription(d)
                ds = None
        return out_vrt

    def _warp_spectral(self, src_vrt, out_tif, analysis_srs, aoi_gpkg, resolution, overwrite, feedback):
        if os.path.exists(out_tif) and not overwrite:
            self._log(f"Reuse analytical spectral raster: {out_tif}")
            return out_tif
        tmp = out_tif + ".partial.tif"
        if os.path.exists(tmp): os.remove(tmp)
        opts = gdal.WarpOptions(
            format="GTiff", dstSRS=analysis_srs.ExportToWkt(), xRes=resolution, yRes=resolution,
            targetAlignedPixels=True, resampleAlg="bilinear", srcNodata=NODATA_FLOAT, dstNodata=NODATA_FLOAT,
            cutlineDSName=aoi_gpkg, cutlineLayer="aoi_analysis", cropToCutline=True,
            multithread=False, creationOptions=GTIFF_OPTIONS,
            warpOptions=["NUM_THREADS=1"], errorThreshold=0.0
        )
        ds = gdal.Warp(tmp, src_vrt, options=opts)
        if ds is None:
            raise QgsProcessingException("Spectral warp/reprojection failed.")
        ds.SetMetadataItem("PROCESSING", "TRUE_REPROJECTION_GDAL_WARP")
        for i, d in enumerate(COMMON_BANDS, 1):
            ds.GetRasterBand(i).SetDescription(d)
            ds.GetRasterBand(i).SetNoDataValue(NODATA_FLOAT)
        ds.FlushCache(); ds = None
        atomic_replace_retry(tmp, out_tif)
        self._build_overviews(out_tif, "AVERAGE")
        return out_tif

    def _warp_obscount_aligned(self, src_vrt, out_tif, analysis_srs, aoi_gpkg, spectral_ref, overwrite):
        if os.path.exists(out_tif) and not overwrite:
            self._log(f"Reuse analytical observation-count raster: {out_tif}")
            return out_tif
        ref = gdal.Open(spectral_ref, gdal.GA_ReadOnly)
        gt = ref.GetGeoTransform(); w, h = ref.RasterXSize, ref.RasterYSize
        xmin, ymax = gt[0], gt[3]; xmax = xmin + w * gt[1]; ymin = ymax + h * gt[5]
        ref = None
        tmp = out_tif + ".partial.tif"
        if os.path.exists(tmp): os.remove(tmp)
        opts = gdal.WarpOptions(
            format="GTiff", dstSRS=analysis_srs.ExportToWkt(), outputBounds=(xmin, ymin, xmax, ymax),
            width=w, height=h, resampleAlg="near", srcNodata=0, dstNodata=0,
            cutlineDSName=aoi_gpkg, cutlineLayer="aoi_analysis", cropToCutline=False,
            outputType=gdal.GDT_UInt16, multithread=False, creationOptions=GTIFF_OPTIONS,
            warpOptions=["NUM_THREADS=1"], errorThreshold=0.0
        )
        ds = gdal.Warp(tmp, src_vrt, options=opts)
        if ds is None:
            raise QgsProcessingException("Observation-count warp/reprojection failed.")
        b = ds.GetRasterBand(1); b.SetDescription("observation_count"); b.SetNoDataValue(0)
        ds.SetMetadataItem("PROCESSING", "TRUE_REPROJECTION_GDAL_WARP_NEAREST")
        b.FlushCache(); b = None
        ds.FlushCache(); ds = None
        gc.collect()
        atomic_replace_retry(tmp, out_tif)
        self._build_overviews(out_tif, "NEAREST")
        self._assert_raster_pair(spectral_ref, out_tif)
        return out_tif

    def _assert_raster_pair(self, a, b):
        da = gdal.Open(a, gdal.GA_ReadOnly); db = gdal.Open(b, gdal.GA_ReadOnly)
        ok = da and db and da.RasterXSize == db.RasterXSize and da.RasterYSize == db.RasterYSize
        ok = ok and tuple(da.GetGeoTransform()) == tuple(db.GetGeoTransform())
        if da and db:
            sa = osr.SpatialReference(); sb = osr.SpatialReference()
            sa.ImportFromWkt(da.GetProjectionRef()); sb.ImportFromWkt(db.GetProjectionRef())
            ok = ok and bool(sa.IsSame(sb))
        da = db = None
        if not ok:
            raise QgsProcessingException("Analytical spectral and observation-count rasters are not pixel aligned.")

    def _build_overviews(self, path, method="AVERAGE"):
        try:
            ds = gdal.Open(path, gdal.GA_Update)
            if ds:
                ds.BuildOverviews(method, OVERVIEWS); ds = None
        except Exception as e:
            self._flag("OVERVIEW_BUILD_FAILED", "REVIEW", f"{os.path.basename(path)}: {e}", "RASTER")

    # -------------------------- indices / evidence / typology --------------------------
    def _index_formula(self, name, b, L):
        eps = 1e-10
        if name == "NDVI":
            num, den = b["nir"] - b["red"], b["nir"] + b["red"]
        elif name == "NDBI":
            num, den = b["swir1"] - b["nir"], b["swir1"] + b["nir"]
        elif name == "MNDWI":
            num, den = b["green"] - b["swir1"], b["green"] + b["swir1"]
        elif name == "SAVI":
            num, den = (1.0 + L) * (b["nir"] - b["red"]), b["nir"] + b["red"] + L
        elif name == "NDMI":
            num, den = b["nir"] - b["swir1"], b["nir"] + b["swir1"]
        elif name == "BSI":
            num = (b["swir1"] + b["red"]) - (b["nir"] + b["blue"])
            den = (b["swir1"] + b["red"]) + (b["nir"] + b["blue"])
        else:
            raise ValueError(name)
        bad = (~np.isfinite(den)) | (np.abs(den) <= eps)
        out = np.full(den.shape, NODATA_FLOAT, dtype=np.float32)
        good = ~bad
        out[good] = (num[good] / den[good]).astype(np.float32)
        return out, bad

    def _write_indices(self, spectral_path, obs_path, out_dir, year, L, metadata, overwrite, feedback):
        src = gdal.Open(spectral_path, gdal.GA_ReadOnly); obsds = gdal.Open(obs_path, gdal.GA_ReadOnly)
        if src is None or obsds is None:
            raise QgsProcessingException("Analytical rasters cannot be opened for index calculation.")
        driver = gdal.GetDriverByName("GTiff")
        outs = {}; paths = {}; diagnostics = {}
        for n, name in enumerate(INDEX_ORDER, 1):
            path = os.path.join(out_dir, f"{n:02d}_{name.lower()}_{year}.tif")
            if os.path.exists(path) and not overwrite:
                paths[name] = path; continue
            tmp = path + ".partial.tif"
            if os.path.exists(tmp): os.remove(tmp)
            ds = driver.Create(tmp, src.RasterXSize, src.RasterYSize, 1, gdal.GDT_Float32, options=GTIFF_OPTIONS)
            ds.SetGeoTransform(src.GetGeoTransform()); ds.SetProjection(src.GetProjectionRef())
            band = ds.GetRasterBand(1); band.SetNoDataValue(NODATA_FLOAT); band.SetDescription(name)
            tags = {
                "TOOL_NAME": TOOL_NAME, "TOOL_VERSION": TOOL_VERSION, "INDEX_NAME": name,
                "YEAR": str(year), "SOURCE_RUN_ID": str(metadata.get("run_id", "")),
                "SOURCE_CONFIG_HASH": str(metadata.get("config_hash", "")),
                "SOURCE_SPECTRAL": os.path.basename(spectral_path), "OBSERVATION_SUPPORT": "TRUE_OBSERVATION_COUNT",
                "SAVI_L": str(L), "SCIENTIFIC_CAUTION": "SPECTRAL_PROXY_NOT_GROUND_TRUTH"
            }
            ds.SetMetadata(tags); outs[name] = ds; paths[name] = path
            diagnostics[name] = {"valid": 0, "denbad": 0, "outside": 0, "min": None, "max": None}
        bx, by = src.GetRasterBand(1).GetBlockSize(); bx, by = max(64, bx), max(64, by)
        total_blocks = math.ceil(src.RasterYSize / by) * math.ceil(src.RasterXSize / bx)
        block_i = 0
        nodata = [src.GetRasterBand(i).GetNoDataValue() for i in range(1, 7)]
        for y in range(0, src.RasterYSize, by):
            h = min(by, src.RasterYSize - y)
            for x in range(0, src.RasterXSize, bx):
                self._cancel(feedback)
                w = min(bx, src.RasterXSize - x)
                bands = {}
                common = np.ones((h, w), dtype=bool)
                for i, name in enumerate(COMMON_BANDS, 1):
                    a = src.GetRasterBand(i).ReadAsArray(x, y, w, h).astype(np.float32, copy=False)
                    bands[name] = a
                    common &= np.isfinite(a) & (a != nodata[i - 1])
                obs = obsds.GetRasterBand(1).ReadAsArray(x, y, w, h)
                common &= (obs > 0)
                for name, outds in outs.items():
                    arr, bad = self._index_formula(name, bands, L)
                    arr[~common] = NODATA_FLOAT
                    valid = common & (~bad) & np.isfinite(arr) & (arr != NODATA_FLOAT)
                    arr[common & bad] = NODATA_FLOAT
                    d = diagnostics[name]
                    d["valid"] += int(np.count_nonzero(valid)); d["denbad"] += int(np.count_nonzero(common & bad))
                    if np.any(valid):
                        vals = arr[valid]
                        d["outside"] += int(np.count_nonzero((vals < -1.000001) | (vals > 1.000001)))
                        mn, mx = float(np.min(vals)), float(np.max(vals))
                        d["min"] = mn if d["min"] is None else min(d["min"], mn)
                        d["max"] = mx if d["max"] is None else max(d["max"], mx)
                    outds.GetRasterBand(1).WriteArray(arr, x, y)
                block_i += 1
                if feedback:
                    feedback.setProgress(25 + 20 * block_i / max(1, total_blocks))
        # WINDOWS HANDLE HOTFIX RC3.1:
        # FlushCache() is not enough when Python still owns Dataset/RasterBand
        # references. Clear every live reference before atomic rename.
        outds = None
        band = None
        src = None
        obsds = None
        created_names = list(outs.keys())
        for name in created_names:
            ds = outs.pop(name, None)
            if ds is not None:
                rb = ds.GetRasterBand(1)
                if rb is not None:
                    rb.FlushCache()
                rb = None
                ds.FlushCache()
                ds = None
        outs.clear()
        gc.collect()
        for name in created_names:
            tmp = paths[name] + ".partial.tif"
            atomic_replace_retry(tmp, paths[name])
            self._build_overviews(paths[name], "AVERAGE")
            d = diagnostics[name]
            if d["outside"] > 0:
                self._flag("INDEX_RANGE_WARNING", "REVIEW",
                           f"{name}: {d['outside']} valid pixels outside nominal [-1,1]; values retained, not clipped.", "INDICES")
        return paths, diagnostics

    def _write_evidence(self, obs_path, out_path, thresholds, overwrite):
        if os.path.exists(out_path) and not overwrite:
            return out_path
        src = gdal.Open(obs_path, gdal.GA_ReadOnly); drv = gdal.GetDriverByName("GTiff")
        tmp = out_path + ".partial.tif"; os.makedirs(os.path.dirname(out_path), exist_ok=True)
        if os.path.exists(tmp): os.remove(tmp)
        out = drv.Create(tmp, src.RasterXSize, src.RasterYSize, 1, gdal.GDT_Byte, options=GTIFF_OPTIONS)
        out.SetGeoTransform(src.GetGeoTransform()); out.SetProjection(src.GetProjectionRef())
        b = out.GetRasterBand(1); b.SetNoDataValue(0); b.SetDescription("temporal_evidence_class")
        b.SetCategoryNames(["NoData", "INSUFFICIENT", "LOW", "MODERATE", "HIGH"])
        b.SetMetadata({"CLASS_1": f"obs=1..{thresholds[0]}",
                       "CLASS_2": f"obs={thresholds[0]+1}..{thresholds[1]-1}",
                       "CLASS_3": f"obs={thresholds[1]}..{thresholds[2]-1}",
                       "CLASS_4": f"obs>={thresholds[2]}", "THRESHOLDS_CONFIGURABLE": "YES"})
        bx, by = src.GetRasterBand(1).GetBlockSize(); bx, by = max(64, bx), max(64, by)
        for y in range(0, src.RasterYSize, by):
            h = min(by, src.RasterYSize-y)
            for x in range(0, src.RasterXSize, bx):
                w = min(bx, src.RasterXSize-x); a = src.GetRasterBand(1).ReadAsArray(x,y,w,h)
                c = np.zeros(a.shape, dtype=np.uint8); valid = a > 0
                c[valid & (a <= thresholds[0])] = 1
                c[valid & (a > thresholds[0]) & (a < thresholds[1])] = 2
                c[valid & (a >= thresholds[1]) & (a < thresholds[2])] = 3
                c[valid & (a >= thresholds[2])] = 4
                b.WriteArray(c,x,y)
        b.FlushCache(); b = None
        out.FlushCache(); out = None; src = None
        gc.collect(); atomic_replace_retry(tmp,out_path); self._build_overviews(out_path,"NEAREST")
        return out_path

    def _write_typology(self, indices, evidence_path, out_path, th, overwrite):
        if os.path.exists(out_path) and not overwrite:
            return out_path
        names = ["NDVI","NDBI","MNDWI","BSI"]
        dss = {n:gdal.Open(indices[n],gdal.GA_ReadOnly) for n in names}; ev = gdal.Open(evidence_path,gdal.GA_ReadOnly)
        ref = dss["NDVI"]; drv=gdal.GetDriverByName("GTiff"); tmp=out_path+".partial.tif"
        if os.path.exists(tmp): os.remove(tmp)
        out=drv.Create(tmp,ref.RasterXSize,ref.RasterYSize,1,gdal.GDT_Byte,options=GTIFF_OPTIONS)
        out.SetGeoTransform(ref.GetGeoTransform()); out.SetProjection(ref.GetProjectionRef())
        ob=out.GetRasterBand(1); ob.SetNoDataValue(0); ob.SetDescription("urban_spectral_typology")
        ob.SetCategoryNames(["NoData","VEGETATED_DOMINANT","BUILT_UP_SPECTRAL_DOMINANT","MIXED_URBAN_VEGETATION",
                             "WATER_WET_SURFACE","BARE_DRY_SPECTRAL_TENDENCY","UNCERTAIN_MIXED","INSUFFICIENT_EVIDENCE"])
        ob.SetMetadata({k.upper():str(v) for k,v in th.items()})
        bx,by=ref.GetRasterBand(1).GetBlockSize(); bx,by=max(64,bx),max(64,by)
        counts=Counter()
        for y in range(0,ref.RasterYSize,by):
            h=min(by,ref.RasterYSize-y)
            for x in range(0,ref.RasterXSize,bx):
                w=min(bx,ref.RasterXSize-x)
                a={n:dss[n].GetRasterBand(1).ReadAsArray(x,y,w,h).astype(np.float32,copy=False) for n in names}
                e=ev.GetRasterBand(1).ReadAsArray(x,y,w,h)
                valid=np.ones((h,w),bool)
                for n in names: valid &= np.isfinite(a[n]) & (a[n]!=NODATA_FLOAT)
                c=np.zeros((h,w),dtype=np.uint8)
                c[valid & (e==1)] = 7
                active=valid & (e>=2)
                water=active & (a["MNDWI"]>=th["mndwi_water"]); c[water]=4
                veg=active & (~water) & (a["NDVI"]>=th["ndvi_vegetated"]) & (a["NDBI"]<th["ndbi_built"]); c[veg]=1
                built=active & (~water) & (~veg) & (a["NDBI"]>=th["ndbi_built"]) & (a["NDVI"]<=th["built_ndvi_max"]); c[built]=2
                bare=active & (~water) & (~veg) & (~built) & (a["BSI"]>=th["bsi_bare"]) & (a["NDVI"]<th["ndvi_vegetated"]); c[bare]=5
                mixed=active & (~water) & (~veg) & (~built) & (~bare); c[mixed]=3
                uncertain=(~valid) & (e>0); c[uncertain]=6
                ob.WriteArray(c,x,y)
                u,n=np.unique(c,return_counts=True)
                for k,v in zip(u,n): counts[int(k)] += int(v)
        ob.FlushCache(); ob=None
        out.FlushCache(); out=None; ev=None; ref=None
        for key in list(dss.keys()): dss[key]=None
        dss.clear(); gc.collect()
        atomic_replace_retry(tmp,out_path); self._build_overviews(out_path,"NEAREST")
        return out_path, counts

    def _write_hotspot(self, indices, evidence_path, out_path, th, overwrite):
        if os.path.exists(out_path) and not overwrite: return out_path
        names=["NDVI","NDBI","MNDWI"]; dss={n:gdal.Open(indices[n]) for n in names}; ev=gdal.Open(evidence_path)
        ref=dss["NDVI"]; tmp=out_path+".partial.tif"; drv=gdal.GetDriverByName("GTiff")
        if os.path.exists(tmp): os.remove(tmp)
        out=drv.Create(tmp,ref.RasterXSize,ref.RasterYSize,1,gdal.GDT_Byte,options=GTIFF_OPTIONS)
        out.SetGeoTransform(ref.GetGeoTransform()); out.SetProjection(ref.GetProjectionRef())
        b=out.GetRasterBand(1); b.SetNoDataValue(0); b.SetDescription("descriptive_hotspot")
        b.SetCategoryNames(["NoData","HIGH_NDBI_LOW_NDVI","LOW_VEGETATION","HIGH_WETNESS_WATER","MIXED_TRANSITION","EVIDENCE_POOR"])
        bx,by=ref.GetRasterBand(1).GetBlockSize(); bx,by=max(64,bx),max(64,by)
        for y in range(0,ref.RasterYSize,by):
            h=min(by,ref.RasterYSize-y)
            for x in range(0,ref.RasterXSize,bx):
                w=min(bx,ref.RasterXSize-x); a={n:dss[n].GetRasterBand(1).ReadAsArray(x,y,w,h) for n in names}; e=ev.GetRasterBand(1).ReadAsArray(x,y,w,h)
                valid=(e>0)
                for n in names: valid &= np.isfinite(a[n]) & (a[n]!=NODATA_FLOAT)
                c=np.zeros((h,w),np.uint8); c[valid & (e==1)] = 5
                active=valid & (e>=2)
                c[active & (a["MNDWI"]>=th["mndwi_water"])] = 3
                c[active & (c==0) & (a["NDBI"]>=th["ndbi_built"]) & (a["NDVI"]<=th["built_ndvi_max"])] = 1
                c[active & (c==0) & (a["NDVI"]<0.30)] = 2
                c[active & (c==0)] = 4
                b.WriteArray(c,x,y)
        b.FlushCache(); b=None
        out.FlushCache(); out=None; ev=None; ref=None
        for key in list(dss.keys()): dss[key]=None
        dss.clear(); gc.collect()
        atomic_replace_retry(tmp,out_path); self._build_overviews(out_path,"NEAREST"); return out_path

    # -------------------------- raster statistics --------------------------
    def _numeric_stats(self, path, nodata=NODATA_FLOAT, sample_cap=500000, histogram_bins=50):
        ds=gdal.Open(path,gdal.GA_ReadOnly); b=ds.GetRasterBand(1); bx,by=b.GetBlockSize(); bx,by=max(64,bx),max(64,by)
        count=0; sm=0.0; ss=0.0; mn=None; mx=None; samples=[]
        total=ds.RasterXSize*ds.RasterYSize; stride=max(1,int(math.sqrt(max(1,total/sample_cap))))
        for y in range(0,ds.RasterYSize,by):
            h=min(by,ds.RasterYSize-y)
            for x in range(0,ds.RasterXSize,bx):
                w=min(bx,ds.RasterXSize-x); a=b.ReadAsArray(x,y,w,h)
                valid=np.isfinite(a) & (a!=nodata); v=a[valid].astype(np.float64,copy=False)
                if v.size:
                    count += int(v.size); sm += float(v.sum()); ss += float(np.dot(v,v)); vmn=float(v.min()); vmx=float(v.max())
                    mn=vmn if mn is None else min(mn,vmn); mx=vmx if mx is None else max(mx,vmx)
                    if len(samples)<sample_cap:
                        samp=a[::stride,::stride]; sv=samp[np.isfinite(samp)&(samp!=nodata)]
                        room=sample_cap-len(samples); samples.extend(sv[:room].astype(float).tolist())
        ds=None
        mean=sm/count if count else None; var=max(0.0,ss/count-mean*mean) if count else None
        arr=np.asarray(samples,dtype=float) if samples else np.asarray([],dtype=float)
        qs=np.percentile(arr,[10,25,50,75,90]).tolist() if arr.size else [None]*5
        hist=[]
        if arr.size:
            hc,edges=np.histogram(arr,bins=histogram_bins)
            hist=[{"x0":float(edges[i]),"x1":float(edges[i+1]),"count":int(hc[i])} for i in range(len(hc))]
        return {"count":count,"mean":mean,"median":qs[2],"std":math.sqrt(var) if var is not None else None,
                "min":mn,"max":mx,"p10":qs[0],"p25":qs[1],"p50":qs[2],"p75":qs[3],"p90":qs[4],
                "sample_n":int(arr.size),"histogram":hist}

    def _observation_stats(self, path, sample_cap=800000):
        ds=gdal.Open(path); b=ds.GetRasterBand(1); bx,by=b.GetBlockSize(); bx,by=max(64,bx),max(64,by)
        count=0; sm=0.0; ss=0.0; mn=None; mx=None; bins=Counter(); samples=[]
        total=ds.RasterXSize*ds.RasterYSize; stride=max(1,int(math.sqrt(max(1,total/sample_cap))))
        for y in range(0,ds.RasterYSize,by):
            h=min(by,ds.RasterYSize-y)
            for x in range(0,ds.RasterXSize,bx):
                w=min(bx,ds.RasterXSize-x); a=b.ReadAsArray(x,y,w,h); valid=a>0; v=a[valid].astype(np.float64,copy=False)
                if v.size:
                    count+=int(v.size); sm+=float(v.sum()); ss+=float(np.dot(v,v)); vmn=int(v.min()); vmx=int(v.max()); mn=vmn if mn is None else min(mn,vmn); mx=vmx if mx is None else max(mx,vmx)
                    bins["le2"]+=int(np.count_nonzero(v<=2)); bins["3_4"]+=int(np.count_nonzero((v>=3)&(v<=4))); bins["5_9"]+=int(np.count_nonzero((v>=5)&(v<=9))); bins["ge10"]+=int(np.count_nonzero(v>=10))
                    if len(samples)<sample_cap:
                        sv=a[::stride,::stride]; sv=sv[sv>0]; room=sample_cap-len(samples); samples.extend(sv[:room].astype(float).tolist())
        ds=None; mean=sm/count if count else None; var=max(0.0,ss/count-mean*mean) if count else None; arr=np.asarray(samples)
        qs=np.percentile(arr,[10,25,50,75,90]).tolist() if arr.size else [None]*5
        return {"count":count,"min":mn,"max":mx,"mean":mean,"median":qs[2],"std":math.sqrt(var) if var is not None else None,
                "p10":qs[0],"p25":qs[1],"p50":qs[2],"p75":qs[3],"p90":qs[4],
                "pct_le2":pct(bins["le2"],count),"pct_3_4":pct(bins["3_4"],count),"pct_5_9":pct(bins["5_9"],count),"pct_ge10":pct(bins["ge10"],count),"sample_n":int(arr.size)}

    def _paired_sample(self, x_path, y_path, cap=50000):
        dx=gdal.Open(x_path); dy=gdal.Open(y_path); bx,by=dx.GetRasterBand(1).GetBlockSize(); bx,by=max(64,bx),max(64,by)
        total=dx.RasterXSize*dx.RasterYSize; stride=max(1,int(math.sqrt(max(1,total/cap)))); xs=[]; ys=[]
        for y in range(0,dx.RasterYSize,by):
            h=min(by,dx.RasterYSize-y)
            for x in range(0,dx.RasterXSize,bx):
                w=min(bx,dx.RasterXSize-x); a=dx.GetRasterBand(1).ReadAsArray(x,y,w,h)[::stride,::stride]; b=dy.GetRasterBand(1).ReadAsArray(x,y,w,h)[::stride,::stride]
                v=np.isfinite(a)&np.isfinite(b)&(a!=NODATA_FLOAT)&(b!=NODATA_FLOAT); av=a[v]; bv=b[v]; room=cap-len(xs)
                if room>0: xs.extend(av[:room].astype(float).tolist()); ys.extend(bv[:room].astype(float).tolist())
                if len(xs)>=cap: break
            if len(xs)>=cap: break
        dx=dy=None; return np.asarray(xs),np.asarray(ys)

    # -------------------------- temporal / grid source QA --------------------------
    def _temporal_qa(self, package):
        scenes=package["scene_catalog"]; gsm=package["grid_scene"]; gm=package["grid_metadata"]
        sensor_counts=Counter(r.get("sensor_code","") for r in scenes)
        cloud_pass=[r for r in scenes if ffloat(r.get("cloud"),999)<=ffloat(package["cfg"].get("cloud_max"),80)]
        scene_by_uid={r.get("uid"):r for r in scenes}; included_uids=set()
        for r in gsm:
            if str(r.get("included","")).lower() in ("true","1","yes"): included_uids.add(r.get("scene_uid"))
        inc_scenes=[scene_by_uid[u] for u in included_uids if u in scene_by_uid]
        month_unique=Counter(fint(r.get("month"),0) for r in inc_scenes)
        sensor_included=Counter(r.get("sensor_code","") for r in inc_scenes)
        per_grid=[]
        for r in gm:
            monthly={}
            try: monthly=json.loads(r.get("monthly_json") or "{}")
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1215); fallback retained")
            represented=sum(1 for v in monthly.values() if fint(v,0)>0)
            gaps=[m for m in [f"{i:02d}" for i in range(1,13)] if fint(monthly.get(m),0)<=0]
            per_grid.append({
                "grid_id":r.get("grid_id"),"aoi_inter_pct":ffloat(r.get("aoi_inter_pct"),0),
                "scene_discovered":fint(r.get("scene_discovered"),0),"scene_cloud_pass":fint(r.get("scene_cloud_pass"),0),
                "scene_included":fint(r.get("scene_included"),0),"first_date":r.get("first_date"),"last_date":r.get("last_date"),
                "months_represented":represented,"missing_months":";".join(gaps),"valid_pct":ffloat(r.get("valid_pct"),0),
                "obs_mean":ffloat(r.get("obs_mean"),0),"obs_median":ffloat(r.get("obs_median"),0),"obs_max":ffloat(r.get("obs_max"),0),
                "obs_le2_pct":ffloat(r.get("obs_le2_pct"),0),"obs_ge5_pct":ffloat(r.get("obs_ge5_pct"),0),"obs_ge10_pct":ffloat(r.get("obs_ge10_pct"),0),
                "status":r.get("status"),"technical_qc":r.get("technical_qc"),"data_qc":r.get("data_qc")
            })
        weights=np.array([max(0.0,r["aoi_inter_pct"]) for r in per_grid],dtype=float)
        obs=np.array([r["obs_mean"] for r in per_grid],dtype=float); valid=np.array([r["valid_pct"] for r in per_grid],dtype=float)
        weighted_obs=float(np.average(obs,weights=weights)) if weights.sum()>0 else float(np.mean(obs))
        weighted_valid=float(np.average(valid,weights=weights)) if weights.sum()>0 else float(np.mean(valid))
        return {
            "unique_scene_count":len(scenes),"sensor_catalog_counts":dict(sensor_counts),"global_cloud_pass_count":len(cloud_pass),
            "unique_included_scene_count":len(inc_scenes),"included_sensor_counts":dict(sensor_included),
            "included_unique_month_counts":{str(k):v for k,v in sorted(month_unique.items())},
            "grid_rows":per_grid,"weighted_obs_mean":weighted_obs,"weighted_valid_pct":weighted_valid
        }

    def _source_grid_layer(self, source_gpkg, target_gpkg, analysis_srs, grid_rows):
        md={r["grid_id"]:r for r in grid_rows}; src=ogr.Open(str(source_gpkg),0); ly=src.GetLayerByName("grid_index"); src_srs=ly.GetSpatialRef()
        records=[]
        for ft in ly:
            gid=str(ft.GetField("grid_id") or "")
            if gid not in md: continue
            g=ft.GetGeometryRef(); ga=self._transform_geom(g,src_srs,analysis_srs); r=md[gid].copy(); r["_geometry"]=ga; records.append(r)
        src=None
        defs=[("grid_id",ogr.OFTString,32),("aoi_pct",ogr.OFTReal,0),("scene_used",ogr.OFTInteger,0),("months",ogr.OFTInteger,0),("valid_pct",ogr.OFTReal,0),("obs_mean",ogr.OFTReal,0),("obs_med",ogr.OFTReal,0),("obs_max",ogr.OFTReal,0),("obs_ge10",ogr.OFTReal,0),("status",ogr.OFTString,24),("tech_qc",ogr.OFTString,24),("data_qc",ogr.OFTString,24)]
        rows=[]
        for r in records:
            rows.append({"grid_id":r["grid_id"],"aoi_pct":r["aoi_inter_pct"],"scene_used":r["scene_included"],"months":r["months_represented"],"valid_pct":r["valid_pct"],"obs_mean":r["obs_mean"],"obs_med":r["obs_median"],"obs_max":r["obs_max"],"obs_ge10":r["obs_ge10_pct"],"status":r["status"],"tech_qc":r["technical_qc"],"data_qc":r["data_qc"],"_geometry":r["_geometry"]})
        self._append_layer_from_ogr(target_gpkg,"source_grid_qa",rows,analysis_srs,ogr.wkbPolygon,defs)

    # -------------------------- analytical grid / zonal --------------------------
    def _parse_numbers(self, text, integer=False):
        vals=[]
        for p in re.split(r"[,;\s]+",str(text or "").strip()):
            if not p: continue
            v=int(float(p)) if integer else float(p)
            if v>0: vals.append(v)
        return tuple(sorted(set(vals)))

    def _window_for_bounds(self, gt, width, height, xmin,ymin,xmax,ymax):
        px=gt[1]; py=abs(gt[5]); x0=max(0,int(math.ceil((xmin-gt[0])/px-0.5))); x1=min(width,int(math.floor((xmax-gt[0])/px-0.5))+1)
        y0=max(0,int(math.ceil((gt[3]-ymax)/py-0.5))); y1=min(height,int(math.floor((gt[3]-ymin)/py-0.5))+1)
        return x0,y0,max(0,x1-x0),max(0,y1-y0)

    def _stats_array(self,a,nodata=NODATA_FLOAT,mask=None):
        v=np.isfinite(a)&(a!=nodata)
        if mask is not None: v &= mask
        x=a[v].astype(np.float64,copy=False)
        if not x.size: return {"n":0,"mean":None,"median":None,"std":None,"p10":None,"p90":None}
        q=np.percentile(x,[10,50,90])
        return {"n":int(x.size),"mean":float(x.mean()),"median":float(q[1]),"std":float(x.std()),"p10":float(q[0]),"p90":float(q[2])}

    def _create_analysis_grids(self, target_gpkg, aoi_geom_analysis, analysis_srs, spectral_path, obs_path, indices, sizes, primary_size):
        ref=gdal.Open(spectral_path); gt=ref.GetGeoTransform(); width,height=ref.RasterXSize,ref.RasterYSize; x_min=gt[0]; y_max=gt[3]; x_max=x_min+width*gt[1]; y_min=y_max+height*gt[5]
        datasets={n:gdal.Open(p) for n,p in indices.items()}; obs=gdal.Open(obs_path)
        all_primary=[]; summary=[]
        for size in sizes:
            layer="analysis_grid" if size==primary_size else f"analysis_grid_{int(size)}m"
            rows=[]; rownum=0; y=y_max
            while y>y_min-1e-9:
                x=x_min; col=0
                while x<x_max-1e-9:
                    xmin=x; xmax=min(x+size,x_max); ymax=y; ymin=max(y-size,y_min)
                    ring=ogr.Geometry(ogr.wkbLinearRing); ring.AddPoint(xmin,ymin); ring.AddPoint(xmax,ymin); ring.AddPoint(xmax,ymax); ring.AddPoint(xmin,ymax); ring.AddPoint(xmin,ymin)
                    poly=ogr.Geometry(ogr.wkbPolygon); poly.AddGeometry(ring); inter=poly.Intersection(aoi_geom_analysis)
                    if inter is not None and not inter.IsEmpty() and inter.GetArea()>0:
                        xoff,yoff,w,h=self._window_for_bounds(gt,width,height,xmin,ymin,xmax,ymax)
                        if w>0 and h>0:
                            # Rasterize the AOI-clipped grid geometry using the same
                            # pixel-centre rule used for zonal statistics. Coverage is
                            # valid raster support / expected rasterized support, not
                            # pixel area divided by vector polygon area (which can exceed 100%).
                            mem=gdal.GetDriverByName("MEM").Create("",w,h,1,gdal.GDT_Byte)
                            mem.SetGeoTransform((gt[0]+xoff*gt[1],gt[1],0,gt[3]+yoff*gt[5],0,gt[5])); mem.SetProjection(ref.GetProjection())
                            mds=ogr.GetDriverByName("Memory").CreateDataSource("")
                            mly=mds.CreateLayer("g",srs=analysis_srs,geom_type=inter.GetGeometryType())
                            mf=ogr.Feature(mly.GetLayerDefn()); mf.SetGeometry(inter.Clone()); mly.CreateFeature(mf); mf=None
                            gdal.RasterizeLayer(mem,[1],mly,burn_values=[1],options=["ALL_TOUCHED=FALSE"])
                            mask=mem.GetRasterBand(1).ReadAsArray().astype(bool); expected_n=int(np.count_nonzero(mask))
                            mds=None; mem=None
                            oa=obs.GetRasterBand(1).ReadAsArray(xoff,yoff,w,h); validobs=(oa>0)&mask; valid_n=int(np.count_nonzero(validobs)); obsvals=oa[validobs]
                            rec={"grid_id":f"G{int(size)}_{rownum:04d}_{col:04d}","grid_m":int(size),"area_m2":float(inter.GetArea()),"valid_n":valid_n,"valid_area":valid_n*abs(gt[1]*gt[5]),"coverage":pct(valid_n,expected_n) if expected_n else None,"obs_mean":float(obsvals.mean()) if obsvals.size else None,"obs_med":float(np.median(obsvals)) if obsvals.size else None,"_geometry":inter}
                            for n,ds in datasets.items():
                                a=ds.GetRasterBand(1).ReadAsArray(xoff,yoff,w,h); st=self._stats_array(a,mask=validobs)
                                rec[n.lower()+"_mean"]=st["mean"]; rec[n.lower()+"_med"]=st["median"]; rec[n.lower()+"_std"]=st["std"]
                            rows.append(rec)
                    x += size; col += 1
                y -= size; rownum += 1
            defs=[("grid_id",ogr.OFTString,40),("grid_m",ogr.OFTInteger,0),("area_m2",ogr.OFTReal,0),("valid_n",ogr.OFTInteger64,0),("valid_area",ogr.OFTReal,0),("coverage",ogr.OFTReal,0),("obs_mean",ogr.OFTReal,0),("obs_med",ogr.OFTReal,0)]
            for n in INDEX_ORDER: defs += [(n.lower()+"_mean",ogr.OFTReal,0),(n.lower()+"_med",ogr.OFTReal,0),(n.lower()+"_std",ogr.OFTReal,0)]
            self._append_layer_from_ogr(target_gpkg,layer,rows,analysis_srs,ogr.wkbMultiPolygon,defs)
            summary.append({"grid_size_m":size,"cell_count":len(rows),"layer":layer})
            if size==primary_size: all_primary=rows
        ref=None; obs=None
        for ds in datasets.values(): ds=None
        return all_primary,summary

    def _save_qgis_layer_to_gpkg(self, layer, out_gpkg, layer_name, analysis_crs):
        if layer is None or not layer.isValid(): return None
        temp=os.path.join(os.path.dirname(out_gpkg),f"_{layer_name}_analysis.gpkg")
        if os.path.exists(temp):
            try: os.remove(temp)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1324); fallback retained")
        opts=QgsVectorFileWriter.SaveVectorOptions(); opts.driverName="GPKG"; opts.layerName=layer_name; opts.fileEncoding="UTF-8"
        opts.actionOnExistingFile=QgsVectorFileWriter.CreateOrOverwriteFile
        ct=QgsCoordinateTransform(layer.crs(),analysis_crs,QgsProject.instance().transformContext()) if layer.crs()!=analysis_crs else None
        if ct is not None: opts.ct=ct
        res=QgsVectorFileWriter.writeAsVectorFormatV3(layer,temp,QgsProject.instance().transformContext(),opts)
        if res[0] != QgsVectorFileWriter.NoError:
            raise QgsProcessingException(f"Failed to export zone/core layer: {res}")
        return temp

    def _zonal_polygons(self, zone_gpkg, zone_layer, target_gpkg, analysis_srs, spectral_path, obs_path, indices, id_field, name_field):
        src=ogr.Open(zone_gpkg,0); ly=src.GetLayerByName(zone_layer); ref=gdal.Open(spectral_path); gt=ref.GetGeoTransform(); width,height=ref.RasterXSize,ref.RasterYSize
        obs=gdal.Open(obs_path); datasets={n:gdal.Open(p) for n,p in indices.items()}; rows=[]
        for i,ft in enumerate(ly):
            g=ft.GetGeometryRef();
            if g is None or g.IsEmpty(): continue
            env=g.GetEnvelope(); xmin,xmax,ymin,ymax=env[0],env[1],env[2],env[3]; xoff,yoff,w,h=self._window_for_bounds(gt,width,height,xmin,ymin,xmax,ymax)
            if w<=0 or h<=0: continue
            mem=gdal.GetDriverByName("MEM").Create("",w,h,1,gdal.GDT_Byte); mgt=(gt[0]+xoff*gt[1],gt[1],0,gt[3]+yoff*gt[5],0,gt[5]); mem.SetGeoTransform(mgt); mem.SetProjection(ref.GetProjection())
            mdrv=ogr.GetDriverByName("Memory"); mds=mdrv.CreateDataSource(""); mly=mds.CreateLayer("z",srs=analysis_srs,geom_type=g.GetGeometryType()); mf=ogr.Feature(mly.GetLayerDefn()); mf.SetGeometry(g.Clone()); mly.CreateFeature(mf); mf=None
            gdal.RasterizeLayer(mem,[1],mly,burn_values=[1],options=["ALL_TOUCHED=FALSE"]); mask=mem.GetRasterBand(1).ReadAsArray().astype(bool); mds=None; mem=None
            oa=obs.GetRasterBand(1).ReadAsArray(xoff,yoff,w,h); validobs=(oa>0)&mask; ov=oa[validobs]
            zid=str(ft.GetField(id_field)) if id_field and ft.GetFieldIndex(id_field)>=0 else str(ft.GetFID())
            zname=str(ft.GetField(name_field)) if name_field and ft.GetFieldIndex(name_field)>=0 else zid
            expected_n=int(np.count_nonzero(mask)); valid_n=int(np.count_nonzero(validobs))
            rec={"zone_id":zid,"zone_name":zname,"area_m2":float(g.GetArea()),"valid_n":valid_n,"coverage":pct(valid_n,expected_n) if expected_n else None,"obs_mean":float(ov.mean()) if ov.size else None,"obs_med":float(np.median(ov)) if ov.size else None,"_geometry":g.Clone()}
            for n,ds in datasets.items():
                a=ds.GetRasterBand(1).ReadAsArray(xoff,yoff,w,h); s=self._stats_array(a,mask=validobs); rec[n.lower()+"_mean"]=s["mean"]; rec[n.lower()+"_med"]=s["median"]; rec[n.lower()+"_std"]=s["std"]
            rows.append(rec)
        src=None; ref=None; obs=None
        for ds in datasets.values(): ds=None
        defs=[("zone_id",ogr.OFTString,80),("zone_name",ogr.OFTString,160),("area_m2",ogr.OFTReal,0),("valid_n",ogr.OFTInteger64,0),("coverage",ogr.OFTReal,0),("obs_mean",ogr.OFTReal,0),("obs_med",ogr.OFTReal,0)]
        for n in INDEX_ORDER: defs += [(n.lower()+"_mean",ogr.OFTReal,0),(n.lower()+"_med",ogr.OFTReal,0),(n.lower()+"_std",ogr.OFTReal,0)]
        self._append_layer_from_ogr(target_gpkg,"zonal_statistics",rows,analysis_srs,ogr.wkbMultiPolygon,defs)
        return rows

    # -------------------------- urban core and gradient --------------------------
    def _manual_core_point(self, layer, analysis_crs):
        if layer is None or not layer.isValid(): return None
        ct=QgsCoordinateTransform(layer.crs(),analysis_crs,QgsProject.instance().transformContext()) if layer.crs()!=analysis_crs else None
        geoms=[]
        for f in layer.getFeatures():
            g=QgsGeometry(f.geometry())
            if ct: g.transform(ct)
            if not g.isEmpty(): geoms.append(g)
        if not geoms: return None
        u=QgsGeometry.unaryUnion(geoms); c=u.centroid().asPoint(); return float(c.x()),float(c.y()),"MANUAL_URBAN_REFERENCE"

    def _auto_core_point(self, indices, obs_path, th):
        d={n:gdal.Open(indices[n]) for n in ["NDVI","NDBI","BSI","MNDWI"]}; o=gdal.Open(obs_path); ref=d["NDVI"]
        arrays={n:d[n].GetRasterBand(1).ReadAsArray().astype(np.float32) for n in d}; obs=o.GetRasterBand(1).ReadAsArray(); valid=(obs>=5)
        for n in arrays: valid &= np.isfinite(arrays[n]) & (arrays[n]!=NODATA_FLOAT)
        valid &= arrays["MNDWI"] < th["mndwi_water"]
        if np.count_nonzero(valid)<100: valid=(obs>0)
        def scale(a):
            vals=a[valid]; p5,p95=np.percentile(vals,[5,95]); return np.clip((a-p5)/max(1e-6,p95-p5),0,1)
        score=(scale(arrays["NDBI"])+scale(arrays["BSI"])+(1-scale(arrays["NDVI"])))/3.0
        cutoff=np.percentile(score[valid],95); sel=valid&(score>=cutoff); yy,xx=np.where(sel)
        gt=ref.GetGeoTransform(); x=gt[0]+(xx.mean()+0.5)*gt[1]; y=gt[3]+(yy.mean()+0.5)*gt[5]
        for ds in d.values(): ds=None
        o=ref=None
        return float(x),float(y),"AUTO_DERIVED_URBAN_REFERENCE"

    def _gradient(self, target_gpkg, aoi_geom, analysis_srs, core, distances, indices, obs_path):
        x0,y0,mode=core; point=ogr.Geometry(ogr.wkbPoint); point.AddPoint(x0,y0); rings=[]; prev=0.0
        datasets={n:gdal.Open(p) for n,p in indices.items()}; obs=gdal.Open(obs_path); ref=datasets["NDVI"]; gt=ref.GetGeoTransform(); width,height=ref.RasterXSize,ref.RasterYSize
        for dmax in distances:
            outer=point.Buffer(float(dmax),48); inner=point.Buffer(float(prev),48) if prev>0 else None; ring=outer.Difference(inner) if inner else outer; ring=ring.Intersection(aoi_geom)
            if ring is None or ring.IsEmpty():
                self._flag("GRADIENT_RING_EMPTY","REVIEW",f"Ring {prev}-{dmax} m has no AOI intersection.","GRADIENT"); prev=dmax; continue
            env=ring.GetEnvelope(); xoff,yoff,w,h=self._window_for_bounds(gt,width,height,env[0],env[2],env[1],env[3])
            if w<=0 or h<=0: prev=dmax; continue
            mem=gdal.GetDriverByName("MEM").Create("",w,h,1,gdal.GDT_Byte); mem.SetGeoTransform((gt[0]+xoff*gt[1],gt[1],0,gt[3]+yoff*gt[5],0,gt[5])); mem.SetProjection(ref.GetProjection())
            mds=ogr.GetDriverByName("Memory").CreateDataSource(""); mly=mds.CreateLayer("r",srs=analysis_srs,geom_type=ring.GetGeometryType()); f=ogr.Feature(mly.GetLayerDefn()); f.SetGeometry(ring); mly.CreateFeature(f); f=None; gdal.RasterizeLayer(mem,[1],mly,burn_values=[1]); mask=mem.GetRasterBand(1).ReadAsArray().astype(bool); mem=None; mds=None
            oa=obs.GetRasterBand(1).ReadAsArray(xoff,yoff,w,h); vm=(oa>0)&mask; ov=oa[vm]
            rec={"ring_id":f"R_{int(prev)}_{int(dmax)}","from_m":prev,"to_m":dmax,"area_m2":float(ring.GetArea()),"valid_n":int(np.count_nonzero(vm)),"obs_mean":float(ov.mean()) if ov.size else None,"_geometry":ring}
            for n,ds in datasets.items():
                a=ds.GetRasterBand(1).ReadAsArray(xoff,yoff,w,h); s=self._stats_array(a,mask=vm); rec[n.lower()+"_mean"]=s["mean"]; rec[n.lower()+"_med"]=s["median"]
            rings.append(rec); prev=dmax
        defs=[("ring_id",ogr.OFTString,40),("from_m",ogr.OFTReal,0),("to_m",ogr.OFTReal,0),("area_m2",ogr.OFTReal,0),("valid_n",ogr.OFTInteger64,0),("obs_mean",ogr.OFTReal,0)]
        for n in INDEX_ORDER: defs += [(n.lower()+"_mean",ogr.OFTReal,0),(n.lower()+"_med",ogr.OFTReal,0)]
        self._append_layer_from_ogr(target_gpkg,"urban_gradient",rings,analysis_srs,ogr.wkbMultiPolygon,defs)
        core_rec={"core_type":mode,"x":x0,"y":y0,"_geometry":point}
        self._append_layer_from_ogr(target_gpkg,"urban_reference",[core_rec],analysis_srs,ogr.wkbPoint,[('core_type',ogr.OFTString,64),('x',ogr.OFTReal,0),('y',ogr.OFTReal,0)])
        for ds in datasets.values(): ds=None
        obs=ref=None; return rings

    # -------------------------- polygonize categorical rasters --------------------------
    def _polygonize_categorical(self, raster_path, target_gpkg, layer_name, analysis_srs, class_names):
        src=gdal.Open(raster_path); b=src.GetRasterBand(1); drv=ogr.GetDriverByName("GPKG"); ds=ogr.Open(target_gpkg,1)
        self._delete_layer_by_name(ds, layer_name)
        ly=ds.CreateLayer(layer_name,srs=analysis_srs,geom_type=ogr.wkbPolygon); ly.CreateField(ogr.FieldDefn("class_id",ogr.OFTInteger)); fd=ogr.FieldDefn("class_name",ogr.OFTString); fd.SetWidth(80); ly.CreateField(fd)
        gdal.Polygonize(b,b,ly,0,[],callback=None)
        ly.ResetReading()
        for ft in ly:
            cid=ft.GetField("class_id"); ft.SetField("class_name",class_names.get(int(cid),"UNKNOWN")); ly.SetFeature(ft)
        ds=None; src=None

    def _write_qa_layer(self, gpkg):
        defs=[("code",ogr.OFTString,80),("severity",ogr.OFTString,20),("stage",ogr.OFTString,40),("message",ogr.OFTString,512),("utc",ogr.OFTString,40)]
        self._append_layer_from_ogr(gpkg,"qa_flags",self._qa_flags,None,ogr.wkbNone,defs)

    # -------------------------- planning-grade raster-to-vector outputs --------------------------
    @staticmethod
    def _planning_schemes():
        """Transparent analytical classes for vector planning outputs; not land-use ground truth."""
        return {
            "NDVI": {"breaks": [0.0, 0.2, 0.4, 0.6], "labels": [
                "NON_VEGETATED_OR_WATER", "VERY_LOW_VEGETATION", "LOW_VEGETATION", "MODERATE_VEGETATION", "HIGH_VEGETATION"]},
            "NDBI": {"breaks": [-0.2, 0.0, 0.1, 0.2], "labels": [
                "VERY_LOW_BUILT_TENDENCY", "LOW_BUILT_TENDENCY", "MODERATE_BUILT_TENDENCY", "HIGH_BUILT_TENDENCY", "VERY_HIGH_BUILT_TENDENCY"]},
            "MNDWI": {"breaks": [-0.4, -0.2, 0.0, 0.2], "labels": [
                "VERY_LOW_WETNESS", "LOW_WETNESS", "NEUTRAL_WETNESS", "WET_SURFACE_TENDENCY", "STRONG_WATER_WET_SIGNAL"]},
            "SAVI": {"breaks": [0.0, 0.2, 0.4, 0.6], "labels": [
                "NON_VEGETATED", "LOW_VEGETATION", "MODERATE_VEGETATION", "HIGH_VEGETATION", "VERY_HIGH_VEGETATION"]},
            "NDMI": {"breaks": [-0.2, 0.0, 0.1, 0.2], "labels": [
                "VERY_DRY_SIGNAL", "LOW_MOISTURE", "MODERATE_MOISTURE", "HIGH_MOISTURE", "VERY_HIGH_MOISTURE"]},
            "BSI": {"breaks": [-0.2, 0.0, 0.1, 0.2], "labels": [
                "VERY_LOW_BARE_TENDENCY", "LOW_BARE_TENDENCY", "MODERATE_BARE_TENDENCY", "HIGH_BARE_TENDENCY", "VERY_HIGH_BARE_TENDENCY"]},
        }

    @staticmethod
    def _planning_class_rules(breaks):
        b=[float(x) for x in breaks]
        rules=[]
        for i in range(len(b)+1):
            if i==0: rules.append(f"value <= {b[0]:g}")
            elif i==len(b): rules.append(f"value > {b[-1]:g}")
            else: rules.append(f"{b[i-1]:g} < value <= {b[i]:g}")
        return rules

    def _write_planning_class_raster(self, src_path, out_path, index_name, scheme, overwrite=False):
        if os.path.exists(out_path) and not overwrite:
            return out_path
        src=gdal.Open(src_path,gdal.GA_ReadOnly)
        if src is None: raise QgsProcessingException(f"Cannot open raster for vector classification: {src_path}")
        tmp=out_path+".partial.tif"; os.makedirs(os.path.dirname(out_path),exist_ok=True)
        if os.path.exists(tmp): os.remove(tmp)
        out=gdal.GetDriverByName("GTiff").Create(tmp,src.RasterXSize,src.RasterYSize,1,gdal.GDT_Byte,options=GTIFF_OPTIONS)
        out.SetGeoTransform(src.GetGeoTransform()); out.SetProjection(src.GetProjectionRef())
        ob=out.GetRasterBand(1); ob.SetNoDataValue(0); ob.SetDescription(f"{index_name.lower()}_planning_class")
        labels=list(scheme["labels"]); ob.SetCategoryNames(["NoData"]+labels)
        rules=self._planning_class_rules(scheme["breaks"])
        ob.SetMetadata({f"CLASS_{i+1}":f"{labels[i]} | {rules[i]}" for i in range(len(labels))})
        ib=src.GetRasterBand(1); nodata=ib.GetNoDataValue(); bx,by=ib.GetBlockSize(); bx,by=max(64,bx),max(64,by)
        bins=np.asarray(scheme["breaks"],dtype=np.float32)
        for y in range(0,src.RasterYSize,by):
            h=min(by,src.RasterYSize-y)
            for x in range(0,src.RasterXSize,bx):
                w=min(bx,src.RasterXSize-x); a=ib.ReadAsArray(x,y,w,h).astype(np.float32,copy=False)
                valid=np.isfinite(a)
                if nodata is not None: valid &= (a != nodata)
                c=np.zeros(a.shape,dtype=np.uint8)
                if np.any(valid): c[valid]=np.digitize(a[valid],bins,right=True).astype(np.uint8)+1
                ob.WriteArray(c,x,y)
        ob.FlushCache(); ob=None; ib=None; out.FlushCache(); out=None; src=None; gc.collect()
        atomic_replace_retry(tmp,out_path); self._build_overviews(out_path,"NEAREST")
        return out_path

    def _polygonize_enriched(self, raster_path, target_gpkg, layer_name, analysis_srs, class_names,
                             class_rules=None, index_code="", year=None, sensor="", min_area_m2=0.0):
        src=gdal.Open(raster_path,gdal.GA_ReadOnly); b=src.GetRasterBand(1); drv=ogr.GetDriverByName("GPKG")
        ds=ogr.Open(target_gpkg,1)
        if ds is None:
            ds=drv.CreateDataSource(target_gpkg)
        self._delete_layer_by_name(ds,layer_name)
        ly=ds.CreateLayer(layer_name,srs=analysis_srs,geom_type=ogr.wkbPolygon)
        fields=[
            ("class_id",ogr.OFTInteger,0),("class_name",ogr.OFTString,96),("class_rule",ogr.OFTString,160),
            ("index_code",ogr.OFTString,24),("year",ogr.OFTInteger,0),("sensor",ogr.OFTString,64),
            ("area_m2",ogr.OFTReal,0),("area_ha",ogr.OFTReal,0),("source_rast",ogr.OFTString,254),
            ("author",ogr.OFTString,96)]
        for name,typ,width in fields:
            fd=ogr.FieldDefn(name,typ)
            if width: fd.SetWidth(width)
            ly.CreateField(fd)
        gdal.Polygonize(b,b,ly,0,[],callback=None)
        delete=[]; ly.ResetReading(); min_area=float(min_area_m2 or 0.0)
        for ft in ly:
            cid=int(ft.GetField("class_id") or 0); geom=ft.GetGeometryRef(); area=float(geom.GetArea()) if geom else 0.0
            if min_area>0 and area<min_area:
                delete.append(ft.GetFID()); continue
            ft.SetField("class_name",class_names.get(cid,"UNKNOWN"))
            if class_rules: ft.SetField("class_rule",class_rules.get(cid,""))
            ft.SetField("index_code",str(index_code or "")); ft.SetField("year",int(year or 0)); ft.SetField("sensor",str(sensor or ""))
            ft.SetField("area_m2",area); ft.SetField("area_ha",area/10000.0); ft.SetField("source_rast",os.path.basename(raster_path)); ft.SetField("author",AUTHOR_NAME)
            ly.SetFeature(ft)
        for fid in delete: ly.DeleteFeature(fid)
        ly.SyncToDisk(); ds=None; b=None; src=None; gc.collect()
        count_ds=ogr.Open(target_gpkg,0); count_ly=count_ds.GetLayerByName(layer_name); feature_count=int(count_ly.GetFeatureCount()) if count_ly is not None else 0
        count_ly=None; count_ds=None
        return {"layer":layer_name,"feature_count":feature_count,"source_raster":raster_path}

    def _generate_vector_planning_outputs(self, base_gpkg, vector_dir, indices, evidence_class, typology, hotspot,
                                          analysis_srs, year, sensor_label, vector_mode, min_area_m2, keep_class_rasters, overwrite):
        if int(vector_mode)==2:
            return "", []
        os.makedirs(vector_dir,exist_ok=True)
        vector_gpkg=os.path.join(vector_dir,f"PWK_Vector_Planning_Outputs_{year}.gpkg")
        if os.path.exists(vector_gpkg): os.remove(vector_gpkg)
        shutil.copy2(base_gpkg,vector_gpkg)
        rows=[]
        # Continuous indices are classified before polygonization. Raw floating values are never polygonized.
        if int(vector_mode)==0:
            class_dir=os.path.join(vector_dir,"classified_rasters"); os.makedirs(class_dir,exist_ok=True)
            schemes=self._planning_schemes()
            for name in INDEX_ORDER:
                if name not in indices: continue
                scheme=schemes[name]; cp=os.path.join(class_dir,f"{name.lower()}_planning_class_{year}.tif")
                self._write_planning_class_raster(indices[name],cp,name,scheme,overwrite)
                labels={i+1:v for i,v in enumerate(scheme["labels"])}; rules={i+1:v for i,v in enumerate(self._planning_class_rules(scheme["breaks"]))}
                rows.append(self._polygonize_enriched(cp,vector_gpkg,f"v_{name.lower()}_planning_class",analysis_srs,labels,rules,name,year,sensor_label,min_area_m2))
                if not keep_class_rasters:
                    try: os.remove(cp)
                    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1538); fallback retained")
        evidence_names={1:"INSUFFICIENT",2:"LOW",3:"MODERATE",4:"HIGH"}
        rows.append(self._polygonize_enriched(evidence_class,vector_gpkg,"v_observation_support_class",analysis_srs,evidence_names,None,"OBS_SUPPORT",year,sensor_label,min_area_m2))
        typ_names={1:"VEGETATED_DOMINANT",2:"BUILT_UP_SPECTRAL_DOMINANT",3:"MIXED_URBAN_VEGETATION",4:"WATER_WET_SURFACE",5:"BARE_DRY_SPECTRAL_TENDENCY",6:"UNCERTAIN_MIXED",7:"INSUFFICIENT_EVIDENCE"}
        rows.append(self._polygonize_enriched(typology,vector_gpkg,"v_urban_spectral_typology",analysis_srs,typ_names,None,"TYPOLOGY",year,sensor_label,min_area_m2))
        hot_names={1:"HIGH_NDBI_LOW_NDVI",2:"LOW_VEGETATION",3:"HIGH_WETNESS_WATER",4:"MIXED_TRANSITION",5:"EVIDENCE_POOR"}
        rows.append(self._polygonize_enriched(hotspot,vector_gpkg,"v_descriptive_hotspot",analysis_srs,hot_names,None,"HOTSPOT",year,sensor_label,min_area_m2))
        write_csv(os.path.join(vector_dir,"vector_output_catalog.csv"),rows)
        atomic_write_text(os.path.join(vector_dir,"README_VECTOR_OUTPUTS.txt"),
            "PWK-GEE Vector Planning Outputs\n"
            f"Author: {AUTHOR_NAME}\n"
            "Continuous indices (NDVI/NDBI/MNDWI/SAVI/NDMI/BSI) are classified before polygonization. "
            "These classes are analytical planning aids, not land-use ground truth. The GeoPackage begins as a copy "
            "of the main analysis GeoPackage, so AOI, source-grid QA, analytical grids, zonal statistics, urban reference, "
            "urban gradient, evidence/typology and QA layers are retained together with new vector planning-class layers.\n")
        return vector_gpkg,rows

    # -------------------------- sensitivity --------------------------
    def _typology_sensitivity(self, indices, evidence_path, th):
        d={n:gdal.Open(indices[n]) for n in ["NDVI","NDBI","MNDWI","BSI"]}; e=gdal.Open(evidence_path); ref=d["NDVI"]
        total=ref.RasterXSize*ref.RasterYSize; stride=max(1,int(math.sqrt(max(1,total/250000))))
        arr={n:d[n].GetRasterBand(1).ReadAsArray()[::stride,::stride].astype(np.float32) for n in d}; ev=e.GetRasterBand(1).ReadAsArray()[::stride,::stride]
        valid=(ev>0)
        for n in arr: valid &= np.isfinite(arr[n]) & (arr[n]!=NODATA_FLOAT)
        rows=[]
        for delta in (-0.05,0.0,0.05):
            t=dict(th); t["ndvi_vegetated"]+=delta; t["ndbi_built"]+=delta; t["mndwi_water"]+=delta; t["bsi_bare"]+=delta
            c=np.zeros(ev.shape,np.uint8); c[valid&(ev==1)]=7; active=valid&(ev>=2); water=active&(arr['MNDWI']>=t['mndwi_water']); c[water]=4; veg=active&(~water)&(arr['NDVI']>=t['ndvi_vegetated'])&(arr['NDBI']<t['ndbi_built']); c[veg]=1; built=active&(~water)&(~veg)&(arr['NDBI']>=t['ndbi_built'])&(arr['NDVI']<=t['built_ndvi_max']); c[built]=2; bare=active&(~water)&(~veg)&(~built)&(arr['BSI']>=t['bsi_bare'])&(arr['NDVI']<t['ndvi_vegetated']); c[bare]=5; c[active&(~water)&(~veg)&(~built)&(~bare)]=3
            u,n=np.unique(c[c>0],return_counts=True); denom=int(n.sum())
            for k,v in zip(u,n): rows.append({"threshold_delta":delta,"class_id":int(k),"sample_n":int(v),"sample_pct":pct(v,denom)})
        for ds in d.values(): ds=None
        e=ref=None; return rows

    # -------------------------- charts / report --------------------------
    def _svg_bar(self, labels, values, title, width=760, height=300):
        if not labels: return ""
        m=45; plotw=width-2*m; ploth=height-2*m; vmax=max([float(v or 0) for v in values]+[1.0]); bw=plotw/max(1,len(labels))
        parts=[f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg"><rect width="100%" height="100%" fill="white"/><text x="{m}" y="24" font-size="16" font-family="Arial">{html_escape(title)}</text>']
        parts.append(f'<line x1="{m}" y1="{height-m}" x2="{width-m}" y2="{height-m}" stroke="#555"/><line x1="{m}" y1="{m}" x2="{m}" y2="{height-m}" stroke="#555"/>')
        for i,(lab,val) in enumerate(zip(labels,values)):
            v=float(val or 0); h=ploth*v/vmax; x=m+i*bw+bw*0.15; y=height-m-h; parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw*0.7:.1f}" height="{h:.1f}" fill="#4C78A8"/><text x="{x+bw*0.35:.1f}" y="{height-m+14}" text-anchor="middle" font-size="9" font-family="Arial">{html_escape(lab)}</text>')
        parts.append("</svg>"); return "".join(parts)

    def _svg_line(self, xs, series, title, width=760, height=320):
        if not xs or not series: return ""
        m=50; plotw=width-2*m; ploth=height-2*m; vals=[float(v) for _,ys in series for v in ys if v is not None]
        if not vals: return ""
        ymin,ymax=min(vals),max(vals); span=max(1e-9,ymax-ymin); colors=["#4C78A8","#F58518","#54A24B","#E45756","#72B7B2","#B279A2"]
        p=[f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg"><rect width="100%" height="100%" fill="white"/><text x="{m}" y="24" font-size="16" font-family="Arial">{html_escape(title)}</text><line x1="{m}" y1="{height-m}" x2="{width-m}" y2="{height-m}" stroke="#555"/><line x1="{m}" y1="{m}" x2="{m}" y2="{height-m}" stroke="#555"/>']
        for si,(name,ys) in enumerate(series):
            pts=[]
            for i,v in enumerate(ys):
                if v is None: continue
                x=m+(plotw*i/max(1,len(xs)-1)); y=m+ploth*(ymax-float(v))/span; pts.append(f"{x:.1f},{y:.1f}")
            if pts: p.append(f'<polyline fill="none" stroke="{colors[si%len(colors)]}" stroke-width="2" points="{" ".join(pts)}"/><text x="{width-m-120}" y="{m+15*si}" font-size="10" fill="{colors[si%len(colors)]}" font-family="Arial">{html_escape(name)}</text>')
        for i,lab in enumerate(xs):
            x=m+(plotw*i/max(1,len(xs)-1)); p.append(f'<text x="{x:.1f}" y="{height-m+16}" text-anchor="middle" font-size="9" font-family="Arial">{html_escape(lab)}</text>')
        p.append("</svg>"); return "".join(p)

    def _svg_hist(self, hist, title, width=760, height=300):
        labels=[f"{(r['x0']+r['x1'])/2:.2f}" for r in hist]; vals=[r['count'] for r in hist]
        if len(labels)>20:
            step=max(1,len(labels)//12); labels=[lab if i%step==0 else "" for i,lab in enumerate(labels)]
        return self._svg_bar(labels,vals,title,width,height)

    def _svg_scatter_density(self, x, y, title, width=760, height=320):
        if x.size==0: return ""
        H,xe,ye=np.histogram2d(x,y,bins=40); mx=max(1,float(H.max())); m=45; pw=width-2*m; ph=height-2*m; parts=[f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg"><rect width="100%" height="100%" fill="white"/><text x="{m}" y="24" font-size="16" font-family="Arial">{html_escape(title)}</text>']
        for i in range(H.shape[0]):
            for j in range(H.shape[1]):
                if H[i,j]<=0: continue
                alpha=0.12+0.88*H[i,j]/mx; xx=m+pw*i/H.shape[0]; yy=m+ph*(H.shape[1]-j-1)/H.shape[1]
                parts.append(f'<rect x="{xx:.1f}" y="{yy:.1f}" width="{pw/H.shape[0]+0.2:.1f}" height="{ph/H.shape[1]+0.2:.1f}" fill="rgb(49,103,162)" fill-opacity="{alpha:.3f}"/>')
        parts.append(f'<text x="{width/2}" y="{height-5}" text-anchor="middle" font-size="10" font-family="Arial">NDVI</text><text x="12" y="{height/2}" font-size="10" font-family="Arial" transform="rotate(-90 12 {height/2})">NDBI</text></svg>'); return "".join(parts)

    def _html_table(self, rows, fields=None, limit=200):
        rows=list(rows)[:limit]
        if not rows: return "<p><em>No rows.</em></p>"
        fields=fields or [k for k in rows[0].keys() if not k.startswith("_")]
        h=["<div class='tablewrap'><table><thead><tr>"]+[f"<th>{html_escape(x)}</th>" for x in fields]+["</tr></thead><tbody>"]
        for r in rows:
            h.append("<tr>")
            for f in fields:
                v=r.get(f,""); v=f"{v:.4f}" if isinstance(v,float) else v; h.append(f"<td>{html_escape(v)}</td>")
            h.append("</tr>")
        h.append("</tbody></table></div>"); return "".join(h)

    def _image_data_uri(self,path):
        try:
            with open(path,"rb") as f: return "data:image/png;base64,"+base64.b64encode(f.read()).decode("ascii")
        except Exception: return ""

    def _write_html(self, path, context):
        css="""body{font-family:Arial,sans-serif;margin:0;background:#f5f7fa;color:#1d2733}.wrap{max-width:1200px;margin:auto;background:white;padding:28px 40px}h1,h2,h3{color:#17365d}.badge{display:inline-block;padding:4px 9px;border-radius:12px;background:#e9eef5;margin:2px}.warn{background:#fff3cd;border-left:4px solid #d39e00;padding:10px}.ok{background:#e6f4ea;border-left:4px solid #2e7d32;padding:10px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}.card{border:1px solid #d9e0e8;border-radius:8px;padding:14px;background:#fff}.tablewrap{overflow:auto;max-height:520px}table{border-collapse:collapse;width:100%;font-size:12px}th,td{border:1px solid #d9e0e8;padding:6px;text-align:left}th{background:#eef3f8;position:sticky;top:0}img.map{width:100%;border:1px solid #ddd}.small{font-size:12px;color:#596674}svg{width:100%;height:auto;border:1px solid #eee;background:white}code{background:#f0f2f5;padding:2px 4px}"""
        qa=context["qa_flags"]; qa_html=self._html_table(qa,["severity","code","stage","message"])
        maps="".join([f"<div class='card'><h3>{html_escape(k)}</h3><img class='map' src='{self._image_data_uri(v)}'/></div>" for k,v in context["maps"].items() if os.path.exists(v)])
        idx_cards="".join([f"<div class='card'><h3>{n}</h3><p>Mean: {s.get('mean'):.4f} &nbsp; Median: {s.get('median'):.4f} &nbsp; P10–P90: {s.get('p10'):.4f}–{s.get('p90'):.4f}</p>{self._svg_hist(s.get('histogram',[]),n+' distribution')}</div>" for n,s in context["index_stats"].items() if s.get('mean') is not None])
        charts="".join(context["charts"])
        c=context
        html=f"""<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>PWK {html_escape(c['project'])} Urban Spatial Analytics {c['year']}</title><style>{css}</style></head><body><div class='wrap'>
<h1>PWK Regional–Urban Spatial Analytics — {html_escape(c['project'])}, {c['year']}</h1>
<p><span class='badge'>{html_escape(c['dataset_summary'].get('sensor','PWK-GEE'))}</span><span class='badge'>{html_escape(str(c['dataset_summary'].get('analysis_resolution_m','')))} m</span><span class='badge'>{html_escape(c['dataset_summary'].get('composite',''))}</span><span class='badge'>{html_escape(c['analysis_crs'])}</span></p>
<div class='warn'><strong>Scientific interpretation:</strong> spectral indices measure surface spectral condition/proxy; observation count measures temporal evidence support. This one-year composite cannot establish temporal urban growth or land-use change. NDMI using NIR–SWIR1 is the sign inverse of NDBI using SWIR1–NIR and is not treated as independent evidence. Zonal coverage is valid pixel support divided by the expected rasterized pixel mask, so it is bounded conceptually to 0–100%.</div>
<h2>Executive Summary</h2><div class='grid'><div class='card'><b>Source scenes</b><br>{c['temporal']['unique_scene_count']} unique scenes ({html_escape(c['temporal']['sensor_catalog_counts'])})</div><div class='card'><b>Global cloud pass</b><br>{c['temporal']['global_cloud_pass_count']}</div><div class='card'><b>AOI</b><br>{c['aoi_area_km2']:.2f} km² analytical area</div><div class='card'><b>Observation support</b><br>mean {c['obs_stats']['mean']:.2f}; ≥10 = {c['obs_stats']['pct_ge10']:.2f}%</div></div>
<h2>Study Area and Dataset</h2>{self._html_table([c['dataset_summary']])}
<h2>GEE Acquisition Provenance</h2>{self._html_table([c['provenance']])}
<h2>Scene and Temporal Evidence</h2>{self._html_table(c['temporal']['grid_rows'])}<div class='grid'>{charts}</div>
<h2>Spatial Data QA/QC</h2>{qa_html}
<h2>CRS Audit</h2>{self._html_table([c['crs_audit']])}<p>Source CRS is retained as provenance. All metric analytics use a true warped analytical copy; no Assign Projection operation is used.</p>
<h2>Spectral Analysis</h2><div class='grid'>{idx_cards}</div>
<h2>Vegetation Condition</h2><p>NDVI and SAVI describe vegetation-related spectral condition, not vegetation inventory ground truth.</p>
<h2>Built-Up Spectral Tendency</h2><p>NDBI and BSI are interpreted conservatively as built-up/bare-surface spectral tendencies. They are not deterministic built-up land classifications.</p>{c['scatter_svg']}
<h2>Surface Water and Moisture</h2><p>MNDWI and NDMI provide surface-water/wetness and moisture spectral signals. Mixed urban/coastal pixels require contextual validation.</p>
<h2>Urban–Regional Gradient</h2>{self._html_table(c['gradient_rows'])}{c['gradient_svg']}
<h2>Spatial Typology</h2><p>Rule thresholds are explicit and configurable. Typology is a spectral planning-support classification, not land-use ground truth.</p>{self._html_table(c['typology_summary'])}
<h2>Evidence Quality</h2>{self._html_table([c['obs_stats']])}
<h2>Grid-Level Diagnostics</h2>{self._html_table(c['temporal']['grid_rows'])}
<h2>Planning Interpretation</h2><ul><li>Use high NDBI/low NDVI concentrations as candidate built-up spectral concentration areas for planning review.</li><li>Use low vegetation signals to prioritize verification of green-space condition.</li><li>Use gradient profiles to inspect urban-core to peri-urban spectral transitions.</li><li>Always read condition jointly with observation-support evidence, without replacing one by the other.</li></ul>
<h2>Maps</h2><div class='grid'>{maps}</div>
<h2>Vector Planning Outputs</h2>{self._html_table(c.get('vector_outputs',[]))}<p>Continuous spectral indices are classified into transparent analytical planning classes before polygonization. These vector classes support overlay, area summaries and planning communication; they are not land-use ground truth.</p>
<h2>Limitations</h2><ul><li>Annual median does not imply equal monthly representation.</li><li>A single 2025 composite cannot demonstrate urban expansion or temporal vegetation loss.</li><li>Spectral proxies require validation against authoritative land use/building/field data for categorical claims.</li><li>Default typology thresholds are configurable analytical defaults, not universal scientific constants.</li></ul>
<h2>Reproducibility</h2><p>Run configuration, provenance, QA flags, output manifest and SHA-256 checksums are stored in the <code>12_metadata</code> and <code>13_logs</code> folders.</p>
<h2>Output Inventory</h2>{self._html_table(c['output_inventory'])}
<p class='small'>Generated by {TOOL_NAME} {TOOL_VERSION}. Author: {AUTHOR_NAME}. Generated at {utc_now()}.</p></div></body></html>"""
        atomic_write_text(path,html)

    # -------------------------- XLSX --------------------------
    def _xlsx_xml_text(self, value):
        """Return XML-safe text using stdlib only (no lxml/libxml2)."""
        from html import escape as xml_escape
        text = "" if value is None else str(value)
        # XML 1.0 forbids most control characters. Preserve tab/LF/CR.
        text = "".join(ch for ch in text if ch in "\t\n\r" or ord(ch) >= 32)
        return xml_escape(text, quote=False).replace(chr(34), "&quot;")

    def _xlsx_col_letter(self, n):
        out = ""
        n = int(n)
        while n > 0:
            n, rem = divmod(n - 1, 26)
            out = chr(65 + rem) + out
        return out or "A"

    def _xlsx_cell_xml(self, row, col, value, style_id=0):
        ref = f"{self._xlsx_col_letter(col)}{row}"
        sattr = f' s="{int(style_id)}"' if style_id else ""
        if value is None:
            return f'<c r="{ref}"{sattr}/>'
        if isinstance(value, bool):
            return f'<c r="{ref}" t="b"{sattr}><v>{1 if value else 0}</v></c>'
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                fv = float(value)
                if math.isfinite(fv):
                    # Keep integer representation compact where possible.
                    txt = str(int(value)) if isinstance(value, int) else repr(fv)
                    return f'<c r="{ref}"{sattr}><v>{txt}</v></c>'
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1695); fallback retained")
        if isinstance(value, (dict, list, tuple)):
            value = json.dumps(value, ensure_ascii=False, default=str)
        text = self._xlsx_xml_text(value)
        return f'<c r="{ref}" t="inlineStr"{sattr}><is><t xml:space="preserve">{text}</t></is></c>'

    def _write_xlsx(self, path, sheets):
        """
        XLSX_SAFE writer implemented with Python stdlib OOXML only.

        QGIS/Windows can load a libxml2/lxml combination which has caused native
        access violations during openpyxl.Workbook() construction. Because a
        native access violation cannot be caught reliably by Python, the full
        package engine deliberately avoids importing openpyxl/lxml altogether.
        """
        import zipfile as _zipfile

        path = str(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".partial.xlsx"
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1719); fallback retained")

        # Normalize/sanitize unique worksheet names first.
        normalized = []
        used = set()
        for raw_name, raw_rows in (sheets or {}).items():
            name = re.sub(r'[\\/*?:\[\]]', '_', str(raw_name or 'Sheet'))[:31] or 'Sheet'
            base = name
            i = 2
            while name.lower() in used:
                suffix = f"_{i}"
                name = (base[:31-len(suffix)] + suffix)
                i += 1
            used.add(name.lower())
            normalized.append((name, list(raw_rows or [])))
        if not normalized:
            normalized = [("README", [{"message": "No records"}])]

        ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        ns_pkg = "http://schemas.openxmlformats.org/package/2006/relationships"

        content_overrides = [
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        for i in range(1, len(normalized)+1):
            content_overrides.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
        content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>' + ''.join(content_overrides) + '</Types>')
        root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{ns_pkg}">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>')
        workbook_sheets = []
        workbook_rels = []
        for i, (name, _) in enumerate(normalized, 1):
            safe_name = self._xlsx_xml_text(name)
            workbook_sheets.append(f'<sheet name="{safe_name}" sheetId="{i}" r:id="rId{i}"/>')
            workbook_rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
        style_rid = len(normalized) + 1
        workbook_rels.append(f'<Relationship Id="rId{style_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>')
        workbook_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<workbook xmlns="{ns_main}" xmlns:r="{ns_rel}"><sheets>' + ''.join(workbook_sheets) + '</sheets></workbook>')
        workbook_rels_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{ns_pkg}">' + ''.join(workbook_rels) + '</Relationships>')
        styles_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<styleSheet xmlns="{ns_main}">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/><family val="2"/><scheme val="minor"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/><family val="2"/><scheme val="minor"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFD9EAF7"/><bgColor indexed="64"/></patternFill></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="1" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '</styleSheet>')

        with _zipfile.ZipFile(tmp, 'w', compression=_zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            zf.writestr('[Content_Types].xml', content_types.encode('utf-8'))
            zf.writestr('_rels/.rels', root_rels.encode('utf-8'))
            zf.writestr('xl/workbook.xml', workbook_xml.encode('utf-8'))
            zf.writestr('xl/_rels/workbook.xml.rels', workbook_rels_xml.encode('utf-8'))
            zf.writestr('xl/styles.xml', styles_xml.encode('utf-8'))

            for idx, (sheet_name, rows) in enumerate(normalized, 1):
                # Build deterministic field order from all records.
                if not rows:
                    rows = [{"message": "No records"}]
                fields, seen = [], set()
                for r in rows:
                    if not isinstance(r, dict):
                        r = {"value": r}
                    for k in r.keys():
                        if str(k).startswith('_'):
                            continue
                        if k not in seen:
                            fields.append(k); seen.add(k)
                if not fields:
                    fields = ["message"]
                    rows = [{"message": "No records"}]

                ncols = max(1, len(fields))
                nrows = len(rows) + 1
                last_col = self._xlsx_col_letter(ncols)
                with zf.open(f'xl/worksheets/sheet{idx}.xml', 'w') as xf:
                    def w(txt):
                        xf.write(txt.encode('utf-8'))
                    w('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>')
                    w(f'<worksheet xmlns="{ns_main}">')
                    w('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>')
                    w('<cols>')
                    for ci, field in enumerate(fields, 1):
                        width = min(45, max(12, len(str(field)) + 2))
                        w(f'<col min="{ci}" max="{ci}" width="{width}" customWidth="1"/>')
                    w('</cols><sheetData>')
                    w('<row r="1">')
                    for ci, field in enumerate(fields, 1):
                        w(self._xlsx_cell_xml(1, ci, field, 1))
                    w('</row>')
                    for ri, record in enumerate(rows, 2):
                        if not isinstance(record, dict):
                            record = {"value": record}
                        w(f'<row r="{ri}">')
                        for ci, field in enumerate(fields, 1):
                            w(self._xlsx_cell_xml(ri, ci, record.get(field), 0))
                        w('</row>')
                    w('</sheetData>')
                    w(f'<autoFilter ref="A1:{last_col}{nrows}"/>')
                    w('</worksheet>')

        # ZipFile context is closed here; no native XML handles are involved.
        gc.collect()
        atomic_replace_retry(tmp, path)

    # -------------------------- map rendering --------------------------
    def _set_multiband_renderer(self, layer, bands):
        p=layer.dataProvider(); r=QgsMultiBandColorRenderer(p,bands[0],bands[1],bands[2])
        for band, setter in zip(bands,[r.setRedContrastEnhancement,r.setGreenContrastEnhancement,r.setBlueContrastEnhancement]):
            ce=QgsContrastEnhancement(p.dataType(band)); ce.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum,False)
            try:
                lo,hi=p.cumulativeCut(band,0.02,0.98,layer.extent(),0)
                if not (math.isfinite(lo) and math.isfinite(hi) and hi>lo):
                    raise ValueError("invalid cumulative cut")
            except Exception:
                stats=p.bandStatistics(band); lo,hi=stats.minimumValue,stats.maximumValue
            ce.setMinimumValue(lo); ce.setMaximumValue(hi); setter(ce)
        layer.setRenderer(r); layer.triggerRepaint()

    def _set_pseudocolor(self, layer, items, discrete=False):
        shader=QgsRasterShader(); ramp=QgsColorRampShader(); ramp.setColorRampType(QgsColorRampShader.Discrete if discrete else QgsColorRampShader.Interpolated)
        ramp.setColorRampItemList([QgsColorRampShader.ColorRampItem(float(v),QColor(c),lab) for v,c,lab in items]); shader.setRasterShaderFunction(ramp)
        layer.setRenderer(QgsSingleBandPseudoColorRenderer(layer.dataProvider(),1,shader)); layer.triggerRepaint()

    def _render_map(self, raster_path, aoi_gpkg, out_png, title, renderer_kind="index", gradient_layer=None):
        try:
            project=QgsProject.instance(); added=[]
            aoi=QgsVectorLayer(f"{aoi_gpkg}|layername=aoi_analysis","AOI","ogr")
            if not aoi.isValid(): return False
            # MAPCRS SAFE: layout maps default to the current QgsProject CRS.
            # The analytical AOI can be in a different UTM zone than the user's
            # current project (e.g. Semarang EPSG:32749 -> Ratatotok EPSG:32651).
            # If setExtent() receives AOI coordinates while the layout map is still
            # using another project CRS, QGIS exports a formally successful but
            # completely blank map. Force the layout map to the analytical AOI CRS.
            map_crs = aoi.crs()
            # Keep AOI as a cartographic boundary only, so it can never hide the raster.
            try:
                aoi_symbol = QgsFillSymbol.createSimple({
                    "color": "255,255,255,0",
                    "outline_color": "35,35,35,255",
                    "outline_width": "0.45",
                })
                aoi.setRenderer(QgsSingleSymbolRenderer(aoi_symbol))
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1877); fallback retained")
            project.addMapLayer(aoi,False); added.append(aoi)
            layers=[]
            if gradient_layer:
                v=QgsVectorLayer(f"{aoi_gpkg}|layername={gradient_layer}","Urban Gradient","ogr")
                if v.isValid(): project.addMapLayer(v,False); added.append(v); layers.append(v)
            else:
                r=QgsRasterLayer(raster_path,title)
                if not r.isValid(): return False
                if renderer_kind=="true": self._set_multiband_renderer(r,(3,2,1))
                elif renderer_kind=="false": self._set_multiband_renderer(r,(4,3,2))
                elif renderer_kind=="ndvi": self._set_pseudocolor(r,[(-1,"#7f3b08","Low"),(0,"#f7f7f7","Neutral"),(0.3,"#b8e186","Moderate"),(0.6,"#4d9221","High"),(1,"#276419","Very high")])
                elif renderer_kind=="ndbi": self._set_pseudocolor(r,[(-1,"#2166ac","Low"),(0,"#f7f7f7","Neutral"),(0.2,"#ef8a62","High"),(1,"#b2182b","Very high")])
                elif renderer_kind=="water": self._set_pseudocolor(r,[(-1,"#8c510a","Low"),(0,"#f6e8c3","Neutral"),(0.2,"#80cdc1","Wet"),(1,"#01665e","Water/wet")])
                elif renderer_kind=="obs": self._set_pseudocolor(r,[(1,"#d73027","1"),(5,"#fee08b","5"),(10,"#91cf60","10"),(20,"#1a9850","20+")])
                elif renderer_kind=="evidence": self._set_pseudocolor(r,[(1,"#d73027","Insufficient"),(2,"#fc8d59","Low"),(3,"#fee08b","Moderate"),(4,"#1a9850","High")],True)
                elif renderer_kind=="typology": self._set_pseudocolor(r,[(1,"#1a9850","Vegetated"),(2,"#d73027","Built spectral"),(3,"#fee08b","Mixed"),(4,"#2c7bb6","Water/wet"),(5,"#a6611a","Bare/dry"),(6,"#bdbdbd","Uncertain"),(7,"#636363","Insufficient evidence")],True)
                else: self._set_pseudocolor(r,[(-1,"#313695","Low"),(0,"#ffffbf","Neutral"),(1,"#a50026","High")])
                project.addMapLayer(r,False); added.append(r); layers.append(r)
            layers.append(aoi)
            layout=QgsPrintLayout(project); layout.initializeDefaults(); layout.setName("PWK_TMP_MAP")
            page=layout.pageCollection().page(0); page.setPageSize(QgsLayoutSize(297,210,QgsUnitTypes.LayoutMillimeters))
            label=QgsLayoutItemLabel(layout); label.setText(title); label.setFont(QFont("Arial",16,QFont.Bold)); label.attemptMove(QgsLayoutPoint(10,5,QgsUnitTypes.LayoutMillimeters)); label.attemptResize(QgsLayoutSize(220,10,QgsUnitTypes.LayoutMillimeters)); layout.addLayoutItem(label)
            m=QgsLayoutItemMap(layout); m.attemptMove(QgsLayoutPoint(10,20,QgsUnitTypes.LayoutMillimeters)); m.attemptResize(QgsLayoutSize(220,170,QgsUnitTypes.LayoutMillimeters))
            # Explicit CRS is essential: setExtent() is interpreted in the map item's
            # destination CRS, not automatically in the extent layer's CRS.
            try:
                m.setCrs(map_crs)
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1906); fallback retained")
            m.setLayers(layers)
            ext=QgsRectangle(aoi.extent()); ext.scale(1.05); m.setExtent(ext); layout.addLayoutItem(m)
            try:
                m.refresh()
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1912); fallback retained")
            legend=QgsLayoutItemLegend(layout); legend.setTitle("Legend"); legend.setLinkedMap(m)
            try:
                legend.setAutoUpdateModel(False); lgroot=legend.model().rootGroup(); lgroot.removeAllChildren()
                for lyr in layers: lgroot.addLayer(lyr)
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 1918); fallback retained")
            legend.attemptMove(QgsLayoutPoint(233,25,QgsUnitTypes.LayoutMillimeters)); legend.attemptResize(QgsLayoutSize(58,115,QgsUnitTypes.LayoutMillimeters)); layout.addLayoutItem(legend)
            sb=QgsLayoutItemScaleBar(layout); sb.setStyle("Single Box"); sb.setLinkedMap(m); sb.setUnits(QgsUnitTypes.DistanceMeters); sb.setNumberOfSegments(4); sb.setNumberOfSegmentsLeft(0); sb.setUnitsPerSegment(2000); sb.setUnitLabel("m"); sb.attemptMove(QgsLayoutPoint(15,192,QgsUnitTypes.LayoutMillimeters)); layout.addLayoutItem(sb)
            north=QgsLayoutItemLabel(layout); north.setText("N\n↑"); north.setFont(QFont("Arial",14,QFont.Bold)); north.attemptMove(QgsLayoutPoint(207,25,QgsUnitTypes.LayoutMillimeters)); north.attemptResize(QgsLayoutSize(15,20,QgsUnitTypes.LayoutMillimeters)); layout.addLayoutItem(north)
            foot=QgsLayoutItemLabel(layout); foot.setText(f"CRS: {aoi.crs().authid()} | Source: {getattr(self, '_map_source_label', 'PWK-GEE annual composite')}"); foot.setFont(QFont("Arial",8)); foot.attemptMove(QgsLayoutPoint(130,197,QgsUnitTypes.LayoutMillimeters)); foot.attemptResize(QgsLayoutSize(155,8,QgsUnitTypes.LayoutMillimeters)); layout.addLayoutItem(foot)
            os.makedirs(os.path.dirname(out_png),exist_ok=True); exp=QgsLayoutExporter(layout); settings=QgsLayoutExporter.ImageExportSettings(); settings.dpi=180; res=exp.exportToImage(out_png,settings)
            for added_layer in added: project.removeMapLayer(added_layer.id())
            return res==QgsLayoutExporter.Success
        except Exception as e:
            self._flag("MAP_RENDER_FAILED","REVIEW",f"{title}: {e}","MAPS"); return False

    # -------------------------- output manifest / zip --------------------------
    def _inventory(self, root, include_zip=False):
        rows=[]
        for p in sorted(Path(root).rglob("*")):
            if not p.is_file(): continue
            if not include_zip and p.name.endswith("_FINAL.zip"): continue
            rel=str(p.relative_to(root)).replace("\\","/")
            try: ch=sha256_file(p)
            except Exception: ch=""
            rows.append({"relative_path":rel,"size_bytes":p.stat().st_size,"sha256":ch})
        return rows

    def _zip_tree(self, root, out_zip):
        tmp=out_zip+".partial.zip"
        if os.path.exists(tmp): os.remove(tmp)
        with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED,allowZip64=True) as z:
            for p in sorted(Path(root).rglob("*")):
                if not p.is_file(): continue
                if str(p)==out_zip or str(p)==tmp: continue
                z.write(p,arcname=str(p.relative_to(root)).replace("\\","/"))
        os.replace(tmp,out_zip)

    # -------------------------- main --------------------------
    def processAlgorithm(self, parameters, context, feedback):
        try:
            from defusedxml import ElementTree as _safe_xml
        except ImportError as exc:
            raise QgsProcessingException("P02 package analysis requires defusedxml in the QGIS Python environment.") from exc
        if not callable(_safe_xml.parse):
            raise QgsProcessingException("The defusedxml XML parser is unavailable.")
        self._need_gdal(); self._feedback=feedback; self._qa_flags=[]; self._log_rows=[]; start=time.time()
        mode=self.parameterAsEnum(parameters,self.INPUT_MODE,context); folder=self.parameterAsFile(parameters,self.GEE_FOLDER,context); zip_path=self.parameterAsFile(parameters,self.GEE_ZIP,context); out_parent=self.parameterAsString(parameters,self.OUT,context)
        if not out_parent: raise QgsProcessingException("OUTPUT_PARENT is required.")
        out_parent=os.path.abspath(out_parent); os.makedirs(out_parent,exist_ok=True); cache_parent=os.path.join(out_parent,".pwk_input_cache"); os.makedirs(cache_parent,exist_ok=True)
        if mode==0:
            if not folder: raise QgsProcessingException("GEE_RUN_FOLDER is required for folder mode.")
            root=self._find_root(folder); input_hash=sha256_file(root/"project"/"RUN_COMPLETE.json") if (root/"project"/"RUN_COMPLETE.json").exists() else ""
        else:
            if not zip_path: raise QgsProcessingException("GEE_RUN_ZIP is required for ZIP mode.")
            root,input_hash=self._extract_zip_selective(zip_path,cache_parent,feedback)
        package=self._audit_package(root,self.parameterAsInt(parameters,self.YEAR,context)); cfg=package["cfg"]; year=package["year"]; project_name=cfg.get("project") or package["summary"].get("project") or "PROJECT"
        self._map_source_label=f"{package.get('sensor_label') or _sensor_label(cfg)} {str(cfg.get('method') or 'MEDIAN').lower()} composite"
        self._log(f"Detected source sensor={cfg.get('sensor')}; source scale={cfg.get('scale')} m; final grid pairs={len(package['spectral'])}.")
        analysis_root=os.path.join(out_parent,f"PWK_URBAN_ANALYTICS_{year}"); dirs={k:os.path.join(analysis_root,k) for k in ["01_input_audit","02_normalized_data","03_indices","04_evidence","05_zonal","06_gradient","07_typology","08_maps","09_charts","10_tables","11_report","12_metadata","13_logs","14_final_package","15_vector_outputs"]}
        for d in dirs.values(): os.makedirs(d,exist_ok=True)
        self._log_path=os.path.join(dirs["13_logs"],"analysis_log.txt"); atomic_write_text(self._log_path,"")
        self._log(f"Start {TOOL_NAME} {TOOL_VERSION}; package={root}")
        self._log("Execution safety: QGIS NoThreading/main-thread enabled; GDAL Warp internal threads=1")
        self._log("Raw PWK-GEE source treated as immutable evidence. temp/ excluded from final raster discovery.")
        overwrite=self.parameterAsBool(parameters,self.OVERWRITE,context); resume=self.parameterAsBool(parameters,self.RESUME,context)

        # package and source QA
        source_records,ref_info=self._audit_source_tiles(package); write_csv(os.path.join(dirs["01_input_audit"],"source_raster_audit.csv"),source_records)
        aoi_geom,source_srs=self._open_aoi(package["gpkg"]); source_crs=self._authid_from_srs(source_srs)
        embedded_srs=osr.SpatialReference(); embedded_srs.ImportFromWkt(ref_info["projection"]); embedded_auth=self._authid_from_srs(embedded_srs)
        if source_crs and embedded_auth and source_crs!=embedded_auth:
            raise QgsProcessingException(f"AOI CRS {source_crs} != raster CRS {embedded_auth}")
        mode_crs=self.parameterAsEnum(parameters,self.CRS_MODE,context)
        if mode_crs==0:
            analysis_srs,epsg,lon,lat=self._auto_utm(aoi_geom,source_srs); analysis_crs=f"EPSG:{epsg}"
        elif mode_crs==1:
            analysis_srs=source_srs.Clone(); analysis_crs=self._authid_from_srs(analysis_srs); wgs=osr.SpatialReference(); wgs.ImportFromEPSG(4326); c=self._transform_geom(aoi_geom,source_srs,wgs).Centroid(); lon,lat=c.GetX(),c.GetY()
        else:
            qcrs=self.parameterAsCrs(parameters,self.USER_CRS,context)
            if not qcrs.isValid(): raise QgsProcessingException("ANALYSIS_CRS required in USER_DEFINED mode.")
            analysis_srs=osr.SpatialReference(); analysis_srs.ImportFromWkt(qcrs.toWkt()); analysis_crs=qcrs.authid() or qcrs.toWkt(); wgs=osr.SpatialReference(); wgs.ImportFromEPSG(4326); c=self._transform_geom(aoi_geom,source_srs,wgs).Centroid(); lon,lat=c.GetX(),c.GetY()
        aoi_src_area=float(aoi_geom.GetArea()); aoi_analysis_geom=self._transform_geom(aoi_geom,source_srs,analysis_srs); aoi_analysis_area=float(aoi_analysis_geom.GetArea()); area_diff_pct=(aoi_src_area/aoi_analysis_area-1.0)*100.0 if aoi_analysis_area else None
        if mode_crs==0 and source_crs!=analysis_crs:
            self._flag("SOURCE_REPROJECTED","REVIEW",f"Source {source_crs} is valid provenance; analytical metric CRS selected by AOI centroid ({lon:.6f},{lat:.6f}) is {analysis_crs}.","CRS_AUDIT")
        crs_audit={"source_crs":source_crs,"raster_crs":embedded_auth,"analysis_crs":analysis_crs,"aoi_centroid_lon":lon,"aoi_centroid_lat":lat,"source_crs_area_km2":aoi_src_area/1e6,"analysis_crs_area_km2":aoi_analysis_area/1e6,"source_vs_analysis_area_diff_pct":area_diff_pct,"operation":"GDAL_WARP_TRUE_REPROJECTION" if source_crs!=analysis_crs else "NO_REPROJECTION_NEEDED"}
        atomic_json(os.path.join(dirs["01_input_audit"],"crs_audit.json"),crs_audit)

        # config hash / resume compatibility
        grid_sizes=self._parse_numbers(self.parameterAsString(parameters,self.GRID_SIZES,context),integer=True) or (300,500,1000); gradients=self._parse_numbers(self.parameterAsString(parameters,self.GRADIENTS,context)) or (2000,5000,10000,15000)
        resolution=self.parameterAsDouble(parameters,self.RESOLUTION,context) or float(cfg.get("scale",30))
        ev_thr=(self.parameterAsInt(parameters,self.EVID_INSUF_MAX,context),self.parameterAsInt(parameters,self.EVID_MOD_START,context),self.parameterAsInt(parameters,self.EVID_HIGH_START,context))
        if not (ev_thr[0] < ev_thr[1] < ev_thr[2]): raise QgsProcessingException("Evidence thresholds must satisfy insufficient_max < moderate_start < high_start.")
        if ("SENTINEL" in package.get("sensor_key", "") or package.get("sensor_key", "").startswith("S2")) and ev_thr == (2,5,10):
            self._flag("SENTINEL_EVIDENCE_THRESHOLDS_REQUIRE_CONTEXTUAL_REVIEW", "REVIEW", "Default observation-count thresholds 2/5/10 were designed as generic defaults. Sentinel-2 has denser revisit opportunities than Landsat; calibrate evidence thresholds to the acquisition period/cloud regime before cross-sensor comparison.", "EVIDENCE")
        typo={"ndvi_vegetated":self.parameterAsDouble(parameters,self.TYPO_VEG,context),"ndbi_built":self.parameterAsDouble(parameters,self.TYPO_BUILT,context),"built_ndvi_max":self.parameterAsDouble(parameters,self.TYPO_BUILT_NDVI_MAX,context),"mndwi_water":self.parameterAsDouble(parameters,self.TYPO_WATER,context),"bsi_bare":self.parameterAsDouble(parameters,self.TYPO_BARE,context)}
        run_cfg={"tool":TOOL_NAME,"version":TOOL_VERSION,"source_root":str(root),"source_input_sha256":input_hash,"source_run_id":cfg.get("run_id"),"source_config_hash":cfg.get("config_hash"),"project":project_name,"year":year,"source_crs":source_crs,"analysis_crs":analysis_crs,"resolution_m":resolution,"grid_sizes_m":grid_sizes,"gradient_distances_m":gradients,"savi_l":self.parameterAsDouble(parameters,self.SAVI_L,context),"evidence_thresholds":ev_thr,"typology_thresholds":typo,"vector_output_mode":self.parameterAsEnum(parameters,self.VECTOR_MODE,context),"vector_min_area_m2":self.parameterAsDouble(parameters,self.VECTOR_MIN_AREA,context),"keep_vector_class_rasters":self.parameterAsBool(parameters,self.KEEP_VECTOR_CLASS_RASTERS,context),"plugin_author":AUTHOR_NAME,"coverage_definition":"valid pixels / expected rasterized pixels using identical pixel-centre mask (ALL_TOUCHED=FALSE)","scientific_rules":["NoData != Zero","Observation Count != Spectral Condition","Spectral Condition != Evidence Confidence","NDBI != Built-Up Ground Truth","NDMI(NIR,SWIR1) = -NDBI(SWIR1,NIR); do not count them as independent evidence","Annual Median != Equal Monthly Representation","Spatial Pattern != Causal Explanation","One-Year Composite != Temporal Change Detection","Reprojection != Assign Projection"]}
        run_hash=canonical_json_hash(run_cfg); run_cfg["analysis_config_hash"]=run_hash; cfg_path=os.path.join(dirs["12_metadata"],"analysis_configuration.json")
        if os.path.exists(cfg_path) and resume and not overwrite:
            old=read_json(cfg_path,{}) or {}
            if old.get("analysis_config_hash")!=run_hash: raise QgsProcessingException("Existing analysis folder has different configuration. Use another output folder or enable OVERWRITE_EXISTING.")
        atomic_json(cfg_path,run_cfg)

        # GPKG + AOI
        gpkg=os.path.join(dirs["05_zonal"],f"PWK_{safe_name(project_name)}_Urban_Analytics_{year}.gpkg")
        aoi_analysis_geom=self._write_aoi_analysis(gpkg,aoi_geom,source_srs,analysis_srs,{"project":project_name,"run_id":cfg.get("run_id")})

        # VRT rebuild / broken original audit
        src_vrt=os.path.join(str(root),"mosaic",f"{safe_name(project_name)}_{safe_name(str(cfg.get('sensor') or 'SENSOR'))}_{year}_{str(cfg.get('method') or 'MEDIAN').upper()}_{int(round(float(cfg.get('scale') or resolution)))}M.vrt")
        # filename may use underscores exactly as package; discover if expected not found
        original_vrts=[x for x in (root/"mosaic").glob(f"*_{year}_*_*M.vrt") if "OBSCOUNT" not in x.name.upper()]; original_obs_vrts=list((root/"mosaic").glob(f"*_{year}_OBSCOUNT_*M.vrt"))
        original_spec=str(original_vrts[0]) if original_vrts else ""; original_obs=str(original_obs_vrts[0]) if original_obs_vrts else ""
        if original_spec and not self._source_vrt_valid(original_spec): self._flag("BROKEN_SOURCE_VRT","REVIEW","Original spectral VRT is non-portable/broken and will be rebuilt from final rasters.","MOSAIC")
        if original_obs and not self._source_vrt_valid(original_obs): self._flag("BROKEN_SOURCE_VRT","REVIEW","Original observation VRT is non-portable/broken and will be rebuilt from final rasters.","MOSAIC")
        spec_vrt=os.path.join(dirs["02_normalized_data"],f"source_spectral_{year}.vrt"); obs_vrt=os.path.join(dirs["02_normalized_data"],f"source_obscount_{year}.vrt")
        self._build_vrt(list(package["spectral"].values()),spec_vrt,NODATA_FLOAT,COMMON_BANDS); self._build_vrt(list(package["obscount"].values()),obs_vrt,0,("observation_count",))
        self._log("Portable local VRTs rebuilt from final rasters; intermediate temp/ not used.")

        # warp / normalized data
        analysis_token=safe_name(analysis_crs if analysis_crs.startswith("EPSG:") else "CUSTOM_CRS")
        spectral_norm=os.path.join(dirs["02_normalized_data"],f"spectral_mosaic_{year}_{analysis_token}_{int(resolution)}m.tif"); obs_norm=os.path.join(dirs["02_normalized_data"],f"observation_count_{year}_{analysis_token}_{int(resolution)}m.tif")
        spectral_norm=self._warp_spectral(spec_vrt,spectral_norm,analysis_srs,gpkg,resolution,overwrite,feedback); obs_norm=self._warp_obscount_aligned(obs_vrt,obs_norm,analysis_srs,gpkg,spectral_norm,overwrite)
        self._assert_raster_pair(spectral_norm,obs_norm)

        # indices, evidence, typology
        indices,idx_diag=self._write_indices(spectral_norm,obs_norm,dirs["03_indices"],year,self.parameterAsDouble(parameters,self.SAVI_L,context),cfg,overwrite,feedback)
        evidence=os.path.join(dirs["04_evidence"],f"07_observation_count_{year}.tif");
        if overwrite or not os.path.exists(evidence): shutil.copy2(obs_norm,evidence)
        evidence_class=os.path.join(dirs["04_evidence"],f"08_temporal_evidence_class_{year}.tif"); self._write_evidence(obs_norm,evidence_class,ev_thr,overwrite)
        typology=os.path.join(dirs["07_typology"],f"09_urban_spectral_typology_{year}.tif"); typology,typ_counts=self._write_typology(indices,evidence_class,typology,typo,overwrite)
        hotspot=os.path.join(dirs["07_typology"],f"10_descriptive_hotspot_{year}.tif"); self._write_hotspot(indices,evidence_class,hotspot,typo,overwrite)

        # statistics and temporal QA
        index_stats={n:self._numeric_stats(p) for n,p in indices.items()}; obs_stats=self._observation_stats(obs_norm); temporal=self._temporal_qa(package)
        write_csv(os.path.join(dirs["10_tables"],"index_statistics.csv"),[dict(index_name=n,**{k:v for k,v in s.items() if k!="histogram"}) for n,s in index_stats.items()])
        write_csv(os.path.join(dirs["10_tables"],"grid_qa.csv"),temporal["grid_rows"]); write_csv(os.path.join(dirs["10_tables"],"temporal_qa.csv"),[{"metric":"weighted_obs_mean","value":temporal["weighted_obs_mean"]},{"metric":"weighted_valid_pct","value":temporal["weighted_valid_pct"]},{"metric":"unique_scene_count","value":temporal["unique_scene_count"]},{"metric":"unique_included_scene_count","value":temporal["unique_included_scene_count"]}])
        package_audit={"project":project_name,"run_id":cfg.get("run_id"),"config_hash":cfg.get("config_hash"),"year":year,"source_sensor":cfg.get("sensor"),"source_sensor_label":package.get("sensor_label"),"source_scale_m":cfg.get("scale"),"source_crs":source_crs,"analysis_crs":analysis_crs,"final_grid_count":len(package["spectral"]),"spectral_band_schema":COMMON_BANDS,"source_scene_count":temporal["unique_scene_count"],"global_cloud_pass_count":temporal["global_cloud_pass_count"],"unique_included_scene_count":temporal["unique_included_scene_count"],"weighted_valid_pct":temporal["weighted_valid_pct"],"weighted_observation_mean":temporal["weighted_obs_mean"],"original_vrt_portable":bool(original_spec and self._source_vrt_valid(original_spec)),"temp_folder_used":False}
        atomic_json(os.path.join(dirs["01_input_audit"],"package_audit.json"),package_audit)
        if obs_stats["pct_ge10"]<75: self._flag("LOW_TEMPORAL_SUPPORT_CITYWIDE","REVIEW",f"Only {obs_stats['pct_ge10']:.2f}% valid pixels have >=10 observations.","EVIDENCE")
        for r in temporal["grid_rows"]:
            if r["months_represented"]<12: self._flag("TEMPORAL_GAPS", "REVIEW", f"{r['grid_id']} represents {r['months_represented']}/12 months; missing {r['missing_months']}", "TEMPORAL_QA")

        # source grid GPKG
        self._source_grid_layer(package["gpkg"],gpkg,analysis_srs,temporal["grid_rows"])

        # analytical grids
        primary=min(grid_sizes); primary_rows,grid_summary=self._create_analysis_grids(gpkg,aoi_analysis_geom,analysis_srs,spectral_norm,obs_norm,indices,grid_sizes,primary)
        write_csv(os.path.join(dirs["10_tables"],f"analysis_grid_{int(primary)}m.csv"),[{k:v for k,v in r.items() if not k.startswith('_')} for r in primary_rows])

        # optional zones
        zone_rows=[]; zone_layer=self.parameterAsVectorLayer(parameters,self.ZONES,context); zid=self.parameterAsString(parameters,self.ZONE_ID,context); zname=self.parameterAsString(parameters,self.ZONE_NAME,context)
        if zone_layer and zone_layer.isValid():
            qanalysis=QgsCoordinateReferenceSystem(analysis_crs) if analysis_crs.startswith("EPSG:") else QgsCoordinateReferenceSystem.fromWkt(analysis_srs.ExportToWkt())
            zgpkg=self._save_qgis_layer_to_gpkg(zone_layer,gpkg,"zones_input",qanalysis); zone_rows=self._zonal_polygons(zgpkg,"zones_input",gpkg,analysis_srs,spectral_norm,obs_norm,indices,zid,zname); write_csv(os.path.join(dirs["10_tables"],"zonal_statistics.csv"),[{k:v for k,v in r.items() if not k.startswith('_')} for r in zone_rows])
        else:
            self._log("No administrative zones supplied; analytical grids remain the primary zonal units.")
            # Keep a stable zonal_statistics layer contract by mirroring the primary analytical grid.
            zdefs=[("zone_id",ogr.OFTString,80),("zone_name",ogr.OFTString,160),("area_m2",ogr.OFTReal,0),("valid_n",ogr.OFTInteger64,0),("coverage",ogr.OFTReal,0),("obs_mean",ogr.OFTReal,0),("obs_med",ogr.OFTReal,0)]
            for n in INDEX_ORDER: zdefs += [(n.lower()+"_mean",ogr.OFTReal,0),(n.lower()+"_med",ogr.OFTReal,0),(n.lower()+"_std",ogr.OFTReal,0)]
            zrows=[]
            for r in primary_rows:
                zr={"zone_id":r.get("grid_id"),"zone_name":r.get("grid_id"),"area_m2":r.get("area_m2"),"valid_n":r.get("valid_n"),"coverage":r.get("coverage"),"obs_mean":r.get("obs_mean"),"obs_med":r.get("obs_med"),"_geometry":r.get("_geometry")}
                for n in INDEX_ORDER:
                    zr[n.lower()+"_mean"]=r.get(n.lower()+"_mean"); zr[n.lower()+"_med"]=r.get(n.lower()+"_med"); zr[n.lower()+"_std"]=r.get(n.lower()+"_std")
                zrows.append(zr)
            self._append_layer_from_ogr(gpkg,"zonal_statistics",zrows,analysis_srs,ogr.wkbUnknown,zdefs)
            zone_rows=zrows

        # urban reference and gradient
        qanalysis=QgsCoordinateReferenceSystem(analysis_crs) if analysis_crs.startswith("EPSG:") else QgsCoordinateReferenceSystem.fromWkt(analysis_srs.ExportToWkt()); core_layer=self.parameterAsVectorLayer(parameters,self.CORE,context); core=self._manual_core_point(core_layer,qanalysis) if core_layer else None
        if core is None:
            core=self._auto_core_point(indices,obs_norm,typo); self._flag("AUTO_DERIVED_URBAN_REFERENCE","REVIEW","Urban reference derived from combined NDBI+BSI+inverse-NDVI high-score pixels, excluding strong water signal; not an authoritative city-center definition.","GRADIENT")
        gradient_rows=self._gradient(gpkg,aoi_analysis_geom,analysis_srs,core,gradients,indices,obs_norm); gradient_plain=[{k:v for k,v in r.items() if not k.startswith('_')} for r in gradient_rows]; write_csv(os.path.join(dirs["10_tables"],"urban_gradient.csv"),gradient_plain); write_csv(os.path.join(dirs["06_gradient"],"urban_gradient.csv"),gradient_plain)

        # categorical vector layers
        self._polygonize_categorical(typology,gpkg,"spectral_typology",analysis_srs,{1:"VEGETATED_DOMINANT",2:"BUILT_UP_SPECTRAL_DOMINANT",3:"MIXED_URBAN_VEGETATION",4:"WATER_WET_SURFACE",5:"BARE_DRY_SPECTRAL_TENDENCY",6:"UNCERTAIN_MIXED",7:"INSUFFICIENT_EVIDENCE"})
        self._polygonize_categorical(evidence_class,gpkg,"evidence_quality",analysis_srs,{1:"INSUFFICIENT",2:"LOW",3:"MODERATE",4:"HIGH"})
        sensitivity=self._typology_sensitivity(indices,evidence_class,typo); write_csv(os.path.join(dirs["10_tables"],"typology_sensitivity.csv"),sensitivity)
        built_sens=[float(r.get("sample_pct") or 0.0) for r in sensitivity if int(r.get("class_id") or 0)==2]
        if built_sens and (max(built_sens)-min(built_sens)) >= 5.0:
            self._flag("TYPOLOGY_HIGH_THRESHOLD_SENSITIVITY","REVIEW",f"Built-up spectral class varies by {max(built_sens)-min(built_sens):.2f} percentage points across the ±0.05 sensitivity test; typology is exploratory and threshold-dependent.","TYPOLOGY")
        self._write_qa_layer(gpkg)

        # typology summary
        classnames={1:"VEGETATED_DOMINANT",2:"BUILT_UP_SPECTRAL_DOMINANT",3:"MIXED_URBAN_VEGETATION",4:"WATER_WET_SURFACE",5:"BARE_DRY_SPECTRAL_TENDENCY",6:"UNCERTAIN_MIXED",7:"INSUFFICIENT_EVIDENCE"}; denom=sum(v for k,v in typ_counts.items() if k>0); typ_summary=[{"class_id":k,"class_name":classnames.get(k,"UNKNOWN"),"pixel_n":v,"pct":pct(v,denom)} for k,v in sorted(typ_counts.items()) if k>0]
        write_csv(os.path.join(dirs["10_tables"],"typology.csv"),typ_summary)

        # maps
        maps={}
        if self.parameterAsBool(parameters,self.MAPS,context):
            map_specs=[("True Color Composite",spectral_norm,"true","01_true_color.png",None),("False Color Composite",spectral_norm,"false","02_false_color.png",None),("NDVI",indices["NDVI"],"ndvi","03_ndvi.png",None),("NDBI",indices["NDBI"],"ndbi","04_ndbi.png",None),("MNDWI",indices["MNDWI"],"water","05_mndwi.png",None),("SAVI",indices["SAVI"],"ndvi","06_savi.png",None),("Observation Count",obs_norm,"obs","07_observation_count.png",None),("Temporal Evidence Quality",evidence_class,"evidence","08_temporal_evidence.png",None),("Urban Spectral Typology",typology,"typology","09_urban_spectral_typology.png",None),("Urban–Regional Gradient","","gradient","10_urban_regional_gradient.png","urban_gradient")]
            for title,rp,rk,fn,vl in map_specs:
                op=os.path.join(dirs["08_maps"],fn)
                if self._render_map(rp,gpkg,op,f"{title} — {project_name} {year}",rk,vl): maps[title]=op

        # charts
        labels=[r["grid_id"] for r in temporal["grid_rows"]]; charts=[self._svg_bar(labels,[r["obs_mean"] for r in temporal["grid_rows"]],"Mean observation count per source grid"),self._svg_bar(labels,[r["scene_included"] for r in temporal["grid_rows"]],"Scenes included per source grid")]
        months=[f"{i:02d}" for i in range(1,13)]; charts.append(self._svg_bar(months,[fint(temporal["included_unique_month_counts"].get(str(i)),0) for i in range(1,13)],"Unique included source scenes by month"))
        x,y=self._paired_sample(indices["NDVI"],indices["NDBI"]); scatter=self._svg_scatter_density(x,y,"NDVI vs NDBI sampled density")
        gradient_svg=self._svg_line([f"{int(r['from_m'])}-{int(r['to_m'])}m" for r in gradient_rows],[("NDVI",[r.get("ndvi_mean") for r in gradient_rows]),("NDBI",[r.get("ndbi_mean") for r in gradient_rows]),("MNDWI",[r.get("mndwi_mean") for r in gradient_rows])],"Urban–regional spectral gradient")
        chart_files=[]
        for i,svg in enumerate(charts,1):
            cp=os.path.join(dirs["09_charts"],f"chart_{i:02d}.svg"); atomic_write_text(cp,svg); chart_files.append(cp)
        atomic_write_text(os.path.join(dirs["09_charts"],"chart_04_ndvi_ndbi_density.svg"),scatter)
        atomic_write_text(os.path.join(dirs["09_charts"],"chart_05_urban_gradient.svg"),gradient_svg)
        write_csv(os.path.join(dirs["10_tables"],"qa_flags.csv"),self._qa_flags)

        # Refresh QA layer after map/chart generation because those stages can add review flags.
        self._write_qa_layer(gpkg)

        # vector planning outputs — full Landsat/Sentinel package mode
        vector_gpkg,vector_rows=self._generate_vector_planning_outputs(
            gpkg,dirs["15_vector_outputs"],indices,evidence_class,typology,hotspot,analysis_srs,year,
            package.get("sensor_label") or _sensor_label(cfg),
            self.parameterAsEnum(parameters,self.VECTOR_MODE,context),
            self.parameterAsDouble(parameters,self.VECTOR_MIN_AREA,context),
            self.parameterAsBool(parameters,self.KEEP_VECTOR_CLASS_RASTERS,context),overwrite)
        if vector_gpkg:
            self._log(f"Vector planning outputs created: {vector_gpkg}")

        # xlsx
        xlsx=os.path.join(dirs["10_tables"],f"PWK_{safe_name(project_name)}_Urban_Spatial_Analytics_{year}.xlsx")
        sheets={"README":[{"tool":TOOL_NAME,"version":TOOL_VERSION,"author":AUTHOR_NAME,"scientific_caution":"Spectral proxies are not land-use ground truth; one-year composite is not change detection."}],"RUN_SUMMARY":[{"project":project_name,"year":year,"analysis_crs":analysis_crs,"aoi_km2":aoi_analysis_area/1e6,"analysis_config_hash":run_hash}],"SOURCE_QA":source_records,"SCENE_SUMMARY":[{"unique_scenes":temporal["unique_scene_count"],"global_cloud_pass":temporal["global_cloud_pass_count"],"unique_included":temporal["unique_included_scene_count"],"catalog_sensor_counts":temporal["sensor_catalog_counts"],"included_sensor_counts":temporal["included_sensor_counts"]}],"TEMPORAL_QA":[{"month":m,"unique_included_scenes":fint(temporal["included_unique_month_counts"].get(str(int(m))),0)} for m in months],"GRID_QA":temporal["grid_rows"],"INDEX_STATISTICS":[dict(index=n,**{k:v for k,v in s.items() if k!="histogram"}) for n,s in index_stats.items()],"ZONAL_STATISTICS":[{k:v for k,v in r.items() if not k.startswith('_')} for r in (zone_rows or primary_rows)],"EVIDENCE_QUALITY":[obs_stats],"URBAN_GRADIENT":[{k:v for k,v in r.items() if not k.startswith('_')} for r in gradient_rows],"TYPOLOGY":typ_summary,"VECTOR_OUTPUTS":vector_rows,"QA_FLAGS":self._qa_flags,"PROVENANCE":[run_cfg]}
        if self.parameterAsBool(parameters,self.XLSX,context): self._write_xlsx(xlsx,sheets)
        else: xlsx=""

        # metadata, report, inventory
        sensor_label=package.get("sensor_label") or _sensor_label(cfg)
        source_collections=package.get("source_collections") or _source_collections(cfg)
        provenance={"source_root":str(root),"source_run_id":cfg.get("run_id"),"source_config_hash":cfg.get("config_hash"),"source_tool":cfg.get("tool"),"source_version":cfg.get("version"),"source_sensor":cfg.get("sensor"),"source_sensor_label":sensor_label,"source_collections":source_collections,"composite_method":cfg.get("method"),"temporal_mode":cfg.get("temporal_mode"),"raw_source_immutable":True,"analysis_tool_version":TOOL_VERSION,"plugin_author":AUTHOR_NAME}
        atomic_json(os.path.join(dirs["12_metadata"],"provenance.json"),provenance)
        qa_summary={"status":"PASS" if not self._qa_flags else "REVIEW","flag_count":len(self._qa_flags),"flags":self._qa_flags}; atomic_json(os.path.join(dirs["12_metadata"],"qa_summary.json"),qa_summary)
        dataset_summary={"project":project_name,"year":year,"sensor":sensor_label,"sensor_code":cfg.get("sensor"),"composite":f"MULTITEMPORAL {str(cfg.get('method') or 'MEDIAN').upper()}","source_grid_count":len(package["spectral"]),"source_resolution_m":cfg.get("scale"),"analysis_resolution_m":resolution,"source_crs":source_crs,"analysis_crs":analysis_crs,"observation_support":"TRUE_OBSERVATION_COUNT"}
        # initial inventory before HTML
        inventory=self._inventory(analysis_root)
        html_path=os.path.join(dirs["11_report"],f"PWK_{safe_name(project_name)}_Urban_Spatial_Analytics_{year}.html")
        self._write_html(html_path,{"project":project_name,"year":year,"analysis_crs":analysis_crs,"aoi_area_km2":aoi_analysis_area/1e6,"temporal":temporal,"obs_stats":obs_stats,"dataset_summary":dataset_summary,"provenance":provenance,"crs_audit":crs_audit,"qa_flags":self._qa_flags,"index_stats":index_stats,"gradient_rows":gradient_rows,"typology_summary":typ_summary,"maps":maps,"charts":charts,"scatter_svg":scatter,"gradient_svg":gradient_svg,"output_inventory":inventory,"vector_outputs":vector_rows,"vector_gpkg":vector_gpkg})
        # Complete the textual/event log before generating checksums so the
        # recorded hashes describe the final, immutable log content.
        self._log(f"Completed in {time.time()-start:.1f}s. QA status={qa_summary['status']}")
        write_csv(os.path.join(dirs["13_logs"],"event_log.csv"),self._log_rows)
        inventory=self._inventory(analysis_root); write_csv(os.path.join(dirs["12_metadata"],"output_manifest.csv"),inventory); write_csv(os.path.join(dirs["12_metadata"],"checksums.csv"),[{"relative_path":r["relative_path"],"sha256":r["sha256"]} for r in inventory]); atomic_json(os.path.join(dirs["12_metadata"],"analysis_manifest.json"),{"analysis_config_hash":run_hash,"generated_utc":utc_now(),"outputs":inventory,"grid_summary":grid_summary,"index_diagnostics":idx_diag,"runtime_seconds":time.time()-start})
        final_zip=""
        if self.parameterAsBool(parameters,self.ZIP_FINAL,context):
            final_zip=os.path.join(dirs["14_final_package"],f"PWK_{safe_name(project_name)}_Urban_Spatial_Analytics_{year}_FINAL.zip"); self._zip_tree(analysis_root,final_zip)
            atomic_write_text(final_zip+".sha256.txt",sha256_file(final_zip)+"  "+os.path.basename(final_zip)+"\n")
        # autoload
        if self.parameterAsBool(parameters,self.AUTOLOAD,context):
            try:
                for n in ["NDVI","NDBI","MNDWI"]: QgsProject.instance().addMapLayer(QgsRasterLayer(indices[n],f"{n} {year}"))
                QgsProject.instance().addMapLayer(QgsRasterLayer(typology,f"Urban Spectral Typology {year}"))
                QgsProject.instance().addMapLayer(QgsVectorLayer(f"{gpkg}|layername=analysis_grid",f"Analysis Grid {int(primary)}m","ogr"))
            except Exception as e: self._flag("AUTOLOAD_FAILED","REVIEW",str(e),"FINAL")
        return {self.OUT_FOLDER:analysis_root,self.OUT_HTML:html_path,self.OUT_GPKG:gpkg,self.OUT_XLSX:xlsx,self.OUT_ZIP:final_zip,self.OUT_VECTOR_GPKG:vector_gpkg}
