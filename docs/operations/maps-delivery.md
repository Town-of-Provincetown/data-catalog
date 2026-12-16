# V5 Map Read-Only HTTP Range & CORS Asset Delivery Service (`#190`)

This runbook documents the standalone read-only HTTP Range and CORS delivery service (`maps-delivery`) serving immutable V5 map editions and versioned manifests from `map-published` (`#190`).

- **Town CI/CD Standard Inspected:** `Town-of-Provincetown/.github/blob/production/CI-CD-standard.md` at commit `254d9311dbfbb85ebca122212c7dde254df65996` (approved December 15, 2026).
- **Applicable Level & Release Route:** **Level 3 · GA (Data Catalog exception)** — scoped `catalog/<issue>-<short-name>` pull requests branched from `origin/production` targeting `production`, passing all five required catalog checks (`catalog-schema`, `catalog-integrity`, `catalog-geospatial`, `catalog-publication`, `catalog-build`).
- **Owner Authorization (2026-12-16, Decisions Q1a & Q3a):** Scoped `production` PR delivery (`Q1a`) and live Railway provisioning of the public read-only HTTP Range/CORS delivery service in Railway project `data-catalog` (`Q3a`) are authorized.

---

## 1. Security Posture & Zero External Runtime Dependencies

`maps-delivery` is implemented in **100% Python 3.12 stdlib** (`maps/server/` + `maps/storage/`) with zero third-party packages, zero PierKeeper runtime dependency, and strict least-privilege isolation:

1. **Mounted Exclusively on `map-published` (Read-Only):**
   - Production configuration binds ONLY `MAPS_PUBLISHED_ENDPOINT`, `MAPS_PUBLISHED_BUCKET`, `MAPS_PUBLISHED_REGION`, and native read-only bucket credentials (`${{map-published.READ_ONLY_ACCESS_KEY_ID}}` / `${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}`).
   - `DeliveryConfig.from_env()` and `build_published_store_from_env()` **fail fast** (`StorageConfigurationError`) if:
     - **Any** `MAPS_CANDIDATES_*` or `MAPS_RESTRICTED_*` environment variable exists (even blank, and even in local filesystem mode).
     - `MAPS_LOCAL_PUBLISHED_DIR` is set when `MAPS_ENV=production`.
     - Read-write fallback credentials (`ACCESS_KEY_ID` / `SECRET_ACCESS_KEY`) or incomplete credential pairs are provided.
     - `PORT` is outside `1..65535` (strict ASCII digits), `MAPS_SOCKET_TIMEOUT_SECONDS` is non-finite/non-positive, or any CORS origin rule is malformed.
   - `MapsDeliveryApp.__init__()` enforces `store.role is PrincipalRole.DELIVERY` and `store.zone is BucketZone.PUBLISHED` (`HeadObject` and `GetObject` only; `PutObject`, `DeleteObject`, and `ListBucket` are blocked at both `ScopedObjectStore` and S3 IAM).
