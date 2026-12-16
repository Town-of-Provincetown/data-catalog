"""Offline and live HTTPS smoke verification suite for V5 map HTTP Range & CORS delivery (#190)."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import ssl
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from maps.server.app import MapsDeliveryApp
from maps.server.config import DeliveryConfig
from maps.server.http_server import create_server
from maps.server.pmtiles import (
    PMTilesHttpReader,
    build_provincetown_fixture_pmtiles,
)
from maps.storage.keys import (
    BucketZone,
    published_current_pointer_key,
    published_edition_key,
    published_manifest_key,
    validate_edition,
)
from maps.storage.local_s3 import LocalS3V4Server
from maps.storage.policy import BucketConfig, PrincipalRole
from maps.storage.s3v4 import S3V4Client
from maps.storage.store import ScopedObjectStore

DEFAULT_ORIGIN = "https://town-of-provincetown.github.io"
DISALLOWED_ORIGIN = "https://evil.example"
SPOOFED_LOCALHOST_ORIGIN = "http://localhost.evil.com"
DEFAULT_TILE = (12, 1249, 1519)


def _raw_http_request(
    base_url: str,
    method: str,
    target: str,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, str], bytes]:
    parsed = urlsplit(base_url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname
    if scheme not in ("http", "https") or not host:
        raise ValueError(f"Invalid base URL: {base_url!r}")
    port = parsed.port or (443 if scheme == "https" else 80)
    prefix = parsed.path.rstrip("/")
    full_target = f"{prefix}{target}" if prefix else target

    req_headers = {"Connection": "close"}
    if headers:
        req_headers.update(headers)

    if scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            host,
            port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)

    try:
        conn.request(method, full_target, headers=req_headers)
        resp = conn.getresponse()
        try:
            body = resp.read()
            resp_headers: dict[str, str] = {}
            for k, v in resp.getheaders():
                lk = k.lower()
                resp_headers[lk] = f"{resp_headers[lk]}, {v}" if lk in resp_headers else v
            return resp.status, resp_headers, body
        finally:
            resp.close()
    finally:
        conn.close()


def _vary_includes_origin(vary_header: str | None) -> bool:
    if not vary_header:
        return False
    return any(token.strip().lower() == "origin" for token in vary_header.split(","))


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def run_http_smoke(
    base_url: str,
    *,
    pmtiles_path: str,
    origin: str = DEFAULT_ORIGIN,
    manifest_path: str | None = "/v1/maps/manifests/current.json",
    immutable_manifest_path: str | None = None,
    manifest_edition: str | None = None,
    target_tile: tuple[int, int, int] = DEFAULT_TILE,
    expected_tile_sha256: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Run full HTTP Range, Conditional, CORS, Security, and PMTiles v3 partial-read smoke checks."""
    checks: dict[str, Any] = {}

    # 1. /healthz (GET & HEAD)
    st, hdrs, body = _raw_http_request(base_url, "GET", "/healthz", timeout=timeout)
    _assert(st == 200, f"GET /healthz expected 200, got {st}")
    health_json = json.loads(body.decode("utf-8"))
    _assert(
        health_json == {"status": "ok", "service": "maps-delivery"},
        f"Unexpected /healthz JSON: {health_json!r}",
    )
    _assert(hdrs.get("cache-control") == "no-store", f"Unexpected /healthz Cache-Control: {hdrs}")
    _assert(hdrs.get("x-content-type-options") == "nosniff", "Missing nosniff on /healthz")
    _assert(hdrs.get("referrer-policy") == "strict-origin", "Missing Referrer-Policy on /healthz")

    st_h, _hdrs_h, body_h = _raw_http_request(base_url, "HEAD", "/healthz", timeout=timeout)
    _assert(st_h == 200 and body_h == b"", f"HEAD /healthz expected 200 + empty body, got {st_h}")
    checks["healthz"] = {"status": st, "payload": health_json}

    # 2. OPTIONS CORS preflight (allowed & disallowed)
    st_opt, hdrs_opt, body_opt = _raw_http_request(
        base_url,
        "OPTIONS",
        pmtiles_path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Range, If-None-Match",
        },
        timeout=timeout,
    )
    _assert(st_opt == 204 and body_opt == b"", f"OPTIONS preflight expected 204, got {st_opt}")
    _assert(
        hdrs_opt.get("access-control-allow-origin") in (origin, "*"),
        f"Unexpected ACAO on preflight: {hdrs_opt}",
    )
    _assert(
        hdrs_opt.get("access-control-allow-methods") == "GET, HEAD, OPTIONS",
        f"Unexpected ACAM: {hdrs_opt}",
    )
    _assert(
        hdrs_opt.get("access-control-allow-headers") == "Range, If-None-Match, If-Modified-Since",
        f"Unexpected ACAH: {hdrs_opt}",
    )
    _assert(
        hdrs_opt.get("access-control-expose-headers")
        == "Accept-Ranges, Content-Length, Content-Range, ETag",
        f"Unexpected ACEH: {hdrs_opt}",
    )
    _assert(
        "access-control-allow-credentials" not in hdrs_opt,
        "Access-Control-Allow-Credentials must never be emitted",
    )

    st_bad_opt, hdrs_bad_opt, _ = _raw_http_request(
        base_url,
        "OPTIONS",
        pmtiles_path,
        headers={"Origin": DISALLOWED_ORIGIN},
        timeout=timeout,
    )
    _assert(st_bad_opt == 204, f"Disallowed OPTIONS expected 204 without ACAO, got {st_bad_opt}")
    st_spoof_opt, hdrs_spoof_opt, _ = _raw_http_request(
        base_url,
        "OPTIONS",
        pmtiles_path,
        headers={"Origin": SPOOFED_LOCALHOST_ORIGIN},
        timeout=timeout,
    )
    _assert(st_spoof_opt == 204, f"Spoofed localhost OPTIONS expected 204, got {st_spoof_opt}")
    if hdrs_opt.get("access-control-allow-origin") != "*":
        _assert(
            "access-control-allow-origin" not in hdrs_bad_opt,
            f"Disallowed origin leaked ACAO: {hdrs_bad_opt}",
        )
        _assert(
            "access-control-allow-origin" not in hdrs_spoof_opt,
            f"Spoofed localhost origin leaked ACAO: {hdrs_spoof_opt}",
        )
        _assert(
            _vary_includes_origin(hdrs_bad_opt.get("vary")),
            f"Missing Vary: Origin: {hdrs_bad_opt}",
        )
    checks["cors_preflight"] = {
        "allowed_origin": hdrs_opt.get("access-control-allow-origin"),
        "disallowed_origin_acao": hdrs_bad_opt.get("access-control-allow-origin"),
        "spoofed_localhost_acao": hdrs_spoof_opt.get("access-control-allow-origin"),
        "vary": hdrs_opt.get("vary"),
    }

    # 3. HEAD full + HEAD with Range
    st_head, hdrs_head, body_head = _raw_http_request(
        base_url, "HEAD", pmtiles_path, headers={"Origin": origin}, timeout=timeout
    )
    _assert(st_head == 200 and body_head == b"", f"HEAD full expected 200, got {st_head}")
    _assert(
        hdrs_head.get("content-type") == "application/vnd.pmtiles",
        f"Unexpected PMTiles Content-Type: {hdrs_head.get('content-type')!r}",
    )
    _assert(hdrs_head.get("accept-ranges") == "bytes", "Missing Accept-Ranges: bytes")
    _assert(
        hdrs_head.get("cache-control") == "public, max-age=31536000, immutable",
        f"Unexpected edition Cache-Control: {hdrs_head.get('cache-control')!r}",
    )
    etag = hdrs_head.get("etag", "")
    _assert(
        etag.startswith('"') and etag.endswith('"') and not etag.startswith(("W/", "w/")),
        f"Expected strong quoted ETag, got {etag!r}",
    )
    archive_size = int(hdrs_head["content-length"])
    _assert(archive_size >= 127, f"PMTiles archive too small: {archive_size}")

    st_hr, hdrs_hr, body_hr = _raw_http_request(
        base_url,
        "HEAD",
        pmtiles_path,
        headers={"Range": "bytes=0-126", "Origin": origin},
        timeout=timeout,
    )
    _assert(st_hr == 206 and body_hr == b"", f"HEAD + Range expected 206, got {st_hr}")
    _assert(
        hdrs_hr.get("content-range") == f"bytes 0-126/{archive_size}",
        f"Unexpected HEAD Content-Range: {hdrs_hr.get('content-range')!r}",
    )
    _assert(hdrs_hr.get("content-length") == "127", f"Unexpected HEAD Range Content-Length: {hdrs_hr}")
    checks["head"] = {
        "archive_size": archive_size,
        "etag": etag,
        "head_range_status": st_hr,
    }

    # 4. GET 206 (127-byte PMTiles header), 416 (multi-range & out-of-bounds), 304 (If-None-Match), If-Range
    st_206, hdrs_206, body_206 = _raw_http_request(
        base_url,
        "GET",
        pmtiles_path,
        headers={"Range": "bytes=0-126", "Origin": origin},
        timeout=timeout,
    )
    _assert(st_206 == 206 and len(body_206) == 127, f"GET 206 header failed: {st_206}, {len(body_206)}")
    _assert(body_206[:8] == b"PMTiles\x03", f"Unexpected PMTiles magic/version: {body_206[:8]!r}")
    _assert(
        hdrs_206.get("content-range") == f"bytes 0-126/{archive_size}",
        f"Unexpected GET 206 Content-Range: {hdrs_206}",
    )

    st_416_multi, hdrs_416_multi, body_416_multi = _raw_http_request(
        base_url,
        "GET",
        pmtiles_path,
        headers={"Range": "bytes=0-10, 20-30", "Origin": origin},
        timeout=timeout,
    )
    _assert(st_416_multi == 416 and body_416_multi == b"", f"Multi-range expected 416, got {st_416_multi}")
    _assert(
        hdrs_416_multi.get("content-range") == f"bytes */{archive_size}",
        f"Unexpected 416 Content-Range: {hdrs_416_multi}",
    )
    _assert(
        hdrs_416_multi.get("access-control-allow-origin") in (origin, "*"),
        f"416 must include CORS headers for allowed origin: {hdrs_416_multi}",
    )

    st_416_oob, hdrs_416_oob, _ = _raw_http_request(
        base_url,
        "GET",
        pmtiles_path,
        headers={"Range": f"bytes={archive_size}-", "Origin": origin},
        timeout=timeout,
    )
    _assert(
        st_416_oob == 416 and hdrs_416_oob.get("content-range") == f"bytes */{archive_size}",
        f"Out-of-bounds range expected 416 with bytes */{archive_size}, got {st_416_oob}",
    )

    st_304, _hdrs_304, body_304 = _raw_http_request(
        base_url,
        "GET",
        pmtiles_path,
        headers={"If-None-Match": etag, "Origin": origin},
        timeout=timeout,
    )
    _assert(st_304 == 304 and body_304 == b"", f"If-None-Match expected 304, got {st_304}")

    st_ir_ok, _, body_ir_ok = _raw_http_request(
        base_url,
        "GET",
        pmtiles_path,
        headers={"If-Range": etag, "Range": "bytes=0-6", "Origin": origin},
        timeout=timeout,
    )
    _assert(st_ir_ok == 206 and body_ir_ok == b"PMTiles", f"If-Range match expected 206, got {st_ir_ok}")

    st_ir_miss, hdrs_ir_miss, body_ir_miss = _raw_http_request(
        base_url,
        "HEAD",
        pmtiles_path,
        headers={"If-Range": '"stale-etag"', "Range": "bytes=0-6", "Origin": origin},
        timeout=timeout,
    )
    _assert(
        st_ir_miss == 200 and body_ir_miss == b"" and int(hdrs_ir_miss["content-length"]) == archive_size,
        f"If-Range mismatch expected 200 full length, got {st_ir_miss}",
    )
    checks["range_and_conditionals"] = {
        "range_206_status": st_206,
        "multi_range_416_status": st_416_multi,
        "oob_range_416_status": st_416_oob,
        "if_none_match_304_status": st_304,
        "if_range_match_status": st_ir_ok,
        "if_range_mismatch_status": st_ir_miss,
    }

    # 5. Full GET on current manifest & optional immutable manifest
    allowlist_mode = hdrs_opt.get("access-control-allow-origin") != "*"
    if manifest_path:
        st_cur, hdrs_cur, body_cur = _raw_http_request(
            base_url, "GET", manifest_path, headers={"Origin": origin}, timeout=timeout
        )
        _assert(st_cur == 200, f"GET {manifest_path} expected 200, got {st_cur}")
        _assert(
            hdrs_cur.get("content-type") == "application/json",
            f"Unexpected manifest Content-Type: {hdrs_cur}",
        )
        _assert(
            hdrs_cur.get("cache-control") == "public, max-age=60",
            f"Unexpected current manifest Cache-Control: {hdrs_cur}",
        )
        if allowlist_mode:
            _assert(
                hdrs_cur.get("access-control-allow-origin") == origin,
                f"Current manifest missing ACAO={origin}: {hdrs_cur}",
            )
            _assert(
                _vary_includes_origin(hdrs_cur.get("vary")),
                f"Current manifest missing Vary: Origin: {hdrs_cur}",
            )
        json.loads(body_cur.decode("utf-8"))
        checks["current_manifest"] = {
            "status": st_cur,
            "bytes": len(body_cur),
            "cache_control": hdrs_cur.get("cache-control"),
            "vary": hdrs_cur.get("vary"),
        }

    if manifest_edition is not None:
        validated_edition = validate_edition(manifest_edition)
        if immutable_manifest_path is None:
            immutable_manifest_path = f"/v1/maps/manifests/{validated_edition}/manifest.json"
    else:
        validated_edition = None

    if immutable_manifest_path:
        st_im, hdrs_im, body_im = _raw_http_request(
            base_url, "GET", immutable_manifest_path, headers={"Origin": origin}, timeout=timeout
        )
        _assert(st_im == 200, f"GET {immutable_manifest_path} expected 200, got {st_im}")
        _assert(
            hdrs_im.get("cache-control") == "public, max-age=31536000, immutable",
            f"Unexpected immutable manifest Cache-Control: {hdrs_im}",
        )
        if allowlist_mode:
            _assert(
                hdrs_im.get("access-control-allow-origin") == origin,
                f"Immutable manifest missing ACAO={origin}: {hdrs_im}",
            )
            _assert(
                _vary_includes_origin(hdrs_im.get("vary")),
                f"Immutable manifest missing Vary: Origin: {hdrs_im}",
            )
        im_doc = json.loads(body_im.decode("utf-8"))
        if validated_edition is not None:
            _assert(
                im_doc.get("edition") == validated_edition,
                f"Immutable manifest edition {im_doc.get('edition')!r} != {validated_edition!r}",
            )
        checks["immutable_manifest"] = {
            "status": st_im,
            "bytes": len(body_im),
            "cache_control": hdrs_im.get("cache-control"),
            "edition": im_doc.get("edition"),
            "vary": hdrs_im.get("vary"),
        }

    # 6. Denied paths (strict 403, or 403/404 for raw '..' if edge proxy normalizes; zero ACAO) & write methods (405)
    strict_403_paths = (
        "/",
        "/v1/maps/editions/",
        "/v1/maps/manifests/",
        "/v1/maps/candidates/builds/b1/test.pmtiles",
        "/v1/maps/restricted/originals/ccs/2026-12-15.1/bathy.tif",
        "/v1/maps/editions/%2e%2e/secret",
    )
    raw_traversal_paths = (
        "/v1/maps/editions/../../etc/passwd",
    )
    denied_results: dict[str, int] = {}
    for bad_path in strict_403_paths:
        st_bad, hdrs_bad, _ = _raw_http_request(
            base_url, "GET", bad_path, headers={"Origin": origin}, timeout=timeout
        )
        _assert(st_bad == 403, f"Expected 403 for {bad_path!r}, got {st_bad}")
        _assert(
            "access-control-allow-origin" not in hdrs_bad,
            f"403 path {bad_path!r} must not emit ACAO",
        )
        denied_results[bad_path] = st_bad
    for raw_path in raw_traversal_paths:
        st_bad, hdrs_bad, _ = _raw_http_request(
            base_url, "GET", raw_path, headers={"Origin": origin}, timeout=timeout
        )
        _assert(
            st_bad in (403, 404),
            f"Expected 403 or edge-proxy 404 for {raw_path!r}, got {st_bad}",
        )
        if st_bad == 403:
            _assert(
                "access-control-allow-origin" not in hdrs_bad,
                f"403 path {raw_path!r} must not emit ACAO",
            )
        denied_results[raw_path] = st_bad

    method_results: dict[str, int] = {}
    for write_method in ("POST", "PUT", "DELETE", "PATCH"):
        st_m, hdrs_m, _ = _raw_http_request(
            base_url, write_method, pmtiles_path, timeout=timeout
        )
        _assert(st_m == 405, f"Expected 405 for {write_method}, got {st_m}")
        _assert(
            hdrs_m.get("allow") == "GET, HEAD, OPTIONS",
            f"Expected Allow: GET, HEAD, OPTIONS on 405, got {hdrs_m}",
        )
        method_results[write_method] = st_m
    checks["security_denials"] = {"paths_403": denied_results, "methods_405": method_results}

    # 7. Signed-out PMTiles v3 partial-read proof (ZERO credentials/cookies)
    pmtiles_url = f"{base_url.rstrip('/')}{pmtiles_path}"
    reader = PMTilesHttpReader(pmtiles_url, origin=origin, timeout=timeout)
    metadata = reader.read_metadata()
    tile_bytes, report = reader.read_tile(*target_tile)
    _assert(tile_bytes is not None, f"Target tile {target_tile} missing from PMTiles archive")
    if expected_tile_sha256 is not None:
        _assert(
            report.tile_sha256 == expected_tile_sha256,
            f"Tile SHA-256 mismatch: {report.tile_sha256} != {expected_tile_sha256}",
        )
    _assert(
        all(code == 206 for code in report.status_codes),
        f"Expected all PMTiles partial reads to return 206, got {report.status_codes}",
    )
    _assert(
        report.wire_bytes_transferred < report.archive_size_bytes,
        f"Partial read transferred {report.wire_bytes_transferred} >= {report.archive_size_bytes}",
    )
    checks["pmtiles_partial_read"] = {
        **report.to_dict(),
        "metadata_keys": sorted(metadata.keys()),
    }

    return {"ok": True, "base_url": base_url, "checks": checks}


