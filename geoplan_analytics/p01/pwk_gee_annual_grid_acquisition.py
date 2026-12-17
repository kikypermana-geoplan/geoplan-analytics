# -*- coding: utf-8 -*-
"""PWK-GEE — Annual Grid Spatial Data Acquisition v1.0.0
QGIS 3.34+/3.40+ Processing Algorithm.

Contract: AOI selects full rectangular grids; annual Landsat OR Sentinel-2 SR;
sensor-specific cloud/quality masking; no adjacent-year/cross-sensor gap fill;
6-band spectral stack + observation-count raster; scene-date provenance; exact
metre-grid export using CRS + affine transform + dimensions; resumable metadata.
"""
import logging as _geoplan_logging
import os, re, csv, json, math, time, shutil, zipfile, hashlib, traceback
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
try: import requests
except Exception: requests=None
try: import numpy as np
except Exception: np=None
try: from osgeo import gdal, ogr, osr
except Exception: gdal=ogr=osr=None
from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (QgsProcessing,QgsProcessingAlgorithm,QgsProcessingException,
    QgsProcessingParameterFeatureSource,QgsProcessingParameterEnum,QgsProcessingParameterNumber,
    QgsProcessingParameterBoolean,QgsProcessingParameterFolderDestination,QgsProcessingParameterString,
    QgsProcessingParameterCrs,QgsCoordinateReferenceSystem,QgsCoordinateTransform,QgsProject,QgsGeometry,
    QgsRectangle,QgsVectorLayer,QgsRasterLayer,Qgis)

TOOL_NAME='P01 — PWK-GEE Annual Grid Spatial Data Acquisition'; TOOL_ID='pwk_gee_annual_grid_acquisition'; TOOL_VERSION='1.0.0'
COMMON_BANDS=['blue','green','red','nir','swir1','swir2']; NODATA=-9999.0; ALIGN_BASE=60; QA_SCALE=60
DIRECT_MAX=24*1024*1024; MAX_DIM=10000; MAX_CHUNK_SIDE=4096
SENSORS=['LANDSAT','SENTINEL_2']; METHODS=['MEDIAN','PERCENTILE_25']; GRID_MODES=['AOI_INTERSECTING_GRID','BBOX_ALL_GRID']; S2_MASKS=['SCL_CONSERVATIVE','SCL_STANDARD']
GOOD_STRUCTURAL={'OK','OK_WITH_WARNING','LOW_VALID_COVERAGE','SKIPPED_EXISTING'}
HARD_ISSUES={'FILE_MISSING','GDAL_OPEN_FAILED','CRS_MISMATCH','DIMENSION_MISMATCH','PIXEL_SIZE_MISMATCH','GRID_EXTENT_FAILED','PIXEL_ALIGNMENT_FAILED','RASTER_GRID_ROTATED','BAND_SCHEMA_FAILED','BAND_MASK_MISMATCH','OBSCOUNT_INVALID','AUXILIARY_ALIGNMENT_FAILED','OBSERVATION_CONSISTENCY_FAILED'}

def nowiso(): return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')
def safe(s): return re.sub(r'[^A-Za-z0-9_-]+','_',str(s or '').strip()).strip('_') or 'AREA'
def md5(path):
    h=hashlib.md5(usedforsecurity=False); f=open(path,'rb')
    try:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    finally: f.close()
    return h.hexdigest()
def atomic_json(path,obj):
    os.makedirs(os.path.dirname(path),exist_ok=True); t=path+'.tmp'
    with open(t,'w',encoding='utf-8') as f: json.dump(obj,f,indent=2,ensure_ascii=False,default=str)
    os.replace(t,path)
def canonical_hash(obj): return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),default=str).encode()).hexdigest()
def effective_grid(n): return max(ALIGN_BASE,int(round(float(n)/ALIGN_BASE))*ALIGN_BASE)
def parse_years(raw):
    years=[]
    for tok in [x.strip() for x in re.split(r'[;,\n]+',raw or '') if x.strip()]:
        parts=[tok] if re.search(r'\d\s*(?:-|:|\.\.)\s*\d',tok) else [x for x in re.split(r'\s+',tok) if x]
        for x in parts:
            m=re.fullmatch(r'(\d{4})\s*(?:-|:|\.\.)\s*(\d{4})',x)
            if m:
                a,b=map(int,m.groups()); a,b=(b,a) if a>b else (a,b)
                if b-a>80: raise ValueError('Year range too large: '+x)
                years.extend(range(a,b+1))
            elif re.fullmatch(r'\d{4}',x): years.append(int(x))
            else: raise ValueError('Invalid year token: '+x)
    years=sorted(set(years))
    if any(y<1984 for y in years): raise ValueError('Minimum supported year is 1984.')
    return years
def months(dates):
    d={f'{i:02d}':0 for i in range(1,13)}
    for x in dates:
        if len(x)>=7 and x[5:7] in d: d[x[5:7]]+=1
    return d

@dataclass(frozen=True)
class Config:
    project:str; years:Tuple[int,...]; sensor:str; crs:str; scale:int; grid_req:int; grid_eff:int; grid_mode:str; min_inter:float
    cloud_max:float; min_local:float; min_cov:float; method:str; s2_mask:str; ee_project:str; resume:bool; overwrite:bool
    build_mosaic:bool; write_mosaic_tif:bool; auto_grid:bool; auto_mosaic:bool; overviews:bool; retries:int; out_parent:str; aoi_fp:str
    def substantive(self):
        d=asdict(self)
        for k in ['resume','overwrite','build_mosaic','write_mosaic_tif','auto_grid','auto_mosaic','overviews','retries','out_parent']: d.pop(k,None)
        return d
    @property
    def hash(self): return canonical_hash(self.substantive())
@dataclass(frozen=True)
class Grid:
    id:str; row:int; col:int; xmin:float; ymin:float; xmax:float; ymax:float; inter_m2:float; inter_pct:float; selected:bool
@dataclass(frozen=True)
class RasterSpec:
    grid:Grid; crs:str; scale:int; width:int; height:int
    @property
    def ee_transform(self): return (float(self.scale),0.,self.grid.xmin,0.,-float(self.scale),self.grid.ymax)
    @property
    def gt(self): return (self.grid.xmin,float(self.scale),0.,self.grid.ymax,0.,-float(self.scale))
@dataclass
class SceneRec:
    uid:str; key:str; collection:str; index:str; sensor_code:str; sensor_name:str; dt:str; date:str; year:Any; month:Any; day:Any; cloud_prop:str; cloud:Any; product:str; spacecraft:str; processing:str; extra:str
@dataclass
class Selection:
    discovered:int; cloud_pass:int; local_pass:int; included:int; collection:Any; scenes:List[SceneRec]; decisions:List[Dict[str,Any]]; first:str; last:str; monthly:Dict[str,int]
@dataclass(frozen=True)
class Chunk:
    id:str; row0:int; col0:int; width:int; height:int; xmin:float; ymin:float; xmax:float; ymax:float; ee_transform:Tuple; gt:Tuple
@dataclass
class Validation:
    technical:bool; valid_pct:Any; nodata_pct:Any; size_mb:float; checksum:str; issues:List[str]; reviews:List[str]
@dataclass
class ObsStats:
    valid:bool; mean:Any; median:Any; maxv:Any; eq1:Any; le2:Any; ge5:Any; ge10:Any; mismatch:int; issues:List[str]

class Workspace:
    def __init__(self,c):
        self.root=os.path.join(c.out_parent,'PWK_GEE_OUTPUT',f'{safe(c.project)}_{c.sensor}_{c.hash[:10]}')
        for n in ['project','vector','rasters','mosaic','metadata','previews','logs','reports','temp']:
            setattr(self,n,os.path.join(self.root,n)); os.makedirs(getattr(self,n),exist_ok=True)
        self.config=os.path.join(self.project,'run_configuration.json'); self.summary=os.path.join(self.project,'project_summary.json')
        self.complete=os.path.join(self.project,'RUN_COMPLETE.json'); self.gpkg=os.path.join(self.vector,'acquisition_grid.gpkg')
        self.dashboard=os.path.join(self.reports,'acquisition_dashboard.html'); self.log=os.path.join(self.logs,'processing_log.txt'); self.events=os.path.join(self.logs,'event_log.csv')
    def grid_dir(self,y,g): p=os.path.join(self.rasters,str(y),g); os.makedirs(p,exist_ok=True); return p
    def spectral(self,c,g,sc,y): return os.path.join(self.grid_dir(y,g),f'{safe(c.project)}_{g}_{sc}_{y}_{c.method}_{c.scale}M.tif')
    def obscount(self,c,g,sc,y): return os.path.join(self.grid_dir(y,g),f'{safe(c.project)}_{g}_{sc}_{y}_OBSCOUNT_{c.scale}M.tif')
    def temp_chunk(self,y,g,prod,cid): p=os.path.join(self.temp,str(y),g,prod); os.makedirs(p,exist_ok=True); return os.path.join(p,cid+'.tif')
    def vrt(self,c,sc,y,prod): suf=c.method if prod=='spectral' else 'OBSCOUNT'; return os.path.join(self.mosaic,f'{safe(c.project)}_{sc}_{y}_{suf}_{c.scale}M.vrt')

class Logger:
    fields=['timestamp','run_id','year','grid_id','stage','severity','code','message']
    def __init__(self,w,run):
        self.w=w; self.run=run
        if not os.path.exists(w.events):
            with open(w.events,'w',encoding='utf-8',newline='') as f: csv.DictWriter(f,fieldnames=self.fields).writeheader()
    def write(self,sev,stage,code,msg,g='',y=''):
        r={'timestamp':nowiso(),'run_id':self.run,'year':y,'grid_id':g,'stage':stage,'severity':sev,'code':code,'message':str(msg).replace('\n',' ')[:4000]}
        with open(self.w.events,'a',encoding='utf-8',newline='') as f: csv.DictWriter(f,fieldnames=self.fields).writerow(r)
        with open(self.w.log,'a',encoding='utf-8') as f: f.write(f"[{r['timestamp']}] [{sev}] [{stage}] [{g or '-'}] {code}: {r['message']}\n")