2. **Container & Runtime Hardening (`deploy/railway/maps/Dockerfile`):**
   - Runs as unprivileged `USER 65534:65534` on `python:3.12-slim` with `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, and `/healthz` `HEALTHCHECK`.
   - `ThreadingHTTPServer` uses socket timeouts (`MAPS_SOCKET_TIMEOUT_SECONDS=30.0`), 64 KiB constant-memory streaming from `ScopedObjectStore.open_range()` / `open_full()`, deterministic stream closure in `finally:`, and deadlock-free `SIGTERM`/`SIGINT` shutdown via a daemon shutdown thread.
   - Client disconnects (`BrokenPipeError`, `ConnectionResetError`, `EPIPE`, `ECONNRESET` — common when MapLibre or `pmtiles.js` cancels in-flight tile fetches on pan/zoom) are logged at `DEBUG` rather than `ERROR` and counted via `metrics.client_disconnects`.
   - All structured JSON logs pass through `maps.storage.redact_secrets()`.
3. **Zero PierKeeper Runtime Dependency:**
   - No PierKeeper code, URLs, credentials, or buckets are referenced at runtime. Delivery improvements beyond the PierKeeper reference include `HEAD` + `Range` (`206`/`416`), RFC 9110 `If-None-Match` (`304`) and `If-Range`, cross-origin CORS preflight and exposed Range/ETag headers without credentials, and 1-year immutable edition caching.

---

## 2. HTTP Route, Caching & Header Contract

### Public Routes

| Method(s) | Route | Storage Key (`map-published` ONLY) | `Content-Type` | `Cache-Control` |
| --- | --- | --- | --- | --- |
| `GET`, `HEAD`, `OPTIONS` | `/healthz` | *(in-memory liveness check)* | `application/json; charset=utf-8` | `no-store` |
| `GET`, `HEAD`, `OPTIONS` | `/v1/maps/editions/{asset_id}/{edition}/{filename}` | `editions/{asset_id}/{edition}/{filename}` | Deterministic extension map (`application/vnd.pmtiles`, `application/json`, `application/geo+json`, `image/png`, `image/webp`, `image/jpeg`, `application/vnd.mapbox-vector-tile`, `application/octet-stream`) | `public, max-age=31536000, immutable` |
| `GET`, `HEAD`, `OPTIONS` | `/v1/maps/manifests/{edition}/manifest.json` | `manifests/{edition}/manifest.json` | `application/json` | `public, max-age=31536000, immutable` |
| `GET`, `HEAD`, `OPTIONS` | `/v1/maps/manifests/current.json` | `manifests/current.json` | `application/json` | `public, max-age=60` |

### Standard Security & Asset Headers

- Emitted on **every** response:
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: strict-origin`
- Emitted on asset/manifest responses (`200`, `206`, `304`, `416`):
  - `Accept-Ranges: bytes`
  - `ETag: "<strong-opaque-tag>"` — **always a strong quoted ETag** (never `W/"..."`, because `pmtiles.js` discards weak ETags during range consistency checks).
  - `Last-Modified: <RFC 9110 IMF-fixdate>` (when present on object metadata).

### Denied Paths & Write Methods

Path security is evaluated on the **raw HTTP request target** (`maps/server/paths.py`) before any URL decoding or path normalization:

