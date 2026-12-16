"""Comprehensive tests for V5 map HTTP Range & CORS delivery service and PMTiles v3 codec (#190)."""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from maps.server.app import MapsDeliveryApp
from maps.server.config import (
    DEVELOPMENT_DEFAULT_ORIGINS,
    PRODUCTION_DEFAULT_ORIGINS,
    DeliveryConfig,
    build_published_store_from_env,
)
from maps.server.cors import (
    ALLOW_HEADERS,
    ALLOW_METHODS,
    EXPOSE_HEADERS,
    PREFLIGHT_MAX_AGE,
    CorsPolicy,
    parse_origin,
)
from maps.server.http_server import MapsDeliveryHTTPServer, create_server
from maps.server.paths import (
    AssetRoute,
    ForbiddenRoute,
    HealthRoute,
    NotFoundRoute,
    resolve_route,
)
from maps.server.pmtiles import (
    HEADER_FORMAT,
    HEADER_SIZE,
    Compression,
    DirectoryEntry,
    PMTilesError,
    PMTilesHeader,
    PMTilesHttpReader,
    TileType,
    build_pmtiles_v3,
    build_provincetown_fixture_pmtiles,
    decode_directory,
    encode_directory,
    find_tile_entry,
    tileid_to_zxy,
    zxy_to_tileid,
)
from maps.server.ranges import (
    InvalidRangeError,
    format_http_date,
    if_range_allows_range,
    matches_if_none_match,
    normalize_strong_etag,
    parse_single_byte_range,
)
from maps.storage.errors import StorageConfigurationError, StoragePermissionError
from maps.storage.fs_store import FilesystemObjectStore
from maps.storage.keys import (
    BucketZone,
    published_current_pointer_key,
    published_edition_key,
    published_manifest_key,
)
from maps.storage.local_s3 import LocalS3V4Server
from maps.storage.policy import BucketConfig, PrincipalRole
from maps.storage.s3v4 import S3V4Client
from maps.storage.store import ScopedObjectStore

REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_ORIGIN = "https://town-of-provincetown.github.io"


