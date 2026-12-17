# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import os, gc
import numpy as np
from .constants import COMMON_BANDS, INDEX_ORDER, NODATA_FLOAT, GTIFF_OPTIONS, OVERVIEWS, LC
from ..utils.io_utils import ensure_dir, atomic_replace_retry, unique_partial_path, close_gdal_dataset


def ratio(num,den,valid,eps=1e-10):
    out=np.full(num.shape,NODATA_FLOAT,np.float32)
    good=valid & np.isfinite(num) & np.isfinite(den) & (np.abs(den)>eps)
    out[good]=(num[good]/den[good]).astype(np.float32)
    return out


def indices_from_bands(b,L=0.5,valid=None):
    if valid is None: valid=np.ones(np.asarray(b['red']).shape,bool)
    blue=np.asarray(b['blue'],np.float32); green=np.asarray(b['green'],np.float32); red=np.asarray(b['red'],np.float32); nir=np.asarray(b['nir'],np.float32); s1=np.asarray(b['swir1'],np.float32)
    return {
        'NDVI':ratio(nir-red,nir+red,valid),
        'NDBI':ratio(s1-nir,s1+nir,valid),
        'MNDWI':ratio(green-s1,green+s1,valid),
        'SAVI':ratio((1.0+L)*(nir-red),nir+red+L,valid),
        'NDMI':ratio(nir-s1,nir+s1,valid),
        'BSI':ratio((s1+red)-(nir+blue),(s1+red)+(nir+blue),valid),
    }


def observation_evidence(obs,insuf_max=2,moderate_start=5,strong_start=10):
    a=np.asarray(obs)
    e=np.zeros(a.shape,np.uint8); valid=np.isfinite(a)&(a>0)
    e[valid&(a<=insuf_max)]=1
    e[valid&(a>insuf_max)&(a<moderate_start)]=2
    e[valid&(a>=moderate_start)&(a<strong_start)]=3
    e[valid&(a>=strong_start)]=4
    return e


def _margin_grade(margin):
    m=np.asarray(margin,np.float32); g=np.ones(m.shape,np.uint8)
    g[m>=0.02]=2; g[m>=0.05]=3; g[m>=0.10]=4
    return g


