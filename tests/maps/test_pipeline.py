"""Comprehensive unit and LocalS3V4Server + MapsDeliveryHTTPServer integration tests for #192."""

from __future__ import annotations

import copy
import gzip
import hashlib
import http.server
import io
import json
import os
import re
import socketserver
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
from unittest import mock
from urllib.parse import urlsplit

from maps.manifest import serialize_manifest
from maps.pipeline import (
    AlertPolicy,
    MonitorConfig,
    PipelineConfig,
    PipelineConfigError,
    PipelineRejectionError,
    apply_retention,
    apply_retention_s3,
    check_pierkeeper_runtime_urls,
    cleanup_editions,
    collect_release_metrics,
    dispatch_alert_webhook,
    evaluate_alerts,
    publish_candidate_s3,
    publish_edition,
    rollback_edition,
    rollback_published_s3,
    run_failed_build_drill,
    run_pipeline_monitor,
    run_worker_build,
    run_worker_monitor,
    run_worker_retention,
    stage_candidate,
    stage_candidate_s3,
    validate_alert_webhook_url,
    verify_published,
)
from maps.pipeline.errors import redact_obj, redact_pipeline_text
from maps.pipeline.io import (
    MAX_JSON_NESTING_DEPTH,
    assert_max_json_depth,
    build_builder_s3_stores,
    build_current_pointer,
    build_monitor_s3_store,
    build_verification_record,
    copy_file_immutable_local,
    read_local_directory_bytes,
    verify_pmtiles_v3_bytes,
    verify_pmtiles_v3_s3_object,
    verify_pmtiles_v3_stream,
    write_bytes_immutable_local,
    write_current_pointer_local,
    write_verification_records_local,
)
from maps.pipeline.monitor import _railway_graphql
from maps.pipeline.runner import log_event
from maps.server.app import MapsDeliveryApp
from maps.server.config import DeliveryConfig
from maps.server.http_server import create_server
from maps.server.pmtiles import (
    HEADER_FORMAT,
    HEADER_SIZE,
    PMTILES_MAGIC,
    Compression,
    DirectoryEntry,
    PMTilesHeader,
    TileType,
    build_provincetown_fixture_pmtiles,
    encode_directory,
    encode_varint,
)
from maps.storage.keys import BucketZone, candidate_tmp_key, published_manifest_key
from maps.storage.local_s3 import LocalS3V4Server
from maps.storage.policy import BucketConfig, PrincipalRole, TopologyConfig
from maps.storage.s3v4 import S3V4Client
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import ScopedObjectStore

REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_ORIGIN = "https://town-of-provincetown.github.io"
_FORBIDDEN_HOST_TOKEN = "pier" + "keeper"


def _make_manifest(
    *,
    edition: str = "2026-12-16.1",
    asset_id: str = "nautical.chart",
    asset_edition: str | None = None,
    filename: str = "chart.pmtiles",
    payload: bytes,
    url_override: str | None = None,
    parent_id: str = "basemap.nautical",
    parent_edition: str = "2026-12-14.1",
    delivery_mode: str = "hosted",
    extra_assets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    aed = asset_edition or edition
    url = (
        url_override
        if url_override is not None
        else f"https://maps.provincetown-ma.gov/v1/maps/editions/{asset_id}/{aed}/{filename}"
    )
    asset: dict[str, Any] = {
        "id": asset_id,
        "title": "Provincetown Harbor Nautical Chart",
        "kind": "vector",
        "format": "pmtiles",
        "encoding": "mvt",
        "quantity": "basemap",
        "edition": aed,
        "delivery_mode": delivery_mode,
        "url": url,
        "bounds": [-70.26, 42.01, -70.10, 42.09],
        "crs": "EPSG:3857",
        "units": "unitless",
        "nodata": None,
        "data_kind": "static",
        "minzoom": 0,
        "maxzoom": 12,
        "resolution": {"description": "z0-z12 Provincetown Harbor fixture vector tiles"},
        "source_layers": ["provincetown_fixture"],
        "parents": [{"id": parent_id, "edition": parent_edition}],
        "rights": {
            "access": "public",
            "redistribution": "permitted" if delivery_mode == "hosted" else "prohibited",
            "license": "NOAA Public Domain / CC0-1.0",
            "attribution": "NOAA Electronic Navigational Charts (Not for navigation)",
            "display_warning": "Synthetic test fixture; not for navigation.",
        },
        "synthetic": True,
    }
    if delivery_mode == "hosted":
        asset["sha256"] = sha256_hex(payload)
        asset["size_bytes"] = len(payload)
    assets = [asset]
    if extra_assets:
        assets.extend(extra_assets)
    return {
        "schema_version": 1,
        "manifest_id": f"provincetown-maps-{edition.replace('.', '-')}",
        "edition": edition,
        "published_at": "2026-12-16T00:00:00Z",
        "assets": assets,
    }


def _make_direct_imagery_asset(edition: str = "2026-12-16.1") -> dict[str, Any]:
    return {
        "id": "imagery.aerial-direct",
        "title": "MassGIS 2023 Aerial Orthophotos (Direct)",
        "kind": "raster",
        "format": "xyz",
        "encoding": "jpeg",
        "tile_size": 256,
        "tile_scheme": "wmts_zyx",
        "quantity": "imagery",
        "contains_elevation_or_depth": False,
        "edition": edition,
        "delivery_mode": "direct",
        "url": "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/USGS_Orthos_2023/MapServer/tile/{z}/{y}/{x}",
        "bounds": [-70.26, 42.01, -70.10, 42.09],
        "crs": "EPSG:3857",
        "units": "unitless",
        "nodata": None,
        "data_kind": "static",
        "minzoom": 0,
        "maxzoom": 18,
        "resolution": {"description": "256x256 px Web Mercator JPEG tiles"},
        "parents": [{"id": "imagery.aerial", "edition": "2026-12-14.1"}],
        "rights": {
            "access": "public",
            "redistribution": "prohibited",
            "license": "MassGIS direct streaming; bulk redistribution prohibited",
            "attribution": "MassGIS 2023 Orthoimagery",
            "display_warning": "Synthetic test fixture; fall back to vector basemap offline.",
        },
        "synthetic": True,
    }


def _seed_local_published(
    pub_dir: Path,
    *,
    edition: str,
    payload: bytes,
    asset_id: str = "nautical.chart",
    filename: str = "chart.pmtiles",
    set_current: bool = True,
    previous_edition: str | None = None,
    write_verification: bool = True,
    verification_in_history_only: bool = False,
) -> dict[str, Any]:
    manifest = _make_manifest(
        edition=edition,
        asset_id=asset_id,
        filename=filename,
        payload=payload,
    )
    asset_path = pub_dir / "editions" / asset_id / edition / filename
    asset_path.parent.mkdir(parents=True, exist_ok=True)
    asset_path.write_bytes(payload)

    manifest_bytes = serialize_manifest(manifest).encode("utf-8")
    m_path = pub_dir / "manifests" / edition / "manifest.json"
    m_path.parent.mkdir(parents=True, exist_ok=True)
    m_path.write_bytes(manifest_bytes)
    manifest_sha = sha256_hex(manifest_bytes)

    if write_verification:
        ver_rec = build_verification_record(
            edition,
            manifest_sha256=manifest_sha,
            asset_count=1,
            total_size_bytes=len(payload),
            asset_digests={f"editions/{asset_id}/{edition}/{filename}": sha256_hex(payload)},
            passed=True,
        )
        if verification_in_history_only:
            hist_path = pub_dir / "manifests" / "history" / f"{edition}.json"
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            hist_path.write_text(json.dumps(ver_rec, indent=2), encoding="utf-8")
        else:
            write_verification_records_local(pub_dir, edition, ver_rec)

    if set_current:
        pointer = build_current_pointer(
            edition,
            manifest_sha256=manifest_sha,
            previous_edition=previous_edition,
            rollback_edition=previous_edition,
        )
        write_current_pointer_local(pub_dir, pointer)
    return manifest


class _CaptureWebhookServer:
    """Loopback HTTP receiver for testing webhook payload delivery, redaction, and suppression."""

    def __init__(self, *, status_code: int = 200) -> None:
        self.status_code = status_code
        self.received: list[tuple[str, bytes]] = []
        self._server: socketserver.TCPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> _CaptureWebhookServer:
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                parent.received.append((self.path, body))
                self.send_response(parent.status_code)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        class _ReuseTCPServer(socketserver.TCPServer):
            allow_reuse_address = True

        self._server = _ReuseTCPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}/alerts"

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


class TestPipelineConfigAndWebhook(unittest.TestCase):
    """Verify configurable upload/read timeouts, S3 topology fail-fast rules, and webhook SSRF safety."""

    def _s3_builder_env(self, **overrides: str) -> dict[str, str]:
        env = {
            "MAPS_ENV": "production",
            "MAPS_STORAGE_BACKEND": "s3",
            "MAPS_CANDIDATES_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_CANDIDATES_BUCKET": "map-candidates-prod",
            "MAPS_CANDIDATES_REGION": "auto",
            "MAPS_CANDIDATES_ACCESS_KEY_ID": "cand_ak_test_value",
            "MAPS_CANDIDATES_SECRET_ACCESS_KEY": "cand_sk_test_value",
            "MAPS_PUBLISHED_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_PUBLISHED_BUCKET": "map-published-prod",
            "MAPS_PUBLISHED_REGION": "auto",
            "MAPS_PUBLISHED_ACCESS_KEY_ID": "pub_ak_test_value",
            "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "pub_sk_test_value",
        }
        env.update(overrides)
        return env

    def test_upload_timeout_default_env_override_validation_and_s3_propagation(self) -> None:
        cfg_default = PipelineConfig.from_env(self._s3_builder_env())
        self.assertEqual(cfg_default.upload_timeout_seconds, 300.0)
        self.assertEqual(cfg_default.read_timeout_seconds, 60.0)

        cand_store, pub_store = build_builder_s3_stores(cfg_default)
        self.assertEqual(cand_store._backend._timeout, 300.0)  # noqa: SLF001
        self.assertEqual(pub_store._backend._timeout, 300.0)  # noqa: SLF001

        cfg_override = PipelineConfig.from_env(
            self._s3_builder_env(
                MAPS_S3_UPLOAD_TIMEOUT_SECONDS="600.5",
                MAPS_S3_READ_TIMEOUT_SECONDS="90",
            )
        )
        self.assertEqual(cfg_override.upload_timeout_seconds, 600.5)
        self.assertEqual(cfg_override.read_timeout_seconds, 90.0)
        cand_store2, pub_store2 = build_builder_s3_stores(cfg_override)
        self.assertEqual(cand_store2._backend._timeout, 600.5)  # noqa: SLF001
        self.assertEqual(pub_store2._backend._timeout, 600.5)  # noqa: SLF001

        cfg_alias = PipelineConfig.from_env(
            self._s3_builder_env(MAPS_UPLOAD_TIMEOUT_SECONDS="3600")
        )
        self.assertEqual(cfg_alias.upload_timeout_seconds, 3600.0)
        cand_store3, pub_store3 = build_builder_s3_stores(cfg_alias)
        self.assertEqual(cand_store3._backend._timeout, 3600.0)  # noqa: SLF001
        self.assertEqual(pub_store3._backend._timeout, 3600.0)  # noqa: SLF001

        for bad_val in ("0", "-10", "nan", "inf", "-inf", "abc"):
            with self.assertRaises(PipelineConfigError):
                PipelineConfig.from_env(
                    self._s3_builder_env(MAPS_S3_UPLOAD_TIMEOUT_SECONDS=bad_val)
                )

        with self.assertRaises(PipelineConfigError):
            PipelineConfig(
                backend="local",
                upload_timeout_seconds=True,  # type: ignore[arg-type]
            )

    def test_bounded_pmtiles_stream_verification_never_reads_tile_data(self) -> None:
        from maps.pipeline.io import verify_pmtiles_v3_stream

        large_archive, _ = build_provincetown_fixture_pmtiles(
            extra_tiles=20, tile_payload_bytes=12288
        )
        self.assertGreater(len(large_archive), 200_000)

        bytes_read = 0

        def _counting_slice(offset: int, length: int) -> bytes:
            nonlocal bytes_read
            chunk = large_archive[offset : offset + length]
            bytes_read += len(chunk)
            return chunk

        hdr = verify_pmtiles_v3_stream(len(large_archive), _counting_slice, label="large.pmtiles")
        self.assertEqual(hdr.spec_version, 3)
        self.assertLessEqual(bytes_read, 16384)

    def test_s3_builder_fails_fast_on_restricted_vars_and_bucket_collision(self) -> None:
        with self.assertRaises(PipelineConfigError):
            PipelineConfig.from_env(self._s3_builder_env(MAPS_RESTRICTED_BUCKET=""))
        with self.assertRaises(PipelineConfigError):
            PipelineConfig.from_env(
                self._s3_builder_env(MAPS_PUBLISHED_BUCKET="map-candidates-prod")
            )

    def test_local_config_ignores_restricted_dir_safely(self) -> None:
        cfg = PipelineConfig.from_env(
            {
                "MAPS_STORAGE_BACKEND": "local",
                "MAPS_CANDIDATE_DIR": "/tmp/nonexistent-cand",
                "MAPS_PUBLISHED_DIR": "/tmp/nonexistent-pub",
                "MAPS_RESTRICTED_DIR": "/tmp/never-touch-restricted",
            }
        )
        self.assertEqual(cfg.backend, "local")
        self.assertEqual(cfg.upload_timeout_seconds, 300.0)

    def test_monitor_config_enforces_published_readonly_only(self) -> None:
        mon_env = {
            "MAPS_ENV": "production",
            "MAPS_STORAGE_BACKEND": "s3",
            "MAPS_PUBLISHED_ENDPOINT": "https://t3.storageapi.dev",
            "MAPS_PUBLISHED_BUCKET": "map-published-prod",
            "MAPS_PUBLISHED_REGION": "auto",
            "MAPS_PUBLISHED_ACCESS_KEY_ID": "ro_ak_test_value",
            "MAPS_PUBLISHED_SECRET_ACCESS_KEY": "ro_sk_test_value",
            "MAPS_S3_READ_TIMEOUT_SECONDS": "45",
        }
        mcfg = MonitorConfig.from_env(mon_env)
        pub_store, pub_client = build_monitor_s3_store(mcfg)
        self.assertIs(pub_store.role, PrincipalRole.DELIVERY)
        self.assertIs(pub_store.zone, BucketZone.PUBLISHED)
        self.assertEqual(pub_client._timeout, 45.0)  # noqa: SLF001

        for leaked_key in ("MAPS_CANDIDATES_BUCKET", "MAPS_RESTRICTED_BUCKET"):
            bad_env = dict(mon_env)
            bad_env[leaked_key] = ""
            with self.assertRaises(PipelineConfigError):
                MonitorConfig.from_env(bad_env)

    def test_alert_webhook_url_ssrf_and_scheme_validation(self) -> None:
        self.assertEqual(
            validate_alert_webhook_url("https://hooks.provincetown-ma.gov/v1/alerts"),
            "https://hooks.provincetown-ma.gov/v1/alerts",
        )
        rejected_urls = [
            "",
            "<optional-https-alert-webhook-url>",
            "${{alerts.URL}}",
            "http://hooks.provincetown-ma.gov/alerts",
            "https://user:pass@hooks.provincetown-ma.gov/alerts",
            "https://127.0.0.1/alerts",
            "https://localhost/alerts",
            "https://10.0.0.5/alerts",
            "https://192.168.1.10/alerts",
            "https://172.16.0.1/alerts",
            "https://169.254.169.254/latest/meta-data/",
            "https://100.64.0.1/alerts",
            "https://[::1]/alerts",
            "https://service.railway.internal/alerts",
            "https://printer.local/alerts",
            "https://metadata/alerts",
            "https://hooks.provincetown-ma.gov/bad\nline",
        ]
        for bad in rejected_urls:
            with self.subTest(url=bad):
                with self.assertRaises(PipelineConfigError):
                    validate_alert_webhook_url(bad)

        self.assertEqual(
            validate_alert_webhook_url("http://127.0.0.1:9999/hook", allow_insecure_loopback=True),
            "http://127.0.0.1:9999/hook",
        )
        with self.assertRaises(PipelineConfigError):
            validate_alert_webhook_url("http://10.0.0.5:9999/hook", allow_insecure_loopback=True)

    def test_alert_policy_bounds(self) -> None:
        with self.assertRaises(PipelineConfigError):
            AlertPolicy(monthly_cost_warn_usd=25.0, monthly_cost_critical_usd=20.0)
        with self.assertRaises(PipelineConfigError):
            AlertPolicy(monthly_egress_warn_gb=120.0, monthly_egress_critical_gb=100.0)