class Manifests:
    scene_fields=['uid','key','collection','index','sensor_code','sensor_name','dt','date','year','month','day','cloud_prop','cloud','product','spacecraft','processing','extra']
    decision_fields=['run_id','grid_id','year','scene_uid','discovered','cloud','cloud_pass','quality_mask','local_valid_pct','local_pass','included','decision','reason']
    run_fields=['run_id','config_hash','project','grid_id','year','sensor','sensor_code','scale','method','scene_discovered','scene_cloud_pass','scene_local_pass','scene_included','first_date','last_date','months_represented','valid_pct','nodata_pct','obs_mean','obs_median','obs_max','obs_le2_pct','spectral_path','obscount_path','file_size_mb','checksum','technical_qc','data_qc','status','review_required','review_codes','issue_codes','review_reason','started','ended','duration_s']
    grid_fields=['run_id','grid_id','year','sensor_code','sensor_name','collections','start_date','end_exclusive','scene_discovered','scene_cloud_pass','scene_local_pass','scene_included','first_date','last_date','monthly_json','method','scale','crs','grid_req_m','grid_eff_m','aoi_inter_pct','valid_pct','nodata_pct','obs_mean','obs_median','obs_max','obs_eq1_pct','obs_le2_pct','obs_ge5_pct','obs_ge10_pct','status','technical_qc','data_qc','review_codes','issue_codes','spectral_path','obscount_path']
    chunk_fields=['run_id','grid_id','year','product','chunk_id','row0','col0','width','height','xmin','ymin','xmax','ymax','status','attempts','path','checksum','last_at']
    def __init__(self,w):
        self.w=w; self.paths={'scene':os.path.join(w.metadata,'scene_catalog.csv'),'decision':os.path.join(w.metadata,'grid_scene_manifest.csv'),'run':os.path.join(w.metadata,'run_manifest.csv'),'grid':os.path.join(w.metadata,'grid_metadata.csv'),'chunk':os.path.join(w.metadata,'chunk_manifest.csv')}
        self.scene=self._load('scene',('uid',)); self.decision=self._load('decision',('run_id','grid_id','year','scene_uid')); self.run=self._load('run',('run_id','grid_id','year')); self.grid=self._load('grid',('run_id','grid_id','year')); self.chunk=self._load('chunk',('run_id','grid_id','year','product','chunk_id'))
    def _load(self,n,keys):
        out={}; p=self.paths[n]
        if os.path.exists(p) and os.path.getsize(p):
            try:
                with open(p,encoding='utf-8-sig',newline='') as f:
                    for r in csv.DictReader(f): out[tuple(str(r.get(k,'')) for k in keys)]=r
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 146); fallback retained")
        return out
    def _write(self,n,fields,data):
        p=self.paths[n]; t=p+'.tmp'
        with open(t,'w',encoding='utf-8',newline='') as f:
            wr=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore'); wr.writeheader()
            for r in data.values(): wr.writerow({k:r.get(k,'') for k in fields})
        os.replace(t,p)
    def flush(self):
        self._write('scene',self.scene_fields,self.scene); self._write('decision',self.decision_fields,self.decision); self._write('run',self.run_fields,self.run); self._write('grid',self.grid_fields,self.grid); self._write('chunk',self.chunk_fields,self.chunk)

class Gpkg:
    def __init__(self,path,crs): self.path=path; self.crs=crs
    def _srs(self):
        s=osr.SpatialReference(); a=self.crs.authid()
        try: s.ImportFromEPSG(int(a.split(':')[1]))
        except Exception: s.ImportFromWkt(self.crs.toWkt())
        return s
    def init(self,aoi,c,run,grids,src_crs):
        drv=ogr.GetDriverByName('GPKG'); ds=drv.Open(self.path,1) if os.path.exists(self.path) else drv.CreateDataSource(self.path); srs=self._srs()
        if ds is None: raise QgsProcessingException('Cannot create GeoPackage.')
        def mk(name,geom,fields):
            ly=ds.GetLayerByName(name) or ds.CreateLayer(name,srs=srs,geom_type=geom)
            d=ly.GetLayerDefn()
            for n,t,w in fields:
                if d.GetFieldIndex(n)<0:
                    f=ogr.FieldDefn(n,t); f.SetWidth(w) if w else None; ly.CreateField(f); d=ly.GetLayerDefn()
            return ly
        a=mk('aoi_reference',ogr.wkbMultiPolygon,[('run_id',ogr.OFTString,64),('project',ogr.OFTString,128),('src_crs',ogr.OFTString,64),('out_crs',ogr.OFTString,64),('created_at',ogr.OFTString,40),('config_hash',ogr.OFTString,64)])
        a.SetAttributeFilter("run_id='{}'".format(run.replace("'","''"))); ex=a.GetNextFeature(); a.SetAttributeFilter(None)
        if ex is None:
            f=ogr.Feature(a.GetLayerDefn());
            for k,v in {'run_id':run,'project':c.project,'src_crs':src_crs,'out_crs':c.crs,'created_at':nowiso(),'config_hash':c.hash}.items(): f.SetField(k,v)
            og=ogr.CreateGeometryFromWkt(aoi.asWkt())
            if og.GetGeometryName().upper() == 'POLYGON':
                m=ogr.Geometry(ogr.wkbMultiPolygon); m.AddGeometry(og); og=m
            f.SetGeometry(og); a.CreateFeature(f)
        gl=mk('grid_index',ogr.wkbPolygon,[('grid_id',ogr.OFTString,24),('grid_row',ogr.OFTInteger,0),('grid_col',ogr.OFTInteger,0),('xmin',ogr.OFTReal,0),('ymin',ogr.OFTReal,0),('xmax',ogr.OFTReal,0),('ymax',ogr.OFTReal,0),('grid_req_m',ogr.OFTInteger,0),('grid_eff_m',ogr.OFTInteger,0),('aoi_int_pct',ogr.OFTReal,0),('selected',ogr.OFTInteger,0),('grid_crs',ogr.OFTString,64)])
        existing={f.GetField('grid_id') for f in gl}; gl.ResetReading()
        for g in grids:
            if g.id in existing: continue
            f=ogr.Feature(gl.GetLayerDefn()); vals={'grid_id':g.id,'grid_row':g.row,'grid_col':g.col,'xmin':g.xmin,'ymin':g.ymin,'xmax':g.xmax,'ymax':g.ymax,'grid_req_m':c.grid_req,'grid_eff_m':c.grid_eff,'aoi_int_pct':g.inter_pct,'selected':1 if g.selected else 0,'grid_crs':c.crs}
            for k,v in vals.items(): f.SetField(k,v)
            f.SetGeometry(self._poly(g)); gl.CreateFeature(f)
        mk('grid_year_status',ogr.wkbPolygon,[('run_id',ogr.OFTString,64),('grid_id',ogr.OFTString,24),('year',ogr.OFTInteger,0),('sensor_cd',ogr.OFTString,16),('scene_avail',ogr.OFTInteger,0),('scene_used',ogr.OFTInteger,0),('valid_pct',ogr.OFTReal,0),('obs_mean',ogr.OFTReal,0),('status',ogr.OFTString,48),('tech_qc',ogr.OFTString,32),('data_qc',ogr.OFTString,48),('review',ogr.OFTString,254),('raster',ogr.OFTString,254),('obscount',ogr.OFTString,254)])
        ds=None
    @staticmethod
    def _poly(g):
        r=ogr.Geometry(ogr.wkbLinearRing)
        for x,y in [(g.xmin,g.ymin),(g.xmax,g.ymin),(g.xmax,g.ymax),(g.xmin,g.ymax),(g.xmin,g.ymin)]: r.AddPoint(x,y)
        p=ogr.Geometry(ogr.wkbPolygon); p.AddGeometry(r); return p
    def upsert(self,run,g,row):
        ds=ogr.GetDriverByName('GPKG').Open(self.path,1); ly=ds.GetLayerByName('grid_year_status')
        ly.SetAttributeFilter("run_id='{}' AND grid_id='{}' AND year={}".format(run.replace("'","''"),g.id,int(row['year']))); f=ly.GetNextFeature(); ly.SetAttributeFilter(None); new=f is None
        if new: f=ogr.Feature(ly.GetLayerDefn())
        vals={'run_id':run,'grid_id':g.id,'year':int(row['year']),'sensor_cd':row.get('sensor_code',''),'scene_avail':int(row.get('scene_discovered') or 0),'scene_used':int(row.get('scene_included') or 0),'status':row.get('status',''),'tech_qc':row.get('technical_qc',''),'data_qc':row.get('data_qc',''),'review':str(row.get('review_reason',''))[:254],'raster':str(row.get('spectral_path',''))[:254],'obscount':str(row.get('obscount_path',''))[:254]}
        for k,src in [('valid_pct','valid_pct'),('obs_mean','obs_mean')]:
            try:
                if row.get(src) not in ('',None): vals[k]=float(row[src])
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 205); fallback retained")
        for k,v in vals.items(): f.SetField(k,v)
        f.SetGeometry(self._poly(g)); ly.CreateFeature(f) if new else ly.SetFeature(f); ds=None

