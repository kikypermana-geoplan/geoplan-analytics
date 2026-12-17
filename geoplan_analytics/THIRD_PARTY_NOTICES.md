# Third-Party and External-Service Notices

GeoPlan Analytics is distributed under GNU GPL-2.0-or-later for the code in this plugin package, subject to confirmation that all included source contributions may be redistributed under that arrangement.

The plugin interoperates with software and services that are **not bundled as proprietary binaries in this package** and retain their own licenses/terms:

- **QGIS / PyQGIS** — host GIS application and API.
- **GDAL/OGR** — raster/vector I/O and processing used through the QGIS Python environment.
- **defusedxml** — external Python dependency for hardened XML parsing in P02 package mode; not bundled.
- **NumPy** — numerical array processing.
- **requests** — currently used by P01 for HTTP streaming of Google Earth Engine signed download URLs.
- **Google Earth Engine / earthengine-api** — external cloud service and Python client required by P01 and P04. Users are responsible for their own Earth Engine/Google Cloud access and applicable terms.
- **Landsat, Sentinel-2 and Sentinel-1 source data** — accessed through Earth Engine; dataset-specific provenance and terms remain applicable.

No OAuth token, service-account private key, API key, password, or Earth Engine credential should be bundled in the plugin ZIP or committed to the public source repository.

Before stable public release, the maintainer should complete a final provenance review for any copied/adapted code snippets, icons, sample data, or other resources added after this RC.

## P04 experimental evidence sources

P04 may query the following public Earth Engine datasets at runtime. The datasets are not bundled in this plugin.

- **ESA WorldCereal 10 m v100** — Earth Engine asset `ESA/WorldCereal/2021/MODELS/v100`; CC-BY-4.0. Used for 2021 temporary-crop and maize proxy evidence plus confidence.
- **Forest Data Partnership Palm Probability model 2026a** — `projects/forestdatapartnership/assets/palm/model_2026a`; CC-BY-4.0. Required attribution: **Produced by Google for the Forest Data Partnership**.
- **Forest Data Partnership Rubber Probability model 2026a** — `projects/forestdatapartnership/assets/rubber/model_2026a`; CC-BY-4.0. Required attribution: **Produced by Google for the Forest Data Partnership**.
- **Dynamic World V1** — `GOOGLE/DYNAMICWORLD/V1`; see the Google Earth Engine Data Catalog for current terms and citation.
- **Copernicus Sentinel-2 SR Harmonized** — `COPERNICUS/S2_SR_HARMONIZED`; Copernicus data terms apply.
- **Copernicus Sentinel-1 GRD** — `COPERNICUS/S1_GRD`; Copernicus data terms apply.

Users remain responsible for complying with the current terms of each remote dataset and Earth Engine service.
