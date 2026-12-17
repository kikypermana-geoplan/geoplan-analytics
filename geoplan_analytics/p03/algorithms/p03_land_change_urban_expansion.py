# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import json, os, shutil, traceback
from datetime import datetime, timezone
from qgis.core import (
    QgsProcessingAlgorithm,QgsProcessingException,QgsProcessingParameterFile,QgsProcessingParameterNumber,
    QgsProcessingParameterBoolean,QgsProcessingParameterFolderDestination,QgsProcessingOutputFolder,
    QgsProcessingOutputFile,QgsProject,QgsRasterLayer,QgsVectorLayer
)
from ..core.constants import TOOL_ID,TOOL_DISPLAY_NAME,TOOL_NAME,TOOL_VERSION,PROVIDER_NAME,AUTHOR,LC,LC_PALETTE,NEW_BUILT,NEW_BUILT_PALETTE,TRANS_GROUP,TRANS_PALETTE,EVIDENCE,RUN_OK,RUN_OK_WITH_REVIEW,RUN_PARTIAL,RUN_FAILED,RUN_CANCELLED
from ..core.source import prepare_source,audit_p01,comparability
from ..core.harmonize import write_common_aoi,aligned_bounds_from_wkt,warp_pair
from ..core.spectral import process_period
from ..core.change import process_change
from ..core.patches import build_outputs
from ..core.reporting import summary_metrics,MapWriter,bar_svg,write_html
from ..core.xlsx_safe import write_xlsx
from ..utils.hash_utils import safe_name,canonical_hash,sha256_file
from ..utils.io_utils import ensure_dir,atomic_json,atomic_text,write_csv,zip_tree,utc_now

