# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import json, os, shutil, zipfile
from dataclasses import dataclass
from pathlib import Path
from collections import defaultdict
from ..utils.hash_utils import sha256_file
from ..utils.io_utils import read_csv, atomic_json, ensure_dir
from .constants import COMMON_BANDS


def read_json(path, default=None):
    try:
        with open(path,'r',encoding='utf-8') as f: return json.load(f)
    except Exception:
        return {} if default is None else default


def _find_root(candidate):
    p=Path(candidate)
    if (p/'project'/'run_configuration.json').exists(): return p
    matches=list(p.glob('*/project/run_configuration.json'))
    if len(matches)==1: return matches[0].parent.parent
    matches=list(p.glob('**/project/run_configuration.json'))
    roots={m.parent.parent.resolve() for m in matches}
    if len(roots)==1: return next(iter(roots))
    raise RuntimeError(f'INVALID_P01_PROJECT: cannot identify project/run_configuration.json under {candidate}')


def prepare_source(zip_path, folder_path, cache_parent, label, feedback=None):
    if zip_path:
        zp=os.path.abspath(zip_path)
        if not os.path.isfile(zp): raise RuntimeError(f'{label}_ZIP_MISSING: {zp}')
        digest=sha256_file(zp)
        cache=Path(ensure_dir(os.path.join(cache_parent,f'{label.lower()}_{Path(zp).stem}_{digest[:12]}')))
        marker=cache/'.extract_complete.json'
        if marker.exists():
            m=read_json(marker,{})
            if m.get('sha256')==digest:
                return _find_root(cache), digest, 'ZIP'
        if cache.exists(): shutil.rmtree(cache,ignore_errors=True)
        cache.mkdir(parents=True,exist_ok=True)
        allowed=('project/','metadata/','rasters/','mosaic/','vector/','logs/','reports/')
        with zipfile.ZipFile(zp,'r') as z:
            infos=z.infolist()
            top=''
            for info in infos:
                norm=info.filename.replace('\\','/')
                parts=[x for x in norm.split('/') if x]
                if len(parts)>1:
                    top=parts[0]; break
            for i,info in enumerate(infos):
                if feedback is not None and feedback.isCanceled(): raise InterruptedError('Cancelled')
                norm=info.filename.replace('\\','/')
                parts=[x for x in norm.split('/') if x]
                rel='/'.join(parts[1:]) if top and parts and parts[0]==top else '/'.join(parts)
                if not rel or rel.startswith('temp/') or '/temp/' in rel: continue
                if not any(rel.startswith(a) for a in allowed): continue
                target=(cache/norm).resolve()
                if not str(target).startswith(str(cache.resolve())): raise RuntimeError('UNSAFE_ZIP_PATH')
                if info.is_dir(): target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with z.open(info,'r') as src, open(target,'wb') as dst: shutil.copyfileobj(src,dst,1024*1024)
        atomic_json(str(marker),{'source':zp,'sha256':digest})
        return _find_root(cache), digest, 'ZIP'
    if folder_path:
        fp=os.path.abspath(folder_path)
        if not os.path.isdir(fp): raise RuntimeError(f'{label}_FOLDER_MISSING: {fp}')
        root=_find_root(fp)
        cfg=root/'project'/'run_configuration.json'
        digest=sha256_file(str(cfg)) if cfg.exists() else ''
        return root,digest,'FOLDER'
    raise RuntimeError(f'{label}_SOURCE_REQUIRED: provide ZIP or folder')


@dataclass
class P01Package:
    root: Path
    source_hash: str
    source_kind: str
    year: int
    project: str
    sensor: str
    crs: str
    scale: float
    method: str
    temporal_mode: str
    band_schema: tuple
    run_id: str
    config_hash: str
    spectral_files: list
    obs_files: list
    grid_rows: list
    scene_rows: list
    grid_scene_rows: list
    months: tuple
    aoi_gpkg: str
    config: dict
    run_manifest: list


