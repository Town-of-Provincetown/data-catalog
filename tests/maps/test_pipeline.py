"""Comprehensive unit and LocalS3V4Server + MapsDeliveryHTTPServer integration tests for #192."""

from __future__ import annotations

import copy
import hashlib
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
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
from maps.pipeline.io import (
    build_builder_s3_stores,
    build_current_pointer,
    build_monitor_s3_store,
    build_verification_record,
    write_current_pointer_local,
    write_verification_records_local,
)
from maps.server.app import MapsDeliveryApp
from maps.server.config import DeliveryConfig
from maps.server.http_server import create_server
from maps.server.pmtiles import (
    PMTilesHeader,
    build_provincetown_fixture_pmtiles,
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
        self.assertIn("import jsonschema, pyproj, rfc3339_validator", df_pipe)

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

        # Railway IaC isolation checks.
        iac_text = (REPO_ROOT / "deploy" / "railway" / "maps" / ".railway" / "railway.ts").read_text(encoding="utf-8")
        self.assertIn('export const partial = "maps";', iac_text)
        self.assertIn('group("Map Automation", [mapsBuilder, mapsMonitor])', iac_text)
        self.assertIn('MAPS_S3_UPLOAD_TIMEOUT_SECONDS: "300"', iac_text)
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


if __name__ == "__main__":
    unittest.main()
