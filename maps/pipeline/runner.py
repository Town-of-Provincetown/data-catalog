"""Operational worker orchestration for scheduled/manual builds, monitoring, retention, and drills."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from maps.manifest import ManifestLoadError, load_manifest_file
from maps.pipeline.config import MonitorConfig, PipelineConfig, parse_positive_int
from maps.pipeline.errors import (
    PipelineConfigError,
    PipelineRejectionError,
    redact_obj,
    redact_pipeline_text,
)
from maps.pipeline.io import (
    build_builder_s3_stores,
    build_monitor_s3_store,
    ensure_safe_directory,
    path_is_inside_directory,
    read_bytes_safe,
    read_current_pointer_local,
    read_current_pointer_s3,
    serialize_json_canonical,
    utc_now_iso,
)
from maps.pipeline.monitor import run_pipeline_monitor
from maps.pipeline.publish import publish_candidate_s3, publish_edition
from maps.pipeline.retention import apply_retention, apply_retention_s3
from maps.pipeline.stage import stage_candidate, stage_candidate_s3
from maps.pipeline.verify import verify_published
from maps.storage.keys import candidate_report_key, validate_build_id
from maps.storage.sigv4 import sha256_hex


def log_event(
    level: str,
    event: str,
    message: str,
    *,
    stream: TextIO | None = None,
    extra_secrets: Iterable[str] = (),
    **fields: Any,
) -> dict[str, Any]:
    """Emit a single-line secret-redacted structured JSON log event."""
    extras = tuple(s for s in extra_secrets if isinstance(s, str) and len(s) >= 4)
    entry: dict[str, Any] = {
        "timestamp": utc_now_iso(),
        "level": str(level).upper(),
        "event": str(event),
        "message": redact_pipeline_text(str(message), extra_secrets=extras),
    }
    if fields:
        entry.update(fields)
    scrubbed_entry = redact_obj(entry, extra_secrets=extras)
    if not isinstance(scrubbed_entry, dict):
        scrubbed_entry = {
            "timestamp": utc_now_iso(),
            "level": str(level).upper(),
            "event": str(event),
            "message": redact_pipeline_text(str(message), extra_secrets=extras),
        }
    line = json.dumps(scrubbed_entry, sort_keys=True, allow_nan=False)
    target = sys.stderr if stream is None else stream
    target.write(line + "\n")
    target.flush()
    return scrubbed_entry


def _default_build_id(prefix: str = "build") -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return validate_build_id(f"{prefix}-{stamp}")


def run_worker_build(
    config: PipelineConfig | None = None,
    *,
    edition: str | None = None,
    build_id: str | None = None,
    manifest_path: Path | str | None = None,
    artifacts: Mapping[str, Path | str | bytes] | None = None,
    source_dir: Path | str | None = None,
    inject_failure: str | None = None,
    run_retention: bool = False,
    dry_run: bool = False,
    drill: bool = False,
    log_stream: TextIO | None = None,
) -> dict[str, Any]:
    """Run an isolated scheduled or manual map build/verify/promote cycle (local or S3)."""
    started = time.monotonic()
    cfg = config if config is not None else PipelineConfig.from_env()
    eff_build_id = validate_build_id(build_id) if build_id is not None else _default_build_id("build")

    log_event(
        "INFO",
        "worker_build_start",
        f"Starting isolated map build worker ({cfg.backend} backend)",
        stream=log_stream,
        build_id=eff_build_id,
        backend=cfg.backend,
        drill=bool(drill),
    )

    if cfg.backend == "s3":
        cand_store, pub_store = build_builder_s3_stores(
            cfg, allow_retention_delete=bool(run_retention)
        )
        # No-op / readiness check mode when triggered on cron without explicit new manifest input.
        if manifest_path is None and edition is None and inject_failure is None:
            current_doc, current_etag = read_current_pointer_s3(pub_store)
            verify_report = verify_published(
                base_url=cfg.public_base_url,
                published_store=pub_store,
                candidates_store=cand_store,
                catalog_root=cfg.catalog_root,
                timeout_seconds=cfg.http_timeout_seconds,
                build_duration_s=round(time.monotonic() - started, 6),
            )
            retention_report = (
                apply_retention_s3(
                    pub_store,
                    candidates_store=cand_store,
                    retain=cfg.retain_editions,
                    candidate_expiry_days=cfg.candidate_expiry_days,
                    tmp_expiry_days=cfg.tmp_expiry_days,
                    dry_run=dry_run,
                )
                if run_retention
                else None
            )
            report = {
                "ok": bool(verify_report.get("ok")),
                "mode": "readiness_check",
                "backend": "s3",
                "build_id": eff_build_id,
                "active_edition": (current_doc or {}).get("edition"),
                "current_etag": current_etag,
                "verify": verify_report,
                "retention": retention_report,
                "duration_s": round(time.monotonic() - started, 6),
                "recorded_at": utc_now_iso(),
            }
            rep_key = candidate_report_key(eff_build_id, "build-check.json")
            cand_store.put_object(
                rep_key, serialize_json_canonical(report), content_type="application/json"
            )
            report["report_key"] = rep_key
            log_event(
                "INFO" if report["ok"] else "ERROR",
                "worker_build_complete",
                "Completed scheduled S3 readiness check",
                stream=log_stream,
                ok=report["ok"],
                active_edition=report["active_edition"],
                duration_s=report["duration_s"],
            )
            return report

        try:
            stage_report: dict[str, Any] | None = None
            target_ed = edition
            if manifest_path is not None:
                restricted_guard = (
                    os.environ.get("MAPS_RESTRICTED_DIR") or os.environ.get("RESTRICTED_DIR")
                )
                if path_is_inside_directory(manifest_path, restricted_guard):
                    raise PipelineRejectionError(
                        "Refusing candidate manifest located inside restricted directory",
                        code="restricted_path_denied",
                    )
                try:
                    manifest_obj = load_manifest_file(manifest_path)
                except ManifestLoadError as exc:
                    raise PipelineRejectionError(
                        f"Failed to load candidate manifest: {exc}",
                        code="invalid_manifest",
                    ) from exc
                except (FileNotFoundError, OSError) as exc:
                    raise PipelineRejectionError(
                        f"Unable to read candidate manifest: {exc}",
                        code="invalid_manifest",
                    ) from exc
                if not isinstance(manifest_obj, dict):
                    raise PipelineRejectionError(
                        "Candidate manifest must be a JSON object",
                        code="invalid_manifest",
                    )
                raw_ed = manifest_obj.get("edition")
                target_ed = target_ed or (str(raw_ed) if raw_ed is not None else "")
                stage_report = stage_candidate_s3(
                    cand_store,
                    build_id=eff_build_id,
                    manifest=manifest_obj,
                    artifacts=artifacts or {},
                    source_dir=source_dir,
                    inject_failure=inject_failure,
                )
            if not target_ed:
                raise PipelineConfigError(
                    "S3 worker build requires --edition or --manifest",
                    code="missing_edition",
                )
            if dry_run:
                result = {
                    "ok": True,
                    "mode": "dry_run_stage",
                    "backend": "s3",
                    "build_id": eff_build_id,
                    "edition": target_ed,
                    "stage": stage_report,
                    "duration_s": round(time.monotonic() - started, 6),
                }
                return result
            pub_report = publish_candidate_s3(
                cand_store,
                pub_store,
                build_id=eff_build_id,
                edition=target_ed,
                catalog_root=cfg.catalog_root,
                actor=cfg.actor,
            )
            verify_report = verify_published(
                base_url=cfg.public_base_url,
                published_store=pub_store,
                candidates_store=cand_store,
                edition=target_ed,
                catalog_root=cfg.catalog_root,
                timeout_seconds=cfg.http_timeout_seconds,
                build_duration_s=round(time.monotonic() - started, 6),
                uploaded_bytes=int(pub_report.get("uploaded_bytes", 0)),
            )
            retention_report = (
                apply_retention_s3(
                    pub_store,
                    candidates_store=cand_store,
                    retain=cfg.retain_editions,
                    candidate_expiry_days=cfg.candidate_expiry_days,
                    tmp_expiry_days=cfg.tmp_expiry_days,
                )
                if run_retention
                else None
            )
            result = {
                "ok": bool(verify_report.get("ok")),
                "mode": "publish",
                "backend": "s3",
                "build_id": eff_build_id,
                "edition": target_ed,
                "stage": stage_report,
                "publish": pub_report,
                "verify": verify_report,
                "retention": retention_report,
                "duration_s": round(time.monotonic() - started, 6),
            }
            rep_key = candidate_report_key(eff_build_id, "publish-report.json")
            cand_store.put_object(
                rep_key, serialize_json_canonical(result), content_type="application/json"
            )
            result["report_key"] = rep_key
            return result
        except PipelineRejectionError as exc:
            err_report = {
                "ok": False,
                "build_id": eff_build_id,
                "drill": bool(drill),
                "rejection": exc.to_dict(),
                "duration_s": round(time.monotonic() - started, 6),
                "recorded_at": utc_now_iso(),
            }
            try:
                cand_store.put_object(
                    candidate_report_key(eff_build_id, "failure-report.json"),
                    serialize_json_canonical(err_report),
                    content_type="application/json",
                )
            except Exception:
                pass
            log_event(
                "ERROR",
                "worker_build_rejected",
                exc.reason,
                stream=log_stream,
                code=exc.code,
                build_id=eff_build_id,
                drill=bool(drill),
            )
            raise

    # Local directory backend.
    if cfg.candidate_dir is None or cfg.published_dir is None:
        raise PipelineConfigError(
            "Local worker build requires candidate_dir and published_dir",
            code="missing_directories",
        )
    restricted_guard = os.environ.get("MAPS_RESTRICTED_DIR") or os.environ.get("RESTRICTED_DIR")
    if path_is_inside_directory(cfg.candidate_dir, restricted_guard):
        raise PipelineRejectionError(
            "Refusing candidate_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    if path_is_inside_directory(cfg.published_dir, restricted_guard):
        raise PipelineRejectionError(
            "Refusing published_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    if manifest_path is not None and path_is_inside_directory(manifest_path, restricted_guard):
        raise PipelineRejectionError(
            "Refusing candidate manifest located inside restricted directory",
            code="restricted_path_denied",
        )
    if source_dir is not None and path_is_inside_directory(source_dir, restricted_guard):
        raise PipelineRejectionError(
            "Refusing source_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    cand_root = ensure_safe_directory(cfg.candidate_dir, label="candidate_dir", create=True)
    pub_root = ensure_safe_directory(cfg.published_dir, label="published_dir", create=True)

    if manifest_path is None and edition is None and inject_failure is None:
        current_doc = read_current_pointer_local(pub_root)
        verify_report = verify_published(
            base_url=cfg.public_base_url,
            published_dir=pub_root,
            candidate_dir=cand_root,
            catalog_root=cfg.catalog_root,
            timeout_seconds=cfg.http_timeout_seconds,
            build_duration_s=round(time.monotonic() - started, 6),
        )
        retention_report = (
            apply_retention(
                pub_root,
                candidate_dir=cand_root,
                retain=cfg.retain_editions,
                candidate_expiry_days=cfg.candidate_expiry_days,
                tmp_expiry_days=cfg.tmp_expiry_days,
                dry_run=dry_run,
            )
            if run_retention
            else None
        )
        return {
            "ok": bool(verify_report.get("ok")),
            "mode": "readiness_check",
            "backend": "local",
            "build_id": eff_build_id,
            "active_edition": (current_doc or {}).get("edition"),
            "verify": verify_report,
            "retention": retention_report,
            "duration_s": round(time.monotonic() - started, 6),
        }

    stage_report = None
    if manifest_path is not None and (artifacts is not None or source_dir is not None or inject_failure is not None):
        stage_report = stage_candidate(
            cand_root,
            manifest_path=manifest_path,
            artifacts=artifacts,
            source_dir=source_dir,
            build_id=eff_build_id,
            inject_failure=inject_failure,
        )
        staged_manifest_path: Path | None = cand_root / stage_report["manifest_key"]
    else:
        staged_manifest_path = Path(manifest_path) if manifest_path is not None else None

    if dry_run:
        return {
            "ok": True,
            "mode": "dry_run_stage",
            "backend": "local",
            "build_id": eff_build_id,
            "stage": stage_report,
            "duration_s": round(time.monotonic() - started, 6),
        }

    pub_report = publish_edition(
        cand_root,
        pub_root,
        manifest_path=staged_manifest_path,
        edition=edition,
        catalog_root=cfg.catalog_root,
        base_url=cfg.public_base_url,
        build_id=eff_build_id if stage_report is not None else None,
        actor=cfg.actor,
    )
    verify_report = verify_published(
        base_url=cfg.public_base_url,
        published_dir=pub_root,
        candidate_dir=cand_root,
        edition=pub_report["edition"],
        catalog_root=cfg.catalog_root,
        timeout_seconds=cfg.http_timeout_seconds,
        build_duration_s=round(time.monotonic() - started, 6),
        uploaded_bytes=int(pub_report.get("uploaded_bytes", 0)),
    )
    retention_report = (
        apply_retention(
            pub_root,
            candidate_dir=cand_root,
            retain=cfg.retain_editions,
            candidate_expiry_days=cfg.candidate_expiry_days,
            tmp_expiry_days=cfg.tmp_expiry_days,
        )
        if run_retention
        else None
    )
    return {
        "ok": bool(verify_report.get("ok")),
        "mode": "publish",
        "backend": "local",
        "build_id": eff_build_id,
        "edition": pub_report["edition"],
        "stage": stage_report,
        "publish": pub_report,
        "verify": verify_report,
        "retention": retention_report,
        "duration_s": round(time.monotonic() - started, 6),
    }


def run_worker_monitor(
    config: MonitorConfig | None = None,
    *,
    edition: str | None = None,
    drill: bool = False,
    simulated_failure: bool = False,
    consecutive_build_failures: int = 0,
    last_build_at: str | None = None,
    last_monitor_at: str | None = None,
    log_stream: TextIO | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run scheduled read-only monitor worker; return exit code 0 on ok/warning, 1 on critical."""
    cfg = config if config is not None else MonitorConfig.from_env()
    pub_store = None
    pub_list_client = None
    if cfg.backend == "s3" and cfg.topology is not None:
        pub_store, pub_list_client = build_monitor_s3_store(cfg)

    report = run_pipeline_monitor(
        base_url=cfg.public_base_url,
        published_dir=cfg.published_dir,
        published_store=pub_store,
        published_list_client=pub_list_client,
        candidate_dir=cfg.candidate_dir,
        edition=edition,
        catalog_root=cfg.catalog_root,
        origin=cfg.origin,
        timeout_seconds=cfg.http_timeout_seconds,
        alert_policy=cfg.alert_policy,
        webhook_url=cfg.alert_webhook_url,
        allow_insecure_loopback_webhook=cfg.allow_insecure_loopback_webhook,
        consecutive_build_failures=consecutive_build_failures,
        last_build_at=last_build_at,
        last_monitor_at=last_monitor_at,
        drill=drill,
        simulated_failure=simulated_failure,
    )
    severity = str(report.get("severity", "critical")).lower()
    exit_code = 1 if severity == "critical" else 0
    log_event(
        "ERROR" if exit_code != 0 else ("WARNING" if severity == "warning" else "INFO"),
        "worker_monitor_complete",
        f"Map monitor completed with severity={severity}",
        stream=log_stream,
        severity=severity,
        edition=report.get("edition"),
        alert_count=report.get("alert_count"),
        duration_s=report.get("duration_s"),
        projected_monthly_cost_usd=report.get("projected_monthly_cost_usd"),
        drill=bool(drill),
    )
    return exit_code, report


