# -*- coding: utf-8 -*-
"""P04 — Agricultural Commodity Evidence Screening & Proxy Validation.

Experimental v1.1.x algorithm. This module intentionally distinguishes
multi-source proxy evidence from independently validated crop/commodity truth.
It can run without local field samples, but it never reports proxy agreement as
pixel-level classification accuracy.
"""
from __future__ import annotations

import logging as _geoplan_logging
import csv
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import traceback
from datetime import datetime, timezone

try:
    import requests
except Exception:
    requests = None
try:
    import numpy as np
except Exception:
    np = None
try:
    from osgeo import gdal, ogr, osr
except Exception:
    gdal = ogr = osr = None

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterCrs,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterField,
    QgsProcessingParameterFolderDestination,
    QgsProcessingParameterFile,
    QgsProcessingParameterNumber,
    QgsProcessingParameterString,
    QgsProcessingOutputFile,
    QgsProcessingOutputFolder,
    QgsProject,
    QgsRasterLayer,
    Qgis,
)

TOOL_ID = "p04_agricultural_commodity_evidence"
TOOL_NAME = "P04 — Agricultural Commodity Evidence Screening & Proxy Validation"
TOOL_VERSION = "0.2.0-alpha2-quick1"
NODATA = -9999.0
SCALE = 10
MAX_TILE_PIXELS = 640

CLASS_NAMES = {
    0: "REVIEW_UNCLASSIFIED",
    1: "PALM_PROXY",
    2: "RUBBER_PROXY",
    3: "MAIZE_PROXY",
    4: "OTHER_TEMPORARY_CROP_PROXY",
    5: "MULTISOURCE_CONFLICT",
}
FDP_YEARS = [2018, 2020, 2022, 2024]
FDP_YEAR_LABELS = [str(x) for x in FDP_YEARS]
VALIDATION_CLASSES = {
    "PALM": 1, "OIL_PALM": 1, "KELAPA_SAWIT": 1, "SAWIT": 1,
    "RUBBER": 2, "KARET": 2,
    "MAIZE": 3, "CORN": 3, "JAGUNG": 3,
    "OTHER_TEMPORARY_CROP": 4, "TEMPORARY_CROP": 4, "OTHER_CROP": 4,
}
BAND_NAMES = [
    "class_code",
    "evidence_score_0_100",
    "source_support_count",
    "conflict_flag",
    "palm_probability_0_100",
    "rubber_probability_0_100",
    "maize_confidence_0_100",
    "temporary_crop_confidence_0_100",
    "dynamicworld_crops_mean_0_100",
    "ndvi_p50",
    "ndvi_amplitude",
    "s1_vh_minus_vv_p50_db",
]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe(s):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(s or "").strip()).strip("_") or "AREA"


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False, default=str)
    os.replace(tmp, path)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _union_source(src):
    """Repair AOI input polygons and union without modifying source files."""
    from qgis.core import QgsWkbTypes
    polys = []
    for feat in src.getFeatures():
        geom = feat.geometry()
        if not geom or geom.isEmpty():
            continue
        geom = QgsGeometry(geom)
        if not geom.isGeosValid():
            geom = geom.makeValid()
        if geom.isEmpty():
            continue
        if QgsWkbTypes.geometryType(geom.wkbType()) == QgsWkbTypes.PolygonGeometry:
            polys.append(geom)
        else:
            for item in geom.asGeometryCollection():
                if not item.isEmpty() and QgsWkbTypes.geometryType(item.wkbType()) == QgsWkbTypes.PolygonGeometry:
                    polys.append(item)
    if not polys:
        raise QgsProcessingException('The AOI has no repairable polygon geometry.')
    result = QgsGeometry.unaryUnion(polys)
    if result.isEmpty():
        raise QgsProcessingException('Failed to merge AOI geometries.')
    if not result.isGeosValid():
        result = result.makeValid()
    return result


def _transform_geom(geom, src_crs, dst_crs):
    out = QgsGeometry(geom)
    if src_crs != dst_crs:
        out.transform(QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()))
    return out


def _ee_geom(ee, geom_wgs84):
    """Convert a QGIS AOI to a polygonal EE geometry; never pass GeometryCollection."""
    from qgis.core import QgsWkbTypes

    if geom_wgs84.isEmpty():
        raise QgsProcessingException("The AOI is empty. Check the boundary layer.")
    if not geom_wgs84.isGeosValid():
        geom_wgs84 = geom_wgs84.makeValid()
    polygons = []

    def collect(g):
        if g.isEmpty():
            return
        if QgsWkbTypes.geometryType(g.wkbType()) == QgsWkbTypes.PolygonGeometry:
            pieces = g.asMultiPolygon() if g.isMultipart() else [g.asPolygon()]
            for poly in pieces:
                if poly and poly[0] and len(poly[0]) >= 4:
                    coords = [[[float(pt.x()), float(pt.y())] for pt in ring]
                              for ring in poly if len(ring) >= 4]
                    if coords:
                        polygons.append(coords)
        elif QgsWkbTypes.isMultiType(g.wkbType()) or QgsWkbTypes.flatType(g.wkbType()) == QgsWkbTypes.GeometryCollection:
            for sub in g.asGeometryCollection():
                collect(sub)

    collect(geom_wgs84)
    if not polygons:
        raise QgsProcessingException(
            "The AOI has no usable polygons. Run Fix Geometries "
            "and save the result as a GeoPackage before running P04.")
    # Explicit MultiPolygon prevents invalid GeoJSON GeometryCollection errors.
    return ee.Geometry.MultiPolygon(polygons, proj="EPSG:4326", geodesic=False)


def _snap_floor(v, step):
    return math.floor(v / step) * step


def _snap_ceil(v, step):
    return math.ceil(v / step) * step