class TestLocalStagingAndPrePublishGates(unittest.TestCase):
    """Verify isolated staging and all 7 pre-publish gates in local filesystem mode."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pmtiles_v1, _ = build_provincetown_fixture_pmtiles(extra_tiles=4, tile_payload_bytes=512)
        cls.pmtiles_v2, _ = build_provincetown_fixture_pmtiles(extra_tiles=6, tile_payload_bytes=512)

    def test_stage_and_publish_happy_path_with_direct_asset_and_dual_pointer_fields(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_happy_") as tmp:
            root = Path(tmp)
            cand, pub, restr = root / "cand", root / "pub", root / "restricted"
            cand.mkdir()
            pub.mkdir()
            restr.mkdir()
            (restr / "secret.tif").write_bytes(b"RESTRICTED_CCS")

            manifest = _make_manifest(
                edition="2026-12-16.1",
                payload=self.pmtiles_v1,
                extra_assets=[_make_direct_imagery_asset("2026-12-16.1")],
            )
            staged = stage_candidate(
                cand,
                manifest=manifest,
                artifacts={"nautical.chart": self.pmtiles_v1},
                build_id="build-001",
            )
            self.assertTrue(staged["ok"])
            self.assertFalse((pub / "manifests" / "current.json").exists())

            pub_res = publish_edition(
                cand,
                pub,
                manifest_path=cand / staged["manifest_key"],
                catalog_root=REPO_ROOT,
                restricted_dir=restr,
                build_id="build-001",
            )
            self.assertTrue(pub_res["ok"])
            self.assertEqual(pub_res["edition"], "2026-12-16.1")
            self.assertEqual(pub_res["direct_asset_count"], 1)

            cur = json.loads((pub / "manifests" / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(cur["edition"], "2026-12-16.1")
            self.assertEqual(cur["manifest_path"], "/v1/maps/manifests/2026-12-16.1/manifest.json")
            self.assertEqual(cur["manifest_key"], "manifests/2026-12-16.1/manifest.json")
            self.assertTrue(cur["verified"])
            self.assertTrue((pub / "manifests" / "2026-12-16.1" / "verification.json").is_file())
            self.assertTrue((pub / "manifests" / "history" / "2026-12-16.1.json").is_file())

            # Newer edition reusing the exact same immutable asset bytes succeeds cleanly.
            manifest_v2 = _make_manifest(
                edition="2026-12-16.2",
                asset_edition="2026-12-16.1",
                payload=self.pmtiles_v1,
            )
            staged_v2 = stage_candidate(
                cand, manifest=manifest_v2, artifacts={"nautical.chart": self.pmtiles_v1}
            )
            pub_res_v2 = publish_edition(
                cand,
                pub,
                manifest_path=cand / staged_v2["manifest_key"],
                catalog_root=REPO_ROOT,
            )
            self.assertEqual(
                pub_res_v2["reused_keys"],
                ["editions/nautical.chart/2026-12-16.1/chart.pmtiles"],
            )
            cur2 = json.loads((pub / "manifests" / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(cur2["edition"], "2026-12-16.2")
            self.assertEqual(cur2["previous_edition"], "2026-12-16.1")
            self.assertEqual(cur2["rollback_edition"], "2026-12-16.1")

    def test_pierkeeper_runtime_url_gate_raw_and_percent_encoded(self) -> None:
        encoded_token = "".join(f"%{ord(ch):02x}" for ch in _FORBIDDEN_HOST_TOKEN)
        double_encoded = encoded_token.replace("%", "%25")
        bad_urls = [
            f"https://{_FORBIDDEN_HOST_TOKEN}.provincetown-ma.gov/v1/maps/editions/nautical.chart/2026-12-16.2/chart.pmtiles",
            f"https://api.{_FORBIDDEN_HOST_TOKEN}.up.railway.app/tiles/chart.pmtiles",
            f"https://MAPS.PROVINCETOWN-MA.GOV/{_FORBIDDEN_HOST_TOKEN.upper()}/api/tiles/chart.pmtiles",
            f"https://{encoded_token}.provincetown-ma.gov/tiles/chart.pmtiles",
            f"https://{double_encoded}.provincetown-ma.gov/tiles/chart.pmtiles",
            f"https://maps.provincetown-ma.gov/proxy?next=https%3A%2F%2F{encoded_token}.org%2Fapi",
        ]
        with tempfile.TemporaryDirectory(prefix="test_pipe_pk_") as tmp:
            root = Path(tmp)
            cand, pub = root / "cand", root / "pub"
            cand.mkdir()
            pub.mkdir()
            _seed_local_published(pub, edition="2026-12-16.1", payload=self.pmtiles_v1)
            before_cur = (pub / "manifests" / "current.json").read_bytes()

            for idx, bad_url in enumerate(bad_urls, 2):
                with self.subTest(url_idx=idx):
                    m = _make_manifest(
                        edition=f"2026-12-16.{idx}",
                        payload=self.pmtiles_v2,
                        url_override=bad_url,
                    )
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        check_pierkeeper_runtime_urls(m)
                    self.assertEqual(ctx.exception.code, "pierkeeper_runtime_url")

                    m_path = cand / f"bad_{idx}.json"
                    m_path.write_text(json.dumps(m), encoding="utf-8")
                    with self.assertRaises(PipelineRejectionError) as pub_ctx:
                        publish_edition(
                            cand, pub, manifest_path=m_path, catalog_root=REPO_ROOT
                        )
                    self.assertEqual(pub_ctx.exception.code, "pierkeeper_runtime_url")
            self.assertEqual((pub / "manifests" / "current.json").read_bytes(), before_cur)

    def test_all_negative_gates_corrupt_missing_truncated_rights_immutability_monotonic_symlink(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_neg_") as tmp:
            root = Path(tmp)
            cand, pub, restr = root / "cand", root / "pub", root / "restricted"
            for d in (cand, pub, restr):
                d.mkdir()
            (restr / "ccs.bin").write_bytes(b"SECRET_CCS_DATA")

            _seed_local_published(pub, edition="2026-12-16.2", payload=self.pmtiles_v1)
            before_cur = (pub / "manifests" / "current.json").read_bytes()

            # 1. Fault-injection modes via stage_candidate -> publish_edition.
            base_next = _make_manifest(edition="2026-12-16.3", payload=self.pmtiles_v2)
            for idx, mode in enumerate(
                (
                    "corrupt_checksum",
                    "missing_asset",
                    "truncated_pmtiles",
                    "restricted_parent",
                    "prohibited_hosted",
                    "pierkeeper_url",
                    "invalid_manifest",
                ),
                1,
            ):
                with self.subTest(inject_failure=mode):
                    bid = f"neg-{idx}-{mode.replace('_', '-')}"
                    staged = stage_candidate(
                        cand,
                        manifest=base_next,
                        artifacts={"nautical.chart": self.pmtiles_v2},
                        build_id=bid,
                        inject_failure=mode,
                    )
                    with self.assertRaises(PipelineRejectionError):
                        publish_edition(
                            cand,
                            pub,
                            manifest_path=cand / staged["manifest_key"],
                            catalog_root=REPO_ROOT,
                            build_id=bid,
                        )
                    self.assertEqual((pub / "manifests" / "current.json").read_bytes(), before_cur)

            # 2. Immutability guard: different bytes for an already-published asset key.
            m_immut = _make_manifest(
                edition="2026-12-16.4",
                asset_edition="2026-12-16.2",
                payload=self.pmtiles_v2,
            )
            st_immut = stage_candidate(
                cand, manifest=m_immut, artifacts={"nautical.chart": self.pmtiles_v2}, build_id="immut-1"
            )
            with self.assertRaises(PipelineRejectionError) as ctx_immut:
                publish_edition(
                    cand,
                    pub,
                    manifest_path=cand / st_immut["manifest_key"],
                    catalog_root=REPO_ROOT,
                    build_id="immut-1",
                )
            self.assertEqual(ctx_immut.exception.code, "immutability_violation")

            # 3. Monotonic stale-writer guard (#137): 2026-12-14.1 <= 2026-12-16.2.
            m_stale = _make_manifest(edition="2026-12-14.1", payload=self.pmtiles_v2)
            st_stale = stage_candidate(
                cand, manifest=m_stale, artifacts={"nautical.chart": self.pmtiles_v2}, build_id="stale-1"
            )
            with self.assertRaises(PipelineRejectionError) as ctx_stale:
                publish_edition(
                    cand,
                    pub,
                    manifest_path=cand / st_stale["manifest_key"],
                    catalog_root=REPO_ROOT,
                    build_id="stale-1",
                )
            self.assertEqual(ctx_stale.exception.code, "stale_edition")

            # 4. Numeric revision comparison: 2026-12-16.10 > 2026-12-16.2 succeeds!
            m_rev10 = _make_manifest(edition="2026-12-16.10", payload=self.pmtiles_v2)
            st_rev10 = stage_candidate(
                cand, manifest=m_rev10, artifacts={"nautical.chart": self.pmtiles_v2}, build_id="rev-10"
            )
            ok_rev10 = publish_edition(
                cand,
                pub,
                manifest_path=cand / st_rev10["manifest_key"],
                catalog_root=REPO_ROOT,
                build_id="rev-10",
            )
            self.assertEqual(ok_rev10["edition"], "2026-12-16.10")

            # 5. Symlink escape inside candidate_dir pointing to restricted_dir is blocked.
            sym_ed = "2026-12-16.11"
            sym_dest = cand / "editions" / "nautical.chart" / sym_ed / "chart.pmtiles"
            sym_dest.parent.mkdir(parents=True, exist_ok=True)
            sym_dest.symlink_to(restr / "ccs.bin")
            m_sym = _make_manifest(edition=sym_ed, payload=b"SECRET_CCS_DATA")
            m_sym_path = cand / "manifests" / sym_ed / "manifest.json"
            m_sym_path.parent.mkdir(parents=True, exist_ok=True)
            m_sym_path.write_text(json.dumps(m_sym), encoding="utf-8")
            with self.assertRaises(PipelineRejectionError) as ctx_sym:
                publish_edition(
                    cand,
                    pub,
                    manifest_path=m_sym_path,
                    catalog_root=REPO_ROOT,
                    restricted_dir=restr,
                )
            self.assertEqual(ctx_sym.exception.code, "symlink_rejected")


class TestRollbackGuards(unittest.TestCase):
    """Verify all 3 verbatim Town CI/CD Automatic Recovery Conditions on rollback."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.b1, _ = build_provincetown_fixture_pmtiles(extra_tiles=2, tile_payload_bytes=512)
        cls.b2, _ = build_provincetown_fixture_pmtiles(extra_tiles=4, tile_payload_bytes=512)
        cls.b3, _ = build_provincetown_fixture_pmtiles(extra_tiles=6, tile_payload_bytes=512)

    def test_rollback_all_three_cicd_conditions_and_history_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_rb_") as tmp:
            pub = Path(tmp) / "published"
            pub.mkdir()
            _seed_local_published(
                pub,
                edition="2026-12-14.1",
                payload=self.b1,
                set_current=False,
                write_verification=True,
                verification_in_history_only=True,
            )
            _seed_local_published(
                pub,
                edition="2026-12-15.1",
                payload=self.b2,
                set_current=False,
                write_verification=False,  # unverified!
            )
            _seed_local_published(
                pub,
                edition="2026-12-16.1",
                payload=self.b3,
                set_current=True,
                previous_edition="2026-12-15.1",
                write_verification=True,
            )

            # Condition #1: unverified edition 2026-12-15.1 refused.
            with self.assertRaises(PipelineRejectionError) as ctx1:
                rollback_edition(
                    pub, "2026-12-15.1", expected_current="2026-12-16.1", catalog_root=REPO_ROOT
                )
            self.assertEqual(ctx1.exception.code, "rollback_unverified_target")

            # Condition #3: stale expected_current refused (never overwrite newer deployment).
            with self.assertRaises(PipelineRejectionError) as ctx3:
                rollback_edition(
                    pub, "2026-12-14.1", expected_current="2026-12-15.1", catalog_root=REPO_ROOT
                )
            self.assertEqual(ctx3.exception.code, "rollback_current_mismatch")

            # Condition #3: same-edition no-op refused.
            with self.assertRaises(PipelineRejectionError) as ctx_noop:
                rollback_edition(
                    pub, "2026-12-16.1", expected_current="2026-12-16.1", catalog_root=REPO_ROOT
                )
            self.assertEqual(ctx_noop.exception.code, "rollback_noop_same_edition")

            # Happy path: 2026-12-14.1 verified via manifests/history/<ed>.json succeeds!
            res = rollback_edition(
                pub, "2026-12-14.1", expected_current="2026-12-16.1", catalog_root=REPO_ROOT
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["edition"], "2026-12-14.1")
            self.assertEqual(res["rolled_back_from"], "2026-12-16.1")
            cur = json.loads((pub / "manifests" / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(cur["edition"], "2026-12-14.1")
            self.assertEqual(cur["manifest_path"], "/v1/maps/manifests/2026-12-14.1/manifest.json")
            self.assertEqual(cur["manifest_key"], "manifests/2026-12-14.1/manifest.json")
            self.assertEqual(cur["rolled_back_from"], "2026-12-16.1")

            # Condition #2: corrupting target asset refuses rollback back to 2026-12-16.1.
            asset_16 = pub / "editions" / "nautical.chart" / "2026-12-16.1" / "chart.pmtiles"
            asset_16.write_bytes(self.b3[:-4] + b"\x00\x00\x00\x00")
            with self.assertRaises(PipelineRejectionError) as ctx2:
                rollback_edition(
                    pub, "2026-12-16.1", expected_current="2026-12-14.1", catalog_root=REPO_ROOT
                )
            self.assertEqual(ctx2.exception.code, "rollback_asset_corrupted")


class TestRetentionCleanup(unittest.TestCase):
    """Verify retention pruning, shared-asset reference safety, and candidate expiry."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.b1, _ = build_provincetown_fixture_pmtiles(extra_tiles=1, tile_payload_bytes=256)
        cls.b2, _ = build_provincetown_fixture_pmtiles(extra_tiles=2, tile_payload_bytes=256)

    def test_shared_asset_protection_active_rollback_pinning_and_candidate_expiry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_ret_") as tmp:
            root = Path(tmp)
            pub, cand = root / "pub", root / "cand"
            pub.mkdir()
            cand.mkdir()

            # Old edition 2026-01-01.1 owns a shared asset referenced by active edition 2026-12-16.1!
            _seed_local_published(
                pub,
                edition="2026-01-01.1",
                asset_id="basemap.shared",
                filename="shared.pmtiles",
                payload=self.b1,
                set_current=False,
            )
            _seed_local_published(
                pub,
                edition="2026-06-01.1",
                asset_id="nautical.unreferenced",
                filename="old.pmtiles",
                payload=self.b2,
                set_current=False,
            )
            _seed_local_published(
                pub,
                edition="2026-12-15.1",
                asset_id="nautical.chart",
                filename="chart.pmtiles",
                payload=self.b2,
                set_current=False,
            )
            # Active 2026-12-16.1 references its own asset PLUS the shared asset from 2026-01-01.1.
            shared_asset_entry = _make_manifest(
                edition="2026-01-01.1",
                asset_id="basemap.shared",
                filename="shared.pmtiles",
                payload=self.b1,
            )["assets"][0]
            m_curr = _make_manifest(
                edition="2026-12-16.1",
                asset_id="nautical.chart",
                filename="chart.pmtiles",
                payload=self.b2,
                extra_assets=[shared_asset_entry],
            )
            (pub / "editions" / "nautical.chart" / "2026-12-16.1").mkdir(parents=True)
            (pub / "editions" / "nautical.chart" / "2026-12-16.1" / "chart.pmtiles").write_bytes(self.b2)
            m_curr_bytes = serialize_manifest(m_curr).encode("utf-8")
            (pub / "manifests" / "2026-12-16.1").mkdir(parents=True)
            (pub / "manifests" / "2026-12-16.1" / "manifest.json").write_bytes(m_curr_bytes)
            write_current_pointer_local(
                pub,
                build_current_pointer(
                    "2026-12-16.1",
                    manifest_sha256=sha256_hex(m_curr_bytes),
                    previous_edition="2026-12-15.1",
                    rollback_edition="2026-12-15.1",
                ),
            )

            # Seed expired candidate builds (>14d), expired tmp (>3d), and fresh build/tmp.
            now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
            old_build_file = cand / "builds" / "old-build" / "reports" / "r.json"
            old_build_file.parent.mkdir(parents=True)
            old_build_file.write_text("{}", encoding="utf-8")
            old_ts = (now - timedelta(days=20)).timestamp()
            os.utime(old_build_file, (old_ts, old_ts))

            old_tmp_file = cand / "tmp" / "old-tmp" / "scratch.bin"
            old_tmp_file.parent.mkdir(parents=True)
            old_tmp_file.write_bytes(b"tmp")
            old_tmp_ts = (now - timedelta(days=5)).timestamp()
            os.utime(old_tmp_file, (old_tmp_ts, old_tmp_ts))

            fresh_build_file = cand / "builds" / "fresh-build" / "reports" / "r.json"
            fresh_build_file.parent.mkdir(parents=True)
            fresh_build_file.write_text("{}", encoding="utf-8")
            fresh_ts = (now - timedelta(days=1)).timestamp()
            os.utime(fresh_build_file, (fresh_ts, fresh_ts))

            # Dry run makes zero deletions.
            dry = apply_retention(pub, candidate_dir=cand, retain=2, dry_run=True, now_dt=now)
            self.assertTrue(dry["dry_run"])
            self.assertTrue((pub / "editions" / "nautical.unreferenced" / "2026-06-01.1" / "old.pmtiles").exists())

            # Real execution via cleanup_editions alias.
            res = cleanup_editions(pub, candidate_dir=cand, retain=2, dry_run=False, now_dt=now)
            self.assertTrue(res["ok"])
            self.assertEqual(res["prunable_editions"], ["2026-01-01.1", "2026-06-01.1"])
            self.assertIn(
                "editions/basemap.shared/2026-01-01.1/shared.pmtiles",
                res["skipped_shared_assets"],
            )
            # Shared asset preserved, unreferenced asset deleted, current & rollback preserved!
            self.assertTrue((pub / "editions" / "basemap.shared" / "2026-01-01.1" / "shared.pmtiles").is_file())
            self.assertFalse((pub / "editions" / "nautical.unreferenced" / "2026-06-01.1" / "old.pmtiles").exists())
            self.assertTrue((pub / "manifests" / "current.json").is_file())
            self.assertTrue((pub / "editions" / "nautical.chart" / "2026-12-15.1" / "chart.pmtiles").is_file())
            self.assertTrue((pub / "editions" / "nautical.chart" / "2026-12-16.1" / "chart.pmtiles").is_file())
            # Candidate expiry verified.
            self.assertFalse(old_build_file.exists())
            self.assertFalse(old_tmp_file.exists())
            self.assertTrue(fresh_build_file.is_file())


class TestS3AndHttpDeliveryIntegration(unittest.TestCase):
    """End-to-end tests with real LocalS3V4Server (SigV4) and real MapsDeliveryHTTPServer."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pmtiles_v1, _ = build_provincetown_fixture_pmtiles(extra_tiles=6, tile_payload_bytes=2048)
        cls.pmtiles_v2, _ = build_provincetown_fixture_pmtiles(extra_tiles=8, tile_payload_bytes=2048)
        cls.pmtiles_v3, _ = build_provincetown_fixture_pmtiles(extra_tiles=10, tile_payload_bytes=2048)

    def test_full_s3_lifecycle_publish_verify_failed_drill_rollback_retention_and_concurrency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_s3_") as tmp:
            s3_root = Path(tmp) / "s3"
            s3 = LocalS3V4Server(s3_root, host="127.0.0.1", port=0, region="auto")
            s3.add_bucket("map-candidates", zone=BucketZone.CANDIDATES)
            s3.add_bucket("map-published", zone=BucketZone.PUBLISHED)
            s3.add_bucket("map-restricted", zone=BucketZone.RESTRICTED)

            builder_ak, builder_sk = "pipe_builder_ak", "pipe_builder_sk_secret_val"
            delivery_ak, delivery_sk = "pipe_delivery_ak", "pipe_delivery_sk_secret_val"
            s3.add_principal(
                builder_ak,
                builder_sk,
                {
                    "map-candidates": ("HeadObject", "GetObject", "PutObject", "DeleteObject", "ListBucket"),
                    "map-published": ("HeadObject", "GetObject", "PutObject", "DeleteObject", "ListBucket"),
                },
            )
            s3.add_principal(
                delivery_ak,
                delivery_sk,
                {"map-published": ("HeadObject", "GetObject")},
            )

            with s3:
                cand_cfg = BucketConfig(
                    zone=BucketZone.CANDIDATES,
                    bucket="map-candidates",
                    endpoint=s3.url,
                    access_key_id=builder_ak,
                    secret_access_key=builder_sk,
                    region="auto",
                    addressing_style="path",
                )
                pub_cfg_rw = BucketConfig(
                    zone=BucketZone.PUBLISHED,
                    bucket="map-published",
                    endpoint=s3.url,
                    access_key_id=builder_ak,
                    secret_access_key=builder_sk,
                    region="auto",
                    addressing_style="path",
                )
                pub_cfg_ro = BucketConfig(
                    zone=BucketZone.PUBLISHED,
                    bucket="map-published",
                    endpoint=s3.url,
                    access_key_id=delivery_ak,
                    secret_access_key=delivery_sk,
                    region="auto",
                    addressing_style="path",
                )

                builder_cfg = PipelineConfig(
                    environment="development",
                    backend="s3",
                    topology=TopologyConfig(
                        role=PrincipalRole.BUILDER,
                        buckets={
                            BucketZone.CANDIDATES: cand_cfg,
                            BucketZone.PUBLISHED: pub_cfg_rw,
                        },
                    ),
                    catalog_root=REPO_ROOT,
                    upload_timeout_seconds=120.0,
                    read_timeout_seconds=30.0,
                )
                cand_store, pub_store = build_builder_s3_stores(builder_cfg)
                self.assertEqual(cand_store._backend._timeout, 120.0)  # noqa: SLF001
                self.assertEqual(pub_store._backend._timeout, 120.0)  # noqa: SLF001

                delivery_store = ScopedObjectStore(
                    S3V4Client(pub_cfg_ro, timeout_seconds=15.0),
                    role=PrincipalRole.DELIVERY,
                    zone=BucketZone.PUBLISHED,
                )
                d_cfg = DeliveryConfig(
                    env="development",
                    host="127.0.0.1",
                    port=8080,
                    allowed_origins=(ALLOWED_ORIGIN,),
                    socket_timeout_seconds=15.0,
                )
                delivery_srv = create_server(MapsDeliveryApp(delivery_store, d_cfg), host="127.0.0.1", port=0)
                srv_thread = threading.Thread(
                    target=delivery_srv.serve_forever,
                    kwargs={"poll_interval": 0.05},
                    daemon=True,
                )
                srv_thread.start()
                try:
                    base_url = delivery_srv.base_url

                    # 1. Stage & publish v1 (2026-12-14.1) and v2 (2026-12-15.1).
                    for ed, bid, data in (
                        ("2026-12-14.1", "s3-build-1", self.pmtiles_v1),
                        ("2026-12-15.1", "s3-build-2", self.pmtiles_v2),
                    ):
                        m = _make_manifest(edition=ed, payload=data)
                        stage_candidate_s3(
                            cand_store,
                            build_id=bid,
                            manifest=m,
                            artifacts={"nautical.chart": data},
                        )
                        pub_res = publish_candidate_s3(
                            cand_store,
                            pub_store,
                            build_id=bid,
                            edition=ed,
                            catalog_root=REPO_ROOT,
                        )
                        self.assertTrue(pub_res["ok"])
                        self.assertEqual(pub_res["edition"], ed)

                    # 2. Verify live HTTP delivery + cost/size/transfer telemetry.
                    v_rep = verify_published(
                        base_url=base_url,
                        published_store=pub_store,
                        candidates_store=cand_store,
                        edition="2026-12-15.1",
                        catalog_root=REPO_ROOT,
                        uploaded_bytes=len(self.pmtiles_v2),
                    )
                    self.assertTrue(v_rep["ok"], f"Verify failed: {v_rep}")
                    self.assertGreaterEqual(v_rep["duration_s"], 0.0)
                    self.assertGreaterEqual(v_rep["verify_duration_s"], 0.0)
                    self.assertEqual(v_rep["total_size_bytes"], len(self.pmtiles_v2))
                    self.assertGreater(v_rep["verified_bytes"], 0)
                    self.assertGreater(v_rep["projected_monthly_cost_usd"], 0.0)

                    # 3. Concurrent HTTP polling during failed build, valid v3 promote, and rollback v3 -> v2.
                    stop_evt = threading.Event()
                    poll_errors: list[str] = []
                    poll_count = 0

                    def _poller() -> None:
                        nonlocal poll_count
                        import http.client

                        parsed = urlsplit(base_url)
                        while not stop_evt.is_set():
                            conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5.0)
                            try:
                                conn.request("GET", "/v1/maps/manifests/current.json", headers={"Connection": "close"})
                                r1 = conn.getresponse()
                                b1 = r1.read()
                                s1 = r1.status
                                r1.close()
                                if s1 != 200:
                                    poll_errors.append(f"current.json HTTP {s1}")
                                    continue
                                cur = json.loads(b1.decode("utf-8"))
                                mpath = cur["manifest_path"]
                                conn.close()

                                conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5.0)
                                conn.request("GET", mpath, headers={"Connection": "close"})
                                r2 = conn.getresponse()
                                b2 = r2.read()
                                s2 = r2.status
                                r2.close()
                                if s2 != 200:
                                    poll_errors.append(f"{mpath} HTTP {s2}")
                                    continue
                                mdoc = json.loads(b2.decode("utf-8"))
                                if mdoc["edition"] != cur["edition"]:
                                    poll_errors.append(f"edition mismatch {cur['edition']} vs {mdoc['edition']}")
                                    continue
                                apath = urlsplit(mdoc["assets"][0]["url"]).path
                                conn.close()

                                conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5.0)
                                conn.request(
                                    "GET",
                                    apath,
                                    headers={"Range": "bytes=0-126", "Origin": ALLOWED_ORIGIN, "Connection": "close"},
                                )
                                r3 = conn.getresponse()
                                b3 = r3.read()
                                s3_status = r3.status
                                r3.close()
                                if s3_status != 206:
                                    poll_errors.append(f"Range {apath} HTTP {s3_status}")
                                    continue
                                PMTilesHeader.unpack(b3)
                                poll_count += 1
                            except Exception as exc:
                                poll_errors.append(f"{type(exc).__name__}: {exc}")
                            finally:
                                conn.close()

                    poller = threading.Thread(target=_poller, daemon=True)
                    poller.start()
                    try:
                        # 3a. Failed corrupt build -> rejected cleanly.
                        m_bad = _make_manifest(edition="2026-12-16.1", payload=self.pmtiles_v3)
                        stage_candidate_s3(
                            cand_store,
                            build_id="s3-fail-1",
                            manifest=m_bad,
                            artifacts={"nautical.chart": self.pmtiles_v3},
                            inject_failure="corrupt_checksum",
                        )
                        with self.assertRaises(PipelineRejectionError):
                            publish_candidate_s3(
                                cand_store,
                                pub_store,
                                build_id="s3-fail-1",
                                edition="2026-12-16.1",
                                catalog_root=REPO_ROOT,
                            )

                        # 3b. Valid v3 promote (2026-12-16.1).
                        stage_candidate_s3(
                            cand_store,
                            build_id="s3-build-3",
                            manifest=m_bad,
                            artifacts={"nautical.chart": self.pmtiles_v3},
                        )
                        res_v3 = publish_candidate_s3(
                            cand_store,
                            pub_store,
                            build_id="s3-build-3",
                            edition="2026-12-16.1",
                            catalog_root=REPO_ROOT,
                        )
                        self.assertEqual(res_v3["edition"], "2026-12-16.1")

                        # 3c. Stale ETag rollback conflict (412) refused cleanly.
                        with self.assertRaises(PipelineRejectionError) as ctx_etag:
                            rollback_published_s3(
                                pub_store,
                                "2026-12-15.1",
                                expected_current="2026-12-16.1",
                                expected_etag='"stale-etag-value"',
                                catalog_root=REPO_ROOT,
                            )
                        self.assertEqual(ctx_etag.exception.code, "concurrent_pointer_conflict")

                        # 3d. Valid atomic rollback v3 -> v2.
                        rb_res = rollback_published_s3(
                            pub_store,
                            "2026-12-15.1",
                            expected_current="2026-12-16.1",
                            catalog_root=REPO_ROOT,
                        )
                        self.assertTrue(rb_res["ok"])
                        self.assertEqual(rb_res["edition"], "2026-12-15.1")
                    finally:
                        stop_evt.set()
                        poller.join(timeout=5.0)

                    self.assertEqual(poll_errors, [], f"Concurrent polling saw errors: {poll_errors}")
                    self.assertGreater(poll_count, 0)

                    # 4. S3 retention cleanup with allow_retention_delete=True prunes 2026-12-14.1,
                    # preserves active 2026-12-15.1 and rolled_back_from 2026-12-16.1, and expires old tmp/.
                    cand_store.put_object(candidate_tmp_key("tmp-1", "scratch.bin"), b"scratch")
                    _, pub_ret_store = build_builder_s3_stores(builder_cfg, allow_retention_delete=True)
                    future_now = datetime.now(timezone.utc) + timedelta(days=30)
                    ret_res = apply_retention_s3(
                        pub_ret_store,
                        candidates_store=cand_store,
                        retain=2,
                        now_dt=future_now,
                    )
                    self.assertEqual(ret_res["prunable_editions"], ["2026-12-14.1"])
                    self.assertIn(published_manifest_key("2026-12-14.1"), ret_res["deleted_published_keys"])
                    self.assertIn("tmp/tmp-1/scratch.bin", ret_res["deleted_candidate_keys"])
                finally:
                    delivery_srv.shutdown()
                    delivery_srv.server_close()
                    srv_thread.join(timeout=5.0)


class TestMonitoringAlertsAndDrills(unittest.TestCase):
    """Verify alert thresholds, webhook redaction, drill suppression, and worker exit codes."""

    def test_evaluate_alerts_thresholds(self) -> None:
        base_ok = collect_release_metrics(
            edition="2026-12-16.1",
            asset_sizes_bytes={"chart": 1000},
            monthly_sessions=100,
        )
        sev, alerts = evaluate_alerts(base_ok)
        self.assertEqual(sev, "ok")
        self.assertEqual(alerts, [])

        # Single build failure -> warning; 2 consecutive -> critical.
        sev1, a1 = evaluate_alerts(base_ok, consecutive_build_failures=1)
        self.assertEqual(sev1, "warning")
        self.assertEqual(a1[0]["code"], "build_failure")

        sev2, a2 = evaluate_alerts(base_ok, consecutive_build_failures=2)
        self.assertEqual(sev2, "critical")
        self.assertEqual(a2[0]["code"], "consecutive_build_failures")

        # Overdue build & monitor -> warning.
        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
        sev_od, a_od = evaluate_alerts(
            base_ok,
            last_build_at="2026-12-13T00:00:00Z",
            last_monitor_at="2026-12-16T09:00:00Z",
            now_dt=now,
        )
        self.assertEqual(sev_od, "warning")
        codes_od = {a["code"] for a in a_od}
        self.assertIn("build_overdue", codes_od)
        self.assertIn("monitor_overdue", codes_od)

        # High egress & cost -> critical CDN trigger & cost critical.
        high_egress = collect_release_metrics(
            edition="2026-12-16.1",
            asset_sizes_bytes={"chart": 5_000_000},
            monthly_sessions=120_000,
            mb_per_session_range=3.5,
        )
        sev_hi, a_hi = evaluate_alerts(high_egress)
        self.assertEqual(sev_hi, "critical")
        codes_hi = {a["code"] for a in a_hi}
        self.assertIn("monthly_cost_critical", codes_hi)
        self.assertIn("monthly_egress_cdn_trigger", codes_hi)

    def test_webhook_redaction_drill_suppression_and_non_blocking_error(self) -> None:
        fake_tigris = "tsec_" + "A1b2C3d4E5f6G7h8I9j0K1L2"
        fake_gh = "ghp_" + "1234567890abcdefghij1234567890"
        fake_local = "/" + "home/" + "operator/secret.key"

        with _CaptureWebhookServer(status_code=200) as hook:
            # 1. Drill suppresses external HTTP dispatch completely.
            suppressed = dispatch_alert_webhook(
                hook.url,
                {"msg": "drill alert"},
                drill=True,
                allow_insecure_loopback=True,
            )
            self.assertFalse(suppressed["dispatched"])
            self.assertTrue(suppressed["suppressed"])
            self.assertEqual(len(hook.received), 0)

            # 2. Real dispatch scrubs all secret patterns and local paths.
            sent = dispatch_alert_webhook(
                hook.url,
                {
                    "msg": f"leaked {fake_tigris} and {fake_gh} at {fake_local}",
                    "extra": "custom-secret-value-9999",
                },
                allow_insecure_loopback=True,
                extra_secrets=("custom-secret-value-9999",),
            )
            self.assertTrue(sent["dispatched"])
            self.assertEqual(sent["status_code"], 200)
            self.assertEqual(len(hook.received), 1)
            body_text = hook.received[0][1].decode("utf-8")
            self.assertNotIn(fake_tigris, body_text)
            self.assertNotIn(fake_gh, body_text)
            self.assertNotIn("operator/secret.key", body_text)
            self.assertNotIn("custom-secret-value-9999", body_text)
            self.assertIn("[REDACTED]", body_text)

        # 3. Unreachable webhook returns dispatched=False cleanly without crashing.
        failed = dispatch_alert_webhook(
            "http://127.0.0.1:1/unreachable",
            {"msg": "test"},
            timeout_seconds=1.0,
            allow_insecure_loopback=True,
        )
        self.assertFalse(failed["dispatched"])
        self.assertIsNotNone(failed["error"])

    def test_worker_monitor_exit_codes_and_failed_build_drill(self) -> None:
        pmtiles_bytes, _ = build_provincetown_fixture_pmtiles(extra_tiles=3, tile_payload_bytes=512)
        with tempfile.TemporaryDirectory(prefix="test_pipe_drill_") as tmp:
            root = Path(tmp)
            pub, cand = root / "pub", root / "cand"
            pub.mkdir()
            cand.mkdir()
            _seed_local_published(pub, edition="2026-12-16.1", payload=pmtiles_bytes)

            # Healthy local monitor exits 0.
            ok_cfg = MonitorConfig(
                backend="local",
                published_dir=pub,
                candidate_dir=cand,
                catalog_root=REPO_ROOT,
            )
            rc_ok, rep_ok = run_worker_monitor(ok_cfg)
            self.assertEqual(rc_ok, 0)
            self.assertEqual(rep_ok["severity"], "ok")

            # Critical failure (unreadable active edition) exits 1.
            empty_pub = root / "empty_pub"
            empty_pub.mkdir()
            crit_cfg = MonitorConfig(backend="local", published_dir=empty_pub)
            rc_crit, rep_crit = run_worker_monitor(crit_cfg)
            self.assertEqual(rc_crit, 1)
            self.assertEqual(rep_crit["severity"], "critical")

            # Full failed build drill suppresses webhook and keeps prior release intact.
            with _CaptureWebhookServer() as hook:
                cand_manifest = _make_manifest(edition="2026-12-16.2", payload=pmtiles_bytes)
                drill_res = run_failed_build_drill(
                    published_dir=pub,
                    candidate_dir=cand,
                    candidate_manifest=cand_manifest,
                    artifacts={"nautical.chart": pmtiles_bytes},
                    catalog_root=REPO_ROOT,
                    webhook_url=hook.url,
                    allow_insecure_loopback_webhook=True,
                )
                self.assertTrue(drill_res["ok"], f"Drill failed: {drill_res}")
                self.assertTrue(drill_res["all_failures_rejected"])
                self.assertTrue(drill_res["previous_release_readable"])
                self.assertTrue(drill_res["webhook_suppressed"])
                self.assertEqual(len(hook.received), 0)

            # Local worker build readiness check & retention worker.
            w_cfg = PipelineConfig(
                backend="local",
                candidate_dir=cand,
                published_dir=pub,
                catalog_root=REPO_ROOT,
            )
            wb = run_worker_build(w_cfg)
            self.assertTrue(wb["ok"])
            self.assertEqual(wb["mode"], "readiness_check")
            wr = run_worker_retention(w_cfg, dry_run=True)
            self.assertTrue(wr["ok"])