def run_worker_retention(
    config: PipelineConfig | None = None,
    *,
    retain: int | None = None,
    protected_editions: Iterable[str] = (),
    dry_run: bool = False,
    log_stream: TextIO | None = None,
) -> dict[str, Any]:
    """Run scheduled/manual retention cleanup across published editions and candidate prefixes."""
    cfg = config if config is not None else PipelineConfig.from_env()
    eff_retain = (
        cfg.retain_editions
        if retain is None
        else parse_positive_int(retain, "retain", minimum=1)
    )

    if cfg.backend == "s3":
        cand_store, pub_store = build_builder_s3_stores(
            cfg, allow_retention_delete=not dry_run
        )
        report = apply_retention_s3(
            pub_store,
            candidates_store=cand_store,
            retain=eff_retain,
            protected_editions=protected_editions,
            candidate_expiry_days=cfg.candidate_expiry_days,
            tmp_expiry_days=cfg.tmp_expiry_days,
            dry_run=dry_run,
        )
    else:
        if cfg.published_dir is None:
            raise PipelineConfigError(
                "Local retention worker requires published_dir",
                code="missing_directories",
            )
        report = apply_retention(
            cfg.published_dir,
            candidate_dir=cfg.candidate_dir,
            retain=eff_retain,
            protected_editions=protected_editions,
            candidate_expiry_days=cfg.candidate_expiry_days,
            tmp_expiry_days=cfg.tmp_expiry_days,
            dry_run=dry_run,
        )

    log_event(
        "INFO",
        "worker_retention_complete",
        f"Retention cleanup finished (pruned={len(report.get('prunable_editions', []))}, dry_run={dry_run})",
        stream=log_stream,
        retained_editions=report.get("retained_editions"),
        prunable_editions=report.get("prunable_editions"),
        bytes_reclaimed=report.get("bytes_reclaimed"),
        dry_run=bool(dry_run),
    )
    return report


