"""Unified CLI entrypoint for V5 map build, publication, verification, monitoring, and rollback.

Exit code contract:
  - 0 + JSON stdout on success (and on monitor ok/warning)
  - 1 + structured secret-redacted JSON stderr on ANY gate, guard, config, or CLI rejection
    (never exit code 2, never argparse usage dumps, never unhandled Python tracebacks)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

from maps.manifest import ManifestLoadError
from maps.pipeline.config import (
    DEFAULT_CANDIDATE_EXPIRY_DAYS,
    DEFAULT_ORIGIN,
    DEFAULT_RETAIN_EDITIONS,
    DEFAULT_TMP_EXPIRY_DAYS,
    AlertPolicy,
    MonitorConfig,
    PipelineConfig,
    parse_non_negative_finite_float,
    parse_positive_finite_float,
    parse_positive_int,
)
from maps.pipeline.errors import (
    PipelineConfigError,
    PipelineRejectionError,
    redact_obj,
    redact_pipeline_text,
)
from maps.pipeline.io import build_builder_s3_stores, build_monitor_s3_store
from maps.pipeline.monitor import collect_railway_usage_report, run_pipeline_monitor
from maps.pipeline.publish import publish_candidate_s3, publish_edition
from maps.pipeline.retention import apply_retention, apply_retention_s3
from maps.pipeline.rollback import rollback_edition, rollback_published_s3
from maps.pipeline.runner import run_worker_build, run_worker_monitor, run_worker_retention
from maps.pipeline.stage import stage_candidate
from maps.pipeline.verify import verify_published
from maps.storage.errors import StorageError


class _PipelineArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass converting CLI errors into clean exit-1 structured rejections."""

    def error(self, message: str) -> NoReturn:
        clean = (
            str(message)
            .replace("unrecognized arguments", "unsupported CLI option(s)")
            .replace("invalid choice:", "unsupported option value:")
            .replace("the following arguments are required", "missing required option(s)")
            .replace("error: argument", "invalid option")
        )
        raise PipelineConfigError(
            f"Invalid CLI option: {clean}",
            code="invalid_cli_arguments",
        )


def _env_path(*names: str) -> str | None:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    return None


def _parse_artifact_specs(specs: Sequence[str] | None) -> dict[str, Path]:
    parsed: dict[str, Path] = {}
    for item in specs or ():
        if "=" not in item:
            raise PipelineConfigError(
                f"Invalid --artifact specification {item!r}: expected asset_id=path",
                code="invalid_cli_arguments",
            )
        asset_id, raw_path = item.split("=", 1)
        asset_id = asset_id.strip()
        raw_path = raw_path.strip()
        if not asset_id or not raw_path:
            raise PipelineConfigError(
                f"Invalid --artifact specification {item!r}: asset_id and path must be non-empty",
                code="invalid_cli_arguments",
            )
        parsed[asset_id] = Path(raw_path)
    return parsed


def _resolve_backend(
    explicit: str | None,
    *,
    has_local_dirs: bool,
    allow_http_only: bool = False,
    has_base_url: bool = False,
) -> str:
    if explicit:
        val = explicit.strip().lower()
        if val not in ("local", "s3"):
            raise PipelineConfigError(
                f"Invalid --backend {explicit!r}: expected 'local' or 's3'",
                code="invalid_backend",
            )
        return val
    if has_local_dirs:
        return "local"
    env_backend = os.environ.get("MAPS_STORAGE_BACKEND", "").strip().lower()
    if env_backend in ("local", "s3"):
        return env_backend
    if env_backend:
        raise PipelineConfigError(
            f"Invalid MAPS_STORAGE_BACKEND {env_backend!r}: expected 'local' or 's3'",
            code="invalid_backend",
        )
    if os.environ.get("MAPS_PUBLISHED_DIR") or os.environ.get("PUBLISHED_DIR"):
        return "local"
    if allow_http_only and has_base_url:
        has_s3_or_forbidden_env = any(
            key.startswith(("MAPS_RESTRICTED_", "MAPS_CANDIDATES_", "MAPS_PUBLISHED_"))
            for key in os.environ
        )
        if not has_s3_or_forbidden_env:
            return "http"
    return "s3"


