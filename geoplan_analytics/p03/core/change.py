# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import os, gc
import numpy as np
from .constants import INDEX_ORDER, NODATA_FLOAT, GTIFF_OPTIONS, OVERVIEWS, TRANS_GROUP, NEW_BUILT, QA_BITS
from ..utils.io_utils import ensure_dir, atomic_replace_retry, unique_partial_path, close_gdal_dataset


def transition_group(base,target):
    out=np.full(base.shape,255,np.uint8)
    valid=(base>0)&(target>0)
    out[valid]=90
    out[valid&(base==target)]=0
    out[valid&np.isin(base,[4,5])&(target==2)]=10
    out[valid&(base==6)&(target==2)]=11
    out[valid&(base==3)&(target==2)]=12
    out[valid&np.isin(base,[1,7])&(target==2)]=13
    out[valid&(base==2)&(target!=2)]=20
    out[valid&np.isin(base,[4,5,6])&np.isin(target,[4,5,6])&(base!=target)]=30
    out[valid&np.isin(base,[1,7])&np.isin(target,[1,7])&(base!=target)]=40
    out[valid&((base==3)|(target==3))&(base!=target)&(target!=2)]=50
    return out


def new_built_decision(base_lc,target_lc,base_conf,target_conf,deltas,target_indices,epsilon=0.05,comparability_cap=4,cross_sensor=False):
    valid=(base_lc>0)&(target_lc>0)
    change_conf=np.minimum(np.minimum(base_conf,target_conf),np.uint8(comparability_cap)).astype(np.uint8)
    raw_bool=valid&(base_lc!=2)&(target_lc==2)
    loss_bool=valid&(base_lc==2)&(target_lc!=2)
    raw=np.full(base_lc.shape,255,np.uint8); raw[valid]=raw_bool[valid].astype(np.uint8)
    loss=np.full(base_lc.shape,255,np.uint8); loss[valid]=loss_bool[valid].astype(np.uint8)
    ndbi=deltas['NDBI']>=epsilon
    vegloss=(deltas['NDVI']<=-epsilon)|(deltas['SAVI']<=-epsilon)
    bsi=deltas['BSI']>=epsilon
    water_conflict=(target_indices['MNDWI']>=0.20)|(base_lc==1)|(base_lc==7)
    out=np.zeros(base_lc.shape,np.uint8); out[~valid]=5
    critical=raw_bool & (water_conflict | cross_sensor)
    out[critical]=4
    strong=raw_bool & (~critical) & (change_conf>=3) & ndbi & (vegloss|bsi)
    out[strong]=1
    moderate=raw_bool & (~critical) & (out==0) & (change_conf>=2) & (ndbi|vegloss|bsi)
    out[moderate]=2
    limited=raw_bool & (~critical) & (out==0)
    out[limited]=3
    return out,raw,loss,change_conf,ndbi,vegloss,bsi,water_conflict


def _build_overviews(path,resample='NEAREST'):
    from osgeo import gdal
    ds=gdal.Open(path,gdal.GA_Update)
    if ds:
        try: ds.BuildOverviews(resample,OVERVIEWS)
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 52); fallback retained")
        ds=None


def _create_output_dataset(drv, path, width, height, dtype, nodata, geotransform, projection, description):
    """Create one GeoTIFF while guaranteeing the child Band wrapper is released.

    This helper intentionally keeps the GDAL Band reference local.  On Windows,
    a surviving Band wrapper holds its parent Dataset/file handle open even when
    all other Dataset references are dropped.  Returning only the Dataset avoids
    the hidden second reference that previously locked the final QA raster.
    """
    ds=drv.Create(path,width,height,1,dtype,options=GTIFF_OPTIONS)
    if ds is None:
        raise RuntimeError(f'CHANGE_OUTPUT_CREATE_FAILED: {path}')
    ds.SetGeoTransform(geotransform)
    ds.SetProjection(projection)
    band=ds.GetRasterBand(1)
    if band is None:
        ds=None
        raise RuntimeError(f'CHANGE_OUTPUT_BAND_FAILED: {path}')
    band.SetNoDataValue(nodata)
    band.SetDescription(description)
    try:
        band.FlushCache()
    except Exception:
        _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 77); fallback retained")
    band=None
    return ds


