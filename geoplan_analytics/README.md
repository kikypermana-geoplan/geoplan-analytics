# GeoPlan Analytics

**Version:** 1.1.1 (experimental)  
**Target host:** QGIS 3.40–3.99; QGIS 4 is not claimed.  
**Author:** Kiky Permana Setiawan, Universitas Muhammadiyah Banjarmasin  
**Contact:** kikypermana@umbjm.ac.id  
**License:** GNU GPL-2.0-or-later (see LICENSE and THIRD_PARTY_NOTICES.md).

GeoPlan Analytics is a unified QGIS Processing provider for reproducible spatial-data acquisition, regional and urban analytics, land-change assessment, and experimental agricultural commodity evidence screening. The package is a candidate for an experimental public release; desktop runtime and live Earth Engine acceptance testing are required before publication.

## Modules

| Module | Inputs and purpose | Principal outputs |
|---|---|---|
| P01 — Annual Grid Spatial Data Acquisition | AOI, year(s), Landsat or Sentinel-2, Earth Engine project and projected CRS | Annual imagery, observation counts, QA/QC, manifests, mosaics and provenance |
| P02 — Regional–Urban Spatial Analytics | Compatible legacy P01 package or supported local GeoTIFF | Spectral indices, multi-scale grids, zonal statistics, gradients, typology, maps and reports |
| P03 — Land Change & Urban Expansion | Compatible BASE and TARGET P01 packages | Spectral changes, transitions, new built-up evidence, patch morphology, maps and reports |
| P04 — Agricultural Commodity Evidence Screening & Proxy Validation | AOI, analysis year, Earth Engine project, projected CRS; optional independent samples and official statistics | Proxy evidence raster, class-area summary, confidence and conflict flags, optional validation and zonal consistency reports |

P01 is currently an annual acquisition engine. The project-contract helper specifies agricultural profiles and manifest v1.1, but the new acquisition profiles and full downstream integration are not implemented. P04 currently queries Earth Engine directly; it does not yet consume a P01 temporal package. P02/P03 do not download imagery.

## Requirements

- QGIS 3.40 or a compatible QGIS 3.x version; NumPy and GDAL/OGR in QGIS Python (normally bundled with QGIS).
- P01 and P04: internet access, a Google Earth Engine account, an eligible Google Cloud project with Earth Engine enabled, `earthengine-api` and `requests` in the Python environment used by QGIS. P01 and P04 use requests for streamed signed-URL downloads; corporate proxies may require additional configuration.
- If Python dependencies are absent, use the Python environment of the actual QGIS installation. On OSGeo4W Windows, open its shell and use `python -m pip install earthengine-api requests defusedxml` only after checking that Python refers to the QGIS environment. Do not install into an unrelated Python or overwrite bundled GDAL/NumPy.

Authenticate with your own Google account, for example in the QGIS Python Console:

```python
import ee
ee.Authenticate()
ee.Initialize(project="YOUR_GOOGLE_CLOUD_PROJECT_ID")
```

## Install and run

1. Open QGIS > Plugins > Manage and Install Plugins > Install from ZIP.
2. Select `GeoPlan_Analytics_v1.1.1.zip` and enable GeoPlan Analytics.
3. Open the Processing Toolbox and locate the GeoPlan Analytics provider. Four public algorithms should appear.
4. Load a valid polygon AOI; select a suitable projected CRS with metre units. Configure P01 for a small AOI and a complete year. Preserve the resulting package unchanged.
5. Run P02 on the package. For P03, produce a comparable second annual package, then select BASE and TARGET independently.
6. For P04, select the full Processing algorithm or open Plugins > GeoPlan Analytics > P04 — Quick Commodity Analysis. See P04_QUICK_GUIDE.md.

For the official repository installation, enable the option to show experimental plugins in the QGIS Plugin Manager. The numeric version does not indicate scientific or production validation.

## Scientific interpretation

Spectral indices, typologies, land-change flags and commodity proxies are analytical evidence, not statutory land-use classes, building inventories, permit records, zoning compliance findings or verified crop inventories. P04 draws on WorldCereal 2021, Forest Data Partnership palm/rubber proxies, Dynamic World, Sentinel-2 and Sentinel-1. Reference samples are optional and support independent validation, not training a local classifier. Comparisons against official statistics evaluate aggregate consistency, not pixel-level accuracy. Proxy years may differ from the analysis year. Validate consequential decisions against authoritative data, field evidence and relevant plans. See THIRD_PARTY_NOTICES.md for source attribution and terms.

## Reproducibility and support

Preserve source packages, parameters, observation counts, QA and run manifests. Keep BASE/TARGET packages separate and prefer comparable sensors, periods and composite methods. Internal engine versions and algorithm IDs remain unchanged to preserve provenance and existing workflows.

The planned public source and issue tracker are `https://github.com/kikypermana-geoplan/geoplan-analytics` and `https://github.com/kikypermana-geoplan/geoplan-analytics/issues`. These links must be activated and verified before public upload. Do not share credentials or sensitive project data in bug reports.

## Copyright and citation

Copyright (C) 2026 Kiky Permana Setiawan. The plugin code is offered under GNU GPL version 2 or, at your option, any later version, subject to the maintainer's confirmation of redistribution rights. See CITATION.cff for software citation and LICENSE for the license text.

### XML parsing dependency
P02 package mode requires `defusedxml` in the QGIS Python environment for safe VRT XML parsing. Install with `python -m pip install defusedxml` in the actual QGIS Python environment if missing. No automatic dependency installation is performed. Legacy MD5/SHA-1 identifiers are non-security fingerprints only; do not use them for authentication or security integrity checks.
