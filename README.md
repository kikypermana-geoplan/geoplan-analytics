# GeoPlan Analytics

**Version 1.1.1 — Experimental**

An integrated open-source QGIS Processing platform for spatial planning, regional and urban analysis, land-change assessment, and experimental agricultural commodity evidence screening.

**Maintainer:** Kiky Permana Setiawan · Universitas Muhammadiyah Banjarmasin · kikypermana@umbjm.ac.id

## Modules

| Module | Purpose |
| --- | --- |
| P01 | Annual grid spatial data acquisition |
| P02 | Regional–urban spatial analytics |
| P03 | Land change and urban expansion |
| P04 | Agricultural commodity evidence screening and proxy validation (experimental) |

## Installation and documentation

The plugin targets QGIS 3.40–3.99; QGIS 4 is not supported by this release. Compatibility with every QGIS 3.x version and operating system has not been established. P01 and P04 require Internet access, Earth Engine access, a suitable Google Cloud project, `earthengine-api` and `requests` in the QGIS Python environment. NumPy and GDAL/OGR are normally supplied by QGIS.

- [Full user guide and installation instructions](geoplan_analytics/README.md)
- [P04 quick guide](geoplan_analytics/P04_QUICK_GUIDE.md)
- [Changelog](geoplan_analytics/CHANGELOG.md)
- [Third-party notices](geoplan_analytics/THIRD_PARTY_NOTICES.md)
- [Release and acceptance checklist](docs/RELEASE_CHECKLIST.md)

Install the release ZIP in QGIS via Plugins > Manage and Install Plugins > Install from ZIP. Once approved in the official plugin repository, enable experimental plugins to find this version there.

## Source layout and building

The `geoplan_analytics/` directory is the exact plugin tree distributed in the QGIS ZIP. Repository-level documentation and release tools are not included in that ZIP. To build a package with Python 3:

```bash
python scripts/build_plugin.py
```

The script performs static checks and writes `dist/GeoPlan_Analytics_v1.1.1_QGIS.zip`. It does not execute QGIS or Earth Engine. For public releases, use the same plugin tree in GitHub and the QGIS package.

## Scientific scope and release status

This experimental build retains the annual P01 engine and direct-Earth-Engine P04 prototype. Full agricultural temporal acquisition and manifest integration are not implemented. Outputs are planning evidence, not official land-use or crop inventories or statutory compliance decisions. Independent validation is required for consequential uses.

The maintainer must confirm redistribution rights, test in native QGIS, and verify public repository links before publishing. Static checks alone are not runtime or scientific validation.

## License and support

GPL-2.0-or-later, subject to confirmation of redistribution rights for all contributions. See [LICENSE](LICENSE), [notices](geoplan_analytics/THIRD_PARTY_NOTICES.md), and [citation](CITATION.cff). Report issues through the repository issue tracker; never post credentials or sensitive data.

### XML parsing dependency
P02 package mode requires `defusedxml` in the QGIS Python environment for safe VRT XML parsing. Install with `python -m pip install defusedxml` in the actual QGIS Python environment if missing. No automatic dependency installation is performed. Legacy MD5/SHA-1 identifiers are non-security fingerprints only; do not use them for authentication or security integrity checks.
