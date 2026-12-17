# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import math, os, gc
from .constants import COMMON_BANDS, NODATA_FLOAT, GTIFF_OPTIONS, OVERVIEWS
from ..utils.io_utils import ensure_dir, atomic_replace_retry, unique_partial_path, close_gdal_dataset


def _build_overviews(path,resample='AVERAGE'):
    from osgeo import gdal
    ds=gdal.Open(path,gdal.GA_Update)
    if ds is not None:
        try: ds.BuildOverviews(resample,OVERVIEWS)
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 12); fallback retained")
        ds=None


def build_vrt(files,out_vrt,nodata,band_names=None):
    from osgeo import gdal
    ensure_dir(os.path.dirname(out_vrt)); tmp=out_vrt+'.partial.vrt'
    try:
        if os.path.exists(tmp): os.remove(tmp)
    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 21); fallback retained")
    ds=gdal.BuildVRT(tmp,[str(x) for x in files],options=gdal.BuildVRTOptions(resolution='highest',srcNodata=nodata,VRTNodata=nodata))
    if ds is None: raise RuntimeError('BUILD_VRT_FAILED: '+out_vrt)
    ds.FlushCache(); ds=close_gdal_dataset(ds); atomic_replace_retry(tmp,out_vrt)
    if band_names:
        ds=gdal.Open(out_vrt,gdal.GA_Update)
        if ds:
            for i,n in enumerate(band_names,1):
                if i<=ds.RasterCount: ds.GetRasterBand(i).SetDescription(n)
            ds=None
    return out_vrt


def write_common_aoi(gpkg_path,wkt,srs_wkt):
    from osgeo import ogr, osr
    ensure_dir(os.path.dirname(gpkg_path))
    if os.path.exists(gpkg_path): os.remove(gpkg_path)
    drv=ogr.GetDriverByName('GPKG'); ds=drv.CreateDataSource(gpkg_path)
    srs=osr.SpatialReference(); srs.ImportFromWkt(srs_wkt)
    ly=ds.CreateLayer('aoi_common',srs=srs,geom_type=ogr.wkbMultiPolygon)
    ly.CreateField(ogr.FieldDefn('id',ogr.OFTInteger))
    g=ogr.CreateGeometryFromWkt(wkt)
    if g.GetGeometryName().upper()=='POLYGON':
        mg=ogr.Geometry(ogr.wkbMultiPolygon); mg.AddGeometry(g); g=mg
    f=ogr.Feature(ly.GetLayerDefn()); f.SetField('id',1); f.SetGeometry(g); ly.CreateFeature(f)
    ds=None; return gpkg_path


def aligned_bounds_from_wkt(wkt,resolution):
    from osgeo import ogr
    g=ogr.CreateGeometryFromWkt(wkt); env=g.GetEnvelope(); r=float(resolution)
    xmin=math.floor(env[0]/r)*r; xmax=math.ceil(env[1]/r)*r
    ymin=math.floor(env[2]/r)*r; ymax=math.ceil(env[3]/r)*r
    width=int(round((xmax-xmin)/r)); height=int(round((ymax-ymin)/r))
    return xmin,ymin,xmax,ymax,width,height