def _build_parser() -> _PipelineArgumentParser:
    parser = _PipelineArgumentParser(
        prog="maps.pipeline",
        description="V5 Map Build, Pre-Publish Gate, Verification, Monitoring, Rollback & Retention CLI",
    )
    sub = parser.add_subparsers(dest="command")

    # stage
    p_stage = sub.add_parser("stage", help="Stage candidate artifacts and manifest in isolation.")
    p_stage.add_argument("--candidate-dir", default=None)
    p_stage.add_argument("--manifest", "--manifest-path", dest="manifest_path", default=None)
    p_stage.add_argument("--artifact", action="append", default=[])
    p_stage.add_argument("--source-dir", default=None)
    p_stage.add_argument("--build-id", default=None)
    p_stage.add_argument("--inject-failure", default=None)

    # publish
    p_pub = sub.add_parser("publish", help="Verify all 7 pre-publish gates and promote atomically.")
    p_pub.add_argument("--backend", default=None)
    p_pub.add_argument("--candidate-dir", default=None)
    p_pub.add_argument("--published-dir", default=None)
    p_pub.add_argument("--manifest", "--manifest-path", dest="manifest_path", default=None)
    p_pub.add_argument("--edition", default=None)
    p_pub.add_argument("--catalog-root", default=None)
    p_pub.add_argument("--base-url", default=None)
    p_pub.add_argument("--build-id", default=None)
    p_pub.add_argument("--actor", default="maps-pipeline")

    # rollback
    p_rb = sub.add_parser("rollback", help="Roll back manifests/current.json enforcing all 3 CI/CD guards.")
    p_rb.add_argument("--backend", default=None)
    p_rb.add_argument("--published-dir", default=None)
    p_rb.add_argument("--to-edition", "--target-edition", "--edition", dest="to_edition", default=None)
    p_rb.add_argument("--expected-current", "--expected-current-edition", dest="expected_current", default=None)
    p_rb.add_argument("--expected-etag", default=None)
    p_rb.add_argument("--catalog-root", default=None)
    p_rb.add_argument("--base-url", default=None)
    p_rb.add_argument("--actor", default="maps-pipeline-rollback")

    # cleanup / retention
    for cmd_name in ("cleanup", "retention"):
        p_ret = sub.add_parser(cmd_name, help="Prune unreferenced old editions & expired candidates.")
        p_ret.add_argument("--backend", default=None)
        p_ret.add_argument("--published-dir", default=None)
        p_ret.add_argument("--candidate-dir", default=None)
        p_ret.add_argument("--retain", type=int, default=DEFAULT_RETAIN_EDITIONS)
        p_ret.add_argument("--protect", "--protected-edition", dest="protected", action="append", default=[])
        p_ret.add_argument("--candidate-expiry-days", type=int, default=DEFAULT_CANDIDATE_EXPIRY_DAYS)
        p_ret.add_argument("--tmp-expiry-days", type=int, default=DEFAULT_TMP_EXPIRY_DAYS)
        p_ret.add_argument("--dry-run", action="store_true")

    # verify
    p_ver = sub.add_parser("verify", help="Verify published delivery/storage and emit cost & size telemetry.")
    p_ver.add_argument("--backend", default=None)
    p_ver.add_argument("--base-url", "--server-url", dest="base_url", default=None)
    p_ver.add_argument("--published-dir", default=None)
    p_ver.add_argument("--candidate-dir", default=None)
    p_ver.add_argument("--edition", default=None)
    p_ver.add_argument("--catalog-root", default=None)
    p_ver.add_argument("--origin", default=DEFAULT_ORIGIN)
    p_ver.add_argument("--timeout", type=float, default=30.0)
    p_ver.add_argument("--build-duration-s", type=float, default=0.0)
    p_ver.add_argument("--uploaded-bytes", type=int, default=0)
    p_ver.add_argument("--served-bytes", type=int, default=0)

    # monitor
    p_mon = sub.add_parser("monitor", help="Run read-only verification, alert evaluation, and optional webhook.")
    p_mon.add_argument("--backend", default=None)
    p_mon.add_argument("--base-url", "--server-url", dest="base_url", default=None)
    p_mon.add_argument("--published-dir", default=None)
    p_mon.add_argument("--candidate-dir", default=None)
    p_mon.add_argument("--edition", default=None)
    p_mon.add_argument("--catalog-root", default=None)
    p_mon.add_argument("--origin", default=DEFAULT_ORIGIN)
    p_mon.add_argument("--webhook-url", default=None)
    p_mon.add_argument("--drill", action="store_true")
    p_mon.add_argument("--simulated-failure", action="store_true")
    p_mon.add_argument("--consecutive-failures", type=int, default=0)

    # report
    p_rep = sub.add_parser("report", help="Generate release telemetry, cost model, or out-of-band Railway usage report.")
    p_rep.add_argument("--backend", default=None)
    p_rep.add_argument("--base-url", "--server-url", dest="base_url", default=None)
    p_rep.add_argument("--published-dir", default=None)
    p_rep.add_argument("--candidate-dir", default=None)
    p_rep.add_argument("--edition", default=None)
    p_rep.add_argument("--railway", action="store_true")
    p_rep.add_argument("--project-id", default=None)
    p_rep.add_argument("--environment-id", default=None)
    p_rep.add_argument("--days", type=int, default=7)

    # worker
    p_wrk = sub.add_parser("worker", help="Run Railway scheduled/manual worker entrypoint.")
    p_wrk.add_argument("job", choices=("build", "monitor", "retention"))
    p_wrk.add_argument("--backend", default=None)
    p_wrk.add_argument("--candidate-dir", default=None)
    p_wrk.add_argument("--published-dir", default=None)
    p_wrk.add_argument("--catalog-root", default=None)
    p_wrk.add_argument("--base-url", default=None)
    p_wrk.add_argument("--manifest", "--manifest-path", dest="manifest_path", default=None)
    p_wrk.add_argument("--edition", default=None)
    p_wrk.add_argument("--build-id", default=None)
    p_wrk.add_argument("--inject-failure", default=None)
    p_wrk.add_argument("--retain", type=int, default=None)
    p_wrk.add_argument("--protect", "--protected-edition", dest="protected", action="append", default=[])
    p_wrk.add_argument("--run-retention", action="store_true")
    p_wrk.add_argument("--dry-run", action="store_true")
    p_wrk.add_argument("--drill", action="store_true")
    p_wrk.add_argument("--simulated-failure", action="store_true")

    return parser


