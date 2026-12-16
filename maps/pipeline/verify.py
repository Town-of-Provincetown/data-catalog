"""Post-publish verification probes, release telemetry, and Railway monthly cost projection."""

from __future__ import annotations

import http.client
import json
import ssl
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from maps.manifest import ManifestLoadError, parse_json_strict
from maps.pipeline.config import (
    DEFAULT_ORIGIN,
    parse_non_negative_finite_float,
    parse_positive_finite_float,
)
from maps.pipeline.errors import PipelineRejectionError, redact_obj, redact_pipeline_text
from maps.pipeline.io import (
    assert_max_json_depth,
    ensure_safe_directory,
    hash_local_file_safe,
    is_pmtiles_asset,
    read_bytes_safe,
    read_current_pointer_local,
    read_current_pointer_s3,
    read_local_directory_bytes,
    read_s3_bucket_bytes,
    reject_if_restricted_path,
    resolve_hosted_asset_storage_key,
    utc_now_iso,
    verify_pmtiles_v3_local_file,
    verify_pmtiles_v3_s3_object,
)
from maps.pipeline.publish import check_pierkeeper_runtime_urls, validate_manifest_with_catalog
from maps.server.pmtiles import (
    ROOT_DIRECTORY_PROBE_BYTES,
    PMTilesError,
    PMTilesHeader,
    PMTilesHttpReader,
)
from maps.storage.cost import (
    BYTES_PER_GB,
    CostScenario,
    RailwayPricingRates,
    estimate_monthly_cost,
    fixture_cost_report,
)
from maps.storage.errors import ObjectNotFoundError, StorageError
from maps.storage.keys import BucketZone, published_manifest_key, validate_edition
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import ObjectStore, ScopedObjectStore


def _http_request(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout_seconds: float = 30.0,
) -> tuple[int, dict[str, str], bytes]:
    parsed = urlsplit(base_url.rstrip("/"))
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PipelineRejectionError(
            f"Invalid delivery base URL: {base_url!r}",
            code="invalid_base_url",
        )
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    prefix = parsed.path.rstrip("/")
    target = f"{prefix}{path}" if path.startswith("/") else f"{prefix}/{path}"
    req_headers: dict[str, str] = {"Connection": "close"}
    if headers:
        req_headers.update(headers)

    conn: http.client.HTTPConnection
    if parsed.scheme == "https":
        conn = http.client.HTTPSConnection(
            host,
            port,
            timeout=float(timeout_seconds),
            context=ssl.create_default_context(),
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=float(timeout_seconds))

    try:
        conn.request(method, target, headers=req_headers)
        resp = conn.getresponse()
        try:
            body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
        finally:
            resp.close()
    finally:
        conn.close()
    return status, resp_headers, body


def _normalize_manifest_http_path(pointer_doc: Mapping[str, Any], edition: str) -> str:
    raw = pointer_doc.get("manifest_path") or pointer_doc.get("manifest_key")
    if isinstance(raw, str) and raw.strip():
        candidate = raw.strip()
        if candidate.startswith(("http://", "https://")):
            candidate = urlsplit(candidate).path
        if candidate.startswith("/v1/maps/"):
            return candidate
        if candidate.startswith("v1/maps/"):
            return "/" + candidate
        if candidate.startswith("/manifests/"):
            return "/v1/maps" + candidate
        return f"/v1/maps/{candidate.lstrip('/')}"
    return f"/v1/maps/manifests/{edition}/manifest.json"


