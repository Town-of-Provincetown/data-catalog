"""Environment-driven delivery service configuration and fail-fast store construction."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from maps.server.cors import CorsPolicy
from maps.storage.errors import StorageConfigurationError
from maps.storage.fs_store import FilesystemObjectStore
from maps.storage.keys import BucketZone
from maps.storage.policy import PrincipalRole, TopologyConfig
from maps.storage.s3v4 import S3V4Client
from maps.storage.store import ScopedObjectStore

_MAX_CONFIG_INT_DIGITS = 20
_ASCII_INT_RE = re.compile(rf"\A[0-9]{{1,{_MAX_CONFIG_INT_DIGITS}}}\Z", re.ASCII)

PRODUCTION_DEFAULT_ORIGINS: tuple[str, ...] = (
    "https://town-of-provincetown.github.io",
)
DEVELOPMENT_DEFAULT_ORIGINS: tuple[str, ...] = (
    "https://town-of-provincetown.github.io",
    "http://127.0.0.1:*",
    "http://localhost:*",
)


def _preview_value(raw: str, limit: int = 64) -> str:
    return raw if len(raw) <= limit else f"{raw[:limit]}...({len(raw)} chars)"


def _parse_ascii_int(raw: str, name: str) -> int:
    trimmed = raw.strip()
    if not _ASCII_INT_RE.fullmatch(trimmed):
        raise StorageConfigurationError(
            f"Invalid {name} value (expected ASCII integer): {_preview_value(raw)!r}"
        )
    try:
        return int(trimmed)
    except ValueError as exc:
        raise StorageConfigurationError(
            f"Invalid {name} value: {_preview_value(raw)!r}"
        ) from exc


def _parse_ascii_port(raw: str) -> int:
    port = _parse_ascii_int(raw, "PORT")
    if not (1 <= port <= 65535):
        raise StorageConfigurationError(f"PORT out of range 1..65535: {port}")
    return port


def _parse_positive_float(raw: str, name: str) -> float:
    trimmed = raw.strip()
    try:
        value = float(trimmed)
    except ValueError as exc:
        raise StorageConfigurationError(f"Invalid {name} value: {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise StorageConfigurationError(f"{name} must be a finite number > 0: {raw!r}")
    return value


def _parse_origins_csv(raw: str) -> tuple[str, ...]:
    items = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not items:
        raise StorageConfigurationError(
            "CORS allowed origins configuration cannot be empty"
        )
    return items


@dataclass(frozen=True)
class DeliveryConfig:
    """Validated runtime configuration for the read-only map HTTP delivery service."""

    host: str = "0.0.0.0"
    port: int = 8080
    env: str = "development"
    allowed_origins: tuple[str, ...] = DEVELOPMENT_DEFAULT_ORIGINS
    public_base_url: str = ""
    socket_timeout_seconds: float = 30.0
    immutable_max_age: int = 31536000
    current_manifest_max_age: int = 60
    chunk_size: int = 65536
    local_published_dir: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.host, str) or not self.host.strip() or any(
            ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in self.host
        ):
            raise StorageConfigurationError(f"Invalid MAPS_HOST value: {self.host!r}")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not (1 <= self.port <= 65535):
            raise StorageConfigurationError(f"Invalid port (expected 1..65535): {self.port!r}")
        normalized_env = str(self.env).strip().lower()
        if not normalized_env:
            raise StorageConfigurationError("MAPS_ENV must be non-empty")
        object.__setattr__(self, "env", normalized_env)

        if (
            isinstance(self.socket_timeout_seconds, bool)
            or not isinstance(self.socket_timeout_seconds, (int, float))
            or not math.isfinite(float(self.socket_timeout_seconds))
            or float(self.socket_timeout_seconds) <= 0
        ):
            raise StorageConfigurationError(
                f"socket_timeout_seconds must be finite and > 0: {self.socket_timeout_seconds!r}"
            )
        object.__setattr__(self, "socket_timeout_seconds", float(self.socket_timeout_seconds))

        for field_name, min_val in (
            ("immutable_max_age", 0),
            ("current_manifest_max_age", 0),
            ("chunk_size", 1024),
        ):
            val = getattr(self, field_name)
            if isinstance(val, bool) or not isinstance(val, int) or val < min_val:
                raise StorageConfigurationError(
                    f"{field_name} must be an integer >= {min_val}: {val!r}"
                )

        if self.local_published_dir is not None:
            resolved_path = Path(self.local_published_dir)
            object.__setattr__(self, "local_published_dir", resolved_path)
            if self.env == "production":
                raise StorageConfigurationError(
                    "MAPS_LOCAL_PUBLISHED_DIR is forbidden when MAPS_ENV=production"
                )

        if self.public_base_url:
            if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in self.public_base_url):
                raise StorageConfigurationError("MAPS_PUBLIC_BASE_URL contains illegal characters")
            parsed = urlsplit(self.public_base_url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise StorageConfigurationError(
                    "MAPS_PUBLIC_BASE_URL must be a valid http(s) URL"
                )
            if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
                raise StorageConfigurationError(
                    "MAPS_PUBLIC_BASE_URL must not contain userinfo credentials"
                )

        origins_tuple = tuple(self.allowed_origins)
        object.__setattr__(self, "allowed_origins", origins_tuple)
        try:
            CorsPolicy(origins_tuple)
        except ValueError as exc:
            raise StorageConfigurationError(str(exc)) from exc

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> DeliveryConfig:
        """Load and validate DeliveryConfig from environment variables."""
        env = os.environ if environ is None else environ

        maps_env = str(env.get("MAPS_ENV", "development")).strip().lower() or "development"
        port = _parse_ascii_port(str(env.get("PORT", "8080")))
        host = str(env.get("MAPS_HOST", "0.0.0.0")).strip()

        raw_origins = env.get("MAPS_ALLOWED_ORIGINS")
        if raw_origins is None:
            raw_origins = env.get("MAPS_CORS_ALLOWED_ORIGINS")
        if raw_origins is not None and str(raw_origins).strip() != "":
            allowed_origins = _parse_origins_csv(str(raw_origins))
        elif raw_origins is not None and str(raw_origins) != "":
            raise StorageConfigurationError(
                "MAPS_ALLOWED_ORIGINS cannot be set to whitespace only"
            )
        else:
            allowed_origins = (
                PRODUCTION_DEFAULT_ORIGINS
                if maps_env == "production"
                else DEVELOPMENT_DEFAULT_ORIGINS
            )

        public_base_url = str(env.get("MAPS_PUBLIC_BASE_URL", "")).strip()
        socket_timeout = _parse_positive_float(
            str(env.get("MAPS_SOCKET_TIMEOUT_SECONDS", "30.0")),
            "MAPS_SOCKET_TIMEOUT_SECONDS",
        )

        raw_chunk = env.get("MAPS_CHUNK_SIZE")
        if raw_chunk is not None and str(raw_chunk).strip() != "":
            chunk_size = _parse_ascii_int(str(raw_chunk), "MAPS_CHUNK_SIZE")
        else:
            chunk_size = 65536

        raw_local_dir = str(env.get("MAPS_LOCAL_PUBLISHED_DIR", "")).strip()
        local_published_dir = Path(raw_local_dir) if raw_local_dir else None

        return cls(
            host=host,
            port=port,
            env=maps_env,
            allowed_origins=allowed_origins,
            public_base_url=public_base_url,
            socket_timeout_seconds=socket_timeout,
            chunk_size=chunk_size,
            local_published_dir=local_published_dir,
        )


def _assert_no_non_published_env_vars(environ: Mapping[str, str]) -> None:
    leaked = sorted(
        key
        for key in environ
        if key.startswith("MAPS_CANDIDATES_") or key.startswith("MAPS_RESTRICTED_")
    )
    if leaked:
        raise StorageConfigurationError(
            "Delivery service refuses to start with non-published bucket variables present: "
            + ", ".join(leaked)
        )


def build_published_store_from_env(
    config: DeliveryConfig,
    environ: Mapping[str, str] | None = None,
) -> ScopedObjectStore:
    """Build a strictly read-only ``ScopedObjectStore(role=DELIVERY, zone=PUBLISHED)``.

    Fails fast if ANY ``MAPS_CANDIDATES_*`` or ``MAPS_RESTRICTED_*`` variable is present,
    even in local filesystem mode, and refuses ``MAPS_LOCAL_PUBLISHED_DIR`` in production.
    """
    env = os.environ if environ is None else environ
    _assert_no_non_published_env_vars(env)

    if config.local_published_dir is not None:
        if config.env == "production":
            raise StorageConfigurationError(
                "MAPS_LOCAL_PUBLISHED_DIR is forbidden when MAPS_ENV=production"
            )
        fs_store = FilesystemObjectStore(
            config.local_published_dir, zone=BucketZone.PUBLISHED
        )
        return ScopedObjectStore(
            fs_store,
            role=PrincipalRole.DELIVERY,
            zone=BucketZone.PUBLISHED,
        )

    topology = TopologyConfig.for_delivery_from_env(env)
    published_cfg = topology.get_bucket(BucketZone.PUBLISHED)
    s3_client = S3V4Client(
        published_cfg,
        timeout_seconds=config.socket_timeout_seconds,
    )
    return ScopedObjectStore(
        s3_client,
        role=PrincipalRole.DELIVERY,
        zone=BucketZone.PUBLISHED,
    )
