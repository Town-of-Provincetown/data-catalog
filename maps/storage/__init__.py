"""Pure-stdlib V5 map object storage topology, SigV4 S3 client, recovery, and cost modeling."""

from __future__ import annotations

from typing import Any

_COST_EXPORTS = frozenset(
    {
        "BYTES_PER_GB",
        "DEFAULT_SCENARIOS",
        "CostBreakdown",
        "CostScenario",
        "RailwayPricingRates",
        "estimate_monthly_cost",
        "fixture_cost_report",
        "format_markdown_summary",
    }
)
from maps.storage.errors import (
    NotModifiedError,
    ObjectNotFoundError,
    PreconditionFailedError,
    RangeNotSatisfiableError,
    StorageConfigurationError,
    StorageError,
    StoragePermissionError,
    StorageRequestError,
    redact_secrets,
)
from maps.storage.fs_store import FilesystemObjectStore
from maps.storage.keys import (
    BucketZone,
    candidate_asset_key,
    candidate_manifest_key,
    candidate_report_key,
    candidate_tmp_key,
    content_type_for_filename,
    is_immutable_published_key,
    parse_published_edition_key,
    published_current_pointer_key,
    published_edition_key,
    published_history_key,
    published_manifest_key,
    restricted_backup_key,
    restricted_original_key,
    restricted_working_key,
    validate_asset_id,
    validate_backup_timestamp,
    validate_build_id,
    validate_dataset_id,
    validate_edition,
    validate_filename,
    validate_key_for_zone,
    validate_prefix_for_zone,
    validate_service_name,
)
from maps.storage.local_s3 import (
    CredentialRegistry,
    LocalS3V4Server,
    Principal,
    ServerMetrics,
)
from maps.storage.policy import (
    ROLE_POLICY,
    BucketConfig,
    PrincipalRole,
    StorageOperation,
    TopologyConfig,
    is_operation_allowed,
)
from maps.storage.recovery import (
    PointerSwitchResult,
    RestoredAsset,
    RestoreReport,
    restore_edition_isolated,
    switch_manifest_pointer,
)
from maps.storage.s3v4 import S3V4Client
from maps.storage.sigv4 import (
    EMPTY_PAYLOAD_SHA256,
    SigV4AuthError,
    canonical_query_string,
    canonical_uri,
    derive_signing_key,
    sha256_hex,
    sign_s3_request,
    verify_s3_request,
)
from maps.storage.store import (
    ByteStream,
    ListObjectsResult,
    ObjectMetadata,
    ObjectResponse,
    ObjectStore,
    RetentionPolicy,
    ScopedObjectStore,
    edition_sort_key,
    if_match_matches,
    if_none_match_matches,
    normalize_strong_etag,
    select_prunable_editions,
)

__all__ = [
    "BYTES_PER_GB",
    "BucketConfig",
    "BucketZone",
    "ByteStream",
    "CostBreakdown",
    "CostScenario",
    "CredentialRegistry",
    "DEFAULT_SCENARIOS",
    "EMPTY_PAYLOAD_SHA256",
    "FilesystemObjectStore",
    "ListObjectsResult",
    "LocalS3V4Server",
    "NotModifiedError",
    "ObjectMetadata",
    "ObjectNotFoundError",
    "ObjectResponse",
    "ObjectStore",
    "PointerSwitchResult",
    "PreconditionFailedError",
    "Principal",
    "PrincipalRole",
    "ROLE_POLICY",
    "RailwayPricingRates",
    "RangeNotSatisfiableError",
    "RestoreReport",
    "RestoredAsset",
    "RetentionPolicy",
    "S3V4Client",
    "ScopedObjectStore",
    "ServerMetrics",
    "SigV4AuthError",
    "StorageConfigurationError",
    "StorageError",
    "StorageOperation",
    "StoragePermissionError",
    "StorageRequestError",
    "TopologyConfig",
    "canonical_query_string",
    "canonical_uri",
    "candidate_asset_key",
    "candidate_manifest_key",
    "candidate_report_key",
    "candidate_tmp_key",
    "content_type_for_filename",
    "derive_signing_key",
    "edition_sort_key",
    "estimate_monthly_cost",
    "fixture_cost_report",
    "format_markdown_summary",
    "if_match_matches",
    "if_none_match_matches",
    "is_immutable_published_key",
    "is_operation_allowed",
    "normalize_strong_etag",
    "parse_published_edition_key",
    "published_current_pointer_key",
    "published_edition_key",
    "published_history_key",
    "published_manifest_key",
    "redact_secrets",
    "restore_edition_isolated",
    "restricted_backup_key",
    "restricted_original_key",
    "restricted_working_key",
    "select_prunable_editions",
    "sha256_hex",
    "sign_s3_request",
    "switch_manifest_pointer",
    "validate_asset_id",
    "validate_backup_timestamp",
    "validate_build_id",
    "validate_dataset_id",
    "validate_edition",
    "validate_filename",
    "validate_key_for_zone",
    "validate_prefix_for_zone",
    "validate_service_name",
    "verify_s3_request",
]


def __getattr__(name: str) -> Any:
    if name in _COST_EXPORTS:
        from maps.storage import cost as _cost

        return getattr(_cost, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