def _dispatch(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    cmd = args.command
    if not cmd:
        raise PipelineConfigError(
            "Missing pipeline subcommand (expected one of: stage, publish, rollback, cleanup, retention, verify, monitor, report, worker)",
            code="missing_subcommand",
        )

    if cmd == "stage":
        cand_dir = args.candidate_dir or _env_path("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR")
        if not cand_dir:
            raise PipelineConfigError("stage requires --candidate-dir", code="missing_candidate_dir")
        result = stage_candidate(
            cand_dir,
            manifest_path=args.manifest_path,
            artifacts=_parse_artifact_specs(args.artifact),
            source_dir=args.source_dir,
            build_id=args.build_id,
            inject_failure=args.inject_failure,
        )
        return 0, result

    if cmd == "publish":
        has_local = bool(args.candidate_dir or args.published_dir)
        backend = _resolve_backend(args.backend, has_local_dirs=has_local)
        catalog_root = args.catalog_root or _env_path("MAPS_CATALOG_ROOT")
        base_url = args.base_url or _env_path("MAPS_PUBLIC_BASE_URL", "MAPS_BASE_URL")
        if backend == "s3":
            cfg = PipelineConfig.from_env(backend="s3")
            cand_store, pub_store = build_builder_s3_stores(cfg)
            if not args.build_id or not args.edition:
                raise PipelineConfigError(
                    "S3 publish requires --build-id and --edition",
                    code="missing_arguments",
                )
            result = publish_candidate_s3(
                cand_store,
                pub_store,
                build_id=args.build_id,
                edition=args.edition,
                catalog_root=catalog_root or cfg.catalog_root,
                actor=args.actor,
            )
            return 0, result

        cand_dir = args.candidate_dir or _env_path("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR")
        pub_dir = args.published_dir or _env_path("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR")
        if not cand_dir or not pub_dir:
            raise PipelineConfigError(
                "Local publish requires --candidate-dir and --published-dir",
                code="missing_directories",
            )
        result = publish_edition(
            cand_dir,
            pub_dir,
            manifest_path=args.manifest_path,
            edition=args.edition,
            catalog_root=catalog_root,
            base_url=base_url,
            build_id=args.build_id,
            actor=args.actor,
        )
        return 0, result

    if cmd == "rollback":
        if not args.to_edition:
            raise PipelineConfigError(
                "rollback requires --to-edition",
                code="missing_target_edition",
            )
        has_local = bool(args.published_dir)
        backend = _resolve_backend(args.backend, has_local_dirs=has_local)
        catalog_root = args.catalog_root or _env_path("MAPS_CATALOG_ROOT")
        base_url = args.base_url or _env_path("MAPS_PUBLIC_BASE_URL", "MAPS_BASE_URL")
        if backend == "s3":
            cfg = PipelineConfig.from_env(backend="s3")
            _, pub_store = build_builder_s3_stores(cfg)
            result = rollback_published_s3(
                pub_store,
                args.to_edition,
                expected_current=args.expected_current,
                expected_etag=args.expected_etag,
                catalog_root=catalog_root or cfg.catalog_root,
                actor=args.actor,
            )
            return 0, result

        pub_dir = args.published_dir or _env_path("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR")
        if not pub_dir:
            raise PipelineConfigError(
                "Local rollback requires --published-dir",
                code="missing_directories",
            )
        result = rollback_edition(
            pub_dir,
            args.to_edition,
            expected_current=args.expected_current,
            catalog_root=catalog_root,
            base_url=base_url,
            actor=args.actor,
        )
        return 0, result

    if cmd in ("cleanup", "retention"):
        has_local = bool(args.published_dir or args.candidate_dir)
        backend = _resolve_backend(args.backend, has_local_dirs=has_local)
        if backend == "s3":
            cfg = PipelineConfig.from_env(backend="s3")
            cand_store, pub_store = build_builder_s3_stores(
                cfg, allow_retention_delete=not args.dry_run
            )
            result = apply_retention_s3(
                pub_store,
                candidates_store=cand_store,
                retain=args.retain,
                protected_editions=args.protected,
                candidate_expiry_days=args.candidate_expiry_days,
                tmp_expiry_days=args.tmp_expiry_days,
                dry_run=args.dry_run,
            )
            return 0, result

        pub_dir = args.published_dir or _env_path("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR")
        cand_dir = args.candidate_dir or _env_path("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR")
        if not pub_dir:
            raise PipelineConfigError(
                "Local retention cleanup requires --published-dir",
                code="missing_directories",
            )
        result = apply_retention(
            pub_dir,
            candidate_dir=cand_dir,
            retain=args.retain,
            protected_editions=args.protected,
            candidate_expiry_days=args.candidate_expiry_days,
            tmp_expiry_days=args.tmp_expiry_days,
            dry_run=args.dry_run,
        )
        return 0, result

    if cmd == "verify":
        timeout_s = parse_positive_finite_float(args.timeout, "--timeout")
        build_duration_s = parse_non_negative_finite_float(
            args.build_duration_s, "--build-duration-s"
        )
        uploaded_bytes = parse_positive_int(args.uploaded_bytes, "--uploaded-bytes", minimum=0)
        served_bytes = parse_positive_int(args.served_bytes, "--served-bytes", minimum=0)
        base_url = args.base_url or _env_path("MAPS_PUBLIC_BASE_URL", "MAPS_BASE_URL")
        has_local = bool(args.published_dir or args.candidate_dir)
        backend = _resolve_backend(
            args.backend,
            has_local_dirs=has_local,
            allow_http_only=True,
            has_base_url=bool(base_url),
        )
        pub_store = None
        pub_list_client = None
        pub_dir: str | None = None
        cand_dir: str | None = None
        if backend == "s3":
            mcfg = MonitorConfig.from_env(backend="s3")
            pub_store, pub_list_client = build_monitor_s3_store(mcfg)
        elif backend == "local":
            pub_dir = args.published_dir or _env_path("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR")
            cand_dir = args.candidate_dir or _env_path("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR")
        result = verify_published(
            base_url=base_url,
            published_dir=pub_dir,
            published_store=pub_store,
            published_list_client=pub_list_client,
            candidate_dir=cand_dir,
            edition=args.edition,
            catalog_root=args.catalog_root or _env_path("MAPS_CATALOG_ROOT"),
            origin=args.origin,
            timeout_seconds=timeout_s,
            build_duration_s=build_duration_s,
            uploaded_bytes=uploaded_bytes,
            served_bytes=served_bytes,
        )
        return (0 if result.get("ok") else 1), result

    if cmd == "monitor":
        consecutive_failures = parse_positive_int(
            args.consecutive_failures, "--consecutive-failures", minimum=0
        )
        base_url = args.base_url or _env_path("MAPS_PUBLIC_BASE_URL", "MAPS_BASE_URL")
        webhook_url = (
            args.webhook_url
            if args.webhook_url is not None
            else _env_path("MAPS_ALERT_WEBHOOK_URL")
        )
        has_local = bool(args.published_dir or args.candidate_dir)
        backend = _resolve_backend(
            args.backend,
            has_local_dirs=has_local,
            allow_http_only=True,
            has_base_url=bool(base_url),
        )
        pub_store = None
        pub_list_client = None
        pub_dir = None
        cand_dir = None
        if backend == "s3":
            mcfg = MonitorConfig.from_env(backend="s3")
            pub_store, pub_list_client = build_monitor_s3_store(mcfg)
        elif backend == "local":
            pub_dir = args.published_dir or _env_path("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR")
            cand_dir = args.candidate_dir or _env_path("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR")
        result = run_pipeline_monitor(
            base_url=base_url,
            published_dir=pub_dir,
            published_store=pub_store,
            published_list_client=pub_list_client,
            candidate_dir=cand_dir,
            edition=args.edition,
            catalog_root=args.catalog_root or _env_path("MAPS_CATALOG_ROOT"),
            origin=args.origin,
            alert_policy=AlertPolicy.from_env(),
            webhook_url=webhook_url,
            consecutive_build_failures=consecutive_failures,
            drill=args.drill,
            simulated_failure=args.simulated_failure,
        )
        rc = 1 if str(result.get("severity", "")).lower() == "critical" else 0
        return rc, result

    if cmd == "report":
        if args.railway:
            days = parse_positive_int(args.days, "--days", minimum=1)
            if not args.project_id or not args.environment_id:
                raise PipelineConfigError(
                    "report --railway requires --project-id and --environment-id",
                    code="missing_arguments",
                )
            result = collect_railway_usage_report(
                args.project_id,
                args.environment_id,
                days=days,
            )
            return 0, result
        base_url = args.base_url or _env_path("MAPS_PUBLIC_BASE_URL", "MAPS_BASE_URL")
        has_local = bool(args.published_dir or args.candidate_dir)
        backend = _resolve_backend(
            args.backend,
            has_local_dirs=has_local,
            allow_http_only=True,
            has_base_url=bool(base_url),
        )
        pub_store = None
        pub_list_client = None
        pub_dir = None
        cand_dir = None
        if backend == "s3":
            mcfg = MonitorConfig.from_env(backend="s3")
            pub_store, pub_list_client = build_monitor_s3_store(mcfg)
        elif backend == "local":
            pub_dir = args.published_dir or _env_path("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR")
            cand_dir = args.candidate_dir or _env_path("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR")
        result = verify_published(
            base_url=base_url,
            published_dir=pub_dir,
            published_store=pub_store,
            published_list_client=pub_list_client,
            candidate_dir=cand_dir,
            edition=args.edition,
        )
        return (0 if result.get("ok") else 1), result

    if cmd == "worker":
        env_override = dict(os.environ)
        if args.candidate_dir:
            env_override["MAPS_CANDIDATE_DIR"] = args.candidate_dir
        if args.published_dir:
            env_override["MAPS_PUBLISHED_DIR"] = args.published_dir
        if args.catalog_root:
            env_override["MAPS_CATALOG_ROOT"] = args.catalog_root
        if args.base_url:
            env_override["MAPS_PUBLIC_BASE_URL"] = args.base_url

        has_local = bool(args.candidate_dir or args.published_dir)
        backend = _resolve_backend(args.backend, has_local_dirs=has_local)

        if args.job == "build":
            cfg = PipelineConfig.from_env(env_override, backend=backend)
            result = run_worker_build(
                cfg,
                edition=args.edition,
                build_id=args.build_id,
                manifest_path=args.manifest_path,
                inject_failure=args.inject_failure,
                run_retention=args.run_retention,
                dry_run=args.dry_run,
                drill=args.drill,
            )
            return (0 if result.get("ok") else 1), result

        if args.job == "monitor":
            mcfg = MonitorConfig.from_env(env_override, backend=backend)
            return run_worker_monitor(
                mcfg,
                edition=args.edition,
                drill=args.drill,
                simulated_failure=args.simulated_failure,
            )

        if args.job == "retention":
            cfg = PipelineConfig.from_env(env_override, backend=backend)
            result = run_worker_retention(
                cfg,
                retain=args.retain,
                protected_editions=args.protected,
                dry_run=args.dry_run,
            )
            return 0, result

    raise PipelineConfigError(f"Unsupported command: {cmd!r}", code="invalid_subcommand")


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the maps.pipeline CLI with strict exit-0 / exit-1 structured JSON diagnostics."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        rc, payload = _dispatch(args)
    except SystemExit as exc:
        # Handle --help cleanly (rc == 0); convert any non-zero parser SystemExit to exit 1.
        code = exc.code if isinstance(exc.code, int) else 1
        return 0 if code == 0 else 1
    except PipelineRejectionError as exc:
        sys.stderr.write(json.dumps(exc.to_dict(), sort_keys=True, allow_nan=False) + "\n")
        return 1
    except (StorageError, ManifestLoadError, ValueError, FileNotFoundError, PermissionError, OSError) as exc:
        wrapped = PipelineRejectionError(str(exc), code=type(exc).__name__.lower())
        sys.stderr.write(json.dumps(wrapped.to_dict(), sort_keys=True, allow_nan=False) + "\n")
        return 1
    except Exception as exc:
        err_doc = redact_obj(
            {
                "ok": False,
                "rejected": True,
                "status": "error",
                "code": "unexpected_error",
                "error": redact_pipeline_text(f"{type(exc).__name__}: {exc}"),
            }
        )
        sys.stderr.write(json.dumps(err_doc, sort_keys=True, allow_nan=False) + "\n")
        return 1

    scrubbed_payload = redact_obj(payload)
    output = json.dumps(scrubbed_payload, indent=2, sort_keys=True, allow_nan=False)
    if rc == 0:
        sys.stdout.write(output + "\n")
    else:
        sys.stderr.write(output + "\n")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
