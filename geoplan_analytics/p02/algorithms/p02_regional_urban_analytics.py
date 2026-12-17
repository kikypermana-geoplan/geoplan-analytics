# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import os, shutil, traceback
from dataclasses import asdict
from datetime import datetime, timezone

from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    QgsProcessing, QgsProcessingAlgorithm, QgsProcessingException,
    QgsProcessingParameterFile, QgsProcessingParameterString, QgsProcessingParameterBoolean,
    QgsProcessingParameterNumber, QgsProcessingParameterEnum, QgsProcessingParameterFeatureSource,
    QgsProcessingParameterField, QgsProcessingParameterFolderDestination, QgsProcessingParameterCrs,
    QgsCoordinateReferenceSystem, QgsProject, QgsRasterLayer, QgsVectorLayer, Qgis
)

from ..core.constants import (
    DATA_NOT_ASSESSED,
    INDEX_DENOMINATOR_EPSILON,
    INDEX_ORDER,
    INDEX_VALIDITY_MODES,
    INPUT_MODES,
    LOCAL_ANALYSIS_CRS_MODES,
    NODATA_FLOAT,
    STATUS_CANCELLED,
    STATUS_PROCESSING_FAILED,
    TECH_FAIL,
    TECH_SUCCESS,
    TOOL_DISPLAY_NAME,
    TOOL_ID,
    TOOL_NAME,
    TOOL_VERSION,
    ZONE_PIXEL_RULES,
)
from ..core.models import RunConfig, GridYearResult, RunSummary, SourceValidationResult
from ..core.errors import ConfigurationError, P01SourceError
from ..core.config import parse_years, parse_gradient_distances, validate_basic, config_hash, environment_metadata
from ..core.p01_source import P01SourceManager
from ..core.local_source import LocalRasterSourceManager
from ..core.workspace import WorkspaceManager
from ..core.event_logger import EventLogger
from ..core.validation import ValidationManager
from ..core.raster_index import RasterIndexEngine
from ..core.statistics import StatisticsEngine
from ..core.grid_analysis import GridAnalyticsEngine
from ..core.status import StatusEngine
from ..core.manifest import ManifestManager
from ..core.mosaic import MosaicManager
from ..core.zones import ZoneEngine
from ..core.gradient import GradientEngine
from ..core.comparison import ComparisonEngine
from ..core.geopackage import GeoPackageManager
from ..core.dashboard import DashboardManager
from ..core.preview import PreviewManager
from ..utils.qgis_utils import feature_source_fingerprint
from ..utils.io_utils import atomic_json, read_json, utc_now_iso