def run_offline_smoke() -> dict[str, Any]:
    """Run self-contained offline smoke test using LocalS3V4Server (RO creds) + MapsDeliveryHTTPServer."""
    archive_bytes, tiles = build_provincetown_fixture_pmtiles(
        extra_tiles=40, tile_payload_bytes=16384
    )
    target_tile = DEFAULT_TILE
    expected_tile_sha = hashlib.sha256(tiles[target_tile]).hexdigest()

    edition = "2026-12-15.1"
    asset_id = "basemap.fixture"
    filename = "provincetown.pmtiles"
    pmtiles_key = published_edition_key(asset_id, edition, filename)
    manifest_key = published_manifest_key(edition)
    current_key = published_current_pointer_key()

    manifest_bytes = json.dumps(
        {
            "schema_version": 1,
            "manifest_id": "provincetown-smoke-fixture",
            "edition": edition,
            "published_at": "2026-12-15T12:00:00Z",
            "assets": [
                {
                    "id": asset_id,
                    "edition": edition,
                    "kind": "vector",
                    "format": "pmtiles",
                    "delivery_mode": "hosted",
                    "sha256": hashlib.sha256(archive_bytes).hexdigest(),
                    "size_bytes": len(archive_bytes),
                }
            ],
        },
        sort_keys=True,
    ).encode("utf-8")
    current_bytes = json.dumps(
        {
            "schema_version": 1,
            "active_edition": edition,
            "manifest_key": manifest_key,
        },
        sort_keys=True,
    ).encode("utf-8")

    with tempfile.TemporaryDirectory(prefix="maps_delivery_smoke_") as tmpdir:
        s3 = LocalS3V4Server(Path(tmpdir) / "s3-data", host="127.0.0.1", port=0, region="auto")
        s3.add_bucket("map-published", zone=BucketZone.PUBLISHED)
        s3.add_bucket("map-candidates", zone=BucketZone.CANDIDATES)
        s3.add_bucket("map-restricted", zone=BucketZone.RESTRICTED)

        builder_ak, builder_sk = "smoke_builder_ak", "smoke_builder_sk_secret_value"
        delivery_ak, delivery_sk = "smoke_delivery_ro_ak", "smoke_delivery_ro_sk_secret"
        s3.add_principal(
            builder_ak,
            builder_sk,
            {
                "map-published": ("HeadObject", "GetObject", "PutObject", "ListBucket"),
                "map-candidates": ("HeadObject", "GetObject", "PutObject", "DeleteObject", "ListBucket"),
            },
        )
        s3.add_principal(
            delivery_ak,
            delivery_sk,
            {"map-published": ("HeadObject", "GetObject")},
        )

        with s3:
            builder_client = S3V4Client(
                BucketConfig(
                    zone=BucketZone.PUBLISHED,
                    bucket="map-published",
                    endpoint=s3.url,
                    access_key_id=builder_ak,
                    secret_access_key=builder_sk,
                    region="auto",
                    addressing_style="path",
                )
            )
            builder_store = ScopedObjectStore(
                builder_client, role=PrincipalRole.BUILDER, zone=BucketZone.PUBLISHED
            )
            builder_store.put_immutable(
                pmtiles_key, archive_bytes, content_type="application/vnd.pmtiles"
            )
            builder_store.put_immutable(
                manifest_key, manifest_bytes, content_type="application/json"
            )
            builder_store.put_object(
                current_key, current_bytes, content_type="application/json"
            )

            delivery_client = S3V4Client(
                BucketConfig(
                    zone=BucketZone.PUBLISHED,
                    bucket="map-published",
                    endpoint=s3.url,
                    access_key_id=delivery_ak,
                    secret_access_key=delivery_sk,
                    region="auto",
                    addressing_style="path",
                )
            )
            delivery_store = ScopedObjectStore(
                delivery_client, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED
            )
            config = DeliveryConfig(
                host="127.0.0.1",
                port=8080,
                env="development",
                allowed_origins=(
                    DEFAULT_ORIGIN,
                    "http://127.0.0.1:*",
                    "http://localhost:*",
                ),
            )
            app = MapsDeliveryApp(delivery_store, config)
            server = create_server(app, host="127.0.0.1", port=0)
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                daemon=True,
                name="maps-delivery-smoke",
            )
            thread.start()
            try:
                pmtiles_path = f"/v1/maps/editions/{asset_id}/{edition}/{filename}"
                # Run full HTTP checks first.
                report = run_http_smoke(
                    server.base_url,
                    pmtiles_path=pmtiles_path,
                    origin=DEFAULT_ORIGIN,
                    manifest_path="/v1/maps/manifests/current.json",
                    immutable_manifest_path=f"/v1/maps/manifests/{edition}/manifest.json",
                    target_tile=target_tile,
                    expected_tile_sha256=expected_tile_sha,
                )

                # Isolate a fresh PMTiles partial-read measurement to prove exact S3 byte parity.
                deadline = time.monotonic() + 2.0
                while s3.metrics.bytes_downloaded < delivery_store.bytes_read and time.monotonic() < deadline:
                    time.sleep(0.005)
                s3_bytes_before = s3.metrics.bytes_downloaded
                store_bytes_before = delivery_store.bytes_read
                isolated_reader = PMTilesHttpReader(
                    f"{server.base_url}{pmtiles_path}",
                    origin=DEFAULT_ORIGIN,
                )
                tile_bytes, isolated_report = isolated_reader.read_tile(*target_tile)
                deadline = time.monotonic() + 2.0
                while s3.metrics.bytes_downloaded < delivery_store.bytes_read and time.monotonic() < deadline:
                    time.sleep(0.005)
                s3_bytes_delta = s3.metrics.bytes_downloaded - s3_bytes_before
                store_bytes_delta = delivery_store.bytes_read - store_bytes_before

                _assert(tile_bytes is not None, "Isolated PMTiles tile read failed")
                _assert(
                    isolated_report.tile_sha256 == expected_tile_sha,
                    "Isolated PMTiles tile SHA-256 mismatch",
                )
                _assert(
                    isolated_report.archive_size_bytes > 500_000,
                    f"Expected fixture > 500 KiB, got {isolated_report.archive_size_bytes}",
                )
                _assert(
                    isolated_report.wire_bytes_transferred
                    < 0.08 * isolated_report.archive_size_bytes,
                    f"Expected < 8% archive transfer, got {isolated_report.wire_bytes_transferred} / "
                    f"{isolated_report.archive_size_bytes}",
                )
                _assert(
                    s3_bytes_delta == isolated_report.wire_bytes_transferred,
                    f"S3 backend downloaded {s3_bytes_delta} != wire {isolated_report.wire_bytes_transferred}",
                )
                _assert(
                    store_bytes_delta == isolated_report.wire_bytes_transferred,
                    f"ScopedObjectStore read {store_bytes_delta} != wire {isolated_report.wire_bytes_transferred}",
                )

                report["mode"] = "offline"
                report["isolated_partial_read_proof"] = {
                    **isolated_report.to_dict(),
                    "backend_s3_bytes_downloaded": s3_bytes_delta,
                    "scoped_store_bytes_read": store_bytes_delta,
                    "zero_full_buffering_verified": (
                        s3_bytes_delta == isolated_report.wire_bytes_transferred
                    ),
                }
                return report
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5.0)