class _MemoryLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _http_request(
    host: str,
    port: int,
    method: str,
    raw_target: str,
    headers: list[tuple[str, str]] | dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Low-level HTTP/1.1 client preserving raw targets (no '..' normalization) and duplicate headers."""
    conn = http.client.HTTPConnection(host, port, timeout=10.0)
    try:
        conn.putrequest(method, raw_target, skip_accept_encoding=True)
        items = (
            list(headers.items())
            if isinstance(headers, dict)
            else list(headers or ())
        )
        has_conn = False
        for name, value in items:
            if name.lower() == "connection":
                has_conn = True
            conn.putheader(name, value)
        if not has_conn:
            conn.putheader("Connection", "close")
        conn.endheaders()
        resp = conn.getresponse()
        try:
            body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, body
        finally:
            resp.close()
    finally:
        conn.close()


def _raw_tcp_exchange(
    host: str,
    port: int,
    wire_bytes: bytes,
    *,
    shutdown_write: bool = False,
) -> tuple[str, dict[str, str], bytes]:
    """Send raw wire bytes over TCP without http.client normalization and parse the HTTP reply."""
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)
        sock.sendall(wire_bytes)
        if shutdown_write:
            sock.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    raw_resp = b"".join(chunks)
    head_bytes, sep, body = raw_resp.partition(b"\r\n\r\n")
    if not sep:
        return "", {}, raw_resp
    lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_line = lines[0] if lines else ""
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            lk = k.strip().lower()
            lv = v.strip()
            headers[lk] = f"{headers[lk]}, {lv}" if lk in headers else lv
    return status_line, headers, body


# =============================================================================
# 1. Configuration & Role/Zone Isolation Tests
# =============================================================================


class DeliveryConfigTests(unittest.TestCase):
    def test_production_vs_development_cors_defaults(self) -> None:
        dev_cfg = DeliveryConfig.from_env({"MAPS_ENV": "development"})
        self.assertEqual(dev_cfg.allowed_origins, DEVELOPMENT_DEFAULT_ORIGINS)
        self.assertEqual(dev_cfg.port, 8080)
        self.assertEqual(dev_cfg.host, "0.0.0.0")

        prod_cfg = DeliveryConfig.from_env({"MAPS_ENV": "production"})
        self.assertEqual(prod_cfg.allowed_origins, PRODUCTION_DEFAULT_ORIGINS)

    def test_allowed_origins_env_and_fallback(self) -> None:
        cfg_primary = DeliveryConfig.from_env(
            {
                "MAPS_ALLOWED_ORIGINS": "https://maps.provincetown-ma.gov, http://localhost:*",
                "MAPS_CORS_ALLOWED_ORIGINS": "https://ignored.example",
            }
        )
        self.assertEqual(
            cfg_primary.allowed_origins,
            ("https://maps.provincetown-ma.gov", "http://localhost:*"),
        )

        cfg_fallback = DeliveryConfig.from_env(
            {"MAPS_CORS_ALLOWED_ORIGINS": "*"}
        )
        self.assertEqual(cfg_fallback.allowed_origins, ("*",))

    def test_rejects_local_published_dir_in_production(self) -> None:
        with self.assertRaises(StorageConfigurationError):
            DeliveryConfig.from_env(
                {
                    "MAPS_ENV": "production",
                    "MAPS_LOCAL_PUBLISHED_DIR": "/tmp/published",
                }
            )

    def test_rejects_invalid_port_and_timeout(self) -> None:
        huge_digits = "9" * 5000
        for bad_port in ("0", "65536", "-1", "abc", "٨٠٨٠", "8080.0", huge_digits):
            with self.subTest(bad_port=bad_port[:32]):
                with self.assertRaises(StorageConfigurationError):
                    DeliveryConfig.from_env({"PORT": bad_port})

        for bad_chunk in ("0", "512", "-1", "abc", "١٦٣٨٤", huge_digits):
            with self.subTest(bad_chunk=bad_chunk[:32]):
                with self.assertRaises(StorageConfigurationError):
                    DeliveryConfig.from_env({"MAPS_CHUNK_SIZE": bad_chunk})

        for bad_timeout in ("0", "-1", "nan", "inf", "-inf", "fast"):
            with self.subTest(bad_timeout=bad_timeout):
                with self.assertRaises(StorageConfigurationError):
                    DeliveryConfig.from_env({"MAPS_SOCKET_TIMEOUT_SECONDS": bad_timeout})

        with self.assertRaises(StorageConfigurationError):
            DeliveryConfig.from_env({"MAPS_ALLOWED_ORIGINS": "https://bad.example/path"})

    def test_build_store_rejects_candidate_and_restricted_vars_even_in_local_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = DeliveryConfig.from_env(
                {"MAPS_ENV": "development", "MAPS_LOCAL_PUBLISHED_DIR": tmp}
            )
            for leaked_key in (
                "MAPS_CANDIDATES_BUCKET",
                "MAPS_CANDIDATES_ACCESS_KEY_ID",
                "MAPS_RESTRICTED_BUCKET",
                "MAPS_RESTRICTED_SECRET_ACCESS_KEY",
            ):
                with self.subTest(leaked_key=leaked_key):
                    with self.assertRaises(StorageConfigurationError):
                        build_published_store_from_env(cfg, {leaked_key: ""})

            store = build_published_store_from_env(cfg, {})
            self.assertIs(store.role, PrincipalRole.DELIVERY)
            self.assertIs(store.zone, BucketZone.PUBLISHED)

    def test_build_store_rejects_rw_fallback_and_accepts_ro_creds(self) -> None:
        cfg = DeliveryConfig.from_env({"MAPS_ENV": "production"})
        with self.assertRaises(StorageConfigurationError):
            build_published_store_from_env(
                cfg,
                {
                    "ENDPOINT": "https://t3.storageapi.dev",
                    "BUCKET": "map-published-prod",
                    "ACCESS_KEY_ID": "rw_key_1",
                    "SECRET_ACCESS_KEY": "rw_secret_1",
                },
            )

        store = build_published_store_from_env(
            cfg,
            {
                "ENDPOINT": "https://t3.storageapi.dev",
                "BUCKET": "map-published-prod",
                "REGION": "auto",
                "READ_ONLY_ACCESS_KEY_ID": "ro_key_1",
                "READ_ONLY_SECRET_ACCESS_KEY": "ro_secret_1",
            },
        )
        self.assertIs(store.role, PrincipalRole.DELIVERY)
        self.assertIs(store.zone, BucketZone.PUBLISHED)

    def test_app_rejects_non_delivery_role_or_non_published_zone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = DeliveryConfig()
            fs_pub = FilesystemObjectStore(Path(tmp) / "pub", zone=BucketZone.PUBLISHED)
            fs_cand = FilesystemObjectStore(Path(tmp) / "cand", zone=BucketZone.CANDIDATES)
            fs_rest = FilesystemObjectStore(Path(tmp) / "rest", zone=BucketZone.RESTRICTED)

            with self.assertRaises(StorageConfigurationError):
                MapsDeliveryApp(fs_pub, cfg)  # type: ignore[arg-type]

            builder_pub = ScopedObjectStore(
                fs_pub, role=PrincipalRole.BUILDER, zone=BucketZone.PUBLISHED
            )
            with self.assertRaises(StoragePermissionError):
                MapsDeliveryApp(builder_pub, cfg)

            steward_pub = ScopedObjectStore(
                fs_pub, role=PrincipalRole.STEWARD, zone=BucketZone.PUBLISHED
            )
            with self.assertRaises(StoragePermissionError):
                MapsDeliveryApp(steward_pub, cfg)

            delivery_cand = ScopedObjectStore(
                fs_cand, role=PrincipalRole.DELIVERY, zone=BucketZone.CANDIDATES
            )
            with self.assertRaises(StoragePermissionError):
                MapsDeliveryApp(delivery_cand, cfg)

            delivery_rest = ScopedObjectStore(
                fs_rest, role=PrincipalRole.DELIVERY, zone=BucketZone.RESTRICTED
            )
            with self.assertRaises(StoragePermissionError):
                MapsDeliveryApp(delivery_rest, cfg)


# =============================================================================
# 2. RFC 9110 Range, ETag, If-None-Match & If-Range Unit Tests
# =============================================================================


class RangesUnitTests(unittest.TestCase):
    def test_valid_single_byte_ranges(self) -> None:
        r1 = parse_single_byte_range("bytes=0-9", 100)
        self.assertEqual((r1.start, r1.end, r1.length), (0, 9, 10))
        self.assertEqual(r1.content_range, "bytes 0-9/100")

        r_single = parse_single_byte_range("bytes=0-0", 100)
        self.assertEqual((r_single.start, r_single.end, r_single.length), (0, 0, 1))

        # Clamping end >= size (critical for pmtiles.js 16 KiB probe on <16 KiB archives)
        r_clamp = parse_single_byte_range("bytes=0-16383", 2048)
        self.assertEqual((r_clamp.start, r_clamp.end, r_clamp.length), (0, 2047, 2048))
        self.assertEqual(r_clamp.content_range, "bytes 0-2047/2048")

        r_open = parse_single_byte_range("bytes=90-", 100)
        self.assertEqual((r_open.start, r_open.end, r_open.length), (90, 99, 10))

        r_suffix = parse_single_byte_range("bytes=-10", 100)
        self.assertEqual((r_suffix.start, r_suffix.end, r_suffix.length), (90, 99, 10))

        r_big_suffix = parse_single_byte_range("bytes=-500", 100)
        self.assertEqual((r_big_suffix.start, r_big_suffix.end, r_big_suffix.length), (0, 99, 100))

        r_upper = parse_single_byte_range("BYTES=5-15", 100)
        self.assertEqual((r_upper.start, r_upper.end, r_upper.length), (5, 15, 11))

    def test_invalid_unsatisfiable_and_unicode_ranges(self) -> None:
        bad_cases = [
            ("bytes=0-10, 20-30", 100),
            ("bytes=100-105", 100),
            ("bytes=100-", 100),
            ("bytes=50-10", 100),
            ("bytes=-0", 100),
            ("bytes=-00", 100),
            ("items=0-5", 100),
            ("bytes=", 100),
            ("bytes=-", 100),
            ("bytes=5", 100),
            ("bytes=+1-3", 100),
            ("bytes=1-2-3", 100),
            ("bytes=abc-def", 100),
            ("bytes=٠-٩", 100),  # Arabic-Indic Unicode digits MUST be rejected
            ("bytes=²-⁵", 100),  # Superscript Unicode digits MUST be rejected
            ("bytes=0-" + ("9" * 5000), 100),  # >4300-digit bound must raise InvalidRangeError (F1)
            ("bytes=" + ("9" * 5000) + "-", 100),
            ("bytes=-" + ("9" * 5000), 100),
            ("bytes=0-0", 0),
            ("bytes=0-", 0),
            ("bytes=-1", 0),
        ]
        for header, size in bad_cases:
            with self.subTest(header=header[:40], size=size):
                with self.assertRaises(InvalidRangeError) as ctx:
                    parse_single_byte_range(header, size)
                self.assertEqual(ctx.exception.total, size)

    def test_normalize_strong_etag(self) -> None:
        self.assertEqual(normalize_strong_etag("abc123"), '"abc123"')
        self.assertEqual(normalize_strong_etag('"abc123"'), '"abc123"')
        self.assertEqual(normalize_strong_etag('W/"abc123"'), '"abc123"')
        self.assertEqual(normalize_strong_etag('w/"abc123"'), '"abc123"')

        for bad in ("", "   ", '""', '"unbalanced', 'a"b', '"line\r\nbreak"', '"nul\x00"'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_strong_etag(bad)

    def test_matches_if_none_match_rfc9110(self) -> None:
        etag = '"abc123"'
        self.assertTrue(matches_if_none_match("*", etag))
        self.assertTrue(matches_if_none_match("  *  ", etag))
        self.assertTrue(matches_if_none_match('"abc123"', etag))
        self.assertTrue(matches_if_none_match('W/"abc123"', etag))
        self.assertTrue(matches_if_none_match('"old", W/"abc123"', etag))
        self.assertTrue(matches_if_none_match('"a,b", W/"c"', '"a,b"'))
        self.assertTrue(matches_if_none_match('"a,b", W/"c"', '"c"'))
        self.assertTrue(matches_if_none_match('"abc123"', 'W/"abc123"'))

        # Strict RFC 9110 §13.1.2 rejections
        self.assertFalse(matches_if_none_match('"wrong", *', etag))
        self.assertFalse(matches_if_none_match('*, "abc123"', etag))
        self.assertFalse(matches_if_none_match("abc123", etag))  # unquoted
        self.assertFalse(matches_if_none_match('w/"abc123"', etag))  # lowercase w/
        self.assertFalse(matches_if_none_match('"abc123', etag))  # unbalanced quote
        self.assertFalse(matches_if_none_match(None, etag))
        self.assertFalse(matches_if_none_match("", etag))

    def test_if_range_strong_etag_and_http_date(self) -> None:
        etag = '"deadbeef"'
        lm_dt = datetime(2026, 12, 15, 12, 30, 45, 789000, tzinfo=timezone.utc)
        lm_str = format_http_date(lm_dt)

        self.assertTrue(if_range_allows_range(None, etag, lm_dt))
        self.assertFalse(if_range_allows_range("", etag, lm_dt))
        self.assertFalse(if_range_allows_range("   ", etag, lm_dt))
        self.assertTrue(if_range_allows_range('"deadbeef"', etag, lm_dt))
        self.assertFalse(if_range_allows_range('"other"', etag, lm_dt))
        self.assertFalse(if_range_allows_range('W/"deadbeef"', etag, lm_dt))
        self.assertFalse(if_range_allows_range('w/"deadbeef"', etag, lm_dt))
        self.assertFalse(if_range_allows_range('"deadbeef"', 'W/"deadbeef"', lm_dt))
        self.assertFalse(if_range_allows_range('"deadbeef", "other"', etag, lm_dt))

        self.assertTrue(if_range_allows_range(lm_str, etag, lm_dt))
        self.assertTrue(if_range_allows_range(lm_str, etag, lm_str))
        earlier = format_http_date(lm_dt - timedelta(seconds=1))
        self.assertFalse(if_range_allows_range(earlier, etag, lm_dt))
        self.assertFalse(if_range_allows_range("not-a-date", etag, lm_dt))
        self.assertFalse(
            if_range_allows_range(lm_str, etag, datetime(2026, 12, 15, 12, 30, 45))
        )


# =============================================================================
# 3. CORS Policy Unit Tests
# =============================================================================


class CorsPolicyUnitTests(unittest.TestCase):
    def test_exact_and_port_wildcard_matching_and_spoof_rejection(self) -> None:
        policy = CorsPolicy(DEVELOPMENT_DEFAULT_ORIGINS)
        self.assertFalse(policy.wildcard)

        self.assertTrue(policy.is_origin_allowed("https://town-of-provincetown.github.io"))
        self.assertTrue(policy.is_origin_allowed("https://town-of-provincetown.github.io:443"))
        self.assertTrue(policy.is_origin_allowed("http://127.0.0.1:4173"))
        self.assertTrue(policy.is_origin_allowed("http://127.0.0.1"))
        self.assertTrue(policy.is_origin_allowed("http://localhost:5173"))

        # Strict spoof & malformed rejections
        for bad_origin in (
            "http://town-of-provincetown.github.io",
            "https://town-of-provincetown.github.io:8443",
            "https://town-of-provincetown.github.io.evil.com",
            "http://localhost.evil.com",
            "http://localhost.evil.com:8080",
            "http://127.0.0.1.evil.com:8080",
            "https://localhost:5173",
            "null",
            "https://town-of-provincetown.github.io/",
            "https://town-of-provincetown.github.io/path",
            "https://user@town-of-provincetown.github.io",
            "https://town-of-provincetown.github.io\r\nX-Inject: 1",
            "http://localhost:0",
            "http://localhost:70000",
        ):
            with self.subTest(bad_origin=bad_origin):
                self.assertFalse(policy.is_origin_allowed(bad_origin))

        self.assertIsNone(parse_origin("null"))
        self.assertIsNone(parse_origin("http://localhost:08080"))

    def test_headers_vary_and_no_credentials(self) -> None:
        policy = CorsPolicy(PRODUCTION_DEFAULT_ORIGINS)

        allowed_hdrs = dict(policy.response_headers(ALLOWED_ORIGIN, is_preflight=True))
        self.assertEqual(allowed_hdrs["Access-Control-Allow-Origin"], ALLOWED_ORIGIN)
        self.assertEqual(allowed_hdrs["Access-Control-Allow-Methods"], ALLOW_METHODS)
        self.assertEqual(allowed_hdrs["Access-Control-Allow-Headers"], ALLOW_HEADERS)
        self.assertEqual(allowed_hdrs["Access-Control-Expose-Headers"], EXPOSE_HEADERS)
        self.assertEqual(allowed_hdrs["Access-Control-Max-Age"], PREFLIGHT_MAX_AGE)
        self.assertEqual(allowed_hdrs["Vary"], "Origin")
        self.assertNotIn("Access-Control-Allow-Credentials", allowed_hdrs)

        denied_hdrs = dict(policy.response_headers("https://evil.example"))
        self.assertNotIn("Access-Control-Allow-Origin", denied_hdrs)
        self.assertEqual(denied_hdrs["Vary"], "Origin")

        absent_hdrs = dict(policy.response_headers(None))
        self.assertNotIn("Access-Control-Allow-Origin", absent_hdrs)
        self.assertEqual(absent_hdrs["Vary"], "Origin")

        forbidden_hdrs = dict(policy.response_headers(ALLOWED_ORIGIN, forbidden=True))
        self.assertNotIn("Access-Control-Allow-Origin", forbidden_hdrs)
        self.assertEqual(forbidden_hdrs["Vary"], "Origin")

    def test_wildcard_mode_and_invalid_rules(self) -> None:
        wild = CorsPolicy(("*",))
        self.assertTrue(wild.wildcard)
        hdrs = dict(wild.response_headers("https://any.example", is_preflight=True))
        self.assertEqual(hdrs["Access-Control-Allow-Origin"], "*")
        self.assertNotIn("Access-Control-Allow-Credentials", hdrs)

        with self.assertRaises(ValueError):
            CorsPolicy(("*", ALLOWED_ORIGIN))
        with self.assertRaises(ValueError):
            CorsPolicy(("https://*.evil.com",))
        with self.assertRaises(ValueError):
            CorsPolicy(("null",))


# =============================================================================
# 4. Path Normalization & Traversal Denial Unit Tests
# =============================================================================


class PathsUnitTests(unittest.TestCase):
    def test_valid_routes(self) -> None:
        self.assertIsInstance(resolve_route("/healthz"), HealthRoute)
        self.assertIsInstance(resolve_route("/healthz?probe=1"), HealthRoute)

        ed = resolve_route("/v1/maps/editions/basemap.global/2026-12-15.1/global.pmtiles")
        self.assertIsInstance(ed, AssetRoute)
        assert isinstance(ed, AssetRoute)
        self.assertEqual(ed.key, "editions/basemap.global/2026-12-15.1/global.pmtiles")
        self.assertEqual(ed.content_type, "application/vnd.pmtiles")
        self.assertEqual(ed.cache_control, "public, max-age=31536000, immutable")

        mf = resolve_route("/v1/maps/manifests/2026-12-15.1/manifest.json")
        self.assertIsInstance(mf, AssetRoute)
        assert isinstance(mf, AssetRoute)
        self.assertEqual(mf.key, "manifests/2026-12-15.1/manifest.json")
        self.assertEqual(mf.content_type, "application/json")
        self.assertEqual(mf.cache_control, "public, max-age=31536000, immutable")

        cur = resolve_route("/v1/maps/manifests/current.json")
        self.assertIsInstance(cur, AssetRoute)
        assert isinstance(cur, AssetRoute)
        self.assertEqual(cur.key, "manifests/current.json")
        self.assertEqual(cur.content_type, "application/json")
        self.assertEqual(cur.cache_control, "public, max-age=60")

    def test_forbidden_paths_return_403_decision(self) -> None:
        forbidden_targets = (
            "/",
            "/v1",
            "/v1/",
            "/v1/maps",
            "/v1/maps/",
            "/v1/maps/editions",
            "/v1/maps/editions/",
            "/v1/maps/editions/basemap.global",
            "/v1/maps/editions/basemap.global/",
            "/v1/maps/editions/basemap.global/2026-12-15.1",
            "/v1/maps/editions/basemap.global/2026-12-15.1/",
            "/v1/maps/editions/basemap.global/2026-12-15.1/global.pmtiles/",
            "/v1/maps/manifests",
            "/v1/maps/manifests/",
            "/v1/maps/manifests/2026-12-15.1",
            "/v1/maps/manifests/2026-12-15.1/",
            "/v1/maps/manifests/current.json/",
            "/v1/maps/editions/../../etc/passwd",
            "/v1/maps/editions/./basemap/2026-12-15.1/a.pmtiles",
            "/v1/maps/editions/%2e%2e/secret",
            "/v1/maps/editions/a/2026-12-15.1/foo%2fbar.pmtiles",
            "/v1/maps/editions/a/2026-12-15.1/foo%5cbar.pmtiles",
            "/v1/maps/editions/a/2026-12-15.1/foo\\bar.pmtiles",
            "/v1/maps/editions//a/2026-12-15.1/a.pmtiles",
            "/v1/maps/editions/a/2026-12-15.1/a\x00.pmtiles",
            "/v1/maps/editions/a/2026-12-15.1/a\r\n.pmtiles",
            "/v1/maps/candidates/builds/b1/x.pmtiles",
            "/v1/maps/candidate/x",
            "/v1/maps/map-candidates/x",
            "/v1/maps/restricted/originals/ccs/2026-12-15.1/bathy.tif",
            "/v1/maps/map-restricted/x",
            "/v1/maps/private/secrets.json",
            "/v1/maps/internal/status",
            "/v1/maps/editions/a/2026-12-15.1/._meta",
            "/.git/HEAD",
            "/.env",
            "/v1/maps/buckets",
        )
        for target in forbidden_targets:
            with self.subTest(target=target):
                self.assertIsInstance(resolve_route(target), ForbiddenRoute)

    def test_unknown_non_forbidden_paths_return_404_decision(self) -> None:
        for target in (
            "/favicon.ico",
            "/v2/maps/editions/a/2026-12-15.1/a.pmtiles",
            "/v1/maps/editions/a/2026-02-30.1/a.pmtiles",
            "/v1/maps/manifests/history/2026-12-15.1.json",
            "/v1/maps/manifests/2026-12-15.1/other.json",
        ):
            with self.subTest(target=target):
                self.assertIsInstance(resolve_route(target), NotFoundRoute)


# =============================================================================
# 5. Spec-Exact PMTiles v3 Codec Unit Tests
# =============================================================================


class PMTilesCodecUnitTests(unittest.TestCase):
    def test_header_struct_size_and_roundtrip(self) -> None:
        self.assertEqual(struct.calcsize(HEADER_FORMAT), 127)
        self.assertEqual(HEADER_SIZE, 127)

        header = PMTilesHeader(
            root_dir_offset=127,
            root_dir_length=512,
            metadata_offset=639,
            metadata_length=256,
            leaf_dirs_offset=0,
            leaf_dirs_length=0,
            tile_data_offset=895,
            tile_data_length=4096,
            addressed_tiles_count=10,
            tile_entries_count=10,
            tile_contents_count=10,
            clustered=True,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
            tile_type=TileType.MVT,
            min_zoom=0,
            max_zoom=14,
            min_lon_e7=-702500000,
            min_lat_e7=420000000,
            max_lon_e7=-701000000,
            max_lat_e7=421000000,
            center_zoom=12,
            center_lon_e7=-701840000,
            center_lat_e7=420500000,
        )
        packed = header.pack()
        self.assertEqual(len(packed), 127)
        self.assertEqual(packed[:8], b"PMTiles\x03")
        unpacked = PMTilesHeader.unpack(packed)
        self.assertEqual(unpacked, header)
        self.assertEqual(unpacked.bounds, (-70.25, 42.0, -70.1, 42.1))
        self.assertEqual(unpacked.center, (-70.184, 42.05, 12))

    def test_verified_hilbert_vectors_roundtrip(self) -> None:
        vectors = [
            ((0, 0, 0), 0),
            ((1, 0, 0), 1),
            ((1, 0, 1), 2),
            ((1, 1, 1), 3),
            ((1, 1, 0), 4),
            ((2, 0, 0), 5),
            ((12, 3423, 1763), 19078479),
            # Provincetown Harbor (-70.184, 42.050)
            ((6, 19, 23), 1903),
            ((10, 312, 379), 487396),
            ((12, 1249, 1519), 7798353),
            ((14, 4997, 6078), 124773660),
        ]
        for (z, x, y), expected_id in vectors:
            with self.subTest(zxy=(z, x, y), expected_id=expected_id):
                self.assertEqual(zxy_to_tileid(z, x, y), expected_id)
                self.assertEqual(tileid_to_zxy(expected_id), (z, x, y))

    def test_directory_columnar_codec_contiguous_offsets_and_rle(self) -> None:
        entries = [
            DirectoryEntry(tile_id=0, offset=0, length=100, run_length=1),
            # Contiguous offset (0 + 100 == 100) encoded as varint(0)
            DirectoryEntry(tile_id=1, offset=100, length=50, run_length=3),
            # Non-contiguous offset encoded as offset + 1
            DirectoryEntry(tile_id=10, offset=500, length=25, run_length=0),
        ]
        raw = encode_directory(entries, compression=Compression.NONE)
        # Last offset column: [offset(0)+1=1, contiguous=0, offset(500)+1=501]
        self.assertEqual(decode_directory(raw, compression=Compression.NONE), entries)

        gz = encode_directory(entries, compression=Compression.GZIP)
        self.assertEqual(decode_directory(gz, compression=Compression.GZIP), entries)

        self.assertEqual(find_tile_entry(entries, 0), entries[0])
        self.assertEqual(find_tile_entry(entries, 2), entries[1])  # inside RLE [1..3]
        self.assertEqual(find_tile_entry(entries, 3), entries[1])
        self.assertIsNone(find_tile_entry(entries, 4))
        self.assertEqual(find_tile_entry(entries, 15), entries[2])  # leaf entry

    def test_provincetown_fixture_is_deterministic_and_leaf_builder_valid(self) -> None:
        a1, t1 = build_provincetown_fixture_pmtiles(extra_tiles=40, tile_payload_bytes=16384)
        a2, t2 = build_provincetown_fixture_pmtiles(extra_tiles=40, tile_payload_bytes=16384)
        self.assertEqual(a1, a2)
        self.assertEqual(t1[(12, 1249, 1519)], t2[(12, 1249, 1519)])
        self.assertGreater(len(a1), 500_000)

        # Leaf-directory build produces leaf_dirs_length > 0
        leaf_archive = build_pmtiles_v3(
            t1,
            metadata={"vector_layers": [{"id": "leaf_test"}]},
            force_leaf_threshold=8,
        )
        hdr = PMTilesHeader.unpack(leaf_archive)
        self.assertGreater(hdr.leaf_dirs_offset, 0)
        self.assertGreater(hdr.leaf_dirs_length, 0)


# =============================================================================
# 6. Full Live HTTP Integration Tests (LocalS3V4Server RO + FilesystemObjectStore)
# =============================================================================


class MapsDeliveryHttpIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="maps_delivery_test_")
        self.tmp_path = Path(self._tmp.name)

        # 1. Start authenticating LocalS3V4Server with 3 isolated buckets and RO delivery principal
        self.s3 = LocalS3V4Server(self.tmp_path / "s3", host="127.0.0.1", port=0, region="auto")
        self.s3.add_bucket("map-published", zone=BucketZone.PUBLISHED)
        self.s3.add_bucket("map-candidates", zone=BucketZone.CANDIDATES)
        self.s3.add_bucket("map-restricted", zone=BucketZone.RESTRICTED)

        self.builder_ak, self.builder_sk = "test_builder_ak", "test_builder_sk_secret"
        self.delivery_ak, self.delivery_sk = "test_delivery_ro_ak", "test_delivery_ro_sk_secret"
        self.s3.add_principal(
            self.builder_ak,
            self.builder_sk,
            {
                "map-published": ("HeadObject", "GetObject", "PutObject", "ListBucket"),
                "map-candidates": ("HeadObject", "GetObject", "PutObject", "DeleteObject", "ListBucket"),
            },
        )
        self.s3.add_principal(
            self.delivery_ak,
            self.delivery_sk,
            {"map-published": ("HeadObject", "GetObject")},
        )
        self.s3.start()

        self.builder_store = ScopedObjectStore(
            S3V4Client(
                BucketConfig(
                    zone=BucketZone.PUBLISHED,
                    bucket="map-published",
                    endpoint=self.s3.url,
                    access_key_id=self.builder_ak,
                    secret_access_key=self.builder_sk,
                    region="auto",
                    addressing_style="path",
                )
            ),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.PUBLISHED,
        )

        # Upload sample assets (bytes, zero-byte, manifest, current, large/tiny/leaf PMTiles)
        self.sample_key = published_edition_key("sample.layer", "2026-12-15.1", "payload.bin")
        self.sample_bytes = bytes(range(256)) * 4  # 1024 bytes
        self.sample_meta = self.builder_store.put_immutable(
            self.sample_key, self.sample_bytes, content_type="application/octet-stream"
        )

        self.empty_key = published_edition_key("empty.layer", "2026-12-15.1", "empty.bin")
        self.builder_store.put_immutable(
            self.empty_key, b"", content_type="application/octet-stream"
        )

        self.manifest_key = published_manifest_key("2026-12-15.1")
        self.manifest_bytes = json.dumps({"edition": "2026-12-15.1", "schema_version": 1}).encode()
        self.builder_store.put_immutable(
            self.manifest_key, self.manifest_bytes, content_type="application/json"
        )

        self.current_key = published_current_pointer_key()
        self.current_bytes = json.dumps({"active_edition": "2026-12-15.1"}).encode()
        self.builder_store.put_object(
            self.current_key, self.current_bytes, content_type="application/json"
        )

        # Large ~722 KiB Provincetown PMTiles fixture
        self.pmtiles_bytes, self.pmtiles_tiles = build_provincetown_fixture_pmtiles(
            extra_tiles=40, tile_payload_bytes=16384
        )
        self.pmtiles_key = published_edition_key(
            "basemap.fixture", "2026-12-15.1", "provincetown.pmtiles"
        )
        self.pmtiles_meta = self.builder_store.put_immutable(
            self.pmtiles_key, self.pmtiles_bytes, content_type="application/vnd.pmtiles"
        )

        # Tiny < 16 KiB PMTiles fixture
        self.tiny_tiles = {
            (0, 0, 0): b"tiny-world-tile",
            (12, 1249, 1519): b"tiny-provincetown-harbor-tile",
        }
        self.tiny_pmtiles = build_pmtiles_v3(
            self.tiny_tiles,
            metadata={"vector_layers": [{"id": "tiny"}]},
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        self.assertLess(len(self.tiny_pmtiles), 16384)
        self.tiny_key = published_edition_key(
            "basemap.tiny", "2026-12-15.1", "tiny.pmtiles"
        )
        self.builder_store.put_immutable(
            self.tiny_key, self.tiny_pmtiles, content_type="application/vnd.pmtiles"
        )

        # Leaf-directory PMTiles fixture with metadata > 16 KiB so leaf dir sits past initial probe
        # (forces a genuine 3rd HTTP 206 Range request to fetch the leaf directory!)
        pad_desc = hashlib.shake_256(b"leaf-metadata-pad").digest(18000).hex()
        self.leaf_pmtiles = build_pmtiles_v3(
            self.pmtiles_tiles,
            metadata={
                "name": "Leaf Directory Fixture",
                "padding": pad_desc,
                "vector_layers": [{"id": "leaf_fixture"}],
            },
            force_leaf_threshold=6,
        )
        leaf_hdr = PMTilesHeader.unpack(self.leaf_pmtiles)
        self.assertGreater(leaf_hdr.leaf_dirs_offset, 16384)
        self.leaf_key = published_edition_key(
            "basemap.leaf", "2026-12-15.1", "leaf.pmtiles"
        )
        self.builder_store.put_immutable(
            self.leaf_key, self.leaf_pmtiles, content_type="application/vnd.pmtiles"
        )

        # Start delivery HTTP server backed by RO S3V4Client
        self.delivery_store = ScopedObjectStore(
            S3V4Client(
                BucketConfig(
                    zone=BucketZone.PUBLISHED,
                    bucket="map-published",
                    endpoint=self.s3.url,
                    access_key_id=self.delivery_ak,
                    secret_access_key=self.delivery_sk,
                    region="auto",
                    addressing_style="path",
                )
            ),
            role=PrincipalRole.DELIVERY,
            zone=BucketZone.PUBLISHED,
        )
        self.log_handler = _MemoryLogHandler()
        self.logger = logging.getLogger(f"maps.delivery.test.{id(self)}")
        self.logger.handlers = [self.log_handler]
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False

        self.config = DeliveryConfig(
            host="127.0.0.1",
            port=8080,
            env="development",
            allowed_origins=DEVELOPMENT_DEFAULT_ORIGINS,
            chunk_size=16384,
        )
        self.app = MapsDeliveryApp(self.delivery_store, self.config, logger=self.logger)
        self.server: MapsDeliveryHTTPServer = create_server(self.app, host="127.0.0.1", port=0)
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5.0)
        self.s3.stop()
        self._tmp.cleanup()

    def test_healthz_get_head_and_security_headers(self) -> None:
        st, hdrs, body = _http_request(self.server.bound_host, self.server.bound_port, "GET", "/healthz")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body), {"status": "ok", "service": "maps-delivery"})
        self.assertEqual(hdrs["cache-control"], "no-store")
        self.assertEqual(hdrs["x-content-type-options"], "nosniff")
        self.assertEqual(hdrs["referrer-policy"], "strict-origin")

        st_h, _hdrs_h, body_h = _http_request(
            self.server.bound_host, self.server.bound_port, "HEAD", "/healthz"
        )
        self.assertEqual(st_h, 200)
        self.assertEqual(body_h, b"")

    def _sync_s3_downloads(self, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        while self.s3.metrics.bytes_downloaded < self.delivery_store.bytes_read:
            if time.monotonic() >= deadline:
                break
            time.sleep(0.005)

    def test_head_full_range_and_invalid_range_read_zero_backend_payload_bytes(self) -> None:
        path = "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"
        self._sync_s3_downloads()
        s3_before = self.s3.metrics.bytes_downloaded
        store_before = self.delivery_store.bytes_read

        # HEAD full -> 200, 0 body bytes, 0 payload bytes read
        st, hdrs, body = _http_request(self.server.bound_host, self.server.bound_port, "HEAD", path)
        self.assertEqual(st, 200)
        self.assertEqual(body, b"")
        self.assertEqual(hdrs["content-length"], "1024")
        self.assertEqual(hdrs["accept-ranges"], "bytes")
        self.assertEqual(hdrs["cache-control"], "public, max-age=31536000, immutable")

        # HEAD + valid Range -> 206, exact partial headers, 0 body bytes
        st_r, hdrs_r, body_r = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "HEAD",
            path,
            {"Range": "bytes=10-29"},
        )
        self.assertEqual(st_r, 206)
        self.assertEqual(body_r, b"")
        self.assertEqual(hdrs_r["content-range"], "bytes 10-29/1024")
        self.assertEqual(hdrs_r["content-length"], "20")

        # HEAD + invalid Range -> 416, bytes */1024, 0 body bytes
        st_bad, hdrs_bad, body_bad = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "HEAD",
            path,
            {"Range": "bytes=5000-6000", "Origin": ALLOWED_ORIGIN},
        )
        self.assertEqual(st_bad, 416)
        self.assertEqual(body_bad, b"")
        self.assertEqual(hdrs_bad["content-range"], "bytes */1024")
        self.assertEqual(hdrs_bad["access-control-allow-origin"], ALLOWED_ORIGIN)

        self.assertEqual(self.s3.metrics.bytes_downloaded, s3_before)
        self.assertEqual(self.delivery_store.bytes_read, store_before)

    def test_get_full_range_duplicate_range_416_and_zero_byte(self) -> None:
        path = "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"

        # Full GET
        st, hdrs, body = _http_request(self.server.bound_host, self.server.bound_port, "GET", path)
        self.assertEqual(st, 200)
        self.assertEqual(body, self.sample_bytes)
        self.assertEqual(hdrs["content-length"], "1024")

        # Single Range GET proves backend S3 only downloads requested slice
        self._sync_s3_downloads()
        s3_before = self.s3.metrics.bytes_downloaded
        st_p, hdrs_p, body_p = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            path,
            {"Range": "bytes=100-199", "Origin": ALLOWED_ORIGIN},
        )
        self.assertEqual(st_p, 206)
        self.assertEqual(body_p, self.sample_bytes[100:200])
        self.assertEqual(hdrs_p["content-range"], "bytes 100-199/1024")
        self.assertEqual(hdrs_p["content-length"], "100")
        self._sync_s3_downloads()
        self.assertEqual(self.s3.metrics.bytes_downloaded - s3_before, 100)

        # Suffix range
        st_s, hdrs_s, body_s = _http_request(
            self.server.bound_host, self.server.bound_port, "GET", path, {"Range": "bytes=-16"}
        )
        self.assertEqual(st_s, 206)
        self.assertEqual(body_s, self.sample_bytes[-16:])
        self.assertEqual(hdrs_s["content-range"], "bytes 1008-1023/1024")

        # Duplicate Range headers combined per RFC 9110 §5.3 -> multi-range -> 416
        st_dup, hdrs_dup, body_dup = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            path,
            [("Range", "bytes=0-10"), ("Range", "bytes=20-30"), ("Origin", ALLOWED_ORIGIN)],
        )
        self.assertEqual(st_dup, 416)
        self.assertEqual(body_dup, b"")
        self.assertEqual(hdrs_dup["content-range"], "bytes */1024")
        self.assertEqual(hdrs_dup["access-control-allow-origin"], ALLOWED_ORIGIN)

        # Zero-byte resource: full GET -> 200 (0 bytes), Range -> 416 (bytes */0)
        empty_path = "/v1/maps/editions/empty.layer/2026-12-15.1/empty.bin"
        st_e, hdrs_e, body_e = _http_request(
            self.server.bound_host, self.server.bound_port, "GET", empty_path
        )
        self.assertEqual(st_e, 200)
        self.assertEqual(body_e, b"")
        self.assertEqual(hdrs_e["content-length"], "0")

        st_er, hdrs_er, _ = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            empty_path,
            {"Range": "bytes=0-0"},
        )
        self.assertEqual(st_er, 416)
        self.assertEqual(hdrs_er["content-range"], "bytes */0")

    def test_if_none_match_and_if_range_semantics(self) -> None:
        path = "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"
        _, head_hdrs, _ = _http_request(self.server.bound_host, self.server.bound_port, "HEAD", path)
        etag = head_hdrs["etag"]
        last_mod = head_hdrs["last-modified"]

        # If-None-Match (exact, weak, sole '*') -> 304 + 0 backend bytes
        s3_before = self.s3.metrics.bytes_downloaded
        for inm in (etag, f"W/{etag}", "*"):
            with self.subTest(inm=inm):
                st, hdrs, body = _http_request(
                    self.server.bound_host,
                    self.server.bound_port,
                    "GET",
                    path,
                    {"If-None-Match": inm, "Range": "bytes=0-10"},
                )
                self.assertEqual(st, 304)
                self.assertEqual(body, b"")
                self.assertEqual(hdrs["etag"], etag)
                self.assertNotIn("content-range", hdrs)
        self.assertEqual(self.s3.metrics.bytes_downloaded, s3_before)

        # Invalid list '"wrong", *' does NOT match -> returns 200
        st_star, _, body_star = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            path,
            {"If-None-Match": '"wrong", *'},
        )
        self.assertEqual(st_star, 200)
        self.assertEqual(body_star, self.sample_bytes)

        # If-Range strong ETag match -> 206; weak or stale -> full 200
        st_ir1, _, body_ir1 = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            path,
            {"If-Range": etag, "Range": "bytes=0-15"},
        )
        self.assertEqual(st_ir1, 206)
        self.assertEqual(body_ir1, self.sample_bytes[:16])

        st_ir_weak, _, body_ir_weak = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            path,
            {"If-Range": f"W/{etag}", "Range": "bytes=0-15"},
        )
        self.assertEqual(st_ir_weak, 200)
        self.assertEqual(body_ir_weak, self.sample_bytes)

        # If-Range HTTP-date match -> 206; stale HTTP-date -> 200
        st_ir_dt, _, body_ir_dt = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            path,
            {"If-Range": last_mod, "Range": "bytes=0-7"},
        )
        self.assertEqual(st_ir_dt, 206)
        self.assertEqual(body_ir_dt, self.sample_bytes[:8])

        st_ir_old, _, body_ir_old = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            path,
            {"If-Range": "Wed, 01 Jan 2020 00:00:00 GMT", "Range": "bytes=0-7"},
        )
        self.assertEqual(st_ir_old, 200)
        self.assertEqual(body_ir_old, self.sample_bytes)

    def test_cors_preflight_allowed_and_disallowed_origins(self) -> None:
        path = "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"
        for origin in (ALLOWED_ORIGIN, "http://127.0.0.1:4173", "http://localhost:5173"):
            with self.subTest(origin=origin):
                st, hdrs, body = _http_request(
                    self.server.bound_host,
                    self.server.bound_port,
                    "OPTIONS",
                    path,
                    {
                        "Origin": origin,
                        "Access-Control-Request-Method": "GET",
                        "Access-Control-Request-Headers": "Range",
                    },
                )
                self.assertEqual(st, 204)
                self.assertEqual(body, b"")
                self.assertEqual(hdrs["access-control-allow-origin"], origin)
                self.assertEqual(hdrs["access-control-allow-methods"], ALLOW_METHODS)
                self.assertEqual(hdrs["access-control-allow-headers"], ALLOW_HEADERS)
                self.assertEqual(hdrs["access-control-expose-headers"], EXPOSE_HEADERS)
                self.assertEqual(hdrs["vary"], "Origin")
                self.assertNotIn("access-control-allow-credentials", hdrs)

        for bad_origin in ("https://evil.example", "http://localhost.evil.com"):
            with self.subTest(bad_origin=bad_origin):
                st_g, hdrs_g, _ = _http_request(
                    self.server.bound_host,
                    self.server.bound_port,
                    "GET",
                    path,
                    {"Origin": bad_origin},
                )
                self.assertEqual(st_g, 200)
                self.assertNotIn("access-control-allow-origin", hdrs_g)
                self.assertEqual(hdrs_g["vary"], "Origin")

    def test_manifests_caching_403_raw_paths_404_and_405(self) -> None:
        st_im, hdrs_im, body_im = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            "/v1/maps/manifests/2026-12-15.1/manifest.json",
        )
        self.assertEqual(st_im, 200)
        self.assertEqual(body_im, self.manifest_bytes)
        self.assertEqual(hdrs_im["content-type"], "application/json")
        self.assertEqual(hdrs_im["cache-control"], "public, max-age=31536000, immutable")

        st_cur, hdrs_cur, body_cur = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            "/v1/maps/manifests/current.json",
        )
        self.assertEqual(st_cur, 200)
        self.assertEqual(body_cur, self.current_bytes)
        self.assertEqual(hdrs_cur["cache-control"], "public, max-age=60")

        # Raw-target 403 security denials (sent directly without client path normalization!)
        for bad_target in (
            "/",
            "/v1/maps/editions/",
            "/v1/maps/manifests/",
            "/v1/maps/editions/../../etc/passwd",
            "/v1/maps/editions/%2e%2e/secret",
            "/v1/maps/editions/a/2026-12-15.1/x%2fy",
            "/v1/maps/candidates/builds/b1/test.pmtiles",
            "/v1/maps/restricted/originals/ccs/2026-12-15.1/bathy.tif",
            "/v1/maps/private/keys",
        ):
            with self.subTest(bad_target=bad_target):
                st, hdrs, _ = _http_request(
                    self.server.bound_host,
                    self.server.bound_port,
                    "GET",
                    bad_target,
                    {"Origin": ALLOWED_ORIGIN},
                )
                self.assertEqual(st, 403)
                self.assertNotIn("access-control-allow-origin", hdrs)

        # Missing edition / manifest -> 404
        st_404, _, _ = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            "/v1/maps/editions/missing.asset/2026-12-15.1/missing.pmtiles",
        )
        self.assertEqual(st_404, 404)

        # Write & non-read methods -> 405 + Allow: GET, HEAD, OPTIONS
        for method in ("POST", "PUT", "DELETE", "PATCH", "PROPFIND"):
            with self.subTest(method=method):
                st_m, hdrs_m, _ = _http_request(
                    self.server.bound_host,
                    self.server.bound_port,
                    method,
                    "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin",
                )
                self.assertEqual(st_m, 405)
                self.assertEqual(hdrs_m["allow"], ALLOW_METHODS)

    def test_client_disconnect_mid_stream_suppressed_from_error_logs(self) -> None:
        from maps.storage.store import ByteStream

        first_chunk_yielded = threading.Event()
        client_reset_done = threading.Event()
        stream_closed = threading.Event()

        class _PacedStreamStore:
            """Real ObjectStore wrapper that yields chunk 1, pauses for client RST, then yields chunks 2..8."""

            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def head_object(self, key: str) -> Any:
                return self._inner.head_object(key)

            def open_full(self, key: str, *, chunk_size: int = 65536, if_none_match: str | None = None) -> ByteStream:
                meta = self._inner.head_object(key)
                chunk_bytes = b"X" * 16384
                total_chunks = 64

                def _chunks():
                    yield chunk_bytes
                    first_chunk_yielded.set()
                    client_reset_done.wait(timeout=5.0)
                    for _ in range(total_chunks - 1):
                        yield chunk_bytes

                return ByteStream(
                    metadata=meta,
                    status=200,
                    content_length=len(chunk_bytes) * total_chunks,
                    chunks=_chunks(),
                    close_callback=stream_closed.set,
                )

            def open_range(self, *args: Any, **kwargs: Any) -> ByteStream:
                return self._inner.open_range(*args, **kwargs)

            def get_object(self, *args: Any, **kwargs: Any) -> Any:
                return self._inner.get_object(*args, **kwargs)

            def put_object(self, *args: Any, **kwargs: Any) -> Any:
                return self._inner.put_object(*args, **kwargs)

            def delete_object(self, *args: Any, **kwargs: Any) -> Any:
                return self._inner.delete_object(*args, **kwargs)

            def list_objects(self, *args: Any, **kwargs: Any) -> Any:
                return self._inner.list_objects(*args, **kwargs)

        log_handler = _MemoryLogHandler()
        disc_logger = logging.getLogger(f"maps.delivery.disconnect.{id(self)}")
        disc_logger.handlers = [log_handler]
        disc_logger.setLevel(logging.DEBUG)
        disc_logger.propagate = False

        paced_scoped = ScopedObjectStore(
            _PacedStreamStore(self.delivery_store._backend),
            role=PrincipalRole.DELIVERY,
            zone=BucketZone.PUBLISHED,
        )
        disc_app = MapsDeliveryApp(paced_scoped, self.config, logger=disc_logger)
        disc_server = create_server(disc_app, host="127.0.0.1", port=0)
        disc_thread = threading.Thread(
            target=disc_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        disc_thread.start()
        try:
            sock = socket.create_connection(
                (disc_server.bound_host, disc_server.bound_port), timeout=5.0
            )
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            req = (
                "GET /v1/maps/editions/sample.layer/2026-12-15.1/payload.bin HTTP/1.1\r\n"
                f"Host: {disc_server.bound_host}:{disc_server.bound_port}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            sock.sendall(req)
            header_chunk = sock.recv(256)
            self.assertIn(b"200 OK", header_chunk)
            self.assertTrue(first_chunk_yielded.wait(timeout=5.0))
            sock.close()
            # Brief yield so kernel processes the RST on loopback before chunk 2 writes
            time.sleep(0.05)
            client_reset_done.set()

            self.assertTrue(stream_closed.wait(timeout=5.0), "ByteStream was not closed on disconnect")
            deadline = time.monotonic() + 5.0
            while disc_app.metrics.client_disconnects == 0 and time.monotonic() < deadline:
                time.sleep(0.02)

            error_records = [r for r in log_handler.records if r.levelno >= logging.ERROR]
            self.assertEqual(error_records, [])
            debug_msgs = [r.getMessage() for r in log_handler.records if r.levelno == logging.DEBUG]
            self.assertTrue(any("client_disconnect" in m for m in debug_msgs))
            self.assertEqual(disc_app.metrics.client_disconnects, 1)

            # Server remains completely healthy after client abort
            st, _, _ = _http_request(
                disc_server.bound_host, disc_server.bound_port, "GET", "/healthz"
            )
            self.assertEqual(st, 200)
        finally:
            disc_server.shutdown()
            disc_server.server_close()
            disc_thread.join(timeout=5.0)

    def test_signed_out_pmtiles_v3_partial_read_proof_large_tiny_and_leaf(self) -> None:
        # 1. Large ~722 KiB Provincetown Harbor archive
        pmtiles_url = (
            f"{self.server.base_url}/v1/maps/editions/basemap.fixture/2026-12-15.1/provincetown.pmtiles"
        )
        self._sync_s3_downloads()
        s3_before = self.s3.metrics.bytes_downloaded
        store_before = self.delivery_store.bytes_read

        reader = PMTilesHttpReader(pmtiles_url, origin=ALLOWED_ORIGIN)
        meta = reader.read_metadata()
        self.assertIn("vector_layers", meta)
        tile_bytes, report = reader.read_tile(12, 1249, 1519)

        self._sync_s3_downloads()
        s3_delta = self.s3.metrics.bytes_downloaded - s3_before
        store_delta = self.delivery_store.bytes_read - store_before

        self.assertIsNotNone(tile_bytes)
        expected_tile = self.pmtiles_tiles[(12, 1249, 1519)]
        self.assertEqual(tile_bytes, expected_tile)
        self.assertEqual(report.tile_sha256, hashlib.sha256(expected_tile).hexdigest())
        self.assertEqual(report.status_codes, (206, 206))
        self.assertGreater(report.archive_size_bytes, 500_000)
        self.assertLess(report.wire_bytes_transferred, 0.08 * report.archive_size_bytes)
        self.assertGreater(report.savings_percent, 92.0)
        self.assertEqual(s3_delta, report.wire_bytes_transferred)
        self.assertEqual(store_delta, report.wire_bytes_transferred)
        self.assertEqual(report.access_control_allow_origin, ALLOWED_ORIGIN)
        self.assertTrue(report.etag.startswith('"') and not report.etag.startswith(("W/", "w/")))

        # Conditional re-fetch returns 304 with 0 wire bytes
        st_304, _, body_304 = _http_request(
            self.server.bound_host,
            self.server.bound_port,
            "GET",
            "/v1/maps/editions/basemap.fixture/2026-12-15.1/provincetown.pmtiles",
            {"If-None-Match": report.etag, "Origin": ALLOWED_ORIGIN},
        )
        self.assertEqual(st_304, 304)
        self.assertEqual(body_304, b"")

        # 2. Tiny < 16 KiB PMTiles archive (proves Range: bytes=0-16383 clamps cleanly to 206!)
        tiny_url = f"{self.server.base_url}/v1/maps/editions/basemap.tiny/2026-12-15.1/tiny.pmtiles"
        tiny_reader = PMTilesHttpReader(tiny_url, origin=ALLOWED_ORIGIN)
        tiny_tile, tiny_report = tiny_reader.read_tile(12, 1249, 1519)
        self.assertEqual(tiny_tile, self.tiny_tiles[(12, 1249, 1519)])
        self.assertEqual(tiny_report.status_codes, (206, 206))
        self.assertLess(tiny_report.archive_size_bytes, 16384)

        # 3. Leaf-directory PMTiles archive (3 HTTP 206 Range requests: root -> leaf -> tile)
        leaf_url = f"{self.server.base_url}/v1/maps/editions/basemap.leaf/2026-12-15.1/leaf.pmtiles"
        self._sync_s3_downloads()
        s3_leaf_before = self.s3.metrics.bytes_downloaded
        leaf_reader = PMTilesHttpReader(leaf_url, origin=ALLOWED_ORIGIN)
        leaf_tile, leaf_report = leaf_reader.read_tile(12, 1249, 1519)
        self._sync_s3_downloads()
        s3_leaf_delta = self.s3.metrics.bytes_downloaded - s3_leaf_before

        self.assertEqual(leaf_tile, expected_tile)
        self.assertEqual(leaf_report.http_requests, 3)
        self.assertEqual(leaf_report.status_codes, (206, 206, 206))
        self.assertEqual(s3_leaf_delta, leaf_report.wire_bytes_transferred)
        self.assertLess(leaf_report.wire_bytes_transferred, 0.08 * leaf_report.archive_size_bytes)

    def test_filesystem_object_store_backend_parity(self) -> None:
        fs_root = self.tmp_path / "fs-published"
        fs_backend = FilesystemObjectStore(fs_root, zone=BucketZone.PUBLISHED)
        fs_backend.put_object(
            self.pmtiles_key, self.pmtiles_bytes, content_type="application/vnd.pmtiles"
        )
        fs_store = ScopedObjectStore(
            fs_backend, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED
        )
        fs_app = MapsDeliveryApp(fs_store, self.config)
        fs_server = create_server(fs_app, host="127.0.0.1", port=0)
        fs_thread = threading.Thread(
            target=fs_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        fs_thread.start()
        try:
            url = f"{fs_server.base_url}/v1/maps/editions/basemap.fixture/2026-12-15.1/provincetown.pmtiles"
            reader = PMTilesHttpReader(url, origin="http://127.0.0.1:4173")
            tile, report = reader.read_tile(12, 1249, 1519)
            self.assertEqual(tile, self.pmtiles_tiles[(12, 1249, 1519)])
            self.assertEqual(fs_store.bytes_read, report.wire_bytes_transferred)
            self.assertEqual(fs_backend.bytes_read, report.wire_bytes_transferred)
            self.assertEqual(report.access_control_allow_origin, "http://127.0.0.1:4173")
        finally:
            fs_server.shutdown()
            fs_server.server_close()
            fs_thread.join(timeout=5.0)

    def test_pmtiles_reader_rejects_weak_etag_server(self) -> None:
        # Verify PMTilesHttpReader strictly rejects weak W/ ETags (mirroring pmtiles.js).
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        payload = self.tiny_pmtiles

        class _WeakETagHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-{len(payload) - 1}/{len(payload)}")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("ETag", 'W/"weak-etag"')
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)
                self.close_connection = True

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _WeakETagHandler)
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        try:
            host, port = httpd.server_address
            reader = PMTilesHttpReader(f"http://{host}:{port}/weak.pmtiles")
            with self.assertRaises(PMTilesError):
                reader.load_header_and_root()
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=5.0)

    def test_oversized_range_digits_return_416_without_handler_crash(self) -> None:
        # F1: >4,300-digit Range bounds must cleanly return 416 with Content-Range: bytes */<total>.
        path = "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"
        huge = "9" * 5000
        for range_val in (f"bytes=0-{huge}", f"bytes={huge}-", f"bytes=-{huge}"):
            with self.subTest(range_prefix=range_val[:20]):
                req = (
                    f"GET {path} HTTP/1.1\r\n"
                    f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
                    f"Range: {range_val}\r\n"
                    f"Origin: {ALLOWED_ORIGIN}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                status_line, hdrs, body = _raw_tcp_exchange(
                    self.server.bound_host, self.server.bound_port, req
                )
                self.assertTrue(status_line.startswith("HTTP/1.1 416 "), status_line)
                self.assertEqual(hdrs.get("content-range"), "bytes */1024")
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                self.assertEqual(hdrs.get("access-control-allow-origin"), ALLOWED_ORIGIN)
                self.assertEqual(body, b"")

    def test_leading_double_and_multi_slash_raw_targets_return_403_on_s3_and_fs(self) -> None:
        # F2: Raw leading '//' and '////' must bypass CPython's gh-87389 normalization and return 403.
        targets = (
            "//v1/maps/editions/sample.layer/2026-12-15.1/payload.bin",
            "//healthz",
            "////healthz",
            "//v1/maps/manifests/current.json",
        )
        for target in targets:
            with self.subTest(backend="s3", target=target):
                req = (
                    f"GET {target} HTTP/1.1\r\n"
                    f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
                    f"Origin: {ALLOWED_ORIGIN}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                status_line, hdrs, body = _raw_tcp_exchange(
                    self.server.bound_host, self.server.bound_port, req
                )
                self.assertTrue(status_line.startswith("HTTP/1.1 403 "), status_line)
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                self.assertEqual(hdrs.get("vary"), "Origin")
                self.assertNotIn("access-control-allow-origin", hdrs)
                self.assertEqual(json.loads(body), {"error": "forbidden"})

        # Verify identical 403 enforcement on FilesystemObjectStore backend as well.
        fs_root = self.tmp_path / "fs-double-slash"
        fs_backend = FilesystemObjectStore(fs_root, zone=BucketZone.PUBLISHED)
        fs_backend.put_object(
            self.sample_key, self.sample_bytes, content_type="application/octet-stream"
        )
        fs_store = ScopedObjectStore(
            fs_backend, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED
        )
        fs_server = create_server(MapsDeliveryApp(fs_store, self.config), host="127.0.0.1", port=0)
        fs_thread = threading.Thread(
            target=fs_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        fs_thread.start()
        try:
            for target in targets[:3]:
                with self.subTest(backend="fs", target=target):
                    req = (
                        f"GET {target} HTTP/1.1\r\n"
                        f"Host: {fs_server.bound_host}:{fs_server.bound_port}\r\n"
                        f"Origin: {ALLOWED_ORIGIN}\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("ascii")
                    status_line, hdrs, body = _raw_tcp_exchange(
                        fs_server.bound_host, fs_server.bound_port, req
                    )
                    self.assertTrue(status_line.startswith("HTTP/1.1 403 "), status_line)
                    self.assertEqual(hdrs.get("cache-control"), "no-store")
                    self.assertEqual(hdrs.get("vary"), "Origin")
                    self.assertNotIn("access-control-allow-origin", hdrs)
                    self.assertEqual(json.loads(body), {"error": "forbidden"})
        finally:
            fs_server.shutdown()
            fs_server.server_close()
            fs_thread.join(timeout=5.0)

    def test_lowercase_and_mixed_case_http_methods_return_405(self) -> None:
        # F3: RFC 9110 §9.1 HTTP methods are strictly case-sensitive.
        for bad_method in ("get", "head", "options", "Get", "Head", "Options"):
            with self.subTest(method=bad_method):
                req = (
                    f"{bad_method} /healthz HTTP/1.1\r\n"
                    f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
                    f"Origin: {ALLOWED_ORIGIN}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                status_line, hdrs, body = _raw_tcp_exchange(
                    self.server.bound_host, self.server.bound_port, req
                )
                self.assertTrue(status_line.startswith("HTTP/1.1 405 "), status_line)
                self.assertEqual(hdrs.get("allow"), ALLOW_METHODS)
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                self.assertEqual(hdrs.get("connection"), "close")
                self.assertEqual(hdrs.get("vary"), "Origin")
                self.assertNotIn("access-control-allow-origin", hdrs)
                self.assertEqual(json.loads(body), {"error": "method_not_allowed"})

    def test_pmtiles_reader_rejects_truncated_short_range_206(self) -> None:
        # F4: PMTilesHttpReader must reject truncated short-range 206 responses while preserving <16 KiB clamping.
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        uncompressed_tiles = {(0, 0, 0): b"0123456789abcde"}
        archive = build_pmtiles_v3(
            uncompressed_tiles,
            metadata={"vector_layers": [{"id": "short_read"}]},
            internal_compression=Compression.NONE,
            tile_compression=Compression.NONE,
        )
        total = len(archive)
        self.assertLess(total, 16384)
        call_count = 0

        class _TruncatedRangeHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    # Legitimate end-of-archive clamped probe for Range: bytes=0-16383
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes 0-{total - 1}/{total}")
                    self.send_header("Content-Length", str(total))
                    self.send_header("ETag", '"strong-etag-v1"')
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(archive)
                else:
                    # Adversarial truncated short-range 206 (only 5 bytes of the requested tile)
                    req_range = self.headers.get("Range", "")
                    start = int(req_range.split("=")[1].split("-")[0])
                    truncated = archive[start : start + 5]
                    self.send_response(206)
                    self.send_header(
                        "Content-Range", f"bytes {start}-{start + len(truncated) - 1}/{total}"
                    )
                    self.send_header("Content-Length", str(len(truncated)))
                    self.send_header("ETag", '"strong-etag-v1"')
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(truncated)
                self.close_connection = True

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _TruncatedRangeHandler)
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        try:
            host, port = httpd.server_address
            reader = PMTilesHttpReader(f"http://{host}:{port}/truncated.pmtiles")
            with self.assertRaises(PMTilesError):
                reader.read_tile(0, 0, 0)
            self.assertEqual(call_count, 2)
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=5.0)

    def test_hardened_json_parser_errors_and_http09_rejection(self) -> None:
        # F5: Parser-level errors and HTTP/0.9 must emit hardened HTTP/1.1 JSON + security headers,
        # never HTML and never raw headerless asset bytes.
        asset_path = "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"
        cases = [
            (
                "http_0_9_two_word",
                f"GET {asset_path}\r\n".encode("ascii"),
                "HTTP/1.1 400 ",
                "bad_request",
                True,
            ),
            (
                "http_0_9_explicit",
                f"GET {asset_path} HTTP/0.9\r\nHost: 127.0.0.1\r\n\r\n".encode("ascii"),
                "HTTP/1.1 505 ",
                "http_version_not_supported",
                False,
            ),
            (
                "malformed_request_line",
                b"BAD REQUEST LINE FOUR WORDS\r\n\r\n",
                "HTTP/1.1 400 ",
                "bad_request",
                False,
            ),
            (
                "malformed_utf8_nbsp",
                b"GET /v1/maps/\xd9\xa0/test HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                "HTTP/1.1 400 ",
                "bad_request",
                False,
            ),
            (
                "uri_too_long_414",
                b"GET /" + (b"a" * 70000) + b" HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                "HTTP/1.1 414 ",
                "uri_too_long",
                False,
            ),
            (
                "too_many_headers_431",
                (
                    "GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    + "".join(f"X-Hdr-{i}: 1\r\n" for i in range(105))
                    + "\r\n"
                ).encode("ascii"),
                "HTTP/1.1 431 ",
                "header_fields_too_large",
                False,
            ),
            (
                "http_2_0_unsupported_505",
                b"GET /healthz HTTP/2.0\r\nHost: 127.0.0.1\r\n\r\n",
                "HTTP/1.1 505 ",
                "http_version_not_supported",
                False,
            ),
        ]
        for label, payload, expected_prefix, expected_slug, shut_wr in cases:
            with self.subTest(case=label):
                status_line, hdrs, body = _raw_tcp_exchange(
                    self.server.bound_host,
                    self.server.bound_port,
                    payload,
                    shutdown_write=shut_wr,
                )
                self.assertTrue(
                    status_line.startswith(expected_prefix),
                    f"{label}: expected {expected_prefix!r}, got {status_line!r}",
                )
                self.assertEqual(hdrs.get("content-type"), "application/json; charset=utf-8")
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
                self.assertEqual(hdrs.get("referrer-policy"), "strict-origin")
                self.assertEqual(hdrs.get("vary"), "Origin")
                self.assertEqual(hdrs.get("connection"), "close")
                self.assertNotIn("access-control-allow-origin", hdrs)
                self.assertEqual(json.loads(body), {"error": expected_slug})
                self.assertNotIn(self.sample_bytes[:16], body)

    def test_explicit_empty_if_range_header_falls_back_to_200(self) -> None:
        # F6: Explicit empty/whitespace If-Range does not satisfy RFC 9110 §13.1.5 -> full 200 OK.
        path = "/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
            "Range: bytes=0-9\r\n"
            "If-Range: \r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        status_line, hdrs, body = _raw_tcp_exchange(
            self.server.bound_host, self.server.bound_port, req
        )
        self.assertTrue(status_line.startswith("HTTP/1.1 200 "), status_line)
        self.assertEqual(hdrs.get("content-length"), "1024")
        self.assertNotIn("content-range", hdrs)
        self.assertEqual(body, self.sample_bytes)

    def test_strict_rfc9112_request_line_framing_rejects_smuggling_on_s3_and_fs(self) -> None:
        # N1: Strict RFC 9112 §3 / §2.2 / §2.3 request-line validation must reject bare CR,
        # non-SP whitespace, multi/leading/trailing SP, trailing \r\r\n, multi-digit HTTP
        # versions, and empty/whitespace-only request lines with hardened JSON 400 on both
        # S3 and FS backends — never returning 200 OK or silently dropping with 0 bytes.
        asset = b"/v1/maps/editions/sample.layer/2026-12-15.1/payload.bin"
        tail = (
            b"Host: 127.0.0.1\r\n"
            + f"Origin: {ALLOWED_ORIGIN}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
        )
        bad_request_lines: list[tuple[str, bytes, bool]] = [
            ("double_sp_vt", b"GET  " + asset + b"\x0b HTTP/1.1\r\n" + tail, False),
            ("bare_cr_mid", b"GET " + asset + b"\rHTTP/1.1\r\n" + tail, False),
            ("bare_cr_after_method", b"GET\r" + asset + b" HTTP/1.1\r\n" + tail, False),
            ("double_sp_bare_cr", b"GET  " + asset + b"\r HTTP/1.1\r\n" + tail, False),
            ("tab_delimiters", b"GET\t" + asset + b"\tHTTP/1.1\r\n" + tail, False),
            ("ff_delimiter", b"GET " + asset + b"\x0cHTTP/1.1\r\n" + tail, False),
            ("us_delimiter", b"GET " + asset + b"\x1fHTTP/1.1\r\n" + tail, False),
            ("nel_delimiter", b"GET " + asset + b"\x85HTTP/1.1\r\n" + tail, False),
            ("nbsp_delimiter", b"GET " + asset + b"\xa0HTTP/1.1\r\n" + tail, False),
            ("trailing_sp_and_tab", b"GET " + asset + b"\t HTTP/1.1 \r\n" + tail, False),
            ("multi_sp_after_method", b"GET  /healthz HTTP/1.1\r\n" + tail, False),
            ("multi_sp_before_version", b"GET /healthz  HTTP/1.1\r\n" + tail, False),
            ("leading_sp", b" GET /healthz HTTP/1.1\r\n" + tail, False),
            ("trailing_sp", b"GET /healthz HTTP/1.1 \r\n" + tail, False),
            ("trailing_double_cr", b"GET /healthz HTTP/1.1\r\r\n" + tail, False),
            ("version_01_1", b"GET /healthz HTTP/01.1\r\n" + tail, False),
            ("version_1_01", b"GET /healthz HTTP/1.01\r\n" + tail, False),
            ("version_long_zeros", b"GET /healthz HTTP/0000000001.0000000001\r\n" + tail, False),
            ("version_lowercase", b"GET /healthz http/1.1\r\n" + tail, False),
            ("version_no_minor", b"GET /healthz HTTP/1\r\n" + tail, False),
            ("version_trailing_nul", b"GET /healthz HTTP/1.1\x00\r\n" + tail, False),
            ("empty_crlf_line", b"\r\n", True),
            ("leading_empty_line_before_get", b"\r\nGET /healthz HTTP/1.1\r\n" + tail, False),
            ("whitespace_only_line", b"   \r\n", True),
        ]

        def _assert_all_rejected(host: str, port: int, backend_label: str) -> None:
            for label, payload, shut_wr in bad_request_lines:
                with self.subTest(backend=backend_label, case=label):
                    status_line, hdrs, body = _raw_tcp_exchange(
                        host, port, payload, shutdown_write=shut_wr
                    )
                    self.assertTrue(
                        status_line.startswith("HTTP/1.1 400 "),
                        f"{backend_label}/{label}: expected 400, got {status_line!r}",
                    )
                    self.assertEqual(hdrs.get("content-type"), "application/json; charset=utf-8")
                    self.assertEqual(hdrs.get("cache-control"), "no-store")
                    self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
                    self.assertEqual(hdrs.get("referrer-policy"), "strict-origin")
                    self.assertEqual(hdrs.get("vary"), "Origin")
                    self.assertEqual(hdrs.get("connection"), "close")
                    self.assertNotIn("access-control-allow-origin", hdrs)
                    self.assertEqual(json.loads(body), {"error": "bad_request"})
                    self.assertNotIn(self.sample_bytes[:16], body)

            # Valid HTTP/1.0 and HTTP/1.1 requests continue to succeed cleanly.
            for ver in (b"HTTP/1.0", b"HTTP/1.1"):
                with self.subTest(backend=backend_label, valid_version=ver.decode("ascii")):
                    st_line, _, ok_body = _raw_tcp_exchange(
                        host, port, b"GET /healthz " + ver + b"\r\n" + tail
                    )
                    self.assertTrue(st_line.startswith("HTTP/1.1 200 "), st_line)
                    self.assertEqual(json.loads(ok_body), {"status": "ok", "service": "maps-delivery"})

            # NUL in target still reaches paths.py and returns 403 Forbidden.
            st_nul, hdrs_nul, body_nul = _raw_tcp_exchange(
                host, port, b"GET /healthz\x00 HTTP/1.1\r\n" + tail
            )
            self.assertTrue(st_nul.startswith("HTTP/1.1 403 "), st_nul)
            self.assertNotIn("access-control-allow-origin", hdrs_nul)
            self.assertEqual(json.loads(body_nul), {"error": "forbidden"})

            # True TCP EOF (0 bytes sent) still closes cleanly without emitting 400.
            st_eof, _, body_eof = _raw_tcp_exchange(host, port, b"", shutdown_write=True)
            self.assertEqual(st_eof, "")
            self.assertEqual(body_eof, b"")

        # 1. S3 backend
        _assert_all_rejected(self.server.bound_host, self.server.bound_port, "s3")

        # 2. FilesystemObjectStore backend
        fs_root = self.tmp_path / "fs-rfc9112"
        fs_backend = FilesystemObjectStore(fs_root, zone=BucketZone.PUBLISHED)
        fs_backend.put_object(
            self.sample_key, self.sample_bytes, content_type="application/octet-stream"
        )
        fs_store = ScopedObjectStore(
            fs_backend, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED
        )
        fs_server = create_server(MapsDeliveryApp(fs_store, self.config), host="127.0.0.1", port=0)
        fs_thread = threading.Thread(
            target=fs_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        fs_thread.start()
        try:
            _assert_all_rejected(fs_server.bound_host, fs_server.bound_port, "fs")
        finally:
            fs_server.shutdown()
            fs_server.server_close()
            fs_thread.join(timeout=5.0)

    def test_pmtiles_reader_rejects_clamped_truncation_on_tile_metadata_and_leaf_reads(self) -> None:
        # N2: Only load_header_and_root() may accept end-of-archive 206 clamping.
        # Exact-length tile, metadata, and leaf-directory reads MUST raise PMTilesError
        # against a real RFC 9110 clamping server (MapsDeliveryHTTPServer) serving truncated bytes.
        # 1. Valid <16 KiB archive still succeeds via clamped initial probe, while 5-byte-truncated
        #    copy raises PMTilesError on read_tile(0, 0, 0).
        tiny_uncomp = build_pmtiles_v3(
            {(0, 0, 0): b"TILE000_PAYLOAD"},
            metadata={"vector_layers": [{"id": "n2_tile"}]},
            internal_compression=Compression.NONE,
            tile_compression=Compression.NONE,
        )
        self.assertLess(len(tiny_uncomp), 16384)
        valid_key = published_edition_key("basemap.n2ok", "2026-12-15.1", "ok.pmtiles")
        trunc_tile_key = published_edition_key("basemap.n2tile", "2026-12-15.1", "trunc.pmtiles")
        self.builder_store.put_immutable(
            valid_key, tiny_uncomp, content_type="application/vnd.pmtiles"
        )
        self.builder_store.put_immutable(
            trunc_tile_key, tiny_uncomp[:-5], content_type="application/vnd.pmtiles"
        )

        ok_reader = PMTilesHttpReader(
            f"{self.server.base_url}/v1/maps/editions/basemap.n2ok/2026-12-15.1/ok.pmtiles",
            origin=ALLOWED_ORIGIN,
        )
        ok_tile, _ = ok_reader.read_tile(0, 0, 0)
        self.assertEqual(ok_tile, b"TILE000_PAYLOAD")

        trunc_tile_reader = PMTilesHttpReader(
            f"{self.server.base_url}/v1/maps/editions/basemap.n2tile/2026-12-15.1/trunc.pmtiles",
            origin=ALLOWED_ORIGIN,
        )
        with self.assertRaises(PMTilesError):
            trunc_tile_reader.read_tile(0, 0, 0)

        # 2. Truncated metadata extending past the initial 16 KiB probe -> clamped 206 -> PMTilesError.
        meta_hdr = PMTilesHeader.unpack(self.leaf_pmtiles)
        meta_end = meta_hdr.metadata_offset + meta_hdr.metadata_length
        self.assertGreater(meta_end, 16384)
        trunc_meta_key = published_edition_key("basemap.n2meta", "2026-12-15.1", "truncmeta.pmtiles")
        self.builder_store.put_immutable(
            trunc_meta_key, self.leaf_pmtiles[: meta_end - 5], content_type="application/vnd.pmtiles"
        )
        trunc_meta_reader = PMTilesHttpReader(
            f"{self.server.base_url}/v1/maps/editions/basemap.n2meta/2026-12-15.1/truncmeta.pmtiles",
            origin=ALLOWED_ORIGIN,
        )
        with self.assertRaises(PMTilesError):
            trunc_meta_reader.read_metadata()

        # 3. Truncated leaf directory past the initial 16 KiB probe -> clamped 206 -> PMTilesError.
        root_entries = decode_directory(
            self.leaf_pmtiles[
                meta_hdr.root_dir_offset : meta_hdr.root_dir_offset + meta_hdr.root_dir_length
            ],
            compression=meta_hdr.internal_compression,
        )
        target_leaf = find_tile_entry(root_entries, zxy_to_tileid(12, 1249, 1519))
        self.assertIsNotNone(target_leaf)
        assert target_leaf is not None and target_leaf.run_length == 0
        leaf_end = meta_hdr.leaf_dirs_offset + target_leaf.offset + target_leaf.length
        self.assertGreater(leaf_end, 16384)
        trunc_leaf_key = published_edition_key("basemap.n2leaf", "2026-12-15.1", "truncleaf.pmtiles")
        self.builder_store.put_immutable(
            trunc_leaf_key, self.leaf_pmtiles[: leaf_end - 5], content_type="application/vnd.pmtiles"
        )
        trunc_leaf_reader = PMTilesHttpReader(
            f"{self.server.base_url}/v1/maps/editions/basemap.n2leaf/2026-12-15.1/truncleaf.pmtiles",
            origin=ALLOWED_ORIGIN,
        )
        with self.assertRaises(PMTilesError):
            trunc_leaf_reader.read_tile(12, 1249, 1519)

    def test_expect_100_continue_does_not_emit_premature_100_before_rejections(self) -> None:
        # N3: RFC 9110 §10.1.1 — a read-only server must NEVER emit HTTP/1.1 100 Continue
        # prior to rejecting POST/PUT (405) or forbidden paths (403).
        cases = [
            (
                "post_healthz_405",
                (
                    "POST /healthz HTTP/1.1\r\n"
                    f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
                    f"Origin: {ALLOWED_ORIGIN}\r\n"
                    "Expect: 100-continue\r\n"
                    "Content-Length: 4\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii"),
                b"HTTP/1.1 405 ",
                {"error": "method_not_allowed"},
            ),
            (
                "put_asset_405",
                (
                    "PUT /v1/maps/editions/sample.layer/2026-12-15.1/payload.bin HTTP/1.1\r\n"
                    f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
                    f"Origin: {ALLOWED_ORIGIN}\r\n"
                    "Expect: 100-continue\r\n"
                    "Content-Length: 1024\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii"),
                b"HTTP/1.1 405 ",
                {"error": "method_not_allowed"},
            ),
            (
                "get_double_slash_403",
                (
                    "GET //healthz HTTP/1.1\r\n"
                    f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
                    f"Origin: {ALLOWED_ORIGIN}\r\n"
                    "Expect: 100-continue\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii"),
                b"HTTP/1.1 403 ",
                {"error": "forbidden"},
            ),
            (
                "get_healthz_200",
                (
                    "GET /healthz HTTP/1.1\r\n"
                    f"Host: {self.server.bound_host}:{self.server.bound_port}\r\n"
                    "Expect: 100-continue\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii"),
                b"HTTP/1.1 200 ",
                {"service": "maps-delivery", "status": "ok"},
            ),
        ]
        for label, req_bytes, expected_prefix, expected_json in cases:
            with self.subTest(case=label):
                with socket.create_connection(
                    (self.server.bound_host, self.server.bound_port), timeout=5.0
                ) as sock:
                    sock.settimeout(5.0)
                    sock.sendall(req_bytes)
                    chunks: list[bytes] = []
                    while True:
                        chunk = sock.recv(65536)
                        if not chunk:
                            break
                        chunks.append(chunk)
                raw_resp = b"".join(chunks)
                self.assertTrue(
                    raw_resp.startswith(expected_prefix),
                    f"{label}: expected prefix {expected_prefix!r}, got {raw_resp[:64]!r}",
                )
                self.assertNotIn(b"100 Continue", raw_resp)
                head_bytes, sep, body = raw_resp.partition(b"\r\n\r\n")
                self.assertEqual(sep, b"\r\n\r\n")
                self.assertEqual(json.loads(body), expected_json)
                if expected_prefix in (b"HTTP/1.1 403 ", b"HTTP/1.1 405 "):
                    self.assertNotIn(b"access-control-allow-origin", head_bytes.lower())



# =============================================================================
# 7. Smoke Suite CLI Execution Test
# =============================================================================


class SmokeSuiteCliTests(unittest.TestCase):
    def test_smoke_suite_cli_exits_zero_with_valid_json_proof(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "deploy.railway.maps.smoke_test"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"smoke_test failed:\n{proc.stderr}\n{proc.stdout}")
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "offline")
        proof = data["isolated_partial_read_proof"]
        self.assertTrue(proof["zero_full_buffering_verified"])
        self.assertGreater(proof["archive_size_bytes"], 500_000)
        self.assertGreater(proof["savings_percent"], 92.0)
        self.assertEqual(proof["backend_s3_bytes_downloaded"], proof["wire_bytes_transferred"])

    def test_cli_entrypoint_fail_fast_and_graceful_sigterm_shutdown(self) -> None:
        import os
        import signal

        # 1. Fail-fast exit code 2 when MAPS_CANDIDATES_* is leaked
        bad_env = {
            "PATH": os.environ.get("PATH", ""),
            "MAPS_ENV": "development",
            "MAPS_CANDIDATES_BUCKET": "map-candidates",
        }
        proc_bad = subprocess.run(
            [sys.executable, "-B", "-m", "maps.server"],
            cwd=str(REPO_ROOT),
            env=bad_env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc_bad.returncode, 2)
        self.assertIn("MAPS_CANDIDATES_BUCKET", proc_bad.stderr)

        # 1b. Fail-fast exit code 2 (no raw traceback) when PORT or MAPS_CHUNK_SIZE exceeds 4,300 digits (F1)
        huge_digits = "9" * 5000
        for env_key in ("PORT", "MAPS_CHUNK_SIZE"):
            with self.subTest(oversized_env=env_key):
                oversized_env = {
                    "PATH": os.environ.get("PATH", ""),
                    "MAPS_ENV": "development",
                    env_key: huge_digits,
                }
                proc_huge = subprocess.run(
                    [sys.executable, "-B", "-m", "maps.server"],
                    cwd=str(REPO_ROOT),
                    env=oversized_env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(proc_huge.returncode, 2)
                self.assertIn("maps-delivery configuration error", proc_huge.stderr)
                self.assertNotIn("Traceback", proc_huge.stderr)

        # 2. Pick a free local port, boot `python -B -m maps.server`, verify /healthz, send SIGTERM -> clean exit 0
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_sock:
            probe_sock.bind(("127.0.0.1", 0))
            free_port = probe_sock.getsockname()[1]

        with tempfile.TemporaryDirectory(prefix="maps_cli_sigterm_") as tmpdir:
            good_env = {
                "PATH": os.environ.get("PATH", ""),
                "PORT": str(free_port),
                "MAPS_HOST": "127.0.0.1",
                "MAPS_ENV": "development",
                "MAPS_LOCAL_PUBLISHED_DIR": tmpdir,
            }
            proc = subprocess.Popen(
                [sys.executable, "-B", "-m", "maps.server"],
                cwd=str(REPO_ROOT),
                env=good_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 10.0
                ready = False
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        break
                    try:
                        st, _, body = _http_request("127.0.0.1", free_port, "GET", "/healthz")
                        if st == 200 and json.loads(body).get("status") == "ok":
                            ready = True
                            break
                    except OSError:
                        time.sleep(0.05)
                self.assertTrue(ready, "maps.server CLI failed to serve /healthz in time")

                proc.send_signal(signal.SIGTERM)
                stdout, stderr = proc.communicate(timeout=10.0)
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"maps.server did not exit cleanly on SIGTERM (rc={proc.returncode}): {stderr}",
                )
                self.assertIn("server_shutdown_signal", stdout)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate(timeout=5.0)

    def test_structured_log_event_populates_railway_message_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="maps_log_test_") as tmpdir:
            fs_store = ScopedObjectStore(
                FilesystemObjectStore(Path(tmpdir), zone=BucketZone.PUBLISHED),
                role=PrincipalRole.DELIVERY,
                zone=BucketZone.PUBLISHED,
            )
            handler = _MemoryLogHandler()
            logger = logging.getLogger(f"maps.delivery.logtest.{id(self)}")
            logger.handlers = [handler]
            logger.setLevel(logging.INFO)
            logger.propagate = False
            app = MapsDeliveryApp(fs_store, DeliveryConfig(), logger=logger)

            app.log_event(
                logging.INFO,
                "http_request",
                method="GET",
                path="/v1/maps/editions/basemap.fixture/2026-12-16.1/provincetown.pmtiles",
                status=206,
                detail="Authorization: Bearer tsec_supersecretvalue12345678",
            )
            self.assertEqual(len(handler.records), 1)
            parsed = json.loads(handler.records[0].getMessage())
            self.assertEqual(parsed["event"], "http_request")
            self.assertEqual(parsed["level"], "info")
            self.assertEqual(
                parsed["message"],
                "http_request: GET /v1/maps/editions/basemap.fixture/2026-12-16.1/provincetown.pmtiles -> 206",
            )
            self.assertNotIn("tsec_supersecretvalue12345678", parsed["detail"])
            self.assertNotIn("tsec_supersecretvalue12345678", parsed["message"])

    def test_smoke_suite_manifest_edition_flag_and_multi_value_vary(self) -> None:
        from deploy.railway.maps.smoke_test import _vary_includes_origin

        self.assertTrue(_vary_includes_origin("Origin"))
        self.assertTrue(_vary_includes_origin("Origin, accept-encoding"))
        self.assertTrue(_vary_includes_origin("Accept-Encoding, origin"))
        self.assertFalse(_vary_includes_origin("accept-encoding"))
        self.assertFalse(_vary_includes_origin(None))

        archive_bytes, _tiles = build_provincetown_fixture_pmtiles(
            extra_tiles=4, tile_payload_bytes=4096
        )
        edition = "2026-12-16.1"
        with tempfile.TemporaryDirectory(prefix="maps_smoke_edition_") as tmpdir:
            fs_backend = FilesystemObjectStore(Path(tmpdir), zone=BucketZone.PUBLISHED)
            fs_backend.put_object(
                published_edition_key("basemap.fixture", edition, "provincetown.pmtiles"),
                archive_bytes,
                content_type="application/vnd.pmtiles",
            )
            fs_backend.put_object(
                published_manifest_key(edition),
                json.dumps({"schema_version": 1, "edition": edition, "assets": []}).encode(),
                content_type="application/json",
            )
            fs_backend.put_object(
                published_current_pointer_key(),
                json.dumps({"schema_version": 1, "edition": edition}).encode(),
                content_type="application/json",
            )
            store = ScopedObjectStore(
                fs_backend, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED
            )
            app = MapsDeliveryApp(store, DeliveryConfig(env="development"))
            server = create_server(app, host="127.0.0.1", port=0)
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            thread.start()
            try:
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "deploy.railway.maps.smoke_test",
                        "--base-url",
                        server.base_url,
                        "--pmtiles-path",
                        f"/v1/maps/editions/basemap.fixture/{edition}/provincetown.pmtiles",
                        "--manifest-edition",
                        edition,
                        "--origin",
                        ALLOWED_ORIGIN,
                    ],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
                report = json.loads(proc.stdout)
                self.assertTrue(report["ok"])
                self.assertEqual(report["mode"], "live")
                self.assertEqual(report["checks"]["immutable_manifest"]["edition"], edition)
                self.assertEqual(report["checks"]["current_manifest"]["vary"], "Origin")
                self.assertEqual(report["checks"]["immutable_manifest"]["vary"], "Origin")
                self.assertIsNone(report["checks"]["cors_preflight"]["spoofed_localhost_acao"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5.0)


if __name__ == "__main__":
    unittest.main()
