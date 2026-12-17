# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import math, os
import numpy as np
from .constants import (
    COMMON_BANDS, NODATA_FLOAT, TECH_SUCCESS, TECH_FAIL, DATA_OK, DATA_REVIEW,
    HARD_SOURCE_ISSUES
)
from .models import SourceValidationResult
from ..utils.hash_utils import md5_file


def _same_float(a, b, tol=1e-8):
    return abs(float(a)-float(b)) <= tol * max(1.0, abs(float(a)), abs(float(b)))

def _same_gt(a, b, tol=1e-8):
    return bool(a and b and len(a) == 6 and len(b) == 6 and all(_same_float(x,y,tol) for x,y in zip(a,b)))

def _crs_same(wkt_a, wkt_b):
    try:
        from osgeo import osr
        a=osr.SpatialReference(); b=osr.SpatialReference()
        if a.ImportFromWkt(wkt_a or '') != 0 or b.ImportFromWkt(wkt_b or '') != 0: return False
        return bool(a.IsSame(b))
    except Exception:
        return (wkt_a or '').strip() == (wkt_b or '').strip()

class ValidationManager:
    def __init__(self, config, logger=None):
        self.config = config
        self.logger = logger

    def validate_source_pair(self, source, grid):
        try:
            from osgeo import gdal
        except Exception:
            raise RuntimeError('GDAL Python bindings are required in QGIS.')
        r = SourceValidationResult()
        r.review_codes.extend(source.source_review_codes)
        r.issue_codes.extend(source.source_issue_codes)
        if source.source_valid_pct is not None and source.source_valid_pct < float(self.config.min_valid_coverage_percent):
            if 'SOURCE_LOW_VALID_COVERAGE' not in r.review_codes: r.review_codes.append('SOURCE_LOW_VALID_COVERAGE')
        if 'LOW_OBSERVATION_SUPPORT' in source.source_review_codes and 'SOURCE_LOW_OBSERVATION_SUPPORT' not in r.review_codes:
            r.review_codes.append('SOURCE_LOW_OBSERVATION_SUPPORT')

        r.spectral_exists = bool(source.spectral_path and os.path.exists(source.spectral_path) and os.path.getsize(source.spectral_path) > 0)
        if not r.spectral_exists:
            r.issue_codes.append('SOURCE_RASTER_MISSING')
            return self._finish_source(r)
        ds = gdal.Open(source.spectral_path, gdal.GA_ReadOnly)
        r.spectral_readable = ds is not None
        if ds is None:
            r.issue_codes.append('SOURCE_RASTER_INVALID')
            return self._finish_source(r)
        r.width_px, r.height_px = ds.RasterXSize, ds.RasterYSize
        gt = ds.GetGeoTransform(can_return_null=True)
        proj = ds.GetProjectionRef() or ''
        r.pixel_size_x = None if not gt else float(gt[1]); r.pixel_size_y = None if not gt else abs(float(gt[5]))

        if ds.RasterCount != 6:
            r.issue_codes.append('BAND_SCHEMA_FAILED')
        else:
            descs = [(' '.join((ds.GetRasterBand(i).GetDescription() or '').lower().split())) for i in range(1,7)]
            r.band_schema_ok = tuple(descs) == tuple(COMMON_BANDS)
            if not r.band_schema_ok: r.issue_codes.append('BAND_SCHEMA_FAILED')

        nodatas = []
        if ds.RasterCount >= 1:
            for i in range(1, min(6, ds.RasterCount)+1): nodatas.append(ds.GetRasterBand(i).GetNoDataValue())
        if len(nodatas) == 6 and all(v is not None for v in nodatas):
            if not all(_same_float(v, nodatas[0], 1e-12) for v in nodatas[1:]):
                r.issue_codes.append('SOURCE_NODATA_INCONSISTENT')
        else:
            r.issue_codes.append('SOURCE_NODATA_INCONSISTENT')

        r.dimensions_ok = (ds.RasterXSize == grid.width_px and ds.RasterYSize == grid.height_px)
        r.transform_ok = _same_gt(gt, grid.geotransform)
        rotated = bool(gt and (abs(gt[2]) > 1e-12 or abs(gt[4]) > 1e-12))
        r.extent_ok = r.transform_ok and r.dimensions_ok
        r.crs_ok = _crs_same(proj, grid.crs_wkt)
        if not (r.dimensions_ok and r.transform_ok and r.extent_ok and r.crs_ok) or rotated:
            r.issue_codes.append('GRID_ALIGNMENT_FAILED')

        # Checksums before pair logic, to prove lineage.
        try:
            r.spectral_checksum = md5_file(source.spectral_path)
            if source.source_checksum:
                r.checksum_ok = r.spectral_checksum.lower() == source.source_checksum.lower()
                if not r.checksum_ok: r.issue_codes.append('SOURCE_CHECKSUM_MISMATCH')
        except Exception:
            r.checksum_ok = None

        r.obscount_exists = bool(source.obscount_path and os.path.exists(source.obscount_path) and os.path.getsize(source.obscount_path) > 0)
        if not r.obscount_exists:
            r.issue_codes.append('SOURCE_OBSCOUNT_MISSING'); ds=None
            return self._finish_source(r)
        od = gdal.Open(source.obscount_path, gdal.GA_ReadOnly)
        r.obscount_readable = od is not None
        if od is None:
            r.issue_codes.append('SOURCE_OBSCOUNT_INVALID'); ds=None
            return self._finish_source(r)
        od_gt = od.GetGeoTransform(can_return_null=True); od_proj = od.GetProjectionRef() or ''
        dtype_name = gdal.GetDataTypeName(od.GetRasterBand(1).DataType) if od.RasterCount else ''
        obs_struct = (od.RasterCount == 1 and dtype_name == 'UInt16')
        if not obs_struct: r.issue_codes.append('SOURCE_OBSCOUNT_INVALID')
        r.source_pair_alignment_ok = (
            od.RasterXSize == ds.RasterXSize and od.RasterYSize == ds.RasterYSize and
            _same_gt(od_gt, gt) and _crs_same(od_proj, proj)
        )
        if not r.source_pair_alignment_ok: r.issue_codes.append('SOURCE_PAIR_MISMATCH')
        try: r.obscount_checksum = md5_file(source.obscount_path)
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 111); fallback retained")

        if obs_struct and r.source_pair_alignment_ok and ds.RasterCount == 6 and 'SOURCE_NODATA_INCONSISTENT' not in r.issue_codes:
            r.source_pair_logic_ok = self._check_pair_logic(ds, od, nodatas)
            if not r.source_pair_logic_ok: r.issue_codes.append('SOURCE_PAIR_LOGIC_FAILED')
        od=None; ds=None
        return self._finish_source(r)

    def _check_pair_logic(self, ds, od, nodatas):
        bx, by = ds.GetRasterBand(1).GetBlockSize(); bx=max(1,bx); by=max(1,by)
        for y in range(0, ds.RasterYSize, by):
            h=min(by, ds.RasterYSize-y)
            for x in range(0, ds.RasterXSize, bx):
                w=min(bx, ds.RasterXSize-x)
                common = None
                for i in range(1,7):
                    a=ds.GetRasterBand(i).ReadAsArray(x,y,w,h)
                    v=np.isfinite(a) & (a != nodatas[i-1])
                    common = v if common is None else (common & v)
                obs=od.GetRasterBand(1).ReadAsArray(x,y,w,h)
                if np.any(common & (obs < 1)):
                    return False
        return True

    @staticmethod
    def _finish_source(r):
        r.issue_codes = list(dict.fromkeys(r.issue_codes)); r.review_codes = list(dict.fromkeys(r.review_codes))
        r.technical_pass = not any(code in HARD_SOURCE_ISSUES for code in r.issue_codes)
        r.data_qc = DATA_REVIEW if r.review_codes else (DATA_OK if r.technical_pass else 'NOT_ASSESSED')
        return r

    def validate_index(self, path, source_path, index_name, expected_config_hash=None, expected_source_checksum=None):
        from osgeo import gdal
        issues=[]; reviews=[]; meta={}
        if not os.path.exists(path) or os.path.getsize(path) <= 0:
            return False, ['INDEX_VALIDATION_FAILED'], reviews, meta
        ds=gdal.Open(path,gdal.GA_ReadOnly); src=gdal.Open(source_path,gdal.GA_ReadOnly)
        if ds is None or src is None:
            return False, ['INDEX_VALIDATION_FAILED'], reviews, meta
        b=ds.GetRasterBand(1) if ds.RasterCount else None
        ok=(ds.RasterCount==1 and b is not None and gdal.GetDataTypeName(b.DataType)=='Float32')
        nodata=b.GetNoDataValue() if b else None
        if nodata is None or not _same_float(nodata,NODATA_FLOAT,1e-12): ok=False
        if ds.RasterXSize!=src.RasterXSize or ds.RasterYSize!=src.RasterYSize: ok=False
        if not _same_gt(ds.GetGeoTransform(can_return_null=True),src.GetGeoTransform(can_return_null=True)): ok=False
        if not _crs_same(ds.GetProjectionRef() or '',src.GetProjectionRef() or ''): ok=False
        md=ds.GetMetadata() or {}; meta=md
        if md.get('INDEX_NAME','').upper()!=index_name.upper(): ok=False
        if expected_config_hash and md.get('P02_CONFIG_HASH','')!=expected_config_hash: ok=False
        if expected_source_checksum and md.get('SOURCE_SPECTRAL_MD5','')!=expected_source_checksum: ok=False
        ds=None; src=None
        if not ok: issues.append('INDEX_VALIDATION_FAILED')
        return ok,issues,reviews,meta

    def validate_vrt(self, path, expected_crs_wkt=None):
        from osgeo import gdal
        if not path or not os.path.exists(path): return False
        ds=gdal.Open(path,gdal.GA_ReadOnly)
        if ds is None or ds.RasterCount!=1: return False
        ok=True
        if expected_crs_wkt: ok=_crs_same(ds.GetProjectionRef() or '',expected_crs_wkt)
        ds=None; return ok
