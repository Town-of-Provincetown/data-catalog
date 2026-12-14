# MacMillan Telemetry & Live Status (`relay`, #29)

- **Inspected revisions**:
  - `Town-of-Provincetown/macmillan@origin/prod` (`ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`): `relay/README.md`, `relay/core.mjs`, `relay/server.mjs`, `relay/store.mjs`, `relay/cloudflare/worker.mjs`, `src/sim/liveInfraAdapter.ts`, `src/sim/infraAlerts.ts`, `scripts/verify_relay_and_pilot.mjs`
  - `Town-of-Provincetown/macmillan@origin/main` (`501ac42a85657de0b0e541d6511b099fa470f9f4`): matching relay implementation

## Owned Product & Security Boundary

| Catalog ID | Edition | Role / Kind | Classification |
| --- | --- | --- | --- |
| `operations.asset-status` | `2026-12-14.1` | `metadata` (`candidate`) | Access-controlled operational status interface metadata; zero internal endpoints, credentials, or site device configs |

## Interface & State Semantics (Synthetic Contract)
- **Allowed statuses**: `good`, `warning`, `not_working`, `alarm`, `comm_lost`, `unknown`.
- **Event time & freshness**:
  - `lastHeartbeatAt` and `updatedAt` track epoch ms / UTC ISO-8601 (`Z`).
  - Watchdog timeout defaults to `300 s` (`heartbeatTimeoutSec = 300`): assets with `telemetryMode` in `{"auto", "hybrid"}` transition to `comm_lost` when `now - lastHeartbeatAt > 300_000 ms` (unless `manualOverride == true`). Assets with `telemetryMode == "manual"` remain in their current status (`good` or staff-set status).
  - Read endpoints (`/api/status`, live GeoJSON feeds) evaluate the watchdog prior to building snapshots so stale telemetry cannot silently read as `good`.
- **Reconnect & snapshot catch-up**:
  - `LiveInfraAdapter` uses SSE (`EventSource`) with exponential reconnect backoff `[3000, 6000, 15000, 30000] ms`, falling back to `5000 ms` HTTP polling when SSE is unavailable.
  - On SSE connect/reconnect, the server immediately emits `event: snapshot` followed by incremental `event: update` messages and `: keepalive` comments every `25 s`.
- **Unknown asset handling**:
  - `POST /api/ingest` and `PATCH /api/assets/:asset_id` resolve strictly against the static asset registry; unknown `asset_id` / `sensor_id` returns HTTP `404` without mutating state.
- **Role separation**:
  - Telemetry ingest (`POST /api/ingest`) requires dedicated ingest authorization; staff acknowledgment/manual override (`PATCH /api/assets/:asset_id`) requires separate staff authorization; optional read protection gates status/stream reads. Tokens are never accepted across roles.