def classify_harmonized(idx,obs_evidence,th):
    ndvi=idx['NDVI']; ndbi=idx['NDBI']; mndwi=idx['MNDWI']; ndmi=idx['NDMI']; bsi=idx['BSI']
    valid=(obs_evidence>0)
    for a in (ndvi,ndbi,mndwi,ndmi,bsi): valid &= np.isfinite(a)&(a!=NODATA_FLOAT)
    c=np.zeros(ndvi.shape,np.uint8); sg=np.zeros(ndvi.shape,np.uint8)
    active=valid.copy()
    # Water
    m=active & (mndwi>=th['water_mndwi']) & (ndvi<th['water_ndvi_max'])
    c[m]=1; sg[m]=_margin_grade(np.minimum(mndwi-th['water_mndwi'],th['water_ndvi_max']-ndvi))[m]; active &= ~m
    # Wet/flooded vegetation candidate
    m=active & (mndwi>=th['wet_mndwi_min']) & (mndwi<th['water_mndwi']) & (ndvi>=th['wet_ndvi_min']) & (ndmi>=th['wet_ndmi_min'])
    c[m]=7; sg[m]=_margin_grade(np.minimum.reduce([mndwi-th['wet_mndwi_min'],th['water_mndwi']-mndwi,ndvi-th['wet_ndvi_min'],ndmi-th['wet_ndmi_min']]))[m]; active &= ~m
    # Built spectral
    m=active & (ndbi>=th['built_ndbi']) & (ndvi<=th['built_ndvi_max']) & (mndwi<th['water_mndwi'])
    c[m]=2; sg[m]=_margin_grade(np.minimum.reduce([ndbi-th['built_ndbi'],th['built_ndvi_max']-ndvi,th['water_mndwi']-mndwi]))[m]; active &= ~m
    # Bare/open surface
    m=active & (bsi>=th['bare_bsi']) & (ndvi<th['sparse_ndvi_min']) & (mndwi<th['water_mndwi'])
    c[m]=3; sg[m]=_margin_grade(np.minimum.reduce([bsi-th['bare_bsi'],th['sparse_ndvi_min']-ndvi,th['water_mndwi']-mndwi]))[m]; active &= ~m
    # Dense vegetation
    m=active & (ndvi>=th['dense_ndvi']) & (ndbi<th['built_ndbi']) & (mndwi<th['water_mndwi'])
    c[m]=4; sg[m]=_margin_grade(np.minimum.reduce([ndvi-th['dense_ndvi'],th['built_ndbi']-ndbi,th['water_mndwi']-mndwi]))[m]; active &= ~m
    # Agricultural/herbaceous candidate: moderate-high vegetation with low bare/built tendency.
    m=active & (ndvi>=th['agri_ndvi_min']) & (ndvi<th['agri_ndvi_max']) & (ndbi<th['built_ndbi']) & (bsi<th['agri_bsi_max']) & (mndwi<th['water_mndwi'])
    c[m]=6; sg[m]=_margin_grade(np.minimum.reduce([ndvi-th['agri_ndvi_min'],th['agri_ndvi_max']-ndvi,th['built_ndbi']-ndbi,th['agri_bsi_max']-bsi]))[m]; active &= ~m
    # Low/sparse vegetation
    m=active & (ndvi>=th['sparse_ndvi_min']) & (ndvi<th['sparse_ndvi_max']) & (ndbi<th['built_ndbi']) & (mndwi<th['water_mndwi'])
    c[m]=5; sg[m]=_margin_grade(np.minimum.reduce([ndvi-th['sparse_ndvi_min'],th['sparse_ndvi_max']-ndvi,th['built_ndbi']-ndbi]))[m]; active &= ~m
    # Mixed / uncertain - valid but not separable by transparent rules.
    c[active]=8; sg[active]=1
    conf=np.minimum(obs_evidence,sg).astype(np.uint8); conf[~valid]=0
    return c,conf,sg


def _create_period_output(drv,path,width,height,dtype,nodata,gt,proj,description):
    """Create a period output and release the child Band wrapper immediately."""
    d=drv.Create(path,width,height,1,dtype,options=GTIFF_OPTIONS)
    if d is None:
        raise RuntimeError(f'PERIOD_OUTPUT_CREATE_FAILED: {path}')
    d.SetGeoTransform(gt); d.SetProjection(proj)
    b=d.GetRasterBand(1)
    if b is None:
        d=None
        raise RuntimeError(f'PERIOD_OUTPUT_BAND_FAILED: {path}')
    b.SetNoDataValue(nodata); b.SetDescription(description)
    try: b.FlushCache()
    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 89); fallback retained")
    b=None
    return d


def _build_overviews(path,resample):
    from osgeo import gdal
    ds=gdal.Open(path,gdal.GA_Update)
    if ds:
        try: ds.BuildOverviews(resample,OVERVIEWS)
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 99); fallback retained")
        ds=None


