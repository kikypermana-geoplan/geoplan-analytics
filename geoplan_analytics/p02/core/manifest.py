# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import csv, os
from dataclasses import asdict
from ..utils.io_utils import atomic_csv, atomic_json, read_csv_rows, ensure_dir, utc_now_iso

INDEX_STAT_SUFFIX=('valid_n','valid_pct','mean','median','std','min','max','p10','p25','p75','p90')

class ManifestManager:
    SOURCE_FIELDS=(
        'p02_run_id','p01_run_id','p01_config_hash','grid_id','year','sensor','sensor_code','resolution_m',
        'spectral_path','obscount_path','spectral_checksum','obscount_checksum','width_px','height_px','pixel_size_x','pixel_size_y',
        'xmin','ymin','xmax','ymax','crs_authid','band_count','band_schema_ok','obscount_ok','alignment_ok','source_status',
        'source_review_codes','source_issue_codes','p02_source_eligible','p02_source_reason'
    )
    ANALYSIS_FIELDS=(
        'p02_run_id','artifact_id','artifact_type','grid_id','year','index_name','source_path','output_path','width_px','height_px',
        'crs_authid','pixel_size_m','valid_pixel_n','valid_pct','checksum','file_size_bytes','status','review_codes','issue_codes','created_utc'
    )
    INDEX_STAT_SUFFIX=INDEX_STAT_SUFFIX
    GRID_FIELDS=(
        'p02_run_id','p01_run_id','p01_config_hash','project_name','grid_id','row','col','year','sensor','sensor_code','resolution_m','crs_authid',
        'source_status','source_review_required','source_review_codes','source_valid_pct','source_nodata_pct','source_spectral_path','source_obscount_path',
        *tuple(f'{idx.lower()}_{s}' for idx in ('NDVI','NDBI','MNDWI','SAVI') for s in globals()['INDEX_STAT_SUFFIX']),
        'obs_min','obs_mean','obs_median','obs_max','obs_p10','obs_p90','obs_zero_n','obs_zero_pct','obs_one_n','obs_one_pct','obs_ge5_n','obs_ge5_pct',
        'analysis_status','technical_qc','data_qc','review_required','review_codes','issue_codes','processing_seconds'
    )
    ZONE_BASE=(
        'p02_run_id','p01_run_id','zone_id','zone_name','year','sensor','resolution_m','zone_pixel_rule',
        'zone_vector_area_m2','zone_vector_area_ha','zone_raster_pixel_n','zone_raster_area_m2','zone_raster_area_ha',
        'valid_common_n','valid_common_area_m2','valid_common_area_ha','valid_common_pct'
    )
    ZONE_FIELDS=ZONE_BASE + tuple(f'{idx.lower()}_{s}' for idx in ('NDVI','NDBI','MNDWI','SAVI') for s in globals()['INDEX_STAT_SUFFIX']) + (
        'obs_min','obs_mean','obs_median','obs_max','obs_p10','obs_p90','obs_zero_n','obs_zero_pct','obs_one_n','obs_one_pct','obs_ge5_n','obs_ge5_pct',
        'zone_status','review_required','review_codes','issue_codes'
    )
    GRADIENT_FIELDS=(
        'p02_run_id','p01_run_id','gradient_id','gradient_type','distance_from_m','distance_to_m','year','sensor','resolution_m',
        'vector_area_m2','raster_pixel_n','raster_area_m2','valid_common_n','valid_common_pct',
        *tuple(f'{idx.lower()}_{s}' for idx in ('NDVI','NDBI','MNDWI','SAVI') for s in globals()['INDEX_STAT_SUFFIX']),
        'obs_min','obs_mean','obs_median','obs_max','obs_p10','obs_p90','obs_zero_n','obs_zero_pct','obs_one_n','obs_one_pct','obs_ge5_n','obs_ge5_pct',
        'status','review_required','review_codes','issue_codes'
    )
    COMPARISON_FIELDS=('p02_run_id','entity_type','entity_id','index_name','from_year','to_year','comparability_status','comparability_codes','mean_from','mean_to','mean_difference','median_from','median_to','median_difference')

    def __init__(self, workspace, run_id, config):
        self.w=workspace; self.run_id=run_id; self.config=config
        self.source_rows=self._load_map(workspace.source_manifest,('grid_id','year'))
        self.artifact_rows=self._load_map(workspace.analysis_manifest,('artifact_id',))
        self.grid_rows=self._load_map(workspace.grid_csv,('grid_id','year'))
        self.zone_rows=self._load_map(workspace.zone_csv,('zone_id','year'))
        self.gradient_rows=self._load_map(workspace.gradient_csv,('gradient_id','year'))
        self.comparison_rows=[]

    @staticmethod
    def _load_map(path, keys):
        out={}
        if os.path.exists(path) and os.path.getsize(path)>0:
            try:
                for r in read_csv_rows(path): out[tuple(str(r.get(k,'')) for k in keys)]=r
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 60); fallback retained")
        return out

    def record_source(self, source, qc, grid):
        row={
            'p02_run_id':self.run_id,'p01_run_id':self.config.p01_run_id,'p01_config_hash':self.config.p01_config_hash,
            'grid_id':source.grid_id,'year':source.year,'sensor':source.sensor,'sensor_code':source.sensor_code,'resolution_m':source.resolution_m,
            'spectral_path':source.spectral_path,'obscount_path':source.obscount_path,'spectral_checksum':qc.spectral_checksum,'obscount_checksum':qc.obscount_checksum,
            'width_px':qc.width_px,'height_px':qc.height_px,'pixel_size_x':qc.pixel_size_x,'pixel_size_y':qc.pixel_size_y,
            'xmin':grid.xmin,'ymin':grid.ymin,'xmax':grid.xmax,'ymax':grid.ymax,'crs_authid':grid.crs_authid,'band_count':6 if qc.band_schema_ok else '',
            'band_schema_ok':qc.band_schema_ok,'obscount_ok':qc.obscount_readable,'alignment_ok':qc.source_pair_alignment_ok,
            'source_status':source.source_status,'source_review_codes':';'.join(qc.review_codes),'source_issue_codes':';'.join(qc.issue_codes),
            'p02_source_eligible':qc.technical_pass,'p02_source_reason':'ELIGIBLE' if qc.technical_pass else ';'.join(qc.issue_codes)
        }
        self.source_rows[(source.grid_id,str(source.year))]=row
        self.flush_source()

    def record_artifact(self, artifact, source, artifact_type='INDEX_GRID'):
        aid=f'{artifact_type}:{source.year}:{source.grid_id}:{artifact.index_name}'
        row={'p02_run_id':self.run_id,'artifact_id':aid,'artifact_type':artifact_type,'grid_id':source.grid_id,'year':source.year,'index_name':artifact.index_name,
             'source_path':source.spectral_path,'output_path':artifact.path,'width_px':'','height_px':'','crs_authid':self.config.crs_authid,
             'pixel_size_m':self.config.resolution_m,'valid_pixel_n':artifact.valid_pixel_n,'valid_pct':artifact.valid_pct,'checksum':artifact.checksum,
             'file_size_bytes':artifact.file_size_bytes,'status':artifact.status,'review_codes':';'.join(artifact.review_codes),'issue_codes':';'.join(artifact.issue_codes),'created_utc':utc_now_iso()}
        self.artifact_rows[(aid,)]=row
        self.flush_artifact()

    @staticmethod
    def _stats_to_row(prefix, stats, valid_n=None, valid_pct=None):
        if not stats: return {f'{prefix}_{s}':'' for s in ManifestManager.INDEX_STAT_SUFFIX}
        return {f'{prefix}_valid_n': stats.count if valid_n is None else valid_n, f'{prefix}_valid_pct':'' if valid_pct is None else valid_pct,
                f'{prefix}_mean':stats.mean,f'{prefix}_median':stats.median,f'{prefix}_std':stats.std,f'{prefix}_min':stats.minimum,f'{prefix}_max':stats.maximum,
                f'{prefix}_p10':stats.p10,f'{prefix}_p25':stats.p25,f'{prefix}_p75':stats.p75,f'{prefix}_p90':stats.p90}

    @staticmethod
    def _obs_to_row(obs):
        if not obs: return {k:'' for k in ('obs_min','obs_mean','obs_median','obs_max','obs_p10','obs_p90','obs_zero_n','obs_zero_pct','obs_one_n','obs_one_pct','obs_ge5_n','obs_ge5_pct')}
        return {'obs_min':obs.minimum,'obs_mean':obs.mean,'obs_median':obs.median,'obs_max':obs.maximum,'obs_p10':obs.p10,'obs_p90':obs.p90,
                'obs_zero_n':obs.zero_n,'obs_zero_pct':obs.zero_pct,'obs_one_n':obs.one_n,'obs_one_pct':obs.one_pct,'obs_ge5_n':obs.ge5_n,'obs_ge5_pct':obs.ge5_pct}

    def upsert_grid_result(self, result):
        s=result.source; row={'p02_run_id':self.run_id,'p01_run_id':self.config.p01_run_id,'p01_config_hash':self.config.p01_config_hash,'project_name':self.config.project_name,
            'grid_id':s.grid_id,'row':s.row,'col':s.col,'year':s.year,'sensor':s.sensor,'sensor_code':s.sensor_code,'resolution_m':s.resolution_m,'crs_authid':self.config.crs_authid,
            'source_status':s.source_status,'source_review_required':bool(result.source_qc.review_codes),'source_review_codes':';'.join(result.source_qc.review_codes),
            'source_valid_pct':s.source_valid_pct,'source_nodata_pct':s.source_nodata_pct,'source_spectral_path':s.spectral_path,'source_obscount_path':s.obscount_path,
            'analysis_status':result.analysis_status,'technical_qc':result.technical_qc,'data_qc':result.data_qc,'review_required':result.review_required,
            'review_codes':';'.join(result.review_codes),'issue_codes':';'.join(result.issue_codes),'processing_seconds':result.processing_seconds}
        total = next((a.total_pixel_n for a in result.artifacts.values() if a.total_pixel_n), None)
        for idx in ('NDVI','NDBI','MNDWI','SAVI'):
            art=result.artifacts.get(idx); st=result.index_stats.get(idx)
            row.update(self._stats_to_row(idx.lower(),st, st.count if st else None, (100.0*st.count/total if st and total else None)))
        row.update(self._obs_to_row(result.observation_stats))
        self.grid_rows[(s.grid_id,str(s.year))]=row; self.flush_grid()

    def write_zone_results(self, results):
        for z in results:
            row={'p02_run_id':self.run_id,'p01_run_id':self.config.p01_run_id,'zone_id':z.zone_id,'zone_name':z.zone_name,'year':z.year,'sensor':self.config.sensor,'resolution_m':self.config.resolution_m,'zone_pixel_rule':self.config.zone_pixel_rule,
                 'zone_vector_area_m2':z.vector_area_m2,'zone_vector_area_ha':z.vector_area_m2/10000.0,'zone_raster_pixel_n':z.raster_pixel_n,'zone_raster_area_m2':z.raster_area_m2,'zone_raster_area_ha':z.raster_area_m2/10000.0,
                 'valid_common_n':z.common_valid_n,'valid_common_area_m2':z.common_valid_area_m2,'valid_common_area_ha':z.common_valid_area_m2/10000.0,'valid_common_pct':z.common_valid_pct,
                 'zone_status':z.status,'review_required':z.review_required,'review_codes':';'.join(z.review_codes),'issue_codes':';'.join(z.issue_codes)}
            for idx in ('NDVI','NDBI','MNDWI','SAVI'):
                st=z.index_stats.get(idx); row.update(self._stats_to_row(idx.lower(),st,z.index_valid_n.get(idx),z.index_valid_pct.get(idx)))
            row.update(self._obs_to_row(z.observation_stats)); self.zone_rows[(z.zone_id,str(z.year))]=row
        self.flush_zone()

    def write_gradient_results(self, results):
        for g in results:
            row={'p02_run_id':self.run_id,'p01_run_id':self.config.p01_run_id,'gradient_id':g.gradient_id,'gradient_type':g.gradient_type,'distance_from_m':g.distance_from_m,'distance_to_m':g.distance_to_m,'year':g.year,'sensor':self.config.sensor,'resolution_m':self.config.resolution_m,
                 'vector_area_m2':g.vector_area_m2,'raster_pixel_n':g.raster_pixel_n,'raster_area_m2':g.raster_area_m2,'valid_common_n':g.common_valid_n,'valid_common_pct':g.common_valid_pct,
                 'status':g.status,'review_required':g.review_required,'review_codes':';'.join(g.review_codes),'issue_codes':';'.join(g.issue_codes)}
            for idx in ('NDVI','NDBI','MNDWI','SAVI'):
                row.update(self._stats_to_row(idx.lower(),g.index_stats.get(idx)))
            row.update(self._obs_to_row(g.observation_stats)); self.gradient_rows[(g.gradient_id,str(g.year))]=row
        self.flush_gradient()

    def write_comparisons(self, results):
        rows=[]
        for c in results:
            rows.append({'p02_run_id':self.run_id,'entity_type':c.entity_type,'entity_id':c.entity_id,'index_name':c.index_name,'from_year':c.from_year,'to_year':c.to_year,
                         'comparability_status':c.comparability_status,'comparability_codes':';'.join(c.comparability_codes),'mean_from':c.mean_from,'mean_to':c.mean_to,'mean_difference':c.mean_difference,
                         'median_from':c.median_from,'median_to':c.median_to,'median_difference':c.median_difference})
        self.comparison_rows=rows; atomic_csv(self.w.comparison_csv,self.COMPARISON_FIELDS,rows)


    def record_generic_artifact(self, artifact_id, artifact_type, output_path, year='', index_name='', status='OK', review_codes=(), issue_codes=(), source_path=''):
        import os
        from ..utils.hash_utils import md5_file
        checksum=''
        size=0
        if output_path and os.path.exists(output_path) and os.path.isfile(output_path):
            size=os.path.getsize(output_path)
            try: checksum=md5_file(output_path)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 151); fallback retained")
        row={'p02_run_id':self.run_id,'artifact_id':artifact_id,'artifact_type':artifact_type,'grid_id':'','year':year,'index_name':index_name,'source_path':source_path,'output_path':output_path,
             'width_px':'','height_px':'','crs_authid':self.config.crs_authid,'pixel_size_m':self.config.resolution_m,'valid_pixel_n':'','valid_pct':'','checksum':checksum,'file_size_bytes':size,
             'status':status,'review_codes':';'.join(review_codes),'issue_codes':';'.join(issue_codes),'created_utc':utc_now_iso()}
        self.artifact_rows[(artifact_id,)]=row; self.flush_artifact()

    def flush_source(self): atomic_csv(self.w.source_manifest,self.SOURCE_FIELDS,self.source_rows.values())
    def flush_artifact(self): atomic_csv(self.w.analysis_manifest,self.ANALYSIS_FIELDS,self.artifact_rows.values())
    def flush_grid(self): atomic_csv(self.w.grid_csv,self.GRID_FIELDS,self.grid_rows.values())
    def flush_zone(self): atomic_csv(self.w.zone_csv,self.ZONE_FIELDS,self.zone_rows.values())
    def flush_gradient(self): atomic_csv(self.w.gradient_csv,self.GRADIENT_FIELDS,self.gradient_rows.values())
    def write_config(self,obj): atomic_json(self.w.analysis_config,obj)
    def write_summary(self,obj): atomic_json(self.w.summary,obj)