def collect_release_metrics(
    *,
    edition: str | None = None,
    asset_sizes_bytes: Mapping[str, int] | None = None,
    storage_bytes_by_zone: Mapping[str, int] | None = None,
    uploaded_bytes: int = 0,
    verified_bytes: int = 0,
    served_bytes: int = 0,
    build_duration_s: float = 0.0,
    verify_duration_s: float = 0.0,
    failures: list[dict[str, Any]] | None = None,
    monthly_sessions: int = 10_000,
    mb_per_session_range: float = 2.5,
    mb_per_session_full: float = 334.0,
    builder_upload_gb_month: float | None = None,
    rates: RailwayPricingRates = RailwayPricingRates(),
) -> dict[str, Any]:
    """Compute standardized build/verification/size/transfer/cost telemetry using maps.storage.cost."""
    sizes_clean = {str(k): max(0, int(v)) for k, v in (asset_sizes_bytes or {}).items()}
    total_size_bytes = sum(sizes_clean.values())

    zones_clean: dict[str, int] = {
        BucketZone.PUBLISHED.value: 0,
        BucketZone.CANDIDATES.value: 0,
        BucketZone.RESTRICTED.value: 0,
    }
    if storage_bytes_by_zone:
        for zone_name, byte_val in storage_bytes_by_zone.items():
            zones_clean[str(zone_name)] = max(0, int(byte_val))
    if zones_clean[BucketZone.PUBLISHED.value] == 0 and total_size_bytes > 0:
        zones_clean[BucketZone.PUBLISHED.value] = total_size_bytes

    up_b = max(0, int(uploaded_bytes))
    ver_b = max(0, int(verified_bytes))
    srv_b = max(0, int(served_bytes))
    transfer_bytes = up_b + ver_b + srv_b

    pub_gb = zones_clean[BucketZone.PUBLISHED.value] / BYTES_PER_GB
    cand_gb = zones_clean[BucketZone.CANDIDATES.value] / BYTES_PER_GB
    restr_gb = zones_clean[BucketZone.RESTRICTED.value] / BYTES_PER_GB

    # Project monthly builder upload volume from measured bytes (30 daily runs/month) when not overridden.
    inferred_upload_gb = (
        builder_upload_gb_month
        if builder_upload_gb_month is not None
        else max((up_b * 30.0) / BYTES_PER_GB, (total_size_bytes * 4.0) / BYTES_PER_GB)
    )
    inferred_full_mb = max(mb_per_session_full, total_size_bytes / 1_000_000.0)

    scenario = CostScenario(
        name="measured_live_projection",
        description="Projected monthly Railway cost from measured V5 map storage and delivery transfer",
        published_storage_gb=pub_gb,
        candidate_storage_gb=cand_gb,
        restricted_storage_gb=restr_gb,
        monthly_sessions=max(0, int(monthly_sessions)),
        mb_per_session_range=max(0.0, float(mb_per_session_range)),
        mb_per_session_full=max(0.0, float(inferred_full_mb)),
        builder_upload_gb_month=max(0.0, float(inferred_upload_gb)),
    )
    monthly_est = estimate_monthly_cost(scenario, rates=rates)
    fixture_est = fixture_cost_report(
        zones_clean,
        uploaded_bytes=up_b,
        served_bytes=srv_b,
        rates=rates,
    )

    build_s = round(parse_non_negative_finite_float(build_duration_s, "build_duration_s"), 6)
    verify_s = round(parse_non_negative_finite_float(verify_duration_s, "verify_duration_s"), 6)
    duration_s = round(build_s + verify_s, 6)
    failure_list = list(failures or [])
    ok = len(failure_list) == 0

    return {
        "ok": ok,
        "passed": ok,
        "edition": edition,
        "verified_at": utc_now_iso(),
        "build_duration_s": build_s,
        "verify_duration_s": verify_s,
        "duration_s": duration_s,
        "failure_count": len(failure_list),
        "failures": redact_obj(failure_list),
        "asset_count": len(sizes_clean),
        "total_size_bytes": total_size_bytes,
        "asset_sizes_bytes": sizes_clean,
        "uploaded_bytes": up_b,
        "verified_bytes": ver_b,
        "served_bytes": srv_b,
        "transfer_bytes": transfer_bytes,
        "storage_bytes_by_zone": zones_clean,
        "projected_monthly_cost_usd": round(monthly_est.total_monthly_usd, 6),
        "projected_monthly_egress_gb": round(monthly_est.delivery_egress_gb_month, 6),
        "cost_breakdown": {
            "monthly_projection": monthly_est.to_dict(),
            "measured_fixture": fixture_est,
        },
    }