def _parse_tile_arg(value: str) -> tuple[int, int, int]:
    parts = [p.strip() for p in value.split(",")]
    if len(parts) != 3 or not all(p.isascii() and p.isdigit() for p in parts):
        raise argparse.ArgumentTypeError(f"Expected z,x,y tile coordinate, got {value!r}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline or live HTTPS smoke suite for V5 map HTTP Range & CORS delivery (#190)."
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Live delivery base URL (e.g. https://maps-delivery.up.railway.app). Omit for offline self-contained mode.",
    )
    parser.add_argument(
        "--pmtiles-path",
        default="/v1/maps/editions/basemap.fixture/2026-12-15.1/provincetown.pmtiles",
        help="PMTiles HTTP path to verify in --base-url mode.",
    )
    parser.add_argument(
        "--manifest-path",
        default="/v1/maps/manifests/current.json",
        help="Current manifest pointer path (empty string to skip in live mode).",
    )
    parser.add_argument(
        "--manifest-edition",
        default=None,
        help="Optional immutable edition (YYYY-MM-DD.N) to verify at /v1/maps/manifests/<edition>/manifest.json.",
    )
    parser.add_argument(
        "--immutable-manifest-path",
        default=None,
        help="Optional immutable edition manifest path to verify in live mode.",
    )
    parser.add_argument(
        "--origin",
        default=DEFAULT_ORIGIN,
        help=f"Allowed Origin header to test CORS with (default: {DEFAULT_ORIGIN}).",
    )
    parser.add_argument(
        "--tile",
        type=_parse_tile_arg,
        default=DEFAULT_TILE,
        help="Target z,x,y tile coordinate for PMTiles partial-read proof (default: 12,1249,1519).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP request timeout in seconds.",
    )
    args = parser.parse_args(argv)

    if args.base_url:
        result = run_http_smoke(
            args.base_url,
            pmtiles_path=args.pmtiles_path,
            origin=args.origin,
            manifest_path=args.manifest_path or None,
            immutable_manifest_path=args.immutable_manifest_path,
            manifest_edition=args.manifest_edition,
            target_tile=args.tile,
            timeout=args.timeout,
        )
        result["mode"] = "live"
    else:
        result = run_offline_smoke()

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
