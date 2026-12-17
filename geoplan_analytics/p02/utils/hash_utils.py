# -*- coding: utf-8 -*-
import hashlib, json, os, re

def safe_name(value):
    return re.sub(r'[^A-Za-z0-9_-]+', '_', str(value or '').strip()).strip('_') or 'PROJECT'

def canonical_hash(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()

def md5_file(path, chunk_size=1024*1024):
    h = hashlib.md5(usedforsecurity=False)
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(chunk_size), b''):
            h.update(chunk)
    return h.hexdigest()

def normalized_text(value):
    return ' '.join(str(value or '').strip().split())