class GridManager:
    @staticmethod
    def union(src):
        gs=[]
        for ft in src.getFeatures():
            g=ft.geometry()
            if g and not g.isEmpty():
                try:
                    if not g.isGeosValid(): g=g.makeValid()
                except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 218); fallback retained")
                gs.append(QgsGeometry(g))
        if not gs: raise QgsProcessingException('AOI has no usable polygon geometry.')
        g=gs[0] if len(gs)==1 else QgsGeometry.unaryUnion(gs)
        if g is None or g.isEmpty(): raise QgsProcessingException('AOI union is empty.')
        return g
    @staticmethod
    def transform(g,src,dst):
        o=QgsGeometry(g)
        if src!=dst: o.transform(QgsCoordinateTransform(src,dst,QgsProject.instance()))
        return o
    @staticmethod
    def generate(aoi,c):
        b=aoi.boundingBox(); st=float(c.grid_eff); x0=math.floor(b.xMinimum()/st)*st; y0=math.floor(b.yMinimum()/st)*st; x1=math.ceil(b.xMaximum()/st)*st; y1=math.ceil(b.yMaximum()/st)*st
        cols=int(round((x1-x0)/st)); rows=int(round((y1-y0)/st)); out=[]
        for r in range(rows):
            ymax=y1-r*st; ymin=ymax-st
            for col in range(cols):
                xmin=x0+col*st; xmax=xmin+st; gid=f'R{r+1:03d}C{col+1:03d}'; rg=QgsGeometry.fromRect(QgsRectangle(xmin,ymin,xmax,ymax))
                try: inter=aoi.intersection(rg); ia=0 if not inter or inter.isEmpty() else max(0.,inter.area())
                except Exception: ia=0.
                pct=ia/(st*st)*100.; sel=True if c.grid_mode=='BBOX_ALL_GRID' else (ia>0 and pct>=c.min_inter)
                out.append(Grid(gid,r+1,col+1,xmin,ymin,xmax,ymax,ia,round(pct,6),sel))
        return out
    @staticmethod
    def raster(g,c):
        w=int(round((g.xmax-g.xmin)/c.scale)); h=int(round((g.ymax-g.ymin)/c.scale))
        if w*c.scale!=int(round(g.xmax-g.xmin)) or h*c.scale!=int(round(g.ymax-g.ymin)): raise QgsProcessingException('Grid not divisible by output scale.')
        return RasterSpec(g,c.crs,c.scale,w,h)

class EEClient:
    def __init__(self,c,log,fb): self.c=c; self.log=log; self.fb=fb; self.ee=None
    def init(self):
        try:
            import ee
            ee.Initialize(project=self.c.ee_project) if self.c.ee_project else ee.Initialize(); ee.Number(1).getInfo(); self.ee=ee; self.log.write('INFO','INIT','EE_INITIALIZED','Earth Engine initialized.'); return ee
        except Exception as e: raise QgsProcessingException('Earth Engine initialization failed. Authenticate outside QGIS Processing and set EE_CLOUD_PROJECT if required. '+str(e))
    def geom(self,rs):
        g=rs.grid; return self.ee.Geometry.Rectangle([g.xmin,g.ymin,g.xmax,g.ymax],rs.crs,False)

class LandsatAdapter:
    cfgs={'L5':('LANDSAT/LT05/C02/T1_L2','L5','Landsat 5 TM C2 L2','L57'),'L7':('LANDSAT/LE07/C02/T1_L2','L7','Landsat 7 ETM+ C2 L2','L57'),'L8':('LANDSAT/LC08/C02/T1_L2','L8','Landsat 8 OLI/TIRS C2 L2','L89'),'L9':('LANDSAT/LC09/C02/T1_L2','L9','Landsat 9 OLI-2/TIRS-2 C2 L2','L89')}
    def __init__(self,ee,c): self.ee=ee; self.c=c
    def year_cfg(self,y): return [self.cfgs['L5']] if y<1999 else [self.cfgs['L5'],self.cfgs['L7']] if y<2013 else [self.cfgs['L8']] if y<2021 else [self.cfgs['L8'],self.cfgs['L9']]
    def code(self,y): return 'L5' if y<1999 else 'L57' if y<2013 else 'L8' if y<2021 else 'L89'
    def name(self,y): return ' + '.join(x[2] for x in self.year_cfg(y))
    def ids(self,y): return [x[0] for x in self.year_cfg(y)]
    def cloud_prop(self): return 'CLOUD_COVER'
    def std(self,img,cid,sc,sn,fam):
        qa=img.select('QA_PIXEL'); mask=qa.bitwiseAnd(1).eq(0).And(qa.bitwiseAnd(2).eq(0)).And(qa.bitwiseAnd(8).eq(0)).And(qa.bitwiseAnd(16).eq(0)).And(qa.bitwiseAnd(32).eq(0))
        if fam=='L89': mask=mask.And(qa.bitwiseAnd(4).eq(0)); bands=['SR_B2','SR_B3','SR_B4','SR_B5','SR_B6','SR_B7']
        else: bands=['SR_B1','SR_B2','SR_B3','SR_B4','SR_B5','SR_B7']
        mask=mask.And(img.select('QA_RADSAT').eq(0)); sp=img.select(bands).multiply(0.0000275).add(-0.2).rename(COMMON_BANDS).toFloat().resample('bilinear')
        # Force a common six-band native support mask before applying the QA mask.
        # This guarantees that observation_count and the six-band analytical stack
        # describe the same valid pixels, including scene edges.
        common_native=sp.mask().reduce(self.ee.Reducer.min())
        return sp.updateMask(common_native).updateMask(mask).copyProperties(img,img.propertyNames()).set({'pwk_collection_id':cid,'pwk_sensor_code':sc,'pwk_sensor_name':sn})
    def collection(self,y,geom):
        e=self.ee; merged=None; start=f'{y}-01-01'; end=f'{y+1}-01-01'
        for cid,sc,sn,fam in self.year_cfg(y):
            raw=e.ImageCollection(cid).filterBounds(geom).filterDate(start,end); std=raw.map(lambda im,cid=cid,sc=sc,sn=sn,fam=fam:self.std(e.Image(im),cid,sc,sn,fam)); merged=std if merged is None else merged.merge(std)
        return merged

class S2Adapter:
    CID='COPERNICUS/S2_SR_HARMONIZED'
    def __init__(self,ee,c): self.ee=ee; self.c=c
    def code(self,y): return 'S2'
    def name(self,y): return 'Sentinel-2 MSI Level-2A Harmonized'
    def ids(self,y): return [self.CID]
    def cloud_prop(self): return 'CLOUDY_PIXEL_PERCENTAGE'
    def std(self,img):
        scl=img.select('SCL'); mask=scl.neq(0).And(scl.neq(1)); rem=[3,7,8,9,10,11] if self.c.s2_mask=='SCL_CONSERVATIVE' else [3,8,9,10,11]
        for k in rem: mask=mask.And(scl.neq(k))
        sp=img.select(['B2','B3','B4','B8','B11','B12']).divide(10000.).rename(COMMON_BANDS).toFloat().resample('bilinear')
        # B2/B3/B4/B8 and B11/B12 have different native resolutions/footprints.
        # Use the intersection of all six native band masks so all output bands
        # and the observation-count product share identical spatial support.
        common_native=sp.mask().reduce(self.ee.Reducer.min())
        return sp.updateMask(common_native).updateMask(mask).copyProperties(img,img.propertyNames()).set({'pwk_collection_id':self.CID,'pwk_sensor_code':'S2','pwk_sensor_name':self.name(0)})
    def collection(self,y,geom): return self.ee.ImageCollection(self.CID).filterBounds(geom).filterDate(f'{y}-01-01',f'{y+1}-01-01').map(lambda im:self.std(self.ee.Image(im)))

