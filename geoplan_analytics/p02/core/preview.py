# -*- coding: utf-8 -*-
import os
class PreviewManager:
    def __init__(self, workspace): self.w=workspace
    def create(self, year, index_name, vrt_path):
        from osgeo import gdal
        out=self.w.preview_path(year,index_name); os.makedirs(os.path.dirname(out),exist_ok=True)
        ds=gdal.Translate(out,vrt_path,format='PNG',width=1200,outputType=gdal.GDT_Byte,scaleParams=[[-1.0,1.0,1,255]],noData=0)
        if ds is None: return ''
        ds.SetMetadataItem('DISPLAY_STRETCH','-1 to +1; visualization only')
        ds=None; return out
