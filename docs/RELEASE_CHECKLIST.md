# Release acceptance checklist — GeoPlan Analytics 1.1.1

Status: experimental candidate; no publication or runtime acceptance is asserted.

## Before public publication

- [ ] Maintainer confirms software ownership, contributor permissions and GPL-compatible redistribution; review third-party notices.
- [ ] Review source for secrets, private paths, sensitive data, licensing and security risks.
- [ ] Install the exact QGIS ZIP in a clean QGIS 3.40.x profile. Record OS, QGIS/Python versions, ZIP hash, date and test results.
- [ ] Enable the plugin, verify a single Processing provider and all four algorithms.
- [ ] Verify graceful handling of missing Earth Engine dependency and invalid AOI or credentials.
- [ ] P01: run a small AOI for a complete year with valid Earth Engine credentials; inspect output package, coverage, QA, CRS and manifest.
- [ ] P02: use the P01 package; inspect outputs and QA; check against a known-good baseline.
- [ ] P03: compare two compatible P01 annual packages; inspect changes and QA; test incompatible inputs.
- [ ] P04: test quick and full dialogs, proxy outputs, confidence, optional validation and missing evidence handling.
- [ ] Disable/enable and restart QGIS; verify no duplicate provider or menu.
- [ ] Test Linux/macOS and additional supported QGIS versions where possible; document actual limitations and adjust compatibility claims if needed.
- [ ] Create public GitHub repository `kikypermana-geoplan/geoplan-analytics`, enable Issues, confirm README/repository/tracker URLs work when signed out.
- [ ] Check that the QGIS ZIP contains the exact same plugin files as the public source tag `v1.1.1`.
- [ ] Submit the ZIP through https://plugins.qgis.org/ and inspect official security results and review status.

For a failed test: record the actual result and log, repair the source, regenerate both packages from the same tree, and repeat relevant tests. Do not mark a test as passed until executed. Do not publish until rights and necessary acceptance checks are confirmed.

Official requirements: https://plugins.qgis.org/docs/publish and https://plugins.qgis.org/docs/approval.