def run_failed_build_drill(
    *,
    published_dir: Path | str,
    candidate_dir: Path | str,
    candidate_manifest: dict[str, Any],
    artifacts: Mapping[str, Path | str | bytes],
    catalog_root: Path | str | None = None,
    base_url: str | None = None,
    failure_modes: Sequence[str] = (
        "corrupt_checksum",
        "missing_asset",
        "truncated_pmtiles",
        "restricted_parent",
        "pierkeeper_url",
    ),
    webhook_url: str | None = None,
    allow_insecure_loopback_webhook: bool = False,
) -> dict[str, Any]:
    """Rehearse injected build failures and prove the active release remains bit-for-bit readable."""
    started = time.monotonic()
    restricted_guard = os.environ.get("MAPS_RESTRICTED_DIR") or os.environ.get("RESTRICTED_DIR")
    if path_is_inside_directory(published_dir, restricted_guard):
        raise PipelineRejectionError(
            "Refusing published_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    if path_is_inside_directory(candidate_dir, restricted_guard):
        raise PipelineRejectionError(
            "Refusing candidate_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    pub_root = ensure_safe_directory(published_dir, label="published_dir", create=False)
    cand_root = ensure_safe_directory(candidate_dir, label="candidate_dir", create=True)

    before_current_bytes = read_bytes_safe(pub_root, "manifests/current.json")
    before_current_sha = sha256_hex(before_current_bytes)
    before_pointer = read_current_pointer_local(pub_root)
    active_edition = (before_pointer or {}).get("edition")

    results: list[dict[str, Any]] = []
    for idx, mode in enumerate(failure_modes, 1):
        bid = validate_build_id(f"drill-fail-{idx}-{mode.replace('_', '-')}")
        rejected = False
        rejection_code = ""
        rejection_reason = ""
        try:
            staged = stage_candidate(
                cand_root,
                manifest=candidate_manifest,
                artifacts=artifacts,
                build_id=bid,
                inject_failure=mode,
            )
            publish_edition(
                cand_root,
                pub_root,
                manifest_path=cand_root / staged["manifest_key"],
                catalog_root=catalog_root,
                base_url=base_url,
                build_id=bid,
                actor="maps-drill",
            )
        except PipelineRejectionError as exc:
            rejected = True
            rejection_code = exc.code
            rejection_reason = exc.reason

        after_bytes = read_bytes_safe(pub_root, "manifests/current.json")
        pointer_intact = sha256_hex(after_bytes) == before_current_sha
        results.append(
            {
                "mode": mode,
                "build_id": bid,
                "rejected": rejected,
                "code": rejection_code,
                "reason": rejection_reason,
                "current_pointer_intact": pointer_intact,
            }
        )

    monitor_report = run_pipeline_monitor(
        base_url=base_url,
        published_dir=pub_root,
        candidate_dir=cand_root,
        edition=active_edition,
        catalog_root=catalog_root,
        webhook_url=webhook_url,
        allow_insecure_loopback_webhook=allow_insecure_loopback_webhook,
        consecutive_build_failures=len(failure_modes),
        drill=True,
        simulated_failure=True,
    )

    all_rejected = all(r["rejected"] and r["current_pointer_intact"] for r in results)
    previous_readable = bool(monitor_report.get("metrics", {}).get("ok"))
    webhook_suppressed = bool(monitor_report.get("webhook", {}).get("suppressed"))

    return {
        "ok": all_rejected and previous_readable and webhook_suppressed,
        "drill": True,
        "active_edition": active_edition,
        "current_pointer_sha256": before_current_sha,
        "all_failures_rejected": all_rejected,
        "previous_release_readable": previous_readable,
        "webhook_suppressed": webhook_suppressed,
        "cases": results,
        "monitor": monitor_report,
        "duration_s": round(time.monotonic() - started, 6),
    }
