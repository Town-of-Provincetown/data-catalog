"""Comprehensive unit and live LocalS3V4Server integration tests for V5 map storage (#189)."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from maps.storage import (
    DEFAULT_SCENARIOS,
    ROLE_POLICY,
    BucketConfig,
    BucketZone,
    CostScenario,
    CredentialRegistry,
    FilesystemObjectStore,
    LocalS3V4Server,
    NotModifiedError,
    ObjectNotFoundError,
    PreconditionFailedError,
    Principal,
    PrincipalRole,
    RailwayPricingRates,
    RangeNotSatisfiableError,
    RetentionPolicy,
    S3V4Client,
    ScopedObjectStore,
    SigV4AuthError,
    StorageConfigurationError,
    StorageError,
    StorageOperation,
    StoragePermissionError,
    StorageRequestError,
    TopologyConfig,
    canonical_query_string,
    canonical_uri,
    candidate_asset_key,
    candidate_manifest_key,
    candidate_report_key,
    candidate_tmp_key,
    content_type_for_filename,
    estimate_monthly_cost,
    fixture_cost_report,
    is_immutable_published_key,
    published_current_pointer_key,
    published_edition_key,
    published_history_key,
    published_manifest_key,
    redact_secrets,
    restore_edition_isolated,
    restricted_backup_key,
    restricted_original_key,
    restricted_working_key,
    select_prunable_editions,
    sha256_hex,
    sign_s3_request,
    switch_manifest_pointer,
    validate_asset_id,
    validate_backup_timestamp,
    validate_edition,
    validate_filename,
    validate_key_for_zone,
    validate_prefix_for_zone,
    verify_s3_request,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

ALL_S3_ACTIONS = frozenset(
    {"GetObject", "HeadObject", "PutObject", "DeleteObject", "ListBucket"}
)
BUILDER_PUBLISHED_ACTIONS = frozenset({"GetObject", "HeadObject", "PutObject", "ListBucket"})
DELIVERY_PUBLISHED_ACTIONS = frozenset({"GetObject", "HeadObject"})


def _build_manifest_doc(
    edition: str,
    hosted_assets: list[tuple[str, str, bytes, str]],
    *,
    include_direct_aerial: bool = True,
) -> dict:
    """Create a V5 manifest aligned with PROJECT.md Interface Contract 1."""
    assets: list[dict] = []
    for asset_id, filename, payload, kind in hosted_assets:
        assets.append(
            {
                "id": asset_id,
                "edition": edition,
                "kind": kind,
                "format": "pmtiles" if filename.endswith(".pmtiles") else "geojson",
                "delivery_mode": "hosted",
                "url": f"https://maps.provincetown-ma.gov/v1/maps/editions/{asset_id}/{edition}/{filename}",
                "sha256": sha256_hex(payload),
                "size_bytes": len(payload),
                "bounds": [-70.26, 42.02, -70.12, 42.10],
                "minzoom": 0,
                "maxzoom": 14,
                "crs": "EPSG:4326",
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "Public Domain",
                    "attribution": "NOAA / Town of Provincetown",
                },
                "parents": [{"id": "basemap.nautical", "edition": "2026-12-14.1"}],
            }
        )
    if include_direct_aerial:
        assets.append(
            {
                "id": "imagery.aerial",
                "edition": edition,
                "kind": "raster",
                "format": "xyz",
                "delivery_mode": "direct",
                "url": "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/MassGIS_2023_Aerial/MapServer/tile/{z}/{y}/{x}",
                "bounds": [-70.26, 42.02, -70.12, 42.10],
                "minzoom": 0,
                "maxzoom": 19,
                "crs": "EPSG:3857",
                "rights": {
                    "access": "public",
                    "redistribution": "prohibited",
                    "license": "MassGIS Direct Use Only",
                    "attribution": "MassGIS Bureau of Geographic Information",
                },
                "parents": [{"id": "imagery.aerial", "edition": "2026-12-14.1"}],
            }
        )
    return {
        "schema_version": 1,
        "manifest_id": "provincetown-nautical",
        "edition": edition,
        "published_at": "2026-12-15T12:00:00Z",
        "assets": assets,
    }


def _raw_http_request(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    parsed = urlsplit(base_url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10.0)
    try:
        conn.request(method, path, body=body if body else None, headers=headers or {})
        resp = conn.getresponse()
        resp_body = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, resp_body
    finally:
        conn.close()


class KeyGrammarTests(unittest.TestCase):
    def test_valid_key_builders_and_immutability_classification(self) -> None:
        pub_asset = published_edition_key("basemap.nautical", "2026-12-15.1", "chart.pmtiles")
        self.assertEqual(pub_asset, "editions/basemap.nautical/2026-12-15.1/chart.pmtiles")
        self.assertEqual(validate_key_for_zone(BucketZone.PUBLISHED, pub_asset), pub_asset)
        self.assertTrue(is_immutable_published_key(pub_asset))

        pub_manifest = published_manifest_key("2026-12-15.1")
        self.assertEqual(pub_manifest, "manifests/2026-12-15.1/manifest.json")
        self.assertTrue(is_immutable_published_key(pub_manifest))

        pub_history = published_history_key("2026-12-15.1")
        self.assertEqual(pub_history, "manifests/history/2026-12-15.1.json")
        self.assertEqual(validate_key_for_zone(BucketZone.PUBLISHED, pub_history), pub_history)
        self.assertTrue(is_immutable_published_key(pub_history))

        pointer = published_current_pointer_key()
        self.assertEqual(pointer, "manifests/current.json")
        self.assertEqual(validate_key_for_zone(BucketZone.PUBLISHED, pointer), pointer)
        self.assertFalse(is_immutable_published_key(pointer))

        cand_asset = candidate_asset_key("run-20261215-01", "basemap.global", "2026-12-15.1", "world.pmtiles")
        self.assertEqual(validate_key_for_zone(BucketZone.CANDIDATES, cand_asset), cand_asset)
        self.assertFalse(is_immutable_published_key(cand_asset))

        cand_manifest = candidate_manifest_key("run-20261215-01", "2026-12-15.1")
        self.assertEqual(validate_key_for_zone(BucketZone.CANDIDATES, cand_manifest), cand_manifest)

        cand_report = candidate_report_key("run-20261215-01", "qa-report.json")
        self.assertEqual(validate_key_for_zone(BucketZone.CANDIDATES, cand_report), cand_report)

        cand_tmp = candidate_tmp_key("run-20261215-01", "scratch.bin")
        self.assertEqual(validate_key_for_zone(BucketZone.CANDIDATES, cand_tmp), cand_tmp)

        rest_orig = restricted_original_key("terrain.bathymetry-survey", "2026-12-14.1", "ccs-raw.tif")
        self.assertEqual(validate_key_for_zone(BucketZone.RESTRICTED, rest_orig), rest_orig)

        rest_work = restricted_working_key("terrain.bathymetry-edited", "2026-12-14.1", "merged.tif")
        self.assertEqual(validate_key_for_zone(BucketZone.RESTRICTED, rest_work), rest_work)

        rest_bak = restricted_backup_key("maps-delivery", "2026-12-15T12-00-00Z", "snapshot.tar.gz")
        self.assertEqual(validate_key_for_zone(BucketZone.RESTRICTED, rest_bak), rest_bak)

    def test_rejects_traversal_bad_chars_invalid_dates_and_cross_zone_keys(self) -> None:
        bad_asset_ids = ["", "A", "UPPER.case", "has..dots", "../escape", "a/b", "-leading"]
        for bad in bad_asset_ids:
            with self.assertRaises(ValueError, msg=f"Should reject asset_id {bad!r}"):
                validate_asset_id(bad)

        bad_editions = ["2026-12-15", "2026-02-30.1", "2026-13-01.1", "2026-12-15.1\n", "v1.0.0"]
        for bad in bad_editions:
            with self.assertRaises(ValueError, msg=f"Should reject edition {bad!r}"):
                validate_edition(bad)

        bad_filenames = ["", ".hidden", "../evil.json", "a/b.json", "a\\b.json", "a%2fb.json", "bad\x00.bin", "bad\n.json"]
        for bad in bad_filenames:
            with self.assertRaises(ValueError, msg=f"Should reject filename {bad!r}"):
                validate_filename(bad)

        cross_zone_cases = [
            (BucketZone.PUBLISHED, "builds/run-1/editions/basemap.global/2026-12-15.1/a.pmtiles"),
            (BucketZone.PUBLISHED, "originals/terrain.bathymetry-survey/2026-12-14.1/raw.tif"),
            (BucketZone.PUBLISHED, "editions/basemap.global/2026-12-15.1/../secret.json"),
            (BucketZone.PUBLISHED, "/editions/basemap.global/2026-12-15.1/a.pmtiles"),
            (BucketZone.PUBLISHED, "manifests/2026-12-15.1/other.json"),
            (BucketZone.CANDIDATES, "editions/basemap.global/2026-12-15.1/a.pmtiles"),
            (BucketZone.CANDIDATES, "originals/terrain.bathymetry-survey/2026-12-14.1/raw.tif"),
            (BucketZone.RESTRICTED, "editions/basemap.global/2026-12-15.1/a.pmtiles"),
            (BucketZone.RESTRICTED, "builds/run-1/reports/out.json"),
        ]
        for zone, key in cross_zone_cases:
            with self.assertRaises(ValueError, msg=f"Zone {zone} should reject {key!r}"):
                validate_key_for_zone(zone, key)

        self.assertEqual(validate_prefix_for_zone(BucketZone.PUBLISHED, ""), "")
        self.assertEqual(validate_prefix_for_zone(BucketZone.PUBLISHED, "editions/"), "editions/")
        with self.assertRaises(ValueError):
            validate_prefix_for_zone(BucketZone.PUBLISHED, "originals/")
        with self.assertRaises(ValueError):
            validate_prefix_for_zone(BucketZone.PUBLISHED, "editions/../originals/")

    def test_content_type_mapping(self) -> None:
        self.assertEqual(content_type_for_filename("chart.pmtiles"), "application/vnd.pmtiles")
        self.assertEqual(content_type_for_filename("manifest.json"), "application/json")
        self.assertEqual(content_type_for_filename("parcels.geojson"), "application/geo+json")
        self.assertEqual(content_type_for_filename("hillshade.png"), "image/png")
        self.assertEqual(content_type_for_filename("dem.webp"), "image/webp")
        self.assertEqual(content_type_for_filename("photo.jpg"), "image/jpeg")
        self.assertEqual(content_type_for_filename("photo.JPEG"), "image/jpeg")
        self.assertEqual(content_type_for_filename("tile.pbf"), "application/vnd.mapbox-vector-tile")
        self.assertEqual(content_type_for_filename("tile.mvt"), "application/vnd.mapbox-vector-tile")
        self.assertEqual(content_type_for_filename("grid.bin"), "application/octet-stream")

    def test_rejects_unicode_digits_invalid_backup_timestamps_and_unsafe_prefixes(self) -> None:
        # Unicode digits (Arabic-Indic, Fullwidth, Devanagari) must be rejected everywhere.
        for bad_edition in (
            "2026-12-15.\u0661",
            "2026-12-15.\uff12",
            "2026-12-15.\u0967",
            "\u0662\u0660\u0662\u0666-\u0661\u0662-\u0661\u0665.\u0661",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject Unicode edition {bad_edition!r}"):
                validate_edition(bad_edition)

        # Valid calendar backup timestamps pass (including leap year 2024-02-29).
        for good_ts in (
            "2026-12-15T12-00-00Z",
            "20261215T235959Z",
            "2024-02-29T00-00-00Z",
            "2026-12-15.1",
        ):
            self.assertEqual(validate_backup_timestamp(good_ts), good_ts)

        # Invalid calendar dates, invalid times, and Unicode digits in backup timestamps fail.
        for bad_ts in (
            "\u0662\u0660\u0662\u0666-\u0661\u0662-\u0661\u0665T\u0660\u0660-\u0660\u0660-\u0660\u0660Z",
            "2026-12-15.\u0661",
            "2026-02-30.1",
            "2026-99-99T99-99-99Z",
            "2026-02-29T12-00-00Z",
            "2026-12-15T24-00-00Z",
            "2026-12-15T12-60-00Z",
            "20261215T120060Z",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject backup timestamp {bad_ts!r}"):
                validate_backup_timestamp(bad_ts)

        # Prefix grammar rejects spaces, ?, #, bidi overrides, and non-ASCII characters.
        for bad_prefix in (
            "editions/has space/",
            "editions/a?b",
            "editions/a#b",
            "editions/a\u202eb/",
            "editions/caf\u00e9/",
            "editions/basemap.global/2026-12-15.\u0661/",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject prefix {bad_prefix!r}"):
                validate_prefix_for_zone(BucketZone.PUBLISHED, bad_prefix)


class PolicyAndRedactionTests(unittest.TestCase):
    def test_role_policy_is_strict_and_immutable(self) -> None:
        self.assertEqual(
            ROLE_POLICY[PrincipalRole.DELIVERY][BucketZone.PUBLISHED],
            frozenset({StorageOperation.HEAD, StorageOperation.GET}),
        )
        self.assertNotIn(BucketZone.CANDIDATES, ROLE_POLICY[PrincipalRole.DELIVERY])
        self.assertNotIn(BucketZone.RESTRICTED, ROLE_POLICY[PrincipalRole.DELIVERY])
        self.assertNotIn(BucketZone.RESTRICTED, ROLE_POLICY[PrincipalRole.BUILDER])
        self.assertIn(BucketZone.RESTRICTED, ROLE_POLICY[PrincipalRole.STEWARD])
        with self.assertRaises(TypeError):
            ROLE_POLICY[PrincipalRole.DELIVERY] = {}  # type: ignore[index]

    def test_delivery_env_loader_and_fail_fast_isolation(self) -> None:
        env_ok = {
            "MAPS_PUBLISHED_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_PUBLISHED_BUCKET": "map-published-prod-abc",
            "MAPS_PUBLISHED_REGION": "auto",
            "MAPS_PUBLISHED_ACCESS_KEY_ID": "ptown-pub-ro-id",
            "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "ptown-pub-ro-secret-val",
        }
        topo = TopologyConfig.for_delivery_from_env(env_ok)
        self.assertEqual(topo.role, PrincipalRole.DELIVERY)
        self.assertEqual(topo.get_bucket(BucketZone.PUBLISHED).bucket, "map-published-prod-abc")
        with self.assertRaises(StoragePermissionError):
            topo.get_bucket(BucketZone.CANDIDATES)
        with self.assertRaises(StoragePermissionError):
            topo.get_bucket(BucketZone.RESTRICTED)

        # Railway native READ_ONLY_* fallback works when MAPS_PUBLISHED_* not set.
        env_railway_ro = {
            "ENDPOINT": "https://t3.storageapi.dev",
            "BUCKET": "map-published-fallback",
            "REGION": "auto",
            "READ_ONLY_ACCESS_KEY_ID": "ro-fallback-id",
            "READ_ONLY_SECRET_ACCESS_KEY": "ro-fallback-secret",
            "ACCESS_KEY_ID": "rw-should-not-win",
            "SECRET_ACCESS_KEY": "rw-secret-should-not-win",
        }
        topo_ro = TopologyConfig.for_delivery_from_env(env_railway_ro)
        self.assertEqual(topo_ro.get_bucket(BucketZone.PUBLISHED).access_key_id, "ro-fallback-id")

        # Fail fast if candidate OR restricted vars leak into delivery environment.
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_delivery_from_env(
                {**env_ok, "MAPS_CANDIDATES_BUCKET": "map-candidates-prod"}
            )
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_delivery_from_env(
                {**env_ok, "MAPS_RESTRICTED_ACCESS_KEY_ID": "leaked-steward-key"}
            )

        # Fail fast on unconfigured env.example angle-bracket placeholders.
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_delivery_from_env(
                {**env_ok, "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "<set-in-railway-secret>"}
            )

    def test_builder_and_steward_env_loaders(self) -> None:
        builder_env = {
            "MAPS_CANDIDATES_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_CANDIDATES_BUCKET": "map-candidates-prod",
            "MAPS_CANDIDATES_ACCESS_KEY_ID": "cand-rw-id",
            "MAPS_CANDIDATES_SECRET_ACCESS_KEY": "cand-rw-secret",
            "MAPS_PUBLISHED_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_PUBLISHED_BUCKET": "map-published-prod",
            "MAPS_PUBLISHED_ACCESS_KEY_ID": "pub-rw-id",
            "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "pub-rw-secret",
        }
        topo_b = TopologyConfig.for_builder_from_env(builder_env)
        self.assertEqual(topo_b.role, PrincipalRole.BUILDER)
        self.assertEqual(topo_b.get_bucket(BucketZone.CANDIDATES).bucket, "map-candidates-prod")
        self.assertEqual(topo_b.get_bucket(BucketZone.PUBLISHED).bucket, "map-published-prod")

        # Builder must fail fast if restricted env var exists.
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_builder_from_env(
                {**builder_env, "MAPS_RESTRICTED_BUCKET": "map-restricted-prod"}
            )

        # Builder must fail fast if candidates & published share a bucket name.
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_builder_from_env(
                {**builder_env, "MAPS_PUBLISHED_BUCKET": "map-candidates-prod"}
            )

        # Steward loads all three distinct zones and rejects collisions.
        steward_env = {
            **builder_env,
            "MAPS_RESTRICTED_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_RESTRICTED_BUCKET": "map-restricted-prod",
            "MAPS_RESTRICTED_ACCESS_KEY_ID": "rest-rw-id",
            "MAPS_RESTRICTED_SECRET_ACCESS_KEY": "rest-rw-secret",
        }
        topo_s = TopologyConfig.for_steward_from_env(steward_env)
        self.assertEqual(len(topo_s.buckets), 3)
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_steward_from_env(
                {**steward_env, "MAPS_RESTRICTED_BUCKET": "map-published-prod"}
            )

    def test_repr_and_errors_redact_secrets_and_local_paths(self) -> None:
        cfg = BucketConfig(
            zone=BucketZone.PUBLISHED,
            bucket="map-published-test",
            endpoint="https://t3.storageapi.dev",
            access_key_id="ptown-super-key-id-99",
            secret_access_key="ptown-super-secret-value-99",
        )
        text = repr(cfg)
        self.assertNotIn("ptown-super-key-id-99", text)
        self.assertNotIn("ptown-super-secret-value-99", text)
        self.assertIn("[REDACTED]", text)

        raw = (
            "Authorization: AWS4-HMAC-SHA256 Credential=mykey/20261215/auto/s3/aws4_request, "
            "SignedHeaders=host;x-amz-date, Signature=abcdef0123456789 "
            "SECRET_ACCESS_KEY=mysecret999 API_KEY=\"quotedsecret777\" X-Amz-Signature=deadbeef "
            "path=/home/alice/private.key other=/Users/bob/creds.txt"
        )
        redacted = redact_secrets(raw)
        for forbidden in (
            "mykey",
            "abcdef0123456789",
            "mysecret999",
            "quotedsecret777",
            "deadbeef",
            "/home/alice",
            "/Users/bob",
        ):
            self.assertNotIn(forbidden, redacted)

        err = StorageError(raw)
        self.assertNotIn("mysecret999", str(err))
        self.assertNotIn("/home/alice", str(err))

    def test_delivery_rejects_rw_fallback_mixed_pairs_empty_forbidden_vars_and_bad_endpoints(
        self,
    ) -> None:
        base_delivery = {
            "ENDPOINT": "https://t3.storageapi.dev",
            "BUCKET": "map-published-prod",
            "REGION": "auto",
        }
        # Delivery MUST NEVER fall back to read-write ACCESS_KEY_ID / SECRET_ACCESS_KEY.
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_delivery_from_env(
                {
                    **base_delivery,
                    "ACCESS_KEY_ID": "rw-admin-key-id",
                    "SECRET_ACCESS_KEY": "rw-admin-secret-key",
                }
            )
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_delivery_from_env(
                {
                    **base_delivery,
                    "READ_ONLY_ACCESS_KEY_ID": "",
                    "READ_ONLY_SECRET_ACCESS_KEY": "   ",
                    "ACCESS_KEY_ID": "rw-admin-key-id",
                    "SECRET_ACCESS_KEY": "rw-admin-secret-key",
                }
            )

        # Mixed / half-paired credentials across namespaces must be rejected.
        mixed_cases = (
            {
                **base_delivery,
                "MAPS_PUBLISHED_ACCESS_KEY_ID": "pub-ro-id-only",
                "SECRET_ACCESS_KEY": "unrelated-rw-secret",
            },
            {
                **base_delivery,
                "MAPS_PUBLISHED_ACCESS_KEY_ID": "pub-ro-id-only",
                "READ_ONLY_SECRET_ACCESS_KEY": "ro-secret-other-ns",
            },
            {
                **base_delivery,
                "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "pub-ro-secret-only",
                "READ_ONLY_ACCESS_KEY_ID": "ro-id",
                "READ_ONLY_SECRET_ACCESS_KEY": "ro-secret",
            },
            {
                **base_delivery,
                "READ_ONLY_ACCESS_KEY_ID": "ro-id-only",
                "SECRET_ACCESS_KEY": "unrelated-rw-secret",
            },
        )
        for bad_env in mixed_cases:
            with self.assertRaises(StorageConfigurationError, msg=f"Should reject mixed env {sorted(bad_env)}"):
                TopologyConfig.for_delivery_from_env(bad_env)

        # Empty or whitespace-only forbidden env vars MUST fail fast for delivery and builder.
        valid_delivery = {
            "MAPS_PUBLISHED_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_PUBLISHED_BUCKET": "map-published-prod",
            "MAPS_PUBLISHED_REGION": "auto",
            "MAPS_PUBLISHED_ACCESS_KEY_ID": "pub-ro-id",
            "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "pub-ro-secret",
        }
        for leaked in (
            {"MAPS_CANDIDATES_BUCKET": ""},
            {"MAPS_CANDIDATES_ENDPOINT": "   "},
            {"MAPS_RESTRICTED_BUCKET": ""},
            {"MAPS_RESTRICTED_ACCESS_KEY_ID": "\t "},
        ):
            with self.assertRaises(StorageConfigurationError):
                TopologyConfig.for_delivery_from_env({**valid_delivery, **leaked})

        valid_builder = {
            "MAPS_CANDIDATES_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_CANDIDATES_BUCKET": "map-candidates-prod",
            "MAPS_CANDIDATES_ACCESS_KEY_ID": "cand-rw-id",
            "MAPS_CANDIDATES_SECRET_ACCESS_KEY": "cand-rw-secret",
            "MAPS_PUBLISHED_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_PUBLISHED_BUCKET": "map-published-prod",
            "MAPS_PUBLISHED_ACCESS_KEY_ID": "pub-rw-id",
            "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "pub-rw-secret",
        }
        for leaked in ({"MAPS_RESTRICTED_BUCKET": ""}, {"MAPS_RESTRICTED_ENDPOINT": "   "}):
            with self.assertRaises(StorageConfigurationError):
                TopologyConfig.for_builder_from_env({**valid_builder, **leaked})
        with self.assertRaises(StorageConfigurationError):
            TopologyConfig.for_builder_from_env(
                {k: v for k, v in valid_builder.items() if k != "MAPS_CANDIDATES_SECRET_ACCESS_KEY"}
            )

        # BucketConfig must reject endpoint URLs with userinfo, path, query, or fragment.
        for bad_endpoint in (
            "https://admin:SUPER_URL_PASSWORD_123@t3.storageapi.dev",
            "https://tokenonly@t3.storageapi.dev",
            "https://@t3.storageapi.dev",
            "https://t3.storageapi.dev/bucket-path",
            "https://t3.storageapi.dev?foo=bar",
            "https://t3.storageapi.dev?",
            "https://t3.storageapi.dev#frag",
            "https://t3.storageapi.dev#",
            "https://t3.storageapi.dev:notaport",
        ):
            with self.assertRaises(StorageConfigurationError, msg=f"Should reject endpoint {bad_endpoint!r}") as ctx:
                BucketConfig(
                    zone=BucketZone.PUBLISHED,
                    bucket="map-published-test",
                    endpoint=bad_endpoint,
                    access_key_id="valid-id",
                    secret_access_key="valid-secret",
                )
            self.assertNotIn("SUPER_URL_PASSWORD_123", str(ctx.exception))

        # Trailing slash and IPv6 endpoints remain valid.
        cfg_slash = BucketConfig(
            zone=BucketZone.PUBLISHED,
            bucket="map-published-test",
            endpoint="https://t3.storageapi.dev/",
            access_key_id="valid-id",
            secret_access_key="valid-secret",
        )
        self.assertEqual(cfg_slash.endpoint, "https://t3.storageapi.dev/")

    def test_redaction_covers_json_dict_bearer_basic_tigris_url_userinfo_and_rotation_errors(
        self,
    ) -> None:
        synthetic_tid = "tid_" + "ABCDEF0123456789" * 3
        synthetic_tsec = "tsec_" + "XYZ9876543210+abc/def" * 3 + "=="
        samples = [
            '{"secret_access_key": "MY_JSON_SECRET_999", "access_key_id": "MY_JSON_KEY_888"}',
            "{'secret_access_key': 'PY_DICT_SECRET_777', 'access_key_id': 'PY_DICT_KEY_666'}",
            "Authorization: Bearer super_secret_bearer_token_12345",
            "Authorization: Basic dXNlcjpzdXBlcl9zZWNyZXQ==",
            f"Unexpected Tigris error with {synthetic_tid} and {synthetic_tsec}!",
            "Request failed for https://myuser:MY_URL_PASS_555@t3.storageapi.dev/bucket",
            "Request failed for https://myuser:p@ssWORD_888@t3.storageapi.dev/bucket2",
            "Request failed for http://solo_token_val@127.0.0.1:8080/x",
        ]
        combined = "\n".join(samples)
        scrubbed = redact_secrets(combined)
        for secret in (
            "MY_JSON_SECRET_999",
            "MY_JSON_KEY_888",
            "PY_DICT_SECRET_777",
            "PY_DICT_KEY_666",
            "super_secret_bearer_token_12345",
            "dXNlcjpzdXBlcl9zZWNyZXQ==",
            synthetic_tid,
            synthetic_tsec,
            "MY_URL_PASS_555",
            "ssWORD_888",
            "solo_token_val",
        ):
            self.assertNotIn(secret, scrubbed, f"Secret leaked after redaction: {secret!r}")

        # Safe URLs without userinfo (including '@' inside query string) are preserved.
        safe_url = "https://t3.storageapi.dev/bucket?note=public"
        self.assertEqual(redact_secrets(safe_url), safe_url)
        self.assertIn("https://<redacted>@t3.storageapi.dev/bucket", scrubbed)

        # CredentialRegistry.rotate_principal errors must not leak raw access_key_id.
        reg = CredentialRegistry()
        reg.add_principal(Principal("existing-secret-key-id-1", "sec-1", {"b": frozenset({"GetObject"})}))
        reg.add_principal(Principal("existing-secret-key-id-2", "sec-2", {"b": frozenset({"GetObject"})}))
        with self.assertRaises(KeyError) as missing_ctx:
            reg.rotate_principal("missing-sensitive-key-id", "new-id", "new-sec")
        self.assertNotIn("missing-sensitive-key-id", str(missing_ctx.exception))
        with self.assertRaises(ValueError) as dup_ctx:
            reg.rotate_principal("existing-secret-key-id-1", "existing-secret-key-id-2", "new-sec")
        self.assertNotIn("existing-secret-key-id-2", str(dup_ctx.exception))


class SigV4CryptoTests(unittest.TestCase):
    def test_sign_and_verify_round_trip_and_tamper_rejections(self) -> None:
        key_id = "ptown-sigv4-key"
        secret = "ptown-sigv4-secret-material-42"
        fixed_now = datetime(2026, 12, 15, 18, 30, 0, tzinfo=timezone.utc)
        amz_date = fixed_now.strftime("%Y%m%dT%H%M%SZ")
        body = b"provincetown-pmtiles-sample-bytes"
        path = "/map-published/editions/basemap.nautical/2026-12-15.1/chart.pmtiles"
        query = [("prefix", "editions/"), ("list-type", "2")]

        signed = sign_s3_request(
            "PUT",
            path,
            query,
            {"Host": "t3.storageapi.dev", "Content-Type": "application/vnd.pmtiles"},
            body,
            access_key_id=key_id,
            secret_access_key=secret,
            region="auto",
            amz_date=amz_date,
        )
        verified = verify_s3_request(
            "PUT",
            path,
            query,
            signed,
            body,
            lookup_secret=lambda k: secret if k == key_id else None,
            expected_region="auto",
            now=fixed_now,
        )
        self.assertEqual(verified, key_id)

        # Canonical query ordering is deterministic regardless of input order.
        self.assertEqual(
            canonical_query_string([("b", "2"), ("a", "1")]),
            canonical_query_string({"a": "1", "b": "2"}),
        )
        self.assertEqual(canonical_uri("/bucket/a%20b/c"), "/bucket/a%20b/c")

        # Tampered signature -> SignatureDoesNotMatch
        bad_sig = dict(signed)
        bad_sig["authorization"] = bad_sig["authorization"][:-4] + "0000"
        with self.assertRaises(SigV4AuthError) as ctx:
            verify_s3_request(
                "PUT",
                path,
                query,
                bad_sig,
                body,
                lookup_secret=lambda k: secret if k == key_id else None,
                expected_region="auto",
                now=fixed_now,
            )
        self.assertEqual(ctx.exception.code, "SignatureDoesNotMatch")

        # Tampered body bytes -> XAmzContentSHA256Mismatch
        with self.assertRaises(SigV4AuthError) as ctx:
            verify_s3_request(
                "PUT",
                path,
                query,
                signed,
                body + b"X",
                lookup_secret=lambda k: secret if k == key_id else None,
                expected_region="auto",
                now=fixed_now,
            )
        self.assertEqual(ctx.exception.code, "XAmzContentSHA256Mismatch")

        # Clock skew > 900s -> RequestTimeTooSkewed
        with self.assertRaises(SigV4AuthError) as ctx:
            verify_s3_request(
                "PUT",
                path,
                query,
                signed,
                body,
                lookup_secret=lambda k: secret if k == key_id else None,
                expected_region="auto",
                now=fixed_now + timedelta(seconds=901),
            )
        self.assertEqual(ctx.exception.code, "RequestTimeTooSkewed")

        # Unknown key -> InvalidAccessKeyId
        with self.assertRaises(SigV4AuthError) as ctx:
            verify_s3_request(
                "PUT",
                path,
                query,
                signed,
                body,
                lookup_secret=lambda _k: None,
                expected_region="auto",
                now=fixed_now,
            )
        self.assertEqual(ctx.exception.code, "InvalidAccessKeyId")

        # Missing Authorization -> AccessDenied
        no_auth = {k: v for k, v in signed.items() if k != "authorization"}
        with self.assertRaises(SigV4AuthError) as ctx:
            verify_s3_request(
                "PUT",
                path,
                query,
                no_auth,
                body,
                lookup_secret=lambda k: secret if k == key_id else None,
                expected_region="auto",
                now=fixed_now,
            )
        self.assertEqual(ctx.exception.code, "AccessDenied")

    def test_rejects_unicode_amz_date_and_unsigned_x_amz_headers(self) -> None:
        key_id = "ptown-sigv4-key"
        secret = "ptown-sigv4-secret-material-42"
        fixed_now = datetime(2026, 12, 15, 18, 30, 0, tzinfo=timezone.utc)
        amz_date = fixed_now.strftime("%Y%m%dT%H%M%SZ")
        body = b"unsigned-amz-header-test"
        path = "/map-published/editions/basemap.global/2026-12-15.1/chart.pmtiles"

        # Unicode digits and bogus calendar dates in amz_date rejected at signing time.
        for bad_date in (
            "\u0662\u0660\u0662\u0666\u0661\u0662\u0661\u0665T\u0661\u0668\u0663\u0660\u0660\u0660Z",
            "20260230T120000Z",
            "20261215T250000Z",
        ):
            with self.assertRaises(ValueError):
                sign_s3_request(
                    "PUT",
                    path,
                    None,
                    {"Host": "t3.storageapi.dev"},
                    body,
                    access_key_id=key_id,
                    secret_access_key=secret,
                    region="auto",
                    amz_date=bad_date,
                )

        # Injecting an unsigned x-amz-* header after signing must be rejected with 403.
        signed = sign_s3_request(
            "PUT",
            path,
            None,
            {"Host": "t3.storageapi.dev"},
            body,
            access_key_id=key_id,
            secret_access_key=secret,
            region="auto",
            amz_date=amz_date,
        )
        tampered = dict(signed)
        tampered["x-amz-meta-sha256"] = "0" * 64
        with self.assertRaises(SigV4AuthError) as ctx:
            verify_s3_request(
                "PUT",
                path,
                None,
                tampered,
                body,
                lookup_secret=lambda k: secret if k == key_id else None,
                expected_region="auto",
                now=fixed_now,
            )
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, "AuthorizationHeaderMalformed")


class LiveLocalS3IntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="m2_s3_test_")
        self.tmp_path = Path(self._tmp.name)
        self.server = LocalS3V4Server(self.tmp_path / "s3data", region="auto")
        self.cand_bucket = "map-candidates-test"
        self.pub_bucket = "map-published-test"
        self.rest_bucket = "map-restricted-test"

        self.server.add_bucket(self.cand_bucket, zone=BucketZone.CANDIDATES)
        self.server.add_bucket(self.pub_bucket, zone=BucketZone.PUBLISHED)
        self.server.add_bucket(self.rest_bucket, zone=BucketZone.RESTRICTED)

        self.builder_key = ("ptown-builder-key-01", "ptown-builder-secret-01")
        self.delivery_key = ("ptown-delivery-ro-01", "ptown-delivery-ro-secret-01")
        self.steward_key = ("ptown-steward-key-01", "ptown-steward-secret-01")

        self.server.add_principal(
            *self.builder_key,
            permissions={
                self.cand_bucket: ALL_S3_ACTIONS,
                self.pub_bucket: BUILDER_PUBLISHED_ACTIONS,
            },
        )
        self.server.add_principal(
            *self.delivery_key,
            permissions={
                self.pub_bucket: DELIVERY_PUBLISHED_ACTIONS,
            },
        )
        self.server.add_principal(
            *self.steward_key,
            permissions={
                self.cand_bucket: ALL_S3_ACTIONS,
                self.pub_bucket: ALL_S3_ACTIONS,
                self.rest_bucket: ALL_S3_ACTIONS,
            },
        )
        self.server.start()

    def tearDown(self) -> None:
        self.server.stop()
        self._tmp.cleanup()

    def _client(
        self,
        zone: BucketZone,
        bucket: str,
        creds: tuple[str, str],
        *,
        addressing_style: str = "path",
        endpoint: str | None = None,
        connect_host: str | None = None,
    ) -> S3V4Client:
        return S3V4Client(
            BucketConfig(
                zone=zone,
                bucket=bucket,
                endpoint=endpoint or self.server.url,
                access_key_id=creds[0],
                secret_access_key=creds[1],
                region="auto",
                addressing_style=addressing_style,
                connect_host=connect_host,
            )
        )

    def test_virtual_hosted_and_path_style_sigv4_end_to_end(self) -> None:
        key = published_edition_key("basemap.global", "2026-12-15.1", "world.pmtiles")
        payload = b"PMTiles-virtual-host-check-" + (b"0123456789abcdef" * 512)

        # Virtual-hosted SigV4 routed to loopback via connect_host!
        vhost_client = self._client(
            BucketZone.PUBLISHED,
            self.pub_bucket,
            self.builder_key,
            addressing_style="virtual",
            endpoint=f"http://s3.localtest.invalid:{self.server.port}",
            connect_host="127.0.0.1",
        )
        self.assertEqual(vhost_client.addressing_style, "virtual")
        self.assertEqual(
            vhost_client.host_header,
            f"{self.pub_bucket}.s3.localtest.invalid:{self.server.port}",
        )

        meta = vhost_client.put_object(
            key, payload, content_type="application/vnd.pmtiles", if_none_match="*"
        )
        self.assertEqual(meta.size, len(payload))
        self.assertEqual(meta.metadata["sha256"], sha256_hex(payload))

        head = vhost_client.head_object(key)
        self.assertEqual(head.size, len(payload))
        self.assertEqual(head.etag, f'"{sha256_hex(payload)}"')

        # Streaming partial range read over virtual-hosted SigV4
        with vhost_client.open_range(key, 100, 355, chunk_size=64) as stream:
            self.assertEqual(stream.status, 206)
            self.assertEqual(stream.content_range, f"bytes 100-355/{len(payload)}")
            chunks = list(stream)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b"".join(chunks), payload[100:356])

        # ListObjectsV2 over virtual-hosted SigV4
        listed = vhost_client.list_objects(prefix="editions/basemap.global/")
        self.assertEqual(listed.key_names, [key])

        # Path-style client reads identical object and verifies 304 Not Modified & 416 Range
        path_client = self._client(BucketZone.PUBLISHED, self.pub_bucket, self.delivery_key)
        self.assertEqual(path_client.addressing_style, "path")
        got = path_client.get_object(key)
        self.assertEqual(got.body, payload)

        with self.assertRaises(NotModifiedError) as nm_ctx:
            path_client.get_object(key, if_none_match=head.etag)
        self.assertEqual(nm_ctx.exception.etag, head.etag)

        with self.assertRaises(RangeNotSatisfiableError) as rng_ctx:
            path_client.get_object(key, byte_range=(len(payload) + 10, len(payload) + 20))
        self.assertEqual(rng_ctx.exception.total_size, len(payload))

    def test_four_principal_three_bucket_access_matrix_and_anonymous_denial(self) -> None:
        # 1. Builder: candidates R/W/List/Delete, published immutable write + read + list, restricted DENIED
        builder_cand = ScopedObjectStore(
            self._client(BucketZone.CANDIDATES, self.cand_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.CANDIDATES,
        )
        builder_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.PUBLISHED,
        )
        cand_key = candidate_asset_key("b-001", "basemap.nautical", "2026-12-15.1", "chart.pmtiles")
        pub_key = published_edition_key("basemap.nautical", "2026-12-15.1", "chart.pmtiles")
        data = b"nautical-chart-bytes-" * 200

        builder_cand.put_object(cand_key, data, content_type="application/vnd.pmtiles")
        self.assertEqual(builder_cand.get_object(cand_key).body, data)
        self.assertEqual(builder_cand.list_objects(prefix="builds/b-001/").key_names, [cand_key])
        builder_cand.delete_object(cand_key)
        with self.assertRaises(ObjectNotFoundError):
            builder_cand.head_object(cand_key)

        builder_pub.put_immutable(pub_key, data)
        self.assertEqual(builder_pub.list_objects(prefix="editions/").key_names, [pub_key])

        # Builder cannot delete published without allow_retention_delete (wrapper AND server deny!)
        with self.assertRaises(StoragePermissionError):
            builder_pub.delete_object(pub_key)
        raw_builder_pub = self._client(BucketZone.PUBLISHED, self.pub_bucket, self.builder_key)
        with self.assertRaises(StoragePermissionError):
            raw_builder_pub.delete_object(pub_key)

        # Builder denied map-restricted (BOTH wrapper AND raw S3v4 403!)
        builder_rest_wrapper = ScopedObjectStore(
            self._client(BucketZone.RESTRICTED, self.rest_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.RESTRICTED,
        )
        rest_key = restricted_original_key("terrain.bathymetry-survey", "2026-12-14.1", "ccs.tif")
        with self.assertRaises(StoragePermissionError):
            builder_rest_wrapper.put_object(rest_key, b"restricted")
        raw_builder_rest = self._client(BucketZone.RESTRICTED, self.rest_bucket, self.builder_key)
        with self.assertRaises(StoragePermissionError) as ctx:
            raw_builder_rest.put_object(rest_key, b"restricted")
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(StoragePermissionError):
            raw_builder_rest.list_objects()

        # 2. Steward: full access to map-restricted
        steward_rest = ScopedObjectStore(
            self._client(BucketZone.RESTRICTED, self.rest_bucket, self.steward_key),
            role=PrincipalRole.STEWARD,
            zone=BucketZone.RESTRICTED,
        )
        steward_rest.put_immutable(rest_key, b"ccs-bathymetry-restricted-original")
        self.assertEqual(steward_rest.head_object(rest_key).size, 34)
        self.assertEqual(steward_rest.list_objects(prefix="originals/").key_names, [rest_key])

        # 3. Delivery: HEAD/GET/Range ONLY on map-published; denied write/delete/list and denied candidates/restricted
        delivery_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.delivery_key),
            role=PrincipalRole.DELIVERY,
            zone=BucketZone.PUBLISHED,
        )
        self.assertEqual(delivery_pub.head_object(pub_key).size, len(data))
        self.assertEqual(delivery_pub.get_object(pub_key, byte_range=(0, 31)).body, data[:32])
        with self.assertRaises(StoragePermissionError):
            delivery_pub.put_object(pub_key, b"overwrite")
        with self.assertRaises(StoragePermissionError):
            delivery_pub.delete_object(pub_key)
        with self.assertRaises(StoragePermissionError):
            delivery_pub.list_objects()

        # Raw S3v4 client using delivery RO creds is ALSO rejected by server with HTTP 403!
        raw_delivery_pub = self._client(BucketZone.PUBLISHED, self.pub_bucket, self.delivery_key)
        for op_fn in (
            lambda: raw_delivery_pub.put_object(pub_key, b"overwrite"),
            lambda: raw_delivery_pub.delete_object(pub_key),
            lambda: raw_delivery_pub.list_objects(),
        ):
            with self.assertRaises(StoragePermissionError) as err_ctx:
                op_fn()
            self.assertEqual(err_ctx.exception.status, 403)

        raw_delivery_cand = self._client(BucketZone.CANDIDATES, self.cand_bucket, self.delivery_key)
        with self.assertRaises(StoragePermissionError) as err_ctx:
            raw_delivery_cand.list_objects()
        self.assertEqual(err_ctx.exception.status, 403)

        raw_delivery_rest = self._client(BucketZone.RESTRICTED, self.rest_bucket, self.delivery_key)
        with self.assertRaises(StoragePermissionError) as err_ctx:
            raw_delivery_rest.get_object(rest_key)
        self.assertEqual(err_ctx.exception.status, 403)

        # 4. Anonymous raw HTTP requests (GET, HEAD, PUT, DELETE, LIST) against ALL 3 buckets -> real HTTP 403 XML!
        for bucket, sample_key in (
            (self.cand_bucket, cand_key),
            (self.pub_bucket, pub_key),
            (self.rest_bucket, rest_key),
        ):
            for method, target, body in (
                ("GET", f"/{bucket}?list-type=2", b""),
                ("GET", f"/{bucket}/{sample_key}", b""),
                ("HEAD", f"/{bucket}/{sample_key}", b""),
                ("PUT", f"/{bucket}/{sample_key}", b"anon-write"),
                ("DELETE", f"/{bucket}/{sample_key}", b""),
            ):
                status, _, resp_body = _raw_http_request(
                    self.server.url, method, target, body=body
                )
                self.assertEqual(
                    status, 403, f"Anonymous {method} {target} must return 403, got {status}"
                )
                if method != "HEAD":
                    root = ET.fromstring(resp_body)
                    self.assertEqual(root.findtext("Code"), "AccessDenied")

    def test_immutability_and_conditional_pointer_updates(self) -> None:
        builder_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.PUBLISHED,
        )
        key = published_edition_key("basemap.shoals", "2026-12-15.1", "shoals.pmtiles")
        original = b"original-immutable-payload"
        builder_pub.put_immutable(key, original)

        # Second write to same immutable key fails with 412 PreconditionFailedError
        with self.assertRaises(PreconditionFailedError) as ctx:
            builder_pub.put_immutable(key, b"tampered-payload")
        self.assertEqual(ctx.exception.status, 412)
        self.assertEqual(builder_pub.get_object(key).body, original)

        # put_immutable refuses mutable manifests/current.json
        with self.assertRaises(ValueError):
            builder_pub.put_immutable(published_current_pointer_key(), b"{}")

        # Conditional If-Match on manifests/current.json
        ptr_key = published_current_pointer_key()
        meta1 = builder_pub.put_object(
            ptr_key, b'{"edition":"2026-12-14.1"}', content_type="application/json", if_none_match="*"
        )
        meta2 = builder_pub.put_object(
            ptr_key, b'{"edition":"2026-12-15.1"}', content_type="application/json", if_match=meta1.etag
        )
        self.assertNotEqual(meta1.etag, meta2.etag)

        # Stale ETag rejected with 412
        with self.assertRaises(PreconditionFailedError):
            builder_pub.put_object(
                ptr_key, b'{"edition":"2026-12-16.1"}', content_type="application/json", if_match=meta1.etag
            )

    def test_live_credential_rotation_revokes_old_key_independently(self) -> None:
        builder_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.PUBLISHED,
        )
        key = published_edition_key("basemap.global", "2026-12-15.1", "world.pmtiles")
        builder_pub.put_immutable(key, b"rotation-test-data")

        old_delivery = self._client(BucketZone.PUBLISHED, self.pub_bucket, self.delivery_key)
        self.assertEqual(old_delivery.get_object(key).body, b"rotation-test-data")

        # Rotate delivery RO key independently
        new_delivery_creds = ("ptown-delivery-ro-02", "ptown-delivery-ro-secret-02")
        self.server.rotate_principal(self.delivery_key[0], *new_delivery_creds)

        # Old delivery key immediately rejected with 403 InvalidAccessKeyId
        with self.assertRaises(StoragePermissionError) as ctx:
            old_delivery.get_object(key)
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, "InvalidAccessKeyId")

        # New delivery key succeeds immediately; builder key stays unaffected
        new_delivery = self._client(BucketZone.PUBLISHED, self.pub_bucket, new_delivery_creds)
        self.assertEqual(new_delivery.get_object(key).body, b"rotation-test-data")
        self.assertEqual(builder_pub.head_object(key).size, 18)

    def test_isolated_edition_restore_corrupt_detection_rollback_and_fixture_cost(self) -> None:
        builder_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.PUBLISHED,
        )
        delivery_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.delivery_key),
            role=PrincipalRole.DELIVERY,
            zone=BucketZone.PUBLISHED,
        )
        steward_rest = ScopedObjectStore(
            self._client(BucketZone.RESTRICTED, self.rest_bucket, self.steward_key),
            role=PrincipalRole.STEWARD,
            zone=BucketZone.RESTRICTED,
        )
        builder_cand = ScopedObjectStore(
            self._client(BucketZone.CANDIDATES, self.cand_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.CANDIDATES,
        )

        # Seed two immutable editions (2026-12-14.1 and 2026-12-15.1)
        ed1_global = b"ED1-GLOBAL-PMTILES-" + (b"\x11\x22\x33\x44" * 4096)
        ed1_nautical = b"ED1-NAUTICAL-PMTILES-" + (b"\x55\x66\x77\x88" * 8192)
        ed2_global = b"ED2-GLOBAL-PMTILES-" + (b"\xaa\xbb\xcc\xdd" * 4096)
        ed2_nautical = b"ED2-NAUTICAL-PMTILES-" + (b"\xee\xff\x00\x11" * 8192)

        def _publish_edition(edition: str, g_bytes: bytes, n_bytes: bytes) -> dict:
            builder_pub.put_immutable(
                published_edition_key("basemap.global", edition, "global.pmtiles"), g_bytes
            )
            builder_pub.put_immutable(
                published_edition_key("basemap.nautical", edition, "nautical.pmtiles"), n_bytes
            )
            manifest = _build_manifest_doc(
                edition,
                [
                    ("basemap.global", "global.pmtiles", g_bytes, "vector"),
                    ("basemap.nautical", "nautical.pmtiles", n_bytes, "vector"),
                ],
                include_direct_aerial=True,
            )
            manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
            builder_pub.put_immutable(published_manifest_key(edition), manifest_bytes)
            return manifest

        _publish_edition("2026-12-14.1", ed1_global, ed1_nautical)
        _publish_edition("2026-12-15.1", ed2_global, ed2_nautical)

        # Also stage a candidate artifact and restricted original for fixture cost accounting
        cand_blob = b"CANDIDATE-STAGE-" * 2048
        rest_blob = b"RESTRICTED-CCS-" * 1024
        builder_cand.put_object(
            candidate_asset_key("build-20261215", "basemap.nautical", "2026-12-15.1", "nautical.pmtiles"),
            cand_blob,
        )
        steward_rest.put_immutable(
            restricted_original_key("terrain.bathymetry-survey", "2026-12-14.1", "ccs-bathy.tif"),
            rest_blob,
        )

        # Switch live pointer to 2026-12-15.1
        sw1 = switch_manifest_pointer(builder_pub, "2026-12-15.1", actor="release-bot")
        self.assertIsNone(sw1.previous_edition)
        self.assertEqual(sw1.target_edition, "2026-12-15.1")
        self.assertEqual(sw1.verified_assets, 2)

        # Restore EARLIER edition 2026-12-14.1 into an isolated directory using read-only delivery store!
        restore_dir = self.tmp_path / "isolated-restore-2026-12-14.1"
        report = restore_edition_isolated(delivery_pub, "2026-12-14.1", restore_dir)
        self.assertTrue(report.current_pointer_unchanged)
        self.assertEqual(report.current_edition_before, "2026-12-15.1")
        self.assertEqual(report.current_edition_after, "2026-12-15.1")
        self.assertEqual(report.current_etag_before, report.current_etag_after)
        self.assertEqual(report.verified_checksums, 2)
        self.assertEqual(report.skipped_direct_assets, ("imagery.aerial",))

        restored_global = (restore_dir / "editions/basemap.global/2026-12-14.1/global.pmtiles").read_bytes()
        restored_nautical = (restore_dir / "editions/basemap.nautical/2026-12-14.1/nautical.pmtiles").read_bytes()
        self.assertEqual(restored_global, ed1_global)
        self.assertEqual(restored_nautical, ed1_nautical)
        self.assertTrue((restore_dir / "manifests/2026-12-14.1/manifest.json").is_file())

        # Refuses non-empty target directory unless allow_existing_target=True
        with self.assertRaises(StorageError):
            restore_edition_isolated(delivery_pub, "2026-12-14.1", restore_dir)

        # Corrupt asset detection during isolated restore
        bad_manifest = _build_manifest_doc(
            "2026-12-13.1",
            [("basemap.global", "global.pmtiles", b"actual-bytes", "vector")],
            include_direct_aerial=False,
        )
        bad_manifest["assets"][0]["sha256"] = "0" * 64
        builder_pub.put_immutable(
            published_edition_key("basemap.global", "2026-12-13.1", "global.pmtiles"),
            b"actual-bytes",
        )
        builder_pub.put_immutable(
            published_manifest_key("2026-12-13.1"),
            json.dumps(bad_manifest).encode("utf-8"),
        )
        corrupt_dir = self.tmp_path / "isolated-restore-corrupt"
        with self.assertRaises(StorageError):
            restore_edition_isolated(delivery_pub, "2026-12-13.1", corrupt_dir)
        self.assertFalse(
            (corrupt_dir / "editions/basemap.global/2026-12-13.1/global.pmtiles").exists()
        )

        # Verified pointer rollback to 2026-12-14.1 and stale ETag conflict check
        stale_etag = '"0000000000000000000000000000000000000000000000000000000000000000"'
        with self.assertRaises(PreconditionFailedError):
            switch_manifest_pointer(
                builder_pub, "2026-12-14.1", expected_etag=stale_etag, actor="operator"
            )
        rollback = switch_manifest_pointer(
            builder_pub, "2026-12-14.1", expected_etag=sw1.new_etag, actor="operator"
        )
        self.assertEqual(rollback.previous_edition, "2026-12-15.1")
        self.assertEqual(rollback.target_edition, "2026-12-14.1")
        self.assertEqual(rollback.verified_assets, 2)

        # switch_manifest_pointer refuses an edition whose hosted asset is missing
        incomplete_manifest = _build_manifest_doc(
            "2026-12-16.1",
            [("basemap.global", "missing.pmtiles", b"not-uploaded", "vector")],
            include_direct_aerial=False,
        )
        builder_pub.put_immutable(
            published_manifest_key("2026-12-16.1"),
            json.dumps(incomplete_manifest).encode("utf-8"),
        )
        with self.assertRaises(ObjectNotFoundError):
            switch_manifest_pointer(builder_pub, "2026-12-16.1", actor="operator")
        # Pointer must remain on 2026-12-14.1
        ptr_after = json.loads(delivery_pub.get_object(published_current_pointer_key()).body.decode("utf-8"))
        self.assertEqual(ptr_after["edition"], "2026-12-14.1")

        # Retention delete opt-in works on ScopedObjectStore when backed by permitted principal
        retention_store = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.steward_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.PUBLISHED,
            allow_retention_delete=True,
        )
        retention_store.delete_object(published_manifest_key("2026-12-16.1"))
        with self.assertRaises(ObjectNotFoundError):
            builder_pub.head_object(published_manifest_key("2026-12-16.1"))

        # Fixture cost report using real measured server telemetry
        pub_total = sum(obj.size for obj in builder_pub.list_objects().keys)
        cand_total = sum(obj.size for obj in builder_cand.list_objects().keys)
        rest_total = sum(obj.size for obj in steward_rest.list_objects().keys)
        metrics = self.server.metrics.snapshot()
        cost_rep = fixture_cost_report(
            {
                BucketZone.PUBLISHED.value: pub_total,
                BucketZone.CANDIDATES.value: cand_total,
                BucketZone.RESTRICTED.value: rest_total,
            },
            uploaded_bytes=metrics["bytes_uploaded"],
            served_bytes=metrics["bytes_downloaded"],
        )
        self.assertEqual(cost_rep["billed_storage_gb_month"], 1)
        self.assertAlmostEqual(cost_rep["billed_storage_usd_month"], 0.015, places=6)
        self.assertEqual(cost_rep["bucket_egress_usd"], 0.0)
        self.assertGreater(cost_rep["total_storage_bytes"], 0)
        self.assertGreater(cost_rep["uploaded_bytes"], 0)
        self.assertGreater(cost_rep["served_bytes"], 0)

    def test_s3v4_connection_close_and_safe_transient_retries(self) -> None:
        base_cfg = BucketConfig(
            zone=BucketZone.PUBLISHED,
            endpoint="http://127.0.0.1:1",
            bucket="retry-bucket",
            region="auto",
            access_key_id="TEST_RETRY_KEY_0001",
            secret_access_key="test-retry-secret-value-0001",
            addressing_style="path",
        )
        with self.assertRaises(StorageConfigurationError):
            S3V4Client(base_cfg, max_retries=-1)
        with self.assertRaises(StorageConfigurationError):
            S3V4Client(base_cfg, retry_backoff_seconds=-0.1)

        # Spin up a real TCP socket server simulating Tigris transient drops / 503s
        responses: list[bytes | None] = []
        captured_requests: list[bytes] = []
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        port = listener.getsockname()[1]
        stop_event = threading.Event()
        listener.settimeout(0.2)

        def _serve() -> None:
            while not stop_event.is_set():
                try:
                    conn, _ = listener.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                with conn:
                    conn.settimeout(2.0)
                    raw = b""
                    while b"\r\n\r\n" not in raw:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        raw += chunk
                    captured_requests.append(raw)
                    action = responses.pop(0) if responses else None
                    if action is not None:
                        conn.sendall(action)

        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()
        try:
            cfg = BucketConfig(
                zone=BucketZone.PUBLISHED,
                endpoint=f"http://127.0.0.1:{port}",
                bucket="retry-bucket",
                region="auto",
                access_key_id="TEST_RETRY_KEY_0001",
                secret_access_key="test-retry-secret-value-0001",
                addressing_style="path",
            )
            client = S3V4Client(
                cfg,
                timeout_seconds=5.0,
                max_retries=2,
                retry_backoff_seconds=0.0,
            )

            # 1. GET recovers from connection drop (None) + HTTP 503 -> HTTP 200 on attempt 3
            body = b"recovered-payload"
            responses.extend(
                [
                    None,
                    (
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                    ),
                    (
                        b"HTTP/1.1 200 OK\r\n"
                        b'ETag: "abc123"\r\n'
                        b"Content-Type: application/octet-stream\r\n"
                        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                        + body
                    ),
                ]
            )
            resp = client.get_object("editions/fixture.storage/2026-12-14.1/a.bin")
            self.assertEqual(resp.body, body)
            self.assertEqual(len(captured_requests), 3)
            first_req_text = captured_requests[0].decode("latin1").lower()
            self.assertIn("connection: close\r\n", first_req_text)
            # Connection is hop-by-hop and must NOT be in SigV4 SignedHeaders
            auth_line = [
                line for line in first_req_text.splitlines() if line.startswith("authorization:")
            ][0]
            self.assertNotIn("connection", auth_line)

            # 2. HTTP 403 must NOT retry (fails immediately on attempt 1)
            captured_requests.clear()
            err_xml = b"<Error><Code>AccessDenied</Code><Message>Denied</Message></Error>"
            responses.append(
                b"HTTP/1.1 403 Forbidden\r\n"
                + f"Content-Length: {len(err_xml)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + err_xml
            )
            with self.assertRaises(StoragePermissionError):
                client.get_object("editions/fixture.storage/2026-12-14.1/a.bin")
            self.assertEqual(len(captured_requests), 1)

            # 3. Conditional PUT (If-None-Match: *) must NOT retry after request transmission
            captured_requests.clear()
            responses.append(None)
            with self.assertRaises(StorageRequestError):
                client.put_object(
                    "editions/fixture.storage/2026-12-14.1/a.bin",
                    b"immutable-bytes",
                    if_none_match="*",
                )
            self.assertEqual(len(captured_requests), 1)

            # 4. Retryable 429 with truncated large body closes socket cleanly and retries to 200.
            captured_requests.clear()
            responses.extend(
                [
                    (
                        b"HTTP/1.1 429 Too Many Requests\r\n"
                        b"Content-Length: 999999\r\nConnection: close\r\n\r\n"
                        b"truncated-throttle-body"
                    ),
                    (
                        b"HTTP/1.1 200 OK\r\n"
                        b'ETag: "abc123"\r\n'
                        b"Content-Type: application/octet-stream\r\n"
                        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                        + body
                    ),
                ]
            )
            resp_429 = client.get_object("editions/fixture.storage/2026-12-14.1/a.bin")
            self.assertEqual(resp_429.body, body)
            self.assertEqual(len(captured_requests), 2)
        finally:
            stop_event.set()
            listener.close()
            thread.join(timeout=2.0)

    def test_forged_sha256_unsigned_amz_and_dir_collision_over_local_s3(self) -> None:
        # 1. Forged x-amz-meta-sha256 over signed HTTP PUT must return HTTP 400 BadDigest
        # and NEVER persist corrupt bytes to fool switch_manifest_pointer.
        edition = "2026-11-13.1"
        asset_key = published_edition_key("basemap.global", edition, "chart.pmtiles")
        corrupt_body = b"CORRUPT-BYTES-" * 100
        forged_sha = "a" * 64
        req_path = f"/{self.pub_bucket}/{asset_key}"
        signed_forged = sign_s3_request(
            "PUT",
            req_path,
            None,
            {
                "Host": f"{self.server.host}:{self.server.port}",
                "Content-Type": "application/vnd.pmtiles",
                "x-amz-meta-sha256": forged_sha,
            },
            corrupt_body,
            access_key_id=self.builder_key[0],
            secret_access_key=self.builder_key[1],
            region="auto",
        )
        status, _, resp_body = _raw_http_request(
            self.server.url, "PUT", req_path, headers=signed_forged, body=corrupt_body
        )
        self.assertEqual(status, 400)
        self.assertEqual(ET.fromstring(resp_body).findtext("Code"), "BadDigest")
        raw_builder = self._client(BucketZone.PUBLISHED, self.pub_bucket, self.builder_key)
        with self.assertRaises(ObjectNotFoundError):
            raw_builder.head_object(asset_key)

        # 2. Unsigned injected x-amz-meta-sha256 over HTTP PUT must return HTTP 403.
        signed_without_meta = sign_s3_request(
            "PUT",
            req_path,
            None,
            {
                "Host": f"{self.server.host}:{self.server.port}",
                "Content-Type": "application/vnd.pmtiles",
            },
            corrupt_body,
            access_key_id=self.builder_key[0],
            secret_access_key=self.builder_key[1],
            region="auto",
        )
        signed_without_meta["x-amz-meta-sha256"] = forged_sha
        status, _, resp_body = _raw_http_request(
            self.server.url, "PUT", req_path, headers=signed_without_meta, body=corrupt_body
        )
        self.assertEqual(status, 403)
        self.assertEqual(ET.fromstring(resp_body).findtext("Code"), "AuthorizationHeaderMalformed")

        # 3. PUT colliding with an existing directory prefix returns clean HTTP 409 XML
        # without crashing or dropping the LocalS3V4Server connection.
        manifest_key = published_manifest_key("2026-12-15.1")
        raw_builder.put_object(manifest_key, b'{"edition":"2026-12-15.1"}', content_type="application/json")
        dir_collision_path = f"/{self.pub_bucket}/manifests/2026-12-15.1"
        dir_body = b"collision"
        signed_dir = sign_s3_request(
            "PUT",
            dir_collision_path,
            None,
            {"Host": f"{self.server.host}:{self.server.port}"},
            dir_body,
            access_key_id=self.builder_key[0],
            secret_access_key=self.builder_key[1],
            region="auto",
        )
        status, _, resp_body = _raw_http_request(
            self.server.url, "PUT", dir_collision_path, headers=signed_dir, body=dir_body
        )
        self.assertEqual(status, 409)
        self.assertEqual(ET.fromstring(resp_body).findtext("Code"), "InvalidRequest")
        # Server remains completely healthy afterward.
        self.assertEqual(raw_builder.head_object(manifest_key).size, 26)

    def test_recovery_hardening_dangling_symlink_pointer_delivery_mode_and_weak_etag(self) -> None:
        builder_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.builder_key),
            role=PrincipalRole.BUILDER,
            zone=BucketZone.PUBLISHED,
        )
        delivery_pub = ScopedObjectStore(
            self._client(BucketZone.PUBLISHED, self.pub_bucket, self.delivery_key),
            role=PrincipalRole.DELIVERY,
            zone=BucketZone.PUBLISHED,
        )
        payload = b"valid-edition-bytes-" * 64
        edition = "2026-12-14.1"
        builder_pub.put_immutable(
            published_edition_key("basemap.global", edition, "global.pmtiles"), payload
        )
        manifest = _build_manifest_doc(
            edition,
            [("basemap.global", "global.pmtiles", payload, "vector")],
            include_direct_aerial=True,
        )
        builder_pub.put_immutable(
            published_manifest_key(edition), json.dumps(manifest).encode("utf-8")
        )
        sw = switch_manifest_pointer(builder_pub, edition, actor="release-bot")

        # 1. Dangling symlink target_dir raises StoragePermissionError (never FileExistsError).
        dangling_target = self.tmp_path / "dangling-restore-link"
        nonexistent_ext = self.tmp_path / "should-never-be-created"
        os.symlink(nonexistent_ext, dangling_target)
        with self.assertRaises(StoragePermissionError):
            restore_edition_isolated(delivery_pub, edition, dangling_target)
        self.assertFalse(nonexistent_ext.exists())

        # 2. Weak W/"..." ETag in switch_manifest_pointer(expected_etag=...) raises 412.
        for weak_etag in (f"W/{sw.new_etag}", f"w/{sw.new_etag}"):
            with self.assertRaises(PreconditionFailedError) as weak_ctx:
                switch_manifest_pointer(
                    builder_pub, edition, expected_etag=weak_etag, actor="operator"
                )
            self.assertEqual(weak_ctx.exception.status, 412)

        # 3. Unknown/typo delivery_mode and negative size_bytes are rejected by BOTH functions.
        typo_edition = "2026-12-15.1"
        typo_manifest = _build_manifest_doc(
            typo_edition,
            [("basemap.global", "global.pmtiles", payload, "vector")],
            include_direct_aerial=False,
        )
        typo_manifest["assets"][0]["delivery_mode"] = "HOSTED_TYPO"
        typo_manifest["assets"][0]["sha256"] = "bad"
        typo_manifest["assets"][0]["size_bytes"] = -1
        builder_pub.put_immutable(
            published_manifest_key(typo_edition), json.dumps(typo_manifest).encode("utf-8")
        )
        with self.assertRaises(StorageError):
            restore_edition_isolated(delivery_pub, typo_edition, self.tmp_path / "restore-typo")
        with self.assertRaises(StorageError):
            switch_manifest_pointer(builder_pub, typo_edition, actor="operator")

        neg_edition = "2026-12-16.1"
        neg_manifest = _build_manifest_doc(
            neg_edition,
            [("basemap.global", "global.pmtiles", payload, "vector")],
            include_direct_aerial=False,
        )
        neg_manifest["assets"][0]["size_bytes"] = -5
        builder_pub.put_immutable(
            published_manifest_key(neg_edition), json.dumps(neg_manifest).encode("utf-8")
        )
        with self.assertRaises(StorageError):
            switch_manifest_pointer(builder_pub, neg_edition, actor="operator")

        # 4. Non-object JSON in manifests/current.json raises StorageError (not AttributeError).
        builder_pub.put_object(
            published_current_pointer_key(),
            b"[1, 2, 3]",
            content_type="application/json",
            if_match=sw.new_etag,
        )
        with self.assertRaises(StorageError):
            restore_edition_isolated(delivery_pub, edition, self.tmp_path / "restore-bad-ptr")
        with self.assertRaises(StorageError):
            switch_manifest_pointer(builder_pub, edition, actor="operator")


class FilesystemStoreAndRetentionTests(unittest.TestCase):
    def test_filesystem_store_parity_symlinks_and_range_accounting(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m2_fs_test_") as tmp:
            root = Path(tmp) / "published"
            outside = Path(tmp) / "outside.txt"
            outside.write_bytes(b"SECRET-OUTSIDE-DATA")

            store = FilesystemObjectStore(root, zone=BucketZone.PUBLISHED)
            key = published_edition_key("basemap.nautical", "2026-12-15.1", "chart.pmtiles")
            payload = bytes(range(256)) * 1024  # 262,144 bytes (256 KiB)
            meta = store.put_object(key, payload, content_type="application/vnd.pmtiles", if_none_match="*")
            self.assertEqual(meta.etag, f'"{sha256_hex(payload)}"')

            # Duplicate put with If-None-Match: * fails with 412
            with self.assertRaises(PreconditionFailedError):
                store.put_object(key, b"other", if_none_match="*")

            # Streaming partial read reads strictly requested byte count!
            with store.open_range(key, 1024, 2047, chunk_size=256) as stream:
                part = stream.read_all()
            self.assertEqual(part, payload[1024:2048])
            self.assertEqual(store.bytes_read, 1024)
            self.assertEqual(store.range_reads, 1)

            # 304 Not Modified on matching ETag
            with self.assertRaises(NotModifiedError):
                store.get_object(key, if_none_match=meta.etag)

            # Symlink file inside store root is rejected with 403
            sym_path = root / "editions" / "basemap.nautical" / "2026-12-15.1" / "link.pmtiles"
            os.symlink(outside, sym_path)
            with self.assertRaises(StoragePermissionError):
                store.get_object("editions/basemap.nautical/2026-12-15.1/link.pmtiles")
            with self.assertRaises(StoragePermissionError):
                store.head_object("editions/basemap.nautical/2026-12-15.1/link.pmtiles")

            # Listing excludes ._meta/ AND symlinks, supports pagination
            key2 = published_manifest_key("2026-12-15.1")
            store.put_object(key2, b'{"edition":"2026-12-15.1"}', content_type="application/json")
            page1 = store.list_objects(max_keys=1)
            self.assertEqual(len(page1.keys), 1)
            self.assertTrue(page1.is_truncated)
            self.assertIsNotNone(page1.next_continuation_token)
            page2 = store.list_objects(max_keys=10, continuation_token=page1.next_continuation_token)
            all_listed = page1.key_names + page2.key_names
            self.assertEqual(all_listed, sorted([key, key2]))
            self.assertFalse(any("._meta" in k or "link.pmtiles" in k for k in all_listed))

            # Traversal rejected
            with self.assertRaises(ValueError):
                store.get_object("../outside.txt")

    def test_retention_policy_select_prunable_editions(self) -> None:
        editions = [
            "2026-12-10.1",
            "2026-12-11.1",
            "2026-12-12.1",
            "2026-12-15.2",
            "2026-12-15.10",
            "2026-12-14.1",
        ]
        policy = RetentionPolicy(
            min_published_editions=3,
            protected_editions=frozenset({"2026-12-10.1"}),
        )
        # Newest 3 chronologically: 2026-12-14.1, 2026-12-15.2, 2026-12-15.10
        # Protected: 2026-12-10.1; Active: 2026-12-15.10 -> prunable: 11.1 and 12.1
        prunable = select_prunable_editions(editions, "2026-12-15.10", policy)
        self.assertEqual(prunable, ["2026-12-11.1", "2026-12-12.1"])

        # Rolled-back active edition (2026-12-11.1) is NEVER pruned even if older than newest 3!
        prunable_rolled_back = select_prunable_editions(editions, "2026-12-11.1", policy)
        self.assertEqual(prunable_rolled_back, ["2026-12-12.1"])

    def test_dangling_symlink_forged_sha256_dir_collision_scoped_guards_and_ascii_ranges(
        self,
    ) -> None:
        from maps.storage.local_s3 import _parse_single_http_range
        from maps.storage.s3v4 import _parse_total_from_content_range

        # 1. Range parsers reject Unicode digits.
        with self.assertRaises(RangeNotSatisfiableError):
            _parse_single_http_range("bytes=\u0660-\u0669", 1000)
        self.assertIsNone(_parse_total_from_content_range("bytes \u0660-\u0669/\u0661\u0660\u0660"))
        self.assertEqual(_parse_total_from_content_range("bytes 0-9/100"), 100)

        with tempfile.TemporaryDirectory(prefix="m2_fs_hardening_") as tmp:
            base = Path(tmp)
            # 2. Dangling root symlink & pre-seeded ._meta symlink raise StoragePermissionError.
            dangling_root = base / "dangling-root"
            missing_target = base / "never-created"
            os.symlink(missing_target, dangling_root)
            with self.assertRaises(StoragePermissionError):
                FilesystemObjectStore(dangling_root, zone=BucketZone.PUBLISHED)
            self.assertFalse(missing_target.exists())

            meta_symlink_root = base / "meta-sym-root"
            meta_symlink_root.mkdir()
            os.symlink(base / "outside-meta", meta_symlink_root / "._meta")
            with self.assertRaises(StoragePermissionError):
                FilesystemObjectStore(meta_symlink_root, zone=BucketZone.PUBLISHED)

            # 3. Forged sha256 metadata rejected by FilesystemObjectStore.put_object.
            store = FilesystemObjectStore(base / "pub", zone=BucketZone.PUBLISHED)
            key = published_edition_key("basemap.global", "2026-12-15.1", "chart.pmtiles")
            with self.assertRaises(StorageRequestError) as bad_ctx:
                store.put_object(key, b"real-data", metadata={"SHA256": "0" * 64})
            self.assertEqual(bad_ctx.exception.status, 400)
            self.assertEqual(bad_ctx.exception.code, "BadDigest")
            with self.assertRaises(ObjectNotFoundError):
                store.head_object(key)

            # 4. Directory / file path collisions raise StorageRequestError(409) cleanly.
            manifest_key = published_manifest_key("2026-12-15.1")
            store.put_object(manifest_key, b'{"edition":"2026-12-15.1"}')
            with self.assertRaises(StorageRequestError) as dir_ctx:
                store.put_object("manifests/2026-12-15.1", b"clash-with-dir")
            self.assertEqual(dir_ctx.exception.status, 409)
            with self.assertRaises(StorageRequestError) as file_ctx:
                store.put_object(f"{manifest_key}/child.json", b"clash-with-file")
            self.assertEqual(file_ctx.exception.status, 409)

            # 5. ScopedObjectStore.put_object protects immutable published keys and
            # delete_object protects manifests/current.json from BUILDER retention deletion.
            scoped_builder = ScopedObjectStore(
                store,
                role=PrincipalRole.BUILDER,
                zone=BucketZone.PUBLISHED,
                allow_retention_delete=True,
            )
            with self.assertRaises(StoragePermissionError):
                scoped_builder.put_object(key, b"overwrite-attempt")
            scoped_builder.put_object(key, b"first-write", if_none_match="*")
            with self.assertRaises(PreconditionFailedError):
                scoped_builder.put_object(key, b"second-write", if_none_match="*")

            scoped_builder.put_object(
                published_current_pointer_key(),
                b'{"edition":"2026-12-15.1"}',
                content_type="application/json",
            )
            with self.assertRaises(StoragePermissionError):
                scoped_builder.delete_object(published_current_pointer_key())
            # Older edition manifest can still be pruned when allow_retention_delete=True.
            scoped_builder.delete_object(manifest_key)
            with self.assertRaises(ObjectNotFoundError):
                store.head_object(manifest_key)


class CostModelAndIaCStaticTests(unittest.TestCase):
    def test_cost_model_exact_arithmetic_and_range_savings(self) -> None:
        rates = RailwayPricingRates()
        self.assertEqual(rates.storage_usd_per_gb_month, 0.015)
        self.assertEqual(rates.s3_ops_usd_per_million, 0.0)
        self.assertEqual(rates.bucket_egress_usd_per_gb, 0.0)
        self.assertEqual(rates.service_egress_usd_per_gb, 0.05)

        baseline = estimate_monthly_cost(DEFAULT_SCENARIOS["v5_1_nautical_baseline"], rates=rates)
        self.assertAlmostEqual(baseline.total_storage_gb, 2.09, places=6)
        self.assertEqual(baseline.billed_storage_gb_month, math.ceil(2.09))
        self.assertAlmostEqual(baseline.billed_storage_usd_month, 3 * 0.015, places=6)
        self.assertAlmostEqual(baseline.exact_storage_usd_month, 2.09 * 0.015, places=6)
        self.assertAlmostEqual(baseline.delivery_egress_gb_month, 25.0, places=6)
        self.assertAlmostEqual(baseline.delivery_egress_usd_month, 1.25, places=6)
        self.assertAlmostEqual(baseline.full_download_egress_gb_month, 3340.0, places=6)
        self.assertAlmostEqual(baseline.full_download_egress_usd_month, 167.0, places=6)
        self.assertGreater(baseline.range_egress_savings_pct, 99.0)
        self.assertAlmostEqual(baseline.delivery_compute_usd_month, 3.50, places=6)

        for name, scenario in DEFAULT_SCENARIOS.items():
            breakdown = estimate_monthly_cost(scenario, rates=rates)
            self.assertGreater(
                breakdown.range_egress_savings_pct,
                99.0,
                f"Scenario {name} expected >99% range-read egress savings",
            )
            self.assertLess(breakdown.total_monthly_usd, breakdown.total_monthly_usd_without_ranges)

        zero_scenario = CostScenario(
            name="empty",
            description="empty",
            published_storage_gb=0.0,
            candidate_storage_gb=0.0,
            restricted_storage_gb=0.0,
            monthly_sessions=0,
            mb_per_session_range=0.0,
            mb_per_session_full=0.0,
            builder_upload_gb_month=0.0,
            delivery_ram_gb=0.0,
            delivery_avg_vcpu=0.0,
        )
        zero_cost = estimate_monthly_cost(zero_scenario, rates=rates)
        self.assertEqual(zero_cost.billed_storage_gb_month, 0)
        self.assertEqual(zero_cost.total_monthly_usd, 0.0)

    def test_railway_iac_and_env_template_isolation(self) -> None:
        iac_path = REPO_ROOT / "deploy" / "railway" / "maps" / ".railway" / "railway.ts"
        pkg_path = REPO_ROOT / "deploy" / "railway" / "maps" / "package.json"
        env_path = REPO_ROOT / "deploy" / "railway" / "maps" / "env.example"
        ignore_path = REPO_ROOT / "deploy" / "railway" / "maps" / ".gitignore"

        iac_text = iac_path.read_text(encoding="utf-8")
        self.assertIn('export const partial = "maps";', iac_text)
        self.assertIn('bucket("map-candidates"', iac_text)
        self.assertIn('bucket("map-published"', iac_text)
        self.assertIn('bucket("map-restricted"', iac_text)
        self.assertIn('service("maps-delivery"', iac_text)
        self.assertIn("${{map-published.READ_ONLY_ACCESS_KEY_ID}}", iac_text)
        self.assertIn("${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}", iac_text)

        # Ensure maps-delivery service block NEVER references map-candidates or map-restricted
        delivery_block_match = re.search(
            r'service\("maps-delivery",\s*\{.*?\n\s*\}\);', iac_text, flags=re.DOTALL
        )
        self.assertIsNotNone(delivery_block_match)
        delivery_block = delivery_block_match.group(0)
        self.assertNotIn("map-candidates", delivery_block)
        self.assertNotIn("map-restricted", delivery_block)
        self.assertNotIn("map-published.ACCESS_KEY_ID", delivery_block)
        self.assertNotIn("map-published.SECRET_ACCESS_KEY", delivery_block)

        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        self.assertEqual(pkg["devDependencies"]["railway"], "3.23.1")
        self.assertIn("node_modules/", ignore_path.read_text(encoding="utf-8"))

        env_text = env_path.read_text(encoding="utf-8")
        self.assertNotRegex(env_text, r"(?:AKIA|ASIA)[0-9A-Z]{16}")
        self.assertNotRegex(env_text, r"(?:github_pat_|gh[pousr]_|sk-)[\w-]{10,}")
        self.assertNotRegex(env_text, r"[\w.+-]+@[\w.-]+\.[a-z]{2,}\b")
        self.assertNotRegex(env_text, r"(?:/home/|/Users/|/Volumes/)")

    def test_cost_cli_json_and_markdown_run_without_warnings(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "maps.storage.cost", "--format", "json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr.strip(), "", f"Unexpected stderr warnings: {proc.stderr}")
        parsed = json.loads(proc.stdout)
        self.assertEqual(
            set(parsed["scenarios"].keys()),
            {"v5_1_nautical_baseline", "v5_4_low", "v5_4_moderate", "v5_4_storm_peak"},
        )


if __name__ == "__main__":
    unittest.main()
