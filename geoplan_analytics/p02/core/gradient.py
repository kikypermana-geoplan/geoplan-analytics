# -*- coding: utf-8 -*-
import logging as _geoplan_logging
from .models import GradientZone, GradientYearResult

class GradientEngine:
    def __init__(self, config, zone_engine, logger=None): self.config=config; self.zone_engine=zone_engine; self.logger=logger

    def prepare(self, feature_source, source_crs, target_crs):
        if feature_source is None: return []
        from qgis.core import QgsCoordinateTransform, QgsProject, QgsGeometry, Qgis
        transform=None
        if source_crs!=target_crs: transform=QgsCoordinateTransform(source_crs,target_crs,QgsProject.instance())
        geoms=[]; has_polygon=False
        for f in feature_source.getFeatures():
            g=QgsGeometry(f.geometry())
            if g.isEmpty(): continue
            if transform: g.transform(transform)
            try:
                if not g.isGeosValid(): g=g.makeValid()
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 19); fallback retained")
            if g.isEmpty(): continue
            has_polygon = has_polygon or g.type()==Qgis.GeometryType.Polygon
            geoms.append(g)
        if not geoms: return []
        core=geoms[0] if len(geoms)==1 else QgsGeometry.unaryUnion(geoms)
        out=[]; prev=None
        if has_polygon:
            out.append(GradientZone('CORE','CORE',0.0,0.0,core))
            prev=core
        distances=self.config.gradient_distances_m
        for i,d in enumerate(distances):
            outer=core.buffer(float(d),32)
            inner=prev if prev is not None else None
            ring=outer if inner is None else outer.difference(inner)
            if ring and not ring.isEmpty():
                frm=0.0 if i==0 else float(distances[i-1])
                out.append(GradientZone(f'RING_{i+1:02d}','RING',frm,float(d),ring))
            prev=outer
        return out

    def calculate(self, gradient_zones, year_mosaics, feedback=None):
        results=[]
        for year in sorted(year_mosaics):
            pack=year_mosaics[year]
            for g in gradient_zones:
                if feedback is not None and feedback.isCanceled(): raise InterruptedError('Cancelled')
                zr=self.zone_engine.spatial.analyze_geometry(g.geometry,year,pack.get('indices',{}),pack.get('obs_vrt',''),float(g.geometry.area()),g.gradient_id,g.gradient_type,'GRADIENT')
                if zr:
                    results.append(GradientYearResult(g.gradient_id,g.gradient_type,g.distance_from_m,g.distance_to_m,year,zr.vector_area_m2,zr.raster_pixel_n,zr.raster_area_m2,zr.common_valid_n,zr.common_valid_pct,zr.index_stats,zr.observation_stats,zr.status,zr.review_required,zr.issue_codes,zr.review_codes,g.geometry))
        return results