def verify_published(
    *,
    base_url: str | None = None,
    published_dir: Path | str | None = None,
    published_store: ScopedObjectStore | None = None,
    published_list_client: ObjectStore | None = None,
    candidates_store: ScopedObjectStore | None = None,
    candidate_dir: Path | str | None = None,
    edition: str | None = None,
    catalog_root: Path | str | None = None,
    origin: str = DEFAULT_ORIGIN,
    timeout_seconds: float = 30.0,
    build_duration_s: float = 0.0,
    uploaded_bytes: int = 0,
    served_bytes: int = 0,
    monthly_sessions: int = 10_000,
    mb_per_session_range: float = 2.5,
    restricted_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Verify published delivery & storage health and emit complete metrics & cost telemetry."""
    started = time.monotonic()
    reject_if_restricted_path(published_dir, restricted_dir, label="published_dir")
    reject_if_restricted_path(candidate_dir, restricted_dir, label="candidate_dir")
    timeout_val = parse_positive_finite_float(timeout_seconds, "timeout_seconds")
    build_dur_val = parse_non_negative_finite_float(build_duration_s, "build_duration_s")
    failures: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}
    asset_sizes_bytes: dict[str, int] = {}
    verified_bytes = 0
    measured_served_bytes = max(0, int(served_bytes))
    resolved_edition: str | None = validate_edition(edition) if edition is not None else None
    manifest_doc: dict[str, Any] | None = None
    pointer_doc: dict[str, Any] | None = None

    def _pointer_sha_mismatch(actual_sha: str) -> str | None:
        if not isinstance(pointer_doc, Mapping) or resolved_edition is None:
            return None
        if pointer_doc.get("edition") != resolved_edition:
            return None
        raw_ptr_sha = pointer_doc.get("manifest_sha256")
        if not isinstance(raw_ptr_sha, str) or not raw_ptr_sha.strip():
            return None
        expected_sha = raw_ptr_sha.strip().lower()
        if expected_sha != actual_sha.lower():
            return expected_sha
        return None

    pub_root: Path | None = (
        ensure_safe_directory(published_dir, label="published_dir", create=False)
        if published_dir is not None
        else None
    )
    if pub_root is not None:
        reject_if_restricted_path(pub_root, restricted_dir, label="published_dir")
    cand_root: Path | None = (
        ensure_safe_directory(candidate_dir, label="candidate_dir", create=False)
        if candidate_dir is not None and Path(candidate_dir).exists()
        else None
    )
    if cand_root is not None:
        reject_if_restricted_path(cand_root, restricted_dir, label="candidate_dir")

    # 1. Live HTTP delivery probes when base_url is provided.
    if base_url:
        try:
            st_h, _hdr_h, body_h = _http_request(
                base_url, "GET", "/healthz", headers={"Origin": origin}, timeout_seconds=timeout_val
            )
            verified_bytes += len(body_h)
            measured_served_bytes += len(body_h)
            parsed_h = json.loads(body_h.decode("utf-8")) if st_h == 200 else None
            if parsed_h is not None:
                assert_max_json_depth(parsed_h, source="/healthz", code="invalid_healthz")
            health_ok = st_h == 200 and isinstance(parsed_h, Mapping) and parsed_h.get("status") == "ok"
            checks["healthz"] = {"ok": health_ok, "status": st_h}
            if not health_ok:
                failures.append({"check": "healthz", "error": f"Unexpected /healthz HTTP {st_h}"})
        except Exception as exc:
            checks["healthz"] = {"ok": False, "error": redact_pipeline_text(str(exc))}
            failures.append(
                {"check": "healthz", "error": redact_pipeline_text(f"{type(exc).__name__}: {exc}")}
            )

        try:
            st_c, hdr_c, body_c = _http_request(
                base_url,
                "GET",
                "/v1/maps/manifests/current.json",
                headers={"Origin": origin},
                timeout_seconds=timeout_val,
            )
            verified_bytes += len(body_c)
            measured_served_bytes += len(body_c)
            if st_c != 200:
                failures.append(
                    {"check": "current_pointer", "error": f"GET current.json returned HTTP {st_c}"}
                )
                checks["current_pointer"] = {"ok": False, "status": st_c}
            else:
                parsed_c = parse_json_strict(body_c.decode("utf-8"), source="current.json")
                assert_max_json_depth(parsed_c, source="current.json", code="invalid_current_pointer")
                pointer_doc = parsed_c
                if not isinstance(pointer_doc, dict) or not pointer_doc.get("edition"):
                    failures.append(
                        {"check": "current_pointer", "error": "current.json missing edition"}
                    )
                    checks["current_pointer"] = {"ok": False, "status": st_c}
                else:
                    live_ed = validate_edition(str(pointer_doc["edition"]))
                    edition_mismatch = resolved_edition is not None and live_ed != resolved_edition
                    if edition_mismatch:
                        failures.append(
                            {
                                "check": "current_pointer",
                                "error": f"Active edition {live_ed!r} != expected {resolved_edition!r}",
                            }
                        )
                    else:
                        resolved_edition = live_ed
                    cc = hdr_c.get("cache-control", "").lower()
                    has_immutable = "immutable" in cc
                    if has_immutable:
                        failures.append(
                            {
                                "check": "current_pointer",
                                "error": "manifests/current.json must not set immutable Cache-Control",
                            }
                        )
                    checks["current_pointer"] = {
                        "ok": (not edition_mismatch and not has_immutable),
                        "status": st_c,
                        "edition": live_ed,
                        "etag": hdr_c.get("etag"),
                        "cache_control": cc,
                    }
        except Exception as exc:
            checks["current_pointer"] = {"ok": False, "error": redact_pipeline_text(str(exc))}
            failures.append(
                {
                    "check": "current_pointer",
                    "error": redact_pipeline_text(f"{type(exc).__name__}: {exc}"),
                }
            )

        if resolved_edition is not None:
            manifest_http_path = _normalize_manifest_http_path(pointer_doc or {}, resolved_edition)
            try:
                st_m, hdr_m, body_m = _http_request(
                    base_url,
                    "GET",
                    manifest_http_path,
                    headers={"Origin": origin},
                    timeout_seconds=timeout_val,
                )
                verified_bytes += len(body_m)
                measured_served_bytes += len(body_m)
                if st_m != 200:
                    failures.append(
                        {
                            "check": "edition_manifest",
                            "error": f"GET {manifest_http_path} returned HTTP {st_m}",
                        }
                    )
                    checks["edition_manifest"] = {"ok": False, "status": st_m}
                else:
                    parsed_m = parse_json_strict(body_m.decode("utf-8"), source=manifest_http_path)
                    assert_max_json_depth(parsed_m, source=manifest_http_path, code="invalid_manifest")
                    if not isinstance(parsed_m, dict) or parsed_m.get("edition") != resolved_edition:
                        checks["edition_manifest"] = {"ok": False, "status": st_m}
                        failures.append(
                            {
                                "check": "edition_manifest",
                                "error": "Edition manifest JSON invalid or edition mismatch",
                            }
                        )
                    else:
                        manifest_doc = parsed_m
                        actual_manifest_sha = sha256_hex(body_m)
                        mismatched_ptr_sha = _pointer_sha_mismatch(actual_manifest_sha)
                        if mismatched_ptr_sha is not None:
                            failures.append(
                                {
                                    "check": "edition_manifest",
                                    "error": (
                                        f"Edition manifest SHA-256 {actual_manifest_sha} != "
                                        f"current.json manifest_sha256 {mismatched_ptr_sha}"
                                    ),
                                }
                            )
                        checks["edition_manifest"] = {
                            "ok": mismatched_ptr_sha is None,
                            "status": st_m,
                            "edition": resolved_edition,
                            "manifest_sha256": actual_manifest_sha,
                            "etag": hdr_m.get("etag"),
                        }
            except Exception as exc:
                checks["edition_manifest"] = {"ok": False, "error": redact_pipeline_text(str(exc))}
                failures.append(
                    {
                        "check": "edition_manifest",
                        "error": redact_pipeline_text(f"{type(exc).__name__}: {exc}"),
                    }
                )

    # 2. Load pointer & manifest from local dir or S3 store if not already loaded via HTTP.
    if manifest_doc is None and pub_root is not None:
        try:
            if pointer_doc is None:
                pointer_doc = read_current_pointer_local(pub_root)
            if resolved_edition is None and pointer_doc and pointer_doc.get("edition"):
                resolved_edition = validate_edition(str(pointer_doc["edition"]))
            if resolved_edition is not None:
                mkey = published_manifest_key(resolved_edition)
                mbytes = read_bytes_safe(pub_root, mkey)
                verified_bytes += len(mbytes)
                parsed_local = parse_json_strict(mbytes.decode("utf-8"), source=mkey)
                assert_max_json_depth(parsed_local, source=mkey, code="invalid_manifest")
                if not isinstance(parsed_local, dict) or parsed_local.get("edition") != resolved_edition:
                    checks.setdefault(
                        "edition_manifest",
                        {"ok": False, "edition": resolved_edition},
                    )
                    failures.append(
                        {
                            "check": "edition_manifest",
                            "error": "Edition manifest JSON invalid or edition mismatch",
                        }
                    )
                else:
                    manifest_doc = parsed_local
                    local_sha = sha256_hex(mbytes)
                    mismatched_ptr_sha = _pointer_sha_mismatch(local_sha)
                    if mismatched_ptr_sha is not None:
                        failures.append(
                            {
                                "check": "edition_manifest",
                                "error": (
                                    f"Edition manifest SHA-256 {local_sha} != "
                                    f"current.json manifest_sha256 {mismatched_ptr_sha}"
                                ),
                            }
                        )
                    checks.setdefault(
                        "edition_manifest",
                        {
                            "ok": mismatched_ptr_sha is None,
                            "edition": resolved_edition,
                            "manifest_sha256": local_sha,
                        },
                    )
        except (
            FileNotFoundError,
            ManifestLoadError,
            PipelineRejectionError,
            ValueError,
            UnicodeDecodeError,
            RecursionError,
        ) as exc:
            failures.append({"check": "local_manifest", "error": redact_pipeline_text(str(exc))})

    if manifest_doc is None and published_store is not None:
        try:
            if pointer_doc is None:
                pointer_doc, _ = read_current_pointer_s3(published_store)
            if resolved_edition is None and pointer_doc and pointer_doc.get("edition"):
                resolved_edition = validate_edition(str(pointer_doc["edition"]))
            if resolved_edition is not None:
                mkey = published_manifest_key(resolved_edition)
                mresp = published_store.get_object(mkey)
                verified_bytes += len(mresp.body)
                parsed_s3 = parse_json_strict(mresp.body.decode("utf-8"), source=mkey)
                assert_max_json_depth(parsed_s3, source=mkey, code="invalid_manifest")
                if not isinstance(parsed_s3, dict) or parsed_s3.get("edition") != resolved_edition:
                    checks.setdefault(
                        "edition_manifest",
                        {"ok": False, "edition": resolved_edition},
                    )
                    failures.append(
                        {
                            "check": "edition_manifest",
                            "error": "Edition manifest JSON invalid or edition mismatch",
                        }
                    )
                else:
                    manifest_doc = parsed_s3
                    s3_sha = sha256_hex(mresp.body)
                    mismatched_ptr_sha = _pointer_sha_mismatch(s3_sha)
                    if mismatched_ptr_sha is not None:
                        failures.append(
                            {
                                "check": "edition_manifest",
                                "error": (
                                    f"Edition manifest SHA-256 {s3_sha} != "
                                    f"current.json manifest_sha256 {mismatched_ptr_sha}"
                                ),
                            }
                        )
                    checks.setdefault(
                        "edition_manifest",
                        {
                            "ok": mismatched_ptr_sha is None,
                            "edition": resolved_edition,
                            "manifest_sha256": s3_sha,
                        },
                    )
        except (
            ObjectNotFoundError,
            StorageError,
            ManifestLoadError,
            PipelineRejectionError,
            ValueError,
            UnicodeDecodeError,
            RecursionError,
        ) as exc:
            failures.append({"check": "s3_manifest", "error": redact_pipeline_text(str(exc))})

    # 2b. Genuine manifest/catalog/PierKeeper validation when catalog_root is provided.
    catalog_root_checked = False
    if catalog_root is not None and manifest_doc is not None:
        try:
            check_pierkeeper_runtime_urls(manifest_doc)
            validate_manifest_with_catalog(manifest_doc, catalog_root=catalog_root)
            checks["manifest_validation"] = {"ok": True}
            catalog_root_checked = True
        except (PipelineRejectionError, RecursionError) as exc:
            catalog_root_checked = True
            err_code = exc.code if isinstance(exc, PipelineRejectionError) else "invalid_manifest"
            err_reason = (
                exc.reason
                if isinstance(exc, PipelineRejectionError)
                else redact_pipeline_text(f"{type(exc).__name__}: {exc}")
            )
            val_entry: dict[str, Any] = {
                "ok": False,
                "code": err_code,
                "error": err_reason,
            }
            if isinstance(exc, PipelineRejectionError) and exc.details:
                val_entry["details"] = exc.details
            checks["manifest_validation"] = val_entry
            failures.append(
                {
                    "check": "manifest_validation",
                    "code": err_code,
                    "error": err_reason,
                }
            )

    # 3. Verify hosted assets over HTTP (206 partial PMTiles read) and/or storage backend.
    asset_probes: list[dict[str, Any]] = []
    if manifest_doc is not None:
        raw_assets = manifest_doc.get("assets")
        if not isinstance(raw_assets, list) or not raw_assets:
            checks["edition_manifest"] = {
                **checks.get("edition_manifest", {}),
                "ok": False,
            }
            failures.append(
                {
                    "check": "edition_manifest",
                    "error": "Edition manifest 'assets' must be a non-empty list",
                }
            )
            raw_assets = []
        for idx, asset in enumerate(raw_assets):
            if not isinstance(asset, Mapping):
                checks["edition_manifest"] = {
                    **checks.get("edition_manifest", {}),
                    "ok": False,
                }
                failures.append(
                    {
                        "check": "edition_manifest",
                        "error": f"Edition manifest 'assets[{idx}]' must be a JSON object",
                    }
                )
                continue
            delivery_mode = asset.get("delivery_mode")
            if delivery_mode == "direct":
                continue
            if delivery_mode != "hosted":
                checks["edition_manifest"] = {
                    **checks.get("edition_manifest", {}),
                    "ok": False,
                }
                failures.append(
                    {
                        "check": "edition_manifest",
                        "error": f"Edition manifest 'assets[{idx}]' has unsupported delivery_mode {delivery_mode!r}",
                    }
                )
                continue
            try:
                storage_key, asset_id, _asset_ed, filename = resolve_hosted_asset_storage_key(asset)
            except PipelineRejectionError as exc:
                failures.append({"check": "asset_key", "error": exc.reason})
                continue
            expected_size = asset.get("size_bytes")
            expected_sha = str(asset.get("sha256", "")).strip().lower()
            if isinstance(expected_size, int) and not isinstance(expected_size, bool) and expected_size >= 0:
                asset_sizes_bytes[asset_id] = expected_size

            probe_entry: dict[str, Any] = {
                "asset_id": asset_id,
                "storage_key": storage_key,
                "ok": True,
            }

            if base_url:
                http_path = f"/v1/maps/{storage_key}"
                try:
                    st_head, hdr_head, _ = _http_request(
                        base_url,
                        "HEAD",
                        http_path,
                        headers={"Origin": origin},
                        timeout_seconds=timeout_val,
                    )
                    if st_head != 200:
                        probe_entry["ok"] = False
                        failures.append(
                            {
                                "check": f"head:{asset_id}",
                                "error": f"HEAD {http_path} returned HTTP {st_head}",
                            }
                        )
                    else:
                        cl = int(hdr_head.get("content-length", "-1"))
                        if isinstance(expected_size, int) and cl != expected_size:
                            probe_entry["ok"] = False
                            failures.append(
                                {
                                    "check": f"size:{asset_id}",
                                    "error": f"HEAD Content-Length {cl} != manifest {expected_size}",
                                }
                            )
                        asset_sizes_bytes[asset_id] = max(0, cl)
                        probe_entry["etag"] = hdr_head.get("etag")
                        probe_entry["accept_ranges"] = hdr_head.get("accept-ranges")

                    if is_pmtiles_asset(asset, filename):
                        st_r, hdr_r, body_r = _http_request(
                            base_url,
                            "GET",
                            http_path,
                            headers={"Range": "bytes=0-126", "Origin": origin},
                            timeout_seconds=timeout_val,
                        )
                        verified_bytes += len(body_r)
                        measured_served_bytes += len(body_r)
                        if st_r != 206:
                            probe_entry["ok"] = False
                            failures.append(
                                {
                                    "check": f"range:{asset_id}",
                                    "error": f"Range 0-126 on {http_path} returned HTTP {st_r}",
                                }
                            )
                        else:
                            PMTilesHeader.unpack(body_r)
                            full_asset_url = f"{base_url.rstrip('/')}{http_path}"
                            reader = PMTilesHttpReader(
                                full_asset_url, origin=origin, timeout=timeout_val
                            )
                            _hdr, entries = reader.load_header_and_root()
                            verified_bytes += reader.wire_bytes_transferred
                            measured_served_bytes += reader.wire_bytes_transferred
                            probe_entry["range_status"] = st_r
                            probe_entry["content_range"] = hdr_r.get("content-range")
                            probe_entry["pmtiles_root_entries"] = len(entries)
                            probe_entry["wire_bytes"] = reader.wire_bytes_transferred
                except (PMTilesError, ValueError, OSError, http.client.HTTPException) as exc:
                    probe_entry["ok"] = False
                    failures.append(
                        {
                            "check": f"http_probe:{asset_id}",
                            "error": redact_pipeline_text(f"{type(exc).__name__}: {exc}"),
                        }
                    )
            elif pub_root is not None:
                try:
                    actual_size, actual_sha = hash_local_file_safe(pub_root, storage_key)
                    verified_bytes += actual_size
                    asset_sizes_bytes[asset_id] = actual_size
                    if isinstance(expected_size, int) and actual_size != expected_size:
                        probe_entry["ok"] = False
                        failures.append(
                            {
                                "check": f"local_size:{asset_id}",
                                "error": f"Size {actual_size} != manifest {expected_size}",
                            }
                        )
                    if expected_sha and actual_sha != expected_sha:
                        probe_entry["ok"] = False
                        failures.append(
                            {
                                "check": f"local_sha256:{asset_id}",
                                "error": f"SHA-256 mismatch on {storage_key}",
                            }
                        )
                    if is_pmtiles_asset(asset, filename):
                        verify_pmtiles_v3_local_file(pub_root, storage_key, label=storage_key)
                except (FileNotFoundError, PipelineRejectionError) as exc:
                    probe_entry["ok"] = False
                    failures.append(
                        {"check": f"local_asset:{asset_id}", "error": redact_pipeline_text(str(exc))}
                    )
            elif published_store is not None:
                try:
                    head = published_store.head_object(storage_key)
                    asset_sizes_bytes[asset_id] = head.size
                    if isinstance(expected_size, int) and head.size != expected_size:
                        probe_entry["ok"] = False
                        failures.append(
                            {
                                "check": f"s3_size:{asset_id}",
                                "error": f"S3 size {head.size} != manifest {expected_size}",
                            }
                        )
                    if is_pmtiles_asset(asset, filename):
                        hdr = verify_pmtiles_v3_s3_object(
                            published_store,
                            storage_key,
                            head.size,
                            label=storage_key,
                        )
                        verified_bytes += min(head.size, ROOT_DIRECTORY_PROBE_BYTES)
                        if hdr.leaf_dirs_length > 0 and (
                            hdr.leaf_dirs_offset + hdr.leaf_dirs_length
                            > ROOT_DIRECTORY_PROBE_BYTES
                        ):
                            verified_bytes += hdr.leaf_dirs_length
                except (StorageError, PMTilesError, PipelineRejectionError) as exc:
                    probe_entry["ok"] = False
                    failures.append(
                        {"check": f"s3_asset:{asset_id}", "error": redact_pipeline_text(str(exc))}
                    )

            asset_probes.append(probe_entry)

    checks["assets"] = asset_probes

    # 4. Storage accounting by zone.
    storage_bytes_by_zone: dict[str, int] = {
        BucketZone.PUBLISHED.value: 0,
        BucketZone.CANDIDATES.value: 0,
        BucketZone.RESTRICTED.value: 0,
    }
    if pub_root is not None:
        storage_bytes_by_zone[BucketZone.PUBLISHED.value] = read_local_directory_bytes(
            pub_root, restricted_dir=restricted_dir
        )
    elif published_list_client is not None:
        listed = read_s3_bucket_bytes(published_list_client)
        storage_bytes_by_zone[BucketZone.PUBLISHED.value] = (
            listed if listed is not None else sum(asset_sizes_bytes.values())
        )
    elif published_store is not None:
        listed = read_s3_bucket_bytes(published_store)
        storage_bytes_by_zone[BucketZone.PUBLISHED.value] = (
            listed if listed is not None else sum(asset_sizes_bytes.values())
        )
    else:
        storage_bytes_by_zone[BucketZone.PUBLISHED.value] = sum(asset_sizes_bytes.values())

    if cand_root is not None:
        storage_bytes_by_zone[BucketZone.CANDIDATES.value] = read_local_directory_bytes(
            cand_root, restricted_dir=restricted_dir
        )
    elif candidates_store is not None:
        listed_cand = read_s3_bucket_bytes(candidates_store)
        if listed_cand is not None:
            storage_bytes_by_zone[BucketZone.CANDIDATES.value] = listed_cand

    if manifest_doc is None and not failures:
        failures.append({"check": "manifest", "error": "No active manifest could be verified"})

    verify_duration_s = round(time.monotonic() - started, 6)
    report = collect_release_metrics(
        edition=resolved_edition,
        asset_sizes_bytes=asset_sizes_bytes,
        storage_bytes_by_zone=storage_bytes_by_zone,
        uploaded_bytes=uploaded_bytes,
        verified_bytes=verified_bytes,
        served_bytes=measured_served_bytes,
        build_duration_s=build_dur_val,
        verify_duration_s=verify_duration_s,
        failures=failures,
        monthly_sessions=monthly_sessions,
        mb_per_session_range=mb_per_session_range,
    )
    report["checks"] = checks
    report["catalog_root_checked"] = catalog_root_checked
    return report