class SceneSelector:
    props=['system:index','system:time_start','pwk_collection_id','pwk_sensor_code','pwk_sensor_name','CLOUD_COVER','CLOUDY_PIXEL_PERCENTAGE','LANDSAT_PRODUCT_ID','LANDSAT_SCENE_ID','SPACECRAFT_ID','SENSOR_ID','WRS_PATH','WRS_ROW','SCENE_CENTER_TIME','PROCESSING_LEVEL','DATE_PRODUCT_GENERATED','PRODUCT_ID','GRANULE_ID','MGRS_TILE','SPACECRAFT_NAME','SENSING_ORBIT_NUMBER','SENSING_ORBIT_DIRECTION','PROCESSING_BASELINE','pwk_local_valid_pct']
    def __init__(self,ee,c,adapter,log): self.ee=ee; self.c=c; self.a=adapter; self.log=log
    def meta(self,col,n):
        if n<=0:return []
        li=col.toList(n)
        def one(i):
            im=self.ee.Image(li.get(i)); d=im.toDictionary()
            return d.set('system:index',im.get('system:index')).set('system:time_start',im.get('system:time_start'))
        return self.ee.List.sequence(0,n-1).map(one).getInfo() or []
    @staticmethod
    def key(m): return str(m.get('pwk_collection_id',''))+'|'+str(m.get('system:index',''))
    def rec(self,m,cp):
        key=self.key(m); uid=hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest(); ts=m.get('system:time_start'); dt=date=''; yy=mm=dd=None
        try:
            d=datetime.fromtimestamp(float(ts)/1000.,tz=timezone.utc); dt=d.isoformat(timespec='seconds').replace('+00:00','Z'); date=d.date().isoformat(); yy,mm,dd=d.year,d.month,d.day
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 316); fallback retained")
        try: cloud=float(m.get(cp)) if m.get(cp) is not None else None
        except Exception: cloud=None
        product=m.get('LANDSAT_PRODUCT_ID') or m.get('PRODUCT_ID') or ''; craft=m.get('SPACECRAFT_ID') or m.get('SPACECRAFT_NAME') or ''; proc=m.get('PROCESSING_LEVEL') or m.get('PROCESSING_BASELINE') or ''
        extra={k:m.get(k) for k in ['LANDSAT_SCENE_ID','WRS_PATH','WRS_ROW','SCENE_CENTER_TIME','SENSOR_ID','DATE_PRODUCT_GENERATED','GRANULE_ID','MGRS_TILE','SENSING_ORBIT_NUMBER','SENSING_ORBIT_DIRECTION','PROCESSING_BASELINE'] if m.get(k) not in (None,'')}
        return SceneRec(uid,key,str(m.get('pwk_collection_id','')),str(m.get('system:index','')),str(m.get('pwk_sensor_code','')),str(m.get('pwk_sensor_name','')),dt,date,yy,mm,dd,cp,cloud,str(product),str(craft),str(proc),json.dumps(extra,sort_keys=True))
    def add_local(self,img,geom,crs):
        mask=self.ee.Image(img).mask().reduce(self.ee.Reducer.min()).rename('valid'); st=mask.reduceRegion(reducer=self.ee.Reducer.mean(),geometry=geom,scale=QA_SCALE,crs=crs,maxPixels=10000000,tileScale=2); v=st.get('valid'); pct=self.ee.Number(self.ee.Algorithms.If(v,self.ee.Number(v).multiply(100),0)); return self.ee.Image(img).set('pwk_local_valid_pct',pct)
    def select(self,run,y,rs,geom):
        col=self.a.collection(y,geom); n=int(col.size().getInfo()); self.log.write('INFO','SCENE_DISCOVERY','SCENES_DISCOVERED',f'{n} scenes discovered',rs.grid.id,y)
        if n<=0:return Selection(0,0,0,0,self.ee.ImageCollection([]),[],[],'','',months([]))
        cp=self.a.cloud_prop(); metas=self.meta(col,n); recs=[self.rec(m,cp) for m in metas]
        pre=col.filter(self.ee.Filter.lte(cp,float(self.c.cloud_max))); npass=int(pre.size().getInfo())
        if npass:
            wl=pre.map(lambda im:self.add_local(self.ee.Image(im),geom,rs.crs)); lm=self.meta(wl,npass); acc=wl.filter(self.ee.Filter.gte('pwk_local_valid_pct',float(self.c.min_local))); nacc=int(acc.size().getInfo())
        else: lm=[]; acc=self.ee.ImageCollection([]); nacc=0
        lmap={self.key(m):m for m in lm}; dec=[]; dates=[]; lpass=0
        for r in recs:
            if r.cloud is None: cpok=False; lp=None; lpok=None; code='REJECT_INVALID_METADATA'; reason='Missing cloud metadata'
            elif r.cloud>self.c.cloud_max: cpok=False; lp=None; lpok=None; code='REJECT_METADATA_CLOUD'; reason=f'Cloud {r.cloud:.2f}% > {self.c.cloud_max:.2f}%'
            else:
                cpok=True; v=lmap.get(r.key,{}).get('pwk_local_valid_pct');
                try: lp=float(v) if v is not None else None
                except Exception: lp=None
                lpok=lp is not None and lp>=self.c.min_local
                if lpok: lpass+=1; code='INCLUDED'; reason='Included'; dates.append(r.date) if r.date else None
                else: code='REJECT_LOW_LOCAL_COVERAGE'; reason=f'Local valid < {self.c.min_local:.2f}%'
            dec.append({'run_id':run,'grid_id':rs.grid.id,'year':y,'scene_uid':r.uid,'discovered':True,'cloud':r.cloud,'cloud_pass':cpok,'quality_mask':bool(cpok),'local_valid_pct':lp,'local_pass':lpok,'included':code=='INCLUDED','decision':code,'reason':reason})
        dates=sorted(dates); return Selection(n,npass,lpass,nacc,acc,recs,dec,dates[0] if dates else '',dates[-1] if dates else '',months(dates))

class Composite:
    def __init__(self,ee,c): self.ee=ee; self.c=c
    def build(self,s):
        col=s.collection.select(COMMON_BANDS)
        sp=col.reduce(self.ee.Reducer.percentile([25])).rename(COMMON_BANDS) if self.c.method=='PERCENTILE_25' else col.median().select(COMMON_BANDS)
        return sp.toFloat(), col.select('blue').count().rename('observation_count').toUint16()

class Planner:
    def chunk(self,rs,r0,c0,w,h,i):
        ps=float(rs.scale); xmin=rs.grid.xmin+c0*ps; xmax=xmin+w*ps; ymax=rs.grid.ymax-r0*ps; ymin=ymax-h*ps
        return Chunk(f'chunk_{i:04d}',r0,c0,w,h,xmin,ymin,xmax,ymax,(ps,0.,xmin,0.,-ps,ymax),(xmin,ps,0.,ymax,0.,-ps))
    def plan(self,rs,bands,bps):
        est=rs.width*rs.height*bands*bps
        if est<=DIRECT_MAX and rs.width<=MAX_DIM and rs.height<=MAX_DIM:return [self.chunk(rs,0,0,rs.width,rs.height,1)]
        maxpix=max(1,DIRECT_MAX//max(1,bands*bps)); side=min(MAX_CHUNK_SIDE,MAX_DIM,max(1,int(math.sqrt(maxpix)))); cw=min(rs.width,side); ch=min(rs.height,side,max(1,maxpix//cw)); out=[]; i=1
        for r in range(0,rs.height,ch):
            for c in range(0,rs.width,cw): out.append(self.chunk(rs,r,c,min(cw,rs.width-c),min(ch,rs.height-r),i)); i+=1
        return out

class Validator:
    def __init__(self):
        if gdal is None or np is None: raise QgsProcessingException('GDAL and NumPy required.')
    def crsok(self,wkt,auth):
        try:
            a=osr.SpatialReference(); a.ImportFromWkt(wkt); e=osr.SpatialReference(); e.ImportFromEPSG(int(auth.split(':')[1])); return bool(a.IsSame(e))
        except Exception:return False
    @staticmethod
    def eq(a,b,scale=1): return abs(float(a)-float(b))<=max(1e-7*max(abs(scale),1),1e-6)
    def chunk(self,path,ch,rs,bands):
        try:
            ds=gdal.Open(path); gt=ds.GetGeoTransform() if ds else None
            ok=bool(ds and ds.RasterXSize==ch.width and ds.RasterYSize==ch.height and ds.RasterCount==bands and self.crsok(ds.GetProjection(),rs.crs) and all(self.eq(gt[i],ch.gt[i],rs.scale) for i in range(6))); ds=None; return ok
        except Exception:return False
    def spectral(self,path,rs):
        issues=[]; reviews=[]
        if not os.path.exists(path): return Validation(False,None,None,0,'',['FILE_MISSING'],[])
        ds=gdal.Open(path)
        if not ds:return Validation(False,None,None,os.path.getsize(path)/1048576.,'',['GDAL_OPEN_FAILED'],[])
        w,h,b=ds.RasterXSize,ds.RasterYSize,ds.RasterCount; gt=ds.GetGeoTransform()
        if not self.crsok(ds.GetProjection(),rs.crs):issues.append('CRS_MISMATCH')
        if (w,h)!=(rs.width,rs.height):issues.append('DIMENSION_MISMATCH')
        if not(self.eq(abs(gt[1]),rs.scale,rs.scale) and self.eq(abs(gt[5]),rs.scale,rs.scale)):issues.append('PIXEL_SIZE_MISMATCH')
        if not(self.eq(gt[2],0) and self.eq(gt[4],0)):issues.append('RASTER_GRID_ROTATED')
        if not(self.eq(gt[0],rs.gt[0],rs.scale) and self.eq(gt[3],rs.gt[3],rs.scale)):issues.append('PIXEL_ALIGNMENT_FAILED')
        ax=gt[0]+w*gt[1]+h*gt[2]; ay=gt[3]+w*gt[4]+h*gt[5]
        if not(self.eq(gt[0],rs.grid.xmin,rs.grid.xmax-rs.grid.xmin) and self.eq(gt[3],rs.grid.ymax,rs.grid.ymax-rs.grid.ymin) and self.eq(ax,rs.grid.xmax,rs.grid.xmax-rs.grid.xmin) and self.eq(ay,rs.grid.ymin,rs.grid.ymax-rs.grid.ymin)):issues.append('GRID_EXTENT_FAILED')
        desc=[(ds.GetRasterBand(i).GetDescription() or '').lower() for i in range(1,b+1)]
        if b!=6 or desc!=COMMON_BANDS:issues.append('BAND_SCHEMA_FAILED')
        total=w*h; valid=0; mismatch=0; block=512
        if b==6:
            nd=[ds.GetRasterBand(i).GetNoDataValue() for i in range(1,7)]
            for y in range(0,h,block):
                yy=min(block,h-y)
                for x in range(0,w,block):
                    xx=min(block,w-x); ms=[]
                    for i in range(1,7):
                        a=ds.GetRasterBand(i).ReadAsArray(x,y,xx,yy); m=np.isfinite(a); m &= (a!=nd[i-1]) if nd[i-1] is not None else True; ms.append(m)
                    common=ms[0].copy(); union=ms[0].copy()
                    for m in ms[1:]: common&=m; union|=m
                    valid+=int(common.sum()); mismatch+=int((union!=common).sum())
        if mismatch:issues.append('BAND_MASK_MISMATCH')
        vp=round(valid/float(total)*100,4) if total else None; ndp=round(100-vp,4) if vp is not None else None
        for i in range(1,min(6,b)+1):
            try:
                st=ds.GetRasterBand(i).GetStatistics(False,True)
                if st and (st[0]<-1 or st[1]>2): reviews.append('REFLECTANCE_RANGE_WARNING')
            except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 412); fallback retained")
        ds=None; return Validation(not any(x in HARD_ISSUES for x in issues),vp,ndp,round(os.path.getsize(path)/1048576.,3),md5(path),sorted(set(issues)),sorted(set(reviews)))
    def obs(self,path,spec,rs):
        issues=[]; od=gdal.Open(path) if os.path.exists(path) else None; sd=gdal.Open(spec) if os.path.exists(spec) else None
        if not od or not sd:return ObsStats(False,None,None,None,None,None,None,None,0,['OBSCOUNT_INVALID'])
        if od.RasterCount!=1 or (od.RasterXSize,od.RasterYSize)!=(rs.width,rs.height) or not self.crsok(od.GetProjection(),rs.crs):issues.append('OBSCOUNT_INVALID')
        if od.RasterCount==1 and od.GetRasterBand(1).DataType!=gdal.GDT_UInt16:issues.append('OBSCOUNT_INVALID')
        if any(not self.eq(od.GetGeoTransform()[i],sd.GetGeoTransform()[i],rs.scale) for i in range(6)):issues.append('AUXILIARY_ALIGNMENT_FAILED')
        # Stop before array-level consistency checks if structural alignment failed.
        # This avoids secondary broadcasting/read errors masking the real QA issue.
        if issues:
            od=None; sd=None
            return ObsStats(False,None,None,None,None,None,None,None,0,sorted(set(issues)))
        vals=[]; mis=eq1=le2=ge5=ge10=nvalid=0; nd=sd.GetRasterBand(1).GetNoDataValue(); block=512
        for y in range(0,od.RasterYSize,block):
            yy=min(block,od.RasterYSize-y)
            for x in range(0,od.RasterXSize,block):
                xx=min(block,od.RasterXSize-x); o=od.GetRasterBand(1).ReadAsArray(x,y,xx,yy); s=sd.GetRasterBand(1).ReadAsArray(x,y,xx,yy); sm=np.isfinite(s); sm&=(s!=nd) if nd is not None else True; mis+=int(((o>0)!=sm).sum()); v=o[o>0]
                if v.size: vals.append(v.astype(float)); nvalid+=v.size; eq1+=int((v==1).sum()); le2+=int((v<=2).sum()); ge5+=int((v>=5).sum()); ge10+=int((v>=10).sum())
        if mis:issues.append('OBSERVATION_CONSISTENCY_FAILED')
        if vals:
            a=np.concatenate(vals); den=float(nvalid); st=(float(np.mean(a)),float(np.median(a)),float(np.max(a)),round(eq1/den*100,4),round(le2/den*100,4),round(ge5/den*100,4),round(ge10/den*100,4))
        else: st=(None,)*7
        od=None; sd=None; return ObsStats(not issues,st[0],st[1],st[2],st[3],st[4],st[5],st[6],mis,issues)

