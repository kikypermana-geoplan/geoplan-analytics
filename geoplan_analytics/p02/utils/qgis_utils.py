# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import hashlib

def feature_source_fingerprint(source, id_field=None, name_field=None):
    if source is None: return ''
    tokens=[]
    crs=source.sourceCrs().authid() if source.sourceCrs().isValid() else source.sourceCrs().toWkt()
    for f in source.getFeatures():
        g=f.geometry()
        if g is None or g.isEmpty(): continue
        try:
            gg=g.makeValid() if not g.isGeosValid() else g
        except Exception: gg=g
        try: gg.normalize()
        except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 15); fallback retained")
        zid='' if not id_field else str(f[id_field])
        zn='' if not name_field else str(f[name_field])
        tokens.append((zid,zn,bytes(gg.asWkb()).hex()))
    tokens.sort()
    h=hashlib.sha256(); h.update(str(crs).encode('utf-8'))
    for t in tokens: h.update(('|'.join(t)).encode('utf-8'))
    return h.hexdigest()
