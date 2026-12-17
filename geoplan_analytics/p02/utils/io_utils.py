# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import csv, json, os, tempfile
from datetime import datetime, timezone

def utc_now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')

def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path

def atomic_json(path, obj):
    ensure_dir(os.path.dirname(path))
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=str)
        f.flush()
        try: os.fsync(f.fileno())
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 19); fallback retained")
    os.replace(tmp, path)

def atomic_csv(path, fields, rows):
    ensure_dir(os.path.dirname(path))
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, '') for k in fields})
        f.flush()
        try: os.fsync(f.fileno())
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 32); fallback retained")
    os.replace(tmp, path)

def read_json(path):
    with open(path, 'r', encoding='utf-8-sig') as f:
        return json.load(f)

def read_csv_rows(path):
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))

def as_float(value, default=None):
    try:
        if value in ('', None): return default
        return float(value)
    except Exception:
        return default

def as_int(value, default=None):
    try:
        if value in ('', None): return default
        return int(float(value))
    except Exception:
        return default

def split_codes(value):
    if not value: return ()
    return tuple(x.strip() for x in str(value).replace(',', ';').split(';') if x.strip())
