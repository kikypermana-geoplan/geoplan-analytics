# -*- coding: utf-8 -*-
import os, platform, re, sys
from dataclasses import asdict
from .constants import INDEX_VALIDITY_MODES, ZONE_PIXEL_RULES
from .errors import ConfigurationError
from ..utils.hash_utils import canonical_hash


def parse_years(raw, available_years=()):
    raw = (raw or '').strip()
    if not raw:
        years = sorted(set(int(y) for y in available_years))
        if not years:
            raise ConfigurationError('No available P01 years were found.')
        return tuple(years)
    years = []
    for tok in [x.strip() for x in re.split(r'[;,\n]+', raw) if x.strip()]:
        parts = [tok] if re.search(r'\d\s*(?:-|:|\.\.)\s*\d', tok) else [x for x in re.split(r'\s+', tok) if x]
        for part in parts:
            m = re.fullmatch(r'(\d{4})\s*(?:-|:|\.\.)\s*(\d{4})', part)
            if m:
                a, b = map(int, m.groups())
                if a > b: a, b = b, a
                if b - a > 80:
                    raise ConfigurationError('Year range too large: %s' % part)
                years.extend(range(a, b + 1))
            elif re.fullmatch(r'\d{4}', part):
                years.append(int(part))
            else:
                raise ConfigurationError('Invalid year token: %s' % part)
    years = tuple(sorted(set(years)))
    if available_years:
        missing = [y for y in years if y not in set(int(v) for v in available_years)]
        if missing:
            raise ConfigurationError('Selected year(s) not present in P01 run: %s' % ', '.join(map(str, missing)))
    return years


def parse_gradient_distances(raw):
    values = []
    for tok in [x.strip() for x in re.split(r'[;,\s]+', raw or '') if x.strip()]:
        try:
            v = float(tok)
        except Exception:
            raise ConfigurationError('Invalid gradient distance: %s' % tok)
        if not (v > 0):
            raise ConfigurationError('Gradient distances must be positive.')
        values.append(v)
    if not values:
        values = [2000.0, 5000.0, 10000.0, 15000.0]
    return tuple(sorted(set(values)))


def validate_basic(selected_indices, savi_l, validity_mode, zone_pixel_rule, output_folder):
    if not selected_indices:
        raise ConfigurationError('At least one spectral index must be selected.')
    if not (0.0 <= float(savi_l) <= 1.0):
        raise ConfigurationError('SAVI_L must be between 0 and 1.')
    if validity_mode not in INDEX_VALIDITY_MODES:
        raise ConfigurationError('Unsupported INDEX_VALIDITY_MODE: %s' % validity_mode)
    if zone_pixel_rule not in ZONE_PIXEL_RULES:
        raise ConfigurationError('Unsupported ZONE_PIXEL_RULE: %s' % zone_pixel_rule)
    if not output_folder:
        raise ConfigurationError('OUTPUT_FOLDER is required.')
    parent = os.path.abspath(output_folder)
    os.makedirs(parent, exist_ok=True)
    if not os.access(parent, os.W_OK):
        raise ConfigurationError('OUTPUT_FOLDER is not writable: %s' % parent)


def substantive_config_dict(config):
    d = asdict(config)
    for key in ('output_folder', 'auto_load_mosaics', 'build_overviews', 'resume_existing', 'overwrite_existing', 'write_previews', 'build_dashboard', 'build_index_mosaics', 'write_geotiff_mosaics', 'generate_grid_statistics'):
        d.pop(key, None)
    return d


def config_hash(config):
    return canonical_hash(substantive_config_dict(config))


def environment_metadata():
    meta = {
        'python_version': sys.version.split()[0],
        'platform': platform.platform(),
    }
    try:
        import numpy as np
        meta['numpy_version'] = np.__version__
    except Exception: meta['numpy_version'] = ''
    try:
        from osgeo import gdal
        meta['gdal_version'] = gdal.VersionInfo('--version')
    except Exception: meta['gdal_version'] = ''
    try:
        from qgis.core import Qgis
        meta['qgis_version'] = Qgis.QGIS_VERSION
    except Exception: meta['qgis_version'] = ''
    return meta
