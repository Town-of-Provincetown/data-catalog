# USGS MacMillan Pier Tide Gauge Survey (`#141`)

This survey registers the U.S. Geological Survey continuous water-level gauge at MacMillan Pier (`USGS-420259070105600`) and verifies the importer in [`products/water/usgs.py`](../../products/water/usgs.py) against live USGS Water Data OGC API responses. Existing NOAA NWPS `PVHM3` (`water.observed`, `water.forecast`, `water.station-pvhm3`) and CO-OPS `8446121` (`water.astronomical`) records in feet `MLLW` (`1983-2001` NTDE) remain completely unchanged.

## 1. Verified Source Identity, Datum, and Rights

- **Monitoring Location:** `USGS-420259070105600` — `PROVINCETOWN TIDE GAGE, PROVINCETOWN, MA` (`42.04972222, -70.18222222`, `NAD83` / `EPSG:4326`, site type `Ocean`, construction date `2014-12-29`)
- **Primary Time Series:** `5a8911f1ef0b473dbbb3e5f0ea5618b5` — Parameter `00065` (Gage height), Statistic `00011` (Instantaneous), native unit `ft`
- **Vertical Datum:** `NAVD88`, `0.0` ft gage zero altitude (`±0.02` ft accuracy, leveled method), cited in [USGS SIR 2020-5048 p.27](https://pubs.usgs.gov/sir/2020/5048/sir20205048.pdf#page=27)
- **Rights & Provisional Guidance:** U.S. Government public domain (17 U.S.C. 105) per [USGS Copyrights and Credits](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits); recent unreviewed readings carry `approval_status = "Provisional"` per [USGS Provisional Data Statement](https://waterdata.usgs.gov/provisional-data-statement/) and remain subject to correction or withdrawal.

## 2. Live API Verification (`2026-12-15T05:56Z`)

Verified via direct HTTPS GETs against `https://api.waterdata.usgs.gov/ogcapi/v1`:

1. **Record Start & Historical 15-Minute Cadence:** Earliest sample verified at `2014-12-31T05:00:00Z` (`-2.76` ft NAVD88, `Approved`), continuing on 15-minute intervals through `2026-10-27T14:30:00Z`.
2. **Sampling Cadence Change (`15 min` → `6 min`):** Cutover verified between `2026-10-27T14:30:00Z` (last 15-minute point) and `2026-10-27T19:06:00Z` (first 6-minute point), separated by a 276-minute telemetry gap.
3. **January 2018 Blizzard Window (`2018-01-02T00:00:00Z` to `2018-01-07T23:59:59Z`):** Returned `576` `Approved` points (`15`-minute intervals, min `-7.83` ft, max `9.77` ft NAVD88, unit `ft`).
4. **November 28, 2026 Gap Window (`2026-11-27T12:00:00Z` to `2026-11-29T12:00:00Z`):** Returned `472` `Provisional` points containing an exact `60.0`-minute gap from `2026-11-28T18:18:00Z` to `2026-11-28T19:18:00Z`.
5. **Recent Day Window (`2026-12-14T00:00:00Z` to `2026-12-15T06:00:00Z`):** Returned `299` `Provisional` 6-minute points through `2026-12-15T05:48:00Z` (min `-4.00` ft, max `4.04` ft NAVD88).
6. **OGC Pagination Behavior:** USGS rejects page 2+ when `sortby` is combined with multi-page cursors (`InvalidQuery: Only the first page of data can be returned when specifying 'sortby'`). `products/water/usgs.py` omits `sortby` and follows `rel=next` `cursor=` links cleanly, then sorts in UTC.

## 3. Catalog Records

- `water.station-usgs-macmillan@2026-12-15.1` (`status: "candidate"`, `distribution.kind: "metadata"`)
- `water.observed-usgs-macmillan@2026-12-15.1` (`status: "candidate"`, `distribution.kind: "metadata"`)

Note: Promotion to `approved` service editions using the `#142` policy (`policy/usgs-macmillan.json`) occurs in `#152` after PostgreSQL backfill (`#148`), scheduled collector (`#150`), and summary derivation (`#151`).