class PWKGEERegionalUrbanAnalytics(QgsProcessingAlgorithm):
    MODE='INPUT_MODE'; P01='P01_RUN_FOLDER'; YEARS='YEAR_SELECTION'
    LOCAL='LOCAL_SPECTRAL_RASTER'; LOCALOBS='LOCAL_OBSERVATION_COUNT_RASTER'; LOCALPROJECT='LOCAL_PROJECT_NAME'; LOCALSENSOR='LOCAL_SENSOR_NAME'; LOCALSENSORCODE='LOCAL_SENSOR_CODE'; LOCALBANDS='LOCAL_BAND_MAP'
    LOCALSRCCRS='LOCAL_SOURCE_CRS_OVERRIDE'; LOCALCRSMODE='LOCAL_ANALYSIS_CRS_MODE'; LOCALCRS='LOCAL_ANALYSIS_CRS'; LOCALRES='LOCAL_TARGET_RESOLUTION_M'
    NDVI='GENERATE_NDVI'; NDBI='GENERATE_NDBI'; MNDWI='GENERATE_MNDWI'; SAVI='GENERATE_SAVI'; SAVIL='SAVI_L'; VALIDITY='INDEX_VALIDITY_MODE'
    GRIDSTATS='GENERATE_GRID_STATISTICS'; ZONES='ANALYSIS_ZONES'; ZONEID='ZONE_ID_FIELD'; ZONENAME='ZONE_NAME_FIELD'; ZONERULE='ZONE_PIXEL_RULE'
    CORE='URBAN_CORE_LAYER'; DIST='GRADIENT_DISTANCES_M'
    MOSAICS='BUILD_INDEX_MOSAICS'; MOSAIC_TIF='WRITE_GEOTIFF_MOSAICS'; PREVIEWS='WRITE_PREVIEWS'; DASHBOARD='BUILD_DASHBOARD'; AUTO='AUTO_LOAD_INDEX_MOSAICS'; OVERVIEWS='BUILD_OVERVIEWS'; RESUME='RESUME_EXISTING'; OVERWRITE='OVERWRITE_EXISTING'; OUT='OUTPUT_FOLDER'

    def tr(self, string): return QCoreApplication.translate('PWKGEERegionalUrbanAnalytics', string)
    def createInstance(self): return PWKGEERegionalUrbanAnalytics()

    def flags(self):
        # This algorithm optionally adds result layers to QgsProject, so keep it off worker threads.
        base = super().flags()
        try:
            return base | Qgis.ProcessingAlgorithmFlag.NoThreading
        except AttributeError:
            return base | QgsProcessingAlgorithm.FlagNoThreading
    def name(self): return TOOL_ID
    def displayName(self): return TOOL_DISPLAY_NAME
    def group(self): return self.tr('PWK-GEE — Regional & Urban Analytics')
    def groupId(self): return 'pwk_gee_regional_urban_analytics'
    def shortHelpString(self):
        return self.tr(
            'P02 runs entirely locally. Input may be a P01 PWK-GEE run folder or a previously downloaded local multiband GeoTIFF. '
            'For local GeoTIFFs, the tool normalizes the six-band contract BLUE,GREEN,RED,NIR,SWIR1,SWIR2, and supports CRS override, Auto UTM, '
            'and an optional observation-count raster. If observation counts are unavailable, the tool creates an explicitly labelled binary validity support proxy '
            'that must not be interpreted as an acquisition count. The algorithm calculates NDVI, NDBI, MNDWI, SAVI, statistics, zonal and gradient metrics, VRT, QA/QC, provenance, and a dashboard. '
            'P02 does not access Google Earth Engine or automatically infer land-use classifications.'
        )

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterEnum(self.MODE,'Input mode',options=list(INPUT_MODES),defaultValue=0))
        self.addParameter(QgsProcessingParameterFile(self.P01,'P01 PWK-GEE run folder (P01 mode)',behavior=QgsProcessingParameterFile.Folder,optional=True))
        self.addParameter(QgsProcessingParameterFile(self.LOCAL,'Local 6-band spectral GeoTIFF (local mode)',behavior=QgsProcessingParameterFile.File,fileFilter='GeoTIFF (*.tif *.tiff);;All files (*.*)',optional=True))
        self.addParameter(QgsProcessingParameterFile(self.LOCALOBS,'Local observation-count raster (optional; local mode)',behavior=QgsProcessingParameterFile.File,fileFilter='GeoTIFF (*.tif *.tiff);;All files (*.*)',optional=True))
        self.addParameter(QgsProcessingParameterString(self.LOCALPROJECT,'Local project name',defaultValue='LOCAL_PROJECT',optional=True))
        self.addParameter(QgsProcessingParameterString(self.LOCALSENSOR,'Local sensor/source label',defaultValue='LOCAL_6B_SR',optional=True))
        self.addParameter(QgsProcessingParameterString(self.LOCALSENSORCODE,'Local sensor code',defaultValue='LOCAL6B',optional=True))
        self.addParameter(QgsProcessingParameterString(self.LOCALBANDS,'Local band map: BLUE,GREEN,RED,NIR,SWIR1,SWIR2',defaultValue='1,2,3,4,5,6'))
        self.addParameter(QgsProcessingParameterCrs(self.LOCALSRCCRS,'Source CRS override (required only when local raster CRS is missing/wrong)',optional=True))
        self.addParameter(QgsProcessingParameterEnum(self.LOCALCRSMODE,'Local analysis CRS mode',options=list(LOCAL_ANALYSIS_CRS_MODES),defaultValue=0))
        self.addParameter(QgsProcessingParameterCrs(self.LOCALCRS,'User-defined local analysis CRS (USER_DEFINED only)',optional=True))
        self.addParameter(QgsProcessingParameterNumber(self.LOCALRES,'Local target resolution in metres (0 = preserve source metre resolution)',QgsProcessingParameterNumber.Double,defaultValue=0.0,minValue=0.0,maxValue=100000.0))
        self.addParameter(QgsProcessingParameterString(self.YEARS,'Year selection (P01: blank/all/range; Local: one year, blank only if filename contains one unique year)',defaultValue='',optional=True))
        self.addParameter(QgsProcessingParameterBoolean(self.NDVI,'Generate NDVI',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.NDBI,'Generate NDBI',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.MNDWI,'Generate MNDWI',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.SAVI,'Generate SAVI',defaultValue=True))
        self.addParameter(QgsProcessingParameterNumber(self.SAVIL,'SAVI soil adjustment factor (L)',QgsProcessingParameterNumber.Double,defaultValue=0.5,minValue=0.0,maxValue=1.0))
        self.addParameter(QgsProcessingParameterEnum(self.VALIDITY,'Index validity mode',options=list(INDEX_VALIDITY_MODES),defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean(self.GRIDSTATS,'Generate acquisition-grid statistics',defaultValue=True))
        self.addParameter(QgsProcessingParameterFeatureSource(self.ZONES,'Analysis zones (optional)',types=[QgsProcessing.TypeVectorPolygon],optional=True))
        self.addParameter(QgsProcessingParameterField(self.ZONEID,'Zone ID field',parentLayerParameterName=self.ZONES,optional=True))
        self.addParameter(QgsProcessingParameterField(self.ZONENAME,'Zone name field (optional)',parentLayerParameterName=self.ZONES,optional=True))
        self.addParameter(QgsProcessingParameterEnum(self.ZONERULE,'Zone pixel rule',options=list(ZONE_PIXEL_RULES),defaultValue=0))
        self.addParameter(QgsProcessingParameterFeatureSource(self.CORE,'Urban core layer (optional point or polygon)',types=[QgsProcessing.TypeVectorPoint,QgsProcessing.TypeVectorPolygon],optional=True))
        self.addParameter(QgsProcessingParameterString(self.DIST,'Gradient distances in metres',defaultValue='2000,5000,10000,15000'))
        self.addParameter(QgsProcessingParameterBoolean(self.MOSAICS,'Build annual index VRT mosaics',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.MOSAIC_TIF,'Also write annual GeoTIFF mosaics',defaultValue=False))
        self.addParameter(QgsProcessingParameterBoolean(self.PREVIEWS,'Write PNG previews',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.DASHBOARD,'Build offline analytical dashboard',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.AUTO,'Auto-load annual index mosaics and analysis layers',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.OVERVIEWS,'Build raster overviews',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.RESUME,'Resume compatible P02 run',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.OVERWRITE,'Overwrite existing validated index rasters',defaultValue=False))
        self.addParameter(QgsProcessingParameterFolderDestination(self.OUT,'P02 output parent folder'))

    def _read_parameters(self,p,ctx,identity,zones_src,core_src,source_reference,source_mode='P01_RUN_FOLDER',observation_support_mode='TRUE_OBSERVATION_COUNT'):
        indices={
            'NDVI':self.parameterAsBool(p,self.NDVI,ctx),'NDBI':self.parameterAsBool(p,self.NDBI,ctx),
            'MNDWI':self.parameterAsBool(p,self.MNDWI,ctx),'SAVI':self.parameterAsBool(p,self.SAVI,ctx)
        }
        selected=tuple(i for i in INDEX_ORDER if indices[i])
        years=parse_years(self.parameterAsString(p,self.YEARS,ctx),identity.available_years)
        savi_l=self.parameterAsDouble(p,self.SAVIL,ctx)
        validity=INDEX_VALIDITY_MODES[self.parameterAsEnum(p,self.VALIDITY,ctx)]
        zone_rule=ZONE_PIXEL_RULES[self.parameterAsEnum(p,self.ZONERULE,ctx)]
        output=self.parameterAsString(p,self.OUT,ctx)
        validate_basic(selected,savi_l,validity,zone_rule,output)
        zid=(self.parameterAsString(p,self.ZONEID,ctx) or '').strip() or None
        zname=(self.parameterAsString(p,self.ZONENAME,ctx) or '').strip() or None
        if zones_src is not None and not zid: raise ConfigurationError('ZONE_ID_FIELD is required when ANALYSIS_ZONES is supplied.')
        dist=parse_gradient_distances(self.parameterAsString(p,self.DIST,ctx))
        zone_fp=feature_source_fingerprint(zones_src,zid,zname) if zones_src is not None else ''
        core_fp=feature_source_fingerprint(core_src) if core_src is not None else ''
        return RunConfig(
            p01_run_folder=source_reference, output_folder=output, selected_years=years,
            generate_ndvi=indices['NDVI'],generate_ndbi=indices['NDBI'],generate_mndwi=indices['MNDWI'],generate_savi=indices['SAVI'],
            savi_l=savi_l,validity_mode=validity,generate_grid_statistics=self.parameterAsBool(p,self.GRIDSTATS,ctx),
            analysis_zones_supplied=zones_src is not None,zone_id_field=zid,zone_name_field=zname,zone_pixel_rule=zone_rule,
            urban_core_supplied=core_src is not None,gradient_distances_m=dist,
            build_index_mosaics=self.parameterAsBool(p,self.MOSAICS,ctx),write_geotiff_mosaics=self.parameterAsBool(p,self.MOSAIC_TIF,ctx),
            write_previews=self.parameterAsBool(p,self.PREVIEWS,ctx),build_dashboard=self.parameterAsBool(p,self.DASHBOARD,ctx),
            auto_load_mosaics=self.parameterAsBool(p,self.AUTO,ctx),build_overviews=self.parameterAsBool(p,self.OVERVIEWS,ctx),
            resume_existing=self.parameterAsBool(p,self.RESUME,ctx),overwrite_existing=self.parameterAsBool(p,self.OVERWRITE,ctx),
            p01_run_id=identity.run_id,p01_config_hash=identity.config_hash,project_name=identity.project_name,sensor=identity.sensor,sensor_code=identity.sensor_code,
            crs_authid=identity.crs_authid,resolution_m=identity.resolution_m,min_valid_coverage_percent=identity.min_valid_coverage_percent,
            zone_fingerprint=zone_fp,urban_core_fingerprint=core_fp,source_mode=source_mode,observation_support_mode=observation_support_mode,source_reference=source_reference
        )

    @staticmethod
    def _run_id(cfg_hash): return f"P02_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{cfg_hash[:6].upper()}"

    @staticmethod
    def _disk_preflight(config,sources,grids):
        nidx=len(config.selected_indices()); raw=0
        for s in sources:
            g=grids.get(s.grid_id)
            if g: raw += int(g.width_px*g.height_px*4*nidx)
        required=int(raw*2.5 + (raw if config.write_geotiff_mosaics else 0))
        free=shutil.disk_usage(os.path.abspath(config.output_folder)).free
        if free < required:
            raise ConfigurationError('INSUFFICIENT_DISK_SPACE: estimated {:.2f} GB, available {:.2f} GB'.format(required/1073741824.0,free/1073741824.0))
        return required,free

    def processAlgorithm(self,p,ctx,fb):
        started=utc_now_iso(); cancelled=False; dashboard_failed=False; gpkg_failed=False
        try:
            mode=INPUT_MODES[self.parameterAsEnum(p,self.MODE,ctx)]
            output_parent=self.parameterAsString(p,self.OUT,ctx)
            source_notes={}
            if mode=='P01_RUN_FOLDER':
                p01_folder=self.parameterAsFile(p,self.P01,ctx)
                if not p01_folder: raise QgsProcessingException('P01_RUN_FOLDER is required when INPUT_MODE=P01_RUN_FOLDER.')
                source_reference=p01_folder
                source_manager=P01SourceManager(p01_folder); identity=source_manager.read_identity()
                support_mode='TRUE_OBSERVATION_COUNT'
            else:
                local_path=self.parameterAsFile(p,self.LOCAL,ctx)
                if not local_path: raise QgsProcessingException('LOCAL_SPECTRAL_RASTER is required when INPUT_MODE=LOCAL_MULTIBAND_GEOTIFF.')
                src_crs=self.parameterAsCrs(p,self.LOCALSRCCRS,ctx)
                dst_crs=self.parameterAsCrs(p,self.LOCALCRS,ctx)
                src_auth=(src_crs.authid() or src_crs.toWkt()) if src_crs.isValid() else ''
                dst_auth=(dst_crs.authid() or dst_crs.toWkt()) if dst_crs.isValid() else ''
                crs_mode=LOCAL_ANALYSIS_CRS_MODES[self.parameterAsEnum(p,self.LOCALCRSMODE,ctx)]
                source_manager=LocalRasterSourceManager(
                    raster_path=local_path,output_parent=output_parent,year_raw=self.parameterAsString(p,self.YEARS,ctx),
                    project_name=self.parameterAsString(p,self.LOCALPROJECT,ctx),sensor=self.parameterAsString(p,self.LOCALSENSOR,ctx),
                    sensor_code=self.parameterAsString(p,self.LOCALSENSORCODE,ctx),band_map=self.parameterAsString(p,self.LOCALBANDS,ctx),
                    observation_path=self.parameterAsFile(p,self.LOCALOBS,ctx),source_crs_override=src_auth,
                    analysis_crs_mode=crs_mode,analysis_crs_authid=dst_auth,target_resolution_m=self.parameterAsDouble(p,self.LOCALRES,ctx)
                )
                identity=source_manager.read_identity(); source_reference=local_path
                source_notes=source_manager.source_notes(); support_mode=source_notes.get('observation_support_mode','BINARY_VALIDITY_PROXY')
            target_crs=QgsCoordinateReferenceSystem(identity.crs_authid)
            if not target_crs.isValid() or target_crs.isGeographic() or target_crs.mapUnits()!=Qgis.DistanceUnit.Meters:
                raise QgsProcessingException('Analytical CRS must be a projected CRS with metre units.')
            zones_src=self.parameterAsSource(p,self.ZONES,ctx); core_src=self.parameterAsSource(p,self.CORE,ctx)
            config=self._read_parameters(p,ctx,identity,zones_src,core_src,source_reference,mode,support_mode); cfg_hash=config_hash(config)
            sources=source_manager.discover_sources(config.selected_years); grids=source_manager.read_grid_geometries(config.resolution_m)
            if not sources: raise QgsProcessingException('No source records match the selected year(s).')
            required,free=self._disk_preflight(config,sources,grids)

            candidate_run=self._run_id(cfg_hash); workspace=WorkspaceManager(config,cfg_hash,candidate_run)
            if os.path.exists(workspace.analysis_config):
                try:
                    old=read_json(workspace.analysis_config)
                except Exception: old={}
                if old.get('p02_config_hash')==cfg_hash and config.resume_existing and old.get('p02_run_id'):
                    candidate_run=str(old['p02_run_id']); workspace=WorkspaceManager(config,cfg_hash,candidate_run)
                elif not config.resume_existing and not config.overwrite_existing:
                    raise QgsProcessingException('A compatible P02 output folder already exists. Enable RESUME_EXISTING or OVERWRITE_EXISTING, or choose another output folder.')
            workspace.prepare()
            try:
                if os.path.exists(workspace.complete): os.remove(workspace.complete)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 206); fallback retained")
            logger=EventLogger(workspace,candidate_run,fb); logger.info('INIT','RUN_STARTED',f'{TOOL_DISPLAY_NAME} {TOOL_VERSION}')
            logger.info('CONFIG','DISK_PREFLIGHT',f'estimated_required={required} bytes; free={free} bytes')
            manifests=ManifestManager(workspace,candidate_run,config)
            config_doc={**asdict(config),'tool_name':TOOL_NAME,'tool_version':TOOL_VERSION,'p02_run_id':candidate_run,'p02_config_hash':cfg_hash,'created_utc':started,
                        'selected_indices':config.selected_indices(),'environment':environment_metadata(),'estimated_working_bytes':required,'free_bytes_at_start':free,
                        'input_mode':mode,'source_notes':source_notes,
                        'method_notes':{'nodata':NODATA_FLOAT,'denominator_epsilon':INDEX_DENOMINATOR_EPSILON,'percentile_method':'numpy.percentile(method=linear)','std_ddof':0,
                                        'observation_support_mode':support_mode,'binary_proxy_warning':'Binary validity proxy is evidence availability, not acquisition count.' if support_mode=='BINARY_VALIDITY_PROXY' else ''}}
            manifests.write_config(config_doc)

            stats_engine=StatisticsEngine(); validator=ValidationManager(config,logger); index_engine=RasterIndexEngine(config,workspace,logger); grid_engine=GridAnalyticsEngine(config,stats_engine)
            mosaic_manager=MosaicManager(config,workspace,validator,logger); zone_engine=ZoneEngine(config,stats_engine,workspace,logger); gradient_engine=GradientEngine(config,zone_engine,logger)
            comparison_engine=ComparisonEngine(config); gpkg=GeoPackageManager(workspace.gpkg,config.crs_authid); dashboard=DashboardManager(workspace,config); previews=PreviewManager(workspace)

            zones=[]; zone_prepare_issues=[]
            if zones_src is not None:
                zones,zone_prepare_issues=zone_engine.prepare_zones(zones_src,zones_src.sourceCrs(),target_crs)
                for zid,code in zone_prepare_issues: logger.warning('ZONE_PREPARATION',code,f'Zone {zid or "<NULL>"}: {code}',zone_id=zid)
            gradients=[]
            if core_src is not None: gradients=gradient_engine.prepare(core_src,core_src.sourceCrs(),target_crs)

            grid_results=[]; selected_indices=config.selected_indices(); total=len(sources)
            for i,source in enumerate(sources,1):
                if fb.isCanceled(): cancelled=True; break
                fb.setProgress(int((i-1)/max(1,total)*60)); fb.pushInfo(f'P02 {source.year} | {source.grid_id} ({i}/{total})')
                t0=datetime.now(timezone.utc); g=grids.get(source.grid_id)
                if g is None:
                    qc=SourceValidationResult(technical_pass=False,data_qc='NOT_ASSESSED',issue_codes=['GRID_ALIGNMENT_FAILED'])
                    r=GridYearResult(source,qc); StatusEngine.determine_grid_result(r,selected_indices,config.min_valid_coverage_percent); grid_results.append(r); manifests.upsert_grid_result(r); continue
                try:
                    qc=validator.validate_source_pair(source,g); manifests.record_source(source,qc,g)
                    result=GridYearResult(source,qc)
                    if qc.technical_pass:
                        try:
                            arts=index_engine.process(source,qc,selected_indices,feedback=fb,existing_validator=validator,config_hash=cfg_hash)
                            result.artifacts=arts
                            for art in arts.values(): manifests.record_artifact(art,source)
                            if config.generate_grid_statistics:
                                result.index_stats,result.observation_stats=grid_engine.calculate(source,arts)
                                for art in arts.values(): manifests.record_artifact(art,source)
                        except InterruptedError:
                            cancelled=True; result.analysis_status=STATUS_CANCELLED; result.technical_qc='NOT_ASSESSED'; grid_results.append(result); break
                        except Exception as e:
                            logger.error('INDEX_CALCULATION','INDEX_CALCULATION_FAILED',str(e),year=source.year,grid_id=source.grid_id)
                            result.issue_codes.append('INDEX_CALCULATION_FAILED')
                    StatusEngine.determine_grid_result(result,selected_indices,config.min_valid_coverage_percent)
                    result.processing_seconds=round((datetime.now(timezone.utc)-t0).total_seconds(),3)
                    manifests.upsert_grid_result(result); grid_results.append(result)
                    try: gpkg.write_grid_analysis(grid_results,grids)
                    except Exception as e: gpkg_failed=True; logger.warning('FINALIZE','GPKG_INCREMENTAL_WRITE_FAILED',str(e))
                except Exception as e:
                    logger.error('FINALIZE','PROCESSING_FAILED',str(e)+' '+traceback.format_exc(),year=source.year,grid_id=source.grid_id)
                    # preserve terminal failed row
                    qc=SourceValidationResult(technical_pass=False,data_qc='NOT_ASSESSED',issue_codes=['SOURCE_RASTER_INVALID'])
                    result=GridYearResult(source,qc,analysis_status=STATUS_PROCESSING_FAILED,technical_qc=TECH_FAIL,data_qc=DATA_NOT_ASSESSED,issue_codes=['PROCESSING_FAILED'])
                    result.processing_seconds=round((datetime.now(timezone.utc)-t0).total_seconds(),3); grid_results.append(result)
                    try: manifests.upsert_grid_result(result)
                    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 264); fallback retained")

            try:
                gpkg.write_grid_analysis(grid_results,grids); gpkg_failed=False
            except Exception as e:
                gpkg_failed=True; logger.error('FINALIZE','GRID_GPKG_FAILED',str(e))

            # Annual VRTs: required for zonal/gradient/preview analytics even when public mosaic option is false.
            year_mosaics={}; need_vrt=config.build_index_mosaics or config.write_geotiff_mosaics or bool(zones) or bool(gradients) or config.write_previews
            if not cancelled and need_vrt:
                for y in config.selected_years:
                    pack={'indices':{},'obs_vrt':''}
                    year_results=[r for r in grid_results if r.source.year==y and r.source_qc.technical_pass]
                    obs_paths=[r.source.obscount_path for r in year_results if os.path.exists(r.source.obscount_path)]
                    for j,idx in enumerate(selected_indices):
                        paths=[r.artifacts[idx].path for r in year_results if idx in r.artifacts and r.artifacts[idx].technical_qc==TECH_SUCCESS and os.path.exists(r.artifacts[idx].path)]
                        if not paths: continue
                        mr=mosaic_manager.build(y,idx,paths,obs_paths if j==0 else None,force=True)
                        if len(paths)<len(year_results): mr['review_codes'].append('PARTIAL_MOSAIC')
                        if mr.get('vrt_path'): pack['indices'][idx]=mr['vrt_path']; manifests.record_generic_artifact(f'INDEX_VRT:{y}:{idx}','INDEX_VRT',mr['vrt_path'],y,idx,mr['status'],mr['review_codes'])
                        if mr.get('geotiff_path'): manifests.record_generic_artifact(f'INDEX_GEOTIFF_MOSAIC:{y}:{idx}','INDEX_GEOTIFF_MOSAIC',mr['geotiff_path'],y,idx,mr['status'],mr['review_codes'])
                        if mr.get('obs_vrt_path'): pack['obs_vrt']=mr['obs_vrt_path']
                    # if first selected index did not create obs VRT but another did, build via first available index call
                    if not pack['obs_vrt'] and obs_paths and pack['indices']:
                        from osgeo import gdal
                        odir=workspace.mosaic_year_dir(y) if config.build_index_mosaics else os.path.join(workspace.temp,'analytical_vrt',str(y)); os.makedirs(odir,exist_ok=True)
                        op=os.path.join(odir,f'{config.project_name}_{config.sensor_code}_{y}_OBSCOUNT_{int(round(config.resolution_m))}M.vrt')
                        d=gdal.BuildVRT(op,obs_paths,options=gdal.BuildVRTOptions(resolution='highest',srcNodata=0,VRTNodata=0));
                        if d is not None: d.FlushCache(); d=None; pack['obs_vrt']=op
                    year_mosaics[y]=pack

            zone_results=[]
            if not cancelled and zones:
                fb.setProgress(72); zone_results=zone_engine.calculate(zones,year_mosaics,fb); manifests.write_zone_results(zone_results)
                try: gpkg.write_zone_analysis(zone_results)
                except Exception as e: gpkg_failed=True; logger.error('ZONE_STATISTICS','ZONE_GPKG_FAILED',str(e))
            gradient_results=[]
            if not cancelled and gradients:
                fb.setProgress(82); gradient_results=gradient_engine.calculate(gradients,year_mosaics,fb); manifests.write_gradient_results(gradient_results)
                try: gpkg.write_gradient(gradient_results)
                except Exception as e: gpkg_failed=True; logger.error('GRADIENT','GRADIENT_GPKG_FAILED',str(e))

            comparisons=[]
            if not cancelled and len(config.selected_years)>=2:
                fb.setProgress(88); comparisons=comparison_engine.compare(config.selected_years,grid_results,zone_results,gradient_results); manifests.write_comparisons(comparisons)

            if not cancelled and config.write_previews:
                for y,pack in year_mosaics.items():
                    for idx,vrt in pack.get('indices',{}).items():
                        try:
                            pp=previews.create(y,idx,vrt)
                            if pp: manifests.record_generic_artifact(f'PREVIEW:{y}:{idx}','PREVIEW',pp,y,idx)
                        except Exception as e: logger.warning('REPORT','VISUALIZATION_WARNING',str(e),year=y,index_name=idx)

            finished=utc_now_iso(); failed=sum(1 for r in grid_results if r.technical_qc==TECH_FAIL); reviews=sum(1 for r in grid_results if r.review_required)
            valid_art=sum(1 for r in grid_results for a in r.artifacts.values() if a.technical_qc==TECH_SUCCESS); fail_art=sum(1 for r in grid_results for a in r.artifacts.values() if a.technical_qc!=TECH_SUCCESS)
            run_status=StatusEngine.determine_run(grid_results,False,gpkg_failed,cancelled)
            summary=RunSummary(candidate_run,cfg_hash,config.p01_run_id,config.p01_config_hash,total,len(grid_results),sum(1 for r in grid_results if r.technical_qc==TECH_SUCCESS),reviews,failed,valid_art,fail_art,len(zone_results),len(gradient_results),sum(len(v.get('indices',{})) for v in year_mosaics.values()),run_status,started,finished)
            summary_dict=asdict(summary); summary_dict.update({'tool_name':TOOL_NAME,'tool_version':TOOL_VERSION,'project_name':config.project_name,'sensor':config.sensor,'resolution_m':config.resolution_m,'crs_authid':config.crs_authid,'selected_years':config.selected_years,'selected_indices':config.selected_indices()})
            manifests.write_summary(summary_dict)

            dash=''
            if config.build_dashboard:
                try: dash=dashboard.write(summary_dict,grid_results,zone_results,gradient_results,comparisons)
                except Exception as e:
                    dashboard_failed=True; logger.warning('REPORT','DASHBOARD_GENERATION_FAILED',str(e)); run_status=StatusEngine.determine_run(grid_results,True,gpkg_failed,cancelled); summary_dict['run_status']=run_status; manifests.write_summary(summary_dict)
            # Register primary non-raster artifacts.
            for aid,typ,path in [('GRID_CSV','CSV',workspace.grid_csv),('ZONE_CSV','CSV',workspace.zone_csv if zone_results else ''),('GRADIENT_CSV','CSV',workspace.gradient_csv if gradient_results else ''),('COMPARISON_CSV','CSV',workspace.comparison_csv if comparisons else ''),('ANALYSIS_GPKG','GRID_GPKG',workspace.gpkg),('DASHBOARD','DASHBOARD',dash)]:
                if path and os.path.exists(path): manifests.record_generic_artifact(aid,typ,path,status='OK')

            # Final consistency: no completion marker for cancelled runs. Partial scientific runs are terminal and auditable, therefore receive marker with RUN_PARTIAL.
            expected=total; terminal=len(grid_results)
            if not cancelled and terminal==expected:
                atomic_json(workspace.complete,{'p02_run_id':candidate_run,'p02_config_hash':cfg_hash,'p01_run_id':config.p01_run_id,'run_status':summary_dict['run_status'],'finished_utc':finished,'expected_jobs':expected,'completed_jobs':terminal,'valid_artifacts':valid_art,'failed_artifacts':fail_art,'tool_version':TOOL_VERSION})
            if config.auto_load_mosaics and config.build_index_mosaics and not cancelled:
                self._autoload(config,workspace,year_mosaics,ctx)
            fb.setProgress(100); fb.pushInfo('P02 completed: '+summary_dict['run_status']); fb.pushInfo('Output: '+workspace.root)
            return {'P02_OUTPUT_FOLDER':workspace.root,'ANALYSIS_GPKG':workspace.gpkg if os.path.exists(workspace.gpkg) else '',
                    'GRID_STATISTICS_CSV':workspace.grid_csv if os.path.exists(workspace.grid_csv) else '', 'ZONE_STATISTICS_CSV':workspace.zone_csv if os.path.exists(workspace.zone_csv) else '',
                    'GRADIENT_STATISTICS_CSV':workspace.gradient_csv if os.path.exists(workspace.gradient_csv) else '', 'YEARLY_COMPARISON_CSV':workspace.comparison_csv if os.path.exists(workspace.comparison_csv) else '',
                    'ANALYSIS_MANIFEST_CSV':workspace.analysis_manifest if os.path.exists(workspace.analysis_manifest) else '', 'DASHBOARD_HTML':dash,'MOSAIC_FOLDER':workspace.mosaic}
        except (ConfigurationError,P01SourceError) as e:
            raise QgsProcessingException(str(e))
        except QgsProcessingException:
            raise
        except Exception as e:
            raise QgsProcessingException(str(e) + '\n' + traceback.format_exc())

    @staticmethod
    def _autoload(config,workspace,year_mosaics,ctx):
        for y,pack in year_mosaics.items():
            for idx,path in pack.get('indices',{}).items():
                if path and os.path.exists(path):
                    lyr=QgsRasterLayer(path,f'{config.project_name} {y} {idx}')
                    if lyr.isValid(): QgsProject.instance().addMapLayer(lyr)
        if os.path.exists(workspace.gpkg):
            for lname,label in [('grid_analysis','P02 Grid Analysis'),('zone_analysis','P02 Zone Analysis'),('gradient_rings','P02 Gradient Rings')]:
                lyr=QgsVectorLayer(workspace.gpkg+'|layername='+lname,label,'ogr')
                if lyr.isValid(): QgsProject.instance().addMapLayer(lyr)