class Downloader:
    def __init__(self,c,w,m,log,fb,v): self.c=c;self.w=w;self.m=m;self.log=log;self.fb=fb;self.v=v
    def get(self,img,run,y,rs,prod,ch,bands):
        p=self.w.temp_chunk(y,rs.grid.id,prod,ch.id)
        if os.path.exists(p) and self.v.chunk(p,ch,rs,bands):return p
        last=None
        for a in range(1,self.c.retries+1):
            tmp=p+'.download'
            try:
                if os.path.exists(tmp):os.remove(tmp)
                url=img.getDownloadURL({'name':f'{rs.grid.id}_{y}_{prod}_{ch.id}','crs':rs.crs,'crs_transform':list(ch.ee_transform),'dimensions':[ch.width,ch.height],'format':'GEO_TIFF','filePerBand':False})
                with requests.get(url,stream=True,timeout=(30,600)) as r:
                    if r.status_code!=200:raise RuntimeError(f'HTTP {r.status_code} '+r.text[:300])
                    with open(tmp,'wb') as f:
                        for b in r.iter_content(1024*1024):
                            if self.fb.isCanceled():
                                raise KeyboardInterrupt('Processing cancelled by user.')
                            if b:f.write(b)
                if zipfile.is_zipfile(tmp):
                    with zipfile.ZipFile(tmp) as zf:
                        names=[n for n in zf.namelist() if n.lower().endswith(('.tif','.tiff')) and not n.endswith('/')]
                        if not names: raise RuntimeError('No TIFF in GEE ZIP')
                        with zf.open(names[0]) as src_f, open(p,'wb') as dst_f: shutil.copyfileobj(src_f,dst_f,1024*1024)
                else: os.replace(tmp,p)
                if not self.v.chunk(p,ch,rs,bands):raise RuntimeError('Chunk structural validation failed')
                self.m.chunk[(run,rs.grid.id,str(y),prod,ch.id)]={'run_id':run,'grid_id':rs.grid.id,'year':y,'product':prod,'chunk_id':ch.id,'row0':ch.row0,'col0':ch.col0,'width':ch.width,'height':ch.height,'xmin':ch.xmin,'ymin':ch.ymin,'xmax':ch.xmax,'ymax':ch.ymax,'status':'VALIDATED','attempts':a,'path':p,'checksum':md5(p),'last_at':nowiso()};self.m.flush();return p
            except Exception as e:
                last=e
                self.m.chunk[(run,rs.grid.id,str(y),prod,ch.id)]={'run_id':run,'grid_id':rs.grid.id,'year':y,'product':prod,'chunk_id':ch.id,'row0':ch.row0,'col0':ch.col0,'width':ch.width,'height':ch.height,'xmin':ch.xmin,'ymin':ch.ymin,'xmax':ch.xmax,'ymax':ch.ymax,'status':'FAILED','attempts':a,'path':p if os.path.exists(p) else '','checksum':'','last_at':nowiso()}
                self.m.flush()
                self.log.write('WARNING','DOWNLOAD','CHUNK_FAILED',f'{prod} {ch.id} attempt {a}: {e}',rs.grid.id,y)
                if a<self.c.retries: time.sleep([2,5,15][min(a-1,2)])
            finally:
                try:
                    if os.path.exists(tmp):os.remove(tmp)
                except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 472); fallback retained")
        raise RuntimeError(f'{prod} {ch.id} failed: {last}')

class Assembler:
    def __init__(self,c):self.c=c
    def make(self,chunks,out,prod,tags):
        os.makedirs(os.path.dirname(out),exist_ok=True); tmp=out+'.tmp.tif'; vrt=out+'.tmp.vrt'; src=chunks[0]
        try:
            if len(chunks)>1:
                d=gdal.BuildVRT(vrt,chunks,options=gdal.BuildVRTOptions(resolution='highest')); d.FlushCache();d=None;src=vrt
            
            if prod=='spectral':
                opt=gdal.TranslateOptions(format='GTiff',outputType=gdal.GDT_Float32,noData=NODATA,creationOptions=['TILED=YES','COMPRESS=LZW','BIGTIFF=IF_SAFER','BLOCKXSIZE=256','BLOCKYSIZE=256','NUM_THREADS=1'])
            else:
                opt=gdal.TranslateOptions(format='GTiff',outputType=gdal.GDT_UInt16,creationOptions=['TILED=YES','COMPRESS=LZW','BIGTIFF=IF_SAFER','BLOCKXSIZE=256','BLOCKYSIZE=256','NUM_THREADS=1'])
            d=gdal.Translate(tmp,src,options=opt);d.FlushCache();d=None
            d=gdal.Open(tmp,gdal.GA_Update)
            if prod=='spectral':
                for i,n in enumerate(COMMON_BANDS,1):d.GetRasterBand(i).SetDescription(n);d.GetRasterBand(i).SetNoDataValue(NODATA)
            else:d.GetRasterBand(1).SetDescription('observation_count')
            for k,v in tags.items():d.SetMetadataItem(str(k),str(v))
            if self.c.overviews:d.BuildOverviews('AVERAGE' if prod=='spectral' else 'NEAREST',[2,4,8,16])
            d.FlushCache();d=None
            if os.path.exists(out):os.remove(out)
            os.replace(tmp,out);return out
        finally:
            for p in [tmp,vrt]:
                if os.path.exists(p):
                    try:os.remove(p)
                    except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 501); fallback retained")

def derive(c,y,s,v,o):
    issues=sorted(set(v.issues+o.issues)); reviews=list(v.reviews)
    if y>=datetime.now().year:reviews.append('INCOMPLETE_CALENDAR_YEAR')
    if s.included<=1:reviews.append('FEW_SOURCE_SCENES')
    if s.included and sum(1 for z in s.monthly.values() if z)>0 and sum(1 for z in s.monthly.values() if z)<4:reviews.append('TEMPORAL_CONCENTRATION')
    if o.le2 is not None and o.le2>=25:reviews.append('LOW_OBSERVATION_SUPPORT')
    if c.sensor=='SENTINEL_2' and y in (2017,2018):reviews.append('EARLY_SENTINEL_COVERAGE')
    if c.sensor=='SENTINEL_2' and c.scale==10:reviews.append('RESAMPLING_APPLIED')
    if not v.technical or not o.valid:
        st='CRS_MISMATCH' if 'CRS_MISMATCH'in issues else 'PIXEL_SIZE_MISMATCH' if 'PIXEL_SIZE_MISMATCH'in issues else 'GRID_EXTENT_FAILED' if 'GRID_EXTENT_FAILED'in issues else 'PIXEL_ALIGNMENT_FAILED' if ('PIXEL_ALIGNMENT_FAILED'in issues or 'AUXILIARY_ALIGNMENT_FAILED'in issues) else 'BAND_SCHEMA_FAILED' if 'BAND_SCHEMA_FAILED'in issues else 'OBSCOUNT_INVALID' if any(x.startswith('OBS') for x in issues) else 'RASTER_INVALID'
        return st,'FAIL','NOT_ASSESSED',True,sorted(set(reviews)),issues,'; '.join(issues)
    if v.valid_pct is not None and v.valid_pct<c.min_cov:reviews.append('LOW_VALID_COVERAGE');return 'LOW_VALID_COVERAGE','PASS','REVIEW_LOW_COVERAGE',True,sorted(set(reviews)),issues,f'Valid coverage {v.valid_pct:.2f}% below {c.min_cov:.2f}%'
    if reviews:return 'OK_WITH_WARNING','PASS','REVIEW',True,sorted(set(reviews)),issues,'; '.join(sorted(set(reviews)))
    return 'OK','PASS','PASS',False,[],issues,''

