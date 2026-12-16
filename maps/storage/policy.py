"""Role-scoped access policy, bucket configuration, and fail-fast env loaders."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from urllib.parse import urlsplit

from maps.storage.errors import StorageConfigurationError, StoragePermissionError
from maps.storage.keys import BucketZone


class PrincipalRole(str, Enum):
    """Least-privilege storage principals for V5 map storage and delivery."""

    DELIVERY = "delivery"
    BUILDER = "builder"
    STEWARD = "steward"


class StorageOperation(str, Enum):
    """Canonical S3-compatible operations enforced by ROLE_POLICY."""

    HEAD = "HeadObject"
    GET = "GetObject"
    PUT = "PutObject"
    DELETE = "DeleteObject"
    LIST = "ListBucket"


_ALL_OPS: frozenset[StorageOperation] = frozenset(
    {
        StorageOperation.HEAD,
        StorageOperation.GET,
        StorageOperation.PUT,
        StorageOperation.DELETE,
        StorageOperation.LIST,
    }
)

ROLE_POLICY: Mapping[PrincipalRole, Mapping[BucketZone, frozenset[StorageOperation]]] = (
    MappingProxyType(
        {
            PrincipalRole.DELIVERY: MappingProxyType(
                {
                    BucketZone.PUBLISHED: frozenset(
                        {StorageOperation.HEAD, StorageOperation.GET}
                    ),
                }
            ),
            PrincipalRole.BUILDER: MappingProxyType(
                {
                    BucketZone.CANDIDATES: _ALL_OPS,
                    BucketZone.PUBLISHED: frozenset(
                        {
                            StorageOperation.HEAD,
                            StorageOperation.GET,
                            StorageOperation.PUT,
                            StorageOperation.LIST,
                        }
                    ),
                }
            ),
            PrincipalRole.STEWARD: MappingProxyType(
                {
                    BucketZone.CANDIDATES: _ALL_OPS,
                    BucketZone.PUBLISHED: _ALL_OPS,
                    BucketZone.RESTRICTED: _ALL_OPS,
                }
            ),
        }
    )
)


def is_operation_allowed(
    role: PrincipalRole,
    zone: BucketZone,
    operation: StorageOperation,
    *,
    allow_retention_delete: bool = False,
) -> bool:
    """Return True iff role is authorized to execute operation on zone."""
    allowed = ROLE_POLICY.get(role, {}).get(zone, frozenset())
    if operation in allowed:
        return True
    if (
        allow_retention_delete
        and role is PrincipalRole.BUILDER
        and zone is BucketZone.PUBLISHED
        and operation is StorageOperation.DELETE
    ):
        return True
    return False


_VALID_ADDRESSING_STYLES = frozenset({"auto", "virtual", "path"})


def _is_placeholder(value: str) -> bool:
    stripped = value.strip()
    return (stripped.startswith("<") and stripped.endswith(">")) or (
        stripped.startswith("${{") and stripped.endswith("}}")
    )


@dataclass(frozen=True)
class BucketConfig:
    """Connection and SigV4 credentials for a single S3-compatible bucket zone."""

    zone: BucketZone
    bucket: str
    endpoint: str
    access_key_id: str
    secret_access_key: str
    region: str = "auto"
    addressing_style: str = "auto"
    connect_host: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.zone, BucketZone):
            raise StorageConfigurationError(f"Invalid bucket zone: {self.zone!r}")
        if (
            not self.bucket
            or any(ch.isspace() or ch in ("/", "\\") for ch in self.bucket)
            or _is_placeholder(self.bucket)
        ):
            raise StorageConfigurationError(
                f"Invalid bucket name for zone {self.zone.value!r}"
            )
        if _is_placeholder(self.endpoint) or any(
            ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in self.endpoint
        ):
            raise StorageConfigurationError(
                f"Invalid endpoint URL for zone {self.zone.value!r}: expected http(s)://host"
            )
        parsed = urlsplit(self.endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise StorageConfigurationError(
                f"Invalid endpoint URL for zone {self.zone.value!r}: expected http(s)://host"
            )
        if (
            parsed.username is not None
            or parsed.password is not None
            or "@" in parsed.netloc
        ):
            raise StorageConfigurationError(
                f"Endpoint URL for zone {self.zone.value!r} must not contain userinfo credentials"
            )
        if (
            parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or "?" in self.endpoint
            or "#" in self.endpoint
        ):
            raise StorageConfigurationError(
                f"Endpoint URL for zone {self.zone.value!r} must not contain path, query, or fragment"
            )
        try:
            _ = parsed.port
        except ValueError as exc:
            raise StorageConfigurationError(
                f"Invalid endpoint port for zone {self.zone.value!r}"
            ) from exc
        if not self.access_key_id or _is_placeholder(self.access_key_id):
            raise StorageConfigurationError(
                f"Missing or placeholder access_key_id for zone {self.zone.value!r}"
            )
        if not self.secret_access_key or _is_placeholder(self.secret_access_key):
            raise StorageConfigurationError(
                f"Missing or placeholder secret_access_key for zone {self.zone.value!r}"
            )
        if self.addressing_style not in _VALID_ADDRESSING_STYLES:
            raise StorageConfigurationError(
                f"Invalid addressing_style {self.addressing_style!r}; "
                f"expected one of {sorted(_VALID_ADDRESSING_STYLES)}"
            )
        if not self.region or not self.region.strip():
            raise StorageConfigurationError(
                f"Region must be non-empty for zone {self.zone.value!r}"
            )
        if self.connect_host is not None and not self.connect_host.strip():
            raise StorageConfigurationError(
                f"connect_host must be non-empty when provided for zone {self.zone.value!r}"
            )

    def __repr__(self) -> str:
        return (
            f"BucketConfig(zone={self.zone!r}, bucket={self.bucket!r}, "
            f"endpoint={self.endpoint!r}, access_key_id='[REDACTED]', "
            f"secret_access_key='[REDACTED]', region={self.region!r}, "
            f"addressing_style={self.addressing_style!r}, "
            f"connect_host={self.connect_host!r})"
        )


def _env_keys_with_prefix(environ: Mapping[str, str], prefix: str) -> list[str]:
    """Return all environment variable names starting with prefix, even if blank."""
    return sorted(key for key in environ if key.startswith(prefix))


def _env_has_prefix(environ: Mapping[str, str], prefix: str) -> list[str]:
    return sorted(
        key
        for key, value in environ.items()
        if key.startswith(prefix) and str(value).strip() != ""
    )


def _first_env(environ: Mapping[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        val = str(environ.get(name, "")).strip()
        if val:
            return val
    return ""


def _resolve_credential_pair(
    environ: Mapping[str, str],
    pairs: tuple[tuple[str, str], ...],
    *,
    zone: BucketZone,
    read_only_only: bool = False,
) -> tuple[str, str]:
    """Resolve (access_key_id, secret_access_key) as a strictly coupled namespace pair."""
    for ak_name, sk_name in pairs:
        ak_val = str(environ.get(ak_name, "")).strip()
        sk_val = str(environ.get(sk_name, "")).strip()
        if ak_val and sk_val:
            return ak_val, sk_val
        if bool(ak_val) != bool(sk_val):
            raise StorageConfigurationError(
                f"Incomplete credential pair for zone {zone.value!r}: "
                f"{ak_name} and {sk_name} must both be set together"
            )
    if read_only_only and (
        str(environ.get("ACCESS_KEY_ID", "")).strip()
        or str(environ.get("SECRET_ACCESS_KEY", "")).strip()
    ):
        raise StorageConfigurationError(
            f"Delivery role for zone {zone.value!r} refuses read-write fallback credentials "
            "(ACCESS_KEY_ID/SECRET_ACCESS_KEY); configure paired MAPS_PUBLISHED_* or READ_ONLY_* credentials"
        )
    return "", ""


def _load_zone_from_env(
    environ: Mapping[str, str],
    zone: BucketZone,
    prefix: str,
    *,
    allow_railway_fallbacks: bool = False,
    prefer_read_only_fallback: bool = False,
) -> BucketConfig:
    endpoint_keys = (
        (f"{prefix}ENDPOINT", "AWS_ENDPOINT_URL_S3", "ENDPOINT")
        if allow_railway_fallbacks
        else (f"{prefix}ENDPOINT",)
    )
    bucket_keys = (
        (f"{prefix}BUCKET", "AWS_S3_BUCKET_NAME", "BUCKET")
        if allow_railway_fallbacks
        else (f"{prefix}BUCKET",)
    )
    region_keys = (
        (f"{prefix}REGION", "AWS_DEFAULT_REGION", "REGION")
        if allow_railway_fallbacks
        else (f"{prefix}REGION",)
    )
    if allow_railway_fallbacks and prefer_read_only_fallback:
        cred_pairs: tuple[tuple[str, str], ...] = (
            (f"{prefix}ACCESS_KEY_ID", f"{prefix}SECRET_ACCESS_KEY"),
            ("READ_ONLY_ACCESS_KEY_ID", "READ_ONLY_SECRET_ACCESS_KEY"),
        )
    elif allow_railway_fallbacks:
        cred_pairs = (
            (f"{prefix}ACCESS_KEY_ID", f"{prefix}SECRET_ACCESS_KEY"),
            ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY"),
        )
    else:
        cred_pairs = ((f"{prefix}ACCESS_KEY_ID", f"{prefix}SECRET_ACCESS_KEY"),)

    endpoint = _first_env(environ, endpoint_keys)
    bucket = _first_env(environ, bucket_keys)
    region = _first_env(environ, region_keys) or "auto"
    access_key_id, secret_access_key = _resolve_credential_pair(
        environ,
        cred_pairs,
        zone=zone,
        read_only_only=allow_railway_fallbacks and prefer_read_only_fallback,
    )
    addressing_style = (
        _first_env(environ, (f"{prefix}ADDRESSING_STYLE", "MAPS_S3_ADDRESSING_STYLE"))
        or "auto"
    )
    connect_host = (
        _first_env(environ, (f"{prefix}CONNECT_HOST", "MAPS_S3_CONNECT_HOST")) or None
    )

    missing: list[str] = []
    if not endpoint:
        missing.append(endpoint_keys[0])
    if not bucket:
        missing.append(bucket_keys[0])
    if not access_key_id:
        missing.append(cred_pairs[0][0])
    if not secret_access_key:
        missing.append(cred_pairs[0][1])
    if missing:
        raise StorageConfigurationError(
            f"Missing required environment variable(s) for zone {zone.value!r}: "
            + ", ".join(missing)
        )

    return BucketConfig(
        zone=zone,
        bucket=bucket,
        endpoint=endpoint,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        region=region,
        addressing_style=addressing_style,
        connect_host=connect_host,
    )


def _ensure_distinct_buckets(buckets: Mapping[BucketZone, BucketConfig]) -> None:
    seen: dict[str, BucketZone] = {}
    for zone, cfg in buckets.items():
        prior = seen.get(cfg.bucket)
        if prior is not None:
            raise StorageConfigurationError(
                f"Bucket collision detected: zones {prior.value!r} and {zone.value!r} "
                f"must not share bucket {cfg.bucket!r}"
            )
        seen[cfg.bucket] = zone


@dataclass(frozen=True)
class TopologyConfig:
    """Validated multi-bucket topology bound to a single principal role."""

    role: PrincipalRole
    buckets: Mapping[BucketZone, BucketConfig]

    def __post_init__(self) -> None:
        if not isinstance(self.role, PrincipalRole):
            raise StorageConfigurationError(f"Invalid principal role: {self.role!r}")
        allowed_zones = set(ROLE_POLICY[self.role].keys())
        for zone, cfg in self.buckets.items():
            if zone not in allowed_zones:
                raise StorageConfigurationError(
                    f"Role {self.role.value!r} must not hold configuration for zone {zone.value!r}"
                )
            if cfg.zone is not zone:
                raise StorageConfigurationError(
                    f"BucketConfig zone {cfg.zone.value!r} does not match map key {zone.value!r}"
                )
        _ensure_distinct_buckets(self.buckets)
        object.__setattr__(self, "buckets", MappingProxyType(dict(self.buckets)))

    def get_bucket(self, zone: BucketZone) -> BucketConfig:
        """Return BucketConfig for zone or raise StoragePermissionError if unauthorized."""
        if zone not in ROLE_POLICY[self.role]:
            raise StoragePermissionError(
                f"Role {self.role.value!r} has zero access to zone {zone.value!r}",
                code="AccessDenied",
                status=403,
            )
        cfg = self.buckets.get(zone)
        if cfg is None:
            raise StorageConfigurationError(
                f"Zone {zone.value!r} is not configured in this topology"
            )
        return cfg

    @classmethod
    def for_delivery_from_env(
        cls, environ: Mapping[str, str] | None = None
    ) -> TopologyConfig:
        """Load delivery topology (map-published ONLY); fail fast if candidate/restricted vars exist."""
        env = os.environ if environ is None else environ
        leaked_candidates = _env_keys_with_prefix(env, "MAPS_CANDIDATES_")
        leaked_restricted = _env_keys_with_prefix(env, "MAPS_RESTRICTED_")
        if leaked_candidates or leaked_restricted:
            leaked = leaked_candidates + leaked_restricted
            raise StorageConfigurationError(
                "Delivery service refuses to start with non-published bucket variables present: "
                + ", ".join(leaked)
            )
        published = _load_zone_from_env(
            env,
            BucketZone.PUBLISHED,
            "MAPS_PUBLISHED_",
            allow_railway_fallbacks=True,
            prefer_read_only_fallback=True,
        )
        return cls(role=PrincipalRole.DELIVERY, buckets={BucketZone.PUBLISHED: published})

    @classmethod
    def for_builder_from_env(
        cls, environ: Mapping[str, str] | None = None
    ) -> TopologyConfig:
        """Load builder topology (distinct candidates + published); fail fast if restricted vars exist."""
        env = os.environ if environ is None else environ
        leaked_restricted = _env_keys_with_prefix(env, "MAPS_RESTRICTED_")
        if leaked_restricted:
            raise StorageConfigurationError(
                "Builder service refuses to start with restricted bucket variables present: "
                + ", ".join(leaked_restricted)
            )
        candidates = _load_zone_from_env(
            env,
            BucketZone.CANDIDATES,
            "MAPS_CANDIDATES_",
            allow_railway_fallbacks=False,
        )
        published = _load_zone_from_env(
            env,
            BucketZone.PUBLISHED,
            "MAPS_PUBLISHED_",
            allow_railway_fallbacks=False,
        )
        return cls(
            role=PrincipalRole.BUILDER,
            buckets={
                BucketZone.CANDIDATES: candidates,
                BucketZone.PUBLISHED: published,
            },
        )

    @classmethod
    def for_steward_from_env(
        cls, environ: Mapping[str, str] | None = None
    ) -> TopologyConfig:
        """Load steward topology across all configured zones, enforcing distinct bucket names."""
        env = os.environ if environ is None else environ
        zone_prefixes = (
            (BucketZone.CANDIDATES, "MAPS_CANDIDATES_"),
            (BucketZone.PUBLISHED, "MAPS_PUBLISHED_"),
            (BucketZone.RESTRICTED, "MAPS_RESTRICTED_"),
        )
        buckets: dict[BucketZone, BucketConfig] = {}
        for zone, prefix in zone_prefixes:
            if _env_has_prefix(env, prefix):
                buckets[zone] = _load_zone_from_env(
                    env,
                    zone,
                    prefix,
                    allow_railway_fallbacks=False,
                )
        if not buckets:
            raise StorageConfigurationError(
                "Steward topology requires at least one configured zone "
                "(MAPS_CANDIDATES_*, MAPS_PUBLISHED_*, or MAPS_RESTRICTED_*)"
            )
        return cls(role=PrincipalRole.STEWARD, buckets=buckets)