def _download_tile(image, out_path, crs_authid, x0, y1, width, height, scale, attempts=3):
    if requests is None:
        raise QgsProcessingException("Python package 'requests' is required for P04 Earth Engine downloads.")
    transform = [float(scale), 0.0, float(x0), 0.0, -float(scale), float(y1)]
    last = None
    for attempt in range(1, attempts + 1):
        try:
            url = image.getDownloadURL({
                "name": os.path.splitext(os.path.basename(out_path))[0],
                "crs": crs_authid,
                "crs_transform": transform,
                "dimensions": [int(width), int(height)],
                "format": "GEO_TIFF",
                "filePerBand": False,
            })
            with requests.get(url, stream=True, timeout=(30, 600)) as r:
                r.raise_for_status()
                tmp = out_path + ".part"
                with open(tmp, "wb") as f:
                    for block in r.iter_content(chunk_size=1024 * 1024):
                        if block:
                            f.write(block)
                os.replace(tmp, out_path)
            return
        except Exception as exc:
            last = exc
            for p in (out_path, out_path + ".part"):
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 229); fallback retained")
    raise QgsProcessingException(f"Earth Engine tile download failed after {attempts} attempts: {last}")


def _summarize_classes(raster_path):
    ds = gdal.Open(raster_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError("Cannot open final P04 raster for summary.")
    band = ds.GetRasterBand(1)
    gt = ds.GetGeoTransform()
    pixel_ha = abs(gt[1] * gt[5]) / 10000.0
    counts = {k: 0 for k in CLASS_NAMES}
    bx, by = band.GetBlockSize()
    bx = max(1, bx); by = max(1, by)
    for y in range(0, ds.RasterYSize, by):
        h = min(by, ds.RasterYSize - y)
        for x in range(0, ds.RasterXSize, bx):
            w = min(bx, ds.RasterXSize - x)
            arr = band.ReadAsArray(x, y, w, h)
            if arr is None:
                continue
            for code in counts:
                counts[code] += int(np.count_nonzero(arr == code))
    ds = None
    return [
        {"class_code": code, "class_name": CLASS_NAMES[code], "pixel_count": n, "area_ha": round(n * pixel_ha, 4)}
        for code, n in counts.items()
    ]


def _validate_samples(sample_source, field_name, raster_path, raster_crs):
    """Point/point-on-surface validation. Returns rows and metrics.

    This is intentionally optional and independent. Polygon references are sampled
    at pointOnSurface in alpha1; parcel-majority validation is a later milestone.
    """
    if sample_source is None or not field_name:
        return [], {"status": "NOT_PROVIDED", "n": 0}
    lyr = QgsRasterLayer(raster_path, "p04_validation_raster")
    if not lyr.isValid():
        return [], {"status": "RASTER_INVALID", "n": 0}
    provider = lyr.dataProvider()
    tr = QgsCoordinateTransform(sample_source.sourceCrs(), raster_crs, QgsProject.instance())
    rows = []
    matrix = {(a, b): 0 for a in range(1, 5) for b in range(0, 6)}
    usable = 0; correct = 0
    for feat in sample_source.getFeatures():
        raw = str(feat[field_name] if field_name in feat.fields().names() else "").strip().upper()
        raw = re.sub(r"[^A-Z0-9]+", "_", raw).strip("_")
        expected = VALIDATION_CLASSES.get(raw)
        if expected is None:
            continue
        geom = feat.geometry()
        if not geom or geom.isEmpty():
            continue
        pt_geom = geom if geom.type() == Qgis.GeometryType.Point else geom.pointOnSurface()
        try:
            pt_geom.transform(tr)
            pt = pt_geom.asPoint()
            value, ok = provider.sample(pt, 1)
        except Exception:
            ok = False; value = None
        predicted = int(round(value)) if ok and value is not None and value > -1000 else -1
        if predicted >= 0:
            usable += 1
            if predicted == expected:
                correct += 1
            if (expected, predicted) in matrix:
                matrix[(expected, predicted)] += 1
        rows.append({
            "feature_id": feat.id(), "reference_raw": raw, "reference_code": expected,
            "predicted_code": predicted, "predicted_name": CLASS_NAMES.get(predicted, "NODATA"),
            "match": 1 if predicted == expected else 0,
        })
    metrics = {
        "status": "OK" if usable else "NO_USABLE_SAMPLES",
        "n": usable,
        "correct": correct,
        "point_or_point_on_surface_accuracy": round(correct / usable, 4) if usable else None,
        "caution": "Alpha1 sample validation uses point or point-on-surface, not parcel-majority area validation.",
    }
    for ref in range(1, 5):
        tp = matrix.get((ref, ref), 0)
        ref_total = sum(matrix.get((ref, pred), 0) for pred in range(0, 6))
        pred_total = sum(matrix.get((r, ref), 0) for r in range(1, 5))
        recall = tp / ref_total if ref_total else None
        precision = tp / pred_total if pred_total else None
        f1 = (2 * precision * recall / (precision + recall)) if precision is not None and recall is not None and (precision + recall) else None
        metrics[f"class_{ref}_precision"] = round(precision, 4) if precision is not None else None
        metrics[f"class_{ref}_recall"] = round(recall, 4) if recall is not None else None
        metrics[f"class_{ref}_f1"] = round(f1, 4) if f1 is not None else None
    return rows, metrics


def _zonal_class_summary(zone_source, zone_id_field, zone_name_field, raster_path, raster_crs):
    """Rasterize polygon zones once and count categorical class pixels by zone."""
    if zone_source is None or not zone_id_field:
        return []
    rds = gdal.Open(raster_path, gdal.GA_ReadOnly)
    if rds is None:
        raise RuntimeError("Cannot open P04 raster for zonal summary.")
    class_band = rds.GetRasterBand(1)
    gt = rds.GetGeoTransform()
    pixel_ha = abs(gt[1] * gt[5]) / 10000.0

    zds = gdal.GetDriverByName("MEM").Create("", rds.RasterXSize, rds.RasterYSize, 1, gdal.GDT_Int32)
    zds.SetGeoTransform(gt)
    zds.SetProjection(rds.GetProjection())
    zband = zds.GetRasterBand(1)
    zband.Fill(0)

    vdrv = ogr.GetDriverByName("Memory")
    vds = vdrv.CreateDataSource("p04_zones")
    srs = osr.SpatialReference()
    srs.ImportFromWkt(rds.GetProjection())
    vlyr = vds.CreateLayer("zones", srs=srs, geom_type=ogr.wkbUnknown)
    vlyr.CreateField(ogr.FieldDefn("zidx", ogr.OFTInteger))
    defn = vlyr.GetLayerDefn()
    tr = QgsCoordinateTransform(zone_source.sourceCrs(), raster_crs, QgsProject.instance())
    zone_meta = {}
    zidx = 0
    field_names = zone_source.fields().names()
    for feat in zone_source.getFeatures():
        geom = feat.geometry()
        if not geom or geom.isEmpty():
            continue
        geom = QgsGeometry(geom)
        geom.transform(tr)
        og = ogr.CreateGeometryFromWkb(bytes(geom.asWkb()))
        if og is None:
            continue
        zidx += 1
        of = ogr.Feature(defn)
        of.SetField("zidx", zidx)
        of.SetGeometry(og)
        vlyr.CreateFeature(of)
        of = None
        zid = str(feat[zone_id_field]) if zone_id_field in field_names else str(zidx)
        zname = str(feat[zone_name_field]) if zone_name_field and zone_name_field in field_names else zid
        zone_meta[zidx] = (zid, zname)
    if not zone_meta:
        return []
    err = gdal.RasterizeLayer(zds, [1], vlyr, options=["ATTRIBUTE=zidx"])
    if err != 0:
        raise RuntimeError("GDAL RasterizeLayer failed for P04 zones.")

    counts = {}
    bx, by = class_band.GetBlockSize()
    bx = max(1, bx); by = max(1, by)
    for y in range(0, rds.RasterYSize, by):
        h = min(by, rds.RasterYSize - y)
        for x in range(0, rds.RasterXSize, bx):
            w = min(bx, rds.RasterXSize - x)
            ca = class_band.ReadAsArray(x, y, w, h)
            za = zband.ReadAsArray(x, y, w, h)
            if ca is None or za is None:
                continue
            valid = (za > 0) & (ca >= 0) & (ca <= 5)
            if not np.any(valid):
                continue
            pair = za[valid].astype(np.int64) * 10 + ca[valid].astype(np.int64)
            keys, vals = np.unique(pair, return_counts=True)
            for k, n in zip(keys.tolist(), vals.tolist()):
                zi = int(k // 10); code = int(k % 10)
                counts[(zi, code)] = counts.get((zi, code), 0) + int(n)
    rows = []
    for zi, (zid, zname) in zone_meta.items():
        for code in range(0, 6):
            n = counts.get((zi, code), 0)
            rows.append({"zone_id": zid, "zone_name": zname, "class_code": code,
                         "class_name": CLASS_NAMES[code], "pixel_count": n,
                         "area_ha": round(n * pixel_ha, 4)})
    rds = None; zds = None; vds = None
    return rows


def _official_consistency(stats_path, zonal_rows, analysis_year, fdp_year):
    if not stats_path or not os.path.exists(stats_path) or not zonal_rows:
        return []
    pred = {(str(r["zone_id"]), int(r["class_code"])): float(r["area_ha"]) for r in zonal_rows}
    out = []
    with open(stats_path, "r", encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        headers = {h.strip() for h in (rd.fieldnames or [])}
        required = {"zone_id", "commodity_code", "official_area_ha"}
        if not required.issubset(headers):
            raise QgsProcessingException("Official statistics CSV requires columns: zone_id, commodity_code, official_area_ha. Optional: year, official_production, source_agency, source_url_or_document.")
        for row in rd:
            zid = str(row.get("zone_id", "")).strip()
            code_raw = re.sub(r"[^A-Z0-9]+", "_", str(row.get("commodity_code", "")).upper()).strip("_")
            code = VALIDATION_CLASSES.get(code_raw)
            if not zid or code is None:
                continue
            try:
                official = float(str(row.get("official_area_ha", "")).replace(",", "."))
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 425); fallback retained"); continue
            model = pred.get((zid, code), 0.0)
            diff = model - official
            pct = (diff / official * 100.0) if official > 0 else None
            ap = abs(pct) if pct is not None else None
            if ap is None:
                grade = "NO_DENOMINATOR"
            elif ap <= 5:
                grade = "VERY_HIGH"
            elif ap <= 10:
                grade = "HIGH"
            elif ap <= 20:
                grade = "MODERATE"
            else:
                grade = "LOW_REVIEW"
            proxy_year = fdp_year if code in (1, 2) else 2021
            oy_raw = str(row.get("year", "")).strip()
            try:
                official_year = int(oy_raw) if oy_raw else analysis_year
            except Exception:
                official_year = analysis_year
            year_mismatch = official_year != proxy_year
            out.append({
                "zone_id": zid,
                "commodity_code": code_raw,
                "class_code": code,
                "proxy_year": proxy_year,
                "official_year": official_year,
                "year_mismatch": 1 if year_mismatch else 0,
                "model_proxy_area_ha": round(model, 4),
                "official_area_ha": round(official, 4),
                "difference_ha": round(diff, 4),
                "difference_pct": round(pct, 3) if pct is not None else "",
                "aggregate_consistency_grade": grade,
                "review_required": 1 if (year_mismatch or grade in ("LOW_REVIEW", "NO_DENOMINATOR")) else 0,
                "official_production": row.get("official_production", ""),
                "source_agency": row.get("source_agency", ""),
                "source_url_or_document": row.get("source_url_or_document", ""),
                "interpretation": "Aggregate area consistency only; not pixel-level accuracy.",
            })
    return out


class PWKGEEAgriculturalCommodityEvidence(QgsProcessingAlgorithm):
    AOI = "AOI"
    PROJECT = "PROJECT_NAME"
    YEAR = "ANALYSIS_YEAR"
    FDP_YEAR = "FDP_PROXY_YEAR"
    EEPROJECT = "EE_CLOUD_PROJECT"
    CRS = "OUTPUT_CRS"
    PALM_T = "PALM_PROBABILITY_THRESHOLD"
    RUBBER_T = "RUBBER_PROBABILITY_THRESHOLD"
    WC_T = "WORLDCEREAL_CONFIDENCE_THRESHOLD"
    REF = "REFERENCE_SAMPLES"
    REF_FIELD = "REFERENCE_CLASS_FIELD"
    ZONES = "VALIDATION_ZONES"
    ZONE_ID = "ZONE_ID_FIELD"
    ZONE_NAME = "ZONE_NAME_FIELD"
    OFFICIAL = "OFFICIAL_STATISTICS_CSV"
    AUTOLOAD = "AUTO_LOAD"
    OUT = "OUTPUT_FOLDER"

    OUT_FOLDER = "ANALYSIS_FOLDER"
    OUT_RASTER = "EVIDENCE_RASTER"
    OUT_SUMMARY = "CLASS_SUMMARY_CSV"
    OUT_VALIDATION = "VALIDATION_CSV"
    OUT_ZONAL = "ZONAL_CLASS_SUMMARY_CSV"
    OUT_CONSISTENCY = "OFFICIAL_CONSISTENCY_CSV"
    OUT_REPORT = "HTML_REPORT"

    def name(self):
        return TOOL_ID

    def displayName(self):
        return TOOL_NAME

    def group(self):
        return "P04 — Agricultural Commodity & Regional Development"

    def groupId(self):
        return "pwk_gee_agricultural_commodity_regional_development"

    def createInstance(self):
        return PWKGEEAgriculturalCommodityEvidence()

    def flags(self):
        return super().flags() | QgsProcessingAlgorithm.FlagNoThreading

    def shortHelpString(self):
        return (
            "Experimental multi-source commodity evidence screening. Uses ESA WorldCereal 2021 "
            "temporary-crop/maize products, Forest Data Partnership 2026a palm and rubber probability "
            "models, Dynamic World crop probability, and Sentinel-2/Sentinel-1 temporal metrics. "
            "Local field samples are OPTIONAL and are used only for independent validation in this experimental implementation. "
            "Outputs are proxy evidence with provenance/conflict flags; they are not an official commodity inventory."
        )

    def initAlgorithm(self, config=None):
        default_year = min(datetime.now().year - 1, 2024)
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.AOI, "1. Analysis boundary (AOI)", [QgsProcessing.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterString(
            self.PROJECT, "2. Project name", defaultValue="P04_COMMODITY_EVIDENCE"))
        self.addParameter(QgsProcessingParameterNumber(
            self.YEAR, "3. Analysis year (a complete year is recommended)", QgsProcessingParameterNumber.Integer,
            defaultValue=2025, minValue=2018, maxValue=2100))
        self.addParameter(QgsProcessingParameterEnum(
            self.FDP_YEAR, "Forest Data Partnership palm/rubber proxy year", FDP_YEAR_LABELS,
            defaultValue=3))
        self.addParameter(QgsProcessingParameterString(
            self.EEPROJECT, "4. Google Earth Engine project ID", defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterCrs(
            self.CRS, "Output projected CRS (metres)", defaultValue=QgsProject.instance().crs()))
        self.addParameter(QgsProcessingParameterNumber(
            self.PALM_T, "Palm proxy probability threshold", QgsProcessingParameterNumber.Double,
            defaultValue=0.60, minValue=0.0, maxValue=1.0))
        self.addParameter(QgsProcessingParameterNumber(
            self.RUBBER_T, "Rubber proxy probability threshold", QgsProcessingParameterNumber.Double,
            defaultValue=0.60, minValue=0.0, maxValue=1.0))
        self.addParameter(QgsProcessingParameterNumber(
            self.WC_T, "WorldCereal confidence threshold (0–100)", QgsProcessingParameterNumber.Double,
            defaultValue=80.0, minValue=0.0, maxValue=100.0))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.REF, "Advanced (optional): Verified field samples, NOT the AOI boundary",
            [QgsProcessing.TypeVectorPoint, QgsProcessing.TypeVectorPolygon], optional=True))
        ref_field = QgsProcessingParameterField(
            self.REF_FIELD,
            "Optional reference commodity field (PALM/RUBBER/MAIZE/OTHER_TEMPORARY_CROP)",
            parentLayerParameterName=self.REF,
            optional=True,
        )
        self.addParameter(ref_field)
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.ZONES, "Advanced (optional): Statistical zones, e.g. planning districts or blocks",
            [QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterField(
            self.ZONE_ID, "Zone ID field", parentLayerParameterName=self.ZONES, optional=True))
        self.addParameter(QgsProcessingParameterField(
            self.ZONE_NAME, "Zone name field (optional)", parentLayerParameterName=self.ZONES, optional=True))
        self.addParameter(QgsProcessingParameterFile(
            self.OFFICIAL, "Optional official statistics CSV (zone_id, commodity_code, official_area_ha, ...)",
            behavior=QgsProcessingParameterFile.File, fileFilter="CSV (*.csv)", optional=True))
        self.addParameter(QgsProcessingParameterBoolean(
            self.AUTOLOAD, "Auto-load commodity evidence raster", defaultValue=True))
        self.addParameter(QgsProcessingParameterFolderDestination(self.OUT, "5. P04 output folder"))
        self.addOutput(QgsProcessingOutputFolder(self.OUT_FOLDER, "P04 analysis folder"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_RASTER, "Commodity evidence raster"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_SUMMARY, "Class area summary CSV"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_VALIDATION, "Optional local validation CSV"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_ZONAL, "Optional zonal class-area summary CSV"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_CONSISTENCY, "Optional official-statistics consistency CSV"))
        self.addOutput(QgsProcessingOutputFile(self.OUT_REPORT, "HTML evidence report"))

    def processAlgorithm(self, p, context, feedback):
        if gdal is None or np is None or requests is None:
            raise QgsProcessingException("P04 requires GDAL, NumPy and requests in the QGIS Python environment.")
        try:
            import ee
        except Exception as exc:
            raise QgsProcessingException("P04 requires earthengine-api. Install/enable it in the QGIS Python environment. " + str(exc))

        src = self.parameterAsSource(p, self.AOI, context)
        if src is None:
            raise QgsProcessingException("AOI is required.")
        out_crs = self.parameterAsCrs(p, self.CRS, context)
        if (not out_crs.isValid() or out_crs.isGeographic() or
                out_crs.mapUnits() != Qgis.DistanceUnit.Meters or not out_crs.authid()):
            raise QgsProcessingException("Output CRS must be a projected metre CRS with authority ID, e.g. EPSG:32750.")

        project = _safe(self.parameterAsString(p, self.PROJECT, context))
        year = self.parameterAsInt(p, self.YEAR, context)
        fdp_year = FDP_YEARS[self.parameterAsEnum(p, self.FDP_YEAR, context)]
        palm_t = self.parameterAsDouble(p, self.PALM_T, context)
        rubber_t = self.parameterAsDouble(p, self.RUBBER_T, context)
        wc_t = self.parameterAsDouble(p, self.WC_T, context)
        ee_project = self.parameterAsString(p, self.EEPROJECT, context).strip()
        out_parent = self.parameterAsString(p, self.OUT, context)
        auto_load = self.parameterAsBool(p, self.AUTOLOAD, context)
        ref_src = self.parameterAsSource(p, self.REF, context)
        ref_field = self.parameterAsString(p, self.REF_FIELD, context).strip()
        zone_src = self.parameterAsSource(p, self.ZONES, context)
        zone_id_field = self.parameterAsString(p, self.ZONE_ID, context).strip()
        zone_name_field = self.parameterAsString(p, self.ZONE_NAME, context).strip()
        official_stats = self.parameterAsString(p, self.OFFICIAL, context).strip()
        if official_stats and (zone_src is None or not zone_id_field):
            raise QgsProcessingException("Official statistics CSV requires validation zones and a zone ID field.")

        run_id = "RUN_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        root = os.path.join(out_parent, f"PWK_GEE_P04_{project}_{year}_{run_id}")
        dirs = {name: os.path.join(root, name) for name in [
            "00_project", "01_raster", "02_tables", "03_validation", "04_report", "05_metadata", "temp"
        ]}
        for d in dirs.values():
            os.makedirs(d, exist_ok=True)

        try:
            feedback.pushInfo("P04 alpha1: initializing Earth Engine and multi-source evidence stack.")
            if ee_project:
                ee.Initialize(project=ee_project)
            else:
                ee.Initialize()

            aoi_src = _union_source(src)
            wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
            aoi_wgs84 = _transform_geom(aoi_src, src.sourceCrs(), wgs84)
            aoi_out = _transform_geom(aoi_src, src.sourceCrs(), out_crs)
            ee_aoi = _ee_geom(ee, aoi_wgs84)

            # Source datasets -------------------------------------------------
            wc = ee.ImageCollection("ESA/WorldCereal/2021/MODELS/v100").filterBounds(ee_aoi)
            temp_col = wc.filter(ee.Filter.eq("product", "temporarycrops"))
            maize_col = wc.filter(ee.Filter.eq("product", "maize"))
            temp_n = int(temp_col.size().getInfo())
            maize_n = int(maize_col.size().getInfo())

            def wc_supported_conf(col):
                # Keep confidence only where the corresponding image classifies the pixel as the crop.
                return col.map(lambda im: ee.Image(im).select("confidence").where(
                    ee.Image(im).select("classification").neq(100), 0)).max().clip(ee_aoi)

            temp_supported_conf = (wc_supported_conf(temp_col) if temp_n
                                   else ee.Image.constant(0).rename("confidence").clip(ee_aoi))
            maize_supported_conf = (wc_supported_conf(maize_col) if maize_n
                                    else ee.Image.constant(0).rename("confidence").clip(ee_aoi))

            palm_col = (ee.ImageCollection("projects/forestdatapartnership/assets/palm/model_2026a")
                        .filterDate(f"{fdp_year}-01-01", f"{fdp_year + 1}-01-01")
                        .filterBounds(ee_aoi))
            rubber_col = (ee.ImageCollection("projects/forestdatapartnership/assets/rubber/model_2026a")
                          .filterDate(f"{fdp_year}-01-01", f"{fdp_year + 1}-01-01")
                          .filterBounds(ee_aoi))
            palm_n = int(palm_col.size().getInfo())
            rubber_n = int(rubber_col.size().getInfo())
            palm = (palm_col.mosaic().select("probability").clip(ee_aoi)
                    if palm_n else ee.Image.constant(0).rename("probability").clip(ee_aoi))
            rubber = (rubber_col.mosaic().select("probability").clip(ee_aoi)
                      if rubber_n else ee.Image.constant(0).rename("probability").clip(ee_aoi))

            # Dynamic World support for the user-selected analysis year.
            dw_col = (ee.ImageCollection("GOOGLE/DYNAMICWORLD/V1")
                      .filterDate(f"{year}-01-01", f"{year + 1}-01-01")
                      .filterBounds(ee_aoi))
            dw_n = int(dw_col.size().getInfo())
            dw_crop = (dw_col.select("crops").mean().multiply(100).clip(ee_aoi)
                       if dw_n else ee.Image.constant(0).rename("crops").clip(ee_aoi))

            # Sentinel-2 phenology support.
            def s2_mask(img):
                scl = img.select("SCL")
                good = (scl.neq(0).And(scl.neq(1)).And(scl.neq(3)).And(scl.neq(8))
                        .And(scl.neq(9)).And(scl.neq(10)).And(scl.neq(11)))
                ndvi = img.normalizedDifference(["B8", "B4"]).rename("NDVI")
                return ndvi.updateMask(good)

            s2 = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
                  .filterDate(f"{year}-01-01", f"{year + 1}-01-01")
                  .filterBounds(ee_aoi)
                  .filter(ee.Filter.lte("CLOUDY_PIXEL_PERCENTAGE", 90))
                  .map(s2_mask))
            s2_n = int(s2.size().getInfo())
            if s2_n:
                ndvi_p50 = s2.select("NDVI").reduce(ee.Reducer.percentile([50])).rename("ndvi_p50")
                ndvi_p10 = s2.select("NDVI").reduce(ee.Reducer.percentile([10]))
                ndvi_p90 = s2.select("NDVI").reduce(ee.Reducer.percentile([90]))
                ndvi_amp = ndvi_p90.subtract(ndvi_p10).rename("ndvi_amplitude")
            else:
                ndvi_p50 = ee.Image.constant(NODATA).rename("ndvi_p50")
                ndvi_amp = ee.Image.constant(NODATA).rename("ndvi_amplitude")

            # Sentinel-1 structural/temporal support.
            s1 = (ee.ImageCollection("COPERNICUS/S1_GRD")
                  .filterDate(f"{year}-01-01", f"{year + 1}-01-01")
                  .filterBounds(ee_aoi)
                  .filter(ee.Filter.eq("instrumentMode", "IW"))
                  .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV"))
                  .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VH")))
            s1_n = int(s1.size().getInfo())
            if s1_n:
                s1_ratio = s1.map(lambda im: ee.Image(im).select("VH").subtract(ee.Image(im).select("VV")).rename("vh_minus_vv"))
                vhvv = s1_ratio.median().rename("s1_vh_minus_vv_p50_db")
            else:
                vhvv = ee.Image.constant(NODATA).rename("s1_vh_minus_vv_p50_db")

            # Transparent multi-source screening logic ----------------------
            palm100 = palm.multiply(100).rename("palm_probability_0_100")
            rubber100 = rubber.multiply(100).rename("rubber_probability_0_100")
            maize_conf = maize_supported_conf.unmask(0).rename("maize_confidence_0_100")
            temp_conf = temp_supported_conf.unmask(0).rename("temporary_crop_confidence_0_100")

            m_palm = palm.gte(palm_t)
            m_rubber = rubber.gte(rubber_t)
            m_maize = maize_conf.gte(wc_t)
            m_temp = temp_conf.gte(wc_t).And(m_maize.Not())
            support = (m_palm.toInt().add(m_rubber.toInt()).add(m_maize.toInt()).add(m_temp.toInt())
                       .rename("source_support_count"))
            conflict = support.gt(1).rename("conflict_flag")
            klass = ee.Image.constant(0).toInt()
            klass = klass.where(m_palm.And(support.eq(1)), 1)
            klass = klass.where(m_rubber.And(support.eq(1)), 2)
            klass = klass.where(m_maize.And(support.eq(1)), 3)
            klass = klass.where(m_temp.And(support.eq(1)), 4)
            klass = klass.where(conflict, 5).rename("class_code")
            evidence_score = palm100.max(rubber100).max(maize_conf).max(temp_conf).rename("evidence_score_0_100")

            stack = ee.Image.cat([
                klass.toFloat(), evidence_score.toFloat(), support.toFloat(), conflict.toFloat(),
                palm100.toFloat(), rubber100.toFloat(), maize_conf.toFloat(), temp_conf.toFloat(),
                dw_crop.rename("dynamicworld_crops_mean_0_100").toFloat(),
                ndvi_p50.toFloat(), ndvi_amp.toFloat(), vhvv.toFloat(),
            ]).clip(ee_aoi).unmask(NODATA).toFloat()

            # Exact projected 10 m tile grid --------------------------------
            # QgsGeometry.boundingBox() provides the projected export extent.
            bb = aoi_out.boundingBox()
            xmin = _snap_floor(bb.xMinimum(), SCALE)
            ymin = _snap_floor(bb.yMinimum(), SCALE)
            xmax = _snap_ceil(bb.xMaximum(), SCALE)
            ymax = _snap_ceil(bb.yMaximum(), SCALE)
            width = int(round((xmax - xmin) / SCALE))
            height = int(round((ymax - ymin) / SCALE))
            if width <= 0 or height <= 0:
                raise QgsProcessingException("AOI has invalid projected extent.")
            total_pixels = width * height
            if total_pixels > 100_000_000:
                raise QgsProcessingException(
                    "AOI bounding raster exceeds 100 million 10 m pixels. Split the AOI (e.g. by district/regency) for alpha1; a tiled regional batch mode is planned for a later milestone.")

            tile_paths = []
            tile_index = []
            ncols = math.ceil(width / MAX_TILE_PIXELS)
            nrows = math.ceil(height / MAX_TILE_PIXELS)
            total_tiles = ncols * nrows
            tnum = 0
            for row in range(nrows):
                for col in range(ncols):
                    if feedback.isCanceled():
                        raise QgsProcessingException("P04 cancelled by user.")
                    tnum += 1
                    w = min(MAX_TILE_PIXELS, width - col * MAX_TILE_PIXELS)
                    h = min(MAX_TILE_PIXELS, height - row * MAX_TILE_PIXELS)
                    x0 = xmin + col * MAX_TILE_PIXELS * SCALE
                    y1 = ymax - row * MAX_TILE_PIXELS * SCALE
                    tp = os.path.join(dirs["temp"], f"tile_r{row:03d}_c{col:03d}.tif")
                    feedback.pushInfo(f"Downloading P04 evidence tile {tnum}/{total_tiles} ({w} x {h} pixels).")
                    _download_tile(stack, tp, out_crs.authid(), x0, y1, w, h, SCALE)
                    tile_paths.append(tp)
                    tile_index.append({"tile": os.path.basename(tp), "row": row, "col": col, "width": w, "height": h,
                                       "xmin": x0, "ymax": y1})
                    feedback.setProgress(int(70 * tnum / max(1, total_tiles)))

            final_tif = os.path.join(dirs["01_raster"], f"P04_{project}_{year}_commodity_evidence_10m.tif")
            vrt = os.path.join(dirs["temp"], "p04_tiles.vrt")
            v = gdal.BuildVRT(vrt, tile_paths, options=gdal.BuildVRTOptions(srcNodata=NODATA, VRTNodata=NODATA))
            if v is None:
                raise QgsProcessingException("GDAL BuildVRT failed for P04 tiles.")
            v.FlushCache(); v = None
            d = gdal.Translate(final_tif, vrt, options=gdal.TranslateOptions(
                format="GTiff", outputType=gdal.GDT_Float32, noData=NODATA,
                creationOptions=["TILED=YES", "COMPRESS=LZW", "BIGTIFF=IF_SAFER"]
            ))
            if d is None:
                raise QgsProcessingException("GDAL Translate failed for P04 final raster.")
            d.FlushCache(); d = None
            ds = gdal.Open(final_tif, gdal.GA_Update)
            if ds:
                for i, name in enumerate(BAND_NAMES, 1):
                    b = ds.GetRasterBand(i)
                    b.SetDescription(name)
                    b.SetNoDataValue(NODATA)
                for k, v0 in {
                    "TOOL_NAME": TOOL_NAME, "TOOL_VERSION": TOOL_VERSION, "RUN_ID": run_id,
                    "ANALYSIS_YEAR": year, "WORLDCEREAL_PROXY_YEAR": 2021, "FDP_PROXY_YEAR": fdp_year,
                    "CLASS_CONTRACT": json.dumps(CLASS_NAMES, sort_keys=True),
                    "EVIDENCE_CAUTION": "Proxy evidence; not official inventory or validated ground truth unless independent validation is supplied.",
                }.items():
                    ds.SetMetadataItem(str(k), str(v0))
                ds.BuildOverviews("AVERAGE", [2, 4, 8, 16])
                ds.FlushCache(); ds = None

            # Summaries -------------------------------------------------------
            class_rows = _summarize_classes(final_tif)
            summary_csv = os.path.join(dirs["02_tables"], "commodity_class_area_summary.csv")
            with open(summary_csv, "w", encoding="utf-8", newline="") as f:
                wr = csv.DictWriter(f, fieldnames=["class_code", "class_name", "pixel_count", "area_ha"])
                wr.writeheader(); wr.writerows(class_rows)

            sample_rows, sample_metrics = _validate_samples(ref_src, ref_field, final_tif, out_crs)
            validation_csv = ""
            if sample_rows:
                validation_csv = os.path.join(dirs["03_validation"], "independent_sample_validation.csv")
                with open(validation_csv, "w", encoding="utf-8", newline="") as f:
                    wr = csv.DictWriter(f, fieldnames=list(sample_rows[0].keys()))
                    wr.writeheader(); wr.writerows(sample_rows)
            _write_json(os.path.join(dirs["03_validation"], "validation_metrics.json"), sample_metrics)

            zonal_rows = _zonal_class_summary(zone_src, zone_id_field, zone_name_field, final_tif, out_crs)
            zonal_csv = ""
            if zonal_rows:
                zonal_csv = os.path.join(dirs["03_validation"], "zonal_commodity_proxy_area.csv")
                with open(zonal_csv, "w", encoding="utf-8", newline="") as f:
                    wr = csv.DictWriter(f, fieldnames=list(zonal_rows[0].keys())); wr.writeheader(); wr.writerows(zonal_rows)

            consistency_rows = _official_consistency(official_stats, zonal_rows, year, fdp_year)
            consistency_csv = ""
            if consistency_rows:
                consistency_csv = os.path.join(dirs["03_validation"], "official_statistics_aggregate_consistency.csv")
                with open(consistency_csv, "w", encoding="utf-8", newline="") as f:
                    wr = csv.DictWriter(f, fieldnames=list(consistency_rows[0].keys())); wr.writeheader(); wr.writerows(consistency_rows)

            sources = [
                {"source": "ESA WorldCereal 10 m v100", "asset": "ESA/WorldCereal/2021/MODELS/v100", "year": 2021,
                 "role": "temporary crops + maize proxy/class confidence", "license": "CC-BY-4.0"},
                {"source": "Forest Data Partnership Palm Probability model 2026a", "asset": "projects/forestdatapartnership/assets/palm/model_2026a", "year": fdp_year,
                 "role": "palm proxy probability", "license": "CC-BY-4.0; attribution: Produced by Google for the Forest Data Partnership"},
                {"source": "Forest Data Partnership Rubber Probability model 2026a", "asset": "projects/forestdatapartnership/assets/rubber/model_2026a", "year": fdp_year,
                 "role": "rubber proxy probability", "license": "CC-BY-4.0; attribution: Produced by Google for the Forest Data Partnership"},
                {"source": "Dynamic World V1", "asset": "GOOGLE/DYNAMICWORLD/V1", "year": year,
                 "role": "cropland probability support", "license": "see Earth Engine catalog"},
                {"source": "Sentinel-2 SR Harmonized", "asset": "COPERNICUS/S2_SR_HARMONIZED", "year": year,
                 "role": "NDVI temporal support", "license": "Copernicus data terms"},
                {"source": "Sentinel-1 GRD", "asset": "COPERNICUS/S1_GRD", "year": year,
                 "role": "SAR temporal/structural support", "license": "Copernicus data terms"},
            ]
            source_csv = os.path.join(dirs["05_metadata"], "evidence_sources.csv")
            with open(source_csv, "w", encoding="utf-8", newline="") as f:
                wr = csv.DictWriter(f, fieldnames=list(sources[0].keys()))
                wr.writeheader(); wr.writerows(sources)

            manifest = {
                "tool": TOOL_NAME, "version": TOOL_VERSION, "run_id": run_id, "created_utc": _now(),
                "project": project, "analysis_year": year, "worldcereal_proxy_year": 2021, "fdp_proxy_year": fdp_year,
                "output_crs": out_crs.authid(), "scale_m": SCALE,
                "thresholds": {"palm_probability": palm_t, "rubber_probability": rubber_t, "worldcereal_confidence": wc_t},
                "source_counts": {"worldcereal_temporarycrop_images": temp_n, "worldcereal_maize_images": maize_n,
                                  "fdp_palm_images": palm_n, "fdp_rubber_images": rubber_n,
                                  "dynamic_world_images": dw_n, "sentinel2_images": s2_n, "sentinel1_images": s1_n},
                "classes": CLASS_NAMES, "band_names": BAND_NAMES, "class_summary": class_rows,
                "local_validation": sample_metrics,
                "zonal_summary_rows": len(zonal_rows),
                "official_statistics_consistency_rows": len(consistency_rows),
                "proxy_year_mismatch_flags": {
                    "worldcereal_vs_analysis": 2021 != year,
                    "fdp_vs_analysis": fdp_year != year,
                },
                "limitations": [
                    "WorldCereal ready-to-use global crop products used here are 2021 products.",
                    "FDP palm/rubber layers are community probability models and proxy evidence, not local ground truth.",
                    "Class 4 means other high-confidence WorldCereal temporary crop, not a specific species.",
                    "Alpha1 does not yet train a custom local crop classifier; it builds auditable multi-source screening evidence.",
                    "A missing proxy collection is represented as zero support and recorded in source_counts rather than causing an implicit class assignment.",
                    "Any 90-98% accuracy claim requires independent validation for the specific area, year and classes.",
                ],
                "artifacts": {"raster": final_tif, "summary_csv": summary_csv, "validation_csv": validation_csv,
                              "zonal_csv": zonal_csv, "official_consistency_csv": consistency_csv,
                              "source_csv": source_csv},
            }
            manifest_path = os.path.join(dirs["05_metadata"], "p04_manifest.json")
            _write_json(manifest_path, manifest)

            # Ready-to-fill official-statistics template for regional consistency.
            template = os.path.join(dirs["03_validation"], "official_statistics_validation_template.csv")
            with open(template, "w", encoding="utf-8", newline="") as f:
                wr = csv.writer(f)
                wr.writerow(["zone_id", "zone_name", "commodity_code", "year", "official_area_ha", "official_production", "source_agency", "source_url_or_document", "notes"])
                wr.writerow(["EXAMPLE", "Replace", "PALM", year, "", "", "BPS/Dinas", "", "Delete example row before use"])

            # Compact HTML evidence report.
            report = os.path.join(dirs["04_report"], "P04_commodity_evidence_report.html")
            rows_html = "".join(
                f"<tr><td>{r['class_code']}</td><td>{r['class_name']}</td><td>{r['area_ha']:.4f}</td><td>{r['pixel_count']}</td></tr>"
                for r in class_rows
            )
            val_text = (f"Independent sample accuracy (point/point-on-surface): {sample_metrics.get('point_or_point_on_surface_accuracy')} "
                        f"(n={sample_metrics.get('n', 0)})" if sample_metrics.get("n") else "No independent local reference samples supplied.")
            aggregate_text = (f"Official-statistics consistency rows: {len(consistency_rows)}. Year mismatch and low-consistency rows are explicitly flagged."
                              if consistency_rows else "No official-statistics consistency comparison supplied.")
            with open(report, "w", encoding="utf-8") as f:
                f.write(f"""<!doctype html><meta charset='utf-8'><title>P04 Commodity Evidence</title>
<style>body{{font-family:Segoe UI,Arial;margin:30px;color:#182233}}table{{border-collapse:collapse;width:100%}}th,td{{border-bottom:1px solid #ddd;padding:7px;text-align:left}}.warn{{background:#fff3cd;padding:12px;border-radius:8px}}</style>
<h1>P04 Agricultural Commodity Evidence — Experimental</h1>
<p><b>Project:</b> {project} &nbsp; <b>Analysis year:</b> {year} &nbsp; <b>FDP proxy year:</b> {fdp_year} &nbsp; <b>WorldCereal proxy year:</b> 2021</p>
<div class='warn'><b>Interpretation:</b> This is multi-source proxy evidence, not an official commodity inventory. Do not report 90–98% local accuracy unless independent validation demonstrates it for the area/year/classes.</div>
<h2>Class area screening</h2><table><tr><th>Code</th><th>Class</th><th>Area (ha)</th><th>Pixels</th></tr>{rows_html}</table>
<h2>Validation</h2><p>{val_text}</p><p>{aggregate_text}</p>
<h2>Evidence sources</h2><p>WorldCereal 2021; Forest Data Partnership palm/rubber 2026a; Dynamic World; Sentinel‑2 SR Harmonized; Sentinel‑1 GRD.</p>
<h2>Next validation layer</h2><p>Use the generated official-statistics template with BPS/Dinas area/production data for aggregate regional consistency; this is not pixel-level accuracy.</p>
""")

            checksums = []
            for fp in [final_tif, summary_csv, manifest_path, source_csv, report, template] + ([validation_csv] if validation_csv else []) + ([zonal_csv] if zonal_csv else []) + ([consistency_csv] if consistency_csv else []):
                if fp and os.path.exists(fp):
                    checksums.append({"file": os.path.relpath(fp, root).replace("\\", "/"), "sha256": _sha256(fp)})
            with open(os.path.join(dirs["05_metadata"], "checksums.csv"), "w", encoding="utf-8", newline="") as f:
                wr = csv.DictWriter(f, fieldnames=["file", "sha256"]); wr.writeheader(); wr.writerows(checksums)

            shutil.rmtree(dirs["temp"], ignore_errors=True)
            feedback.setProgress(95)
            if auto_load:
                lyr = QgsRasterLayer(final_tif, f"P04 Commodity Evidence {year}")
                if lyr.isValid():
                    QgsProject.instance().addMapLayer(lyr)
            feedback.setProgress(100)
            feedback.pushInfo("P04 alpha1 completed. Review proxy-year mismatch flags and evidence classes before interpretation.")
            return {
                self.OUT_FOLDER: root,
                self.OUT_RASTER: final_tif,
                self.OUT_SUMMARY: summary_csv,
                self.OUT_VALIDATION: validation_csv,
                self.OUT_ZONAL: zonal_csv,
                self.OUT_CONSISTENCY: consistency_csv,
                self.OUT_REPORT: report,
            }
        except QgsProcessingException:
            raise
        except Exception as exc:
            tb = traceback.format_exc()
            try:
                with open(os.path.join(dirs["00_project"], "fatal_error.txt"), "w", encoding="utf-8") as f:
                    f.write(str(exc) + "\n\n" + tb)
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 945); fallback retained")
            raise QgsProcessingException(str(exc))
