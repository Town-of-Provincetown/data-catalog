# V4 Environmental Observation Format (`#138`)

This specification defines the shared JSON schemas, UTC windowing rules, revision semantics, store adapter interface (`putBatch`, `latest`, `range`), and HTTP discovery contract used across the USGS MacMillan Pier gauge and Davis WeatherLink modules.

- **Schemas:** [`observations/schema/`](../../observations/schema/observation.schema.json) (`station`, `observation`, `history-response`, `summary`, `health-event`, `error`)
- **Shared Implementations:** [`observations/contract.py`](../../observations/contract.py) (Python) and [`observations/contract.mjs`](../../observations/contract.mjs) (ES module)
- **Fixtures & Conformance Suites:** [`observations/fixtures/`](../../observations/fixtures/usgs_samples.json), [`tests/observations/contract/test_contract.py`](../../tests/observations/contract/test_contract.py), [`tests/observations/contract/test_conformance.mjs`](../../tests/observations/contract/test_conformance.mjs)

## 1. Quantity Distinctions (`kind` and `synthetic`)

- **`current`**: Instantaneous station snapshot (`interval_s = 0` or sensor snapshot duration). Never summed into archive totals.
- **`archive`**: Provider interval statistic ending at `observed_at` over `(window_start_at, window_end_at]` where `window_end_at == observed_at` and `window_start_at == observed_at - interval_s`.
- **`local`**: Optional on-site direct feed (`#136`). Kept separate from cloud `current` and `archive` statistics.
- **`derived_summary`**: Aggregated hourly, daily, or monthly summary referencing a pinned `parent_edition` and `calculation_version`.
- **`simulation`**: Fictional or test scenario (`synthetic: true`). Strictly rejected from all live collectors, stores in `live` mode, API endpoints, and health reports.

## 2. Timestamps, Windows, and Stable Keys

- All stored and API timestamps are UTC ISO-8601 ending in `Z`. Display layers convert to `America/New_York`, preserving 23-hour spring-forward days, 25-hour fall-back days, and both repeated `01:00` EDT/EST hours.
- **Shared History Window `(start, end]`**: Queries match `start < observed_at <= end`.
  - **USGS inclusive `[start, end]` round-trip**: `usgsInclusiveToHalfOpen(start, end)` shifts `start` back by 1 millisecond (`start - 1ms`) so the inclusive start point is preserved without changing `end`.
  - **Davis archive interval-end**: `davisIntervalToWindow(observed_at, interval_s)` maps interval-end `ts` to `(ts - interval_s, ts]`.
- **Content Identity Key**: `(station, sensor, source, kind, observed_at, interval_s)`.
  - `retrieved_at` and retry timestamps are excluded from identity so repeated polls do not create duplicate revisions.
  - Simultaneous `current` (`kind="current"`, `interval_s=0`) and `archive` (`kind="archive"`, `interval_s=300`) records at the same `observed_at` have distinct keys and both survive ingestion.
- **Revision Precedence**: An incoming revision only supersedes the accepted row when `provider_revised_at >= existing.provider_revised_at` and canonical content (`values`, `units`, `quality`, `approval_status`, `qualifier`, `withdrawn`, `vertical_reference`, `mapping_version`) changed.

## 3. Station Discovery & HTTP Interface (`/v1/environment/stations/{station}`)

- `GET /v1/environment/stations/{station}` returns station metadata (`station.schema.json`), `vertical_datum` (`NAVD88` kept strictly separate from `NOAA MLLW`), sensor definitions, limitations, and permitted relative links (`latest`, `history`, `summaries`, `exports`).
- Candidate, staff-only, and restricted records or fields are omitted from public discovery links and denied with structured `error.schema.json` payloads on direct access.
- `next_cursor` encodes `(observed_at, sensor, kind, interval_s)` as URL-safe base64url JSON for deterministic pagination without skipped or duplicated boundary rows.

## 4. Adapter Examples (Collector, Store, Reader)

### Collector (`putBatch`)

```javascript
import { MemoryObservationStore, davisIntervalToWindow } from './observations/contract.mjs';

const store = new MemoryObservationStore({ mode: 'live' });
const [windowStart, windowEnd] = davisIntervalToWindow('2026-12-15T05:05:00Z', 300);
const result = store.putBatch([
  {
    version: 1,
    station: 'harbor-weather',
    sensor: 'outdoor',
    source: 'weatherlink',
    kind: 'archive',
    observed_at: windowEnd,
    window_start_at: windowStart,
    window_end_at: windowEnd,
    interval_s: 300,
    retrieved_at: '2026-12-15T05:06:00Z',
    values: { wind_speed_kt: 12.4, wind_from_deg_true: 315 },
    units: { wind_speed_kt: 'kn', wind_from_deg_true: 'deg_true' },
    quality: 'ok',
    synthetic: false
  }
]);
// result -> { inserted: 1, revised: 0, unchanged: 0, affected_ranges: [...] }
```

### Storage Adapter (`latest` & `range`)

```python
from datetime import datetime, timezone
from observations.contract import MemoryObservationStore

store = MemoryObservationStore(mode="test")
latest = store.latest("usgs-macmillan", kind="current", now=datetime(2026, 11, 1, 5, 10, tzinfo=timezone.utc), max_age_seconds=1200)
page = store.range(station="usgs-macmillan", start="2026-11-01T04:59:59Z", end="2026-11-01T06:00:00Z", limit=100)
```

### Reader (Freshness Re-evaluation & Field Projection)

```python
from datetime import datetime, timezone
from observations.contract import check_freshness, filter_permitted_fields

public_row = filter_permitted_fields(raw_row, allowed_fields=["gage_height_ft_navd88"])
freshness = check_freshness(
    public_row["observed_at"],
    now=datetime.now(timezone.utc),
    expires_at=public_row.get("expires_at"),
    max_age_seconds=1200,
)
```
