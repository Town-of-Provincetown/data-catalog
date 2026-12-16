"""Operational alert evaluation, secret-redacted HTTPS webhook dispatch, and out-of-band Railway telemetry."""

from __future__ import annotations

import http.client
import json
import os
import ssl
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from maps.pipeline.config import (
    DEFAULT_ORIGIN,
    AlertPolicy,
    parse_positive_finite_float,
    validate_alert_webhook_url,
)
from maps.pipeline.errors import (
    PipelineConfigError,
    PipelineRejectionError,
    redact_obj,
    redact_pipeline_text,
)
from maps.pipeline.io import (
    assert_max_json_depth,
    parse_timestamp_utc,
    reject_if_restricted_path,
    utc_now_iso,
)
from maps.pipeline.verify import verify_published
from maps.storage.cost import RailwayPricingRates
from maps.storage.store import ObjectStore, ScopedObjectStore

_SEVERITY_RANK: dict[str, int] = {"ok": 0, "info": 0, "warning": 1, "critical": 2}
_RAILWAY_GRAPHQL_HOST = "backboard.railway.com"
_RAILWAY_GRAPHQL_PATH = "/graphql/v2"
_MINUTES_PER_MONTH = 43_200.0


def _escalate(current: str, candidate: str) -> str:
    return candidate if _SEVERITY_RANK.get(candidate, 0) > _SEVERITY_RANK.get(current, 0) else current


