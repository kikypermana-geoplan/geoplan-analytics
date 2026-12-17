# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import os
import numpy as np
from .constants import (
    COMMON_BANDS, INDEX_ORDER, NODATA_FLOAT, GTIFF_CREATION_OPTIONS, OVERVIEW_LEVELS,
    TECH_SUCCESS, STATUS_OK, STATUS_OK_WARNING, STATUS_SKIPPED_EXISTING, TOOL_VERSION
)
from .models import IndexArtifact
from .index_math import common_validity_mask, index_specific_mask, calculate_index
from ..utils.hash_utils import md5_file

class RasterIndexEngine:
    def __init__(self, config, workspace, logger=None):
        self.config=config; self.workspace=workspace; self.logger=logger

    def process(self, source, source_qc, selected_indices, feedback=None, existing_validator=None, config_hash=''):
        from osgeo import gdal
        artifacts={}
        remaining=[]
        for name in INDEX_ORDER:
            if name not in selected_indices: continue
            final=self.workspace.index_path(source.year,source.grid_id,name)
            if self.config.resume_existing and not self.config.overwrite_existing and os.path.exists(final) and existing_validator:
                ok,issues,reviews,_=existing_validator.validate_index(
                    final,source.spectral_path,name,config_hash,source_qc.spectral_checksum)
                if ok:
                    artifacts[name]=IndexArtifact(name,source.grid_id,source.year,final,technical_qc=TECH_SUCCESS,status=STATUS_SKIPPED_EXISTING,checksum=md5_file(final),file_size_bytes=os.path.getsize(final),review_codes=reviews,issue_codes=issues)
                    continue
            remaining.append(name)
        if not remaining: return artifacts

        src=gdal.Open(source.spectral_path,gdal.GA_ReadOnly); obsds=gdal.Open(source.obscount_path,gdal.GA_ReadOnly)
        if src is None or obsds is None: raise RuntimeError('Validated source could not be reopened.')
        nodatas={COMMON_BANDS[i-1]:src.GetRasterBand(i).GetNoDataValue() for i in range(1,7)}
        gt=src.GetGeoTransform(); proj=src.GetProjectionRef()
        driver=gdal.GetDriverByName('GTiff')
        outs={}; paths={}; diag={}
        for name in remaining:
            partial=self.workspace.index_partial_path(source.year,source.grid_id,name)
            final=self.workspace.index_path(source.year,source.grid_id,name)
            os.makedirs(os.path.dirname(partial),exist_ok=True)
            try:
                if os.path.exists(partial): os.remove(partial)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 44); fallback retained")
            d=driver.Create(partial,src.RasterXSize,src.RasterYSize,1,gdal.GDT_Float32,options=GTIFF_CREATION_OPTIONS)
            if d is None: raise RuntimeError('Cannot create '+partial)
            d.SetGeoTransform(gt); d.SetProjection(proj)
            b=d.GetRasterBand(1); b.SetNoDataValue(NODATA_FLOAT); b.SetDescription(name)
            formula={
                'NDVI':'(nir-red)/(nir+red)','NDBI':'(swir1-nir)/(swir1+nir)',
                'MNDWI':'(green-swir1)/(green+swir1)','SAVI':'(1+L)*(nir-red)/(nir+red+L)'
            }[name]
            tags={
                'TOOL_NAME':'PWK-GEE Regional & Urban Spatial Analytics','TOOL_VERSION':TOOL_VERSION,'P02_RUN_ID':self.workspace.run_id,
                'P02_CONFIG_HASH':config_hash,'P01_RUN_ID':self.config.p01_run_id,'P01_CONFIG_HASH':self.config.p01_config_hash,
                'PROJECT_NAME':self.config.project_name,'GRID_ID':source.grid_id,'YEAR':str(source.year),
                'SENSOR':self.config.sensor,'RESOLUTION_M':str(self.config.resolution_m),'INDEX_NAME':name,
                'INDEX_FORMULA':formula,'INDEX_VALIDITY_MODE':self.config.validity_mode,
                'SAVI_L':str(self.config.savi_l),'SOURCE_SPECTRAL_FILE':os.path.basename(source.spectral_path),
                'SOURCE_OBSCOUNT_FILE':os.path.basename(source.obscount_path),'SOURCE_SPECTRAL_MD5':source_qc.spectral_checksum,
                'SOURCE_OBSCOUNT_MD5':source_qc.obscount_checksum,'NODATA':str(NODATA_FLOAT),
                'SOURCE_MODE':getattr(self.config,'source_mode','P01_RUN_FOLDER'),'OBSERVATION_SUPPORT_MODE':getattr(self.config,'observation_support_mode','TRUE_OBSERVATION_COUNT')
            }
            d.SetMetadata(tags)
            outs[name]=d; paths[name]=(partial,final)
            diag[name]={'base':0,'valid':0,'denbad':0,'outside':0,'min':None,'max':None}

        bx,by=src.GetRasterBand(1).GetBlockSize(); bx=max(1,bx); by=max(1,by)
        total=src.RasterXSize*src.RasterYSize
        for y in range(0,src.RasterYSize,by):
            h=min(by,src.RasterYSize-y)
            if feedback is not None and feedback.isCanceled(): raise InterruptedError('Cancelled')
            for x in range(0,src.RasterXSize,bx):
                w=min(bx,src.RasterXSize-x)
                bands={COMMON_BANDS[i-1]:src.GetRasterBand(i).ReadAsArray(x,y,w,h).astype(np.float32,copy=False) for i in range(1,7)}
                obs=obsds.GetRasterBand(1).ReadAsArray(x,y,w,h)
                common_mask=None
                if self.config.validity_mode=='COMMON_SIX_BAND': common_mask=common_validity_mask(bands,nodatas,obs)
                for name in remaining:
                    mask=common_mask if common_mask is not None else index_specific_mask(name,bands,nodatas,obs)
                    vals,bad=calculate_index(name,bands,mask,self.config.savi_l,nodata=NODATA_FLOAT)
                    valid=(vals != NODATA_FLOAT) & np.isfinite(vals)
                    dd=diag[name]; dd['base']+=int(np.count_nonzero(mask)); dd['valid']+=int(np.count_nonzero(valid)); dd['denbad']+=int(np.count_nonzero(bad))
                    if np.any(valid):
                        vv=vals[valid]; dd['outside']+=int(np.count_nonzero((vv < -1.000001) | (vv > 1.000001)))
                        mn=float(np.min(vv)); mx=float(np.max(vv)); dd['min']=mn if dd['min'] is None else min(dd['min'],mn); dd['max']=mx if dd['max'] is None else max(dd['max'],mx)
                    outs[name].GetRasterBand(1).WriteArray(vals,x,y)
        src=None; obsds=None
        for name,d in list(outs.items()):
            d.FlushCache(); d=None; outs[name]=None
            partial,final=paths[name]
            z=diag[name]; valid_pct=(100.0*z['valid']/total) if total else 0.0; denpct=(100.0*z['denbad']/max(1,z['base'])); outpct=(100.0*z['outside']/max(1,z['valid']))
            reviews=[]
            if outpct>0: reviews.append('INDEX_RANGE_WARNING')
            threshold=float(self.config.min_valid_coverage_percent)
            if valid_pct < threshold: reviews.append('INDEX_LOW_VALID_COVERAGE')
            ok=True; issues=[]
            if existing_validator is not None:
                ok,issues,vreviews,_=existing_validator.validate_index(partial,source.spectral_path,name,config_hash,source_qc.spectral_checksum)
                reviews.extend(vreviews)
            if ok:
                os.replace(partial,final)
                if self.config.build_overviews:
                    dd=gdal.Open(final,gdal.GA_Update)
                    if dd is not None:
                        try: dd.BuildOverviews('AVERAGE',OVERVIEW_LEVELS)
                        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 107); fallback retained")
                        dd=None
                artifacts[name]=IndexArtifact(
                    name,source.grid_id,source.year,final,valid_pixel_n=z['valid'],total_pixel_n=total,valid_pct=valid_pct,
                    base_valid_n=z['base'],denominator_invalid_n=z['denbad'],denominator_invalid_pct=denpct,
                    outside_nominal_range_n=z['outside'],outside_nominal_range_pct=outpct,index_min=z['min'],index_max=z['max'],
                    technical_qc=TECH_SUCCESS,status=(STATUS_OK_WARNING if reviews else STATUS_OK),checksum=md5_file(final),file_size_bytes=os.path.getsize(final),review_codes=list(dict.fromkeys(reviews))
                )
            else:
                artifacts[name]=IndexArtifact(name,source.grid_id,source.year,partial,valid_pixel_n=z['valid'],total_pixel_n=total,valid_pct=valid_pct,technical_qc='FAIL',status='INDEX_VALIDATION_FAILED',issue_codes=list(dict.fromkeys(issues)),review_codes=list(dict.fromkeys(reviews)))
        return artifacts