class PWKGEELandChangeUrbanExpansion(QgsProcessingAlgorithm):
    BASE_ZIP='BASE_P01_ZIP'; BASE_FOLDER='BASE_P01_FOLDER'; BASE_YEAR='BASE_YEAR'
    TARGET_ZIP='TARGET_P01_ZIP'; TARGET_FOLDER='TARGET_P01_FOLDER'; TARGET_YEAR='TARGET_YEAR'
    CROSS='ALLOW_CROSS_SENSOR'; METHOD='ALLOW_COMPOSITE_METHOD_MISMATCH'; AOI_MIN='MIN_AOI_OVERLAP'
    SAVI_L='SAVI_L'; EINS='EVIDENCE_INSUFFICIENT_MAX'; EMOD='EVIDENCE_MODERATE_START'; ESTR='EVIDENCE_STRONG_START'
    WATER='LC_WATER_MNDWI'; WATER_NDVI='LC_WATER_NDVI_MAX'; BUILT='LC_BUILT_NDBI'; BUILT_NDVI='LC_BUILT_NDVI_MAX'; BARE='LC_BARE_BSI'
    DENSE='LC_DENSE_NDVI'; SPARSE_MIN='LC_SPARSE_NDVI_MIN'; SPARSE_MAX='LC_SPARSE_NDVI_MAX'; AGRI_MIN='LC_AGRI_NDVI_MIN'; AGRI_MAX='LC_AGRI_NDVI_MAX'; AGRI_BSI='LC_AGRI_BSI_MAX'; WET_MNDWI='LC_WET_MNDWI_MIN'; WET_NDVI='LC_WET_NDVI_MIN'; WET_NDMI='LC_WET_NDMI_MIN'
    EPS='CHANGE_EPSILON'; MINPATCH='MIN_ANALYTIC_PATCH_PIXELS'; LARGE='LARGE_REVIEW_PATCH_M2'; OVERWRITE='OVERWRITE'; MAPS='WRITE_MAPS'; XLSX='WRITE_XLSX'; HTML='WRITE_HTML'; ZIPFINAL='WRITE_FINAL_ZIP'; AUTOLOAD='AUTO_LOAD'; OUT='OUTPUT_FOLDER'
    OUT_FOLDER='ANALYSIS_FOLDER'; OUT_HTML='HTML_REPORT'; OUT_GPKG='GPKG'; OUT_XLSX='XLSX'; OUT_ZIP='FINAL_ZIP'

    def name(self): return TOOL_ID
    def displayName(self): return 'P03 — Land Change & Urban Expansion'
    def group(self): return 'P03 — Land Change & Urban Expansion'
    def groupId(self): return 'pwk_gee_land_change_urban_expansion'
    def shortHelpString(self):
        return ('P03 compares TWO read-only PWK-GEE P01 acquisition packages from different years. '
                'No imagery is downloaded. Supports Sentinel-2 and Landsat P01 outputs, builds harmonized spectral land-cover classes, '
                'six index deltas, transition matrices, new built-up evidence, LEI morphology, direction, QA, GPKG, XLSXSAFE, maps and HTML. '
                'Spectral classes are planning-support evidence, not legal land use or building ground truth.')
    def createInstance(self): return PWKGEELandChangeUrbanExpansion()
    def flags(self): return super().flags() | QgsProcessingAlgorithm.FlagNoThreading

    def initAlgorithm(self,config=None):
        self.addParameter(QgsProcessingParameterFile(self.BASE_ZIP,'BASE P01 package ZIP (preferred)',behavior=QgsProcessingParameterFile.File,fileFilter='ZIP (*.zip)',optional=True))
        self.addParameter(QgsProcessingParameterFile(self.BASE_FOLDER,'BASE P01 run folder (alternative to ZIP)',behavior=QgsProcessingParameterFile.Folder,optional=True))
        self.addParameter(QgsProcessingParameterNumber(self.BASE_YEAR,'BASE year override (0 = auto-detect single year)',QgsProcessingParameterNumber.Integer,defaultValue=0,minValue=0,maxValue=2100))
        self.addParameter(QgsProcessingParameterFile(self.TARGET_ZIP,'TARGET P01 package ZIP (preferred)',behavior=QgsProcessingParameterFile.File,fileFilter='ZIP (*.zip)',optional=True))
        self.addParameter(QgsProcessingParameterFile(self.TARGET_FOLDER,'TARGET P01 run folder (alternative to ZIP)',behavior=QgsProcessingParameterFile.Folder,optional=True))
        self.addParameter(QgsProcessingParameterNumber(self.TARGET_YEAR,'TARGET year override (0 = auto-detect single year)',QgsProcessingParameterNumber.Integer,defaultValue=0,minValue=0,maxValue=2100))
        self.addParameter(QgsProcessingParameterBoolean(self.CROSS,'Advanced: allow Landsat ↔ Sentinel cross-sensor comparison',defaultValue=False))
        self.addParameter(QgsProcessingParameterBoolean(self.METHOD,'Advanced: allow different annual composite methods',defaultValue=False))
        self.addParameter(QgsProcessingParameterNumber(self.AOI_MIN,'Minimum AOI overlap ratio',QgsProcessingParameterNumber.Double,defaultValue=0.95,minValue=0.5,maxValue=1.0))
        self.addParameter(QgsProcessingParameterNumber(self.SAVI_L,'SAVI L',QgsProcessingParameterNumber.Double,defaultValue=0.5,minValue=0,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.EINS,'Evidence: insufficient maximum observation count',QgsProcessingParameterNumber.Integer,defaultValue=2,minValue=1,maxValue=1000))
        self.addParameter(QgsProcessingParameterNumber(self.EMOD,'Evidence: moderate starts at observation count',QgsProcessingParameterNumber.Integer,defaultValue=5,minValue=2,maxValue=1000))
        self.addParameter(QgsProcessingParameterNumber(self.ESTR,'Evidence: strong starts at observation count',QgsProcessingParameterNumber.Integer,defaultValue=10,minValue=3,maxValue=1000))
        self.addParameter(QgsProcessingParameterNumber(self.WATER,'Land cover: water MNDWI threshold',QgsProcessingParameterNumber.Double,defaultValue=0.20,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.WATER_NDVI,'Land cover: water maximum NDVI',QgsProcessingParameterNumber.Double,defaultValue=0.40,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.BUILT,'Land cover: built spectral NDBI threshold',QgsProcessingParameterNumber.Double,defaultValue=0.10,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.BUILT_NDVI,'Land cover: built spectral maximum NDVI',QgsProcessingParameterNumber.Double,defaultValue=0.45,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.BARE,'Land cover: bare/open BSI threshold',QgsProcessingParameterNumber.Double,defaultValue=0.10,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.DENSE,'Land cover: dense vegetation NDVI threshold',QgsProcessingParameterNumber.Double,defaultValue=0.65,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.SPARSE_MIN,'Land cover: low/sparse vegetation minimum NDVI',QgsProcessingParameterNumber.Double,defaultValue=0.20,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.SPARSE_MAX,'Land cover: low/sparse vegetation maximum NDVI',QgsProcessingParameterNumber.Double,defaultValue=0.45,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.AGRI_MIN,'Land cover: agricultural/herbaceous candidate minimum NDVI',QgsProcessingParameterNumber.Double,defaultValue=0.45,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.AGRI_MAX,'Land cover: agricultural/herbaceous candidate maximum NDVI',QgsProcessingParameterNumber.Double,defaultValue=0.65,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.AGRI_BSI,'Land cover: agricultural/herbaceous candidate maximum BSI',QgsProcessingParameterNumber.Double,defaultValue=0.10,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.WET_MNDWI,'Land cover: wet/flooded vegetation minimum MNDWI',QgsProcessingParameterNumber.Double,defaultValue=0.00,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.WET_NDVI,'Land cover: wet/flooded vegetation minimum NDVI',QgsProcessingParameterNumber.Double,defaultValue=0.30,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.WET_NDMI,'Land cover: wet/flooded vegetation minimum NDMI',QgsProcessingParameterNumber.Double,defaultValue=0.00,minValue=-1,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.EPS,'Spectral change epsilon',QgsProcessingParameterNumber.Double,defaultValue=0.05,minValue=0,maxValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.MINPATCH,'Minimum analytic new-built patch (pixels)',QgsProcessingParameterNumber.Integer,defaultValue=5,minValue=1,maxValue=10000))
        self.addParameter(QgsProcessingParameterNumber(self.LARGE,'Large new-built patch review threshold (m²)',QgsProcessingParameterNumber.Double,defaultValue=10000,minValue=0,maxValue=1e10))
        self.addParameter(QgsProcessingParameterBoolean(self.OVERWRITE,'Overwrite derived P03 outputs',defaultValue=False))
        self.addParameter(QgsProcessingParameterBoolean(self.MAPS,'Write PNG maps and SVG charts',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.XLSX,'Write XLSXSAFE workbook',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.HTML,'Write offline HTML report',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.ZIPFINAL,'Write final analysis ZIP',defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(self.AUTOLOAD,'Auto-load selected final layers',defaultValue=True))
        self.addParameter(QgsProcessingParameterFolderDestination(self.OUT,'Output parent folder'))
        self.addOutput(QgsProcessingOutputFolder(self.OUT_FOLDER,'Analysis folder'))
        self.addOutput(QgsProcessingOutputFile(self.OUT_HTML,'HTML report'))
        self.addOutput(QgsProcessingOutputFile(self.OUT_GPKG,'GeoPackage'))
        self.addOutput(QgsProcessingOutputFile(self.OUT_XLSX,'XLSXSAFE workbook'))
        self.addOutput(QgsProcessingOutputFile(self.OUT_ZIP,'Final analysis ZIP'))

    def _p(self,parameters,context):
        return {
          'base_zip':self.parameterAsFile(parameters,self.BASE_ZIP,context),'base_folder':self.parameterAsFile(parameters,self.BASE_FOLDER,context),'base_year':self.parameterAsInt(parameters,self.BASE_YEAR,context),
          'target_zip':self.parameterAsFile(parameters,self.TARGET_ZIP,context),'target_folder':self.parameterAsFile(parameters,self.TARGET_FOLDER,context),'target_year':self.parameterAsInt(parameters,self.TARGET_YEAR,context),
          'allow_cross_sensor':self.parameterAsBool(parameters,self.CROSS,context),'allow_method_mismatch':self.parameterAsBool(parameters,self.METHOD,context),'min_aoi_overlap':self.parameterAsDouble(parameters,self.AOI_MIN,context),
          'savi_l':self.parameterAsDouble(parameters,self.SAVI_L,context),'evid_insuf_max':self.parameterAsInt(parameters,self.EINS,context),'evid_moderate_start':self.parameterAsInt(parameters,self.EMOD,context),'evid_strong_start':self.parameterAsInt(parameters,self.ESTR,context),
          'water_mndwi':self.parameterAsDouble(parameters,self.WATER,context),'water_ndvi_max':self.parameterAsDouble(parameters,self.WATER_NDVI,context),'built_ndbi':self.parameterAsDouble(parameters,self.BUILT,context),'built_ndvi_max':self.parameterAsDouble(parameters,self.BUILT_NDVI,context),'bare_bsi':self.parameterAsDouble(parameters,self.BARE,context),
          'dense_ndvi':self.parameterAsDouble(parameters,self.DENSE,context),'sparse_ndvi_min':self.parameterAsDouble(parameters,self.SPARSE_MIN,context),'sparse_ndvi_max':self.parameterAsDouble(parameters,self.SPARSE_MAX,context),'agri_ndvi_min':self.parameterAsDouble(parameters,self.AGRI_MIN,context),'agri_ndvi_max':self.parameterAsDouble(parameters,self.AGRI_MAX,context),'agri_bsi_max':self.parameterAsDouble(parameters,self.AGRI_BSI,context),'wet_mndwi_min':self.parameterAsDouble(parameters,self.WET_MNDWI,context),'wet_ndvi_min':self.parameterAsDouble(parameters,self.WET_NDVI,context),'wet_ndmi_min':self.parameterAsDouble(parameters,self.WET_NDMI,context),
          'change_epsilon':self.parameterAsDouble(parameters,self.EPS,context),'min_patch_pixels':self.parameterAsInt(parameters,self.MINPATCH,context),'large_review_m2':self.parameterAsDouble(parameters,self.LARGE,context),
          'overwrite':self.parameterAsBool(parameters,self.OVERWRITE,context),'write_maps':self.parameterAsBool(parameters,self.MAPS,context),'write_xlsx':self.parameterAsBool(parameters,self.XLSX,context),'write_html':self.parameterAsBool(parameters,self.HTML,context),'write_zip':self.parameterAsBool(parameters,self.ZIPFINAL,context),'autoload':self.parameterAsBool(parameters,self.AUTOLOAD,context),'output_parent':self.parameterAsString(parameters,self.OUT,context)
        }

    def _validate_thresholds(self,p):
        if not (p['evid_insuf_max'] < p['evid_moderate_start'] < p['evid_strong_start']): raise QgsProcessingException('Evidence thresholds must satisfy insufficient_max < moderate_start < strong_start.')
        if not (p['sparse_ndvi_min'] < p['sparse_ndvi_max'] <= p['dense_ndvi']): raise QgsProcessingException('Vegetation NDVI thresholds are inconsistent.')
        if not (p['agri_ndvi_min'] < p['agri_ndvi_max']): raise QgsProcessingException('Agricultural/herbaceous candidate NDVI minimum must be below maximum.')

    def processAlgorithm(self,parameters,context,feedback):
        p=self._p(parameters,context); self._validate_thresholds(p); os.environ['GDAL_NUM_THREADS']='1'
        if not p['output_parent']: raise QgsProcessingException('OUTPUT_FOLDER is required.')
        ensure_dir(p['output_parent']); cache=ensure_dir(os.path.join(p['output_parent'],'.pwk_p03_input_cache'))
        run_status=RUN_FAILED; qa=[]; html_path=gpkg_path=xlsx_path=zip_path=''; run_root=''
        try:
            feedback.pushInfo('P03 v1.1.4: auditing BASE and TARGET P01 packages. No imagery will be downloaded.')
            if p['base_zip'] and p['base_folder']: feedback.pushWarning('BASE: ZIP and folder were both supplied; ZIP takes precedence. Leave the alternative field empty on future runs.')
            if p['target_zip'] and p['target_folder']: feedback.pushWarning('TARGET: ZIP and folder were both supplied; ZIP takes precedence. Leave the alternative field empty on future runs.')
            br,bhash,bkind=prepare_source(p['base_zip'],p['base_folder'],cache,'BASE',feedback); tr,thash,tkind=prepare_source(p['target_zip'],p['target_folder'],cache,'TARGET',feedback)
            base_pkg=audit_p01(br,bhash,bkind,p['base_year']); target_pkg=audit_p01(tr,thash,tkind,p['target_year'])
            if base_pkg.year>=target_pkg.year: raise QgsProcessingException(f'BASE year must be earlier than TARGET year: {base_pkg.year} vs {target_pkg.year}')
            comp=comparability(base_pkg,target_pkg,p['allow_cross_sensor'],p['allow_method_mismatch'],p['min_aoi_overlap'])
            feedback.pushInfo(f"Comparability: {comp['grade']} | {base_pkg.sensor} {base_pkg.year} vs {target_pkg.sensor} {target_pkg.year} | common {comp['common_resolution_m']:.1f} m")
            substantive={k:v for k,v in p.items() if k not in ('output_parent','autoload','write_maps','write_xlsx','write_html','write_zip','overwrite')}; substantive.update({'base_sha256':bhash,'target_sha256':thash,'base_run_id':base_pkg.run_id,'target_run_id':target_pkg.run_id,'base_year_detected':base_pkg.year,'target_year_detected':target_pkg.year,'comparability':{k:v for k,v in comp.items() if k not in ('common_aoi_wkt','analysis_srs_wkt')}})
            cfg_hash=canonical_hash(substantive); project=safe_name(base_pkg.project); run_id='P03_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+cfg_hash[:10]
            run_root=ensure_dir(os.path.join(p['output_parent'],f'PWK_GEE_P03_{project}_{base_pkg.year}_{target_pkg.year}'))
            dirs={k:ensure_dir(os.path.join(run_root,k)) for k in ['00_project','01_source_audit','02_normalized_base','03_normalized_target','04_base_analytics','05_target_analytics','06_change','07_vector','08_tables','09_maps','10_charts','11_report','12_metadata','13_logs','14_final_package']}
            atomic_json(os.path.join(dirs['00_project'],'analysis_configuration.json'),{'tool':TOOL_NAME,'version':TOOL_VERSION,'author':AUTHOR,'run_id':run_id,'config_hash':cfg_hash,'parameters':substantive,'scientific_rules':['P03 does not download imagery','P01 is the mandatory upstream source','Spectral land-cover class != legal land use','Agricultural/herbaceous class is a spectral candidate','NoData != zero','Observation support != spectral condition','NDMI is not independent from NDBI when using same NIR/SWIR1','Observed change != legal violation','Outlying != automatic urban sprawl']})
            atomic_json(os.path.join(dirs['01_source_audit'],'source_comparability.json'),{k:v for k,v in comp.items() if k not in ('common_aoi_wkt','analysis_srs_wkt')})
            source_rows=[]
            for label,pkg in [('BASE',base_pkg),('TARGET',target_pkg)]: source_rows.append({'period':label,'source_kind':pkg.source_kind,'source_hash':pkg.source_hash,'project':pkg.project,'year':pkg.year,'sensor':pkg.sensor,'crs':pkg.crs,'resolution_m':pkg.scale,'composite':pkg.method,'temporal_mode':pkg.temporal_mode,'months':';'.join(map(str,pkg.months)),'run_id':pkg.run_id,'config_hash':pkg.config_hash,'grid_count':len(pkg.spectral_files)})
            write_csv(os.path.join(dirs['01_source_audit'],'source_audit.csv'),list(source_rows[0].keys()),source_rows)
            for w in comp['warnings']: qa.append({'code':w,'severity':'REVIEW','stage':'COMPARABILITY','message':w})
            # inherit upstream P01 warnings/issues
            for label,pkg in [('BASE',base_pkg),('TARGET',target_pkg)]:
                for row in pkg.run_manifest:
                    for code in [x for x in str(row.get('review_codes') or '').split(';') if x]: qa.append({'code':f'{label}_{code}','severity':'REVIEW','stage':'P01_SOURCE','message':str(row.get('review_reason') or code)})
                    for code in [x for x in str(row.get('issue_codes') or '').split(';') if x]: qa.append({'code':f'{label}_{code}','severity':'WARNING','stage':'P01_SOURCE','message':code})
            # disk preflight: conservative derived-space estimate
            src_bytes=sum(os.path.getsize(x) for x in base_pkg.spectral_files+base_pkg.obs_files+target_pkg.spectral_files+target_pkg.obs_files if os.path.exists(x)); required=max(2*1024**3,int(src_bytes*4.0)); free=shutil.disk_usage(run_root).free
            if free<required: raise QgsProcessingException(f'INSUFFICIENT_DISK_SPACE: estimated {required/1024**3:.2f} GB, available {free/1024**3:.2f} GB')
            common_aoi_gpkg=os.path.join(dirs['01_source_audit'],'common_aoi.gpkg'); write_common_aoi(common_aoi_gpkg,comp['common_aoi_wkt'],comp['analysis_srs_wkt']); bounds=aligned_bounds_from_wkt(comp['common_aoi_wkt'],comp['common_resolution_m'])
            feedback.setProgress(10); bnorm=warp_pair(base_pkg,'base',dirs['02_normalized_base'],comp['analysis_srs_wkt'],common_aoi_gpkg,bounds,comp['common_resolution_m'],p['overwrite']); feedback.setProgress(20); tnorm=warp_pair(target_pkg,'target',dirs['03_normalized_target'],comp['analysis_srs_wkt'],common_aoi_gpkg,bounds,comp['common_resolution_m'],p['overwrite'])
            feedback.pushInfo('Computing harmonized spectral indices, observation evidence and 8-class land-cover evidence.')
            feedback.pushInfo(f'BASE analytics: {bnorm["spectral"]} | obs={bnorm["obs"]}')
            base=process_period(bnorm['spectral'],bnorm['obs'],dirs['04_base_analytics'],base_pkg.year,p,p['overwrite'],feedback); feedback.setProgress(40)
            feedback.pushInfo('BASE analytics completed.')
            feedback.pushInfo(f'TARGET analytics: {tnorm["spectral"]} | obs={tnorm["obs"]}')
            target=process_period(tnorm['spectral'],tnorm['obs'],dirs['05_target_analytics'],target_pkg.year,p,p['overwrite'],feedback); feedback.setProgress(55)
            feedback.pushInfo('TARGET analytics completed. Computing temporal change engine.')
            change=process_change(base,target,dirs['06_change'],p,comp,p['overwrite'],feedback); feedback.setProgress(70)
            gpkg_path=os.path.join(dirs['07_vector'],'PWK_GEE_P03_Land_Change_Urban_Expansion.gpkg'); patch_rows,patch_summary=build_outputs(gpkg_path,common_aoi_gpkg,base,change,base_pkg.year,target_pkg.year,comp['common_resolution_m'],p['min_patch_pixels'],run_id,p['large_review_m2'],feedback); feedback.setProgress(80)
            summary,class_rows,transition_rows=summary_metrics(base,target,change,patch_rows,comp,run_id)
            # conservation QA
            built_identity=summary['built_base_ha']+summary['raw_new_built_ha']-summary['built_loss_ha']; tol=max(comp['common_resolution_m']**2/10000.0,0.01)
            if abs(built_identity-summary['built_target_ha'])>tol: qa.append({'code':'BUILT_BALANCE_FAILED','severity':'FAIL','stage':'QA','message':f"base+new-loss={built_identity:.4f} ha vs target={summary['built_target_ha']:.4f} ha"})
            else: qa.append({'code':'BUILT_BALANCE_PASS','severity':'PASS','stage':'QA','message':'Categorical built-area balance closes within pixel tolerance.'})
            if comp['grade'].startswith('C_'): qa.append({'code':'COMPARABILITY_REVIEW','severity':'REVIEW','stage':'QA','message':comp['grade']})
            review_rows=[r for r in patch_rows if r.get('review')]
            # tables
            write_csv(os.path.join(dirs['08_tables'],'land_cover_summary.csv'),list(class_rows[0].keys()) if class_rows else ['class_id'],class_rows)
            write_csv(os.path.join(dirs['08_tables'],'transition_detail.csv'),list(transition_rows[0].keys()) if transition_rows else ['transition_code'],transition_rows)
            if patch_rows: write_csv(os.path.join(dirs['08_tables'],'new_built_patches.csv'),list(patch_rows[0].keys()),patch_rows)
            write_csv(os.path.join(dirs['08_tables'],'qa_flags.csv'),['code','severity','stage','message'],qa)
            if review_rows: write_csv(os.path.join(dirs['08_tables'],'review_queue.csv'),list(review_rows[0].keys()),review_rows)
            atomic_json(os.path.join(dirs['00_project'],'analysis_summary.json'),summary)
            # maps/charts
            maps=[]; charts=[]
            if p['write_maps']:
                mw=MapWriter(); specs=[(base['LAND_COVER'],'01_base_land_cover.png',f'Base Harmonized Land Cover {base_pkg.year}',LC_PALETTE,LC),(target['LAND_COVER'],'02_target_land_cover.png',f'Target Harmonized Land Cover {target_pkg.year}',LC_PALETTE,LC),(change['TRANSITION_GROUP'],'03_transition_group.png','Land-Cover Transition Group',TRANS_PALETTE,TRANS_GROUP),(change['NEW_BUILT_EVIDENCE'],'04_new_built_evidence.png','New Built-up Evidence',NEW_BUILT_PALETTE,NEW_BUILT),(change['CHANGE_EVIDENCE'],'05_change_evidence.png','Change Evidence Confidence',{0:'#eeeeee',1:'#d73027',2:'#fee08b',3:'#91cf60',4:'#1a9850'},EVIDENCE)]
                for rp,fn,ttl,pal,lbl in specs:
                    try: maps.append(mw.categorical(rp,os.path.join(dirs['09_maps'],fn),ttl,pal,lbl))
                    except Exception as e: qa.append({'code':'MAP_WARNING','severity':'WARNING','stage':'MAPS','message':str(e)})
                for key,fn,ttl in [('DELTA_NDVI','06_delta_ndvi.png','ΔNDVI'),('DELTA_NDBI','07_delta_ndbi.png','ΔNDBI')]:
                    try: maps.append(mw.continuous(change[key],os.path.join(dirs['09_maps'],fn),ttl,-0.5,0.5))
                    except Exception as e: qa.append({'code':'MAP_WARNING','severity':'WARNING','stage':'MAPS','message':str(e)})
                try:
                    charts.append(bar_svg(os.path.join(dirs['10_charts'],'01_land_cover_change.svg'),'Land-cover class change',class_rows,'class_name','delta_ha'))
                    charts.append(bar_svg(os.path.join(dirs['10_charts'],'02_top_transitions.svg'),'Top transitions',sorted(transition_rows,key=lambda r:-r['area_ha']),'transition_code','area_ha'))
                    charts.append(bar_svg(os.path.join(dirs['10_charts'],'03_new_built_source.svg'),'Analytic new-built source classes',patch_summary['source'],'class','area_ha'))
                    charts.append(bar_svg(os.path.join(dirs['10_charts'],'04_expansion_type.svg'),'Expansion morphology',patch_summary['type'],'expansion_type','area_ha'))
                    charts.append(bar_svg(os.path.join(dirs['10_charts'],'05_growth_direction.svg'),'Growth direction',patch_summary['direction'],'direction','area_ha'))
                except Exception as e: qa.append({'code':'CHART_WARNING','severity':'WARNING','stage':'CHARTS','message':str(e)})
            # workbook
            xlsx_path=os.path.join(dirs['08_tables'],f'PWK_GEE_P03_{project}_{base_pkg.year}_{target_pkg.year}.xlsx') if p['write_xlsx'] else ''
            if p['write_xlsx']:
                try: write_xlsx(xlsx_path,{'00_README':[{'tool':TOOL_NAME,'version':TOOL_VERSION,'author':AUTHOR,'caution':'Spectral classes are planning-support evidence, not legal land use. P03 does not download imagery.'}],'01_RUN_SUMMARY':[summary],'02_PARAMETERS':[substantive],'03_SOURCE_AUDIT':source_rows,'04_COMPARABILITY':[{k:v for k,v in comp.items() if k not in ('common_aoi_wkt','analysis_srs_wkt')}],'05_LAND_COVER':class_rows,'06_TRANSITIONS':transition_rows,'07_NEW_BUILT_PATCHES':patch_rows,'08_EXPANSION_TYPE':patch_summary['type'],'09_DIRECTION':patch_summary['direction'],'10_QA_FLAGS':qa,'11_REVIEW_QUEUE':review_rows})
                except Exception as e: xlsx_path=''; qa.append({'code':'XLSX_WARNING','severity':'WARNING','stage':'XLSX','message':str(e)})
            # HTML
            html_path=os.path.join(dirs['11_report'],f'PWK_GEE_P03_{project}_{base_pkg.year}_{target_pkg.year}.html') if p['write_html'] else ''
            if p['write_html']:
                try: write_html(html_path,summary,class_rows,transition_rows,patch_summary,qa,review_rows,maps,charts,base_pkg,target_pkg,comp,cfg_hash)
                except Exception as e: html_path=''; qa.append({'code':'HTML_WARNING','severity':'WARNING','stage':'HTML','message':str(e)})
            # manifests/checksums
            artifacts=[]
            for base_dir,_,files in os.walk(run_root):
                if os.path.basename(base_dir)=='14_final_package': continue
                for fn in files:
                    fp=os.path.join(base_dir,fn)
                    try: artifacts.append({'path':os.path.relpath(fp,run_root).replace('\\','/'),'size_bytes':os.path.getsize(fp),'sha256':sha256_file(fp)})
                    except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 194); fallback retained")
            if artifacts: write_csv(os.path.join(dirs['12_metadata'],'artifact_manifest.csv'),['path','size_bytes','sha256'],artifacts)
            write_csv(os.path.join(dirs['12_metadata'],'qa_manifest.csv'),['code','severity','stage','message'],qa)
            run_status=RUN_OK if not any(r['severity'] in ('REVIEW','FAIL') for r in qa) and not review_rows else RUN_OK_WITH_REVIEW
            summary['run_status']=run_status; summary['qa_warning_count']=sum(1 for r in qa if r['severity']=='WARNING'); summary['qa_review_count']=sum(1 for r in qa if r['severity']=='REVIEW'); summary['qa_failure_count']=sum(1 for r in qa if r['severity']=='FAIL'); atomic_json(os.path.join(dirs['00_project'],'analysis_summary.json'),summary)
            if summary['qa_failure_count']>0: run_status=RUN_PARTIAL
            complete={'run_id':run_id,'run_status':run_status,'tool':TOOL_NAME,'version':TOOL_VERSION,'base_year':base_pkg.year,'target_year':target_pkg.year,'base_sensor':base_pkg.sensor,'target_sensor':target_pkg.sensor,'config_hash':cfg_hash,'completed_at':utc_now()}; atomic_json(os.path.join(dirs['00_project'],'P03_RUN_COMPLETE.json'),complete)
            if p['write_zip']:
                zip_path=os.path.join(dirs['14_final_package'],f'PWK_GEE_P03_{project}_{base_pkg.year}_{target_pkg.year}_FINAL.zip'); zip_tree(run_root,zip_path,exclude_parts=('14_final_package',))
            feedback.setProgress(95)
            if p['autoload']:
                try:
                    for path,name in [(base['LAND_COVER'],f'P03 Base Land Cover {base_pkg.year}'),(target['LAND_COVER'],f'P03 Target Land Cover {target_pkg.year}'),(change['NEW_BUILT_EVIDENCE'],'P03 New Built-up Evidence'),(change['TRANSITION_GROUP'],'P03 Transition Group')]:
                        lyr=QgsRasterLayer(path,name)
                        if lyr.isValid(): QgsProject.instance().addMapLayer(lyr)
                    v=QgsVectorLayer(f'{gpkg_path}|layername=analytic_new_built_patches','P03 Analytic New Built-up','ogr')
                    if v.isValid(): QgsProject.instance().addMapLayer(v)
                except Exception as e: feedback.pushWarning('Auto-load warning: '+str(e))
            feedback.setProgress(100); feedback.pushInfo(f'P03 complete: {run_status}. Output: {run_root}')
            return {self.OUT_FOLDER:run_root,self.OUT_HTML:html_path,self.OUT_GPKG:gpkg_path,self.OUT_XLSX:xlsx_path,self.OUT_ZIP:zip_path}
        except InterruptedError:
            run_status=RUN_CANCELLED
            if run_root: atomic_json(os.path.join(run_root,'00_project','P03_RUN_CANCELLED.json'),{'status':run_status,'utc':utc_now()})
            raise QgsProcessingException('P03 processing cancelled. Completed valid upstream/derived files were preserved for audit.')
        except Exception as e:
            tb=traceback.format_exc()
            try: feedback.reportError('P03 fatal error: '+str(e), fatalError=False)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 221); fallback retained")
            try: feedback.pushInfo(tb)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 223); fallback retained")
            if run_root:
                try: atomic_text(os.path.join(run_root,'13_logs','fatal_error.txt'),str(e)+'\n\n'+tb)
                except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 226); fallback retained")
            if isinstance(e,QgsProcessingException): raise
            raise QgsProcessingException(str(e))