def process_period(spectral_path,obs_path,out_dir,year,params,overwrite=False,feedback=None):
    from osgeo import gdal
    ensure_dir(out_dir)
    src=gdal.Open(spectral_path,gdal.GA_ReadOnly); obsds=gdal.Open(obs_path,gdal.GA_ReadOnly)
    if src is None or obsds is None: raise RuntimeError('SPECTRAL_PERIOD_OPEN_FAILED')
    if src.RasterCount!=6: raise RuntimeError(f'BAND_SCHEMA_FAILED: expected 6, got {src.RasterCount}')
    paths={n:os.path.join(out_dir,f'{n.lower()}_{year}.tif') for n in INDEX_ORDER}
    paths['EVIDENCE']=os.path.join(out_dir,f'observation_evidence_{year}.tif')
    paths['LAND_COVER']=os.path.join(out_dir,f'harmonized_land_cover_{year}.tif')
    paths['LC_CONFIDENCE']=os.path.join(out_dir,f'land_cover_confidence_{year}.tif')
    if (not overwrite) and all(os.path.exists(p) for p in paths.values()):
        src=None; obsds=None; return paths
    drv=gdal.GetDriverByName('GTiff'); gt=src.GetGeoTransform(); proj=src.GetProjectionRef(); w=src.RasterXSize; h=src.RasterYSize
    outs={}; tmp={}
    for n in INDEX_ORDER:
        p=paths[n]; t=unique_partial_path(p)
        outs[n]=_create_period_output(drv,t,w,h,gdal.GDT_Float32,NODATA_FLOAT,gt,proj,n)
        tmp[n]=t
    for n,desc in [('EVIDENCE','observation_evidence'),('LAND_COVER','harmonized_land_cover'),('LC_CONFIDENCE','land_cover_confidence')]:
        p=paths[n]; t=unique_partial_path(p)
        outs[n]=_create_period_output(drv,t,w,h,gdal.GDT_Byte,0,gt,proj,desc)
        tmp[n]=t
    bx,by=src.GetRasterBand(1).GetBlockSize(); bx=max(128,bx); by=max(128,by)
    nodata=[src.GetRasterBand(i).GetNoDataValue() for i in range(1,7)]
    for y in range(0,h,by):
        hh=min(by,h-y)
        for x in range(0,w,bx):
            if feedback is not None and feedback.isCanceled(): raise InterruptedError('Cancelled')
            ww=min(bx,w-x); bands={}; valid=np.ones((hh,ww),bool)
            for i,n in enumerate(COMMON_BANDS,1):
                a=src.GetRasterBand(i).ReadAsArray(x,y,ww,hh).astype(np.float32,copy=False); bands[n]=a; valid &= np.isfinite(a)
                if nodata[i-1] is not None: valid &= (a!=nodata[i-1])
            obs=obsds.GetRasterBand(1).ReadAsArray(x,y,ww,hh); valid &= np.isfinite(obs)&(obs>0)
            idx=indices_from_bands(bands,float(params['savi_l']),valid)
            ev=observation_evidence(obs,int(params['evid_insuf_max']),int(params['evid_moderate_start']),int(params['evid_strong_start']))
            lc,conf,_=classify_harmonized(idx,ev,params)
            for n in INDEX_ORDER: outs[n].GetRasterBand(1).WriteArray(idx[n],x,y)
            outs['EVIDENCE'].GetRasterBand(1).WriteArray(ev,x,y); outs['LAND_COVER'].GetRasterBand(1).WriteArray(lc,x,y); outs['LC_CONFIDENCE'].GetRasterBand(1).WriteArray(conf,x,y)
    src=close_gdal_dataset(src); obsds=close_gdal_dataset(obsds)
    # Close every output explicitly before rename.  Do not keep the loop's last
    # Dataset object alive: on Windows that leaves the final TIFF locked.
    for n in list(outs.keys()):
        d=outs.get(n)
        b=d.GetRasterBand(1) if d is not None else None
        if b is not None:
            # Category names are convenience metadata only.  They must never
            # abort the analytical run because of a GDAL/SWIG binding quirk.
            try:
                if n=='LAND_COVER': b.SetCategoryNames([LC[i] for i in range(0,9)])
                elif n in ('EVIDENCE','LC_CONFIDENCE'): b.SetCategoryNames(['NoData','REVIEW','LIMITED','MODERATE','STRONG'])
            except Exception:
                _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 153); fallback retained")
            try: b.FlushCache()
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 156); fallback retained")
        b=None
        if d is not None:
            try: d.FlushCache()
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 160); fallback retained")
            close_gdal_dataset(d)
        outs[n]=None
        d=None
    outs.clear(); gc.collect()
    for n in paths:
        atomic_replace_retry(tmp[n],paths[n]); _build_overviews(paths[n],'NEAREST' if n in ('EVIDENCE','LAND_COVER','LC_CONFIDENCE') else 'AVERAGE')
    return paths