def process_change(base,target,out_dir,params,comparability,overwrite=False,feedback=None):
    from osgeo import gdal
    ensure_dir(out_dir)
    b_lc=gdal.Open(base['LAND_COVER']); t_lc=gdal.Open(target['LAND_COVER']); b_cf=gdal.Open(base['LC_CONFIDENCE']); t_cf=gdal.Open(target['LC_CONFIDENCE'])
    if any(x is None for x in (b_lc,t_lc,b_cf,t_cf)): raise RuntimeError('CHANGE_INPUT_OPEN_FAILED')
    refs=[gdal.Open(base[n]) for n in INDEX_ORDER]+[gdal.Open(target[n]) for n in INDEX_ORDER]
    if any(x is None for x in refs): raise RuntimeError('CHANGE_INDEX_OPEN_FAILED')
    ref=b_lc; w,h=ref.RasterXSize,ref.RasterYSize; gt=ref.GetGeoTransform(); proj=ref.GetProjectionRef(); drv=gdal.GetDriverByName('GTiff')
    paths={}
    for i,n in enumerate(INDEX_ORDER,1): paths['DELTA_'+n]=os.path.join(out_dir,f'{i:02d}_delta_{n.lower()}.tif')
    paths.update({
      'TRANSITION_CODE':os.path.join(out_dir,'07_land_cover_transition_code.tif'),
      'TRANSITION_GROUP':os.path.join(out_dir,'08_land_cover_transition_group.tif'),
      'CHANGE_EVIDENCE':os.path.join(out_dir,'09_change_evidence.tif'),
      'RAW_NEW_BUILT':os.path.join(out_dir,'10_raw_new_built.tif'),
      'NEW_BUILT_EVIDENCE':os.path.join(out_dir,'11_new_built_evidence.tif'),
      'BUILT_LOSS':os.path.join(out_dir,'12_built_loss_review.tif'),
      'BUILT_INTENSIFICATION':os.path.join(out_dir,'13_built_intensification_candidate.tif'),
      'QA_MASK':os.path.join(out_dir,'14_qa_mask.tif'),
    })
    if (not overwrite) and all(os.path.exists(p) for p in paths.values()):
        for ds in [b_lc,t_lc,b_cf,t_cf]+refs: ds=None
        return paths
    outs={}; tmps={}
    for k,p in paths.items():
        t=unique_partial_path(p)
        if k.startswith('DELTA_'): dtype=gdal.GDT_Float32; nd=NODATA_FLOAT
        elif k=='TRANSITION_CODE': dtype=gdal.GDT_UInt16; nd=0
        elif k=='QA_MASK': dtype=gdal.GDT_UInt16; nd=65535
        elif k=='TRANSITION_GROUP': dtype=gdal.GDT_Byte; nd=255
        elif k in ('RAW_NEW_BUILT','BUILT_LOSS','BUILT_INTENSIFICATION'): dtype=gdal.GDT_Byte; nd=255
        elif k=='NEW_BUILT_EVIDENCE': dtype=gdal.GDT_Byte; nd=5
        else: dtype=gdal.GDT_Byte; nd=0
        outs[k]=_create_output_dataset(drv,t,w,h,dtype,nd,gt,proj,k.lower())
        tmps[k]=t
    bx,by=ref.GetRasterBand(1).GetBlockSize(); bx=max(128,bx); by=max(128,by)
    idx_b={n:refs[i] for i,n in enumerate(INDEX_ORDER)}; idx_t={n:refs[i+len(INDEX_ORDER)] for i,n in enumerate(INDEX_ORDER)}
    eps=float(params['change_epsilon']); cap=int(comparability['evidence_cap']); cross=bool(comparability['cross_sensor'])
    for y in range(0,h,by):
        hh=min(by,h-y)
        for x in range(0,w,bx):
            if feedback is not None and feedback.isCanceled(): raise InterruptedError('Cancelled')
            ww=min(bx,w-x)
            bl=b_lc.GetRasterBand(1).ReadAsArray(x,y,ww,hh).astype(np.uint8); tl=t_lc.GetRasterBand(1).ReadAsArray(x,y,ww,hh).astype(np.uint8)
            bc=b_cf.GetRasterBand(1).ReadAsArray(x,y,ww,hh).astype(np.uint8); tc=t_cf.GetRasterBand(1).ReadAsArray(x,y,ww,hh).astype(np.uint8)
            deltas={}; tarr={}
            for n in INDEX_ORDER:
                ba=idx_b[n].GetRasterBand(1).ReadAsArray(x,y,ww,hh).astype(np.float32); ta=idx_t[n].GetRasterBand(1).ReadAsArray(x,y,ww,hh).astype(np.float32)
                valid=(ba!=NODATA_FLOAT)&(ta!=NODATA_FLOAT)&np.isfinite(ba)&np.isfinite(ta)
                d=np.full(ba.shape,NODATA_FLOAT,np.float32); d[valid]=ta[valid]-ba[valid]; deltas[n]=d; tarr[n]=ta; outs['DELTA_'+n].GetRasterBand(1).WriteArray(d,x,y)
            valid=(bl>0)&(tl>0)
            code=np.zeros(bl.shape,np.uint16); code[valid]=(bl[valid].astype(np.uint16)*100+tl[valid].astype(np.uint16))
            grp=transition_group(bl,tl)
            nb,raw,loss,chconf,ndbi,vegloss,bsi,water_conflict=new_built_decision(bl,tl,bc,tc,deltas,tarr,eps,cap,cross)
            intens_bool=valid&(bl!=2)&(tl!=2)&(deltas['NDBI']>=eps)&((deltas['NDVI']<=-eps)|(deltas['SAVI']<=-eps))&(tarr['MNDWI']<params['water_mndwi'])
            intens=np.full(bl.shape,255,np.uint8); intens[valid]=intens_bool[valid].astype(np.uint8)
            qa=np.full(bl.shape,65535,np.uint16); qa[valid]=0
            qa[(bc>0)&(bc<3)] |= QA_BITS['LOW_BASE_EVIDENCE']; qa[(tc>0)&(tc<3)] |= QA_BITS['LOW_TARGET_EVIDENCE']
            if cross: qa[valid] |= QA_BITS['CROSS_SENSOR']
            if comparability['month_match_ratio'] and comparability['month_match_ratio']<0.90: qa[valid] |= QA_BITS['TEMPORAL_MONTH_MISMATCH']
            if comparability['resolution_harmonized']: qa[valid] |= QA_BITS['RESOLUTION_HARMONIZED']
            if comparability['crs_harmonized']: qa[valid] |= QA_BITS['CRS_HARMONIZED']
            qa[(raw==1)&np.isin(bl,[1,7])] |= QA_BITS['WATER_WET_TO_BUILT']
            qa[loss==1] |= QA_BITS['BUILT_LOSS']
            qa[valid&((bl==8)|(tl==8))] |= QA_BITS['MIXED_UNCERTAIN_TRANSITION']
            outs['TRANSITION_CODE'].GetRasterBand(1).WriteArray(code,x,y); outs['TRANSITION_GROUP'].GetRasterBand(1).WriteArray(grp,x,y); outs['CHANGE_EVIDENCE'].GetRasterBand(1).WriteArray(chconf,x,y); outs['RAW_NEW_BUILT'].GetRasterBand(1).WriteArray(raw,x,y); outs['NEW_BUILT_EVIDENCE'].GetRasterBand(1).WriteArray(nb,x,y); outs['BUILT_LOSS'].GetRasterBand(1).WriteArray(loss,x,y); outs['BUILT_INTENSIFICATION'].GetRasterBand(1).WriteArray(intens,x,y); outs['QA_MASK'].GetRasterBand(1).WriteArray(qa,x,y)
    b_lc=close_gdal_dataset(b_lc); t_lc=close_gdal_dataset(t_lc); b_cf=close_gdal_dataset(b_cf); t_cf=close_gdal_dataset(t_cf)
    for i in range(len(refs)):
        close_gdal_dataset(refs[i]); refs[i]=None
    idx_b.clear(); idx_t.clear(); refs.clear()
    for k in list(outs.keys()):
        d=outs.get(k)
        b=d.GetRasterBand(1) if d is not None else None
        if b is not None:
            try:
                if k=='TRANSITION_GROUP': b.SetCategoryNames([TRANS_GROUP.get(i,'') for i in range(0,91)])
                elif k=='NEW_BUILT_EVIDENCE': b.SetCategoryNames([NEW_BUILT[i] for i in range(0,6)])
                elif k=='CHANGE_EVIDENCE': b.SetCategoryNames(['NoData','REVIEW','LIMITED','MODERATE','STRONG'])
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 161); fallback retained")
            try: b.FlushCache()
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 164); fallback retained")
        b=None
        if d is not None:
            try: d.FlushCache()
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 168); fallback retained")
            close_gdal_dataset(d)
        outs[k]=None
        d=None
    outs.clear()
    # Drop the read-only reference alias as well before Windows file finalization.
    # It does not point at outputs, but clearing all GDAL wrappers here makes the
    # lifecycle deterministic and easier to audit.
    ref=None
    gc.collect()
    for k,p in paths.items():
        atomic_replace_retry(tmps[k],p)
        _build_overviews(p,'AVERAGE' if k.startswith('DELTA_') else 'NEAREST')
    return paths
