# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import math, os, tempfile
import numpy as np
from .models import ZoneSpec, ZoneYearResult
from .status import StatusEngine
from .constants import NODATA_FLOAT, MAX_IN_MEMORY_VALUES

class _Collector:
    def __init__(self, capacity, dtype, threshold, temp_dir, prefix):
        self.capacity=int(max(0,capacity)); self.dtype=np.dtype(dtype); self.threshold=int(threshold); self.temp_path=None; self.pos=0
        if self.capacity > self.threshold:
            os.makedirs(temp_dir,exist_ok=True); fd,self.temp_path=tempfile.mkstemp(prefix=prefix,suffix='.dat',dir=temp_dir); os.close(fd)
            self.data=np.memmap(self.temp_path,mode='w+',dtype=self.dtype,shape=(self.capacity,))
        else:
            self.parts=[]; self.data=None
    def append(self, values):
        a=np.asarray(values,dtype=self.dtype).ravel()
        if not a.size: return
        if self.data is not None:
            n=min(a.size,self.capacity-self.pos); self.data[self.pos:self.pos+n]=a[:n]; self.pos+=n
        else:
            self.parts.append(a.copy()); self.pos+=a.size
    def array(self):
        if self.data is not None:
            self.data.flush(); return self.data[:self.pos]
        return np.concatenate(self.parts) if self.parts else np.empty((0,),dtype=self.dtype)
    def close(self):
        if self.data is not None:
            try: del self.data
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 30); fallback retained")
        if self.temp_path:
            try: os.remove(self.temp_path)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 33); fallback retained")

class SpatialZonalEngine:
    def __init__(self, config, statistics_engine, workspace):
        self.config=config; self.stats=statistics_engine; self.w=workspace

    @staticmethod
    def _window_for_bbox(gt, width, height, bbox):
        px=float(gt[1]); py=abs(float(gt[5]))
        x0=max(0,int(math.floor((bbox.xMinimum()-gt[0])/px)))
        x1=min(width,int(math.ceil((bbox.xMaximum()-gt[0])/px)))
        y0=max(0,int(math.floor((gt[3]-bbox.yMaximum())/py)))
        y1=min(height,int(math.ceil((gt[3]-bbox.yMinimum())/py)))
        return x0,y0,max(0,x1-x0),max(0,y1-y0)

    @staticmethod
    def _mask_for_block(geometry, proj_wkt, block_gt, width, height, all_touched):
        from osgeo import gdal, ogr, osr
        mem=gdal.GetDriverByName('MEM').Create('',width,height,1,gdal.GDT_Byte)
        mem.SetGeoTransform(block_gt); mem.SetProjection(proj_wkt); mem.GetRasterBand(1).Fill(0)
        drv=ogr.GetDriverByName('Memory'); vds=drv.CreateDataSource('wrk')
        srs=osr.SpatialReference(); srs.ImportFromWkt(proj_wkt)
        ly=vds.CreateLayer('z',srs=srs,geom_type=ogr.wkbUnknown)
        feat=ogr.Feature(ly.GetLayerDefn()); og=ogr.CreateGeometryFromWkt(geometry.asWkt()); feat.SetGeometry(og); ly.CreateFeature(feat)
        opts=['ALL_TOUCHED=TRUE'] if all_touched else []
        gdal.RasterizeLayer(mem,[1],ly,burn_values=[1],options=opts)
        arr=mem.GetRasterBand(1).ReadAsArray().astype(bool)
        feat=None; ly=None; vds=None; mem=None
        return arr

    def analyze_geometry(self, geometry, year, index_vrts, obs_vrt, vector_area_m2, entity_id, entity_name=None, entity_kind='ZONE'):
        from osgeo import gdal
        ref_path=next(iter(index_vrts.values()),None)
        if not ref_path:
            return None
        ref=gdal.Open(ref_path,gdal.GA_ReadOnly)
        if ref is None: return None
        gt=ref.GetGeoTransform(); proj=ref.GetProjectionRef(); width=ref.RasterXSize; height=ref.RasterYSize
        x0,y0,ww,hh=self._window_for_bbox(gt,width,height,geometry.boundingBox())
        if ww<=0 or hh<=0:
            ref=None
            return self._empty_result(entity_id,entity_name,year,vector_area_m2,entity_kind,geometry)
        capacity=ww*hh; pixel_area=abs(float(gt[1])*float(gt[5])); all_touched=self.config.zone_pixel_rule=='ALL_TOUCHED'
        idx_ds={k:gdal.Open(v,gdal.GA_ReadOnly) for k,v in index_vrts.items()}; ods=gdal.Open(obs_vrt,gdal.GA_ReadOnly) if obs_vrt else None
        collectors={k:_Collector(capacity,'float32',MAX_IN_MEMORY_VALUES,self.w.temp,f'p02_{entity_id}_{year}_{k}_') for k in idx_ds}
        obs_col=_Collector(capacity,'uint16',MAX_IN_MEMORY_VALUES,self.w.temp,f'p02_{entity_id}_{year}_obs_')
        common_count=0; zone_pixel_n=0
        block=512
        try:
            for yy in range(y0,y0+hh,block):
                bh=min(block,y0+hh-yy)
                for xx in range(x0,x0+ww,block):
                    bw=min(block,x0+ww-xx)
                    bgt=(gt[0]+xx*gt[1]+yy*gt[2],gt[1],gt[2],gt[3]+xx*gt[4]+yy*gt[5],gt[4],gt[5])
                    zmask=self._mask_for_block(geometry,proj,bgt,bw,bh,all_touched)
                    if not np.any(zmask): continue
                    zone_pixel_n+=int(np.count_nonzero(zmask))
                    obs=ods.GetRasterBand(1).ReadAsArray(xx,yy,bw,bh) if ods else np.ones((bh,bw),dtype=np.uint16)
                    obs_col.append(obs[zmask])
                    common=zmask & np.isfinite(obs) & (obs>0)
                    arrays={}
                    for name,ds in idx_ds.items():
                        b=ds.GetRasterBand(1); a=b.ReadAsArray(xx,yy,bw,bh); nd=b.GetNoDataValue()
                        valid=zmask & np.isfinite(a)
                        if nd is not None: valid &= a != nd
                        arrays[name]=(a,valid)
                        collectors[name].append(a[valid])
                        common &= valid
                    common_count+=int(np.count_nonzero(common))
            index_stats={}; index_valid_n={}; index_valid_pct={}
            for name,c in collectors.items():
                arr=c.array(); st=self.stats.describe(arr); index_stats[name]=st; index_valid_n[name]=st.count; index_valid_pct[name]=(100.0*st.count/zone_pixel_n if zone_pixel_n else 0.0)
            obs_stats=self.stats.describe_observations(obs_col.array(),total_pixel_count=zone_pixel_n)
            raster_area=zone_pixel_n*pixel_area; common_area=common_count*pixel_area; common_pct=(100.0*common_count/zone_pixel_n if zone_pixel_n else 0.0)
            status,issues,reviews=StatusEngine.zone_status(common_pct,self.config.min_valid_coverage_percent,common_count>0)
            return ZoneYearResult(entity_id,entity_name,year,vector_area_m2,zone_pixel_n,raster_area,common_count,common_area,common_pct,index_stats,index_valid_n,index_valid_pct,obs_stats,status,bool(reviews),issues,reviews,geometry)
        finally:
            for c in collectors.values(): c.close()
            obs_col.close()
            for ds in idx_ds.values(): ds=None
            ods=None; ref=None

    @staticmethod
    def _empty_result(entity_id,entity_name,year,vector_area,entity_kind,geometry):
        return ZoneYearResult(entity_id,entity_name,year,vector_area,0,0.0,0,0.0,0.0,{}, {}, {}, None,'ZONE_NO_DATA',True,[],['ZONE_NO_DATA'],geometry)

