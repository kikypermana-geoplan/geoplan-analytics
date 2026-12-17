# P04 Quick Analysis

1. Install GeoPlan Analytics in QGIS and load a polygon AOI with a valid CRS.
2. Open Plugins > GeoPlan Analytics > P04 — Quick Commodity Analysis.
3. Select the AOI and analysis year; enter your own Earth Engine Cloud project ID and choose a writable output folder.
4. Review the feature count, invalid/empty geometry counts and automatically suggested output CRS.
5. Optionally expand Advanced Settings to choose the FDP proxy year, thresholds and automatic raster loading.
6. Select Open Processing Dialog. Review all parameters and select Run in the native QGIS Processing dialog.

The launcher selects a UTM zone based on the AOI extent midpoint, or EPSG:6933 outside the UTM latitude range. For AOIs crossing zones, select an appropriate projected metre-based CRS in the full dialog. Geometry repair is performed in memory; source files are not edited. Optional independent reference samples and zonal statistics must be supplied separately in the full dialog.

Outputs are experimental commodity proxy screening, not an official inventory. Earth Engine authentication and a valid Cloud project are required. Desktop QGIS and live Earth Engine runtime acceptance testing remain pending for this release candidate.
