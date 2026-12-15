# WeatherLink Direct Local Collection Pilot Evaluation (`#136`)

**Recommendation: `No-Go` (`pilot-not-run`)** — Proceed directly with scheduled Davis WeatherLink v2 cloud collection (`#132`, `#133`, `#134`, `#135`) once API credentials are configured, leaving this local pilot module disabled (`enabled: false`).

## 1. Compatibility & Prerequisite Gate (Check 1 Stop Trigger)

Per Check 1 of `#136`, live field collection requires **both** verified WeatherLink Live (`6100`) / AirLink (`7210`) receiver hardware compatible with the [WeatherLink Live local API](https://weatherlink.github.io/weatherlink-live-local-api/) (an outdoor sensor suite or console alone is insufficient) **and** an approved same-network Town collector host on site. Neither prerequisite is verified or provisioned in the current environment, so `evaluateLocalCompatibility()` returns `No-Go / pilot-not-run` without attempting site hardware installation or network modifications.

## 2. Options, Cost Comparison & Storage-Rate Math

| Option | Upfront Hardware | Ongoing Ops & Ownership | Estimated Archive Growth (`@ 450 B/row`) | Decision |
| --- | --- | --- | --- | --- |
| **Cloud WeatherLink v2 only (`#132`-`#135`)** | `\$0` | Low: Railway crons + Town PostgreSQL (Harbormaster steward + catalog maintainer) | 5-min archive (`~288 rows/day`) ≈ `~45 MiB/yr` | **Proceed** (when API creds ready) |
| **On-site local HTTP (`10s` polling)** | `~\$375+` (WeatherLink Live 6100 `~\$250` + gateway host/UPS `~\$125`) | High: LAN host maintenance, VLAN firewalling, outbound auth rotation, on-site restarts | `8,640 rows/day` ≈ `~1,353.5 MiB/yr` (`~1.32 GiB/yr`) before compression | **No-Go** (`pilot-not-run`) |
| **On-site UDP (`2.5s` wind/rain burst)** | Same + LAN multicast support | High: UDP listener daemon + bounded ring buffering + clock-skew handling | `34,560 rows/day` ≈ `~5,414.1 MiB/yr` (`~5.29 GiB/yr`) | **No-Go** (`pilot-not-run`) |

## 3. Architecture & Safeguards If Re-Evaluated Later

- **Disabled by Default:** `WeatherLinkLocalCollector` defaults to `enabled: false` (`OBS_ENABLE_WEATHERLINK_LOCAL=false`), preserving zero impact on `/v1/environment/stations/harbor-weather` or scheduled cloud workers.
- **Data Separation & Fallback (`fallback.mjs`):** Local packets map strictly to public `#131` fields with `kind: "local"`, drop device identifiers/LAN details, enforce bounded eviction (`maxBuffer`), fall back automatically to fresh `#132` cloud data if the local feed stops, expire explicitly if both fail, reject out-of-order timestamps on restart, and are filtered out via `excludeLocalFromArchiveAndSummary()` so they never corrupt `#133` archive statistics or `#134` totals.
- **Rollback:** Toggle `OBS_ENABLE_WEATHERLINK_LOCAL=false` (or `collector.setEnabled(false)`). Catalog links, scheduled collection, and stored history remain untouched.