class TestPipelineCliContract(unittest.TestCase):
    """Verify strict exit-0 / exit-1 CLI contract (never exit 2, never argparse usage, never traceback)."""

    def _run_cli(self, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-B", "-m", "maps.pipeline", *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _assert_clean_rejection(self, proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        self.assertEqual(proc.returncode, 1, f"Expected rc=1, got {proc.returncode}: {proc.stderr}")
        combined_low = (proc.stdout + "\n" + proc.stderr).lower()
        self.assertNotIn("usage:", combined_low)
        self.assertNotIn("unrecognized arguments", combined_low)
        self.assertNotIn("traceback (most recent call last):", combined_low)
        self.assertTrue(proc.stderr.strip(), "Expected structured error JSON on stderr")
        return json.loads(proc.stderr.strip().splitlines()[-1])

    def test_cli_publish_rollback_cleanup_and_clean_rejections(self) -> None:
        pm1, _ = build_provincetown_fixture_pmtiles(extra_tiles=2, tile_payload_bytes=512)
        pm2, _ = build_provincetown_fixture_pmtiles(extra_tiles=3, tile_payload_bytes=512)
        with tempfile.TemporaryDirectory(prefix="test_pipe_cli_") as tmp:
            root = Path(tmp)
            pub, cand, restr = root / "pub", root / "cand", root / "restr"
            for d in (pub, cand, restr):
                d.mkdir()
            _seed_local_published(pub, edition="2026-12-15.1", payload=pm1)

            # Stage valid 2026-12-16.1 via CLI.
            m_src = root / "m2.json"
            a_src = root / "chart.pmtiles"
            a_src.write_bytes(pm2)
            m_src.write_text(
                json.dumps(_make_manifest(edition="2026-12-16.1", payload=pm2)),
                encoding="utf-8",
            )
            p_stage = self._run_cli(
                "stage",
                "--candidate-dir",
                str(cand),
                "--manifest",
                str(m_src),
                "--artifact",
                f"nautical.chart={a_src}",
            )
            self.assertEqual(p_stage.returncode, 0, p_stage.stderr)
            self.assertTrue(json.loads(p_stage.stdout)["ok"])

            # Publish via CLI with MAPS_RESTRICTED_DIR present in local env (Trap #4).
            p_pub = self._run_cli(
                "publish",
                "--candidate-dir",
                str(cand),
                "--published-dir",
                str(pub),
                "--manifest",
                str(cand / "manifests" / "2026-12-16.1" / "manifest.json"),
                "--catalog-root",
                str(REPO_ROOT),
                env_extra={
                    "MAPS_STORAGE_BACKEND": "local",
                    "MAPS_RESTRICTED_DIR": str(restr),
                },
            )
            self.assertEqual(p_pub.returncode, 0, p_pub.stderr)
            self.assertEqual(json.loads(p_pub.stdout)["edition"], "2026-12-16.1")

            # Stale rollback expected-current -> exit 1 (never 2, never usage, never traceback).
            p_bad_rb = self._run_cli(
                "rollback",
                "--published-dir",
                str(pub),
                "--to-edition",
                "2026-12-15.1",
                "--expected-current",
                "2026-12-14.1",
            )
            err_rb = self._assert_clean_rejection(p_bad_rb)
            self.assertEqual(err_rb["code"], "rollback_current_mismatch")

            # Valid rollback via CLI -> exit 0.
            p_ok_rb = self._run_cli(
                "rollback",
                "--published-dir",
                str(pub),
                "--to-edition",
                "2026-12-15.1",
                "--expected-current",
                "2026-12-16.1",
            )
            self.assertEqual(p_ok_rb.returncode, 0, p_ok_rb.stderr)
            self.assertEqual(json.loads(p_ok_rb.stdout)["edition"], "2026-12-15.1")

            # Cleanup via CLI -> exit 0.
            p_clean = self._run_cli(
                "cleanup",
                "--candidate-dir",
                str(cand),
                "--published-dir",
                str(pub),
                "--retain",
                "2",
            )
            self.assertEqual(p_clean.returncode, 0, p_clean.stderr)
            self.assertTrue(json.loads(p_clean.stdout)["ok"])

            # Invalid CLI flag -> exit 1 (NOT exit 2, NOT argparse usage!).
            p_bad_flag = self._run_cli("publish", "--nonexistent-flag")
            err_flag = self._assert_clean_rejection(p_bad_flag)
            self.assertEqual(err_flag["code"], "invalid_cli_arguments")

            # Missing subcommand -> exit 1.
            p_no_cmd = self._run_cli()
            err_cmd = self._assert_clean_rejection(p_no_cmd)
            self.assertEqual(err_cmd["code"], "missing_subcommand")


class TestPackagingAndPrivacy(unittest.TestCase):
    """Static verification of pure-stdlib import safety, Dockerfiles, Railway IaC, and runbook privacy."""

    def test_bare_system_python_stdlib_import_coexistence(self) -> None:
        sys_py = "/usr/bin/python3"
        if not Path(sys_py).exists():
            self.skipTest("/usr/bin/python3 not present")
        proc = subprocess.run(
            [sys_py, "-B", "-c", "import maps, maps.storage, maps.server, maps.pipeline; print('STDLIB_OK')"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "STDLIB_OK")

    def test_no_tests_maps_init_file(self) -> None:
        self.assertFalse((REPO_ROOT / "tests" / "maps" / "__init__.py").exists())

    def test_pipeline_dockerfile_requirements_and_railway_iac_isolation(self) -> None:
        df_pipe = (REPO_ROOT / "deploy" / "railway" / "maps" / "Dockerfile.pipeline").read_text(encoding="utf-8")
        self.assertIn("FROM python:3.12-slim", df_pipe)
        self.assertIn("--only-binary=:all:", df_pipe)
        self.assertIn("requirements.pipeline.txt", df_pipe)
        self.assertIn("COPY products/", df_pipe)
        self.assertIn("COPY schemas/v1/", df_pipe)
        self.assertIn("USER 65534:65534", df_pipe)
        self.assertIn("import jsonschema, pyproj, rfc3339_validator, maps, maps.validate", df_pipe)

        # requirements.pipeline.txt matches scripts/catalog/requirements.txt exact pinned set.
        cat_reqs = {
            line.strip()
            for line in (REPO_ROOT / "scripts" / "catalog" / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        pipe_reqs = {
            line.strip()
            for line in (REPO_ROOT / "deploy" / "railway" / "maps" / "requirements.pipeline.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        self.assertEqual(pipe_reqs, cat_reqs)

        # Railway IaC isolation and watch-pattern checks.
        iac_text = (REPO_ROOT / "deploy" / "railway" / "maps" / ".railway" / "railway.ts").read_text(encoding="utf-8")
        self.assertIn('export const partial = "maps";', iac_text)
        self.assertIn('group("Map Automation", [mapsBuilder, mapsMonitor])', iac_text)
        self.assertIn('MAPS_S3_UPLOAD_TIMEOUT_SECONDS: "300"', iac_text)
        for pattern in (
            '"products/*/records/**"',
            '"schemas/v1/**"',
            '"releases/v1/index.json"',
            '"maps/server/**"',
        ):
            self.assertIn(pattern, iac_text)
        self.assertNotIn("RAILWAY_API_TOKEN", iac_text)

        for svc_name, forbidden_tokens in (
            ("maps-delivery", ("map-candidates", "map-restricted", "map-published.ACCESS_KEY_ID", "map-published.SECRET_ACCESS_KEY")),
            ("maps-builder", ("map-restricted",)),
            ("maps-monitor", ("map-candidates", "map-restricted", "map-published.ACCESS_KEY_ID", "map-published.SECRET_ACCESS_KEY")),
        ):
            match = re.search(
                rf'service\("{re.escape(svc_name)}",\s*\{{.*?\n\s*\}}\);',
                iac_text,
                flags=re.DOTALL,
            )
            self.assertIsNotNone(match, f"Missing service block for {svc_name}")
            assert match is not None
            block = match.group(0)
            for tok in forbidden_tokens:
                self.assertNotIn(tok, block, f"{svc_name} must not reference {tok!r}")

    def test_automation_runbook_keywords_and_privacy(self) -> None:
        doc_path = REPO_ROOT / "docs" / "operations" / "maps-automation.md"
        text = doc_path.read_text(encoding="utf-8")
        lower = text.lower()
        for kw in ("alert", "rollback", "cost", "retention", "recovery"):
            self.assertIn(kw, lower)
        self.assertIn("254d9311dbfbb85ebca122212c7dde254df65996", text)
        self.assertIn("@provincetown-harbormaster", text)
        self.assertIn("@petergene", text)
        # Zero emails, phone/SSN shapes, local paths, or sk-/AKIA/ghp_ secret prefixes.
        self.assertNotRegex(text, r"[\w.+-]+@[\w.-]+\.[a-z]{2,}\b")
        self.assertNotRegex(text, r"(?i)(?:github_pat_|gh[pousr]_|sk-|AKIA)[\w-]{10,}")
        self.assertNotRegex(text, r"(?i)(?:/home/|/Users/|/Volumes/)")


class TestIteration2RemediationRegressions(unittest.TestCase):
    """Regression coverage for BL-1 through BL-10 and local pointer flock hardening."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pm1, _ = build_provincetown_fixture_pmtiles(extra_tiles=2, tile_payload_bytes=512)
        cls.pm2, _ = build_provincetown_fixture_pmtiles(extra_tiles=4, tile_payload_bytes=512)
        cls.pm3, _ = build_provincetown_fixture_pmtiles(extra_tiles=6, tile_payload_bytes=512)

    def _run_cli(
        self,
        *args: str,
        env_extra: dict[str, str] | None = None,
        clear_maps_env: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        if clear_maps_env:
            for key in list(env.keys()):
                if key.startswith(("MAPS_", "CANDIDATE_", "PUBLISHED_", "RESTRICTED_")):
                    env.pop(key, None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-B", "-m", "maps.pipeline", *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _start_s3_pair(self, root: Path) -> tuple[LocalS3V4Server, PipelineConfig]:
        s3 = LocalS3V4Server(root / "s3", host="127.0.0.1", port=0, region="auto")
        s3.add_bucket("map-candidates", zone=BucketZone.CANDIDATES)
        s3.add_bucket("map-published", zone=BucketZone.PUBLISHED)
        s3.add_principal(
            "r2_builder_ak",
            "r2_builder_sk_val",
            {
                "map-candidates": ("HeadObject", "GetObject", "PutObject", "DeleteObject", "ListBucket"),
                "map-published": ("HeadObject", "GetObject", "PutObject", "DeleteObject", "ListBucket"),
            },
        )
        s3.start()
        cand_cfg = BucketConfig(
            zone=BucketZone.CANDIDATES,
            bucket="map-candidates",
            endpoint=s3.url,
            access_key_id="r2_builder_ak",
            secret_access_key="r2_builder_sk_val",
            region="auto",
            addressing_style="path",
        )
        pub_cfg = BucketConfig(
            zone=BucketZone.PUBLISHED,
            bucket="map-published",
            endpoint=s3.url,
            access_key_id="r2_builder_ak",
            secret_access_key="r2_builder_sk_val",
            region="auto",
            addressing_style="path",
        )
        cfg = PipelineConfig(
            environment="development",
            backend="s3",
            topology=TopologyConfig(
                role=PrincipalRole.BUILDER,
                buckets={BucketZone.CANDIDATES: cand_cfg, BucketZone.PUBLISHED: pub_cfg},
            ),
            catalog_root=REPO_ROOT,
        )
        return s3, cfg

    def test_bl1_s3_worker_build_symlink_manifest_error_source_dir_and_retain_type(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl1_") as tmp:
            root = Path(tmp)
            s3, cfg = self._start_s3_pair(root)
            try:
                cand_store, _ = build_builder_s3_stores(cfg)
                restr = root / "restricted"
                restr.mkdir()
                secret_file = restr / "secret.pmtiles"
                secret_file.write_bytes(self.pm1)

                sym_art = root / "sym.pmtiles"
                sym_art.symlink_to(secret_file)
                m_path = root / "m.json"
                m_path.write_text(
                    json.dumps(_make_manifest(edition="2026-12-16.1", payload=self.pm1)),
                    encoding="utf-8",
                )

                # 1. Symlinked artifact is rejected (no Path.read_bytes bypass) & failure report persisted.
                log_buf = io.StringIO()
                with self.assertRaises(PipelineRejectionError) as ctx_sym:
                    run_worker_build(
                        cfg,
                        build_id="bl1-sym-1",
                        manifest_path=m_path,
                        artifacts={"nautical.chart": sym_art},
                        dry_run=True,
                        log_stream=log_buf,
                    )
                self.assertEqual(ctx_sym.exception.code, "symlink_rejected")
                fail_rep = json.loads(
                    cand_store.get_object("builds/bl1-sym-1/reports/failure-report.json").body.decode("utf-8")
                )
                self.assertFalse(fail_rep["ok"])
                self.assertEqual(fail_rep["rejection"]["code"], "symlink_rejected")
                self.assertIn("worker_build_rejected", log_buf.getvalue())

                # 2. Missing/invalid manifest_path converts ManifestLoadError -> invalid_manifest + failure report.
                log_buf2 = io.StringIO()
                with self.assertRaises(PipelineRejectionError) as ctx_badm:
                    run_worker_build(
                        cfg,
                        build_id="bl1-badm-1",
                        manifest_path=root / "does-not-exist.json",
                        dry_run=True,
                        log_stream=log_buf2,
                    )
                self.assertEqual(ctx_badm.exception.code, "invalid_manifest")
                fail_rep2 = json.loads(
                    cand_store.get_object("builds/bl1-badm-1/reports/failure-report.json").body.decode("utf-8")
                )
                self.assertEqual(fail_rep2["rejection"]["code"], "invalid_manifest")

                # 3. source_dir works in S3 mode and rejects intermediate symlink inside source_dir.
                src_ok = root / "src_ok"
                (src_ok / "editions" / "nautical.chart" / "2026-12-16.1").mkdir(parents=True)
                (src_ok / "editions" / "nautical.chart" / "2026-12-16.1" / "chart.pmtiles").write_bytes(self.pm1)
                ok_res = run_worker_build(
                    cfg,
                    build_id="bl1-src-ok",
                    manifest_path=m_path,
                    source_dir=src_ok,
                    dry_run=True,
                )
                self.assertTrue(ok_res["ok"])
                self.assertIn(
                    "builds/bl1-src-ok/editions/nautical.chart/2026-12-16.1/chart.pmtiles",
                    ok_res["stage"]["staged_keys"],
                )

                src_sym = root / "src_sym"
                src_sym.mkdir()
                (src_sym / "editions").symlink_to(restr)
                with self.assertRaises(PipelineRejectionError) as ctx_src_sym:
                    run_worker_build(
                        cfg,
                        build_id="bl1-src-sym",
                        manifest_path=m_path,
                        source_dir=src_sym,
                        dry_run=True,
                    )
                self.assertEqual(ctx_src_sym.exception.code, "symlink_rejected")

                # 4. run_worker_retention rejects boolean and float retain without int() coercion.
                for bad_retain in (True, False, 1.5, 0, -2):
                    with self.subTest(retain=bad_retain):
                        with self.assertRaises(PipelineConfigError) as ctx_ret:
                            run_worker_retention(cfg, retain=bad_retain, dry_run=True)  # type: ignore[arg-type]
                        self.assertEqual(ctx_ret.exception.code, "invalid_integer")
            finally:
                s3.stop()

    def test_bl2_verify_published_genuine_catalog_validation_sha_and_pointer_ok(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl2_") as tmp:
            pub = Path(tmp) / "pub"
            pub.mkdir()
            _seed_local_published(pub, edition="2026-12-16.1", payload=self.pm1)

            # 1. catalog_root=None never claims catalog_root_checked=True.
            rep_no_cat = verify_published(published_dir=pub, catalog_root=None)
            self.assertTrue(rep_no_cat["ok"])
            self.assertFalse(rep_no_cat["catalog_root_checked"])

            # 2. Valid catalog_root validates genuinely and sets catalog_root_checked=True.
            rep_ok = verify_published(published_dir=pub, catalog_root=REPO_ROOT)
            self.assertTrue(rep_ok["ok"])
            self.assertTrue(rep_ok["catalog_root_checked"])
            self.assertTrue(rep_ok["checks"]["manifest_validation"]["ok"])

            # 3. Nonexistent catalog_root fails validation cleanly instead of faking ok=True.
            rep_bogus_cat = verify_published(published_dir=pub, catalog_root="/nonexistent/bogus/catalog")
            self.assertFalse(rep_bogus_cat["ok"])
            self.assertTrue(rep_bogus_cat["catalog_root_checked"])
            self.assertFalse(rep_bogus_cat["checks"]["manifest_validation"]["ok"])

            # 4. Pointer manifest_sha256 drift is caught.
            ptr_path = pub / "manifests" / "current.json"
            ptr_doc = json.loads(ptr_path.read_text(encoding="utf-8"))
            orig_ptr_bytes = ptr_path.read_bytes()
            ptr_doc["manifest_sha256"] = "0" * 64
            ptr_path.write_text(json.dumps(ptr_doc), encoding="utf-8")
            rep_drift = verify_published(published_dir=pub, catalog_root=REPO_ROOT)
            self.assertFalse(rep_drift["ok"])
            self.assertFalse(rep_drift["checks"]["edition_manifest"]["ok"])
            ptr_path.write_bytes(orig_ptr_bytes)

            # 5. Tampering manifest with restricted parent & bad bounds fails verify_published & monitor.
            m_path = pub / "manifests" / "2026-12-16.1" / "manifest.json"
            bad_m = json.loads(m_path.read_text(encoding="utf-8"))
            bad_m["assets"][0]["parents"] = [{"id": "terrain.bathymetry-survey", "edition": "2026-12-14.1"}]
            bad_m["assets"][0]["bounds"] = [10.0, 42.0, -70.0, 42.5]
            bad_m_bytes = serialize_manifest(bad_m).encode("utf-8")
            m_path.write_bytes(bad_m_bytes)
            ptr_doc["manifest_sha256"] = sha256_hex(bad_m_bytes)
            ptr_path.write_text(json.dumps(ptr_doc), encoding="utf-8")

            rep_bad = verify_published(published_dir=pub, catalog_root=REPO_ROOT)
            self.assertFalse(rep_bad["ok"])
            self.assertTrue(rep_bad["catalog_root_checked"])
            self.assertFalse(rep_bad["checks"]["manifest_validation"]["ok"])
            mon_bad = run_pipeline_monitor(published_dir=pub, catalog_root=REPO_ROOT)
            self.assertEqual(mon_bad["severity"], "critical")

            # 6. HTTP current_pointer.ok reflects edition mismatch accurately.
            pub2 = Path(tmp) / "pub2"
            pub2.mkdir()
            _seed_local_published(pub2, edition="2026-12-16.1", payload=self.pm1)
            from maps.storage.fs_store import FilesystemObjectStore

            fs_store = FilesystemObjectStore(pub2, zone=BucketZone.PUBLISHED)
            deliv_store = ScopedObjectStore(fs_store, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED)
            d_cfg = DeliveryConfig(env="development", host="127.0.0.1", port=8080, allowed_origins=(ALLOWED_ORIGIN,))
            srv = create_server(MapsDeliveryApp(deliv_store, d_cfg), host="127.0.0.1", port=0)
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                rep_mm = verify_published(base_url=srv.base_url, edition="2026-12-15.1")
                self.assertFalse(rep_mm["ok"])
                self.assertFalse(rep_mm["checks"]["current_pointer"]["ok"])
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=5.0)

    def test_bl3_pmtiles_v3_hardening_compression_gzip_bombs_bounds_and_s3_prefetch(self) -> None:
        # 1. Unsupported internal_compression (UNKNOWN, BROTLI, ZSTD) rejected immediately.
        for bad_comp in (Compression.UNKNOWN, Compression.BROTLI, Compression.ZSTD):
            with self.subTest(internal_compression=bad_comp.name):
                hdr = struct.pack(
                    HEADER_FORMAT,
                    PMTILES_MAGIC,
                    3,
                    127,
                    64,
                    191,
                    32,
                    0,
                    0,
                    223,
                    16,
                    1,
                    1,
                    1,
                    1,
                    int(bad_comp),
                    int(Compression.NONE),
                    int(TileType.MVT),
                    0,
                    12,
                    -702500000,
                    420000000,
                    -701000000,
                    421000000,
                    12,
                    -701840000,
                    420500000,
                )
                with self.assertRaises(PipelineRejectionError) as ctx:
                    verify_pmtiles_v3_bytes(hdr + b"\xDE\xAD\xBE\xEF" * 28)
                self.assertEqual(ctx.exception.code, "invalid_pmtiles")

        # 2. Corrupt gzip stream raises PipelineRejectionError (NEVER uncaught zlib.error).
        corrupt_gz = b"\x1f\x8b\x08\x00INVALID_GZIP"
        gz_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(corrupt_gz),
            127 + len(corrupt_gz),
            0,
            0,
            0,
            127 + len(corrupt_gz),
            0,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_gz:
            verify_pmtiles_v3_bytes(gz_hdr + corrupt_gz)
        self.assertEqual(ctx_gz.exception.code, "invalid_pmtiles")

        # 3. 15 MiB gzip metadata bomb rejected before full decompression.
        meta_bomb_gz = gzip.compress(b'{"a":"' + (b"0" * (15 * 1024 * 1024)) + b'"}', mtime=0)
        valid_root = encode_directory([DirectoryEntry(0, 0, 4, 1)], compression=Compression.GZIP)
        meta_off = 127 + len(valid_root)
        tile_off = meta_off + len(meta_bomb_gz)
        bomb_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(valid_root),
            meta_off,
            len(meta_bomb_gz),
            0,
            0,
            tile_off,
            4,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_mbomb:
            verify_pmtiles_v3_bytes(bomb_hdr + valid_root + meta_bomb_gz + b"TILE")
        self.assertEqual(ctx_mbomb.exception.code, "invalid_pmtiles")

        # 4. 10 MiB gzip root directory bomb rejected before full decompression.
        root_bomb_gz = gzip.compress(b"\x00" * (10 * 1024 * 1024), mtime=0)
        rb_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(root_bomb_gz),
            127 + len(root_bomb_gz),
            0,
            0,
            0,
            127 + len(root_bomb_gz),
            4,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_rbomb:
            verify_pmtiles_v3_bytes(rb_hdr + root_bomb_gz + b"TILE")
        self.assertEqual(ctx_rbomb.exception.code, "invalid_pmtiles")

        # 5. 25 MiB leaf directory bomb rejected with ZERO slice reads beyond initial 16 KiB probe!
        leaf_bomb_len = 25 * 1024 * 1024
        root_leaf_ptr = encode_directory([DirectoryEntry(0, 0, leaf_bomb_len, 0)], compression=Compression.NONE)
        leaf_off = 16384
        total_virtual = leaf_off + leaf_bomb_len + 16
        lb_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(root_leaf_ptr),
            127 + len(root_leaf_ptr),
            0,
            leaf_off,
            leaf_bomb_len,
            leaf_off + leaf_bomb_len,
            16,
            1,
            1,
            1,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        probe_prefix = (lb_hdr + root_leaf_ptr).ljust(16384, b"\x00")
        slice_calls: list[tuple[int, int]] = []

        def _virtual_bomb_read(off: int, ln: int) -> bytes:
            slice_calls.append((off, ln))
            if off == 0 and ln <= len(probe_prefix):
                return probe_prefix[:ln]
            raise AssertionError(f"Should never read leaf bomb slice ({off}, {ln})")

        with self.assertRaises(PipelineRejectionError) as ctx_lbomb:
            verify_pmtiles_v3_stream(
                total_virtual, _virtual_bomb_read, label="leaf-bomb.pmtiles", prefetch_leaf_section=True
            )
        self.assertEqual(ctx_lbomb.exception.code, "invalid_pmtiles")
        self.assertEqual(len(slice_calls), 1)
        self.assertLessEqual(slice_calls[0][1], 16384)

        # 6. Out-of-section tile pointer (tile_data_length=0) and out-of-section leaf pointer (leaf_dirs_length=0) rejected.
        tile_only_root = encode_directory([DirectoryEntry(0, 0, 8, 1)], compression=Compression.NONE)
        bad_tile_sec_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(tile_only_root),
            0,
            0,
            0,
            0,
            0,
            0,
            1,
            1,
            1,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_tsec:
            verify_pmtiles_v3_bytes(bad_tile_sec_hdr + tile_only_root + b"\x00" * 64)
        self.assertEqual(ctx_tsec.exception.code, "invalid_pmtiles")

        # Nested leaf pointer with OOB offset & self-cycle rejected.
        bad_nested_leaf = encode_directory([DirectoryEntry(1, 999999999, 999999999, 0)], compression=Compression.NONE)
        root_to_leaf = encode_directory([DirectoryEntry(0, 0, len(bad_nested_leaf), 0)], compression=Compression.NONE)
        nl_off = 127 + len(root_to_leaf)
        nl_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(root_to_leaf),
            0,
            0,
            nl_off,
            len(bad_nested_leaf),
            nl_off + len(bad_nested_leaf),
            16,
            1,
            1,
            1,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_nested:
            verify_pmtiles_v3_bytes(nl_hdr + root_to_leaf + bad_nested_leaf + b"\x00" * 16)
        self.assertEqual(ctx_nested.exception.code, "invalid_pmtiles")

        # Leaf self-cycle rejected.
        cyc_leaf = encode_directory([DirectoryEntry(0, 0, 5, 0)], compression=Compression.NONE)
        # Re-encode with exact self length.
        cyc_leaf = encode_directory([DirectoryEntry(0, 0, len(cyc_leaf), 0)], compression=Compression.NONE)
        root_cyc = encode_directory([DirectoryEntry(0, 0, len(cyc_leaf), 0)], compression=Compression.NONE)
        cyc_off = 127 + len(root_cyc)
        cyc_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(root_cyc),
            0,
            0,
            cyc_off,
            len(cyc_leaf),
            cyc_off + len(cyc_leaf),
            16,
            1,
            1,
            1,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_cyc:
            verify_pmtiles_v3_bytes(cyc_hdr + root_cyc + cyc_leaf + b"\x00" * 16)
        self.assertEqual(ctx_cyc.exception.code, "invalid_pmtiles")

        # 7. S3 multi-leaf prefetch fetches entire leaf section in ONE bounded Range GET (never per-leaf).
        leaf_a = encode_directory([DirectoryEntry(1, 0, 8, 1)], compression=Compression.NONE)
        leaf_b = encode_directory([DirectoryEntry(2, 8, 8, 1)], compression=Compression.NONE)
        leaf_c = encode_directory([DirectoryEntry(3, 16, 8, 1)], compression=Compression.NONE)
        leaf_blob = leaf_a + leaf_b + leaf_c
        root_3leaves = encode_directory(
            [
                DirectoryEntry(1, 0, len(leaf_a), 0),
                DirectoryEntry(2, len(leaf_a), len(leaf_b), 0),
                DirectoryEntry(3, len(leaf_a) + len(leaf_b), len(leaf_c), 0),
            ],
            compression=Compression.NONE,
        )
        # Place leaf section beyond the 16 KiB root probe so S3 prefetch triggers.
        leaf_sec_off = 20000
        tile_sec_off = leaf_sec_off + len(leaf_blob)
        multi_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            127,
            len(root_3leaves),
            0,
            0,
            leaf_sec_off,
            len(leaf_blob),
            tile_sec_off,
            24,
            3,
            3,
            3,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        full_multi = (multi_hdr + root_3leaves).ljust(leaf_sec_off, b"\x00") + leaf_blob + (b"T" * 24)
        prefetch_calls: list[tuple[int, int]] = []

        def _counting_multi_read(off: int, ln: int) -> bytes:
            prefetch_calls.append((off, ln))
            return full_multi[off : off + ln]

        verified_hdr = verify_pmtiles_v3_stream(
            len(full_multi), _counting_multi_read, label="multi-leaf.pmtiles", prefetch_leaf_section=True
        )
        self.assertEqual(verified_hdr.spec_version, 3)
        # Exactly 2 reads: 16 KiB header/root probe + 1 single contiguous leaf section fetch!
        self.assertEqual(len(prefetch_calls), 2)
        self.assertEqual(prefetch_calls[1], (leaf_sec_off, len(leaf_blob)))

    def test_bl4_pierkeeper_runtime_url_bypasses_nfkc_templates_homoglyphs_and_nested_fields(self) -> None:
        tok_prefix = "pier"
        tok_suffix = "keeper"
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl4_") as tmp:
            root = Path(tmp)
            cand, pub = root / "cand", root / "pub"
            cand.mkdir()
            pub.mkdir()

            bypass_direct_urls = [
                # NFKC fullwidth '%' + hex and percent-encoded fullwidth '%'
                f"https://tiles.example.com/\uff0570ier{tok_suffix}/{{z}}/{{x}}/{{y}}.png",
                f"https://tiles.example.com/%EF%BC%8570ier{tok_suffix}/{{z}}/{{x}}/{{y}}.png",
                # Direct XYZ template token splitting
                f"https://{tok_prefix}{{s}}{tok_suffix}.example.com/{{z}}/{{x}}/{{y}}.png",
                f"https://pie{{s}}{tok_suffix}.example.com/{{z}}/{{x}}/{{y}}.png",
                f"https://tiles.example.com/{tok_prefix}{{r}}{tok_suffix}/{{z}}/{{x}}/{{y}}.png",
                f"https://tiles.example.com/{tok_prefix}{{ratio}}{tok_suffix}/{{z}}/{{x}}/{{y}}.png",
                # Cyrillic 'р' (U+0440) and Greek 'ρ' (U+03c1) homoglyphs
                f"https://tiles.example.com/\u0440ier{tok_suffix}/{{z}}/{{x}}/{{y}}.png",
                f"https://tiles.example.com/\u03c1ier{tok_suffix}/{{z}}/{{x}}/{{y}}.png",
            ]
            for idx, bad_url in enumerate(bypass_direct_urls, 1):
                with self.subTest(bypass_idx=idx):
                    direct_asset = _make_direct_imagery_asset("2026-12-16.1")
                    direct_asset["url"] = bad_url
                    m = _make_manifest(
                        edition=f"2026-12-16.{idx}",
                        payload=self.pm1,
                        extra_assets=[direct_asset],
                    )
                    staged = stage_candidate(cand, manifest=m, artifacts={"nautical.chart": self.pm1})
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        publish_edition(cand, pub, manifest_path=cand / staged["manifest_key"], catalog_root=REPO_ROOT)
                    self.assertEqual(ctx.exception.code, "pierkeeper_runtime_url")

            # Nested schema-valid fields: rights.terms_url & source_editions[*].url (raw & encoded).
            encoded_tok = "".join(f"%{ord(c):02x}" for c in _FORBIDDEN_HOST_TOKEN)
            nested_cases = [
                ("terms_url_raw", lambda m: m["assets"][0]["rights"].__setitem__("terms_url", f"https://{_FORBIDDEN_HOST_TOKEN}.town.gov/terms")),
                ("terms_url_enc", lambda m: m["assets"][0]["rights"].__setitem__("terms_url", f"https://{encoded_tok}.town.gov/terms")),
                ("source_ed_raw", lambda m: m["assets"][0].__setitem__("source_editions", [{"id": "src-1", "edition": "2023", "url": f"https://{_FORBIDDEN_HOST_TOKEN}.town.gov/api/v1/tiles"}])),
                ("source_ed_enc", lambda m: m["assets"][0].__setitem__("source_editions", [{"id": "src-1", "edition": "2023", "url": f"https://{encoded_tok}.town.gov/api/v1/tiles"}])),
            ]
            for idx, (label, mutator) in enumerate(nested_cases, 20):
                with self.subTest(nested=label):
                    m = _make_manifest(edition=f"2026-12-16.{idx}", payload=self.pm1)
                    mutator(m)
                    staged = stage_candidate(cand, manifest=m, artifacts={"nautical.chart": self.pm1})
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        publish_edition(cand, pub, manifest_path=cand / staged["manifest_key"], catalog_root=REPO_ROOT)
                    self.assertEqual(ctx.exception.code, "pierkeeper_runtime_url")

            # Legitimate non-forbidden URLs produce zero false positives.
            for good_url in (
                "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/MapServer/tile/{z}/{y}/{x}",
                "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
                "https://maps.provincetown-ma.gov/macmillan-pier/{z}/{x}/{y}.png",
                "https://maps.provincetown-ma.gov/timekeeper/{z}/{x}/{y}.png",
            ):
                direct_ok = _make_direct_imagery_asset("2026-12-16.99")
                direct_ok["url"] = good_url
                m_ok = _make_manifest(edition="2026-12-16.99", payload=self.pm1, extra_assets=[direct_ok])
                check_pierkeeper_runtime_urls(m_ok)

    def test_bl5_intermediate_symlinks_and_restricted_guard_containment(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl5_") as tmp:
            root = Path(tmp)
            cand, pub, restr, outside = root / "cand", root / "pub", root / "restricted", root / "outside"
            for d in (cand, pub, restr, outside):
                d.mkdir()
            (restr / "nautical.chart" / "2026-12-16.1").mkdir(parents=True)
            (restr / "nautical.chart" / "2026-12-16.1" / "chart.pmtiles").write_bytes(self.pm1)

            # 1. Intermediate symlink source_dir/editions -> restricted_dir blocked in stage_candidate.
            src_dir = root / "source"
            src_dir.mkdir()
            (src_dir / "editions").symlink_to(restr)
            m = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
            with self.assertRaises(PipelineRejectionError) as ctx_src:
                stage_candidate(cand, manifest=m, source_dir=src_dir)
            self.assertEqual(ctx_src.exception.code, "symlink_rejected")

            # 2. Intermediate symlink cand_dir/manifests/2026-12-16.1 -> outside blocked in publish_edition.
            (outside / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
            (cand / "manifests").mkdir(parents=True, exist_ok=True)
            (cand / "manifests" / "2026-12-16.1").symlink_to(outside)
            (cand / "editions" / "nautical.chart" / "2026-12-16.1").mkdir(parents=True, exist_ok=True)
            (cand / "editions" / "nautical.chart" / "2026-12-16.1" / "chart.pmtiles").write_bytes(self.pm1)
            with self.assertRaises(PipelineRejectionError) as ctx_pub:
                publish_edition(
                    cand,
                    pub,
                    manifest_path=cand / "manifests" / "2026-12-16.1" / "manifest.json",
                    catalog_root=REPO_ROOT,
                    restricted_dir=restr,
                )
            self.assertEqual(ctx_pub.exception.code, "symlink_rejected")

            # 3. cand_root or pub_root inside restricted_dir is rejected.
            nested_cand = restr / "sub_cand"
            nested_cand.mkdir()
            with self.assertRaises(PipelineRejectionError) as ctx_rcand:
                publish_edition(nested_cand, pub, manifest=m, catalog_root=REPO_ROOT, restricted_dir=restr)
            self.assertEqual(ctx_rcand.exception.code, "restricted_path_denied")

            nested_pub = restr / "sub_pub"
            nested_pub.mkdir()
            with self.assertRaises(PipelineRejectionError) as ctx_rpub:
                publish_edition(cand, nested_pub, manifest=m, catalog_root=REPO_ROOT, restricted_dir=restr)
            self.assertEqual(ctx_rpub.exception.code, "restricted_path_denied")

    def test_bl6_cli_s3_fail_fast_verify_monitor_report_and_numeric_flags(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl6_") as tmp:
            root = Path(tmp)
            pub = root / "pub"
            pub.mkdir()
            _seed_local_published(pub, edition="2026-12-16.1", payload=self.pm1)

            from maps.storage.fs_store import FilesystemObjectStore

            fs_store = FilesystemObjectStore(pub, zone=BucketZone.PUBLISHED)
            deliv_store = ScopedObjectStore(fs_store, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED)
            d_cfg = DeliveryConfig(env="development", host="127.0.0.1", port=8080, allowed_origins=(ALLOWED_ORIGIN,))
            srv = create_server(MapsDeliveryApp(deliv_store, d_cfg), host="127.0.0.1", port=0)
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                # 1. MAPS_STORAGE_BACKEND=s3 + MAPS_RESTRICTED_BUCKET="" fails fast across verify, monitor, report.
                s3_bad_env = {
                    "MAPS_STORAGE_BACKEND": "s3",
                    "MAPS_PUBLIC_BASE_URL": srv.base_url,
                    "MAPS_RESTRICTED_BUCKET": "",
                }
                for cmd_args in (
                    ("verify",),
                    ("monitor",),
                    ("report",),
                    ("report", "--backend", "s3"),
                ):
                    with self.subTest(cmd=cmd_args):
                        proc = self._run_cli(*cmd_args, env_extra=s3_bad_env, clear_maps_env=True)
                        self.assertEqual(proc.returncode, 1, f"Expected rc=1 for {cmd_args}: {proc.stdout}")
                        err = json.loads(proc.stderr.strip().splitlines()[-1])
                        self.assertEqual(err["code"], "invalid_monitor_topology")

                # 2. Pure HTTP-only verify --base-url (clean env, no S3/restricted vars) succeeds.
                proc_http = self._run_cli("verify", "--base-url", srv.base_url, clear_maps_env=True)
                self.assertEqual(proc_http.returncode, 0, proc_http.stderr)
                self.assertTrue(json.loads(proc_http.stdout)["ok"])
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=5.0)

            # 3. Non-finite / negative CLI flags rejected with rc=1.
            for bad_args in (
                ("verify", "--published-dir", str(pub), "--timeout", "nan"),
                ("verify", "--published-dir", str(pub), "--timeout", "-5"),
                ("verify", "--published-dir", str(pub), "--timeout", "inf"),
                ("verify", "--published-dir", str(pub), "--build-duration-s", "nan"),
                ("verify", "--published-dir", str(pub), "--build-duration-s", "-1"),
            ):
                with self.subTest(bad_args=bad_args):
                    proc = self._run_cli(*bad_args, clear_maps_env=True)
                    self.assertEqual(proc.returncode, 1)
                    err = json.loads(proc.stderr.strip().splitlines()[-1])
                    self.assertIn(err["code"], ("invalid_timeout", "invalid_duration"))

            # 4. S3 CLI report wires S3 ScopedObjectStore end-to-end against LocalS3V4Server.
            s3, cfg = self._start_s3_pair(root)
            try:
                cand_store, pub_store = build_builder_s3_stores(cfg)
                m = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
                stage_candidate_s3(cand_store, build_id="bl6-rep-1", manifest=m, artifacts={"nautical.chart": self.pm1})
                publish_candidate_s3(cand_store, pub_store, build_id="bl6-rep-1", edition="2026-12-16.1", catalog_root=REPO_ROOT)

                ro_ak, ro_sk = "bl6_ro_ak", "bl6_ro_sk_secret"
                s3.add_principal(ro_ak, ro_sk, {"map-published": ("HeadObject", "GetObject", "ListBucket")})
                proc_s3_rep = self._run_cli(
                    "report",
                    "--backend",
                    "s3",
                    env_extra={
                        "MAPS_STORAGE_BACKEND": "s3",
                        "MAPS_S3_ADDRESSING_STYLE": "path",
                        "MAPS_PUBLISHED_ENDPOINT": s3.url,
                        "MAPS_PUBLISHED_BUCKET": "map-published",
                        "MAPS_PUBLISHED_REGION": "auto",
                        "MAPS_PUBLISHED_ACCESS_KEY_ID": ro_ak,
                        "MAPS_PUBLISHED_SECRET_ACCESS_KEY": ro_sk,
                    },
                    clear_maps_env=True,
                )
                self.assertEqual(proc_s3_rep.returncode, 0, proc_s3_rep.stderr)
                rep_doc = json.loads(proc_s3_rep.stdout)
                self.assertTrue(rep_doc["ok"])
                self.assertEqual(rep_doc["edition"], "2026-12-16.1")
                self.assertGreater(rep_doc["storage_bytes_by_zone"]["map-published"], 0)
            finally:
                s3.stop()

    def test_bl7_retention_fail_closed_on_structurally_corrupt_manifests_local_and_s3(self) -> None:
        corrupt_payloads = (
            ("json_list", b"[]"),
            ("json_null", b"null"),
            ("assets_string", b'{"edition": "2026-12-16.1", "assets": "corrupt"}'),
            ("assets_non_obj", b'{"edition": "2026-12-16.1", "assets": ["bad"]}'),
            (
                "unresolvable_asset",
                b'{"edition": "2026-12-16.1", "assets": [{"id": "basemap.shared", "edition": "2026-01-01.1", "delivery_mode": "hosted", "url": "not-a-valid-path"}]}',
            ),
            ("missing_assets_in_v1", b'{"edition": "2026-12-16.1"}'),
        )
        # Local fail-closed checks
        for name, bad_bytes in corrupt_payloads:
            with self.subTest(backend="local", case=name):
                with tempfile.TemporaryDirectory(prefix="test_pipe_bl7_loc_") as tmp:
                    pub = Path(tmp) / "pub"
                    pub.mkdir()
                    _seed_local_published(
                        pub,
                        edition="2026-01-01.1",
                        asset_id="basemap.shared",
                        filename="shared.pmtiles",
                        payload=self.pm1,
                        set_current=False,
                    )
                    _seed_local_published(pub, edition="2026-12-15.1", payload=self.pm2, set_current=False)
                    _seed_local_published(
                        pub,
                        edition="2026-12-16.1",
                        payload=self.pm3,
                        set_current=True,
                        previous_edition="2026-12-15.1",
                    )
                    (pub / "manifests" / "2026-12-16.1" / "manifest.json").write_bytes(bad_bytes)

                    with self.assertRaises(PipelineRejectionError) as ctx:
                        apply_retention(pub, retain=2, dry_run=False)
                    self.assertEqual(ctx.exception.code, "unreadable_retained_manifest")
                    # Shared asset from 2026-01-01.1 MUST NOT be deleted!
                    self.assertTrue((pub / "editions" / "basemap.shared" / "2026-01-01.1" / "shared.pmtiles").is_file())

        # S3 fail-closed checks
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl7_s3_") as tmp:
            root = Path(tmp)
            s3, cfg = self._start_s3_pair(root)
            try:
                cand_store, pub_store = build_builder_s3_stores(cfg, allow_retention_delete=True)
                for ed, aid, fn, data in (
                    ("2026-01-01.1", "basemap.shared", "shared.pmtiles", self.pm1),
                    ("2026-12-15.1", "nautical.chart", "chart.pmtiles", self.pm2),
                    ("2026-12-16.1", "nautical.chart", "chart.pmtiles", self.pm3),
                ):
                    m = _make_manifest(edition=ed, asset_id=aid, filename=fn, payload=data)
                    bid = f"bl7-{ed.replace('.', '-')}"
                    stage_candidate_s3(cand_store, build_id=bid, manifest=m, artifacts={aid: data})
                    publish_candidate_s3(cand_store, pub_store, build_id=bid, edition=ed, catalog_root=REPO_ROOT)

                raw_pub_client = pub_store._backend  # noqa: SLF001
                for name, bad_bytes in corrupt_payloads:
                    with self.subTest(backend="s3", case=name):
                        raw_pub_client.put_object(
                            "manifests/2026-12-16.1/manifest.json",
                            bad_bytes,
                            content_type="application/json",
                        )
                        with self.assertRaises(PipelineRejectionError) as ctx_s3:
                            apply_retention_s3(pub_store, retain=2, dry_run=False)
                        self.assertEqual(ctx_s3.exception.code, "unreadable_retained_manifest")
                        # Shared asset MUST still exist in map-published!
                        head = pub_store.head_object("editions/basemap.shared/2026-01-01.1/shared.pmtiles")
                        self.assertEqual(head.size, len(self.pm1))
            finally:
                s3.stop()

    def test_bl8_pre_serialization_redaction_valid_json_bearer_sensitive_keys_and_non_echo(self) -> None:
        bearer_val = "topsecret_jwt_payload_abc123"
        bare_bearer = "bare_bearer_secret_token_888"
        api_tok = "my_raw_api_token_secret_456"
        sec_key = "my_raw_secret_val_789"

        # 1. Webhook body is valid JSON AND scrubs authorization, api_token, secret_key, and bare Bearer.
        with _CaptureWebhookServer(status_code=200) as hook:
            res = dispatch_alert_webhook(
                hook.url,
                {
                    "event": "alert",
                    "authorization": f"Bearer {bearer_val}",
                    "api_token": api_tok,
                    "secret_key": sec_key,
                    "note": f"Failed upstream call with Bearer {bare_bearer} in header",
                    "storage_key": "editions/nautical.chart/2026-12-16.1/chart.pmtiles",
                    "manifest_key": "manifests/2026-12-16.1/manifest.json",
                },
                allow_insecure_loopback=True,
            )
            self.assertTrue(res["dispatched"])
            raw_body = hook.received[0][1].decode("utf-8")
            parsed = json.loads(raw_body)
            self.assertEqual(parsed["authorization"], "[REDACTED]")
            self.assertEqual(parsed["api_token"], "[REDACTED]")
            self.assertEqual(parsed["secret_key"], "[REDACTED]")
            self.assertEqual(parsed["storage_key"], "editions/nautical.chart/2026-12-16.1/chart.pmtiles")
            self.assertEqual(parsed["manifest_key"], "manifests/2026-12-16.1/manifest.json")
            for leaked in (bearer_val, bare_bearer, api_tok, sec_key):
                self.assertNotIn(leaked, raw_body)
            self.assertIn("Bearer [REDACTED]", parsed["note"])

        # 2. log_event emits valid JSON AND scrubs sensitive keys + bare Bearer.
        buf = io.StringIO()
        log_event(
            "ERROR",
            "monitor_probe",
            f"Upstream failed with Bearer {bare_bearer}",
            stream=buf,
            authorization=f"Bearer {bearer_val}",
            api_token=api_tok,
            secret_key=sec_key,
        )
        raw_line = buf.getvalue().strip()
        log_parsed = json.loads(raw_line)
        self.assertEqual(log_parsed["authorization"], "[REDACTED]")
        self.assertEqual(log_parsed["api_token"], "[REDACTED]")
        self.assertEqual(log_parsed["secret_key"], "[REDACTED]")
        for leaked in (bearer_val, bare_bearer, api_tok, sec_key):
            self.assertNotIn(leaked, raw_line)

        # 3. redact_pipeline_text scrubs standalone Basic & Bearer tokens cleanly.
        self.assertEqual(
            redact_pipeline_text("Using Basic dXNlcjpwYXNzMTIz for auth"),
            "Using Basic [REDACTED] for auth",
        )
        hdr_key = "x-" + "api-key"
        self.assertEqual(
            redact_obj({"written_keys": ["a"], "manifest_sha256": "abc", hdr_key: "val123456"}),
            {"written_keys": ["a"], "manifest_sha256": "abc", hdr_key: "[REDACTED]"},
        )

        # 4. Compound underscore-joined token in manifest['edition'] is NOT echoed in invalid_edition error.
        compound_tok = "AK" + "IA" + "0123456789ABCDEF_" + "ghp_" + "abcdefghijklmnopqrstuv"
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl8_") as tmp:
            root = Path(tmp)
            cand, pub = root / "cand", root / "pub"
            cand.mkdir()
            pub.mkdir()
            bad_m = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
            bad_m["edition"] = compound_tok
            with self.assertRaises(PipelineRejectionError) as ctx_ed:
                publish_edition(cand, pub, manifest=bad_m, catalog_root=REPO_ROOT)
            self.assertEqual(ctx_ed.exception.code, "invalid_edition")
            self.assertNotIn(compound_tok, ctx_ed.exception.reason)
            self.assertNotIn("0123456789ABCDEF", ctx_ed.exception.reason)

    def test_bl9_rollback_fail_closed_catalog_root_etag_and_verification_sha(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl9_") as tmp:
            root = Path(tmp)
            pub = root / "pub"
            pub.mkdir()
            _seed_local_published(pub, edition="2026-12-15.1", payload=self.pm1, set_current=False)
            _seed_local_published(
                pub,
                edition="2026-12-16.1",
                payload=self.pm2,
                set_current=True,
                previous_edition="2026-12-15.1",
            )

            # 1. Condition #2: missing catalog_root when require_schema_validation=True fails closed.
            with mock.patch("maps.pipeline.rollback.find_catalog_root", return_value=None):
                with self.assertRaises(PipelineRejectionError) as ctx_cat:
                    rollback_edition(
                        pub,
                        "2026-12-15.1",
                        expected_current="2026-12-16.1",
                        catalog_root=None,
                        require_schema_validation=True,
                    )
                self.assertEqual(ctx_cat.exception.code, "rollback_missing_catalog_root")

            # 2. Condition #1+#2 cross-check: mismatched verification manifest_sha256 fails closed.
            ver_path = pub / "manifests" / "2026-12-15.1" / "verification.json"
            ver_doc = json.loads(ver_path.read_text(encoding="utf-8"))
            ver_doc["manifest_sha256"] = "f" * 64
            ver_path.write_text(json.dumps(ver_doc), encoding="utf-8")
            with self.assertRaises(PipelineRejectionError) as ctx_sha:
                rollback_edition(
                    pub,
                    "2026-12-15.1",
                    expected_current="2026-12-16.1",
                    catalog_root=REPO_ROOT,
                )
            self.assertEqual(ctx_sha.exception.code, "rollback_verification_sha_mismatch")

            # 3. Condition #3: S3 rollback requires non-empty strong ETag (rejects None, empty, weak W/...).
            s3, cfg = self._start_s3_pair(root)
            try:
                cand_store, pub_store = build_builder_s3_stores(cfg)
                for ed, data in (("2026-12-15.1", self.pm1), ("2026-12-16.1", self.pm2)):
                    m = _make_manifest(edition=ed, payload=data)
                    bid = f"bl9-{ed.replace('.', '-')}"
                    stage_candidate_s3(cand_store, build_id=bid, manifest=m, artifacts={"nautical.chart": data})
                    publish_candidate_s3(cand_store, pub_store, build_id=bid, edition=ed, catalog_root=REPO_ROOT)

                for bad_etag in ("", "   ", 'W/"weak-etag"'):
                    with self.subTest(expected_etag=bad_etag):
                        with self.assertRaises(PipelineRejectionError) as ctx_et:
                            rollback_published_s3(
                                pub_store,
                                "2026-12-15.1",
                                expected_current="2026-12-16.1",
                                expected_etag=bad_etag,
                                catalog_root=REPO_ROOT,
                            )
                        self.assertEqual(ctx_et.exception.code, "missing_current_etag")

                # Simulate missing ETag from S3 GET on manifests/current.json.
                cur_doc, _ = (
                    json.loads(pub_store.get_object("manifests/current.json").body.decode("utf-8")),
                    None,
                )
                with mock.patch("maps.pipeline.rollback.read_current_pointer_s3", return_value=(cur_doc, None)):
                    with self.assertRaises(PipelineRejectionError) as ctx_noet:
                        rollback_published_s3(
                            pub_store,
                            "2026-12-15.1",
                            expected_current="2026-12-16.1",
                            catalog_root=REPO_ROOT,
                        )
                    self.assertEqual(ctx_noet.exception.code, "missing_current_etag")
            finally:
                s3.stop()

    def test_bl10_eager_webhook_validation_and_port_zero_rejection(self) -> None:
        # 1. Port 0 and empty port rejected cleanly.
        for bad_port_url in (
            "https://hooks.provincetown-ma.gov:0/alerts",
            "https://hooks.provincetown-ma.gov:/alerts",
            "http://127.0.0.1:0/alerts",
        ):
            with self.subTest(url=bad_port_url):
                with self.assertRaises(PipelineConfigError) as ctx:
                    validate_alert_webhook_url(bad_port_url, allow_insecure_loopback=True)
                self.assertEqual(ctx.exception.code, "invalid_webhook_url")

        # 2. dispatch_alert_webhook rejects SSRF URL BEFORE drill suppression early return.
        ssrf_url = "http://169.254.169.254/latest/meta-data/"
        with self.assertRaises(PipelineConfigError) as ctx_d:
            dispatch_alert_webhook(ssrf_url, {"msg": "drill"}, drill=True)
        self.assertEqual(ctx_d.exception.code, "invalid_webhook_url")

        # 3. run_pipeline_monitor & CLI monitor reject SSRF webhook URL eagerly even when healthy (0 alerts).
        with tempfile.TemporaryDirectory(prefix="test_pipe_bl10_") as tmp:
            pub = Path(tmp) / "pub"
            pub.mkdir()
            _seed_local_published(pub, edition="2026-12-16.1", payload=self.pm1)

            with self.assertRaises(PipelineConfigError) as ctx_m:
                run_pipeline_monitor(published_dir=pub, webhook_url=ssrf_url)
            self.assertEqual(ctx_m.exception.code, "invalid_webhook_url")

            proc = self._run_cli(
                "monitor",
                "--published-dir",
                str(pub),
                "--webhook-url",
                ssrf_url,
                clear_maps_env=True,
            )
            self.assertEqual(proc.returncode, 1)
            err = json.loads(proc.stderr.strip().splitlines()[-1])
            self.assertEqual(err["code"], "invalid_webhook_url")

    def test_local_pointer_flock_concurrent_writer_race_and_dotfile_safety(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_flock_") as tmp:
            root = Path(tmp)
            cand, pub = root / "cand", root / "pub"
            cand.mkdir()
            pub.mkdir()
            _seed_local_published(pub, edition="2026-12-16.1", payload=self.pm1)

            m2 = _make_manifest(edition="2026-12-16.2", payload=self.pm2)
            m3 = _make_manifest(edition="2026-12-16.3", payload=self.pm3)
            st2 = stage_candidate(cand, manifest=m2, artifacts={"nautical.chart": self.pm2}, build_id="race-2")
            st3 = stage_candidate(cand, manifest=m3, artifacts={"nautical.chart": self.pm3}, build_id="race-3")

            # Synchronize both writers right before entering local_pointer_lock so they race head-on.
            barrier = threading.Barrier(2, timeout=10.0)
            from maps.pipeline import publish as publish_mod

            orig_lock = publish_mod.local_pointer_lock

            def _synchronized_lock(pub_root: Path):
                barrier.wait()
                return orig_lock(pub_root)

            outcomes: dict[str, str] = {}

            def _run_writer(ed: str, manifest_key: str, bid: str) -> None:
                try:
                    res = publish_edition(
                        cand,
                        pub,
                        manifest_path=cand / manifest_key,
                        catalog_root=REPO_ROOT,
                        build_id=bid,
                    )
                    outcomes[ed] = f"ok:{res['edition']}"
                except PipelineRejectionError as exc:
                    outcomes[ed] = f"rejected:{exc.code}"

            with mock.patch.object(publish_mod, "local_pointer_lock", side_effect=_synchronized_lock):
                t2 = threading.Thread(target=_run_writer, args=("2026-12-16.2", st2["manifest_key"], "race-2"))
                t3 = threading.Thread(target=_run_writer, args=("2026-12-16.3", st3["manifest_key"], "race-3"))
                t2.start()
                t3.start()
                t2.join(timeout=15.0)
                t3.join(timeout=15.0)

            # In EVERY scheduling order, final active edition MUST be 2026-12-16.3 (never overwritten by .2!).
            cur = json.loads((pub / "manifests" / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(cur["edition"], "2026-12-16.3", f"Race outcomes: {outcomes}")
            self.assertEqual(outcomes["2026-12-16.3"], "ok:2026-12-16.3")
            self.assertIn(outcomes["2026-12-16.2"], ("ok:2026-12-16.2", "rejected:stale_edition"))

            # .current.lock exists and is ignored by retention & directory byte accounting.
            lock_file = pub / "manifests" / ".current.lock"
            self.assertTrue(lock_file.exists())
            before_bytes = read_local_directory_bytes(pub)
            lock_file.write_bytes(b"1234567890")
            self.assertEqual(read_local_directory_bytes(pub), before_bytes)
            ret = apply_retention(pub, retain=2, dry_run=False)
            self.assertTrue(ret["ok"])
            self.assertNotIn("manifests/.current.lock", ret["deleted_published_keys"])

    def test_r5_b1_pierkeeper_template_split_percent_encoding_idna_and_invisible_mn(self) -> None:
        tok_p = "pier"
        tok_k = "keeper"
        idna_label = ("\u0440ier" + tok_k).encode("idna").decode("ascii")
        self.assertTrue(idna_label.startswith("xn--"))

        bypass_urls = [
            # All 6 B-R5-1 template-split percent-encoding bypass vectors:
            f"https://tiles.example.com/%{{r}}70ier{tok_k}/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/{tok_p}%{{ratio}}6beeper/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/{tok_p}%6{{s}}eeper/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/%7{{r}}0ier{tok_k}/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/%25{{r}}70ier{tok_k}/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/\uff05{{r}}70ier{tok_k}/{{z}}/{{x}}/{{y}}.png",
            # Nested template-inside-percent-encoding:
            f"https://tiles.example.com/{tok_p}%6%{{r}}7bs%7deeper/{{z}}/{{x}}/{{y}}.png",
            # NB-R5-2: IDNA punycode (host + embedded path/query) + invisible Mn CGJ (U+034F) + Variation Selectors:
            f"https://{idna_label}.example.com/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/proxy/{idna_label}.example.com/tiles/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/?next=https://{idna_label}.example.com/api",
            f"https://tiles.example.com/{tok_p}\u034f{tok_k}/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/{tok_p}\ufe00{tok_k}/{{z}}/{{x}}/{{y}}.png",
            f"https://tiles.example.com/{tok_p}\U000e0100{tok_k}/{{z}}/{{x}}/{{y}}.png",
        ]

        with tempfile.TemporaryDirectory(prefix="test_pipe_r5_b1_") as tmp:
            root = Path(tmp)
            cand, pub = root / "cand", root / "pub"
            cand.mkdir()
            pub.mkdir()

            for idx, bad_url in enumerate(bypass_urls, 1):
                with self.subTest(vector_idx=idx):
                    direct_asset = _make_direct_imagery_asset(f"2026-12-16.{idx}")
                    direct_asset["url"] = bad_url
                    m = _make_manifest(
                        edition=f"2026-12-16.{idx}",
                        payload=self.pm1,
                        extra_assets=[direct_asset],
                    )
                    staged = stage_candidate(cand, manifest=m, artifacts={"nautical.chart": self.pm1})
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        publish_edition(
                            cand,
                            pub,
                            manifest_path=cand / staged["manifest_key"],
                            catalog_root=REPO_ROOT,
                        )
                    self.assertEqual(ctx.exception.code, "pierkeeper_runtime_url")

            # Also verify verify_published(catalog_root=REPO_ROOT) catches a tampered published manifest.
            pub_ver = root / "pub_ver"
            pub_ver.mkdir()
            _seed_local_published(pub_ver, edition="2026-12-16.1", payload=self.pm1)
            for idx, bad_url in enumerate(
                (bypass_urls[0], bypass_urls[2], bypass_urls[7], bypass_urls[8]), 1
            ):
                with self.subTest(verify_idx=idx):
                    m_path = pub_ver / "manifests" / "2026-12-16.1" / "manifest.json"
                    doc = json.loads(m_path.read_text(encoding="utf-8"))
                    direct_asset = _make_direct_imagery_asset("2026-12-16.1")
                    direct_asset["url"] = bad_url
                    doc["assets"] = [doc["assets"][0], direct_asset]
                    new_bytes = serialize_manifest(doc).encode("utf-8")
                    m_path.write_bytes(new_bytes)
                    ptr_path = pub_ver / "manifests" / "current.json"
                    ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
                    ptr["manifest_sha256"] = sha256_hex(new_bytes)
                    ptr_path.write_text(json.dumps(ptr), encoding="utf-8")

                    rep = verify_published(published_dir=pub_ver, catalog_root=REPO_ROOT)
                    self.assertFalse(rep["ok"])
                    self.assertTrue(rep["catalog_root_checked"])
                    self.assertEqual(rep["checks"]["manifest_validation"]["code"], "pierkeeper_runtime_url")

            # Benign controls including valid IDNA domain produce zero false positives.
            benign_idna = "b\u00fccher".encode("idna").decode("ascii")
            for good_url in (
                "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/MapServer/tile/{z}/{y}/{x}",
                "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}{r}.png",
                f"https://{benign_idna}.example.com/tiles/{{z}}/{{x}}/{{y}}.png",
                "https://maps.provincetown-ma.gov/macmillan-pier/{z}/{x}/{y}.png",
                "https://maps.provincetown-ma.gov/timekeeper/{z}/{x}/{y}.png",
            ):
                direct_ok = _make_direct_imagery_asset("2026-12-16.99")
                direct_ok["url"] = good_url
                m_ok = _make_manifest(
                    edition="2026-12-16.99", payload=self.pm1, extra_assets=[direct_ok]
                )
                check_pierkeeper_runtime_urls(m_ok)

    def test_r5_b2_pmtiles_dag_bomb_cumulative_decompressed_and_entry_caps(self) -> None:
        from maps.pipeline import io as pipe_io

        # 1. Exact 979-byte leaf-directory DAG bomb (10 root pointers to same 817B gzipped 200k-entry leaf)
        # MUST be rejected in < 1.0s with ZERO leaf reads!
        n = 200_000
        raw_leaf = encode_varint(n) + b"\x01" * n + b"\x01" * n + b"\x01" * n + b"\x01" + b"\x00" * (n - 1)
        leaf_gz = gzip.compress(raw_leaf, mtime=0)
        root_gz = encode_directory(
            [DirectoryEntry(i * n, 0, len(leaf_gz), 0) for i in range(10)],
            compression=Compression.GZIP,
        )
        lo = HEADER_SIZE + len(root_gz)
        to = lo + len(leaf_gz)
        hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_gz),
            0,
            0,
            lo,
            len(leaf_gz),
            to,
            n,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        prefix = hdr + root_gz + leaf_gz
        t0 = time.monotonic()
        with self.assertRaises(PipelineRejectionError) as ctx_dag:
            verify_pmtiles_v3_stream(to + n, lambda off, ln: prefix[off : off + ln], label="dag-bomb.pmtiles")
        elapsed = time.monotonic() - t0
        self.assertEqual(ctx_dag.exception.code, "invalid_pmtiles")
        self.assertLess(elapsed, 1.0, f"DAG bomb took too long: {elapsed:.3f}s")

        # 2. Cross-branch 2-level DAG (root -> A, B; both A and B -> shared leaf C) rejected.
        leaf_c = encode_directory([DirectoryEntry(10, 0, 8, 1)], compression=Compression.NONE)
        leaf_a = encode_directory([DirectoryEntry(10, 0, len(leaf_c), 0)], compression=Compression.NONE)
        leaf_b = encode_directory([DirectoryEntry(20, 0, len(leaf_c), 0)], compression=Compression.NONE)
        leaf_blob = leaf_c + leaf_a + leaf_b
        root_2lvl = encode_directory(
            [
                DirectoryEntry(10, len(leaf_c), len(leaf_a), 0),
                DirectoryEntry(20, len(leaf_c) + len(leaf_a), len(leaf_b), 0),
            ],
            compression=Compression.NONE,
        )
        lo2 = HEADER_SIZE + len(root_2lvl)
        to2 = lo2 + len(leaf_blob)
        hdr2 = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_2lvl),
            0,
            0,
            lo2,
            len(leaf_blob),
            to2,
            16,
            1,
            1,
            1,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_2lvl:
            verify_pmtiles_v3_bytes(hdr2 + root_2lvl + leaf_blob + b"T" * 16, label="dag-2lvl.pmtiles")
        self.assertEqual(ctx_2lvl.exception.code, "invalid_pmtiles")

        # 3. Cumulative decompressed directory byte cap across distinct valid leaves.
        # Each valid 400-entry leaf is ~1,600 B uncompressed (tiny gzipped); 5 leaves (~8,000 B total)
        # exceed a 5,000 B cumulative decompressed budget while every single leaf is well below 4 MiB.
        distinct_leaves = [
            encode_directory(
                [DirectoryEntry(i * 1000 + j + 1, 0, 4, 1) for j in range(400)],
                compression=Compression.GZIP,
            )
            for i in range(5)
        ]
        all_leaves = b"".join(distinct_leaves)
        root_entries = []
        cursor = 0
        for i, chunk in enumerate(distinct_leaves):
            root_entries.append(DirectoryEntry(i * 1000 + 1, cursor, len(chunk), 0))
            cursor += len(chunk)
        root_5 = encode_directory(root_entries, compression=Compression.GZIP)
        lo3 = HEADER_SIZE + len(root_5)
        to3 = lo3 + len(all_leaves)
        hdr3 = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_5),
            0,
            0,
            lo3,
            len(all_leaves),
            to3,
            16,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        # Valid archive passes under production 16 MiB cap:
        self.assertEqual(
            verify_pmtiles_v3_bytes(hdr3 + root_5 + all_leaves + b"T" * 16, label="multi-leaf-ok.pmtiles").spec_version,
            3,
        )
        # Fails cleanly when cumulative decompressed bytes exceed _MAX_PMTILES_TOTAL_DECOMPRESSED_DIR_BYTES:
        with mock.patch.object(pipe_io, "_MAX_PMTILES_TOTAL_DECOMPRESSED_DIR_BYTES", 5_000):
            with self.assertRaises(PipelineRejectionError) as ctx_decomp:
                verify_pmtiles_v3_bytes(
                    hdr3 + root_5 + all_leaves + b"T" * 16, label="multi-decomp-bomb.pmtiles"
                )
            self.assertEqual(ctx_decomp.exception.code, "invalid_pmtiles")
            self.assertIn("exceeds limit", ctx_decomp.exception.reason)

        # 4. Cumulative decoded directory entry cap enforced BEFORE decode_directory / iteration.
        huge_declared_leaf = encode_varint(pipe_io._MAX_PMTILES_TOTAL_ENTRIES + 5) + b"\x01" * 16
        root_huge = encode_directory([DirectoryEntry(1, 0, len(huge_declared_leaf), 0)], compression=Compression.NONE)
        lo4 = HEADER_SIZE + len(root_huge)
        to4 = lo4 + len(huge_declared_leaf)
        hdr4 = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_huge),
            0,
            0,
            lo4,
            len(huge_declared_leaf),
            to4,
            16,
            1,
            1,
            1,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_entries:
            verify_pmtiles_v3_bytes(hdr4 + root_huge + huge_declared_leaf + b"T" * 16, label="entry-cap.pmtiles")
        self.assertEqual(ctx_entries.exception.code, "invalid_pmtiles")

        # Also test cumulative sum across multiple valid distinct leaves exceeding entry cap.
        l1 = encode_directory([DirectoryEntry(i, 0, 4, 1) for i in range(1, 21)], compression=Compression.NONE)
        l2 = encode_directory([DirectoryEntry(i, 0, 4, 1) for i in range(21, 41)], compression=Compression.NONE)
        l3 = encode_directory([DirectoryEntry(i, 0, 4, 1) for i in range(41, 61)], compression=Compression.NONE)
        l_all = l1 + l2 + l3
        r_sum = encode_directory(
            [
                DirectoryEntry(1, 0, len(l1), 0),
                DirectoryEntry(21, len(l1), len(l2), 0),
                DirectoryEntry(41, len(l1) + len(l2), len(l3), 0),
            ],
            compression=Compression.NONE,
        )
        lo5 = HEADER_SIZE + len(r_sum)
        to5 = lo5 + len(l_all)
        hdr5 = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(r_sum),
            0,
            0,
            lo5,
            len(l_all),
            to5,
            16,
            1,
            1,
            1,
            1,
            int(Compression.NONE),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            12,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with mock.patch.object(pipe_io, "_MAX_PMTILES_TOTAL_ENTRIES", 50):
            with self.assertRaises(PipelineRejectionError) as ctx_sum:
                verify_pmtiles_v3_bytes(hdr5 + r_sum + l_all + b"T" * 16, label="entry-sum-cap.pmtiles")
            self.assertEqual(ctx_sum.exception.code, "invalid_pmtiles")

    def test_r5_b3_restricted_dir_guard_before_mkdir_and_stage_candidate_containment(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_pipe_r5_b3_") as tmp:
            root = Path(tmp)
            cand = root / "cand"
            pub = root / "pub"
            restricted = root / "restricted"
            clean_src = root / "clean_src"
            for d in (cand, pub, restricted, clean_src):
                d.mkdir()
            secret_pm = restricted / "secret.pmtiles"
            secret_pm.write_bytes(self.pm1)
            evil_link = root / "evil_link"
            evil_link.symlink_to(restricted)

            m = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
            restricted_manifest = restricted / "manifest.json"
            restricted_manifest.write_text(json.dumps(m), encoding="utf-8")

            # 1. publish_edition rejects non-existent subdir inside restricted_dir WITHOUT creating it!
            new_sub = restricted / "created_before_check_subdir"
            with self.assertRaises(PipelineRejectionError) as ctx_pub:
                publish_edition(cand, new_sub, manifest=m, catalog_root=REPO_ROOT, restricted_dir=restricted)
            self.assertEqual(ctx_pub.exception.code, "restricted_path_denied")
            self.assertFalse(new_sub.exists(), "publish_edition must NOT create subdir inside restricted_dir")

            # 2. stage_candidate rejects restricted candidate_dir (without creating!), artifacts, symlinked
            # artifacts, files, source_dir, and manifest_path when MAPS_RESTRICTED_DIR is set.
            with mock.patch.dict(os.environ, {"MAPS_RESTRICTED_DIR": str(restricted)}, clear=False):
                new_cand_sub = restricted / "new_cand_subdir"
                with self.assertRaises(PipelineRejectionError) as ctx_sc1:
                    stage_candidate(new_cand_sub, manifest=m, artifacts={"nautical.chart": self.pm1})
                self.assertEqual(ctx_sc1.exception.code, "restricted_path_denied")
                self.assertFalse(new_cand_sub.exists())

                with self.assertRaises(PipelineRejectionError) as ctx_sc2:
                    stage_candidate(cand, manifest=m, artifacts={"nautical.chart": secret_pm})
                self.assertEqual(ctx_sc2.exception.code, "restricted_path_denied")

                with self.assertRaises(PipelineRejectionError) as ctx_sc3:
                    stage_candidate(cand, manifest=m, artifacts={"nautical.chart": evil_link / "secret.pmtiles"})
                self.assertEqual(ctx_sc3.exception.code, "restricted_path_denied")

                with self.assertRaises(PipelineRejectionError) as ctx_sc4:
                    stage_candidate(
                        cand,
                        manifest=m,
                        files={"editions/nautical.chart/2026-12-16.1/chart.pmtiles": secret_pm},
                    )
                self.assertEqual(ctx_sc4.exception.code, "restricted_path_denied")

                with self.assertRaises(PipelineRejectionError) as ctx_sc5:
                    stage_candidate(cand, manifest=m, source_dir=restricted)
                self.assertEqual(ctx_sc5.exception.code, "restricted_path_denied")

                with self.assertRaises(PipelineRejectionError) as ctx_sc6:
                    stage_candidate(cand, manifest=m, source_dir=evil_link)
                self.assertEqual(ctx_sc6.exception.code, "restricted_path_denied")

                with self.assertRaises(PipelineRejectionError) as ctx_sc7:
                    stage_candidate(cand, manifest_path=restricted_manifest, artifacts={"nautical.chart": self.pm1})
                self.assertEqual(ctx_sc7.exception.code, "restricted_path_denied")

                # 3. stage_candidate_s3 also rejects artifacts inside restricted_dir / symlinked restricted_dir.
                s3, cfg = self._start_s3_pair(root)
                try:
                    cand_store, _ = build_builder_s3_stores(cfg)
                    with self.assertRaises(PipelineRejectionError) as ctx_s3r:
                        stage_candidate_s3(
                            cand_store,
                            build_id="r5-b3-s3",
                            manifest=m,
                            artifacts={"nautical.chart": evil_link / "secret.pmtiles"},
                        )
                    self.assertEqual(ctx_s3r.exception.code, "restricted_path_denied")
                    self.assertEqual(cand_store.list_objects("builds/r5-b3-s3/").keys, ())
                finally:
                    s3.stop()

                # 4. chmod 000 MAPS_RESTRICTED_DIR: restricted subdir STILL yields restricted_path_denied
                # (never directory_io_error), while clean non-restricted stage + publish succeed!
                clean_pm = clean_src / "chart.pmtiles"
                clean_pm.write_bytes(self.pm1)
                os.chmod(restricted, 0o000)
                try:
                    with self.assertRaises(PipelineRejectionError) as ctx_000:
                        publish_edition(cand, restricted / "blocked_000", manifest=m, catalog_root=REPO_ROOT)
                    self.assertEqual(ctx_000.exception.code, "restricted_path_denied")

                    staged_ok = stage_candidate(
                        cand,
                        manifest=m,
                        artifacts={"nautical.chart": clean_pm},
                        build_id="clean-000",
                    )
                    pub_ok = publish_edition(
                        cand,
                        pub,
                        manifest_path=cand / staged_ok["manifest_key"],
                        catalog_root=REPO_ROOT,
                        build_id="clean-000",
                    )
                    self.assertTrue(pub_ok["ok"])
                    self.assertEqual(pub_ok["edition"], "2026-12-16.1")

                    # run_failed_build_drill also refuses candidate_dir inside chmod 000 restricted_dir
                    # without attempting mkdir inside restricted_dir.
                    with self.assertRaises(PipelineRejectionError) as ctx_drill_r:
                        run_failed_build_drill(
                            published_dir=pub,
                            candidate_dir=restricted / "drill_cand_000",
                            candidate_manifest=m,
                            artifacts={"nautical.chart": clean_pm},
                            catalog_root=REPO_ROOT,
                        )
                    self.assertEqual(ctx_drill_r.exception.code, "restricted_path_denied")
                finally:
                    os.chmod(restricted, 0o700)

    def test_r5_b4_local_atomic_os_link_same_edition_race_and_lock_preflight(self) -> None:
        from maps.pipeline import publish as publish_mod

        with tempfile.TemporaryDirectory(prefix="test_pipe_r5_b4_") as tmp:
            root = Path(tmp)

            # 1. Deterministic 2-thread barrier race for SAME edition 2026-12-16.1 with differing payloads:
            # atomic os.link MUST preserve winner's manifest.json & asset bytes matching current.json!
            cand_a, cand_b, pub1 = root / "cand_a", root / "cand_b", root / "pub1"
            for d in (cand_a, cand_b, pub1):
                d.mkdir()
            m_a = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
            m_b = _make_manifest(edition="2026-12-16.1", payload=self.pm2)
            st_a = stage_candidate(cand_a, manifest=m_a, artifacts={"nautical.chart": self.pm1}, build_id="race-a")
            st_b = stage_candidate(cand_b, manifest=m_b, artifacts={"nautical.chart": self.pm2}, build_id="race-b")

            barrier1 = threading.Barrier(2, timeout=10.0)
            orig_copy = publish_mod.copy_file_immutable_local

            def _sync_copy(*args: Any, **kwargs: Any):
                barrier1.wait()
                return orig_copy(*args, **kwargs)

            results1: dict[str, dict[str, Any]] = {}

            def _worker1(tag: str, cdir: Path, mkey: str, bid: str) -> None:
                try:
                    res = publish_edition(
                        cdir, pub1, manifest_path=cdir / mkey, catalog_root=REPO_ROOT, build_id=bid
                    )
                    results1[tag] = {"ok": True, "manifest_sha256": res["manifest_sha256"]}
                except PipelineRejectionError as exc:
                    results1[tag] = {"ok": False, "code": exc.code}

            with mock.patch.object(publish_mod, "copy_file_immutable_local", side_effect=_sync_copy):
                ta = threading.Thread(target=_worker1, args=("a", cand_a, st_a["manifest_key"], "race-a"))
                tb = threading.Thread(target=_worker1, args=("b", cand_b, st_b["manifest_key"], "race-b"))
                ta.start()
                tb.start()
                ta.join(timeout=15.0)
                tb.join(timeout=15.0)

            winners = [k for k, v in results1.items() if v["ok"]]
            losers = [k for k, v in results1.items() if not v["ok"]]
            self.assertEqual(len(winners), 1, f"Expected exactly 1 winner: {results1}")
            self.assertEqual(len(losers), 1, f"Expected exactly 1 loser: {results1}")
            self.assertIn(results1[losers[0]]["code"], ("immutability_violation", "stale_edition"))

            ptr1 = json.loads((pub1 / "manifests" / "current.json").read_text(encoding="utf-8"))
            disk_m1_sha = sha256_hex((pub1 / "manifests" / "2026-12-16.1" / "manifest.json").read_bytes())
            self.assertEqual(disk_m1_sha, ptr1["manifest_sha256"])
            self.assertEqual(disk_m1_sha, results1[winners[0]]["manifest_sha256"])
            self.assertTrue(verify_published(published_dir=pub1, catalog_root=REPO_ROOT)["ok"])

            # 2. Same-edition barrier race with IDENTICAL asset bytes & DIFFERING manifest metadata
            # synchronized right at write_bytes_immutable_local for manifests/2026-12-16.1/manifest.json.
            cand_c, cand_d, pub2 = root / "cand_c", root / "cand_d", root / "pub2"
            for d in (cand_c, cand_d, pub2):
                d.mkdir()
            m_c = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
            m_d = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
            m_c["assets"][0]["title"] = "Chart Variant C"
            m_d["assets"][0]["title"] = "Chart Variant D"
            st_c = stage_candidate(cand_c, manifest=m_c, artifacts={"nautical.chart": self.pm1}, build_id="race-c")
            st_d = stage_candidate(cand_d, manifest=m_d, artifacts={"nautical.chart": self.pm1}, build_id="race-d")

            barrier2 = threading.Barrier(2, timeout=10.0)
            orig_write = publish_mod.write_bytes_immutable_local

            def _sync_write(*args: Any, **kwargs: Any):
                barrier2.wait()
                return orig_write(*args, **kwargs)

            results2: dict[str, dict[str, Any]] = {}

            def _worker2(tag: str, cdir: Path, mkey: str, bid: str) -> None:
                try:
                    res = publish_edition(
                        cdir, pub2, manifest_path=cdir / mkey, catalog_root=REPO_ROOT, build_id=bid
                    )
                    results2[tag] = {"ok": True, "manifest_sha256": res["manifest_sha256"]}
                except PipelineRejectionError as exc:
                    results2[tag] = {"ok": False, "code": exc.code}

            with mock.patch.object(publish_mod, "write_bytes_immutable_local", side_effect=_sync_write):
                tc = threading.Thread(target=_worker2, args=("c", cand_c, st_c["manifest_key"], "race-c"))
                td = threading.Thread(target=_worker2, args=("d", cand_d, st_d["manifest_key"], "race-d"))
                tc.start()
                td.start()
                tc.join(timeout=15.0)
                td.join(timeout=15.0)

            winners2 = [k for k, v in results2.items() if v["ok"]]
            losers2 = [k for k, v in results2.items() if not v["ok"]]
            self.assertEqual(len(winners2), 1, f"Expected 1 winner: {results2}")
            self.assertEqual(results2[losers2[0]]["code"], "immutability_violation")
            ptr2 = json.loads((pub2 / "manifests" / "current.json").read_text(encoding="utf-8"))
            disk_m2_sha = sha256_hex((pub2 / "manifests" / "2026-12-16.1" / "manifest.json").read_bytes())
            self.assertEqual(disk_m2_sha, ptr2["manifest_sha256"])
            self.assertTrue(verify_published(published_dir=pub2, catalog_root=REPO_ROOT)["ok"])
            # Zero leftover .tmp.* files anywhere in pub1 or pub2.
            leftovers = [p.name for p in list(pub1.rglob(".tmp.*")) + list(pub2.rglob(".tmp.*"))]
            self.assertEqual(leftovers, [])

            # 3. Direct unit check of write_bytes_immutable_local & copy_file_immutable_local reuse vs collision.
            unit_src, unit_dst = root / "unit_src", root / "unit_dst"
            unit_src.mkdir()
            unit_dst.mkdir()
            (unit_src / "a.bin").write_bytes(b"hello-world")
            _, written_1, _ = copy_file_immutable_local(
                unit_src, "a.bin", unit_dst, "editions/a/2026-12-16.1/a.bin",
                expected_size=11, expected_sha=sha256_hex(b"hello-world"), allow_identical_reuse=True,
            )
            self.assertTrue(written_1)
            _, written_2, _ = copy_file_immutable_local(
                unit_src, "a.bin", unit_dst, "editions/a/2026-12-16.1/a.bin",
                expected_size=11, expected_sha=sha256_hex(b"hello-world"), allow_identical_reuse=True,
            )
            self.assertFalse(written_2)
            _, wb_1 = write_bytes_immutable_local(unit_dst, "manifests/2026-12-16.1/m.json", b'{"a":1}', allow_identical_reuse=False)
            self.assertTrue(wb_1)
            with self.assertRaises(PipelineRejectionError) as ctx_wb:
                write_bytes_immutable_local(unit_dst, "manifests/2026-12-16.1/m.json", b'{"a":2}', allow_identical_reuse=False)
            self.assertEqual(ctx_wb.exception.code, "immutability_violation")
            self.assertEqual((unit_dst / "manifests" / "2026-12-16.1" / "m.json").read_bytes(), b'{"a":1}')

            # 4. NB-R5-3: Tampered symlink .current.lock fails preflight BEFORE Gate 7 writes ANY edition files!
            pub3 = root / "pub3"
            pub3.mkdir()
            _seed_local_published(pub3, edition="2026-12-16.1", payload=self.pm1)
            outside_target = root / "outside_lock_target"
            outside_target.write_text("decoy", encoding="utf-8")
            lock_path = pub3 / "manifests" / ".current.lock"
            lock_path.unlink(missing_ok=True)
            lock_path.symlink_to(outside_target)

            m2 = _make_manifest(edition="2026-12-16.2", payload=self.pm2)
            cand3 = root / "cand3"
            cand3.mkdir()
            st3 = stage_candidate(cand3, manifest=m2, artifacts={"nautical.chart": self.pm2}, build_id="lock-sym")
            with self.assertRaises(PipelineRejectionError) as ctx_lock:
                publish_edition(cand3, pub3, manifest_path=cand3 / st3["manifest_key"], catalog_root=REPO_ROOT, build_id="lock-sym")
            self.assertEqual(ctx_lock.exception.code, "symlink_rejected")
            self.assertFalse((pub3 / "manifests" / "2026-12-16.2").exists(), "Orphaned manifest dir written!")
            self.assertFalse((pub3 / "editions" / "nautical.chart" / "2026-12-16.2").exists(), "Orphaned asset dir written!")

    def test_r5_polish_redaction_retention_etag_s3_verify_and_malformed_ipv6_webhook(self) -> None:
        # 1. NB-R5-1 + OBS-4: compound secrets, doubled Bearer, and camelCase sensitive keys.
        compound_secret = "AK" + "IA" + "IOSFODNN7EXAMPLE_" + "ghp_" + "0123456789abcdef0123456789"
        scrubbed_compound = redact_pipeline_text(f"Invalid --edition {compound_secret!r}")
        self.assertNotIn("IOSFODNN7EXAMPLE", scrubbed_compound)
        self.assertNotIn("0123456789abcdef", scrubbed_compound)

        doubled = redact_pipeline_text("auth header: bearer Bearer topsecret_token_999")
        self.assertNotIn("topsecret_token_999", doubled)
        self.assertIn("[REDACTED]", doubled)

        hyphen_bearer = redact_pipeline_text("Bearer bearer-secret-12345")
        self.assertNotIn("bearer-secret-12345", hyphen_bearer)
        self.assertEqual(hyphen_bearer, "Bearer [REDACTED]")

        camel_redacted = redact_obj(
            {
                "apiToken": "raw_tok_1",
                "secretKey": "raw_sec_2",
                "accessToken": "raw_acc_3",
                "APIKey": "raw_ak_4",
                "xApiKey": "raw_xak_5",
                "clientSecret": "raw_cs_6",
                "setCookie": "sid=abc",
                "storageKey": "editions/a/2026-12-16.1/a.pmtiles",
                "storage_key": "editions/a/2026-12-16.1/a.pmtiles",
                "manifestKey": "manifests/2026-12-16.1/manifest.json",
                "continuationToken": "next-page-1",
                "continuation_token": "next-page-2",
                "writtenKeys": ["a"],
                "manifestSha256": "0" * 64,
            }
        )
        for sk in ("apiToken", "secretKey", "accessToken", "APIKey", "xApiKey", "clientSecret", "setCookie"):
            self.assertEqual(camel_redacted[sk], "[REDACTED]", f"Expected {sk} redacted")
        self.assertEqual(camel_redacted["storageKey"], "editions/a/2026-12-16.1/a.pmtiles")
        self.assertEqual(camel_redacted["storage_key"], "editions/a/2026-12-16.1/a.pmtiles")
        self.assertEqual(camel_redacted["manifestKey"], "manifests/2026-12-16.1/manifest.json")
        self.assertEqual(camel_redacted["continuationToken"], "next-page-1")
        self.assertEqual(camel_redacted["continuation_token"], "next-page-2")
        self.assertEqual(camel_redacted["writtenKeys"], ["a"])
        self.assertEqual(camel_redacted["manifestSha256"], "0" * 64)

        # CLI verify --edition <compound_secret> MUST NOT echo the compound secret on stderr.
        with tempfile.TemporaryDirectory(prefix="test_pipe_r5_pol_") as tmp:
            root = Path(tmp)
            pub_cli = root / "pub_cli"
            pub_cli.mkdir()
            _seed_local_published(pub_cli, edition="2026-12-16.1", payload=self.pm1)
            proc = self._run_cli(
                "verify",
                "--published-dir",
                str(pub_cli),
                "--edition",
                compound_secret,
                clear_maps_env=True,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertNotIn("IOSFODNN7EXAMPLE", proc.stderr)
            self.assertNotIn("0123456789abcdef", proc.stderr)
            self.assertIsInstance(json.loads(proc.stderr.strip().splitlines()[-1]), dict)

            # 2. OBS-1: Triple-fault local retention corner case fails closed; genuine all-stub legacy fixture passes.
            pub_tf = root / "pub_tf"
            pub_tf.mkdir()
            _seed_local_published(
                pub_tf,
                edition="2026-01-01.1",
                asset_id="basemap.shared",
                filename="shared.pmtiles",
                payload=self.pm1,
                set_current=False,
            )
            _seed_local_published(pub_tf, edition="2026-12-16.1", payload=self.pm2, set_current=False)
            # Strip pointer to minimal {"edition": ...} and corrupt retained manifest to edition-only stub:
            (pub_tf / "manifests" / "current.json").write_text(json.dumps({"edition": "2026-12-16.1"}), encoding="utf-8")
            (pub_tf / "manifests" / "2026-12-16.1" / "manifest.json").write_text(
                json.dumps({"edition": "2026-12-16.1"}), encoding="utf-8"
            )
            with self.assertRaises(PipelineRejectionError) as ctx_tf:
                apply_retention(pub_tf, retain=1, dry_run=False)
            self.assertEqual(ctx_tf.exception.code, "unreadable_retained_manifest")
            self.assertTrue((pub_tf / "editions" / "basemap.shared" / "2026-01-01.1" / "shared.pmtiles").is_file())

            # Genuine legacy all-stub fixture remains backward compatible.
            pub_stub = root / "pub_stub"
            for ed in ("2026-01-01.1", "2026-01-02.1"):
                (pub_stub / "manifests" / ed).mkdir(parents=True)
                (pub_stub / "manifests" / ed / "manifest.json").write_text(json.dumps({"edition": ed}), encoding="utf-8")
            (pub_stub / "manifests" / "current.json").write_text(json.dumps({"edition": "2026-01-02.1"}), encoding="utf-8")
            ret_stub = apply_retention(pub_stub, retain=1, dry_run=False)
            self.assertTrue(ret_stub["ok"])
            self.assertIn("2026-01-01.1", ret_stub["prunable_editions"])

            # OBS-5 (local): Externally deleted active V1 manifest fails closed with 0 shared-asset deletions.
            pub_obs5 = root / "pub_obs5"
            pub_obs5.mkdir()
            _seed_local_published(
                pub_obs5,
                edition="2026-01-01.1",
                asset_id="basemap.shared",
                filename="shared.pmtiles",
                payload=self.pm1,
                set_current=False,
            )
            _seed_local_published(pub_obs5, edition="2026-12-16.1", payload=self.pm2, set_current=True)
            (pub_obs5 / "manifests" / "2026-12-16.1" / "manifest.json").unlink()
            with self.assertRaises(PipelineRejectionError) as ctx_obs5_loc:
                apply_retention(pub_obs5, retain=1, dry_run=False)
            self.assertEqual(ctx_obs5_loc.exception.code, "unreadable_retained_manifest")
            self.assertTrue(
                (pub_obs5 / "editions" / "basemap.shared" / "2026-01-01.1" / "shared.pmtiles").is_file()
            )

            # 3. OBS-2 & OBS-3: Empty-quoted ETag '""' rejected BEFORE S3 PUT; S3-only verify rejects
            # Compression.UNKNOWN PMTiles; local & S3 verify reject manifest edition mismatch with catalog_root=None.
            s3, cfg = self._start_s3_pair(root)
            try:
                cand_store, pub_store = build_builder_s3_stores(cfg)
                for ed, data in (("2026-12-15.1", self.pm1), ("2026-12-16.1", self.pm2)):
                    m = _make_manifest(edition=ed, payload=data)
                    bid = f"pol-{ed.replace('.', '-')}"
                    stage_candidate_s3(cand_store, build_id=bid, manifest=m, artifacts={"nautical.chart": data})
                    publish_candidate_s3(cand_store, pub_store, build_id=bid, edition=ed, catalog_root=REPO_ROOT)

                for bad_et in ('""', '"   "', "*"):
                    with self.subTest(bad_etag=bad_et):
                        with mock.patch.object(pub_store, "put_object", side_effect=AssertionError("Should not PUT")):
                            with self.assertRaises(PipelineRejectionError) as ctx_rb:
                                rollback_published_s3(
                                    pub_store,
                                    "2026-12-15.1",
                                    expected_current="2026-12-16.1",
                                    expected_etag=bad_et,
                                    catalog_root=REPO_ROOT,
                                )
                            self.assertEqual(ctx_rb.exception.code, "missing_current_etag")

                # publish_candidate_s3 also rejects '""' ETag eagerly before S3 pointer PUT.
                m3 = _make_manifest(edition="2026-12-16.2", payload=self.pm3)
                stage_candidate_s3(cand_store, build_id="pol-et", manifest=m3, artifacts={"nautical.chart": self.pm3})
                cur_doc_s3 = json.loads(pub_store.get_object("manifests/current.json").body.decode("utf-8"))
                with mock.patch("maps.pipeline.publish.read_current_pointer_s3", return_value=(cur_doc_s3, '""')):
                    with self.assertRaises(PipelineRejectionError) as ctx_pet:
                        publish_candidate_s3(
                            cand_store, pub_store, build_id="pol-et", edition="2026-12-16.2", catalog_root=REPO_ROOT
                        )
                    self.assertEqual(ctx_pet.exception.code, "missing_current_etag")

                # OBS-3a: S3-only verify_published rejects Compression.UNKNOWN PMTiles asset.
                raw_pub_client = pub_store._backend  # noqa: SLF001
                forged_pm_hdr = struct.pack(
                    HEADER_FORMAT,
                    PMTILES_MAGIC,
                    3,
                    127,
                    64,
                    191,
                    0,
                    0,
                    0,
                    191,
                    16,
                    1,
                    1,
                    1,
                    1,
                    int(Compression.UNKNOWN),
                    int(Compression.NONE),
                    int(TileType.MVT),
                    0,
                    12,
                    -702500000,
                    420000000,
                    -701000000,
                    421000000,
                    12,
                    -701840000,
                    420500000,
                )
                forged_bytes = (forged_pm_hdr + b"\x00" * 100).ljust(len(self.pm2), b"\x00")
                raw_pub_client.put_object(
                    "editions/nautical.chart/2026-12-16.1/chart.pmtiles",
                    forged_bytes,
                    content_type="application/vnd.pmtiles",
                )
                rep_s3_bad_pm = verify_published(published_store=pub_store, catalog_root=None)
                self.assertFalse(rep_s3_bad_pm["ok"])
                self.assertTrue(any(f["check"].startswith("s3_asset:") for f in rep_s3_bad_pm["failures"]))

                # OBS-3b: S3 & local verify_published with catalog_root=None reject manifest edition mismatch.
                raw_pub_client.put_object(
                    "manifests/2026-12-16.1/manifest.json",
                    json.dumps({"edition": "2026-12-15.1", "assets": []}).encode("utf-8"),
                    content_type="application/json",
                )
                rep_s3_mm = verify_published(published_store=pub_store, catalog_root=None)
                self.assertFalse(rep_s3_mm["ok"])
                self.assertFalse(rep_s3_mm["checks"]["edition_manifest"]["ok"])

                (pub_cli / "manifests" / "2026-12-16.1" / "manifest.json").write_text(
                    json.dumps({"edition": "2026-12-15.1", "assets": []}), encoding="utf-8"
                )
                rep_loc_mm = verify_published(published_dir=pub_cli, catalog_root=None)
                self.assertFalse(rep_loc_mm["ok"])
                self.assertFalse(rep_loc_mm["checks"]["edition_manifest"]["ok"])

                # OBS-5 (S3): Externally deleted active V1 manifest fails closed with 0 deleted assets.
                raw_pub_client.delete_object("manifests/2026-12-16.1/manifest.json")
                _, pub_ret_store = build_builder_s3_stores(cfg, allow_retention_delete=True)
                with self.assertRaises(PipelineRejectionError) as ctx_obs5_s3:
                    apply_retention_s3(pub_ret_store, retain=1, dry_run=False)
                self.assertEqual(ctx_obs5_s3.exception.code, "unreadable_retained_manifest")
                self.assertEqual(
                    pub_ret_store.head_object("editions/nautical.chart/2026-12-15.1/chart.pmtiles").size,
                    len(self.pm1),
                )
            finally:
                s3.stop()

        # 4. rev2 Note 1: Malformed IPv6 bracket URLs raise PipelineConfigError(code="invalid_webhook_url").
        for bad_ipv6 in ("https://[::1/alert", "https://[invalid-ipv6/hook", "https://::1]/hook"):
            with self.subTest(bad_ipv6=bad_ipv6):
                with self.assertRaises(PipelineConfigError) as ctx_v6:
                    validate_alert_webhook_url(bad_ipv6)
                self.assertEqual(ctx_v6.exception.code, "invalid_webhook_url")

    # ------------------------------------------------------------------
    # Iteration 4 Remediation Regressions (B-R7-1..4, NB-R7-1..2, NBO-1..4)
    # ------------------------------------------------------------------

    def test_iter4_b_r7_1_pierkeeper_delimiter_coord_punycode_and_protocol_relative(self) -> None:
        """B-R7-1 & NB-R7-1: RFC 3986 %20/delimiter + %-encoded token, XYZ coord splits, _-prefixed xn--, and // URLs."""
        p_tok = "pier"
        k_tok = "keeper"
        full_tok = p_tok + k_tok
        pct_p = "%70ier" + k_tok
        pct_k = p_tok + "%6beeper"
        xn_tok = ("\u0440ier" + k_tok).encode("idna").decode("ascii")
        xn_k_tok = (p_tok + "\u043a" + "eeper").encode("idna").decode("ascii")

        # All 13 B-R7-1 vectors + extended coord/double-encoded/multi-token + NB-R7-1 protocol-relative URLs.
        direct_url_vectors: list[tuple[str, str]] = [
            ("pct20_pct70", f"https://tiles.example.com/map%20tiles/{pct_p}/{{z}}/{{x}}/{{y}}.png"),
            ("pct20_pct6b", f"https://tiles.example.com/a%20b/{pct_k}/{{z}}/{{x}}/{{y}}.png"),
            ("pct27_pct70", f"https://tiles.example.com/a%27b/{pct_p}/{{z}}/{{x}}/{{y}}.png"),
            ("pct22_pct70", f"https://tiles.example.com/a%22b/{pct_p}/{{z}}/{{x}}/{{y}}.png"),
            ("pct60_pct70", f"https://tiles.example.com/a%60b/{pct_p}/{{z}}/{{x}}/{{y}}.png"),
            ("pct3c_pct70", f"https://tiles.example.com/a%3Cb/{pct_p}/{{z}}/{{x}}/{{y}}.png"),
            ("pct3e_pct70", f"https://tiles.example.com/a%3Eb/{pct_p}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_z_hi", f"https://tiles.example.com/%{{z}}0ier{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_z_lo", f"https://tiles.example.com/%7{{z}}ier{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_x_lo", f"https://tiles.example.com/p%6{{x}}er{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_y_hi", f"https://tiles.example.com/pi%{{y}}5r{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_neg_y_lo", f"https://tiles.example.com/pie%7{{-y}}{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_double_pct25", f"https://tiles.example.com/%25{{z}}0ier{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_encoded_braces", f"https://tiles.example.com/%25%7Bz%7D0ier{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("coord_2digit_x", f"https://tiles.example.com/p%{{x}}er{k_tok}/{{z}}/{{x}}/{{y}}.png"),
            (
                "coord_4_simultaneous",
                f"https://tiles.example.com/%{{z}}0%6{{x}}%{{y}}5%7{{-y}}%6beeper/{{z}}/{{x}}/{{y}}.png",
            ),
            ("underscore_xn", f"https://tiles.example.com/proxy_{xn_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("underscore_xn_cyrillic_k", f"https://tiles.example.com/proxy_{xn_k_tok}/{{z}}/{{x}}/{{y}}.png"),
            ("pct20_underscore_xn", f"https://tiles.example.com/map%20tiles/proxy_{xn_tok}/{{z}}/{{x}}/{{y}}.png"),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx, (label, bad_url) in enumerate(direct_url_vectors):
                with self.subTest(vector=label):
                    cand = root / f"cand_{idx}"
                    pub = root / f"pub_{idx}"
                    direct = _make_direct_imagery_asset("2026-12-16.1")
                    direct["url"] = bad_url
                    manifest = _make_manifest(
                        edition="2026-12-16.1",
                        payload=self.pm1,
                        extra_assets=[direct],
                    )
                    stage_candidate(cand, manifest=manifest, artifacts={"nautical.chart": self.pm1})
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        publish_edition(cand, pub, edition="2026-12-16.1", catalog_root=REPO_ROOT)
                    self.assertEqual(ctx.exception.code, "pierkeeper_runtime_url")
                    self.assertFalse((pub / "manifests" / "current.json").exists())

            # Vectors 8 & 9 + NB-R7-1 protocol-relative URLs in rights.terms_url, source_editions[0].url, and rights.attribution.
            field_vectors: list[tuple[str, Any]] = [
                (
                    "terms_url_pct20",
                    lambda a: a["rights"].__setitem__(
                        "terms_url", f"https://docs.example.com/terms?q=a%20b&src={pct_p}"
                    ),
                ),
                (
                    "source_edition_url_pct20",
                    lambda a: a.__setitem__(
                        "source_editions",
                        [
                            {
                                "id": "basemap.nautical",
                                "edition": "2026-12-14.1",
                                "url": f"https://data.example.com/v1%20/{pct_p}/index",
                            }
                        ],
                    ),
                ),
                (
                    "nb_r7_1_protocol_relative",
                    lambda a: a["rights"].__setitem__(
                        "attribution", f"Source: //tiles.example.com/{full_tok}/tiles"
                    ),
                ),
                (
                    "nb_r7_1_protocol_relative_pct20",
                    lambda a: a["rights"].__setitem__(
                        "attribution", f"Source: //tiles.example.com/a%20b/{pct_p}/tiles"
                    ),
                ),
            ]
            for fidx, (label, mutator) in enumerate(field_vectors):
                with self.subTest(field_vector=label):
                    cand = root / f"fcand_{fidx}"
                    pub = root / f"fpub_{fidx}"
                    manifest = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
                    mutator(manifest["assets"][0])
                    stage_candidate(cand, manifest=manifest, artifacts={"nautical.chart": self.pm1})
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        publish_edition(cand, pub, edition="2026-12-16.1", catalog_root=REPO_ROOT)
                    self.assertEqual(ctx.exception.code, "pierkeeper_runtime_url")
                    self.assertFalse((pub / "manifests" / "current.json").exists())

            # Verify verify_published(..., catalog_root=REPO_ROOT) also rejects tampered published manifests.
            for t_idx, bad_url in enumerate(
                (
                    f"https://tiles.example.com/map%20tiles/{pct_p}/{{z}}/{{x}}/{{y}}.png",
                    f"https://tiles.example.com/%{{z}}0ier{k_tok}/{{z}}/{{x}}/{{y}}.png",
                    f"https://tiles.example.com/proxy_{xn_tok}/{{z}}/{{x}}/{{y}}.png",
                )
            ):
                pub_v = root / f"pub_ver_{t_idx}"
                pub_v.mkdir()
                _seed_local_published(pub_v, edition="2026-12-16.1", payload=self.pm1, set_current=True)
                m_path = pub_v / "manifests" / "2026-12-16.1" / "manifest.json"
                doc = json.loads(m_path.read_text(encoding="utf-8"))
                direct = _make_direct_imagery_asset("2026-12-16.1")
                direct["url"] = bad_url
                doc["assets"].append(direct)
                m_bytes = serialize_manifest(doc).encode("utf-8")
                m_path.write_bytes(m_bytes)
                ptr_path = pub_v / "manifests" / "current.json"
                ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
                ptr["manifest_sha256"] = sha256_hex(m_bytes)
                ptr_path.write_text(json.dumps(ptr, indent=2) + "\n", encoding="utf-8")

                rep = verify_published(published_dir=pub_v, catalog_root=REPO_ROOT)
                self.assertFalse(rep["ok"])
                self.assertEqual(rep["checks"]["manifest_validation"]["code"], "pierkeeper_runtime_url")

            # Benign controls MUST have 0 false positives across check_pierkeeper_runtime_urls, publish_edition, and verify_published.
            benign_urls = [
                "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/USGS_Orthos_2023/MapServer/tile/{z}/{y}/{x}",
                "https://tiles.example.com/macmillan-pier/timekeeper/{z}/{x}/{y}.png",
                "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
                "https://xn--bcher-kva.example.com/tiles/{z}/{x}/{y}.png",
                "https://tiles.example.com/map%20tiles/provincetown%20harbor/{z}/{x}/{y}.png",
                "https://tiles.example.com/macmillan-pier%20timekeeper/{z}/{x}/{y}.png",
            ]
            for bidx, good_url in enumerate(benign_urls):
                with self.subTest(benign_url=good_url):
                    cand = root / f"bcand_{bidx}"
                    pub = root / f"bpub_{bidx}"
                    direct = _make_direct_imagery_asset("2026-12-16.1")
                    direct["url"] = good_url
                    manifest = _make_manifest(
                        edition="2026-12-16.1",
                        payload=self.pm1,
                        extra_assets=[direct],
                    )
                    check_pierkeeper_runtime_urls(manifest)
                    stage_candidate(cand, manifest=manifest, artifacts={"nautical.chart": self.pm1})
                    pub_res = publish_edition(cand, pub, edition="2026-12-16.1", catalog_root=REPO_ROOT)
                    self.assertTrue(pub_res["ok"])
                    ver_res = verify_published(published_dir=pub, catalog_root=REPO_ROOT)
                    self.assertTrue(ver_res["ok"], f"Unexpected verification failure for benign URL {good_url}: {ver_res}")

    def test_iter4_b_r7_2_pmtiles_deep_metadata_recursion_rejected(self) -> None:
        """B-R7-2: 618B deep nested PMTiles metadata JSON raises invalid_pmtiles cleanly and writes S3 failure-report.json."""
        root_dir = encode_directory([DirectoryEntry(0, 0, 8, 1)], compression=Compression.GZIP)
        deep_meta = gzip.compress((b'{"a":' * 50_000) + b"1" + (b"}" * 50_000), mtime=0)
        mo = HEADER_SIZE + len(root_dir)
        to = mo + len(deep_meta)
        hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_dir),
            mo,
            len(deep_meta),
            0,
            0,
            to,
            8,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            14,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        deep_pmtiles = hdr + root_dir + deep_meta + b"MVT_DATA"

        # 1. Direct verify_pmtiles_v3_bytes raises PipelineRejectionError(code="invalid_pmtiles"), not RecursionError.
        with self.assertRaises(PipelineRejectionError) as ctx_bytes:
            verify_pmtiles_v3_bytes(deep_pmtiles, label="deep-meta.pmtiles")
        self.assertEqual(ctx_bytes.exception.code, "invalid_pmtiles")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 2. publish_edition rejects cleanly with 0 writes to manifests/current.json.
            cand = root / "cand"
            pub = root / "pub"
            bad_manifest = _make_manifest(edition="2026-12-16.1", payload=deep_pmtiles)
            stage_candidate(cand, manifest=bad_manifest, artifacts={"nautical.chart": deep_pmtiles})
            with self.assertRaises(PipelineRejectionError) as ctx_pub:
                publish_edition(cand, pub, edition="2026-12-16.1", catalog_root=REPO_ROOT)
            self.assertEqual(ctx_pub.exception.code, "invalid_pmtiles")
            self.assertFalse((pub / "manifests" / "current.json").exists())

            # 3. verify_published returns ok=False cleanly (never crashes with RecursionError).
            pub_ver = root / "pub_ver"
            pub_ver.mkdir()
            _seed_local_published(pub_ver, edition="2026-12-16.1", payload=deep_pmtiles, set_current=True)
            rep = verify_published(published_dir=pub_ver, catalog_root=None)
            self.assertFalse(rep["ok"])
            self.assertTrue(any(f["check"].startswith("local_asset:") for f in rep["failures"]))

            # 4. S3 run_worker_build catches PipelineRejectionError and persists builds/<id>/reports/failure-report.json.
            s3, cfg = self._start_s3_pair(root)
            try:
                cand_store, _ = build_builder_s3_stores(cfg)
                bad_m_path = root / "deep_manifest.json"
                bad_m_path.write_text(serialize_manifest(bad_manifest), encoding="utf-8")
                with self.assertRaises(PipelineRejectionError) as ctx_wrk:
                    run_worker_build(
                        cfg,
                        build_id="deep-meta-s3",
                        manifest_path=bad_m_path,
                        artifacts={"nautical.chart": deep_pmtiles},
                        log_stream=io.StringIO(),
                    )
                self.assertEqual(ctx_wrk.exception.code, "invalid_pmtiles")
                fail_rep_obj = cand_store.get_object("builds/deep-meta-s3/reports/failure-report.json")
                fail_doc = json.loads(fail_rep_obj.body.decode("utf-8"))
                self.assertFalse(fail_doc["ok"])
                self.assertEqual(fail_doc["rejection"]["code"], "invalid_pmtiles")
            finally:
                s3.stop()

            # 5. Deeply nested JSON manifest file (exceeding CPython JSON recursion depth) raises PipelineRejectionError(code="invalid_manifest").
            deep_m_file = root / "deep_nested_manifest.json"
            deep_m_file.write_text(('{"a":' * 50_000) + "1" + ("}" * 50_000), encoding="utf-8")
            with self.assertRaises(PipelineRejectionError) as ctx_deep_m:
                publish_edition(cand, pub, manifest_path=deep_m_file, catalog_root=REPO_ROOT)
            self.assertEqual(ctx_deep_m.exception.code, "invalid_manifest")

    def test_iter4_b_r7_3_gzip_member_bomb_and_overlapping_leaf_spans(self) -> None:
        """B-R7-3 & NB-R7-2: 200k empty-gzip-member metadata bomb rejects < 1s; overlapping leaf spans rejected; disjoint multi-leaf & >64 KiB single member pass."""
        # 1. B-R7-3: 200,000 empty gzip members (~4.00 MB metadata) rejected in < 1s (typically < 20ms).
        bomb_meta = (gzip.compress(b"", mtime=0) * 200_000) + gzip.compress(b"{}", mtime=0)
        root_dir = encode_directory([DirectoryEntry(0, 0, 16, 1)], compression=Compression.GZIP)
        mo = HEADER_SIZE + len(root_dir)
        to = mo + len(bomb_meta)
        bomb_hdr = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_dir),
            mo,
            len(bomb_meta),
            0,
            0,
            to,
            16,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            14,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        t0 = time.monotonic()
        with self.assertRaises(PipelineRejectionError) as ctx_bomb:
            verify_pmtiles_v3_bytes(bomb_hdr + root_dir + bomb_meta + b"x" * 16, label="gzip-bomb.pmtiles")
        elapsed = time.monotonic() - t0
        self.assertEqual(ctx_bomb.exception.code, "invalid_pmtiles")
        self.assertLess(elapsed, 1.0, f"Empty gzip member bomb took too long: {elapsed:.3f}s")

        # 2. Boundary check: 17 members rejected, while single >64 KiB compressed member spanning multiple feed slices passes.
        meta_17 = (gzip.compress(b"", mtime=0) * 16) + gzip.compress(b"{}", mtime=0)
        hdr_17 = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_dir),
            mo,
            len(meta_17),
            0,
            0,
            mo + len(meta_17),
            16,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            14,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_17:
            verify_pmtiles_v3_bytes(hdr_17 + root_dir + meta_17 + b"x" * 16, label="17-members.pmtiles")
        self.assertEqual(ctx_17.exception.code, "invalid_pmtiles")

        # Large incompressible single-member metadata (> 96 KiB compressed -> spans >1 64 KiB feed slice).
        big_chunks = [hashlib.sha512(f"chunk-{i}".encode("ascii")).hexdigest() for i in range(1400)]
        big_meta_raw = json.dumps({"blobs": big_chunks}).encode("utf-8")
        big_meta_gz = gzip.compress(big_meta_raw, mtime=0)
        self.assertGreater(len(big_meta_gz), 65536)
        hdr_big = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_dir),
            mo,
            len(big_meta_gz),
            0,
            0,
            mo + len(big_meta_gz),
            16,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            14,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        parsed_big_hdr = verify_pmtiles_v3_bytes(hdr_big + root_dir + big_meta_gz + b"x" * 16, label="big-meta.pmtiles")
        self.assertEqual(parsed_big_hdr.spec_version, 3)

        # 3. NB-R7-2: Overlapping leaf directory spans (prefix overlap via empty-gzip padding AND partial overlap) rejected.
        leaf_base = encode_directory([DirectoryEntry(0, 0, 8, 1)], compression=Compression.GZIP)
        empty_gz = gzip.compress(b"", mtime=0)
        leaf_sec_overlap = leaf_base + empty_gz
        root_overlap = encode_directory(
            [
                DirectoryEntry(0, 0, len(leaf_base), 0),
                DirectoryEntry(1, 0, len(leaf_base) + len(empty_gz), 0),
            ],
            compression=Compression.GZIP,
        )
        meta_ok = gzip.compress(b"{}", mtime=0)
        lo_ov = HEADER_SIZE + len(root_overlap) + len(meta_ok)
        to_ov = lo_ov + len(leaf_sec_overlap)
        hdr_ov = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_overlap),
            HEADER_SIZE + len(root_overlap),
            len(meta_ok),
            lo_ov,
            len(leaf_sec_overlap),
            to_ov,
            8,
            1,
            1,
            1,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            14,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        with self.assertRaises(PipelineRejectionError) as ctx_ov:
            verify_pmtiles_v3_bytes(
                hdr_ov + root_overlap + meta_ok + leaf_sec_overlap + b"MVT_DATA",
                label="overlap-leaf.pmtiles",
            )
        self.assertEqual(ctx_ov.exception.code, "invalid_pmtiles")

        # 4. Genuine disjoint 5-leaf PMTiles passes both bytes and S3 2-GET prefetch verification.
        leaves = [
            encode_directory([DirectoryEntry(i, 0, 8, 1)], compression=Compression.GZIP)
            for i in range(5)
        ]
        leaf_sec = b"".join(leaves)
        root_entries_disjoint: list[DirectoryEntry] = []
        off = 0
        for i, lf in enumerate(leaves):
            root_entries_disjoint.append(DirectoryEntry(i, off, len(lf), 0))
            off += len(lf)
        root_disjoint = encode_directory(root_entries_disjoint, compression=Compression.GZIP)
        # Push leaf_dirs_offset beyond 16 KiB probe boundary so S3 prefetch uses exact 2 Range GETs.
        mo_d = HEADER_SIZE + len(root_disjoint)
        lo_d = 20_000
        to_d = lo_d + len(leaf_sec)
        pad_gap = b"\x00" * (lo_d - (mo_d + len(meta_ok)))
        hdr_disjoint = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            3,
            HEADER_SIZE,
            len(root_disjoint),
            mo_d,
            len(meta_ok),
            lo_d,
            len(leaf_sec),
            to_d,
            8,
            5,
            5,
            5,
            1,
            int(Compression.GZIP),
            int(Compression.NONE),
            int(TileType.MVT),
            0,
            14,
            -702500000,
            420000000,
            -701000000,
            421000000,
            12,
            -701840000,
            420500000,
        )
        disjoint_pmtiles = hdr_disjoint + root_disjoint + meta_ok + pad_gap + leaf_sec + b"MVT_DATA"
        self.assertEqual(verify_pmtiles_v3_bytes(disjoint_pmtiles, label="disjoint.pmtiles").spec_version, 3)

        with tempfile.TemporaryDirectory() as tmp:
            s3, cfg = self._start_s3_pair(Path(tmp))
            try:
                _, pub_store = build_builder_s3_stores(cfg)
                key = "editions/nautical.multi/2026-12-16.1/multi.pmtiles"
                pub_store.put_immutable(key, disjoint_pmtiles, content_type="application/vnd.pmtiles")
                ranges_seen: list[tuple[int, int] | None] = []
                orig_get_object = pub_store.get_object

                def _spy_get(k: str, *args: Any, **kwargs: Any):
                    ranges_seen.append(kwargs.get("byte_range"))
                    return orig_get_object(k, *args, **kwargs)

                with mock.patch.object(pub_store, "get_object", side_effect=_spy_get):
                    verify_pmtiles_v3_s3_object(pub_store, key, len(disjoint_pmtiles), label=key)
                self.assertEqual(len(ranges_seen), 2)
                self.assertEqual(ranges_seen[0], (0, 16383))
                self.assertEqual(ranges_seen[1], (lo_d, lo_d + len(leaf_sec) - 1))
            finally:
                s3.stop()

    def test_iter4_b_r7_4_restricted_dir_guards_across_retention_rollback_verify_monitor_cli(self) -> None:
        """B-R7-4: apply_retention, rollback_edition, verify_published, run_pipeline_monitor, run_worker_retention, and CLI refuse MAPS_RESTRICTED_DIR (including symlink & chmod 000) without mutating or reading it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pub = root / "pub"
            cand = root / "cand"
            restr = root / "restricted"
            pub.mkdir()
            cand.mkdir()
            restr.mkdir()

            # Seed normal published editions (.1 and .2) outside restricted.
            _seed_local_published(pub, edition="2026-12-16.1", payload=self.pm1, set_current=True)
            _seed_local_published(
                pub,
                edition="2026-12-16.2",
                payload=self.pm2,
                set_current=True,
                previous_edition="2026-12-16.1",
            )

            # Seed sensitive files + editions inside restricted (with expired candidate file backdated 30 days).
            secret_file = restr / "builds" / "2025-survey" / "raw_bathy.xyz"
            secret_file.parent.mkdir(parents=True, exist_ok=True)
            secret_file.write_bytes(b"SENSITIVE_SURVEY_DATA")
            old_ts = time.time() - 30 * 86400
            os.utime(secret_file, (old_ts, old_ts))
            _seed_local_published(restr, edition="2026-01-01.1", payload=self.pm1, set_current=False)
            _seed_local_published(restr, edition="2026-12-16.1", payload=self.pm1, set_current=True)
            _seed_local_published(
                restr,
                edition="2026-12-16.2",
                payload=self.pm2,
                set_current=True,
                previous_edition="2026-12-16.1",
            )
            restr_current_before = (restr / "manifests" / "current.json").read_bytes()

            sym_to_restr = root / "sym_restr"
            os.symlink(restr, sym_to_restr)

            env_with_restr = dict(os.environ)
            env_with_restr["MAPS_RESTRICTED_DIR"] = str(restr)
            env_with_restr["PYTHONDONTWRITEBYTECODE"] = "1"

            with mock.patch.dict(os.environ, {"MAPS_RESTRICTED_DIR": str(restr)}):
                # 1. apply_retention refuses restricted published_dir, candidate_dir, and symlink alias.
                for p_arg, c_arg in ((pub, restr), (restr, None), (pub, sym_to_restr), (sym_to_restr, None)):
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        apply_retention(p_arg, candidate_dir=c_arg, retain=1, dry_run=False)
                    self.assertEqual(ctx.exception.code, "restricted_path_denied")
                self.assertTrue(secret_file.is_file())
                self.assertTrue((restr / "manifests" / "2026-01-01.1" / "manifest.json").is_file())

                # 2. rollback_edition refuses restricted published_dir & symlink alias without touching current.json.
                for target_pub in (restr, sym_to_restr):
                    with self.assertRaises(PipelineRejectionError) as ctx:
                        rollback_edition(
                            target_pub,
                            "2026-12-16.1",
                            expected_current="2026-12-16.2",
                            catalog_root=REPO_ROOT,
                        )
                    self.assertEqual(ctx.exception.code, "restricted_path_denied")
                self.assertEqual((restr / "manifests" / "current.json").read_bytes(), restr_current_before)

                # 3. verify_published & run_pipeline_monitor refuse restricted published_dir & candidate_dir.
                for p_arg, c_arg in ((restr, None), (pub, restr), (sym_to_restr, None), (pub, sym_to_restr)):
                    with self.assertRaises(PipelineRejectionError) as ctx_v:
                        verify_published(published_dir=p_arg, candidate_dir=c_arg)
                    self.assertEqual(ctx_v.exception.code, "restricted_path_denied")
                    with self.assertRaises(PipelineRejectionError) as ctx_m:
                        run_pipeline_monitor(published_dir=p_arg, candidate_dir=c_arg)
                    self.assertEqual(ctx_m.exception.code, "restricted_path_denied")

                # 4. run_worker_retention & run_worker_monitor refuse restricted dirs.
                for p_arg, c_arg in ((pub, restr), (restr, cand)):
                    cfg_ret = PipelineConfig(backend="local", published_dir=p_arg, candidate_dir=c_arg)
                    with self.assertRaises(PipelineRejectionError) as ctx_wr:
                        run_worker_retention(cfg_ret, retain=1, dry_run=False, log_stream=io.StringIO())
                    self.assertEqual(ctx_wr.exception.code, "restricted_path_denied")
                    cfg_mon = MonitorConfig(backend="local", published_dir=p_arg, candidate_dir=c_arg)
                    with self.assertRaises(PipelineRejectionError) as ctx_wm:
                        run_worker_monitor(cfg_mon, log_stream=io.StringIO())
                    self.assertEqual(ctx_wm.exception.code, "restricted_path_denied")

            # 5. Real CLI subprocesses (cleanup, rollback, verify, monitor) refuse MAPS_RESTRICTED_DIR with exit 1.
            cli_cases = [
                ["cleanup", "--published-dir", str(pub), "--candidate-dir", str(restr), "--retain", "1"],
                ["cleanup", "--published-dir", str(restr), "--retain", "1"],
                [
                    "rollback",
                    "--published-dir",
                    str(restr),
                    "--to-edition",
                    "2026-12-16.1",
                    "--expected-current",
                    "2026-12-16.2",
                    "--catalog-root",
                    str(REPO_ROOT),
                ],
                ["verify", "--published-dir", str(restr)],
                ["monitor", "--published-dir", str(restr)],
            ]
            for argv in cli_cases:
                with self.subTest(cli=argv[0], arg2=argv[2]):
                    proc = subprocess.run(
                        [sys.executable, "-B", "-m", "maps.pipeline", *argv],
                        cwd=str(REPO_ROOT),
                        env=env_with_restr,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    err_doc = json.loads(proc.stderr)
                    self.assertEqual(err_doc["code"], "restricted_path_denied")
            self.assertTrue(secret_file.is_file())
            self.assertEqual((restr / "manifests" / "current.json").read_bytes(), restr_current_before)

            # 6. chmod 000 on MAPS_RESTRICTED_DIR: restricted targets STILL fail closed while normal ops SUCCEED!
            os.chmod(restr, 0o000)
            try:
                with mock.patch.dict(os.environ, {"MAPS_RESTRICTED_DIR": str(restr)}):
                    for fn in (
                        lambda: apply_retention(pub, candidate_dir=restr / "builds", retain=1),
                        lambda: rollback_edition(restr, "2026-12-16.1", expected_current="2026-12-16.2", catalog_root=REPO_ROOT),
                        lambda: verify_published(published_dir=sym_to_restr),
                        lambda: run_pipeline_monitor(published_dir=pub, candidate_dir=restr / "sub"),
                    ):
                        with self.assertRaises(PipelineRejectionError) as ctx_000:
                            fn()
                        self.assertEqual(ctx_000.exception.code, "restricted_path_denied")

                    # Clean normal operations MUST still pass with exit 0 when MAPS_RESTRICTED_DIR is chmod 000!
                    self.assertTrue(verify_published(published_dir=pub, candidate_dir=cand, catalog_root=REPO_ROOT)["ok"])
                    self.assertTrue(run_pipeline_monitor(published_dir=pub, candidate_dir=cand, catalog_root=REPO_ROOT)["ok"])
                    self.assertTrue(apply_retention(pub, candidate_dir=cand, retain=2, dry_run=True)["ok"])
                    rb_ok = rollback_edition(
                        pub,
                        "2026-12-16.1",
                        expected_current="2026-12-16.2",
                        catalog_root=REPO_ROOT,
                    )
                    self.assertTrue(rb_ok["ok"])

                proc_ok = subprocess.run(
                    [sys.executable, "-B", "-m", "maps.pipeline", "cleanup", "--published-dir", str(pub), "--candidate-dir", str(cand), "--retain", "2", "--dry-run"],
                    cwd=str(REPO_ROOT),
                    env=env_with_restr,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
                self.assertTrue(json.loads(proc_ok.stdout)["ok"])
            finally:
                os.chmod(restr, 0o700)

    def test_iter4_nbo1_to_nbo4_defense_in_depth(self) -> None:
        """NBO-1..4: 0 S3 PUTs on invalid ETag in publish_candidate_s3; quadruple-fault NBO-2 fail-closed; NBO-3 non-list assets; NBO-4 doubled-auth/assign redaction."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # NBO-1 & NBO-2 (S3): verify 0 S3 PUTs on invalid ETag & quadruple-fault shared-asset-only active V1 fail-closed.
            s3, cfg = self._start_s3_pair(root)
            try:
                cand_store, pub_store = build_builder_s3_stores(cfg)
                m1 = _make_manifest(
                    edition="2026-01-01.1",
                    asset_id="basemap.shared",
                    filename="shared.pmtiles",
                    payload=self.pm1,
                )
                stage_candidate_s3(cand_store, build_id="nbo-ed1", manifest=m1, artifacts={"basemap.shared": self.pm1})
                publish_candidate_s3(cand_store, pub_store, build_id="nbo-ed1", edition="2026-01-01.1", catalog_root=REPO_ROOT)

                # Publish edition 2026-12-16.1 referencing ONLY the shared asset from 2026-01-01.1 (0 own keys under 2026-12-16.1).
                m2_shared_only = _make_manifest(
                    edition="2026-12-16.1",
                    asset_id="basemap.shared",
                    asset_edition="2026-01-01.1",
                    filename="shared.pmtiles",
                    payload=self.pm1,
                )
                stage_candidate_s3(
                    cand_store,
                    build_id="nbo-ed2",
                    manifest=m2_shared_only,
                    artifacts={"basemap.shared": self.pm1},
                )
                publish_candidate_s3(
                    cand_store,
                    pub_store,
                    build_id="nbo-ed2",
                    edition="2026-12-16.1",
                    catalog_root=REPO_ROOT,
                )

                # NBO-1: Invalid ETag at Gate 6 rejects with missing_current_etag and ZERO S3 PUTs!
                m3 = _make_manifest(edition="2026-12-16.2", payload=self.pm3)
                stage_candidate_s3(cand_store, build_id="nbo-et", manifest=m3, artifacts={"nautical.chart": self.pm3})
                cur_doc_s3 = json.loads(pub_store.get_object("manifests/current.json").body.decode("utf-8"))
                for bad_etag in (None, "", '""', '"   "', "*", 'W/"weak123"'):
                    with self.subTest(nbo1_bad_etag=bad_etag):
                        put_calls: list[str] = []
                        orig_put = pub_store.put_object

                        def _spy_put(key: str, *args: Any, **kwargs: Any):
                            put_calls.append(key)
                            return orig_put(key, *args, **kwargs)

                        with mock.patch("maps.pipeline.publish.read_current_pointer_s3", return_value=(cur_doc_s3, bad_etag)):
                            with mock.patch.object(pub_store, "put_object", side_effect=_spy_put):
                                with self.assertRaises(PipelineRejectionError) as ctx_nbo1:
                                    publish_candidate_s3(
                                        cand_store,
                                        pub_store,
                                        build_id="nbo-et",
                                        edition="2026-12-16.2",
                                        catalog_root=REPO_ROOT,
                                    )
                        self.assertEqual(ctx_nbo1.exception.code, "missing_current_etag")
                        self.assertEqual(put_calls, [], f"Expected 0 S3 PUTs on invalid ETag {bad_etag!r}, saw {put_calls}")

                # NBO-2 (S3): Quadruple fault — delete BOTH manifest.json AND history/<active>.json on shared-asset-only active V1 edition.
                raw_pub = pub_store._backend  # noqa: SLF001
                raw_pub.delete_object("manifests/2026-12-16.1/manifest.json")
                raw_pub.delete_object("manifests/history/2026-12-16.1.json")
                _, pub_ret_store = build_builder_s3_stores(cfg, allow_retention_delete=True)
                with self.assertRaises(PipelineRejectionError) as ctx_nbo2_s3:
                    apply_retention_s3(pub_ret_store, retain=1, dry_run=False)
                self.assertEqual(ctx_nbo2_s3.exception.code, "unreadable_retained_manifest")
                self.assertEqual(
                    pub_ret_store.head_object("editions/basemap.shared/2026-01-01.1/shared.pmtiles").size,
                    len(self.pm1),
                )
            finally:
                s3.stop()

            # NBO-2 (Local): Quadruple fault — shared-asset-only active V1 edition with manifest, verification, dir, AND history deleted.
            cand_loc = root / "nbo2_cand"
            pub_loc = root / "nbo2_pub"
            stage_candidate(cand_loc, manifest=m1, artifacts={"basemap.shared": self.pm1}, build_id="l1")
            publish_edition(cand_loc, pub_loc, edition="2026-01-01.1", build_id="l1", catalog_root=REPO_ROOT)
            stage_candidate(cand_loc, manifest=m2_shared_only, artifacts={"basemap.shared": self.pm1}, build_id="l2")
            publish_edition(cand_loc, pub_loc, edition="2026-12-16.1", build_id="l2", catalog_root=REPO_ROOT)
            (pub_loc / "manifests" / "2026-12-16.1" / "manifest.json").unlink()
            (pub_loc / "manifests" / "2026-12-16.1" / "verification.json").unlink()
            (pub_loc / "manifests" / "2026-12-16.1").rmdir()
            (pub_loc / "manifests" / "history" / "2026-12-16.1.json").unlink()
            with self.assertRaises(PipelineRejectionError) as ctx_nbo2_loc:
                apply_retention(pub_loc, retain=1, dry_run=False)
            self.assertEqual(ctx_nbo2_loc.exception.code, "unreadable_retained_manifest")
            self.assertTrue(
                (pub_loc / "editions" / "basemap.shared" / "2026-01-01.1" / "shared.pmtiles").is_file()
            )

            # NBO-3: verify_published(catalog_root=None) with "assets": null or 123 fails cleanly (no TypeError).
            for bad_assets in (None, 123, "not-a-list", {}):
                with self.subTest(nbo3_assets=bad_assets):
                    pub_nbo3 = root / f"pub_nbo3_{type(bad_assets).__name__}"
                    pub_nbo3.mkdir()
                    _seed_local_published(pub_nbo3, edition="2026-12-16.1", payload=self.pm1, set_current=True)
                    m_bad_bytes = json.dumps({"edition": "2026-12-16.1", "assets": bad_assets}).encode("utf-8")
                    (pub_nbo3 / "manifests" / "2026-12-16.1" / "manifest.json").write_bytes(m_bad_bytes)
                    ptr_path = pub_nbo3 / "manifests" / "current.json"
                    ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
                    ptr["manifest_sha256"] = sha256_hex(m_bad_bytes)
                    ptr_path.write_text(json.dumps(ptr, indent=2) + "\n", encoding="utf-8")
                    rep_nbo3 = verify_published(published_dir=pub_nbo3, catalog_root=None)
                    self.assertFalse(rep_nbo3["ok"])
                    self.assertFalse(rep_nbo3["checks"]["edition_manifest"]["ok"])
                    self.assertTrue(any("assets" in f.get("error", "") for f in rep_nbo3["failures"]))

        # NBO-4: Malformed "Authorization: bearer Bearer <tok>" & "token=Bearer <tok>" redact cleanly without mangling JSON.
        tok = "SECRET_VALUE_987654321"
        for raw, expected_absent in (
            (f"Authorization: bearer Bearer {tok}", tok),
            (f"Authorization: bearer BEARER Bearer {tok}", tok),
            (f"Authorization: Basic Basic {tok}", tok),
            (f"token=Bearer {tok}", tok),
            (f"token=bearer Bearer {tok}", tok),
            (f"api_key: Basic {tok}", tok),
        ):
            with self.subTest(nbo4_raw=raw):
                scrubbed = redact_pipeline_text(raw)
                self.assertNotIn(expected_absent, scrubbed)
                self.assertIn("[REDACTED]", scrubbed)
        # Ensure normal JSON array string containing Authorization header stays valid JSON (no extra ']').
        scrubbed_json = redact_pipeline_text(f'["Authorization: Bearer {tok}"]')
        self.assertNotIn(tok, scrubbed_json)
        self.assertEqual(json.loads(scrubbed_json), ["Authorization: [REDACTED]"])

    # ------------------------------------------------------------------
    # Iteration 5 Final Surgical Remediation Regressions (B-W4-1..2, NB-W4-1/3/4)
    # ------------------------------------------------------------------

    def test_iter5_b_w4_1_verify_published_rejects_empty_and_non_object_assets_local_s3_http(self) -> None:
        """B-W4-1: verify_published(catalog_root=None) rejects [123], ['bad'], [None], [valid, 123], [{}], and [] across Local, S3, and HTTP."""
        from maps.storage.fs_store import FilesystemObjectStore
        from maps.storage.store import ScopedObjectStore

        ed = "2026-12-16.1"
        valid_manifest = _make_manifest(edition=ed, payload=self.pm1)
        valid_asset = valid_manifest["assets"][0]
        corrupt_asset_cases: list[tuple[str, list[Any]]] = [
            ("int_item", [123]),
            ("str_item", ["bad"]),
            ("null_item", [None]),
            ("mixed_valid_and_int", [valid_asset, 123]),
            ("empty_list", []),
            ("empty_object_missing_delivery_mode", [{}]),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Local + real MapsDeliveryHTTPServer (HTTP)
            pub_loc = root / "pub_loc"
            pub_loc.mkdir()
            _seed_local_published(pub_loc, edition=ed, payload=self.pm1, set_current=True)
            fs_store = FilesystemObjectStore(pub_loc, zone=BucketZone.PUBLISHED)
            deliv_store = ScopedObjectStore(fs_store, role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED)
            d_cfg = DeliveryConfig(env="development", host="127.0.0.1", port=8080, allowed_origins=(ALLOWED_ORIGIN,))
            srv = create_server(MapsDeliveryApp(deliv_store, d_cfg), host="127.0.0.1", port=0)
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                # Baseline valid manifest passes both Local and HTTP with catalog_root=None.
                self.assertTrue(verify_published(published_dir=pub_loc, catalog_root=None)["ok"])
                self.assertTrue(verify_published(base_url=srv.base_url, catalog_root=None)["ok"])

                for case_name, bad_assets in corrupt_asset_cases:
                    with self.subTest(mode="local_and_http", case=case_name):
                        m_doc = {
                            "schema_version": 1,
                            "manifest_id": "provincetown-maps-corrupt",
                            "edition": ed,
                            "published_at": "2026-12-16T00:00:00Z",
                            "assets": bad_assets,
                        }
                        m_bytes = (json.dumps(m_doc) + "\n").encode("utf-8")
                        (pub_loc / "manifests" / ed / "manifest.json").write_bytes(m_bytes)
                        write_current_pointer_local(
                            pub_loc, build_current_pointer(ed, manifest_sha256=sha256_hex(m_bytes))
                        )

                        rep_local = verify_published(published_dir=pub_loc, catalog_root=None)
                        self.assertFalse(rep_local["ok"], f"Local false-green for {case_name}: {rep_local}")
                        self.assertFalse(rep_local["checks"]["edition_manifest"]["ok"])
                        self.assertGreater(rep_local["failure_count"], 0)

                        rep_http = verify_published(base_url=srv.base_url, catalog_root=None)
                        self.assertFalse(rep_http["ok"], f"HTTP false-green for {case_name}: {rep_http}")
                        self.assertFalse(rep_http["checks"]["edition_manifest"]["ok"])
                        self.assertGreater(rep_http["failure_count"], 0)
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=5.0)

            # 2. Real LocalS3V4Server (S3)
            s3, cfg = self._start_s3_pair(root / "s3_env")
            try:
                cand_store, pub_store = build_builder_s3_stores(cfg)
                stage_candidate_s3(cand_store, build_id="bw41-init", manifest=valid_manifest, artifacts={"nautical.chart": self.pm1})
                publish_candidate_s3(cand_store, pub_store, build_id="bw41-init", edition=ed, catalog_root=REPO_ROOT)
                raw_pub = pub_store._backend  # noqa: SLF001

                for case_name, bad_assets in corrupt_asset_cases:
                    with self.subTest(mode="s3", case=case_name):
                        m_doc = {
                            "schema_version": 1,
                            "manifest_id": "provincetown-maps-corrupt",
                            "edition": ed,
                            "published_at": "2026-12-16T00:00:00Z",
                            "assets": bad_assets,
                        }
                        m_bytes = (json.dumps(m_doc) + "\n").encode("utf-8")
                        raw_pub.put_object(
                            f"manifests/{ed}/manifest.json",
                            m_bytes,
                            content_type="application/json",
                        )
                        ptr_bytes = (
                            json.dumps(build_current_pointer(ed, manifest_sha256=sha256_hex(m_bytes))) + "\n"
                        ).encode("utf-8")
                        raw_pub.put_object(
                            "manifests/current.json",
                            ptr_bytes,
                            content_type="application/json",
                        )
                        rep_s3 = verify_published(published_store=pub_store, catalog_root=None)
                        self.assertFalse(rep_s3["ok"], f"S3 false-green for {case_name}: {rep_s3}")
                        self.assertFalse(rep_s3["checks"]["edition_manifest"]["ok"])
                        self.assertGreater(rep_s3["failure_count"], 0)
            finally:
                s3.stop()

    def test_iter5_b_w4_2_medium_depth_json_recursion_guard_across_all_entrypoints(self) -> None:
        """B-W4-2: depth=1200..2000 nested JSON never causes uncaught RecursionError across any pipeline entrypoint, check_pierkeeper_runtime_urls, or redact_obj."""
        # 1. Iterative assert_max_json_depth boundary checks (depth 64 ok, depth 65 & 5000 rejected).
        ok_nested: Any = 1
        for _ in range(MAX_JSON_NESTING_DEPTH):
            ok_nested = [ok_nested]
        assert_max_json_depth(ok_nested, max_depth=MAX_JSON_NESTING_DEPTH, source="ok")

        too_deep_65: Any = [ok_nested]
        with self.assertRaises(PipelineRejectionError) as ctx_d65:
            assert_max_json_depth(too_deep_65, max_depth=MAX_JSON_NESTING_DEPTH, source="d65")
        self.assertEqual(ctx_d65.exception.code, "invalid_manifest")

        # 2. Iterative check_pierkeeper_runtime_urls at depth=2000 (benign passes, forbidden caught).
        p_tok = "pier"
        k_tok = "keeper"
        deep_benign: Any = "https://maps.provincetown-ma.gov/v1/maps/editions/a/2026-12-16.1/a.pmtiles"
        deep_forbidden: Any = f"https://{p_tok}{k_tok}.provincetown-ma.gov/api/tiles"
        for _ in range(2000):
            deep_benign = {"k": [deep_benign]}
            deep_forbidden = {"k": [deep_forbidden]}
        check_pierkeeper_runtime_urls({"edition": "2026-12-20.1", "extra": deep_benign})
        with self.assertRaises(PipelineRejectionError) as ctx_pk_deep:
            check_pierkeeper_runtime_urls({"edition": "2026-12-20.1", "extra": deep_forbidden})
        self.assertEqual(ctx_pk_deep.exception.code, "pierkeeper_runtime_url")

        # 3. Iterative redact_obj at depth=2000 redacts deep sensitive keys & Bearer secrets cleanly.
        deep_secret = "SUPER_DEEP_SECRET_2000"
        deep_obj: Any = {
            "apiKey": deep_secret,
            "note": f"Authorization: Bearer {deep_secret}",
            "safe": "visible",
        }
        for _ in range(2000):
            deep_obj = {"wrap": [deep_obj]}
        redacted_deep = redact_obj(deep_obj)
        cursor = redacted_deep
        for _ in range(2000):
            cursor = cursor["wrap"][0]
        self.assertEqual(cursor["apiKey"], "[REDACTED]")
        self.assertNotIn(deep_secret, cursor["note"])
        self.assertEqual(cursor["safe"], "visible")

        # Build both depth=1200 array manifest (chal1 repro) and depth=1500 dict manifest (chal2 repro).
        arr_1200_str = (
            '{"edition":"2026-12-20.1","assets":[{"id":"x"}],"x":'
            + ("[" * 1200)
            + '"v"'
            + ("]" * 1200)
            + "}\n"
        )
        dict_1500_str = (
            '{"schema_version":1,"edition":"2026-12-16.1","assets":[],"extra":'
            + ('{"k":' * 1500)
            + "1"
            + ("}" * 1500)
            + "}\n"
        )
        arr_1200_obj = json.loads(arr_1200_str)
        dict_1500_obj = json.loads(dict_1500_str)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cand = root / "cand"
            pub = root / "pub"
            cand.mkdir()
            pub.mkdir()

            mp_arr = cand / "arr1200.json"
            mp_arr.write_text(arr_1200_str, encoding="utf-8")
            mp_dict = cand / "dict1500.json"
            mp_dict.write_text(dict_1500_str, encoding="utf-8")

            # 4. stage_candidate & publish_edition (file path and dict) reject cleanly with invalid_manifest.
            for fn_name, call in (
                ("stage_path_1200", lambda: stage_candidate(cand, manifest_path=mp_arr)),
                ("stage_dict_1500", lambda: stage_candidate(cand, manifest=dict_1500_obj)),
                ("publish_path_1200", lambda: publish_edition(cand, pub, manifest_path=mp_arr, catalog_root=REPO_ROOT)),
                ("publish_dict_1500", lambda: publish_edition(cand, pub, manifest=dict_1500_obj, catalog_root=REPO_ROOT)),
            ):
                with self.subTest(entrypoint=fn_name):
                    with self.assertRaises(PipelineRejectionError) as ctx_ep:
                        call()
                    self.assertEqual(ctx_ep.exception.code, "invalid_manifest")

            # 5. verify_published(catalog_root=REPO_ROOT) & run_pipeline_monitor(catalog_root=REPO_ROOT)
            # handle depth=1500 published manifest cleanly and dispatch critical alert webhook!
            pub_mon = root / "pub_mon"
            pub_mon.mkdir()
            ed1 = "2026-12-16.1"
            mb_1500 = dict_1500_str.encode("utf-8")
            (pub_mon / "manifests" / ed1).mkdir(parents=True)
            (pub_mon / "manifests" / ed1 / "manifest.json").write_bytes(mb_1500)
            write_current_pointer_local(
                pub_mon, build_current_pointer(ed1, manifest_sha256=sha256_hex(mb_1500))
            )
            ver_rep = verify_published(published_dir=pub_mon, catalog_root=REPO_ROOT)
            self.assertFalse(ver_rep["ok"])
            self.assertGreater(ver_rep["failure_count"], 0)

            with _CaptureWebhookServer() as hook:
                mon_rep = run_pipeline_monitor(
                    published_dir=pub_mon,
                    catalog_root=REPO_ROOT,
                    webhook_url=hook.url,
                    allow_insecure_loopback_webhook=True,
                )
                self.assertFalse(mon_rep["ok"])
                self.assertEqual(mon_rep["severity"], "critical")
                self.assertTrue(mon_rep["webhook"]["dispatched"])
                self.assertEqual(len(hook.received), 1)

            # 6. rollback_edition & apply_retention reject depth=1500 local manifests cleanly.
            pub_rb = root / "pub_rb"
            pub_rb.mkdir()
            _seed_local_published(pub_rb, edition="2026-12-16.1", payload=self.pm1, set_current=True)
            _seed_local_published(
                pub_rb,
                edition="2026-12-16.2",
                payload=self.pm2,
                set_current=True,
                previous_edition="2026-12-16.1",
            )
            (pub_rb / "manifests" / "2026-12-16.1" / "manifest.json").write_bytes(mb_1500)
            with self.assertRaises(PipelineRejectionError) as ctx_rb_loc:
                rollback_edition(
                    pub_rb,
                    "2026-12-16.1",
                    expected_current="2026-12-16.2",
                    catalog_root=REPO_ROOT,
                )
            self.assertEqual(ctx_rb_loc.exception.code, "rollback_invalid_manifest")

            with self.assertRaises(PipelineRejectionError) as ctx_ret_loc:
                apply_retention(pub_rb, retain=2, dry_run=False)
            self.assertEqual(ctx_ret_loc.exception.code, "unreadable_retained_manifest")

            # 7. S3 entrypoints: stage_candidate_s3, publish_candidate_s3, S3 run_worker_build (writing failure-report.json!),
            # rollback_published_s3, apply_retention_s3, and verify_published(published_store=...).
            s3, cfg = self._start_s3_pair(root / "s3_env")
            try:
                cand_store, pub_store = build_builder_s3_stores(cfg, allow_retention_delete=True)
                with self.assertRaises(PipelineRejectionError) as ctx_s3_stage:
                    stage_candidate_s3(cand_store, build_id="b-s3-deep", manifest=arr_1200_obj)
                self.assertEqual(ctx_s3_stage.exception.code, "invalid_manifest")

                # Upload deep manifest directly to map-candidates & verify publish_candidate_s3 rejects cleanly.
                cand_store.put_object(
                    "builds/b-s3-raw/manifests/2026-12-20.1/manifest.json",
                    arr_1200_str.encode("utf-8"),
                    content_type="application/json",
                )
                with self.assertRaises(PipelineRejectionError) as ctx_s3_pub:
                    publish_candidate_s3(
                        cand_store,
                        pub_store,
                        build_id="b-s3-raw",
                        edition="2026-12-20.1",
                        catalog_root=REPO_ROOT,
                    )
                self.assertEqual(ctx_s3_pub.exception.code, "invalid_manifest")

                # S3 run_worker_build MUST reject cleanly AND write builds/b-arr-s3/reports/failure-report.json!
                log_buf = io.StringIO()
                with self.assertRaises(PipelineRejectionError) as ctx_s3_wrk:
                    run_worker_build(
                        cfg,
                        build_id="b-arr-s3",
                        manifest_path=mp_arr,
                        log_stream=log_buf,
                    )
                self.assertEqual(ctx_s3_wrk.exception.code, "invalid_manifest")
                fail_rep_raw = cand_store.get_object("builds/b-arr-s3/reports/failure-report.json").body
                fail_rep = json.loads(fail_rep_raw.decode("utf-8"))
                self.assertFalse(fail_rep["ok"])
                self.assertEqual(fail_rep["rejection"]["code"], "invalid_manifest")
                self.assertIn("worker_build_rejected", log_buf.getvalue())

                # S3 rollback_published_s3, verify_published, and apply_retention_s3 on depth=1500 manifest.
                m_ok1 = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
                m_ok2 = _make_manifest(edition="2026-12-16.2", payload=self.pm2)
                stage_candidate_s3(cand_store, build_id="ok1", manifest=m_ok1, artifacts={"nautical.chart": self.pm1})
                publish_candidate_s3(cand_store, pub_store, build_id="ok1", edition="2026-12-16.1", catalog_root=REPO_ROOT)
                stage_candidate_s3(cand_store, build_id="ok2", manifest=m_ok2, artifacts={"nautical.chart": self.pm2})
                publish_candidate_s3(cand_store, pub_store, build_id="ok2", edition="2026-12-16.2", catalog_root=REPO_ROOT)
                raw_pub = pub_store._backend  # noqa: SLF001
                raw_pub.put_object(
                    "manifests/2026-12-16.1/manifest.json",
                    mb_1500,
                    content_type="application/json",
                )
                with self.assertRaises(PipelineRejectionError) as ctx_rb_s3:
                    rollback_published_s3(
                        pub_store,
                        "2026-12-16.1",
                        expected_current="2026-12-16.2",
                        catalog_root=REPO_ROOT,
                    )
                self.assertEqual(ctx_rb_s3.exception.code, "rollback_invalid_manifest")

                with self.assertRaises(PipelineRejectionError) as ctx_ret_s3:
                    apply_retention_s3(pub_store, retain=2, dry_run=False)
                self.assertEqual(ctx_ret_s3.exception.code, "unreadable_retained_manifest")

                raw_pub.put_object(
                    "manifests/2026-12-16.2/manifest.json",
                    ('{"schema_version":1,"edition":"2026-12-16.2","assets":[],"extra":' + ('{"k":' * 1500) + '1' + ('}' * 1500) + '}\n').encode("utf-8"),
                    content_type="application/json",
                )
                ver_s3_rep = verify_published(published_store=pub_store, catalog_root=REPO_ROOT)
                self.assertFalse(ver_s3_rep["ok"])
                self.assertGreater(ver_s3_rep["failure_count"], 0)
            finally:
                s3.stop()

        # 8. _railway_graphql rejects depth=1500 JSON cleanly as PipelineConfigError(code="railway_graphql_error").
        deep_gql_body = ('{"data":' + ('{"k":' * 1500) + "1" + ("}" * 1500) + "}").encode("utf-8")

        class _FakeResp:
            status = 200

            def read(self) -> bytes:
                return deep_gql_body

            def close(self) -> None:
                pass

        class _FakeConn:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def request(self, *args: Any, **kwargs: Any) -> None:
                pass

            def getresponse(self) -> _FakeResp:
                return _FakeResp()

            def close(self) -> None:
                pass

        with mock.patch("http.client.HTTPSConnection", _FakeConn):
            with self.assertRaises(PipelineConfigError) as ctx_gql:
                _railway_graphql("query { ping }", {}, api_token="FAKE_TOKEN_123456")
            self.assertEqual(ctx_gql.exception.code, "railway_graphql_error")

    def test_iter5_nb_w4_1_cross_delimiter_benign_urls_and_bypasses(self) -> None:
        """NB-W4-1: Benign URLs with 'pier' before '?'/'#' and 'keeper' after produce 0 false positives while bypasses stay blocked."""
        p_tok = "pier"
        k_tok = "keeper"
        benign_urls = [
            f"https://tiles.example.org/macmillan-{p_tok}?{k_tok}=harbormaster",
            f"https://tiles.example.org/macmillan-{p_tok}#{k_tok}",
            f"https://tiles.example.org/tiles?site={p_tok}#{k_tok}",
        ]
        for ok_url in benign_urls:
            with self.subTest(benign_url=ok_url):
                m_ok = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
                m_ok["assets"][0]["rights"]["terms_url"] = ok_url
                check_pierkeeper_runtime_urls(m_ok)

        # Confirm Wave 3 B-R7-1 %20 / {z} / _xn-- bypasses remain 100% blocked.
        pct_p = "%70ier" + k_tok
        coord_z = f"https://tiles.example.org/%{{z}}0ier{k_tok}/{{z}}/{{x}}/{{y}}.pbf"
        for bad_url in (
            f"https://tiles.example.org/a%20b/{pct_p}",
            coord_z,
            "https://tiles.example.org/proxy_xn--ierkeeper-k3h/tiles",
        ):
            with self.subTest(blocked_url=bad_url):
                m_bad = _make_manifest(edition="2026-12-16.1", payload=self.pm1)
                m_bad["assets"][0]["rights"]["terms_url"] = bad_url
                with self.assertRaises(PipelineRejectionError) as ctx_bad:
                    check_pierkeeper_runtime_urls(m_bad)
                self.assertEqual(ctx_bad.exception.code, "pierkeeper_runtime_url")

    def test_iter5_nb_w4_3_retention_and_accounting_prune_nested_restricted_subdir(self) -> None:
        """NB-W4-3: apply_retention and read_local_directory_bytes never descend into or delete inside a nested MAPS_RESTRICTED_DIR."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pub = root / "pub"
            cand = root / "cand"
            pub.mkdir()
            cand.mkdir()
            _seed_local_published(pub, edition="2026-12-16.1", payload=self.pm1, set_current=True)

            # Inverted misconfiguration: MAPS_RESTRICTED_DIR nested inside candidate_dir/builds/nested_restricted.
            nested_restr = cand / "builds" / "nested_restricted"
            nested_restr.mkdir(parents=True)
            victim = nested_restr / "restricted_survey.xyz"
            victim.write_bytes(b"PROTECTED_SURVEY_BYTES_1234567890")

            # Sibling expired build MUST still be pruned cleanly!
            stale_sibling = cand / "builds" / "expired-build-01" / "old.pmtiles"
            stale_sibling.parent.mkdir(parents=True)
            stale_sibling.write_bytes(b"STALE_CANDIDATE_DATA")

            old_ts = time.time() - 30 * 86400
            os.utime(victim, (old_ts, old_ts))
            os.utime(stale_sibling, (old_ts, old_ts))

            with mock.patch.dict(os.environ, {"MAPS_RESTRICTED_DIR": str(nested_restr)}):
                # read_local_directory_bytes excludes nested_restricted bytes.
                cand_bytes = read_local_directory_bytes(cand)
                self.assertEqual(cand_bytes, len(b"STALE_CANDIDATE_DATA"))

                res = apply_retention(pub, candidate_dir=cand, retain=2, candidate_expiry_days=14, dry_run=False)
                self.assertTrue(res["ok"])
                self.assertTrue(victim.is_file(), "Nested restricted file MUST remain untouched")
                self.assertEqual(victim.read_bytes(), b"PROTECTED_SURVEY_BYTES_1234567890")
                self.assertFalse(stale_sibling.exists(), "Sibling expired build MUST be pruned")
                self.assertIn("builds/expired-build-01/old.pmtiles", res["deleted_candidate_keys"])
                self.assertNotIn("builds/nested_restricted/restricted_survey.xyz", res["deleted_candidate_keys"])

    def test_iter5_nb_w4_4_nbo_w4_redaction_single_bracket_idempotent_and_camelcase_raw(self) -> None:
        """NB-W4-4 / NBO-W4-1..2: Clean single-bracket redaction on token=Bearer, valid JSON, idempotency, and raw camelCase key parity."""
        secret = "Secret123456"
        # 1. Exact single ']' (no double ']]') on token=Bearer / password=Basic and valid JSON arrays.
        self.assertEqual(redact_pipeline_text(f"token=Bearer {secret}"), "token=[REDACTED]")
        self.assertEqual(redact_pipeline_text(f"password=Basic {secret}"), "password=[REDACTED]")
        json_tok = redact_pipeline_text(f'["token=Bearer {secret}"]')
        self.assertEqual(json_tok, '["token=[REDACTED]"]')
        self.assertEqual(json.loads(json_tok), ["token=[REDACTED]"])
        # Idempotency: calling redact_pipeline_text twice does not add trailing ']'.
        self.assertEqual(
            redact_pipeline_text(redact_pipeline_text(f"token=Bearer {secret}")),
            "token=[REDACTED]",
        )

        # 2. Raw unstructured camelCase/kebab-case sensitive key parity (including short Bearer values).
        for raw, leaked in (
            ("apiKey=RAWVALUE123", "RAWVALUE123"),
            ("apiKey=Bearer pw12", "pw12"),
            ("accessKey=RAWVALUE123", "RAWVALUE123"),
            ("accessKeyId=RAWVALUE123", "RAWVALUE123"),
            ("secretKey=RAWVALUE123", "RAWVALUE123"),
            ("secretAccessKey=RAWVALUE123", "RAWVALUE123"),
            ("x-api-key: RAWVALUE123", "RAWVALUE123"),
        ):
            with self.subTest(raw_camel=raw):
                out = redact_pipeline_text(raw)
                self.assertNotIn(leaked, out)
                self.assertIn("[REDACTED]", out)
                self.assertNotIn("]]", out)

        # 3. Non-sensitive operational keys remain preserved verbatim.
        self.assertEqual(redact_pipeline_text("storageKey=abc manifestKey=def manifestSha256=deadbeef"), "storageKey=abc manifestKey=def manifestSha256=deadbeef")
        structured = redact_obj(
            {
                "storageKey": "abc",
                "manifestKey": "def",
                "continuationToken": "next-page-9",
                "manifestSha256": "0" * 64,
                "apiKey": "RAWVALUE123",
            }
        )
        self.assertEqual(structured["storageKey"], "abc")
        self.assertEqual(structured["manifestKey"], "def")
        self.assertEqual(structured["continuationToken"], "next-page-9")
        self.assertEqual(structured["manifestSha256"], "0" * 64)
        self.assertEqual(structured["apiKey"], "[REDACTED]")


if __name__ == "__main__":
    unittest.main()