def warp_pair(pkg,label,work_dir,analysis_srs_wkt,common_aoi_gpkg,bounds,resolution,overwrite=False):
    from osgeo import gdal
    ensure_dir(work_dir)
    spec_vrt=build_vrt(pkg.spectral_files,os.path.join(work_dir,f'{label}_source_spectral.vrt'),NODATA_FLOAT,COMMON_BANDS)
    obs_vrt=build_vrt(pkg.obs_files,os.path.join(work_dir,f'{label}_source_obscount.vrt'),0,['observation_count'])
    xmin,ymin,xmax,ymax,width,height=bounds
    spectral=os.path.join(work_dir,f'{label}_spectral_{pkg.year}_{int(round(resolution))}m.tif')
    obs=os.path.join(work_dir,f'{label}_observation_count_{pkg.year}_{int(round(resolution))}m.tif')
    if overwrite or not os.path.exists(spectral):
        tmp=unique_partial_path(spectral)
        opts=gdal.WarpOptions(format='GTiff',dstSRS=analysis_srs_wkt,outputBounds=(xmin,ymin,xmax,ymax),width=width,height=height,resampleAlg='bilinear',srcNodata=NODATA_FLOAT,dstNodata=NODATA_FLOAT,cutlineDSName=common_aoi_gpkg,cutlineLayer='aoi_common',cropToCutline=False,multithread=False,creationOptions=GTIFF_OPTIONS,warpOptions=['NUM_THREADS=1'],errorThreshold=0.0)
        ds=gdal.Warp(tmp,spec_vrt,options=opts)
        if ds is None: raise RuntimeError(f'{label}_SPECTRAL_WARP_FAILED')
        if ds.RasterCount!=6: raise RuntimeError(f'{label}_BAND_COUNT_FAILED: {ds.RasterCount}')
        for i,n in enumerate(COMMON_BANDS,1): ds.GetRasterBand(i).SetDescription(n); ds.GetRasterBand(i).SetNoDataValue(NODATA_FLOAT)
        ds.SetMetadata({'P03_SOURCE_PERIOD':label,'P01_RUN_ID':pkg.run_id,'P01_CONFIG_HASH':pkg.config_hash,'SOURCE_SENSOR':pkg.sensor,'SOURCE_YEAR':str(pkg.year),'COMMON_RESOLUTION_M':str(resolution),'RAW_SOURCE_IMMUTABLE':'YES'})
        ds.FlushCache(); ds=close_gdal_dataset(ds); gc.collect(); atomic_replace_retry(tmp,spectral); _build_overviews(spectral,'AVERAGE')
    if overwrite or not os.path.exists(obs):
        tmp=unique_partial_path(obs)
        opts=gdal.WarpOptions(format='GTiff',dstSRS=analysis_srs_wkt,outputBounds=(xmin,ymin,xmax,ymax),width=width,height=height,resampleAlg='near',srcNodata=0,dstNodata=0,cutlineDSName=common_aoi_gpkg,cutlineLayer='aoi_common',cropToCutline=False,outputType=gdal.GDT_UInt16,multithread=False,creationOptions=GTIFF_OPTIONS,warpOptions=['NUM_THREADS=1'],errorThreshold=0.0)
        ds=gdal.Warp(tmp,obs_vrt,options=opts)
        if ds is None: raise RuntimeError(f'{label}_OBS_WARP_FAILED')
        b=ds.GetRasterBand(1); b.SetDescription('observation_count'); b.SetNoDataValue(0); b.FlushCache(); b=None
        ds.FlushCache(); ds=close_gdal_dataset(ds); gc.collect(); atomic_replace_retry(tmp,obs); _build_overviews(obs,'NEAREST')
    validate_aligned(spectral,obs)
    return {'spectral':spectral,'obs':obs,'spec_vrt':spec_vrt,'obs_vrt':obs_vrt}


def validate_aligned(a,b):
    from osgeo import gdal, osr
    da=gdal.Open(a); db=gdal.Open(b)
    if da is None or db is None: raise RuntimeError('ALIGNED_RASTER_OPEN_FAILED')
    ok=da.RasterXSize==db.RasterXSize and da.RasterYSize==db.RasterYSize and tuple(da.GetGeoTransform())==tuple(db.GetGeoTransform())
    sa=osr.SpatialReference(); sb=osr.SpatialReference(); sa.ImportFromWkt(da.GetProjectionRef()); sb.ImportFromWkt(db.GetProjectionRef()); ok=ok and bool(sa.IsSame(sb))
    da=None; db=None
    if not ok: raise RuntimeError('AUXILIARY_ALIGNMENT_FAILED')
    return True