def audit_p01(root, source_hash, source_kind, year_override=0):
    root=Path(root)
    required=['project/run_configuration.json','metadata/run_manifest.csv','metadata/grid_metadata.csv','vector/acquisition_grid.gpkg']
    missing=[r for r in required if not (root/r).exists()]
    if missing: raise RuntimeError('INVALID_P01_PROJECT: missing '+', '.join(missing))
    cfg=read_json(root/'project/run_configuration.json',{})
    manifest=read_csv(root/'metadata/run_manifest.csv')
    grid_rows=read_csv(root/'metadata/grid_metadata.csv')
    scene_rows=read_csv(root/'metadata/scene_catalog.csv')
    grid_scene=read_csv(root/'metadata/grid_scene_manifest.csv')
    years=cfg.get('years') or sorted({int(r.get('year')) for r in manifest if str(r.get('year','')).isdigit()})
    years=sorted(set(int(y) for y in years))
    if year_override:
        year=int(year_override)
        if year not in years: raise RuntimeError(f'YEAR_NOT_IN_P01: {year}; available={years}')
    elif len(years)==1: year=years[0]
    else: raise RuntimeError(f'P01_HAS_MULTIPLE_YEARS: specify year override; available={years}')
    selected=[r for r in manifest if int(float(r.get('year') or 0))==year]
    if not selected: raise RuntimeError(f'P01_RUN_MANIFEST_YEAR_EMPTY: {year}')
    spectral=[]; obs=[]
    def recover(raw):
        if not raw: return ''
        if os.path.exists(raw): return os.path.abspath(raw)
        norm=str(raw).replace('\\','/')
        for anchor in ('/rasters/','/metadata/','/vector/','/mosaic/'):
            pos=norm.lower().find(anchor)
            if pos>=0:
                rel=norm[pos+1:]
                p=root.joinpath(*rel.split('/'))
                if p.exists(): return str(p.resolve())
        return ''
    for r in sorted(selected,key=lambda x:str(x.get('grid_id',''))):
        sp=recover(r.get('spectral_path','')); op=recover(r.get('obscount_path',''))
        if not sp or not os.path.exists(sp): raise RuntimeError(f'SOURCE_RASTER_MISSING: {r.get("grid_id")} {year}')
        if not op or not os.path.exists(op): raise RuntimeError(f'SOURCE_OBSCOUNT_MISSING: {r.get("grid_id")} {year}')
        spectral.append(sp); obs.append(op)
    months=set()
    for r in grid_rows:
        if int(float(r.get('year') or 0))!=year: continue
        mj=r.get('monthly_json') or ''
        if mj:
            try:
                d=json.loads(mj)
                for k,v in d.items():
                    if float(v or 0)>0: months.add(int(k))
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 147); fallback retained")
    if not months:
        for r in scene_rows:
            y=str(r.get('year') or '')
            if y and int(float(y))!=year: continue
            date=str(r.get('date') or r.get('system_time_start') or r.get('acquisition_date') or '')
            if len(date)>=7 and date[:4].isdigit() and date[5:7].isdigit() and int(date[:4])==year: months.add(int(date[5:7]))
    sensor=str(cfg.get('sensor') or selected[0].get('sensor') or '').upper()
    crs=str(cfg.get('crs') or cfg.get('output_crs') or selected[0].get('crs') or '')
    scale=float(cfg.get('scale') or selected[0].get('scale') or 0)
    method=str(cfg.get('method') or selected[0].get('method') or 'MEDIAN').upper()
    band_schema=tuple(str(x).lower() for x in (cfg.get('band_schema') or COMMON_BANDS))
    if band_schema!=COMMON_BANDS: raise RuntimeError(f'BAND_SCHEMA_MISMATCH: expected={COMMON_BANDS}, got={band_schema}')
    return P01Package(root,source_hash,source_kind,year,str(cfg.get('project') or cfg.get('project_name') or selected[0].get('project') or 'PWK_GEE_PROJECT'),sensor,crs,scale,method,str(cfg.get('temporal_mode') or 'FULL_CALENDAR_YEAR'),band_schema,str(cfg.get('run_id') or selected[0].get('run_id') or ''),str(cfg.get('config_hash') or selected[0].get('config_hash') or ''),spectral,obs,grid_rows,scene_rows,grid_scene,tuple(sorted(months)),str((root/'vector'/'acquisition_grid.gpkg').resolve()),cfg,selected)


