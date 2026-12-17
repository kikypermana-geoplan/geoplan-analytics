# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import os
from .constants import GTIFF_CREATION_OPTIONS, OVERVIEW_LEVELS

class MosaicManager:
    def __init__(self, config, workspace, validation_manager, logger=None):
        self.config=config; self.w=workspace; self.validator=validation_manager; self.logger=logger

    def build(self, year, index_name, index_paths, obs_paths=None, force=False):
        from osgeo import gdal
        result={'index_name':index_name,'year':year,'vrt_path':'','geotiff_path':'','obs_vrt_path':'','status':'NOT_REQUESTED','review_codes':[]}
        if not index_paths:
            result['status']='MOSAIC_FAILED'; return result
        permanent=self.config.build_index_mosaics or self.config.write_geotiff_mosaics
        if permanent:
            vrt=self.w.vrt_path(year,index_name)
        else:
            d=os.path.join(self.w.temp,'analytical_vrt',str(year)); os.makedirs(d,exist_ok=True); vrt=os.path.join(d,f'{index_name}.vrt')
        opts=gdal.BuildVRTOptions(resolution='highest',srcNodata=-9999.0,VRTNodata=-9999.0)
        ds=gdal.BuildVRT(vrt,index_paths,options=opts)
        if ds is None:
            result['status']='MOSAIC_FAILED'; return result
        ds.FlushCache(); ds=None
        result['vrt_path']=vrt; result['status']='OK'
        if obs_paths:
            if permanent:
                odir=self.w.mosaic_year_dir(year); ovrt=os.path.join(odir,f'{self.config.project_name}_{self.config.sensor_code}_{year}_OBSCOUNT_{int(round(self.config.resolution_m))}M.vrt')
            else:
                odir=os.path.dirname(vrt); ovrt=os.path.join(odir,'OBSCOUNT.vrt')
            ods=gdal.BuildVRT(ovrt,obs_paths,options=gdal.BuildVRTOptions(resolution='highest',srcNodata=0,VRTNodata=0))
            if ods is not None: ods.FlushCache(); ods=None; result['obs_vrt_path']=ovrt
        if permanent and self.config.write_geotiff_mosaics:
            tif=self.w.geotiff_mosaic_path(year,index_name)
            td=gdal.Translate(tif,vrt,format='GTiff',creationOptions=GTIFF_CREATION_OPTIONS,noData=-9999.0)
            if td is None:
                result['review_codes'].append('PARTIAL_MOSAIC'); result['status']='OK_WITH_WARNING'
            else:
                td.FlushCache(); td=None; result['geotiff_path']=tif
                if self.config.build_overviews:
                    u=gdal.Open(tif,gdal.GA_Update)
                    if u is not None:
                        try: u.BuildOverviews('AVERAGE',OVERVIEW_LEVELS)
                        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 43); fallback retained")
                        u=None
        return result
