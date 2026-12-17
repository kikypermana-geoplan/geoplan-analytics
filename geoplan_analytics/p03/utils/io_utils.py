# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import csv, json, os, shutil, time, zipfile, uuid, gc
from datetime import datetime, timezone

def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')

def ensure_dir(path):
    os.makedirs(path,exist_ok=True); return path

def atomic_json(path,obj):
    ensure_dir(os.path.dirname(path)); tmp=path+'.tmp'
    with open(tmp,'w',encoding='utf-8') as f: json.dump(obj,f,indent=2,ensure_ascii=False,default=str)
    atomic_replace_retry(tmp,path)

def atomic_text(path,text):
    ensure_dir(os.path.dirname(path)); tmp=path+'.tmp'
    with open(tmp,'w',encoding='utf-8',newline='') as f: f.write(text)
    atomic_replace_retry(tmp,path)



def fs_path(value, label='path'):
    """Normalize filesystem paths and fail with a diagnostic type message."""
    try:
        return os.fspath(value)
    except TypeError as exc:
        raise TypeError(f'{label} must be str/bytes/os.PathLike, got {type(value).__name__}: {value!r}') from exc

def unique_partial_path(final_path, tag="partial"):
    """Return a process-unique temporary path beside final_path.

    Unique names prevent a stale/locked temporary raster from an earlier failed
    QGIS run from blocking a new run on Windows.
    """
    base=os.path.abspath(fs_path(final_path,'final_path'))
    stem,ext=os.path.splitext(base)
    return f"{stem}.{os.getpid()}.{uuid.uuid4().hex}.{tag}{ext or '.tmp'}"

def close_gdal_dataset(ds):
    """Flush a GDAL dataset without calling Dataset.Close().

    QGIS 3.40.15 ships GDAL 3.12.x where the Python Close() binding changed.
    In the QGIS Windows runtime an explicit Close() can raise a binding-level
    TypeError even though the dataset itself is valid.  File release is instead
    achieved by flushing caches, dropping all Band references at call sites,
    assigning Dataset references to None, and running garbage collection before
    atomic rename.
    """
    if ds is None:
        return None
    try:
        ds.FlushCache()
    except Exception:
        _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 54); fallback retained")
    return None

def atomic_replace_retry(src,dst,retries=12):
    src=fs_path(src,'atomic source'); dst=fs_path(dst,'atomic destination')
    ensure_dir(os.path.dirname(dst)); last=None
    for i in range(retries):
        try:
            if os.path.exists(dst): os.remove(dst)
            os.replace(src,dst); return dst
        except Exception as exc:
            last=exc
            gc.collect()
            time.sleep(min(2.0,0.15*(i+1)))
    raise RuntimeError(f'Cannot finalize {dst}: {last}')

def write_csv(path,fields,rows):
    ensure_dir(os.path.dirname(path)); tmp=path+'.tmp'
    with open(tmp,'w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore'); w.writeheader()
        for row in rows: w.writerow({k:row.get(k,'') for k in fields})
    atomic_replace_retry(tmp,path)

def read_csv(path):
    if not os.path.exists(path): return []
    with open(path,'r',encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))

def zip_tree(source_root,zip_path,exclude_parts=('17_temp',)):
    ensure_dir(os.path.dirname(zip_path)); tmp=zip_path+'.partial.zip'
    if os.path.exists(tmp): os.remove(tmp)
    with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED,allowZip64=True) as zf:
        for base,dirs,files in os.walk(source_root):
            dirs[:] = [d for d in dirs if d not in exclude_parts]
            for name in files:
                full=os.path.join(base,name)
                if os.path.abspath(full)==os.path.abspath(zip_path) or os.path.abspath(full)==os.path.abspath(tmp): continue
                rel=os.path.relpath(full,source_root).replace('\\','/')
                zf.write(full,rel)
    atomic_replace_retry(tmp,zip_path); return zip_path

def copy_if_exists(src,dst):
    if not src or not os.path.exists(src): return ''
    ensure_dir(os.path.dirname(dst)); shutil.copy2(src,dst); return dst
