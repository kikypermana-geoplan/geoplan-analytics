# GeoPlan Analytics 1.1.1 — Experimental Release

Baseline 1.1.0 QGIS security report (87 Bandit, 64 Flake8, 125 Qt6). All reported Bandit code patterns addressed; targeted Flake8 edits. 125 Qt6 findings deferred; QGIS 4 not claimed. No skip directives or scanner configurations added. Original MD5/SHA1 values retained exclusively as legacy non-security fingerprints. Exception fallbacks logged, not a comprehensive redesign of error recovery. New P02 package dependency defusedxml.

- PASS 57 Python files parse and compile
- PASS No remaining single-statement pass/continue exception handlers
- PASS 78 logged fallback handlers
- PASS All four legacy hash calls explicitly non-security
- PASS No flagged XML stdlib imports or old status constant
- PASS No wildcard imports in targeted P02 files
- PASS No assigned lambdas in flagged files
- PASS Legacy checksum unchanged: p01/pwk_gee_annual_grid_acquisition.py
- PASS Legacy checksum unchanged: p02/utils/hash_utils.py
- PASS Legacy checksum unchanged: p02/algorithms/p02b_gee_package_urban_analytics.py
- PASS Legacy SHA1 scene identifier unchanged
- PASS VRT relative path rewrite
- PASS VRT rejects DTD/entity input and stops processing
- PASS Equivalent XML escaping p02/algorithms/p02b_gee_package_urban_analytics.py
- PASS Equivalent XML escaping p03/core/xlsx_safe.py
- PASS P02 index equivalence NDVI
- PASS P02 index equivalence NDBI
- PASS P02 index equivalence MNDWI
- PASS P02 index equivalence SAVI
- PASS QGIS ZIP CRC and original 64-file inventory
- PASS Metadata version and experimental status
- PASS License bytes unchanged

NOT TESTED: actual Bandit, Flake8, detect-secrets, QGIS native runtime and Earth Engine; official QGIS rescan pending. No Secrets Detection report supplied.

Changed plugin files: 35

QGIS ZIP SHA256: `b8a5c91f7bdd525b17c68b93234b5aedf833621748d1dfc1944a3571e8e2f427`

- geoplan_analytics/CHANGELOG.md
- geoplan_analytics/CITATION.cff
- geoplan_analytics/README.md
- geoplan_analytics/THIRD_PARTY_NOTICES.md
- geoplan_analytics/metadata.txt
- geoplan_analytics/p01/pwk_gee_annual_grid_acquisition.py
- geoplan_analytics/p02/algorithms/p02_regional_urban_analytics.py
- geoplan_analytics/p02/algorithms/p02_unified_regional_urban_analytics.py
- geoplan_analytics/p02/algorithms/p02b_gee_package_urban_analytics.py
- geoplan_analytics/p02/core/constants.py
- geoplan_analytics/p02/core/geopackage.py
- geoplan_analytics/p02/core/gradient.py
- geoplan_analytics/p02/core/index_math.py
- geoplan_analytics/p02/core/local_source.py
- geoplan_analytics/p02/core/manifest.py
- geoplan_analytics/p02/core/mosaic.py
- geoplan_analytics/p02/core/raster_index.py
- geoplan_analytics/p02/core/statistics.py
- geoplan_analytics/p02/core/status.py
- geoplan_analytics/p02/core/validation.py
- geoplan_analytics/p02/core/zones.py
- geoplan_analytics/p02/utils/hash_utils.py
- geoplan_analytics/p02/utils/io_utils.py
- geoplan_analytics/p02/utils/qgis_utils.py
- geoplan_analytics/p03/algorithms/p03_land_change_urban_expansion.py
- geoplan_analytics/p03/core/change.py
- geoplan_analytics/p03/core/harmonize.py
- geoplan_analytics/p03/core/patches.py
- geoplan_analytics/p03/core/reporting.py
- geoplan_analytics/p03/core/source.py
- geoplan_analytics/p03/core/spectral.py
- geoplan_analytics/p03/core/xlsx_safe.py
- geoplan_analytics/p03/utils/io_utils.py
- geoplan_analytics/p04/p04_commodity_evidence.py
- geoplan_analytics/p04/quick_dialog.py

## Release naming revision
Public release wording standardized to Experimental Release. No Python source changed in this revision. Prior test results above were recorded before this documentation-only revision.
