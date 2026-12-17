# -*- coding: utf-8 -*-
import os
from .constants import TOOL_VERSION
from ..utils.hash_utils import safe_name
from ..utils.io_utils import ensure_dir

class WorkspaceManager:
    def __init__(self, config, config_hash, run_id):
        self.config_obj = config
        self.config_hash = config_hash
        self.run_id = run_id
        self.root = os.path.join(
            os.path.abspath(config.output_folder), 'PWK_GEE_P02_OUTPUT',
            f'{safe_name(config.project_name)}_{safe_name(config.sensor)}_{config_hash[:10]}'
        )
        self.project = os.path.join(self.root, 'project')
        self.indices = os.path.join(self.root, 'indices')
        self.mosaic = os.path.join(self.root, 'mosaic')
        self.vector = os.path.join(self.root, 'vector')
        self.statistics = os.path.join(self.root, 'statistics')
        self.metadata = os.path.join(self.root, 'metadata')
        self.previews = os.path.join(self.root, 'previews')
        self.reports = os.path.join(self.root, 'reports')
        self.temp = os.path.join(self.root, 'temp')
        self.logs = os.path.join(self.root, 'logs')
        self.analysis_config = os.path.join(self.project, 'analysis_configuration.json')
        self.summary = os.path.join(self.project, 'analysis_summary.json')
        self.complete = os.path.join(self.project, 'P02_RUN_COMPLETE.json')
        self.gpkg = os.path.join(self.vector, 'regional_urban_analysis.gpkg')
        self.grid_csv = os.path.join(self.statistics, 'grid_statistics.csv')
        self.zone_csv = os.path.join(self.statistics, 'zone_statistics.csv')
        self.gradient_csv = os.path.join(self.statistics, 'gradient_statistics.csv')
        self.comparison_csv = os.path.join(self.statistics, 'yearly_comparison.csv')
        self.source_manifest = os.path.join(self.metadata, 'source_raster_manifest.csv')
        self.analysis_manifest = os.path.join(self.metadata, 'analysis_manifest.csv')
        self.event_log = os.path.join(self.metadata, 'analysis_event_log.csv')
        self.processing_log = os.path.join(self.logs, 'processing_log.txt')
        self.dashboard = os.path.join(self.reports, 'regional_urban_dashboard.html')

    def prepare(self):
        for p in (self.root, self.project, self.indices, self.mosaic, self.vector, self.statistics,
                  self.metadata, self.previews, self.reports, self.temp, self.logs):
            ensure_dir(p)
        return self.root

    def index_dir(self, year, grid_id):
        return ensure_dir(os.path.join(self.indices, str(year), grid_id))

    def index_path(self, year, grid_id, index_name):
        c = self.config_obj
        return os.path.join(
            self.index_dir(year, grid_id),
            f'{safe_name(c.project_name)}_{grid_id}_{safe_name(c.sensor_code)}_{year}_{index_name}_{int(round(c.resolution_m))}M.tif'
        )

    def index_partial_path(self, year, grid_id, index_name):
        return self.index_path(year, grid_id, index_name) + '.partial.tif'

    def mosaic_year_dir(self, year):
        return ensure_dir(os.path.join(self.mosaic, str(year)))

    def vrt_path(self, year, index_name):
        c = self.config_obj
        return os.path.join(
            self.mosaic_year_dir(year),
            f'{safe_name(c.project_name)}_{safe_name(c.sensor_code)}_{year}_{index_name}_{int(round(c.resolution_m))}M.vrt'
        )

    def geotiff_mosaic_path(self, year, index_name):
        return self.vrt_path(year, index_name).replace('.vrt', '_MOSAIC.tif')

    def preview_path(self, year, index_name):
        return os.path.join(self.previews, f'{safe_name(self.config_obj.project_name)}_{year}_{index_name}_preview.png')