class ZoneEngine:
    def __init__(self, config, statistics_engine, workspace, logger=None):
        self.config=config; self.stats=statistics_engine; self.w=workspace; self.logger=logger
        self.spatial=SpatialZonalEngine(config,statistics_engine,workspace)

    def prepare_zones(self, feature_source, source_crs, target_crs):
        if feature_source is None: return [], []
        from qgis.core import QgsCoordinateTransform, QgsProject, QgsGeometry
        id_field=self.config.zone_id_field; name_field=self.config.zone_name_field
        fields=feature_source.fields(); names=[f.name() for f in fields]
        if id_field not in names: raise ValueError('ZONE_ID_FIELD not found: '+str(id_field))
        if name_field and name_field not in names: raise ValueError('ZONE_NAME_FIELD not found: '+str(name_field))
        transform=None
        if source_crs != target_crs: transform=QgsCoordinateTransform(source_crs,target_crs,QgsProject.instance())
        groups={}; name_sets={}; issues=[]
        for f in feature_source.getFeatures():
            zid=f[id_field]
            if zid is None or str(zid).strip()=='': issues.append(('','ZONE_ID_MISSING')); continue
            zid=str(zid).strip(); nm=str(f[name_field]) if name_field and f[name_field] is not None else None
            g=QgsGeometry(f.geometry())
            if g.isEmpty(): continue
            try:
                if not g.isGeosValid(): g=g.makeValid()
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 142); fallback retained")
            if g.isEmpty(): issues.append((zid,'ZONE_GEOMETRY_INVALID')); continue
            if transform: g.transform(transform)
            groups.setdefault(zid,[]).append(g); name_sets.setdefault(zid,set()).add(nm)
        zones=[]
        for zid in sorted(groups):
            gs=groups[zid]
            g=gs[0] if len(gs)==1 else QgsGeometry.unaryUnion(gs)
            if g is None or g.isEmpty(): issues.append((zid,'ZONE_GEOMETRY_INVALID')); continue
            names_non={n for n in name_sets[zid] if n not in (None,'None','')}; nm=sorted(names_non)[0] if names_non else None
            rev=[]
            if len(names_non)>1: rev.append('ZONE_NAME_CONFLICT')
            zones.append(ZoneSpec(zid,nm,g,float(g.area()),True,[],rev))
        # Detect overlaps; warning only.
        for i in range(len(zones)):
            for j in range(i+1,len(zones)):
                try:
                    if zones[i].geometry.boundingBox().intersects(zones[j].geometry.boundingBox()) and zones[i].geometry.intersects(zones[j].geometry):
                        inter=zones[i].geometry.intersection(zones[j].geometry)
                        if inter and not inter.isEmpty() and inter.area()>1e-8:
                            for z in (zones[i],zones[j]):
                                if 'OVERLAPPING_ZONES_DETECTED' not in z.review_codes: z.review_codes.append('OVERLAPPING_ZONES_DETECTED')
                except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 164); fallback retained")
        return zones,issues

    def calculate(self, zones, year_mosaics, feedback=None):
        results=[]
        for year in sorted(year_mosaics):
            pack=year_mosaics[year]; index_vrts=pack.get('indices',{}); obs_vrt=pack.get('obs_vrt','')
            for z in zones:
                if feedback is not None and feedback.isCanceled(): raise InterruptedError('Cancelled')
                r=self.spatial.analyze_geometry(z.geometry,year,index_vrts,obs_vrt,z.vector_area_m2,z.zone_id,z.zone_name)
                if r:
                    r.review_codes=list(dict.fromkeys(z.review_codes+r.review_codes)); r.review_required=bool(r.review_codes)
                    results.append(r)
        return results
