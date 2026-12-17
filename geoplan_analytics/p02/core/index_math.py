# -*- coding: utf-8 -*-
import numpy as np
from .constants import INDEX_DENOMINATOR_EPSILON, NODATA_FLOAT, COMMON_BANDS

BAND_POS = {name: i for i, name in enumerate(COMMON_BANDS)}


def source_valid_mask(arr, nodata):
    a = np.asarray(arr)
    m = np.isfinite(a)
    if nodata is not None:
        m &= a != nodata
    return m


def common_validity_mask(bands, nodata_values, obs):
    mask = np.asarray(obs) > 0
    mask &= np.isfinite(obs)
    for name in COMMON_BANDS:
        mask &= source_valid_mask(bands[name], nodata_values.get(name))
    return mask


def index_specific_mask(index_name, bands, nodata_values, obs):
    req = {
        'NDVI': ('red','nir'), 'SAVI': ('red','nir'),
        'NDBI': ('swir1','nir'), 'MNDWI': ('green','swir1')
    }[index_name]
    mask = (np.asarray(obs) > 0) & np.isfinite(obs)
    for name in req:
        mask &= source_valid_mask(bands[name], nodata_values.get(name))
    return mask


def _ratio(num, den, valid_mask, epsilon=INDEX_DENOMINATOR_EPSILON, nodata=NODATA_FLOAT):
    num = np.asarray(num, dtype=np.float64)
    den = np.asarray(den, dtype=np.float64)
    out = np.full(num.shape, float(nodata), dtype=np.float32)
    den_ok = np.isfinite(den) & (np.abs(den) > float(epsilon))
    m = np.asarray(valid_mask, dtype=bool) & den_ok & np.isfinite(num)
    if np.any(m):
        vals = num[m] / den[m]
        finite = np.isfinite(vals)
        idx = np.flatnonzero(m)
        out_flat = out.ravel()
        out_flat[idx[finite]] = vals[finite].astype(np.float32)
        out = out_flat.reshape(out.shape)
    denominator_invalid = np.asarray(valid_mask, dtype=bool) & ~den_ok
    return out, denominator_invalid


def calculate_index(index_name, bands, valid_mask, savi_l=0.5, epsilon=INDEX_DENOMINATOR_EPSILON, nodata=NODATA_FLOAT):
    green = np.asarray(bands['green'], dtype=np.float64)
    red = np.asarray(bands['red'], dtype=np.float64)
    nir = np.asarray(bands['nir'], dtype=np.float64)
    swir1 = np.asarray(bands['swir1'], dtype=np.float64)
    if index_name == 'NDVI':
        return _ratio(nir-red, nir+red, valid_mask, epsilon, nodata)
    if index_name == 'NDBI':
        return _ratio(swir1-nir, swir1+nir, valid_mask, epsilon, nodata)
    if index_name == 'MNDWI':
        return _ratio(green-swir1, green+swir1, valid_mask, epsilon, nodata)
    if index_name == 'SAVI':
        soil_factor = float(savi_l)
        out, bad = _ratio((1.0+soil_factor)*(nir-red), nir+red+soil_factor, valid_mask, epsilon, nodata)
        return out, bad
    raise ValueError('Unknown index: %s' % index_name)
