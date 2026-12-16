"""Automated V5 map build, pre-publish validation, monitoring, retention, and rollback pipeline.

Pure Python 3.12 stdlib at import time; ``maps.validate`` is imported lazily inside manifest
validation calls so bare stdlib environments can safely import ``maps.pipeline``.
"""

from __future__ import annotations

from maps.pipeline.config import (
    DEFAULT_CANDIDATE_EXPIRY_DAYS,
    DEFAULT_HTTP_TIMEOUT_SECONDS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    DEFAULT_RETAIN_EDITIONS,
    DEFAULT_TMP_EXPIRY_DAYS,
    DEFAULT_UPLOAD_TIMEOUT_SECONDS,
    AlertPolicy,
    MonitorConfig,
    PipelineConfig,
    validate_alert_webhook_url,
)
from maps.pipeline.errors import (
    PipelineConfigError,
    PipelineRejectionError,
    redact_obj,
    redact_pipeline_text,
)
from maps.pipeline.monitor import (
    collect_railway_usage_report,
    dispatch_alert_webhook,
    evaluate_alerts,
    run_pipeline_monitor,
)
from maps.pipeline.publish import (
    check_pierkeeper_runtime_urls,
    publish_candidate_s3,
    publish_edition,
)
from maps.pipeline.retention import (
    apply_retention,
    apply_retention_s3,
    cleanup_editions,
)
from maps.pipeline.rollback import rollback_edition, rollback_published_s3
from maps.pipeline.runner import (
    log_event,
    run_failed_build_drill,
    run_worker_build,
    run_worker_monitor,
    run_worker_retention,
)
from maps.pipeline.stage import VALID_FAILURE_MODES, stage_candidate, stage_candidate_s3
from maps.pipeline.verify import collect_release_metrics, verify_published

__all__ = [
    "AlertPolicy",
    "DEFAULT_CANDIDATE_EXPIRY_DAYS",
    "DEFAULT_HTTP_TIMEOUT_SECONDS",
    "DEFAULT_READ_TIMEOUT_SECONDS",
    "DEFAULT_RETAIN_EDITIONS",
    "DEFAULT_TMP_EXPIRY_DAYS",
    "DEFAULT_UPLOAD_TIMEOUT_SECONDS",
    "MonitorConfig",
    "PipelineConfig",
    "PipelineConfigError",
    "PipelineRejectionError",
    "VALID_FAILURE_MODES",
    "apply_retention",
    "apply_retention_s3",
    "check_pierkeeper_runtime_urls",
    "cleanup_editions",
    "collect_railway_usage_report",
    "collect_release_metrics",
    "dispatch_alert_webhook",
    "evaluate_alerts",
    "log_event",
    "publish_candidate_s3",
    "publish_edition",
    "redact_obj",
    "redact_pipeline_text",
    "rollback_edition",
    "rollback_published_s3",
    "run_failed_build_drill",
    "run_pipeline_monitor",
    "run_worker_build",
    "run_worker_monitor",
    "run_worker_retention",
    "stage_candidate",
    "stage_candidate_s3",
    "validate_alert_webhook_url",
    "verify_published",
]