def package_aoi(pkg):
    from osgeo import ogr
    ds=ogr.Open(pkg.aoi_gpkg,0)
    if ds is None: raise RuntimeError('AOI_GPKG_OPEN_FAILED')
    ly=ds.GetLayerByName('aoi_reference')
    if ly is None: raise RuntimeError('AOI_REFERENCE_LAYER_MISSING')
    srs=ly.GetSpatialRef().Clone() if ly.GetSpatialRef() else None
    geom=None
    for f in ly:
        g=f.GetGeometryRef()
        if g is None: continue
        gc=g.Clone(); geom=gc if geom is None else geom.Union(gc)
    ds=None
    if geom is None or geom.IsEmpty(): raise RuntimeError('AOI_REFERENCE_EMPTY')
    return geom,srs


def comparability(base,target,allow_cross_sensor=False,allow_method_mismatch=False,min_aoi_overlap=0.95):
    from osgeo import osr
    bg,bs=package_aoi(base); tg,ts=package_aoi(target)
    if bs is None or ts is None: raise RuntimeError('AOI_CRS_MISSING')
    # Common analysis CRS uses base P01 projected CRS. Transform target AOI into base CRS.
    if not bs.IsSame(ts):
        ct=osr.CoordinateTransformation(ts,bs); tg.Transform(ct)
    inter=bg.Intersection(tg)
    if inter is None or inter.IsEmpty(): raise RuntimeError('AOI_NO_OVERLAP')
    denom=min(bg.GetArea(),tg.GetArea()); overlap=inter.GetArea()/denom if denom else 0.0
    if overlap<min_aoi_overlap: raise RuntimeError(f'AOI_NOT_COMPARABLE: overlap={overlap:.4f}')
    cross=(base.sensor!=target.sensor)
    if cross and not allow_cross_sensor: raise RuntimeError(f'CROSS_SENSOR_NOT_ALLOWED: {base.sensor} vs {target.sensor}')
    method_mismatch=(base.method!=target.method)
    if method_mismatch and not allow_method_mismatch: raise RuntimeError(f'COMPOSITE_METHOD_MISMATCH: {base.method} vs {target.method}')
    month_union=set(base.months)|set(target.months); month_inter=set(base.months)&set(target.months)
    month_match=(len(month_inter)/len(month_union)) if month_union else 0.0
    if month_union and month_match<0.75: raise RuntimeError(f'TEMPORAL_MONTHS_NOT_COMPARABLE: {base.months} vs {target.months}')
    common_res=max(float(base.scale),float(target.scale))
    grade='A_IDEAL'
    cap=4
    warnings=[]
    if cross:
        grade='C_REVIEW'; cap=2; warnings.append('CROSS_SENSOR')
    elif overlap<0.995 or base.scale!=target.scale or base.crs!=target.crs or method_mismatch:
        grade='B_HARMONIZED'; cap=3
    if month_union and month_match<0.90:
        grade='C_REVIEW'; cap=min(cap,2); warnings.append('TEMPORAL_MONTH_MISMATCH')
    elif month_union and month_match<1.0:
        warnings.append('TEMPORAL_MONTH_MINOR_DIFFERENCE')
        if grade=='A_IDEAL': grade='B_ACCEPTABLE'  # Ideal requires identical represented months; minor mismatch does not cap pixel evidence.
    return {
        'aoi_overlap_ratio':overlap,'cross_sensor':cross,'method_mismatch':method_mismatch,
        'base_months':list(base.months),'target_months':list(target.months),'month_match_ratio':month_match,
        'common_resolution_m':common_res,'grade':grade,'evidence_cap':cap,'warnings':warnings,
        'common_aoi_wkt':inter.ExportToWkt(),'analysis_srs_wkt':bs.ExportToWkt(),
        'crs_harmonized':not bs.IsSame(ts),'resolution_harmonized':base.scale!=target.scale,
    }
