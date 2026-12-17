# Changelog

## 1.1.1 — Experimental Release

- Hardened VRT XML parsing with defusedxml (required for P02 package mode). Replaced XML text escaping with equivalent html escaping.
- Explicitly marked legacy checksums and scene identifiers as non-security uses; existing digest values and output status strings retained.
- Added warning logs for previously silent fallback handlers without exposing exception contents.
- Targeted lint fixes; no new scientific methods or QGIS 4 compatibility claims.
- Native runtime and official security rescan pending.

## 1.1.0 — Release candidate prepared 2026-12-17

- Standardized the English UI, help strings, reports, documentation and public metadata.
- Retained the P04 quick launcher from alpha4; removed hard-coded local project names, Cloud project and Windows output path.
- Simplified public algorithm titles while retaining internal algorithm IDs, engine versions and input aliases for reproducibility.
- Set the proposed GitHub repository under `kikypermana-geoplan`; verify the repository and issue tracker before publication.
- Kept `experimental=True`; no new scientific validation or runtime compatibility claim.
- P01 agricultural profiles and complete manifest v1.1 integration remain future work.

## 1.1.0-alpha4 (historical)

- Added a P04 quick launcher and automatic output CRS selection.

## 1.1.0-alpha3 (historical)

- Renamed the suite and introduced the project-package contract and validation helpers.

## 1.0.0-rc3 — 2026-09-17

Public-metadata and roadmap release candidate based on RC2.

### Public metadata
- Set author email to `kikypermana@umbjm.ac.id`.
- Set project homepage to `https://linktr.ee/TutorialStudioPWK`.
- Set target public source repository to `https://github.com/TutorialStudioPWK/geoplan-analytics`.
- Set target issue tracker to `https://github.com/TutorialStudioPWK/geoplan-analytics/issues`.
- These GitHub URLs must be created and verified as live before official QGIS repository upload.

### Roadmap
- Added a design specification for a future P04 — Agricultural Commodity & Regional Development Analytics.
- P04 is intentionally not registered in v1.0.0-rc3; the public provider remains P01–P03 only until crop-type training/validation requirements and runtime tests are satisfied.
- No intentional analytical-threshold changes were made to P01, P02 or P03.

## 1.0.0-rc2 — 2026-09-17

Repository-hardening release candidate based on RC1.

### Release engineering
- Strengthened the static preflight gate against invalid metadata categories, unresolved public metadata, cache/binary files, secret indicators and package contamination.
- Added strict-versus-local-RC build modes. Official builds fail if public metadata placeholders remain.
- Added reproducible ZIP SHA-256 generation.
- Added GitHub Actions preflight/test/build scaffold.
- Expanded static tests to cover metadata, provider registration, external-dependency disclosure and Qt import hygiene.
- Added `CONTRIBUTING.md`, `SECURITY.md`, official upload steps, runtime test matrix and QGIS 4 readiness notes.

### Metadata and dependency clarification
- Kept `category=Raster` and one Processing provider with exactly three public algorithms.
- Explicitly documented `earthengine-api` and `requests` as P01 external Python requirements; NumPy and GDAL/OGR are also required and normally supplied with QGIS.
- Kept `experimental=True`.
- Kept `qgisMaximumVersion=3.99`; QGIS 4 compatibility is intentionally not claimed until runtime testing is completed.

### Analytical code
- P01, P02 and P03 analytical engines are retained from RC1 without intentional scientific/threshold changes.
- P01 continues to use streamed `requests.get()` downloads for Earth Engine signed URLs to avoid introducing an untested network-layer regression in the release-hardening pass.

### Remaining release blockers
- Replace author email placeholder.
- Replace homepage/repository/tracker placeholders with working public URLs.
- Confirm legal provenance/redistribution rights for all included code/resources.
- Complete clean-profile QGIS runtime regression tests.
- Complete the official repository automated security validation after upload.

## 1.0.0-rc1 — 2026-09-01

First unified QGIS Official Repository release candidate.

### Integrated components
- P01 Spatial Data Acquisition v1.0.0.
- P02 Regional–Urban Spatial Analytics v1.2.2 PATHSAFE MAPCRS HOTFIX.
- P03 Land Change & Urban Expansion v1.1.4 FINAL P01-DRIVEN DIRECT POLYGONIZE NODATA FIX.

### Packaging changes
- Replaced three independent Processing providers with one provider: `geoplananalytics`.
- Standardized toolbox group labels as P01, P02 and P03 while retaining original algorithm identifiers and internal analytical logic.
- Preserved P01, P02 and P03 implementations in isolated subpackages to avoid module-name collisions.
- Removed legacy plugin wrappers, legacy metadata files and conflicting restrictive license files from embedded components.
- Removed `__pycache__` and compiled Python bytecode.
- Applied GNU GPL-2.0-or-later at suite level.
- Added official-repository-oriented metadata, README, CITATION.cff and third-party/dependency notice.
- Marked the RC as `experimental=True`.

## 1.1.0-alpha1

- Added **P04 — Agricultural Commodity Evidence Screening & Proxy Validation** as an experimental fourth Processing algorithm.
- P04 can operate without local field samples by using auditable public proxy evidence: ESA WorldCereal 2021, Forest Data Partnership 2026a palm/rubber probability products, Dynamic World, Sentinel-2 SR Harmonized and Sentinel-1 GRD.
- Added proxy-year mismatch flags, conflict class, confidence/evidence bands, class-area summary, source provenance, checksums and an official-statistics validation template.
- Optional local reference points/polygons are used for independent validation only; alpha1 does not train a custom local classifier.
- No intentional scientific-threshold changes to P01–P03.

## 1.1.0-alpha2

- Added optional validation/planning zone polygons and zone ID/name fields to P04.
- Added categorical proxy-area summaries per zone.
- Added optional official-statistics CSV comparison (`zone_id`, `commodity_code`, `official_area_ha`, optional year/production/source fields).
- Added aggregate consistency grades and explicit proxy-year vs official-year mismatch flags.
- Aggregate consistency is explicitly not reported as pixel-level classification accuracy.