class Mosaic:
    def __init__(self,c,w):self.c=c;self.w=w
    def build(self,sc,y,spec,obs):
        out={}
        if not spec:return out
        sv=self.w.vrt(self.c,sc,y,'spectral');d=gdal.BuildVRT(sv,spec,options=gdal.BuildVRTOptions(resolution='highest',srcNodata=NODATA,VRTNodata=NODATA));d.FlushCache();d=None;out['spectral_vrt']=sv
        if obs:
            ov=self.w.vrt(self.c,sc,y,'obscount');d=gdal.BuildVRT(ov,obs,options=gdal.BuildVRTOptions(resolution='highest'));d.FlushCache();d=None;out['obscount_vrt']=ov
        if self.c.write_mosaic_tif:
            st=sv[:-4]+'.tif';d=gdal.Translate(st,sv,options=gdal.TranslateOptions(format='GTiff',outputType=gdal.GDT_Float32,noData=NODATA,creationOptions=['TILED=YES','COMPRESS=LZW','BIGTIFF=IF_SAFER']));d.FlushCache();d=None;out['spectral_tif']=st
        return out

class Report:
    def __init__(self,w):self.w=w
    def write(self,summ,rows):
        def e(x):return str(x if x is not None else '').replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
        rr=''.join(f"<tr><td>{e(r.get('grid_id'))}</td><td>{e(r.get('year'))}</td><td>{e(r.get('sensor_code'))}</td><td>{e(r.get('scene_discovered'))}</td><td>{e(r.get('scene_included'))}</td><td>{e(r.get('first_date'))}</td><td>{e(r.get('last_date'))}</td><td>{e(r.get('valid_pct'))}</td><td>{e(r.get('status'))}</td><td>{e(r.get('review_codes'))}</td></tr>" for r in rows)
        h=f"""<!doctype html><meta charset='utf-8'><title>PWK-GEE Dashboard</title><style>body{{font-family:Segoe UI,Arial;margin:30px;background:#f5f6f8;color:#182233}}.card,table{{background:white}}.card{{padding:16px;border-radius:10px;margin:10px 0}}table{{width:100%;border-collapse:collapse}}th,td{{padding:7px;border-bottom:1px solid #ddd;text-align:left;font-size:13px}}</style><h1>PWK-GEE Acquisition Dashboard</h1><div class='card'><b>Run:</b> {e(summ['run_id'])}<br><b>Status:</b> {e(summ['run_status'])}<br><b>Project:</b> {e(summ['project'])}<br><b>Sensor:</b> {e(summ['sensor'])}<br><b>Years:</b> {e(summ['years'])}<br><b>Grid:</b> {e(summ['grid_req'])} m requested / {e(summ['grid_eff'])} m effective<br><b>CRS / scale:</b> {e(summ['crs'])} / {e(summ['scale'])} m<br><b>Jobs:</b> {e(summ['expected'])} expected; {e(summ['ok'])} OK; {e(summ['review'])} review; {e(summ.get('no_data',0))} no-data; {e(summ['failed'])} technical failed</div><table><tr><th>Grid</th><th>Year</th><th>Sensor</th><th>Discovered</th><th>Included</th><th>First</th><th>Last</th><th>Valid %</th><th>Status</th><th>Review</th></tr>{rr}</table>"""
        with open(self.w.dashboard,'w',encoding='utf-8') as f:f.write(h)
        return self.w.dashboard

