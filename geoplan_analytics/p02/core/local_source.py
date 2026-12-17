# -*- coding: utf-8 -*-
"""Local multiband GeoTIFF adapter for P02.

The adapter normalizes one local 6-band raster to the same internal contract used by
P01 outputs, so the scientific/QA pipeline downstream remains unchanged.
"""
import logging as _geoplan_logging
import math
import os
import re

import numpy as np

from .constants import COMMON_BANDS, GTIFF_CREATION_OPTIONS, NODATA_FLOAT
from .errors import P01SourceError
from .models import GridGeometry, P01RunIdentity, P01SourceRecord
from ..utils.hash_utils import canonical_hash, md5_file, safe_name


def parse_local_band_map(raw, raster_count):
    text=(raw or '').strip()
    if not text:
        text='1,2,3,4,5,6'
    vals=[]
    for tok in re.split(r'[,;\s]+', text):
        if not tok:
            continue
        try:
            vals.append(int(tok))
        except Exception:
            raise P01SourceError('LOCAL_BAND_MAP must contain six integer band numbers, e.g. 1,2,3,4,5,6.')
    if len(vals) != 6 or len(set(vals)) != 6:
        raise P01SourceError('LOCAL_BAND_MAP must contain exactly six unique bands in BLUE,GREEN,RED,NIR,SWIR1,SWIR2 order.')
    if min(vals) < 1 or max(vals) > int(raster_count):
        raise P01SourceError('LOCAL_BAND_MAP references a band outside the local raster band count.')
    return tuple(vals)


def parse_local_year(raw, raster_path):
    text=(raw or '').strip()
    if text:
        if not re.fullmatch(r'\d{4}', text):
            raise P01SourceError('For LOCAL_MULTIBAND_GEOTIFF, YEAR_SELECTION must be one four-digit year (e.g. 2025).')
        y=int(text)
        if not (1900 <= y <= 2100):
            raise P01SourceError('Local raster year must be between 1900 and 2100.')
        return y
    # Conservative inference: filename only. Never infer from file creation time.
    years=re.findall(r'(?<!\d)((?:19|20)\d{2})(?!\d)', os.path.basename(raster_path or ''))
    years=sorted(set(int(v) for v in years))
    if len(years) == 1:
        return years[0]
    raise P01SourceError(
        'YEAR_SELECTION is required for a local raster because no single acquisition/composite year can be inferred safely from the filename.'
    )


def _srs_from_user(value):
    from osgeo import osr
    s=osr.SpatialReference()
    if not value or s.SetFromUserInput(str(value)) != 0:
        return None
    try: s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 63); fallback retained")
    return s


def _authid(srs):
    if srs is None:
        return ''
    try:
        s=srs.Clone()
        s.AutoIdentifyEPSG()
        code=s.GetAuthorityCode(None)
        name=s.GetAuthorityName(None)
        if code and name:
            return f'{name}:{code}'
    except Exception:
        _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 77); fallback retained")
    return ''


def _is_projected_metre(srs):
    if srs is None or not bool(srs.IsProjected()):
        return False
    try:
        return abs(float(srs.GetLinearUnits()) - 1.0) <= 1e-8
    except Exception:
        return False


def _same_srs(a,b):
    try:
        return bool(a and b and a.IsSame(b))
    except Exception:
        return False


def _auto_utm_srs(source_srs, gt, width, height):
    from osgeo import osr
    if source_srs is None or gt is None:
        raise P01SourceError('Cannot derive Auto UTM without a valid source CRS and geotransform.')
    cx=gt[0] + (width * 0.5) * gt[1] + (height * 0.5) * gt[2]
    cy=gt[3] + (width * 0.5) * gt[4] + (height * 0.5) * gt[5]
    wgs=osr.SpatialReference(); wgs.ImportFromEPSG(4326)
    try:
        source=source_srs.Clone(); source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER); wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    except Exception: source=source_srs
    try:
        tr=osr.CoordinateTransformation(source,wgs)
        lon,lat,*_=tr.TransformPoint(float(cx),float(cy))
    except Exception as e:
        raise P01SourceError('Auto UTM failed while transforming the raster centre to WGS84: %s' % e)
    if not (math.isfinite(lon) and math.isfinite(lat) and -180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        raise P01SourceError('Auto UTM produced an invalid geographic centre. Check LOCAL_SOURCE_CRS_OVERRIDE.')
    zone=max(1,min(60,int(math.floor((lon + 180.0)/6.0)) + 1))
    epsg=(32600 if lat >= 0 else 32700) + zone
    out=osr.SpatialReference(); out.ImportFromEPSG(epsg)
    try: out.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 119); fallback retained")
    return out, lon, lat


