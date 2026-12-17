# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import math, os, gc
from collections import Counter, defaultdict
import numpy as np
from .constants import LC, NEW_BUILT, EXPANSION, AUTHOR


def _field(layer,name,typ,width=0,precision=0):
    from osgeo import ogr
    fd=ogr.FieldDefn(name,typ)
    if width: fd.SetWidth(width)
    if precision: fd.SetPrecision(precision)
    layer.CreateField(fd)


def _copy_schema(src,out):
    d=src.GetLayerDefn()
    for i in range(d.GetFieldCount()): out.CreateField(d.GetFieldDefn(i))


def _direction(cx,cy,x,y):
    dx=x-cx; dy=y-cy; dist=math.hypot(dx,dy)
    if dist==0: return 0.0,0.0,'CENTER'
    az=(math.degrees(math.atan2(dx,dy))+360)%360; dirs=['N','NE','E','SE','S','SW','W','NW']; return dist,az,dirs[int(((az+22.5)%360)//45)]


class ZonalRasterStats:
    def __init__(self,paths):
        from osgeo import gdal
        self.gdal=gdal; self.ds={k:gdal.Open(v) for k,v in paths.items()}; self.ref=next(iter(self.ds.values())); self.gt=self.ref.GetGeoTransform(); self.inv=gdal.InvGeoTransform(self.gt)
    def _window(self,geom):
        gdal=self.gdal; env=geom.GetEnvelope()
        def pix(x,y): p=gdal.ApplyGeoTransform(self.inv,x,y); return int(math.floor(p[0])),int(math.floor(p[1]))
        c0,r0=pix(env[0],env[3]); c1,r1=pix(env[1],env[2]); c0=max(0,c0-1); r0=max(0,r0-1); c1=min(self.ref.RasterXSize,c1+2); r1=min(self.ref.RasterYSize,r1+2); return c0,r0,max(0,c1-c0),max(0,r1-r0)
    def stats(self,geom):
        from osgeo import ogr
        c0,r0,w,h=self._window(geom)
        if w<=0 or h<=0: return {}
        x0,y0=self.gdal.ApplyGeoTransform(self.gt,c0,r0); mem=self.gdal.GetDriverByName('MEM').Create('',w,h,1,self.gdal.GDT_Byte); mem.SetGeoTransform((x0,self.gt[1],0.0,y0,0.0,self.gt[5])); mem.SetProjection(self.ref.GetProjection()); mem.GetRasterBand(1).Fill(0)
        vds=ogr.GetDriverByName('Memory').CreateDataSource(''); ly=vds.CreateLayer('g',geom_type=ogr.wkbUnknown); f=ogr.Feature(ly.GetLayerDefn()); f.SetGeometry(geom); ly.CreateFeature(f); self.gdal.RasterizeLayer(mem,[1],ly,burn_values=[1],options=['ALL_TOUCHED=FALSE']); mask=mem.GetRasterBand(1).ReadAsArray().astype(bool)
        out={}
        for k,ds in self.ds.items():
            b=ds.GetRasterBand(1); a=b.ReadAsArray(c0,r0,w,h); nd=b.GetNoDataValue(); valid=mask&np.isfinite(a)
            if nd is not None: valid &= (a!=nd)
            vals=a[valid]
            if vals.size:
                u,n=np.unique(vals,return_counts=True); mode=float(u[int(np.argmax(n))]); out[k]={'count':int(vals.size),'mean':float(np.mean(vals)),'min':float(np.min(vals)),'max':float(np.max(vals)),'mode':mode}
            else: out[k]={'count':0,'mean':None,'min':None,'max':None,'mode':None}
        vds=None; mem=None; return out
    def close(self):
        for k in list(self.ds): self.ds[k]=None
        self.ref=None


class LEI:
    def __init__(self,base_lc,pixel_size):
        from osgeo import gdal
        self.gdal=gdal; self.ds=gdal.Open(base_lc); self.gt=self.ds.GetGeoTransform(); self.inv=gdal.InvGeoTransform(self.gt); self.pixel=float(pixel_size)
    def compute(self,geom,buffer_m,aoi=None):
        from osgeo import ogr
        ring=geom.Buffer(float(buffer_m)).Difference(geom)
        if aoi is not None: ring=ring.Intersection(aoi)
        if ring is None or ring.IsEmpty(): return None,'REVIEW'
        env=ring.GetEnvelope()
        def pix(x,y): p=self.gdal.ApplyGeoTransform(self.inv,x,y); return int(math.floor(p[0])),int(math.floor(p[1]))
        c0,r0=pix(env[0],env[3]); c1,r1=pix(env[1],env[2]); c0=max(0,c0-1); r0=max(0,r0-1); c1=min(self.ds.RasterXSize,c1+2); r1=min(self.ds.RasterYSize,r1+2); w=max(0,c1-c0); h=max(0,r1-r0)
        if w<=0 or h<=0: return None,'REVIEW'
        arr=self.ds.GetRasterBand(1).ReadAsArray(c0,r0,w,h); x0,y0=self.gdal.ApplyGeoTransform(self.gt,c0,r0); mem=self.gdal.GetDriverByName('MEM').Create('',w,h,1,self.gdal.GDT_Byte); mem.SetGeoTransform((x0,self.gt[1],0.0,y0,0.0,self.gt[5])); mem.SetProjection(self.ds.GetProjection()); mem.GetRasterBand(1).Fill(0)
        vds=ogr.GetDriverByName('Memory').CreateDataSource(''); ly=vds.CreateLayer('ring',geom_type=ogr.wkbUnknown); f=ogr.Feature(ly.GetLayerDefn()); f.SetGeometry(ring); ly.CreateFeature(f); self.gdal.RasterizeLayer(mem,[1],ly,burn_values=[1],options=['ALL_TOUCHED=TRUE']); mask=mem.GetRasterBand(1).ReadAsArray().astype(bool); valid=mask&(arr>0); denom=int(valid.sum()); built=int(np.count_nonzero(valid&(arr==2))); vds=None; mem=None
        if denom<=0: return None,'REVIEW'
        lei=built/float(denom)*100.0
        if lei<=1e-9: typ='OUTLYING'
        elif lei<=50.0: typ='EDGE_EXPANSION'
        else: typ='INFILLING'
        return lei,typ
    def close(self): self.ds=None


def largest_built_center(base_lc):
    from osgeo import gdal, ogr, osr
    ds=gdal.Open(base_lc); band=ds.GetRasterBand(1); mem=ogr.GetDriverByName('Memory').CreateDataSource(''); srs=osr.SpatialReference(); srs.ImportFromWkt(ds.GetProjectionRef()); ly=mem.CreateLayer('built',srs=srs,geom_type=ogr.wkbPolygon); _field(ly,'v',ogr.OFTInteger)
    # temporary mask MEM
    m=gdal.GetDriverByName('MEM').Create('',ds.RasterXSize,ds.RasterYSize,1,gdal.GDT_Byte); m.SetGeoTransform(ds.GetGeoTransform()); m.SetProjection(ds.GetProjectionRef()); mb=m.GetRasterBand(1); mb.Fill(0)
    bx,by=band.GetBlockSize(); bx=max(128,bx); by=max(128,by)
    for y in range(0,ds.RasterYSize,by):
        h=min(by,ds.RasterYSize-y)
        for x in range(0,ds.RasterXSize,bx):
            w=min(bx,ds.RasterXSize-x); a=band.ReadAsArray(x,y,w,h); mb.WriteArray((a==2).astype(np.uint8),x,y)
    mm=mb.GetMaskBand(); gdal.Polygonize(mb,mm,ly,0,options=['8CONNECTED=8']); mm=None; mb=None; largest=None; area=-1
    for f in ly:
        if int(f.GetField('v') or 0)!=1: continue
        g=f.GetGeometryRef()
        if g and g.GetArea()>area: largest=g.Clone(); area=g.GetArea()
    ds=None; m=None; mem=None
    if largest is None: return None
    c=largest.Centroid(); return (c.GetX(),c.GetY())


def _create_patch_layer(ds,name,srs):
    from osgeo import ogr
    if ds.GetLayerByName(name): ds.DeleteLayer(name)
    ly=ds.CreateLayer(name,srs=srs,geom_type=ogr.wkbMultiPolygon)
    fields=[('patch_id',ogr.OFTString,20),('base_year',ogr.OFTInteger,0),('target_year',ogr.OFTInteger,0),('base_lc',ogr.OFTInteger,0),('base_name',ogr.OFTString,50),('area_m2',ogr.OFTReal,0),('area_ha',ogr.OFTReal,0),('new_class',ogr.OFTInteger,0),('new_label',ogr.OFTString,30),('change_cf',ogr.OFTInteger,0),('d_ndvi',ogr.OFTReal,0),('d_ndbi',ogr.OFTReal,0),('d_mndwi',ogr.OFTReal,0),('d_savi',ogr.OFTReal,0),('d_bsi',ogr.OFTReal,0),('lei',ogr.OFTReal,0),('lei_buf_m',ogr.OFTReal,0),('exp_type',ogr.OFTString,24),('exp_code',ogr.OFTInteger,0),('distance_m',ogr.OFTReal,0),('azimuth',ogr.OFTReal,0),('direction',ogr.OFTString,8),('small',ogr.OFTInteger,0),('aoi_edge',ogr.OFTInteger,0),('review',ogr.OFTInteger,0),('review_pri',ogr.OFTString,5),('review_cd',ogr.OFTString,254),('review_st',ogr.OFTString,20),('author',ogr.OFTString,80),('run_id',ogr.OFTString,60)]
    for n,t,w in fields: _field(ly,n,t,w)
    return ly


def _set_fields(f,d):
    for k,v in d.items():
        idx=f.GetFieldIndex(k)
        if idx>=0 and v is not None:
            try: f.SetField(idx,v)
            except Exception: f.SetField(idx,str(v))


def _polygonize_condition_to_layer(raster_path, condition, out_layer, field_index=0):
    """Polygonize a binary condition entirely in GDAL MEM.

    This avoids filesystem-backed temporary GeoTIFF creation.  The previous
    implementation called GTiff Driver.Create() for a temporary patch mask and
    failed in QGIS/GDAL 3.12 on Windows with ``not a string or os.PathLike``.
    Only the transient MEM mask uses 0 as NoData; canonical P03 rasters retain
    distinct valid-zero and NoData codes.
    """
    from osgeo import gdal
    src=gdal.Open(str(raster_path))
    if src is None:
        raise RuntimeError(f'PATCH_MASK_SOURCE_OPEN_FAILED: {raster_path}')
    sb=src.GetRasterBand(1)
    if sb is None:
        src=None
        raise RuntimeError(f'PATCH_MASK_SOURCE_BAND_FAILED: {raster_path}')
    mem=gdal.GetDriverByName('MEM').Create('',int(src.RasterXSize),int(src.RasterYSize),1,gdal.GDT_Byte)
    if mem is None:
        sb=None; src=None
        raise RuntimeError('PATCH_MASK_MEM_CREATE_FAILED')
    mem.SetGeoTransform(src.GetGeoTransform()); mem.SetProjection(src.GetProjectionRef())
    mb=mem.GetRasterBand(1); mb.SetNoDataValue(0); mb.Fill(0)
    bx,by=sb.GetBlockSize(); bx=max(128,int(bx or 0)); by=max(128,int(by or 0))
    for y in range(0,src.RasterYSize,by):
        h=min(by,src.RasterYSize-y)
        for x in range(0,src.RasterXSize,bx):
            w=min(bx,src.RasterXSize-x)
            a=sb.ReadAsArray(x,y,w,h)
            if a is None: continue
            mb.WriteArray(condition(a).astype(np.uint8),x,y)
    try: mb.FlushCache(); mem.FlushCache()
    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 148); fallback retained")
    mask=mb.GetMaskBand()
    gdal.Polygonize(mb,mask,out_layer,int(field_index),options=['8CONNECTED=8'])
    mask=None; mb=None; mem=None; sb=None; src=None; gc.collect()

def build_outputs(gpkg_path,common_aoi_gpkg,base,change,base_year,target_year,resolution,min_patch_pixels,run_id,large_review_m2=10000.0,feedback=None):
    from osgeo import gdal, ogr, osr
    if os.path.exists(gpkg_path): os.remove(gpkg_path)
    drv=ogr.GetDriverByName('GPKG'); ds=drv.CreateDataSource(gpkg_path); srs=osr.SpatialReference(); r=gdal.Open(base['LAND_COVER']); srs.ImportFromWkt(r.GetProjectionRef()); r=None
    # common AOI
    ads=ogr.Open(common_aoi_gpkg); aly=ads.GetLayerByName('aoi_common'); aoi=None
    for f in aly:
        g=f.GetGeometryRef(); aoi=g.Clone() if aoi is None else aoi.Union(g)
    ads=None
    aoly=ds.CreateLayer('aoi_common',srs=srs,geom_type=ogr.wkbMultiPolygon); _field(aoly,'id',ogr.OFTInteger); af=ogr.Feature(aoly.GetLayerDefn()); af.SetField('id',1); af.SetGeometry(aoi); aoly.CreateFeature(af)
    rawly=_create_patch_layer(ds,'raw_new_built_patches',srs)
    mem=ogr.GetDriverByName('Memory').CreateDataSource(''); ply=mem.CreateLayer('p',srs=srs,geom_type=ogr.wkbPolygon); _field(ply,'v',ogr.OFTInteger)
    _polygonize_condition_to_layer(change['RAW_NEW_BUILT'],lambda a:a==1,ply,0)
    stats=ZonalRasterStats({'base_lc':base['LAND_COVER'],'new':change['NEW_BUILT_EVIDENCE'],'chg':change['CHANGE_EVIDENCE'],'ndvi':change['DELTA_NDVI'],'ndbi':change['DELTA_NDBI'],'mndwi':change['DELTA_MNDWI'],'savi':change['DELTA_SAVI'],'bsi':change['DELTA_BSI']}); lei=LEI(base['LAND_COVER'],resolution); center=largest_built_center(base['LAND_COVER']); boundary=aoi.Boundary(); rows=[]; idx=0; mmu=float(min_patch_pixels)*float(resolution)*float(resolution)
    for pf in ply:
        if feedback is not None and feedback.isCanceled(): raise InterruptedError('Cancelled')
        if int(pf.GetField('v') or 0)!=1: continue
        g=pf.GetGeometryRef().Clone().Intersection(aoi)
        if g is None or g.IsEmpty(): continue
        parts=[g.GetGeometryRef(i).Clone() for i in range(g.GetGeometryCount())] if g.GetGeometryName().upper()=='MULTIPOLYGON' else [g]
        for gg in parts:
            if gg is None or gg.IsEmpty(): continue
            idx+=1; z=stats.stats(gg); base_lc=int((z.get('base_lc') or {}).get('mode') or 8); nc=int((z.get('new') or {}).get('mode') or 3); ch=int((z.get('chg') or {}).get('min') or 1); area=gg.GetArea(); lv,et=lei.compute(gg,float(resolution),aoi); c=gg.Centroid(); dist=az=None; direc=''
            if center: dist,az,direc=_direction(center[0],center[1],c.GetX(),c.GetY())
            small=1 if area<mmu else 0; edge=1 if gg.Intersects(boundary) else 0; review=[]; pri=''
            if nc in (3,4): review.append(NEW_BUILT.get(nc,'REVIEW')); pri='P2'
            if base_lc in (1,7): review.append('WATER_WET_TO_BUILT'); pri='P1'
            if base_lc in (4,6) and not pri: review.append('VEGETATION_TO_BUILT'); pri='P2'
            if small: review.append('SMALL_PATCH'); pri=pri or 'P3'
            if edge: review.append('AOI_BOUNDARY_PATCH'); pri=pri or 'P3'
            if area>=large_review_m2 and nc in (1,2): review.append('LARGE_NEW_BUILT_PATCH'); pri='P1'
            vals={'patch_id':f'P{idx:07d}','base_year':base_year,'target_year':target_year,'base_lc':base_lc,'base_name':LC.get(base_lc,'UNKNOWN'),'area_m2':area,'area_ha':area/10000.0,'new_class':nc,'new_label':NEW_BUILT.get(nc,''),'change_cf':ch,'d_ndvi':(z.get('ndvi') or {}).get('mean'),'d_ndbi':(z.get('ndbi') or {}).get('mean'),'d_mndwi':(z.get('mndwi') or {}).get('mean'),'d_savi':(z.get('savi') or {}).get('mean'),'d_bsi':(z.get('bsi') or {}).get('mean'),'lei':lv,'lei_buf_m':resolution,'exp_type':et,'exp_code':{'INFILLING':1,'EDGE_EXPANSION':2,'OUTLYING':3}.get(et,0),'distance_m':dist,'azimuth':az,'direction':direc,'small':small,'aoi_edge':edge,'review':1 if review else 0,'review_pri':pri,'review_cd':';'.join(dict.fromkeys(review)),'review_st':'UNREVIEWED','author':AUTHOR,'run_id':run_id}
            nf=ogr.Feature(rawly.GetLayerDefn()); _set_fields(nf,vals); mg=ogr.Geometry(ogr.wkbMultiPolygon); mg.AddGeometry(gg) if gg.GetGeometryName().upper()=='POLYGON' else [mg.AddGeometry(gg.GetGeometryRef(j)) for j in range(gg.GetGeometryCount())]; nf.SetGeometry(mg); rawly.CreateFeature(nf); rows.append(vals)
    stats.close(); lei.close(); ply=None; mem=None; gc.collect()
    # Derived layers
    def copy_filtered(name,predicate):
        out=_create_patch_layer(ds,name,srs); rawly.ResetReading()
        for sf in rawly:
            d={rawly.GetLayerDefn().GetFieldDefn(i).GetName():sf.GetField(i) for i in range(rawly.GetLayerDefn().GetFieldCount())}
            if not predicate(d): continue
            nf=ogr.Feature(out.GetLayerDefn()); _set_fields(nf,d); nf.SetGeometry(sf.GetGeometryRef().Clone()); out.CreateFeature(nf)
    copy_filtered('analytic_new_built_patches',lambda d:d['new_class'] in (1,2) and float(d['area_m2'] or 0)>=mmu)
    copy_filtered('infill_patches',lambda d:d['new_class'] in (1,2) and float(d['area_m2'] or 0)>=mmu and d['exp_type']=='INFILLING')
    copy_filtered('edge_expansion_patches',lambda d:d['new_class'] in (1,2) and float(d['area_m2'] or 0)>=mmu and d['exp_type']=='EDGE_EXPANSION')
    copy_filtered('outlying_patches',lambda d:d['new_class'] in (1,2) and float(d['area_m2'] or 0)>=mmu and d['exp_type']=='OUTLYING')
    copy_filtered('qa_review_locations',lambda d:int(d['review'] or 0)==1)
    # Urban center point
    uly=ds.CreateLayer('urban_center',srs=srs,geom_type=ogr.wkbPoint); _field(uly,'method',ogr.OFTString,50); _field(uly,'base_year',ogr.OFTInteger)
    if center:
        uf=ogr.Feature(uly.GetLayerDefn()); uf.SetField('method','LARGEST_BASE_BUILT_CLUSTER'); uf.SetField('base_year',base_year); p=ogr.Geometry(ogr.wkbPoint); p.AddPoint(*center); uf.SetGeometry(p); uly.CreateFeature(uf)
    # Built-loss review polygons
    blly=ds.CreateLayer('built_loss_review',srs=srs,geom_type=ogr.wkbMultiPolygon); _field(blly,'loss_id',ogr.OFTString,20); _field(blly,'area_m2',ogr.OFTReal); _field(blly,'area_ha',ogr.OFTReal); _field(blly,'review_st',ogr.OFTString,20); _field(blly,'author',ogr.OFTString,80)
    bmem=ogr.GetDriverByName('Memory').CreateDataSource(''); bpoly=bmem.CreateLayer('p',srs=srs,geom_type=ogr.wkbPolygon); _field(bpoly,'v',ogr.OFTInteger)
    _polygonize_condition_to_layer(change['BUILT_LOSS'],lambda a:a==1,bpoly,0); bi=0
    for bf in bpoly:
        if int(bf.GetField('v') or 0)!=1: continue
        gg=bf.GetGeometryRef().Clone().Intersection(aoi)
        if gg is None or gg.IsEmpty(): continue
        bi+=1; nf=ogr.Feature(blly.GetLayerDefn()); nf.SetField('loss_id',f'L{bi:07d}'); nf.SetField('area_m2',gg.GetArea()); nf.SetField('area_ha',gg.GetArea()/10000.0); nf.SetField('review_st','UNREVIEWED'); nf.SetField('author',AUTHOR); mg=ogr.Geometry(ogr.wkbMultiPolygon)
        if gg.GetGeometryName().upper()=='POLYGON': mg.AddGeometry(gg)
        else:
            for j in range(gg.GetGeometryCount()): mg.AddGeometry(gg.GetGeometryRef(j))
        nf.SetGeometry(mg); blly.CreateFeature(nf)
    bpoly=None; bmem=None; gc.collect()
    # Summaries are computed before the GPKG is closed, avoiding a second update
    # handle to the same file while OGR Layer wrappers are still alive on Windows.
    source=defaultdict(float); typ=defaultdict(float); dire=defaultdict(float)
    for r in rows:
        if r['new_class'] not in (1,2) or r['small']: continue
        source[r['base_name']]+=r['area_ha']; typ[r['exp_type']]+=r['area_ha']; dire[r['direction']]+=r['area_ha']
    sly=ds.CreateLayer('growth_direction',geom_type=ogr.wkbNone); _field(sly,'direction',ogr.OFTString,8); _field(sly,'area_ha',ogr.OFTReal)
    tly=ds.CreateLayer('expansion_summary',geom_type=ogr.wkbNone); _field(tly,'exp_type',ogr.OFTString,24); _field(tly,'area_ha',ogr.OFTReal)
    for k,v in sorted(dire.items()):
        sf=ogr.Feature(sly.GetLayerDefn()); sf.SetField('direction',k); sf.SetField('area_ha',v); sly.CreateFeature(sf); sf=None
    for k,v in sorted(typ.items()):
        tf=ogr.Feature(tly.GetLayerDefn()); tf.SetField('exp_type',k); tf.SetField('area_ha',v); tly.CreateFeature(tf); tf=None
    # Explicitly release Layer/Feature wrappers before the datasource itself.
    af=None; aoly=None; rawly=None; uly=None; blly=None; sly=None; tly=None
    ds=None; gc.collect()
    return rows,{'source':[{'class':k,'area_ha':v} for k,v in sorted(source.items(),key=lambda x:-x[1])],'type':[{'expansion_type':k,'area_ha':v} for k,v in sorted(typ.items(),key=lambda x:-x[1])],'direction':[{'direction':k,'area_ha':v} for k,v in sorted(dire.items(),key=lambda x:-x[1])],'urban_center':center,'mmu_m2':mmu}