class PWKGEEAnnualGridAcquisition(QgsProcessingAlgorithm):
    AOI='AOI';PROJECT='PROJECT_NAME';YEARS='YEAR_INPUT';SENSOR='SENSOR_MODE';GRID='GRID_SIZE_M';GMODE='GRID_SELECTION_MODE';MININTER='MIN_AOI_INTERSECTION_PERCENT';CLOUD='SCENE_CLOUD_PREFILTER_MAX';MINLOCAL='MIN_LOCAL_VALID_SCENE_PERCENT';METHOD='COMPOSITE_METHOD';CRS='OUTPUT_CRS';S2SCALE='S2_OUTPUT_SCALE';MINCOV='MIN_VALID_COVERAGE_PERCENT';S2MASK='S2_MASK_MODE';EEPROJECT='EE_CLOUD_PROJECT';RESUME='RESUME_EXISTING';OVERWRITE='OVERWRITE_EXISTING';MOSAIC='BUILD_MOSAIC';MOSAIC_TIF='WRITE_GEOTIFF_MOSAIC';AUTO_GRID='AUTO_LOAD_GRID';AUTO_MOSAIC='AUTO_LOAD_MOSAIC';OVERVIEWS='BUILD_OVERVIEWS';RETRIES='DOWNLOAD_RETRY_COUNT';OUT='OUTPUT_FOLDER'
    def tr(self,s):return QCoreApplication.translate('PWKGEE',s)
    def createInstance(self):return PWKGEEAnnualGridAcquisition()
    def name(self):return TOOL_ID
    def displayName(self):return 'P01 — Annual Grid Spatial Data Acquisition'
    def group(self):return 'P01 — Spatial Data Acquisition'
    def groupId(self):return 'pwk_gee_spatial_data_acquisition'
    def shortHelpString(self):return ('Downloads annual Landsat OR Sentinel-2 surface-reflectance composites into full rectangular, pixel-aligned analytical grids. '
        'Uses sensor-specific cloud/quality masks, records source scene dates and observation counts, and never fills gaps from adjacent years or another sensor. '
        'AOI selects grids but does not clip final rasters. Earth Engine must be authenticated in the QGIS Python environment before running.')
    def initAlgorithm(self,config=None):
        py=max(1984,datetime.now().year-1)
        self.addParameter(QgsProcessingParameterFeatureSource(self.AOI,'AOI boundary polygon',[QgsProcessing.TypeVectorPolygon]));self.addParameter(QgsProcessingParameterString(self.PROJECT,'Project / area name',defaultValue='PWK_GEE_PROJECT'));self.addParameter(QgsProcessingParameterString(self.YEARS,'Year(s): 2025 | 2020,2025 | 2020-2025',defaultValue=str(py)));self.addParameter(QgsProcessingParameterEnum(self.SENSOR,'Satellite sensor',SENSORS,defaultValue=0));self.addParameter(QgsProcessingParameterNumber(self.GRID,'Nominal grid size (m)',QgsProcessingParameterNumber.Integer,defaultValue=10000,minValue=600));self.addParameter(QgsProcessingParameterEnum(self.GMODE,'Grid selection mode',GRID_MODES,defaultValue=0));self.addParameter(QgsProcessingParameterNumber(self.MININTER,'Minimum AOI intersection (%)',QgsProcessingParameterNumber.Double,defaultValue=0,minValue=0,maxValue=100));self.addParameter(QgsProcessingParameterNumber(self.CLOUD,'Scene metadata cloud prefilter maximum (%)',QgsProcessingParameterNumber.Double,defaultValue=80,minValue=0,maxValue=100));self.addParameter(QgsProcessingParameterNumber(self.MINLOCAL,'Minimum locally valid scene pixels (%)',QgsProcessingParameterNumber.Double,defaultValue=5,minValue=0,maxValue=100));self.addParameter(QgsProcessingParameterEnum(self.METHOD,'Annual composite method',METHODS,defaultValue=0));self.addParameter(QgsProcessingParameterCrs(self.CRS,'Output projected CRS (metres)',defaultValue=QgsProject.instance().crs()));self.addParameter(QgsProcessingParameterEnum(self.S2SCALE,'Sentinel-2 output scale (Landsat fixed 30 m)',['20 m','10 m'],defaultValue=0));self.addParameter(QgsProcessingParameterNumber(self.MINCOV,'Minimum final valid coverage (%)',QgsProcessingParameterNumber.Double,defaultValue=95,minValue=0,maxValue=100));self.addParameter(QgsProcessingParameterEnum(self.S2MASK,'Sentinel-2 SCL mask mode',S2_MASKS,defaultValue=0));self.addParameter(QgsProcessingParameterString(self.EEPROJECT,'Earth Engine / Google Cloud project ID',defaultValue='',optional=True));self.addParameter(QgsProcessingParameterBoolean(self.RESUME,'Resume compatible run',defaultValue=True));self.addParameter(QgsProcessingParameterBoolean(self.OVERWRITE,'Overwrite existing validated rasters',defaultValue=False));self.addParameter(QgsProcessingParameterBoolean(self.MOSAIC,'Build annual VRT mosaic',defaultValue=True));self.addParameter(QgsProcessingParameterBoolean(self.MOSAIC_TIF,'Also write annual GeoTIFF mosaic',defaultValue=False));self.addParameter(QgsProcessingParameterBoolean(self.AUTO_GRID,'Auto-load grid layer',defaultValue=True));self.addParameter(QgsProcessingParameterBoolean(self.AUTO_MOSAIC,'Auto-load spectral VRT',defaultValue=True));self.addParameter(QgsProcessingParameterBoolean(self.OVERVIEWS,'Build overviews',defaultValue=True));self.addParameter(QgsProcessingParameterNumber(self.RETRIES,'Download attempts per chunk',QgsProcessingParameterNumber.Integer,defaultValue=3,minValue=1,maxValue=5));self.addParameter(QgsProcessingParameterFolderDestination(self.OUT,'Output parent folder'))
    def _cfg(self,p,ctx,fp):
        try:
            ys=parse_years(self.parameterAsString(p,self.YEARS,ctx))
        except ValueError as e:
            raise QgsProcessingException(str(e))
        if not ys:raise QgsProcessingException('At least one year required.')
        crs=self.parameterAsCrs(p,self.CRS,ctx)
        if not crs.isValid() or crs.isGeographic() or crs.mapUnits()!=Qgis.DistanceUnit.Meters:raise QgsProcessingException('Output CRS must be projected with metre units.')
        if not crs.authid():raise QgsProcessingException('Output CRS must have an authority ID such as EPSG:32749; custom CRS without authid is not supported in v1.0.0.')
        sensor=SENSORS[self.parameterAsEnum(p,self.SENSOR,ctx)]; scale=30 if sensor=='LANDSAT' else (20 if self.parameterAsEnum(p,self.S2SCALE,ctx)==0 else 10); req=self.parameterAsInt(p,self.GRID,ctx); eff=effective_grid(req)
        if eff%scale:raise QgsProcessingException(f'Effective grid {eff} m is not divisible by {scale} m.')
        out_parent=self.parameterAsString(p,self.OUT,ctx)
        if not out_parent: raise QgsProcessingException('Output parent folder is required.')
        try:
            os.makedirs(out_parent,exist_ok=True)
            probe=os.path.join(out_parent,'.pwk_gee_write_test')
            with open(probe,'w',encoding='utf-8') as f: f.write('ok')
            os.remove(probe)
        except Exception as e:
            raise QgsProcessingException('Output parent folder is not writable: '+str(e))
        return Config(self.parameterAsString(p,self.PROJECT,ctx) or 'PWK_GEE_PROJECT',tuple(ys),sensor,crs.authid(),scale,req,eff,GRID_MODES[self.parameterAsEnum(p,self.GMODE,ctx)],self.parameterAsDouble(p,self.MININTER,ctx),self.parameterAsDouble(p,self.CLOUD,ctx),self.parameterAsDouble(p,self.MINLOCAL,ctx),self.parameterAsDouble(p,self.MINCOV,ctx),METHODS[self.parameterAsEnum(p,self.METHOD,ctx)],S2_MASKS[self.parameterAsEnum(p,self.S2MASK,ctx)],self.parameterAsString(p,self.EEPROJECT,ctx).strip(),self.parameterAsBool(p,self.RESUME,ctx),self.parameterAsBool(p,self.OVERWRITE,ctx),self.parameterAsBool(p,self.MOSAIC,ctx),self.parameterAsBool(p,self.MOSAIC_TIF,ctx),self.parameterAsBool(p,self.AUTO_GRID,ctx),self.parameterAsBool(p,self.AUTO_MOSAIC,ctx),self.parameterAsBool(p,self.OVERVIEWS,ctx),self.parameterAsInt(p,self.RETRIES,ctx),out_parent,fp),crs
    @staticmethod
    def fp(g,crs):
        x=QgsGeometry(g)
        try:x.normalize()
        except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 578); fallback retained")
        return hashlib.sha256(bytes(x.asWkb())+('|'+crs.authid()).encode()).hexdigest()
    @staticmethod
    def empty_row(run,c,g,y,sc,s,status,started,reason=''):
        return {'run_id':run,'config_hash':c.hash,'project':c.project,'grid_id':g.id,'year':y,'sensor':c.sensor,'sensor_code':sc,'scale':c.scale,'method':c.method,'scene_discovered':s.discovered,'scene_cloud_pass':s.cloud_pass,'scene_local_pass':s.local_pass,'scene_included':s.included,'first_date':s.first,'last_date':s.last,'months_represented':sum(1 for v in s.monthly.values() if v),'valid_pct':'','nodata_pct':'','obs_mean':'','obs_median':'','obs_max':'','obs_le2_pct':'','spectral_path':'','obscount_path':'','file_size_mb':'','checksum':'','technical_qc':'NOT_ASSESSED','data_qc':'NOT_ASSESSED','status':status,'review_required':True,'review_codes':'','issue_codes':'','review_reason':reason,'started':started,'ended':nowiso(),'duration_s':''}
    def processAlgorithm(self,p,ctx,fb):
        if requests is None or np is None or gdal is None or ogr is None:raise QgsProcessingException('requests, NumPy, and GDAL/OGR are required.')
        src=self.parameterAsSource(p,self.AOI,ctx)
        if src is None:raise QgsProcessingException('AOI required.')
        raw=GridManager.union(src); c,crs=self._cfg(p,ctx,self.fp(raw,src.sourceCrs())); w=Workspace(c)
        run=None
        if c.resume and os.path.exists(w.config):
            try:
                old=json.load(open(w.config,encoding='utf-8')); run=old.get('run_id') if old.get('config_hash')==c.hash else None
            except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 592); fallback retained")
        run=run or f"RUN_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{c.hash[:6].upper()}"
        # A run is considered complete only after the current execution reaches
        # final consistency checks. Remove an old marker before resume/overwrite.
        try:
            if os.path.exists(w.complete): os.remove(w.complete)
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 598); fallback retained")
        log=Logger(w,run); man=Manifests(w); started=nowiso(); log.write('INFO','INIT','RUN_STARTED',f'{TOOL_NAME} {TOOL_VERSION}')
        aoi=GridManager.transform(raw,src.sourceCrs(),crs); grids=GridManager.generate(aoi,c); selected=[g for g in grids if g.selected]
        if not selected:raise QgsProcessingException('No selected acquisition grid.')
        # Conservative disk-space preflight: six Float32 spectral bands + one UInt16
        # observation-count raster, multiplied by all grid-year jobs and temporary
        # working-space safety factor. This is an operational guard, not a data metric.
        rs0=GridManager.raster(selected[0],c)
        raw_per_job=rs0.width*rs0.height*((6*4)+2)
        mosaic_extra=(rs0.width*rs0.height*(6*4)*len(selected)*len(c.years)) if c.write_mosaic_tif else 0
        required_bytes=int(raw_per_job*len(selected)*len(c.years)*2.5 + mosaic_extra)
        free_bytes=shutil.disk_usage(w.root).free
        log.write('INFO','CONFIG','DISK_PREFLIGHT',f'estimated_required={required_bytes} free={free_bytes}')
        if free_bytes<required_bytes:
            raise QgsProcessingException('Insufficient free disk space for the requested batch. Estimated working requirement: {:.2f} GB; free: {:.2f} GB.'.format(required_bytes/1073741824.,free_bytes/1073741824.))
        atomic_json(w.config,{**asdict(c),'tool':TOOL_NAME,'version':TOOL_VERSION,'run_id':run,'config_hash':c.hash,'created_at':nowiso(),'selected_grid_count':len(selected),'band_schema':COMMON_BANDS,'temporal_mode':'FULL_CALENDAR_YEAR','estimated_working_bytes':required_bytes,'free_bytes_at_start':free_bytes})
        gp=Gpkg(w.gpkg,crs);gp.init(aoi,c,run,grids,src.sourceCrs().authid()); ec=EEClient(c,log,fb);ee=ec.init();adapter=LandsatAdapter(ee,c) if c.sensor=='LANDSAT' else S2Adapter(ee,c); selector=SceneSelector(ee,c,adapter,log);comp=Composite(ee,c);planner=Planner();val=Validator();down=Downloader(c,w,man,log,fb,val);asm=Assembler(c);mos=Mosaic(c,w)
        total=len(c.years)*len(selected); idx=0; canceled=False; mosaics={}
        for y in c.years:
            if canceled:break
            yp=[];yo=[];sc=adapter.code(y)
            for g in selected:
                if fb.isCanceled():canceled=True;break
                idx+=1; fb.setProgress(int((idx-1)/max(1,total)*100)); fb.pushInfo(f'--- {y} | {g.id} | {sc} ({idx}/{total}) ---'); st_dt=datetime.now(timezone.utc); st=st_dt.isoformat(timespec='seconds').replace('+00:00','Z'); rs=GridManager.raster(g,c); spath=w.spectral(c,g.id,sc,y); opath=w.obscount(c,g.id,sc,y); old=man.run.get((run,g.id,str(y)))
                if c.resume and not c.overwrite and old and os.path.exists(spath) and os.path.exists(opath):
                    vv=val.spectral(spath,rs);oo=val.obs(opath,spath,rs)
                    if vv.technical and oo.valid:
                        rr=dict(old);rr['status']='SKIPPED_EXISTING';rr['started']=st;rr['ended']=nowiso();man.run[(run,g.id,str(y))]=rr;man.flush();gp.upsert(run,g,rr);yp.append(spath);yo.append(opath);continue
                try:
                    geom=ec.geom(rs);s=selector.select(run,y,rs,geom)
                    for r in s.scenes:man.scene[(r.uid,)]=asdict(r)
                    for d in s.decisions:man.decision[(run,g.id,str(y),d['scene_uid'])]=d
                    man.flush()
                    if s.discovered==0:
                        rr=self.empty_row(run,c,g,y,sc,s,'EMPTY_COLLECTION',st); self._save(man,gp,run,g,rr,self._gridrow(c,g,y,adapter,sc,s,rr,None));continue
                    if s.cloud_pass==0:
                        rr=self.empty_row(run,c,g,y,sc,s,'NO_SCENE_AFTER_CLOUD_FILTER',st); self._save(man,gp,run,g,rr,self._gridrow(c,g,y,adapter,sc,s,rr,None));continue
                    if s.included==0:
                        rr=self.empty_row(run,c,g,y,sc,s,'NO_SCENE_AFTER_LOCAL_VALIDITY',st); self._save(man,gp,run,g,rr,self._gridrow(c,g,y,adapter,sc,s,rr,None));continue
                    simg,oimg=comp.build(s);simg=simg.unmask(NODATA,False).toFloat();oimg=oimg.unmask(0,False).toUint16();sch=planner.plan(rs,6,4);och=planner.plan(rs,1,2);sparts=[down.get(simg,run,y,rs,'spectral',ch,6) for ch in sch];oparts=[down.get(oimg,run,y,rs,'obscount',ch,1) for ch in och]
                    tags={'TOOL_NAME':TOOL_NAME,'TOOL_VERSION':TOOL_VERSION,'RUN_ID':run,'CONFIG_HASH':c.hash,'PROJECT_NAME':c.project,'GRID_ID':g.id,'TARGET_YEAR':y,'SENSOR_MODE':c.sensor,'SENSOR_CODE':sc,'COMPOSITE_METHOD':c.method,'COMPOSITE_TYPE':'MULTITEMPORAL_'+c.method,'PERIOD_START':f'{y}-01-01','PERIOD_END_EXCLUSIVE':f'{y+1}-01-01','SCENE_COUNT':s.included,'FIRST_SOURCE_DATE':s.first,'LAST_SOURCE_DATE':s.last,'COLLECTION_IDS':' + '.join(adapter.ids(y)),'OUTPUT_SCALE_M':c.scale,'OUTPUT_CRS':c.crs,'GRID_SIZE_REQUESTED_M':c.grid_req,'GRID_SIZE_EFFECTIVE_M':c.grid_eff}
                    asm.make(sparts,spath,'spectral',tags);asm.make(oparts,opath,'obscount',tags);vv=val.spectral(spath,rs);oo=val.obs(opath,spath,rs);status,tq,dq,rev,rcodes,icodes,reason=derive(c,y,s,vv,oo);en=datetime.now(timezone.utc)
                    rr={'run_id':run,'config_hash':c.hash,'project':c.project,'grid_id':g.id,'year':y,'sensor':c.sensor,'sensor_code':sc,'scale':c.scale,'method':c.method,'scene_discovered':s.discovered,'scene_cloud_pass':s.cloud_pass,'scene_local_pass':s.local_pass,'scene_included':s.included,'first_date':s.first,'last_date':s.last,'months_represented':sum(1 for v in s.monthly.values() if v),'valid_pct':vv.valid_pct,'nodata_pct':vv.nodata_pct,'obs_mean':oo.mean,'obs_median':oo.median,'obs_max':oo.maxv,'obs_le2_pct':oo.le2,'spectral_path':spath,'obscount_path':opath,'file_size_mb':vv.size_mb,'checksum':vv.checksum,'technical_qc':tq,'data_qc':dq,'status':status,'review_required':rev,'review_codes':';'.join(rcodes),'issue_codes':';'.join(icodes),'review_reason':reason,'started':st,'ended':en.isoformat(timespec='seconds').replace('+00:00','Z'),'duration_s':round((en-st_dt).total_seconds(),3)}
                    self._save(man,gp,run,g,rr,self._gridrow(c,g,y,adapter,sc,s,rr,oo));log.write('INFO','FINALIZE',status,f'valid={vv.valid_pct}',g.id,y)
                    if status in GOOD_STRUCTURAL:yp.append(spath);yo.append(opath)
                except KeyboardInterrupt:
                    canceled=True;rr=self.empty_row(run,c,g,y,sc,Selection(0,0,0,0,None,[],[],'','',months([])),'CANCELLED',st);self._save(man,gp,run,g,rr,self._gridrow(c,g,y,adapter,sc,Selection(0,0,0,0,None,[],[],'','',months([])),rr,None));break
                except Exception as e:
                    log.write('ERROR','FINALIZE','JOB_FAILED',str(e)+' '+traceback.format_exc(),g.id,y);fb.reportError(f'{y} {g.id} failed: {e}');rr=self.empty_row(run,c,g,y,sc,Selection(0,0,0,0,None,[],[],'','',months([])),'PROCESSING_FAILED',st,str(e));self._save(man,gp,run,g,rr,self._gridrow(c,g,y,adapter,sc,Selection(0,0,0,0,None,[],[],'','',months([])),rr,None))
            if c.build_mosaic and yp:
                mr=mos.build(sc,y,yp,yo);mr['mosaic_status']='COMPLETE' if len(yp)==len(selected) else 'PARTIAL';mr['grid_count']=len(yp);mr['expected']=len(selected);mosaics[str(y)]=mr
                if c.auto_mosaic and mr.get('spectral_vrt'):
                    try:
                        lyr=QgsRasterLayer(mr['spectral_vrt'],f'{c.project} {sc} {y}'); QgsProject.instance().addMapLayer(lyr) if lyr.isValid() else None
                    except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 652); fallback retained")
        man.flush();rows=[r for k,r in man.run.items() if k[0]==run];summ=self._summary(c,run,rows,total,started,canceled,mosaics);summ['unique_source_scenes']=len(man.scene);atomic_json(w.summary,summ);dash=Report(w).write(summ,rows)
        if not canceled:atomic_json(w.complete,{'run_id':run,'config_hash':c.hash,'run_status':summ['run_status'],'completed_at':nowiso(),'manifest_checksum':md5(man.paths['run']),'tool_version':TOOL_VERSION})
        if c.auto_grid:
            try:
                lyr=QgsVectorLayer(w.gpkg+'|layername=grid_index','PWK-GEE Acquisition Grid','ogr');QgsProject.instance().addMapLayer(lyr) if lyr.isValid() else None
            except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 658); fallback retained")
        fb.setProgress(100);fb.pushInfo('PWK-GEE completed: '+summ['run_status']);fb.pushInfo('Output: '+w.root)
        return {'OUTPUT_FOLDER':w.root,'GRID_GPKG':w.gpkg,'SCENE_CATALOG_CSV':man.paths['scene'],'GRID_SCENE_MANIFEST_CSV':man.paths['decision'],'GRID_METADATA_CSV':man.paths['grid'],'RUN_MANIFEST_CSV':man.paths['run'],'CHUNK_MANIFEST_CSV':man.paths['chunk'],'SUMMARY_JSON':w.summary,'CONFIG_JSON':w.config,'DASHBOARD_HTML':dash,'MOSAIC_FOLDER':w.mosaic}
    @staticmethod
    def _save(man,gp,run,g,rr,gr):man.run[(run,g.id,str(rr['year']))]=rr;man.grid[(run,g.id,str(rr['year']))]=gr;man.flush();gp.upsert(run,g,rr)
    @staticmethod
    def _gridrow(c,g,y,a,sc,s,r,o):
        return {'run_id':r['run_id'],'grid_id':g.id,'year':y,'sensor_code':sc,'sensor_name':a.name(y),'collections':' + '.join(a.ids(y)),'start_date':f'{y}-01-01','end_exclusive':f'{y+1}-01-01','scene_discovered':s.discovered,'scene_cloud_pass':s.cloud_pass,'scene_local_pass':s.local_pass,'scene_included':s.included,'first_date':s.first,'last_date':s.last,'monthly_json':json.dumps(s.monthly,sort_keys=True),'method':c.method,'scale':c.scale,'crs':c.crs,'grid_req_m':c.grid_req,'grid_eff_m':c.grid_eff,'aoi_inter_pct':g.inter_pct,'valid_pct':r.get('valid_pct',''),'nodata_pct':r.get('nodata_pct',''),'obs_mean':'' if o is None else o.mean,'obs_median':'' if o is None else o.median,'obs_max':'' if o is None else o.maxv,'obs_eq1_pct':'' if o is None else o.eq1,'obs_le2_pct':'' if o is None else o.le2,'obs_ge5_pct':'' if o is None else o.ge5,'obs_ge10_pct':'' if o is None else o.ge10,'status':r.get('status',''),'technical_qc':r.get('technical_qc',''),'data_qc':r.get('data_qc',''),'review_codes':r.get('review_codes',''),'issue_codes':r.get('issue_codes',''),'spectral_path':r.get('spectral_path',''),'obscount_path':r.get('obscount_path','')}
    @staticmethod
    def _summary(c,run,rows,total,started,canceled,mosaics):
        st=[r.get('status','') for r in rows]; no_data_codes={'EMPTY_COLLECTION','NO_SCENE_AFTER_CLOUD_FILTER','NO_SCENE_AFTER_LOCAL_VALIDITY'}
        def truth(v): return str(v).strip().lower() in {'1','true','yes'}
        ok=0; rev=0; no_data=0; fail=0; vals=[]; obs=[]
        for r in rows:
            x=r.get('status','')
            if x in no_data_codes: no_data+=1
            elif x in {'OK','SKIPPED_EXISTING'}:
                if truth(r.get('review_required')) or str(r.get('data_qc','')).startswith('REVIEW'): rev+=1
                else: ok+=1
            elif x in {'OK_WITH_WARNING','LOW_VALID_COVERAGE'}: rev+=1
            else: fail+=1
            try:
                if r.get('valid_pct') not in ('',None):vals.append(float(r['valid_pct']))
            except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 681); fallback retained")
            try:
                if r.get('obs_mean') not in ('',None):obs.append(float(r['obs_mean']))
            except Exception:_geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 684); fallback retained")
        rs='RUN_CANCELLED' if canceled else 'RUN_PARTIAL' if fail else 'RUN_OK_WITH_REVIEW' if (rev or no_data) else 'RUN_OK'
        return {'tool':TOOL_NAME,'version':TOOL_VERSION,'run_id':run,'run_status':rs,'project':c.project,'sensor':c.sensor,'years':','.join(map(str,c.years)),'crs':c.crs,'scale':c.scale,'grid_req':c.grid_req,'grid_eff':c.grid_eff,'expected':total,'ok':ok,'review':rev,'no_data':no_data,'failed':fail,'mean_valid_pct':round(sum(vals)/len(vals),2) if vals else '','mean_observation_count':round(sum(obs)/len(obs),2) if obs else '','started':started,'finished':nowiso(),'mosaics':mosaics}