def _extent_from_gt(gt,w,h):
    # Local adapter normalizes rotated rasters before grid construction.
    xs=[gt[0], gt[0]+w*gt[1], gt[0]+h*gt[2], gt[0]+w*gt[1]+h*gt[2]]
    ys=[gt[3], gt[3]+w*gt[4], gt[3]+h*gt[5], gt[3]+w*gt[4]+h*gt[5]]
    return min(xs),min(ys),max(xs),max(ys)


class LocalRasterSourceManager:
    """Expose a local raster through the P01SourceManager-compatible interface."""
    def __init__(self, raster_path, output_parent, year_raw, project_name='LOCAL_PROJECT', sensor='LOCAL_6B_SR',
                 sensor_code='LOCAL6B', band_map='1,2,3,4,5,6', observation_path='', source_crs_override='',
                 analysis_crs_mode='AUTO_UTM', analysis_crs_authid='', target_resolution_m=0.0,
                 min_valid_coverage_percent=95.0):
        self.input_path=os.path.abspath(raster_path or '')
        self.output_parent=os.path.abspath(output_parent or '')
        self.year_raw=year_raw or ''
        self.project_name=(project_name or 'LOCAL_PROJECT').strip() or 'LOCAL_PROJECT'
        self.sensor=(sensor or 'LOCAL_6B_SR').strip() or 'LOCAL_6B_SR'
        self.sensor_code=(sensor_code or 'LOCAL6B').strip() or 'LOCAL6B'
        self.band_map_raw=band_map or '1,2,3,4,5,6'
        self.observation_input=os.path.abspath(observation_path) if observation_path else ''
        self.source_crs_override=(source_crs_override or '').strip()
        self.analysis_crs_mode=(analysis_crs_mode or 'AUTO_UTM').strip().upper()
        self.analysis_crs_authid=(analysis_crs_authid or '').strip()
        self.target_resolution_m=float(target_resolution_m or 0.0)
        self.min_valid_coverage_percent=float(min_valid_coverage_percent or 95.0)
        self._prepared=False
        self._identity=None; self._sources=None; self._grids=None; self._notes={}

    def _validate_inputs(self):
        if not self.input_path or not os.path.isfile(self.input_path) or os.path.getsize(self.input_path) <= 0:
            raise P01SourceError('LOCAL_SPECTRAL_RASTER does not exist or is empty.')
        if not self.output_parent:
            raise P01SourceError('OUTPUT_FOLDER is required.')
        os.makedirs(self.output_parent,exist_ok=True)
        if self.observation_input and (not os.path.isfile(self.observation_input) or os.path.getsize(self.observation_input) <= 0):
            raise P01SourceError('LOCAL_OBSERVATION_COUNT_RASTER was supplied but cannot be read as a file.')
        if self.analysis_crs_mode not in ('AUTO_UTM','KEEP_SOURCE','USER_DEFINED'):
            raise P01SourceError('Invalid LOCAL_ANALYSIS_CRS_MODE.')

    def _prepare(self):
        if self._prepared:
            return
        self._validate_inputs()
        try:
            from osgeo import gdal, osr
        except Exception as e:
            raise P01SourceError('GDAL Python bindings are required for local raster normalization: %s' % e)
        try: gdal.UseExceptions()
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 172); fallback retained")

        raw=gdal.Open(self.input_path,gdal.GA_ReadOnly)
        if raw is None:
            raise P01SourceError('LOCAL_SPECTRAL_RASTER cannot be opened by GDAL.')
        if raw.RasterCount < 6:
            raise P01SourceError('Local spectral raster must contain at least six bands.')
        year=parse_local_year(self.year_raw,self.input_path)
        bmap=parse_local_band_map(self.band_map_raw,raw.RasterCount)
        gt=raw.GetGeoTransform(can_return_null=True)
        if not gt:
            raise P01SourceError('Local raster has no geotransform.')
        if not all(math.isfinite(float(v)) for v in gt):
            raise P01SourceError('Local raster geotransform contains non-finite values.')

        proj=raw.GetProjectionRef() or ''
        src_srs=None
        if proj:
            src_srs=osr.SpatialReference()
            if src_srs.ImportFromWkt(proj) != 0:
                src_srs=None
            else:
                try: src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
                except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 195); fallback retained")
        source_crs_overridden=False
        if src_srs is None:
            src_srs=_srs_from_user(self.source_crs_override)
            if src_srs is None:
                raw=None
                raise P01SourceError(
                    'LOCAL_SPECTRAL_RASTER has no valid embedded CRS. Set LOCAL_SOURCE_CRS_OVERRIDE explicitly; the tool will not guess a CRS silently.'
                )
            source_crs_overridden=True
        elif self.source_crs_override:
            override=_srs_from_user(self.source_crs_override)
            if override is None:
                raise P01SourceError('LOCAL_SOURCE_CRS_OVERRIDE is invalid.')
            # Explicit override is authoritative, but preserve this as a review condition.
            if not _same_srs(src_srs,override):
                source_crs_overridden=True
            src_srs=override

        centre_lon=centre_lat=None
        if self.analysis_crs_mode == 'AUTO_UTM':
            dst_srs,centre_lon,centre_lat=_auto_utm_srs(src_srs,gt,raw.RasterXSize,raw.RasterYSize)
        elif self.analysis_crs_mode == 'KEEP_SOURCE':
            dst_srs=src_srs.Clone()
        else:
            dst_srs=_srs_from_user(self.analysis_crs_authid)
            if dst_srs is None:
                raise P01SourceError('LOCAL_ANALYSIS_CRS is required and must be valid when LOCAL_ANALYSIS_CRS_MODE=USER_DEFINED.')
        if not _is_projected_metre(dst_srs):
            raise P01SourceError('Local analytical CRS must be projected and use metre units.')

        src_res=abs(float(gt[1])) if abs(float(gt[1])) > 0 else 0.0
        if self.target_resolution_m > 0:
            resolution=float(self.target_resolution_m)
        elif _is_projected_metre(src_srs) and src_res > 0:
            resolution=src_res
        else:
            raise P01SourceError('LOCAL_TARGET_RESOLUTION_M must be > 0 when source pixel size cannot be interpreted directly in metres.')
        if not (0.01 <= resolution <= 100000.0):
            raise P01SourceError('LOCAL_TARGET_RESOLUTION_M is outside a plausible range.')

        original_md5=md5_file(self.input_path)
        cache_descriptor={
            'source_md5':original_md5,'source_size':os.path.getsize(self.input_path),'year':year,
            'band_map':bmap,'source_crs':_authid(src_srs) or src_srs.ExportToWkt(),
            'analysis_crs':_authid(dst_srs) or dst_srs.ExportToWkt(),'resolution_m':resolution,
            'observation_path':self.observation_input,'observation_md5':md5_file(self.observation_input) if self.observation_input else '',
            'adapter_version':'1.0.0-RC2'
        }
        cache_hash=canonical_hash(cache_descriptor)
        cache_dir=os.path.join(self.output_parent,'.pwk_local_source_cache',cache_hash[:16])
        os.makedirs(cache_dir,exist_ok=True)
        spectral=os.path.join(cache_dir,f'{safe_name(self.project_name)}_{year}_6B_NORMALIZED.tif')
        obsout=os.path.join(cache_dir,f'{safe_name(self.project_name)}_{year}_OBS_SUPPORT.tif')
        tmpvrt=os.path.join(cache_dir,'selected_source.vrt')

        cache_ok=False
        if os.path.exists(spectral) and os.path.exists(obsout):
            try:
                ex=gdal.Open(spectral,gdal.GA_ReadOnly)
                eo=gdal.Open(obsout,gdal.GA_ReadOnly)
                cache_ok=bool(ex and eo and (ex.GetMetadataItem('LOCAL_CACHE_HASH') or '')==cache_hash and
                              ex.RasterCount==6 and eo.RasterCount==1 and ex.RasterXSize==eo.RasterXSize and ex.RasterYSize==eo.RasterYSize)
                ex=None; eo=None
            except Exception:
                cache_ok=False

        reprojected=not _same_srs(src_srs,dst_srs)
        if not cache_ok:
            for p in (tmpvrt,spectral+'.partial',obsout+'.partial'):
                try:
                    if os.path.exists(p): os.remove(p)
                except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 267); fallback retained")
            tv=gdal.Translate(tmpvrt,raw,options=gdal.TranslateOptions(format='VRT',bandList=list(bmap),outputSRS=src_srs.ExportToWkt()))
            if tv is None:
                raise P01SourceError('Failed to build local six-band selection VRT.')
            for i,name in enumerate(COMMON_BANDS,1):
                tv.GetRasterBand(i).SetDescription(name)
            tv.FlushCache(); tv=None

            same_north_up=abs(float(gt[2])) <= 1e-12 and abs(float(gt[4])) <= 1e-12
            same_resolution=abs(abs(float(gt[1]))-resolution) <= 1e-8 and abs(abs(float(gt[5]))-resolution) <= 1e-8
            selected_nodatas=[raw.GetRasterBand(i).GetNoDataValue() for i in bmap]
            nodata_translate_safe=all(v is None or abs(float(v)-NODATA_FLOAT) <= 1e-12 for v in selected_nodatas)
            if (not reprojected) and same_north_up and same_resolution and nodata_translate_safe:
                out=gdal.Translate(spectral+'.partial',tmpvrt,options=gdal.TranslateOptions(
                    format='GTiff',outputType=gdal.GDT_Float32,noData=NODATA_FLOAT,creationOptions=GTIFF_CREATION_OPTIONS
                ))
            else:
                wkwargs=dict(format='GTiff',dstSRS=dst_srs.ExportToWkt(),xRes=resolution,yRes=resolution,
                             resampleAlg='bilinear',dstNodata=NODATA_FLOAT,outputType=gdal.GDT_Float32,
                             targetAlignedPixels=True,multithread=True,creationOptions=GTIFF_CREATION_OPTIONS)
                nodatas=selected_nodatas
                if all(v is not None for v in nodatas):
                    wkwargs['srcNodata']=nodatas
                out=gdal.Warp(spectral+'.partial',tmpvrt,options=gdal.WarpOptions(**wkwargs))
            if out is None:
                raise P01SourceError('Failed to normalize/reproject the local six-band raster.')
            out.FlushCache(); out=None
            os.replace(spectral+'.partial',spectral)

            sd=gdal.Open(spectral,gdal.GA_Update)
            if sd is None:
                raise P01SourceError('Normalized local raster could not be reopened for metadata finalization.')
            for i,name in enumerate(COMMON_BANDS,1):
                b=sd.GetRasterBand(i); b.SetDescription(name); b.SetNoDataValue(NODATA_FLOAT)
            sd.SetMetadata({
                'LOCAL_CACHE_HASH':cache_hash,'INPUT_MODE':'LOCAL_MULTIBAND_GEOTIFF','ORIGINAL_SOURCE':self.input_path,
                'ORIGINAL_SOURCE_MD5':original_md5,'SOURCE_CRS_ASSIGNED':_authid(src_srs) or 'WKT',
                'ANALYSIS_CRS':_authid(dst_srs) or 'WKT','YEAR':str(year),'BAND_ORDER':'blue,green,red,nir,swir1,swir2',
                'BAND_MAP':','.join(map(str,bmap)),'RESOLUTION_M':str(resolution),
                'SOURCE_CRS_OVERRIDDEN':'YES' if source_crs_overridden else 'NO',
                'SOURCE_REPROJECTED':'YES' if reprojected else 'NO'
            })
            sd.FlushCache(); sd=None

            # Build true count alignment or an explicit binary-validity proxy.
            sd=gdal.Open(spectral,gdal.GA_ReadOnly)
            sgt=sd.GetGeoTransform(); sprj=sd.GetProjectionRef(); sw=sd.RasterXSize; sh=sd.RasterYSize
            xmin,ymin,xmax,ymax=_extent_from_gt(sgt,sw,sh)
            if self.observation_input:
                odsrc=gdal.Open(self.observation_input,gdal.GA_ReadOnly)
                if odsrc is None or odsrc.RasterCount != 1:
                    raise P01SourceError('LOCAL_OBSERVATION_COUNT_RASTER must be a readable single-band raster.')
                oproj=odsrc.GetProjectionRef() or ''
                osrcsrs=None
                if oproj:
                    osrcsrs=osr.SpatialReference();
                    if osrcsrs.ImportFromWkt(oproj) != 0: osrcsrs=None
                if osrcsrs is None: osrcsrs=src_srs
                ow=gdal.Warp(obsout+'.partial',odsrc,options=gdal.WarpOptions(
                    format='GTiff',srcSRS=osrcsrs.ExportToWkt(),dstSRS=sprj,outputBounds=(xmin,ymin,xmax,ymax),
                    width=sw,height=sh,resampleAlg='near',dstNodata=0,outputType=gdal.GDT_UInt16,
                    creationOptions=GTIFF_CREATION_OPTIONS
                ))
                odsrc=None
                if ow is None: raise P01SourceError('Failed to align LOCAL_OBSERVATION_COUNT_RASTER to the spectral raster.')
                ow.FlushCache(); ow=None
                support_mode='TRUE_OBSERVATION_COUNT'
            else:
                drv=gdal.GetDriverByName('GTiff')
                od=drv.Create(obsout+'.partial',sw,sh,1,gdal.GDT_UInt16,options=GTIFF_CREATION_OPTIONS)
                if od is None: raise P01SourceError('Failed to create binary validity support raster.')
                od.SetGeoTransform(sgt); od.SetProjection(sprj)
                ob=od.GetRasterBand(1); ob.SetNoDataValue(0); ob.SetDescription('observation_support_proxy')
                bx,by=sd.GetRasterBand(1).GetBlockSize(); bx=max(1,bx); by=max(1,by)
                for y0 in range(0,sh,by):
                    hh=min(by,sh-y0)
                    for x0 in range(0,sw,bx):
                        ww=min(bx,sw-x0); any_valid=None
                        for bi in range(1,7):
                            bb=sd.GetRasterBand(bi); arr=bb.ReadAsArray(x0,y0,ww,hh); nd=bb.GetNoDataValue()
                            vv=np.isfinite(arr)
                            if nd is not None: vv &= arr != nd
                            any_valid=vv if any_valid is None else (any_valid | vv)
                        ob.WriteArray(any_valid.astype(np.uint16),x0,y0)
                od.FlushCache(); od=None
                support_mode='BINARY_VALIDITY_PROXY'
            sd=None
            os.replace(obsout+'.partial',obsout)
            od=gdal.Open(obsout,gdal.GA_Update)
            od.SetMetadata({
                'LOCAL_CACHE_HASH':cache_hash,'INPUT_MODE':'LOCAL_MULTIBAND_GEOTIFF','SUPPORT_MODE':support_mode,
                'IS_TRUE_OBSERVATION_COUNT':'YES' if support_mode=='TRUE_OBSERVATION_COUNT' else 'NO',
                'ORIGINAL_OBSERVATION_SOURCE':self.observation_input or '',
                'WARNING':'Binary validity proxy is evidence availability, not acquisition count.' if support_mode!='TRUE_OBSERVATION_COUNT' else ''
            })
            od.GetRasterBand(1).SetDescription('observation_count' if support_mode=='TRUE_OBSERVATION_COUNT' else 'observation_support_proxy')
            od.FlushCache(); od=None
            try: os.remove(tmpvrt)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 365); fallback retained")
        else:
            od=gdal.Open(obsout,gdal.GA_ReadOnly)
            support_mode=(od.GetMetadataItem('SUPPORT_MODE') or 'BINARY_VALIDITY_PROXY') if od else 'BINARY_VALIDITY_PROXY'
            od=None

        raw=None
        nd=gdal.Open(spectral,gdal.GA_ReadOnly)
        if nd is None: raise P01SourceError('Normalized local spectral raster is unreadable.')
        ngt=nd.GetGeoTransform(); nprj=nd.GetProjectionRef() or ''; nw=nd.RasterXSize; nh=nd.RasterYSize
        common_valid=0; total=int(nw*nh)
        bx,by=nd.GetRasterBand(1).GetBlockSize(); bx=max(1,bx); by=max(1,by)
        for y0 in range(0,nh,by):
            hh=min(by,nh-y0)
            for x0 in range(0,nw,bx):
                ww=min(bx,nw-x0); common=None
                for bi in range(1,7):
                    b=nd.GetRasterBand(bi); arr=b.ReadAsArray(x0,y0,ww,hh); nod=b.GetNoDataValue()
                    vv=np.isfinite(arr)
                    if nod is not None: vv &= arr != nod
                    common=vv if common is None else (common & vv)
                common_valid += int(np.count_nonzero(common))
        valid_pct=100.0*common_valid/total if total else 0.0
        xmin,ymin,xmax,ymax=_extent_from_gt(ngt,nw,nh)
        crs_auth=_authid(dst_srs)
        if not crs_auth:
            raise P01SourceError('Analytical CRS has no resolvable authority ID; choose an EPSG CRS for reproducible local processing.')
        geom_wkt=f'POLYGON (({xmin} {ymin}, {xmax} {ymin}, {xmax} {ymax}, {xmin} {ymax}, {xmin} {ymin}))'
        grid=GridGeometry('LOCAL_0001',0,0,xmin,ymin,xmax,ymax,nw,nh,tuple(ngt),nprj,crs_auth,geom_wkt)
        normalized_md5=md5_file(spectral); obs_md5=md5_file(obsout)
        reviews=[]
        if support_mode != 'TRUE_OBSERVATION_COUNT': reviews.append('OBSCOUNT_PROXY_BINARY_VALIDITY')
        if source_crs_overridden: reviews.append('SOURCE_CRS_OVERRIDDEN')
        if reprojected: reviews.append('SOURCE_REPROJECTED')
        source=P01SourceRecord(
            grid_id='LOCAL_0001',row=0,col=0,year=year,sensor=self.sensor,sensor_code=self.sensor_code,resolution_m=resolution,
            spectral_path=spectral,obscount_path=obsout,source_status='LOCAL_NORMALIZED_WITH_REVIEW' if reviews else 'LOCAL_NORMALIZED',
            source_review_codes=tuple(reviews),source_issue_codes=(),source_valid_pct=valid_pct,source_nodata_pct=100.0-valid_pct,
            source_checksum=normalized_md5,source_obs_checksum=obs_md5
        )
        identity=P01RunIdentity(
            tool_name='Local Multiband GeoTIFF Adapter',tool_version='1.0.0-RC2',run_id=f'LOCAL_{year}_{cache_hash[:10].upper()}',
            config_hash=cache_hash,project_name=self.project_name,sensor=self.sensor,sensor_code=self.sensor_code,
            crs_authid=crs_auth,resolution_m=resolution,min_valid_coverage_percent=self.min_valid_coverage_percent,available_years=(year,)
        )
        nd=None
        self._identity=identity; self._sources=[source]; self._grids={'LOCAL_0001':grid}
        self._notes={
            'input_mode':'LOCAL_MULTIBAND_GEOTIFF','original_source':self.input_path,'original_source_md5':original_md5,
            'normalized_source':spectral,'observation_support':obsout,'observation_support_mode':support_mode,
            'band_map':list(bmap),'band_order':list(COMMON_BANDS),'source_crs':_authid(src_srs) or src_srs.ExportToWkt(),
            'source_crs_overridden':source_crs_overridden,'analysis_crs':crs_auth,'source_reprojected':reprojected,
            'resolution_m':resolution,'valid_common_pct':valid_pct,'auto_utm_centre_lon':centre_lon,'auto_utm_centre_lat':centre_lat,
            'cache_hash':cache_hash
        }
        self._prepared=True

    def read_identity(self):
        self._prepare(); return self._identity

    def discover_sources(self, selected_years):
        self._prepare(); selected=set(int(y) for y in selected_years)
        return [s for s in self._sources if s.year in selected]

    def read_grid_geometries(self, resolution_m=None):
        self._prepare(); return dict(self._grids)

    def source_notes(self):
        self._prepare(); return dict(self._notes)
