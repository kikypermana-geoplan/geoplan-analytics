# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import os

class GeoPackageManager:
    def __init__(self, path, crs_authid): self.path=path; self.crs_authid=crs_authid

    def _srs(self):
        from osgeo import osr
        s=osr.SpatialReference()
        try: s.ImportFromEPSG(int(str(self.crs_authid).split(':')[-1]))
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 11); fallback retained")
        return s

    @staticmethod
    def _remove_layer(ds,name):
        for i in range(ds.GetLayerCount()):
            if ds.GetLayer(i).GetName()==name:
                ds.DeleteLayer(i); return

    @staticmethod
    def _add_fields(layer, fields):
        from osgeo import ogr
        for name,typ,width in fields:
            fd=ogr.FieldDefn(name,typ)
            if width: fd.SetWidth(width)
            layer.CreateField(fd)

    @staticmethod
    def _set(feature, values):
        for k,v in values.items():
            if v is None: continue
            try: feature.SetField(k,v)
            except Exception:
                try: feature.SetField(k,str(v))
                except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 35); fallback retained")

    def write_grid_analysis(self, grid_results, grid_geometries):
        from osgeo import ogr
        os.makedirs(os.path.dirname(self.path),exist_ok=True)
        drv=ogr.GetDriverByName('GPKG'); ds=drv.Open(self.path,1) if os.path.exists(self.path) else drv.CreateDataSource(self.path)
        if ds is None: raise RuntimeError('Cannot create P02 GeoPackage')
        self._remove_layer(ds,'grid_analysis'); ly=ds.CreateLayer('grid_analysis',srs=self._srs(),geom_type=ogr.wkbPolygon)
        fields=[('grid_id',ogr.OFTString,24),('row_id',ogr.OFTInteger,0),('col_id',ogr.OFTInteger,0),('year',ogr.OFTInteger,0),('sensor',ogr.OFTString,32),('resolution',ogr.OFTReal,0),
                ('src_status',ogr.OFTString,48),('src_valid',ogr.OFTReal,0),('src_review',ogr.OFTString,254),
                ('ndvi_mean',ogr.OFTReal,0),('ndvi_med',ogr.OFTReal,0),('ndvi_std',ogr.OFTReal,0),('ndvi_p10',ogr.OFTReal,0),('ndvi_p90',ogr.OFTReal,0),
                ('ndbi_mean',ogr.OFTReal,0),('ndbi_med',ogr.OFTReal,0),('ndbi_std',ogr.OFTReal,0),('ndbi_p10',ogr.OFTReal,0),('ndbi_p90',ogr.OFTReal,0),
                ('mndwi_mean',ogr.OFTReal,0),('mndwi_med',ogr.OFTReal,0),('mndwi_std',ogr.OFTReal,0),('mndwi_p10',ogr.OFTReal,0),('mndwi_p90',ogr.OFTReal,0),
                ('savi_mean',ogr.OFTReal,0),('savi_med',ogr.OFTReal,0),('savi_std',ogr.OFTReal,0),('savi_p10',ogr.OFTReal,0),('savi_p90',ogr.OFTReal,0),
                ('valid_pct',ogr.OFTReal,0),('obs_mean',ogr.OFTReal,0),('obs_med',ogr.OFTReal,0),('obs_onepct',ogr.OFTReal,0),('obs_ge5pct',ogr.OFTReal,0),
                ('status',ogr.OFTString,48),('review',ogr.OFTString,254)]
        self._add_fields(ly,fields)
        for r in grid_results:
            g=grid_geometries.get(r.source.grid_id); feat=ogr.Feature(ly.GetLayerDefn())
            vals={'grid_id':r.source.grid_id,'row_id':r.source.row,'col_id':r.source.col,'year':r.source.year,'sensor':r.source.sensor,'resolution':r.source.resolution_m,'src_status':r.source.source_status,'src_valid':r.source.source_valid_pct,'src_review':';'.join(r.source_qc.review_codes),'status':r.analysis_status,'review':';'.join(r.review_codes)}
            vp=[a.valid_pct for a in r.artifacts.values() if a.valid_pct is not None]; vals['valid_pct']=min(vp) if vp else None
            if r.observation_stats: vals.update({'obs_mean':r.observation_stats.mean,'obs_med':r.observation_stats.median,'obs_onepct':r.observation_stats.one_pct,'obs_ge5pct':r.observation_stats.ge5_pct})
            for idx in ('NDVI','NDBI','MNDWI','SAVI'):
                st=r.index_stats.get(idx); p=idx.lower()
                if st: vals.update({p+'_mean':st.mean,p+'_med':st.median,p+'_std':st.std,p+'_p10':st.p10,p+'_p90':st.p90})
            self._set(feat,vals)
            if g and g.wkt: feat.SetGeometry(ogr.CreateGeometryFromWkt(g.wkt))
            ly.CreateFeature(feat)
        ds=None

    def write_zone_analysis(self, results):
        if not results: return
        from osgeo import ogr
        drv=ogr.GetDriverByName('GPKG'); ds=drv.Open(self.path,1) if os.path.exists(self.path) else drv.CreateDataSource(self.path)
        self._remove_layer(ds,'zone_analysis'); ly=ds.CreateLayer('zone_analysis',srs=self._srs(),geom_type=ogr.wkbMultiPolygon)
        fields=[('zone_id',ogr.OFTString,64),('zone_name',ogr.OFTString,128),('year',ogr.OFTInteger,0),('valid_pct',ogr.OFTReal,0),('valid_ha',ogr.OFTReal,0),
                ('ndvi_med',ogr.OFTReal,0),('ndbi_med',ogr.OFTReal,0),('mndwi_med',ogr.OFTReal,0),('savi_med',ogr.OFTReal,0),('obs_med',ogr.OFTReal,0),('status',ogr.OFTString,48),('review',ogr.OFTString,254)]
        self._add_fields(ly,fields)
        for r in results:
            f=ogr.Feature(ly.GetLayerDefn()); vals={'zone_id':r.zone_id,'zone_name':r.zone_name,'year':r.year,'valid_pct':r.common_valid_pct,'valid_ha':r.common_valid_area_m2/10000.0,'obs_med':r.observation_stats.median if r.observation_stats else None,'status':r.status,'review':';'.join(r.review_codes)}
            for idx in ('NDVI','NDBI','MNDWI','SAVI'):
                st=r.index_stats.get(idx); vals[idx.lower()+'_med']=st.median if st else None
            self._set(f,vals)
            if r.geometry:
                og=ogr.CreateGeometryFromWkt(r.geometry.asWkt());
                if og and og.GetGeometryName().upper()=='POLYGON':
                    m=ogr.Geometry(ogr.wkbMultiPolygon); m.AddGeometry(og); og=m
                f.SetGeometry(og)
            ly.CreateFeature(f)
        ds=None

    def write_gradient(self, results):
        if not results: return
        from osgeo import ogr
        drv=ogr.GetDriverByName('GPKG'); ds=drv.Open(self.path,1) if os.path.exists(self.path) else drv.CreateDataSource(self.path)
        self._remove_layer(ds,'gradient_rings'); ly=ds.CreateLayer('gradient_rings',srs=self._srs(),geom_type=ogr.wkbMultiPolygon)
        fields=[('grad_id',ogr.OFTString,32),('grad_type',ogr.OFTString,16),('dist_from',ogr.OFTReal,0),('dist_to',ogr.OFTReal,0),('year',ogr.OFTInteger,0),('valid_pct',ogr.OFTReal,0),
                ('ndvi_med',ogr.OFTReal,0),('ndbi_med',ogr.OFTReal,0),('mndwi_med',ogr.OFTReal,0),('savi_med',ogr.OFTReal,0),('status',ogr.OFTString,48),('review',ogr.OFTString,254)]
        self._add_fields(ly,fields)
        for r in results:
            f=ogr.Feature(ly.GetLayerDefn()); vals={'grad_id':r.gradient_id,'grad_type':r.gradient_type,'dist_from':r.distance_from_m,'dist_to':r.distance_to_m,'year':r.year,'valid_pct':r.common_valid_pct,'status':r.status,'review':';'.join(r.review_codes)}
            for idx in ('NDVI','NDBI','MNDWI','SAVI'):
                st=r.index_stats.get(idx); vals[idx.lower()+'_med']=st.median if st else None
            self._set(f,vals)
            if r.geometry:
                og=ogr.CreateGeometryFromWkt(r.geometry.asWkt())
                if og and og.GetGeometryName().upper()=='POLYGON': m=ogr.Geometry(ogr.wkbMultiPolygon); m.AddGeometry(og); og=m
                f.SetGeometry(og)
            ly.CreateFeature(f)
        ds=None