def evaluate_alerts(
    metrics_report: Mapping[str, Any],
    *,
    policy: AlertPolicy = AlertPolicy(),
    consecutive_build_failures: int = 0,
    last_build_at: str | None = None,
    last_monitor_at: str | None = None,
    now_dt: datetime | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Evaluate concrete operational alert rules against verification metrics and schedule freshness."""
    now = now_dt.astimezone(timezone.utc) if now_dt is not None else datetime.now(timezone.utc)
    alerts: list[dict[str, Any]] = []
    severity = "ok"

    if not metrics_report.get("ok", False):
        severity = _escalate(severity, "critical")
        alerts.append(
            {
                "code": "delivery_or_manifest_unhealthy",
                "severity": "critical",
                "message": (
                    f"Published map verification failed ({metrics_report.get('failure_count', 1)} failure(s)) "
                    f"for edition {metrics_report.get('edition')!r}"
                ),
                "owner": "@provincetown-harbormaster",
            }
        )

    if consecutive_build_failures >= policy.consecutive_build_failures_critical:
        severity = _escalate(severity, "critical")
        alerts.append(
            {
                "code": "consecutive_build_failures",
                "severity": "critical",
                "message": (
                    f"Map builder recorded {consecutive_build_failures} consecutive failures "
                    f"(threshold >= {policy.consecutive_build_failures_critical}); previous release remains served"
                ),
                "owner": "@provincetown-harbormaster",
            }
        )
    elif consecutive_build_failures > 0:
        severity = _escalate(severity, "warning")
        alerts.append(
            {
                "code": "build_failure",
                "severity": "warning",
                "message": (
                    f"Map builder recorded {consecutive_build_failures} failure(s); "
                    "previous published release remains intact"
                ),
                "owner": "@provincetown-harbormaster",
            }
        )

    if last_build_at is not None:
        parsed_build = parse_timestamp_utc(last_build_at)
        max_build_age = policy.build_interval_seconds * policy.overdue_multiplier
        if parsed_build is not None:
            age_s = (now - parsed_build).total_seconds()
            if age_s > max_build_age:
                severity = _escalate(severity, "warning")
                alerts.append(
                    {
                        "code": "build_overdue",
                        "severity": "warning",
                        "message": (
                            f"Scheduled map build is overdue ({round(age_s / 3600.0, 2)}h since last build; "
                            f"limit {round(max_build_age / 3600.0, 2)}h)"
                        ),
                        "owner": "@provincetown-harbormaster",
                    }
                )

    if last_monitor_at is not None:
        parsed_mon = parse_timestamp_utc(last_monitor_at)
        max_mon_age = policy.monitor_interval_seconds * policy.overdue_multiplier
        if parsed_mon is not None:
            age_s = (now - parsed_mon).total_seconds()
            if age_s > max_mon_age:
                severity = _escalate(severity, "warning")
                alerts.append(
                    {
                        "code": "monitor_overdue",
                        "severity": "warning",
                        "message": (
                            f"Map monitor sweep is overdue ({round(age_s / 60.0, 1)}m since last sweep; "
                            f"limit {round(max_mon_age / 60.0, 1)}m)"
                        ),
                        "owner": "@provincetown-harbormaster",
                    }
                )

    monthly_usd = float(metrics_report.get("projected_monthly_cost_usd", 0.0) or 0.0)
    if monthly_usd >= policy.monthly_cost_critical_usd:
        severity = _escalate(severity, "critical")
        alerts.append(
            {
                "code": "monthly_cost_critical",
                "severity": "critical",
                "message": (
                    f"Projected monthly map cost ${monthly_usd:.2f} reached critical threshold "
                    f"${policy.monthly_cost_critical_usd:.2f}"
                ),
                "owner": "@petergene",
            }
        )
    elif monthly_usd >= policy.monthly_cost_warn_usd:
        severity = _escalate(severity, "warning")
        alerts.append(
            {
                "code": "monthly_cost_warning",
                "severity": "warning",
                "message": (
                    f"Projected monthly map cost ${monthly_usd:.2f} reached warning threshold "
                    f"${policy.monthly_cost_warn_usd:.2f}"
                ),
                "owner": "@petergene",
            }
        )

    monthly_egress_gb = float(metrics_report.get("projected_monthly_egress_gb", 0.0) or 0.0)
    if monthly_egress_gb >= policy.monthly_egress_critical_gb:
        severity = _escalate(severity, "critical")
        alerts.append(
            {
                "code": "monthly_egress_cdn_trigger",
                "severity": "critical",
                "message": (
                    f"Projected monthly delivery egress {monthly_egress_gb:.2f} GB reached CDN offload trigger "
                    f"({policy.monthly_egress_critical_gb:.0f} GB/mo)"
                ),
                "owner": "@petergene",
            }
        )
    elif monthly_egress_gb >= policy.monthly_egress_warn_gb:
        severity = _escalate(severity, "warning")
        alerts.append(
            {
                "code": "monthly_egress_warning",
                "severity": "warning",
                "message": (
                    f"Projected monthly delivery egress {monthly_egress_gb:.2f} GB reached warning threshold "
                    f"({policy.monthly_egress_warn_gb:.0f} GB/mo)"
                ),
                "owner": "@petergene",
            }
        )

    return severity, alerts


def dispatch_alert_webhook(
    webhook_url: str,
    payload: Mapping[str, Any],
    *,
    drill: bool = False,
    simulated_failure: bool = False,
    timeout_seconds: float = 10.0,
    allow_insecure_loopback: bool = False,
    extra_secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """Dispatch a secret-redacted JSON alert webhook without crashing callers on transport failure.

    Validates ``webhook_url`` eagerly even when ``drill=True`` or ``simulated_failure=True``,
    then suppresses external paging for drills and simulated failures.
    """
    validated_url = validate_alert_webhook_url(
        webhook_url, allow_insecure_loopback=allow_insecure_loopback
    )
    timeout_val = parse_positive_finite_float(timeout_seconds, "timeout_seconds")
    if drill or simulated_failure:
        return {
            "dispatched": False,
            "suppressed": True,
            "reason": "drill_or_simulated_failure",
            "status_code": None,
            "error": None,
        }

    extras = tuple(s for s in extra_secrets if isinstance(s, str) and len(s) >= 4)
    scrubbed_payload = redact_obj(dict(payload), extra_secrets=extras)
    try:
        serialized = json.dumps(scrubbed_payload, sort_keys=True, allow_nan=False)
    except RecursionError as exc:
        raise PipelineRejectionError(
            "Alert webhook payload nesting depth exceeds serialization limit",
            code="invalid_webhook_payload",
        ) from exc
    body_bytes = serialized.encode("utf-8")

    parsed = urlsplit(validated_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"

    conn: http.client.HTTPConnection
    if parsed.scheme.lower() == "https":
        conn = http.client.HTTPSConnection(
            host,
            port,
            timeout=timeout_val,
            context=ssl.create_default_context(),
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout_val)

    try:
        conn.request(
            "POST",
            target,
            body=body_bytes,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "provincetown-maps-monitor/1.0",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        try:
            resp.read(4096)
            status_code = resp.status
        finally:
            resp.close()
        dispatched = 200 <= status_code < 300
        return {
            "dispatched": dispatched,
            "suppressed": False,
            "status_code": status_code,
            "error": None if dispatched else f"Webhook returned HTTP {status_code}",
        }
    except Exception as exc:
        return {
            "dispatched": False,
            "suppressed": False,
            "status_code": None,
            "error": redact_pipeline_text(f"{type(exc).__name__}: {exc}", extra_secrets=extras),
        }
    finally:
        conn.close()


def run_pipeline_monitor(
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
    alert_policy: AlertPolicy = AlertPolicy(),
    webhook_url: str | None = None,
    allow_insecure_loopback_webhook: bool = False,
    consecutive_build_failures: int = 0,
    last_build_at: str | None = None,
    last_monitor_at: str | None = None,
    drill: bool = False,
    simulated_failure: bool = False,
    now_dt: datetime | None = None,
    extra_secrets: Iterable[str] = (),
    restricted_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Run read-only verification probes, evaluate alert rules, and optionally dispatch alerts."""
    validated_webhook_url: str | None = None
    if webhook_url is not None:
        validated_webhook_url = validate_alert_webhook_url(
            webhook_url, allow_insecure_loopback=allow_insecure_loopback_webhook
        )
    timeout_val = parse_positive_finite_float(timeout_seconds, "timeout_seconds")
    reject_if_restricted_path(published_dir, restricted_dir, label="published_dir")
    reject_if_restricted_path(candidate_dir, restricted_dir, label="candidate_dir")

    metrics = verify_published(
        base_url=base_url,
        published_dir=published_dir,
        published_store=published_store,
        published_list_client=published_list_client,
        candidates_store=candidates_store,
        candidate_dir=candidate_dir,
        edition=edition,
        catalog_root=catalog_root,
        origin=origin,
        timeout_seconds=timeout_val,
        restricted_dir=restricted_dir,
    )
    severity, alerts = evaluate_alerts(
        metrics,
        policy=alert_policy,
        consecutive_build_failures=consecutive_build_failures,
        last_build_at=last_build_at,
        last_monitor_at=last_monitor_at,
        now_dt=now_dt,
    )

    webhook_result: dict[str, Any] = {
        "dispatched": False,
        "suppressed": bool(drill or simulated_failure),
        "reason": (
            "not_configured"
            if not validated_webhook_url
            else ("no_alerts" if not alerts else None)
        ),
        "status_code": None,
        "error": None,
    }
    if validated_webhook_url and alerts:
        alert_payload = {
            "schema_version": 1,
            "service": "maps-monitor",
            "generated_at": utc_now_iso(),
            "severity": severity,
            "edition": metrics.get("edition"),
            "drill": bool(drill),
            "simulated_failure": bool(simulated_failure),
            "alerts": alerts,
            "summary": {
                "ok": metrics.get("ok"),
                "failure_count": metrics.get("failure_count"),
                "total_size_bytes": metrics.get("total_size_bytes"),
                "transfer_bytes": metrics.get("transfer_bytes"),
                "projected_monthly_cost_usd": metrics.get("projected_monthly_cost_usd"),
            },
        }
        webhook_result = dispatch_alert_webhook(
            validated_webhook_url,
            alert_payload,
            drill=drill,
            simulated_failure=simulated_failure,
            timeout_seconds=min(timeout_val, 15.0),
            allow_insecure_loopback=allow_insecure_loopback_webhook,
            extra_secrets=extra_secrets,
        )

    return {
        "schema_version": 1,
        "service": "maps-monitor",
        "generated_at": utc_now_iso(),
        "ok": severity != "critical",
        "passed": severity != "critical",
        "severity": severity,
        "status": severity,
        "edition": metrics.get("edition"),
        "drill": bool(drill),
        "simulated_failure": bool(simulated_failure),
        "duration_s": metrics.get("duration_s", 0.0),
        "verify_duration_s": metrics.get("verify_duration_s", 0.0),
        "total_size_bytes": metrics.get("total_size_bytes", 0),
        "transfer_bytes": metrics.get("transfer_bytes", 0),
        "projected_monthly_cost_usd": metrics.get("projected_monthly_cost_usd", 0.0),
        "alerts": alerts,
        "alert_count": len(alerts),
        "webhook": webhook_result,
        "metrics": metrics,
    }


def _railway_graphql(
    query: str,
    variables: Mapping[str, Any],
    *,
    api_token: str,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    body = json.dumps({"query": query, "variables": dict(variables)}).encode("utf-8")
    conn = http.client.HTTPSConnection(
        _RAILWAY_GRAPHQL_HOST,
        443,
        timeout=float(timeout_seconds),
        context=ssl.create_default_context(),
    )
    try:
        conn.request(
            "POST",
            _RAILWAY_GRAPHQL_PATH,
            body=body,
            headers={
                "Authorization": f"Bearer {api_token}",
                "Content-Type": "application/json",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        try:
            raw = resp.read()
            status = resp.status
        finally:
            resp.close()
    finally:
        conn.close()

    if status < 200 or status >= 300:
        raise PipelineConfigError(
            redact_pipeline_text(
                f"Railway GraphQL request failed with HTTP {status}",
                extra_secrets=(api_token,),
            ),
            code="railway_graphql_error",
        )
    try:
        parsed = json.loads(raw.decode("utf-8"))
        assert_max_json_depth(
            parsed,
            source="Railway GraphQL response",
            code="railway_graphql_error",
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        ValueError,
        PipelineRejectionError,
    ) as exc:
        raise PipelineConfigError(
            redact_pipeline_text(
                f"Railway GraphQL returned invalid JSON: {exc}",
                extra_secrets=(api_token,),
            ),
            code="railway_graphql_error",
        ) from exc
    if not isinstance(parsed, Mapping):
        raise PipelineConfigError(
            "Railway GraphQL returned non-object JSON payload",
            code="railway_graphql_error",
        )
    if parsed.get("errors"):
        raise PipelineConfigError(
            redact_pipeline_text(
                f"Railway GraphQL returned errors: {parsed['errors'][0].get('message', 'unknown')}",
                extra_secrets=(api_token,),
            ),
            code="railway_graphql_error",
        )
    return dict(parsed.get("data") or {})


def collect_railway_usage_report(
    project_id: str,
    environment_id: str,
    *,
    api_token: str | None = None,
    service_ids: Mapping[str, str] | None = None,
    bucket_ids: Mapping[str, str] | None = None,
    days: int = 7,
    timeout_seconds: float = 30.0,
    rates: RailwayPricingRates = RailwayPricingRates(),
) -> dict[str, Any]:
    """Out-of-band operator helper querying Railway GraphQL usage, HTTP status, and bucket metrics.

    Never invoked automatically inside Railway worker containers (containers never hold
    ``RAILWAY_API_TOKEN``).
    """
    token = (api_token or os.environ.get("RAILWAY_API_TOKEN") or "").strip()
    if not token:
        raise PipelineConfigError(
            "Out-of-band Railway telemetry requires an explicit api_token or RAILWAY_API_TOKEN env var",
            code="missing_railway_token",
        )

    end_dt = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(days=max(1, int(days)))
    measurements = ["CPU_USAGE", "MEMORY_USAGE_GB", "NETWORK_TX_GB", "NETWORK_RX_GB"]

    est_data = _railway_graphql(
        """
        query EstUsage($projectId: String!, $measurements: [MetricMeasurement!]!) {
          estimatedUsage(projectId: $projectId, measurements: $measurements) {
            measurement
            estimatedValue
          }
        }
        """,
        {"projectId": project_id, "measurements": measurements},
        api_token=token,
        timeout_seconds=timeout_seconds,
    )
    usage_data = _railway_graphql(
        """
        query ProjectUsage($projectId: String!, $startDate: DateTime!, $endDate: DateTime!, $measurements: [MetricMeasurement!]!) {
          usage(projectId: $projectId, startDate: $startDate, endDate: $endDate, groupBy: [SERVICE_ID], measurements: $measurements) {
            measurement
            value
            tags { serviceId }
          }
        }
        """,
        {
            "projectId": project_id,
            "startDate": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endDate": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "measurements": measurements,
        },
        api_token=token,
        timeout_seconds=timeout_seconds,
    )

    estimated_map: dict[str, float] = {}
    for row in est_data.get("estimatedUsage") or []:
        estimated_map[str(row.get("measurement"))] = float(row.get("estimatedValue") or 0.0)

    estimated_compute_usd = (
        estimated_map.get("CPU_USAGE", 0.0) * (rates.cpu_usd_per_vcpu_month / _MINUTES_PER_MONTH)
        + estimated_map.get("MEMORY_USAGE_GB", 0.0) * (rates.ram_usd_per_gb_month / _MINUTES_PER_MONTH)
    )
    estimated_egress_usd = estimated_map.get("NETWORK_TX_GB", 0.0) * rates.service_egress_usd_per_gb

    buckets_summary: dict[str, Any] = {}
    for b_name, b_id in (bucket_ids or {}).items():
        b_data = _railway_graphql(
            """
            query BucketDetails($bucketId: String!, $envId: String!) {
              bucketInstanceDetails(bucketId: $bucketId, environmentId: $envId) {
                isAccessSuspended
                objectCount
                sizeBytes
              }
            }
            """,
            {"bucketId": b_id, "envId": environment_id},
            api_token=token,
            timeout_seconds=timeout_seconds,
        )
        buckets_summary[b_name] = b_data.get("bucketInstanceDetails")

    executions_summary: dict[str, Any] = {}
    http_status_summary: dict[str, Any] = {}
    for svc_name, svc_id in (service_ids or {}).items():
        ex_data = _railway_graphql(
            """
            query Execs($envId: String!, $svcId: String!) {
              deploymentInstanceExecutions(input: { environmentId: $envId, serviceId: $svcId }, first: 10) {
                edges { node { id status exitCode trigger createdAt completedAt } }
              }
            }
            """,
            {"envId": environment_id, "svcId": svc_id},
            api_token=token,
            timeout_seconds=timeout_seconds,
        )
        edges = ((ex_data.get("deploymentInstanceExecutions") or {}).get("edges")) or []
        executions_summary[svc_name] = [edge.get("node") for edge in edges]

        if "delivery" in svc_name:
            http_data = _railway_graphql(
                """
                query HttpStatus($envId: String!, $svcId: String!, $startDate: DateTime!, $endDate: DateTime!) {
                  httpMetricsGroupedByStatus(environmentId: $envId, serviceId: $svcId, startDate: $startDate, endDate: $endDate) {
                    statusCode
                    samples { value }
                  }
                }
                """,
                {
                    "envId": environment_id,
                    "svcId": svc_id,
                    "startDate": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "endDate": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
                api_token=token,
                timeout_seconds=timeout_seconds,
            )
            totals: dict[str, int] = {}
            for group in http_data.get("httpMetricsGroupedByStatus") or []:
                code = str(group.get("statusCode"))
                totals[code] = sum(int(s.get("value") or 0) for s in (group.get("samples") or []))
            http_status_summary[svc_name] = totals

    return {
        "schema_version": 1,
        "generated_at": utc_now_iso(),
        "project_id": project_id,
        "environment_id": environment_id,
        "window_days": max(1, int(days)),
        "estimated_monthly_measurements": estimated_map,
        "estimated_monthly_compute_usd": round(estimated_compute_usd, 6),
        "estimated_monthly_egress_usd": round(estimated_egress_usd, 6),
        "estimated_monthly_total_usd": round(estimated_compute_usd + estimated_egress_usd, 6),
        "service_usage": usage_data.get("usage") or [],
        "buckets": buckets_summary,
        "executions": executions_summary,
        "http_status_totals": http_status_summary,
    }