- **`403 Forbidden`** (with `Cache-Control: no-store` and **no** `Access-Control-Allow-Origin`):
  - Any NUL/ASCII control character (`< 0x20` or `0x7f`), backslash (`\`), percent sign (`%`, blocking `%2e%2e`, `%2f`, `%5c`, `%25`, `%00`), or double slash (`//`).
  - Any `.` or `..` segment, `..` inside a segment, or hidden dot-prefixed segment (`._meta`, `.git`, `.env`).
  - Any forbidden storage/private segment (`candidate`, `candidates`, `map-candidates`, `restricted`, `map-restricted`, `private`, `internal`, `secrets`, `bucket`, `buckets`).
  - Any root or prefix directory listing path (`/`, `/v1`, `/v1/`, `/v1/maps`, `/v1/maps/`, `/v1/maps/editions`, `/v1/maps/editions/`, `/v1/maps/editions/{a}`, `/v1/maps/editions/{a}/`, `/v1/maps/editions/{a}/{e}`, `/v1/maps/editions/{a}/{e}/`, `/v1/maps/manifests`, `/v1/maps/manifests/`, `/v1/maps/manifests/{e}`, `/v1/maps/manifests/{e}/`).
- **`404 Not Found`**: Unknown non-forbidden routes or absent editions/manifests.
- **`405 Method Not Allowed`** (`Allow: GET, HEAD, OPTIONS`): Any non-`GET`/`HEAD`/`OPTIONS` method (`POST`, `PUT`, `DELETE`, `PATCH`, `TRACE`, etc.).

---

## 3. RFC 9110 Range, Conditional & CORS Matrix

### Conditional & Byte-Range Precedence (Applied Identically to `GET` and `HEAD`)

1. **`If-None-Match` (RFC 9110 §13.1.2, evaluated before `Range`):**
   - Sole trimmed `*` matches any existing resource (`304 Not Modified`, empty body, 0 backend payload bytes read).
   - `*` inside a comma-separated list (e.g., `"wrong", *`) is rejected (`False`).
   - Quote-aware comma splitting preserves commas inside quoted tags (`"a,b", W/"c"`).
   - Weak comparison strips `W/` from either side and requires valid quoted `"..."` entity-tags (unquoted strings are rejected).
2. **`If-Range` (RFC 9110 §13.1.5, evaluated when `Range` is present):**
   - Entity-tag values use **strong comparison only** (any `W/`/`w/` prefix on either side fails and falls back to full `200 OK`).
   - HTTP-date values compare whole-second UTC timestamps against `Last-Modified`.
3. **`Range` (RFC 9110 §14.1.2, strict single-range):**
   - Duplicate `Range` headers are combined with `,` per RFC 9110 §5.3 (forcing `416`).
   - Strict ASCII digits (`[0-9]+`) and case-insensitive `bytes=` unit.
   - Supported valid forms returning **`206 Partial Content`** (`Content-Range: bytes <start>-<end>/<total>`, exact `Content-Length`):
     - Closed: `bytes=0-16383` (clamps `end = min(end, size - 1)` so `pmtiles.js` initial 16 KiB probes succeed cleanly on archives `< 16 KiB`).
     - Open-ended: `bytes=<start>-`.
     - Suffix: `bytes=-<suffix>` (clamps `start = max(0, size - suffix)`).
   - Rejected forms returning **`416 Range Not Satisfiable`** (`Content-Range: bytes */<total>` computed directly from `HEAD` metadata, `Content-Length: 0`, CORS headers preserved for allowed origins, 0 backend payload bytes read):
     - Multi-range (`bytes=0-10, 20-30`), zero-byte resources, `start >= size`, `start > end`, `bytes=-0`, unknown units (`items=0-5`), non-ASCII digits, or malformed bounds.
   - `HEAD` with valid `Range` returns `206` with exact partial `Content-Range` and `Content-Length`, empty body, and **0 backend payload bytes read**.

### CORS Policy (`maps/server/cors.py`)

| Config / Request Case | `Access-Control-Allow-Origin` | `Access-Control-Expose-Headers` | Preflight (`OPTIONS` → `204`) | `Vary` |
| --- | --- | --- | --- | --- |
| Allowed exact origin (e.g., `https://town-of-provincetown.github.io`) or port-wildcard (`http://127.0.0.1:*`, `http://localhost:*`) | `<exact Origin>` | `Accept-Ranges, Content-Length, Content-Range, ETag` | `Allow-Methods: GET, HEAD, OPTIONS`<br>`Allow-Headers: Range, If-None-Match, If-Modified-Since`<br>`Max-Age: 86400` | `Origin` |
| Disallowed / spoofed (`http://localhost.evil.com`, `https://evil.example`, `null`) or absent `Origin` | *(omitted)* | *(omitted)* | `204` without `Access-Control-*` | `Origin` |
| Explicit wildcard mode (`MAPS_ALLOWED_ORIGINS=*`) | `*` | `Accept-Ranges, Content-Length, Content-Range, ETag` | Same preflight headers with `*` | *(not required)* |
| Forbidden (`403`) or disallowed method (`405`) | *(omitted)* | *(omitted)* | `403` / `405` | `Origin` (allowlist mode) |

`Access-Control-Allow-Credentials` is **never** emitted. Production defaults `MAPS_ALLOWED_ORIGINS` to `https://town-of-provincetown.github.io`; non-production defaults to `https://town-of-provincetown.github.io,http://127.0.0.1:*,http://localhost:*`.

---

## 4. Measured Local Signed-Out PMTiles v3 Partial-Read Proof

Verified locally via `python3.12 -B -W error::ResourceWarning -m deploy.railway.maps.smoke_test`, which starts an authenticating `LocalS3V4Server` (`map-published`, `map-candidates`, `map-restricted`, RO delivery principal) behind `MapsDeliveryHTTPServer`, uploads a deterministic 44-tile Provincetown Harbor PMTiles v3 archive (`editions/basemap.fixture/2026-12-15.1/provincetown.pmtiles`, 127-byte `<7sB11Q6B4iB2i` header, Hilbert curve `(12, 1249, 1519) -> 7798353`), and reads Provincetown Harbor tile `(12, 1249, 1519)` signed-out with `Origin: https://town-of-provincetown.github.io` and zero credentials:

| Metric | Measured Value | Proof Significance |
| --- | --- | --- |
| Full PMTiles v3 archive size | **722,354 bytes** (~705.4 KiB) | Multi-tile archive with deterministic incompressible payloads (`tile_compression=GZIP`). |
| Signed-out HTTP requests | **2** (`206`, `206`) | Request 1: `Range: bytes=0-16383` (127-byte header + root dir + JSON metadata); Request 2: `Range: bytes=476249-492655` (single tile blob). |
| HTTP wire bytes transferred | **32,791 bytes** (~32.0 KiB) | **95.46% bandwidth savings** vs full archive download. |
| Backend `LocalS3V4Server` bytes downloaded | **32,791 bytes** | Exact 1:1 parity with HTTP wire bytes — proves zero full-archive buffering in `MapsDeliveryApp` or `S3V4Client`. |
| `ScopedObjectStore` bytes read | **32,791 bytes** | Exact streaming slice parity; `HEAD` and `416`/`304` read **0** payload bytes. |
| Decoded tile `(12, 1249, 1519)` SHA-256 | `fd3a34a5543d7ce22ac25bc531f2806e14cbe5163492c5f2b5a417d4ab43c07e` | Exact byte-for-byte match against fixture ground truth (`16,384` decompressed bytes). |
| Strong `ETag` returned | `"458d8cab842e95bd31d92ab9bf9ff4d2466a076bfd90919f9bbcb9eeaf1aa863"` | Strong quoted ETag accepted by `pmtiles.js`; `If-None-Match` returns `304` with 0 body bytes. |
| CORS response header | `Access-Control-Allow-Origin: https://town-of-provincetown.github.io` | Verified cross-origin signed-out read; disallowed `https://evil.example` omits `ACAO` with `Vary: Origin`. |

---

## 5. Deployment, Verification & Rollback Runbook

### Deploy (`deploy/railway/maps/.railway/railway.ts`)

1. Confirm `map-published` read-only credentials exist in Railway project `data-catalog` (`production`) — already minted in `#189` (see `docs/operations/maps-storage.md`).
2. Confirm `deploy/railway/maps/.railway/railway.ts` keeps `export const partial = "maps";` so `catalog-candidates` and PR `#179` workers are never modified.
3. Deploy `maps-delivery` from `deploy/railway/maps/Dockerfile` with `healthcheckPath: /healthz`, `MAPS_ENV=production`, `MAPS_ALLOWED_ORIGINS=https://town-of-provincetown.github.io`, and `MAPS_PUBLISHED_*` bound exclusively to `${{map-published.READ_ONLY_*}}`.
4. Run the live HTTPS smoke suite against the deployed Railway URL:
   ```bash
   python3.12 -B -m deploy.railway.maps.smoke_test \
     --base-url "https://<maps-delivery-host>" \
     --pmtiles-path "/v1/maps/editions/<asset_id>/<edition>/<filename>" \
     --origin "https://town-of-provincetown.github.io"
   ```

### Rollback Procedure

1. **Service Container Rollback:** In Railway (`data-catalog` → `maps-delivery` → Deployments), roll back to the previous healthy deployment. Verify `GET /healthz` returns `200 OK` and `GET` with `Range: bytes=0-126` returns `206 Partial Content`.
2. **Published Edition Rollback:** Never overwrite existing edition keys. Use `maps.storage.switch_manifest_pointer()` (conditional `If-Match`) to point `manifests/current.json` at a retained previous edition; clients pick up the rollback within `max-age=60` seconds.

---

## 6. Live Railway HTTPS Verification Record

- **Status:** Pending Step 2B live Railway deployment & HTTPS verification run (local `LocalS3V4Server` + `MapsDeliveryHTTPServer` + `PMTilesHttpReader` verification complete in Section 4 above).
- **Live Verification Checklist (to be recorded upon Step 2B execution):**
  - Live `maps-delivery` Railway service ID, deployment ID, and public HTTPS URL.
  - Live `GET /healthz` (`200`, `no-store`) and zero `MAPS_CANDIDATES_*`/`MAPS_RESTRICTED_*` env verification.
  - Live HTTPS `OPTIONS` preflight, `HEAD`, `206`, `416`, `304`, `403` traversal/candidate/restricted/listing, and `405` write-method checks via `deploy.railway.maps.smoke_test --base-url ...`.
  - Live signed-out PMTiles v3 partial-read wire transfer report (`archive_size_bytes`, `wire_bytes_transferred`, `savings_percent`, strong `ETag`, `ACAO`).
