# -*- coding: utf-8 -*-
import hashlib, json, os, re

def safe_name(value):
    return re.sub(r'[^A-Za-z0-9_-]+','_',str(value or '').strip()).strip('_') or 'AREA'

def sha256_file(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()

def canonical_hash(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=False,default=str).encode('utf-8')).hexdigest()

def hash_text(text):
    return hashlib.sha256(str(text).encode('utf-8')).hexdigest()
