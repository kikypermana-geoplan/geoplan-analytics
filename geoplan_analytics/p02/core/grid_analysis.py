# -*- coding: utf-8 -*-
import numpy as np
from .constants import NODATA_FLOAT

class GridAnalyticsEngine:
    def __init__(self, config, statistics_engine):
        self.config=config; self.stats=statistics_engine

    def calculate(self, source, artifacts):
        from osgeo import gdal
        index_stats={}
        total=None
        for name,art in artifacts.items():
            if getattr(art,'technical_qc','') != 'PASS': continue
            ds=gdal.Open(art.path,gdal.GA_ReadOnly)
            if ds is None: continue
            b=ds.GetRasterBand(1); arr=b.ReadAsArray(); nd=b.GetNoDataValue()
            valid=np.isfinite(arr)
            if nd is not None: valid &= arr != nd
            vals=arr[valid]
            st=self.stats.describe(vals)
            index_stats[name]=st
            total=arr.size if total is None else total
            art.total_pixel_n=int(arr.size); art.valid_pixel_n=int(st.count); art.valid_pct=(100.0*st.count/arr.size if arr.size else 0.0)
            ds=None
        obs_stats=None
        od=gdal.Open(source.obscount_path,gdal.GA_ReadOnly)
        if od is not None:
            oa=od.GetRasterBand(1).ReadAsArray()
            obs_stats=self.stats.describe_observations(oa,total_pixel_count=oa.size)
            od=None
        return index_stats,obs_stats
