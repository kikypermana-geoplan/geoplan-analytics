# -*- coding: utf-8 -*-
import os
from collections import defaultdict
from .errors import P01SourceError
from .models import P01RunIdentity, P01SourceRecord, GridGeometry
from ..utils.io_utils import read_json, read_csv_rows, as_float, as_int, split_codes

class P01SourceManager:
    def __init__(self, run_folder):
        self.root = os.path.abspath(run_folder)
        self.config_path = os.path.join(self.root, 'project', 'run_configuration.json')
        self.summary_path = os.path.join(self.root, 'project', 'project_summary.json')
        self.run_manifest_path = os.path.join(self.root, 'metadata', 'run_manifest.csv')
        self.grid_gpkg_path = os.path.join(self.root, 'vector', 'acquisition_grid.gpkg')
        self._config = None
        self._rows = None

    def validate_project_structure(self):
        missing = [p for p in (self.config_path, self.run_manifest_path, self.grid_gpkg_path) if not os.path.exists(p)]
        if missing:
            raise P01SourceError('INVALID_P01_PROJECT: missing ' + ', '.join(missing))

    def config(self):
        if self._config is None:
            self.validate_project_structure()
            self._config = read_json(self.config_path)
        return self._config

    def manifest_rows(self):
        if self._rows is None:
            self.validate_project_structure()
            self._rows = read_csv_rows(self.run_manifest_path)
        return self._rows

    def read_identity(self):
        c = self.config()
        rows = self.manifest_rows()
        if not rows:
            raise P01SourceError('INVALID_P01_PROJECT: P01 run_manifest.csv is empty.')
        run_id = str(c.get('run_id') or rows[0].get('run_id') or '').strip()
        config_hash = str(c.get('config_hash') or rows[0].get('config_hash') or '').strip()
        project = str(c.get('project') or c.get('project_name') or rows[0].get('project') or 'PWK_GEE_PROJECT')
        sensor = str(c.get('sensor') or rows[0].get('sensor') or '').strip()
        sensor_code = str(rows[0].get('sensor_code') or sensor).strip()
        crs = str(c.get('crs') or c.get('output_crs') or '').strip()
        scale = as_float(c.get('scale'), as_float(rows[0].get('scale'), None))
        years = c.get('years') or sorted({as_int(r.get('year')) for r in rows if as_int(r.get('year')) is not None})
        years = tuple(sorted(set(int(y) for y in years)))
        if not run_id or not config_hash or not crs or not scale or not years:
            raise P01SourceError('INVALID_P01_PROJECT: P01 identity metadata is incomplete.')
        min_cov = as_float(c.get('min_cov'), as_float(c.get('min_valid_coverage_percent'), 95.0))
        return P01RunIdentity(
            tool_name=str(c.get('tool') or 'PWK-GEE — Annual Grid Spatial Data Acquisition'),
            tool_version=str(c.get('version') or ''), run_id=run_id, config_hash=config_hash,
            project_name=project, sensor=sensor, sensor_code=sensor_code,
            crs_authid=crs, resolution_m=float(scale), min_valid_coverage_percent=float(min_cov), available_years=years
        )

    def _recover_relative(self, path):
        if path and os.path.exists(path): return os.path.abspath(path), False
        if not path: return '', False
        norm = str(path).replace('\\', '/')
        anchors = ('/rasters/', '/metadata/', '/vector/', '/mosaic/')
        for anchor in anchors:
            pos = norm.lower().find(anchor)
            if pos >= 0:
                rel = norm[pos+1:]
                candidate = os.path.join(self.root, *rel.split('/'))
                if os.path.exists(candidate): return os.path.abspath(candidate), True
        return os.path.abspath(path), False

    def discover_sources(self, selected_years):
        rows = self.manifest_rows()
        selected = set(int(y) for y in selected_years)
        duplicates = defaultdict(list)
        for row in rows:
            y = as_int(row.get('year'))
            gid = str(row.get('grid_id') or '').strip()
            if y in selected and gid:
                duplicates[(gid, y)].append(row)
        out = []
        for (gid, y), recs in sorted(duplicates.items(), key=lambda kv:(kv[0][1], as_int(kv[1][0].get('grid_id',0),0), kv[0][0])):
            # P01 should be unique. Preserve ambiguity explicitly by adding issue code on source record.
            row = recs[-1]
            sp, moved_sp = self._recover_relative(row.get('spectral_path',''))
            op, moved_op = self._recover_relative(row.get('obscount_path',''))
            review = list(split_codes(row.get('review_codes')))
            issues = list(split_codes(row.get('issue_codes')))
            if len(recs) > 1: issues.append('SOURCE_MANIFEST_DUPLICATE')
            if moved_sp or moved_op: review.append('SOURCE_PATH_RELOCATED')
            out.append(P01SourceRecord(
                grid_id=gid, row=0, col=0, year=y,
                sensor=str(row.get('sensor') or ''), sensor_code=str(row.get('sensor_code') or ''),
                resolution_m=float(as_float(row.get('scale'), self.read_identity().resolution_m)),
                spectral_path=sp, obscount_path=op,
                source_status=str(row.get('status') or ''),
                source_review_codes=tuple(dict.fromkeys(review)),
                source_issue_codes=tuple(dict.fromkeys(issues)),
                source_valid_pct=as_float(row.get('valid_pct')),
                source_nodata_pct=as_float(row.get('nodata_pct')),
                source_checksum=str(row.get('checksum') or ''),
                first_date=str(row.get('first_date') or ''), last_date=str(row.get('last_date') or ''),
                months_represented=as_int(row.get('months_represented'))
            ))
        geom_map = self.read_grid_geometries(self.read_identity().resolution_m)
        for r in out:
            if r.grid_id in geom_map:
                r.row = geom_map[r.grid_id].row
                r.col = geom_map[r.grid_id].col
        return sorted(out, key=lambda r:(r.year, r.row, r.col, r.grid_id))

    def read_grid_geometries(self, resolution_m=None):
        try:
            from osgeo import ogr
        except Exception as e:
            raise P01SourceError('GDAL/OGR is required to read acquisition_grid.gpkg: %s' % e)
        ds = ogr.Open(self.grid_gpkg_path, 0)
        if ds is None: raise P01SourceError('Cannot open acquisition_grid.gpkg')
        ly = ds.GetLayerByName('grid_index')
        if ly is None: raise P01SourceError('grid_index layer not found in acquisition_grid.gpkg')
        srs = ly.GetSpatialRef(); crs_wkt = srs.ExportToWkt() if srs else ''
        ident = self.read_identity(); scale = float(resolution_m or ident.resolution_m)
        out = {}
        for ft in ly:
            gid = str(ft.GetField('grid_id') or '')
            if not gid: continue
            row = int(ft.GetField('grid_row') or 0); col = int(ft.GetField('grid_col') or 0)
            xmin = float(ft.GetField('xmin')); ymin = float(ft.GetField('ymin'))
            xmax = float(ft.GetField('xmax')); ymax = float(ft.GetField('ymax'))
            width = int(round((xmax-xmin)/scale)); height = int(round((ymax-ymin)/scale))
            gt = (xmin, scale, 0.0, ymax, 0.0, -scale)
            geom = ft.GetGeometryRef(); wkt = geom.ExportToWkt() if geom else ''
            out[gid] = GridGeometry(gid, row, col, xmin,ymin,xmax,ymax,width,height,gt,crs_wkt,ident.crs_authid,wkt)
        ds = None
        if not out: raise P01SourceError('No grids were found in P01 grid_index layer.')
        return out
