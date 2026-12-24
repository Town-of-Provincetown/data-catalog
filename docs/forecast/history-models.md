# Capturing a published model edition

[Catalog #250](https://github.com/Town-of-Provincetown/data-catalog/issues/250) covers the forecast data released by the Town. The public grids are processed regional samples. They can reproduce a published product, without claiming global coverage or preserving every provider run between publications.

## Inputs and verification

Use the production tree of a verified successful Catalog Pages release. Pass its `data/forecasts` directory to `forecast.history_models.collect`. Authenticate the release separately. An attacker able to replace the entire input could rewrite its checksums. For a current release compare the index and pointer with the public site. For an earlier release retain its workflow run, attempt and release digest. Reject a candidate that failed publication or was superseded during verification.

The 83 selected paths consist of the model index, three spatial packs with their pointer and manifest, plus eleven current runs. Each run includes its manifest, checksums and five JSON subsets. The region IDs are harbor, cape-cod-bay, new-england, northeast and north-atlantic. No staging, previous-run directories or unlisted files are selected. A previous edition or run mentioned in a source index may be unavailable. Resolve history only through the archive's own records.

The collector verifies source checksums, schemas, model identities, provider terms, exact valid times, cycle pairing and the correspondence between spatial grids and their underlying subsets. It preserves missing cells and retains expired forecasts. Live freshness is independent of archive eligibility. Retain the precise input bytes, collector metadata, capture time and release evidence together. Verify content hashes again on read. The release capture timestamp, source retrieval, model run, issuance and valid time have separate meanings. The original manifest includes the upstream URLs, source cycle, recipe and unit conventions.

## Rights and attribution

Terms checked 2026-12-23 for the published numeric datasets. Present the index credits prominently with the archive, including links, changes, upstream attribution, license and applicable disclaimer. Keep each run's original attribution and provenance with exports. A new source, license or third-party component requires another review.

| Source and products | Reuse basis and obligations |
| --- | --- |
| NOAA NCEP GFS and HRRR wind and pressure, GFS-Wave | [NWS disclaimer](https://www.weather.gov/disclaimer). US public domain. Identify NOAA's contribution and the Town's changes. Avoid any implication of government endorsement or an official unaltered forecast. |
| ECMWF IFS wind and pressure, WAM | [ECMWF Open Data](https://www.ecmwf.int/en/forecasts/datasets/open-data) and [ECMWF terms](https://apps.ecmwf.int/datasets/licences/general/). Apply CC BY 4.0 with publication year, credit and source link, license, notice of changes and liability disclaimer. Preserve both data and service notices. |
| Deutscher Wetterdienst ICON wind and pressure, GWAM | [DWD legal notice](https://www.dwd.de/copyright) and [attribution templates](https://www.dwd.de/DE/service/rechtliche_hinweise/vorlagen_quellenangabe.html). Use CC BY 4.0, name Deutscher Wetterdienst, link the license and document changes. This review excludes third-party images and products. |

[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) permits copying, redistribution and adaptation subject to its terms. The Town extracts regional grids, converts units and packages numerical fields. Preserve the source credit even for a single region. These sources do not establish the Town's operational retention or destruction schedule.

## Reproduce offline

Run `python -B -m unittest tests.forecast.test_history_models` at the Catalog root. The tests use the recorded source window of December 15, then reconstruct an archive containing only the selected paths. The original publication was also checked against [release 51445957116](https://github.com/Town-of-Provincetown/data-catalog/actions/runs/51445957116), which yielded 83 paths for edition `2026-12-23.13113920090441720609`.
