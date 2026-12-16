"""Configuration, timeout bounds, webhook validation, and least-privilege topology loaders."""

from __future__ import annotations

import ipaddress
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from maps.pipeline.errors import PipelineConfigError
from maps.storage.errors import StorageConfigurationError
from maps.storage.policy import TopologyConfig

DEFAULT_UPLOAD_TIMEOUT_SECONDS: float = 300.0
DEFAULT_READ_TIMEOUT_SECONDS: float = 60.0
DEFAULT_HTTP_TIMEOUT_SECONDS: float = 30.0
DEFAULT_RETAIN_EDITIONS: int = 3
DEFAULT_CANDIDATE_EXPIRY_DAYS: int = 14
DEFAULT_TMP_EXPIRY_DAYS: int = 3

DEFAULT_MONTHLY_COST_WARN_USD: float = 15.0
DEFAULT_MONTHLY_COST_CRITICAL_USD: float = 20.0
DEFAULT_MONTHLY_EGRESS_WARN_GB: float = 80.0
DEFAULT_MONTHLY_EGRESS_CRITICAL_GB: float = 100.0
DEFAULT_CONSECUTIVE_FAILURES_CRITICAL: int = 2
DEFAULT_MONITOR_INTERVAL_SECONDS: int = 1800
DEFAULT_BUILD_INTERVAL_SECONDS: int = 86400
DEFAULT_OVERDUE_MULTIPLIER: float = 2.0
DEFAULT_ORIGIN: str = "https://town-of-provincetown.github.io"

_DNS_LABEL_RE = re.compile(r"\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.ASCII)
_DNS_TLD_RE = re.compile(r"\A(?:[a-z]{2,}|xn--[a-z0-9-]{2,})\Z", re.ASCII)
_FORBIDDEN_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
)
_FORBIDDEN_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("192.88.99.0/24"),
)
_FORBIDDEN_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("fec0::/10"),
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
    ipaddress.IPv6Network("::ffff:0:0/96"),
)
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})


def _is_placeholder(value: str) -> bool:
    stripped = value.strip()
    return (stripped.startswith("<") and stripped.endswith(">")) or (
        stripped.startswith("${{") and stripped.endswith("}}")
    )


def parse_positive_finite_float(raw: str | float | int, name: str) -> float:
    """Parse and validate a strictly positive finite float timeout/threshold."""
    if isinstance(raw, bool):
        raise PipelineConfigError(
            f"Invalid {name}: boolean value is not permitted",
            code="invalid_timeout",
        )
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise PipelineConfigError(
                f"Invalid {name}: value must not be empty",
                code="invalid_timeout",
            )
        try:
            value = float(text)
        except ValueError as exc:
            raise PipelineConfigError(
                f"Invalid {name}: expected a finite positive number",
                code="invalid_timeout",
            ) from exc
    elif isinstance(raw, (int, float)):
        value = float(raw)
    else:
        raise PipelineConfigError(
            f"Invalid {name}: expected a finite positive number",
            code="invalid_timeout",
        )
    if not math.isfinite(value) or value <= 0.0:
        raise PipelineConfigError(
            f"Invalid {name}: must be a finite number > 0.0",
            code="invalid_timeout",
        )
    return value


def parse_non_negative_finite_float(raw: str | float | int, name: str) -> float:
    """Parse and validate a finite float >= 0.0 (rejecting booleans, NaN, Infinity, and negatives)."""
    if isinstance(raw, bool):
        raise PipelineConfigError(
            f"Invalid {name}: boolean value is not permitted",
            code="invalid_duration",
        )
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise PipelineConfigError(
                f"Invalid {name}: value must not be empty",
                code="invalid_duration",
            )
        try:
            value = float(text)
        except ValueError as exc:
            raise PipelineConfigError(
                f"Invalid {name}: expected a finite non-negative number",
                code="invalid_duration",
            ) from exc
    elif isinstance(raw, (int, float)):
        value = float(raw)
    else:
        raise PipelineConfigError(
            f"Invalid {name}: expected a finite non-negative number",
            code="invalid_duration",
        )
    if not math.isfinite(value) or value < 0.0:
        raise PipelineConfigError(
            f"Invalid {name}: must be a finite number >= 0.0",
            code="invalid_duration",
        )
    return value


def parse_positive_int(raw: str | int, name: str, *, minimum: int = 1) -> int:
    """Parse and validate a strict integer >= minimum (rejecting booleans and floats)."""
    if isinstance(raw, bool):
        raise PipelineConfigError(
            f"Invalid {name}: boolean value is not permitted",
            code="invalid_integer",
        )
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text or not re.fullmatch(r"[+-]?[0-9]+", text):
            raise PipelineConfigError(
                f"Invalid {name}: expected an integer >= {minimum}",
                code="invalid_integer",
            )
        value = int(text, 10)
    else:
        raise PipelineConfigError(
            f"Invalid {name}: expected an integer >= {minimum}",
            code="invalid_integer",
        )
    if value < minimum:
        raise PipelineConfigError(
            f"Invalid {name}: value {value} must be >= {minimum}",
            code="invalid_integer",
        )
    return value


def _validate_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        _validate_public_ip(ip_obj.ipv4_mapped)
        raise PipelineConfigError(
            "Alert webhook URL must not use IPv4-mapped IPv6 addresses",
            code="invalid_webhook_url",
        )
    if (
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise PipelineConfigError(
            "Alert webhook URL must target a public internet host (private/loopback/link-local IPs are forbidden)",
            code="invalid_webhook_url",
        )
    if isinstance(ip_obj, ipaddress.IPv4Address):
        for net in _FORBIDDEN_IPV4_NETWORKS:
            if ip_obj in net:
                raise PipelineConfigError(
                    "Alert webhook URL targets a reserved non-public IPv4 range",
                    code="invalid_webhook_url",
                )
    else:
        for net in _FORBIDDEN_IPV6_NETWORKS:
            if ip_obj in net:
                raise PipelineConfigError(
                    "Alert webhook URL targets a reserved non-public IPv6 range",
                    code="invalid_webhook_url",
                )


def _validate_public_hostname(host: str) -> None:
    lowered = host.rstrip(".").lower()
    if not lowered or lowered in ("localhost", "localhost.localdomain"):
        raise PipelineConfigError(
            "Alert webhook URL must not target localhost",
            code="invalid_webhook_url",
        )
    for suffix in _FORBIDDEN_HOST_SUFFIXES:
        if lowered.endswith(suffix):
            raise PipelineConfigError(
                f"Alert webhook URL must not target internal host suffix {suffix!r}",
                code="invalid_webhook_url",
            )
    try:
        ip_obj = ipaddress.ip_address(lowered.strip("[]"))
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        _validate_public_ip(ip_obj)
        return

    labels = lowered.split(".")
    if len(labels) < 2:
        raise PipelineConfigError(
            "Alert webhook URL hostname must be a public fully-qualified domain name",
            code="invalid_webhook_url",
        )
    if not _DNS_TLD_RE.match(labels[-1]):
        raise PipelineConfigError(
            "Alert webhook URL has an invalid top-level domain",
            code="invalid_webhook_url",
        )
    for label in labels:
        if not _DNS_LABEL_RE.match(label):
            raise PipelineConfigError(
                "Alert webhook URL contains an invalid DNS label",
                code="invalid_webhook_url",
            )


def validate_alert_webhook_url(
    url: str,
    *,
    allow_insecure_loopback: bool = False,
) -> str:
    """Strictly validate an alert webhook URL against SSRF, plaintext HTTP, and credential leakage.

    By default requires ``https://`` and a public FQDN or global IP address, rejecting HTTP,
    embedded userinfo credentials, loopback, RFC1918 private networks, link-local metadata IPs,
    and internal DNS suffixes. ``allow_insecure_loopback=True`` is restricted strictly to local
    loopback test harnesses and still forbids non-loopback HTTP, private LANs, and userinfo.
    """
    if not isinstance(url, str):
        raise PipelineConfigError(
            "Alert webhook URL must be a string",
            code="invalid_webhook_url",
        )
    raw = url.strip()
    if not raw or _is_placeholder(raw):
        raise PipelineConfigError(
            "Alert webhook URL is empty or an unsubstituted template placeholder",
            code="invalid_webhook_url",
        )
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in raw):
        raise PipelineConfigError(
            "Alert webhook URL contains forbidden whitespace, backslash, or control characters",
            code="invalid_webhook_url",
        )
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname
    except ValueError as exc:
        raise PipelineConfigError(
            "Alert webhook URL is malformed",
            code="invalid_webhook_url",
        ) from exc
    scheme = parsed.scheme.lower()
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise PipelineConfigError(
            "Alert webhook URL must not contain embedded userinfo credentials",
            code="invalid_webhook_url",
        )
    if not host:
        raise PipelineConfigError(
            "Alert webhook URL is missing a hostname",
            code="invalid_webhook_url",
        )
    hostport = parsed.netloc.rsplit("@", 1)[-1]
    if hostport.endswith(":"):
        raise PipelineConfigError(
            "Alert webhook URL has an empty TCP port specification",
            code="invalid_webhook_url",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise PipelineConfigError(
            "Alert webhook URL has an invalid TCP port",
            code="invalid_webhook_url",
        ) from exc
    if port is not None and not (1 <= port <= 65535):
        raise PipelineConfigError(
            "Alert webhook URL TCP port must be between 1 and 65535",
            code="invalid_webhook_url",
        )

    lowered_host = host.lower().strip("[]")
    if allow_insecure_loopback and scheme == "http" and lowered_host in _LOOPBACK_HOSTS:
        return raw

    if scheme != "https":
        raise PipelineConfigError(
            "Alert webhook URL must use the https:// scheme",
            code="invalid_webhook_url",
        )
    if allow_insecure_loopback and lowered_host in _LOOPBACK_HOSTS:
        return raw

    _validate_public_hostname(lowered_host)
    return raw


def _first_env(environ: Mapping[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        raw = environ.get(name)
        if raw is not None and str(raw).strip() != "":
            return str(raw).strip()
    return ""


@dataclass(frozen=True)
class AlertPolicy:
    """Declarative alert thresholds for delivery probes, failed builds, overdue runs, and costs."""

    monthly_cost_warn_usd: float = DEFAULT_MONTHLY_COST_WARN_USD
    monthly_cost_critical_usd: float = DEFAULT_MONTHLY_COST_CRITICAL_USD
    monthly_egress_warn_gb: float = DEFAULT_MONTHLY_EGRESS_WARN_GB
    monthly_egress_critical_gb: float = DEFAULT_MONTHLY_EGRESS_CRITICAL_GB
    consecutive_build_failures_critical: int = DEFAULT_CONSECUTIVE_FAILURES_CRITICAL
    monitor_interval_seconds: int = DEFAULT_MONITOR_INTERVAL_SECONDS
    build_interval_seconds: int = DEFAULT_BUILD_INTERVAL_SECONDS
    overdue_multiplier: float = DEFAULT_OVERDUE_MULTIPLIER

    def __post_init__(self) -> None:
        warn_usd = parse_positive_finite_float(self.monthly_cost_warn_usd, "monthly_cost_warn_usd")
        crit_usd = parse_positive_finite_float(
            self.monthly_cost_critical_usd, "monthly_cost_critical_usd"
        )
        if warn_usd > crit_usd:
            raise PipelineConfigError(
                "monthly_cost_warn_usd must be <= monthly_cost_critical_usd",
                code="invalid_alert_policy",
            )
        warn_gb = parse_positive_finite_float(self.monthly_egress_warn_gb, "monthly_egress_warn_gb")
        crit_gb = parse_positive_finite_float(
            self.monthly_egress_critical_gb, "monthly_egress_critical_gb"
        )
        if warn_gb > crit_gb:
            raise PipelineConfigError(
                "monthly_egress_warn_gb must be <= monthly_egress_critical_gb",
                code="invalid_alert_policy",
            )
        parse_positive_int(
            self.consecutive_build_failures_critical,
            "consecutive_build_failures_critical",
            minimum=1,
        )
        parse_positive_int(self.monitor_interval_seconds, "monitor_interval_seconds", minimum=60)
        parse_positive_int(self.build_interval_seconds, "build_interval_seconds", minimum=60)
        parse_positive_finite_float(self.overdue_multiplier, "overdue_multiplier")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> AlertPolicy:
        env = os.environ if environ is None else environ
        warn_usd = _first_env(env, ("MAPS_ALERT_COST_WARN_USD",))
        crit_usd = _first_env(env, ("MAPS_ALERT_COST_CRITICAL_USD",))
        warn_gb = _first_env(env, ("MAPS_ALERT_EGRESS_WARN_GB",))
        crit_gb = _first_env(env, ("MAPS_ALERT_EGRESS_CRITICAL_GB",))
        consec = _first_env(env, ("MAPS_ALERT_CONSECUTIVE_FAILURES",))
        mon_int = _first_env(env, ("MAPS_MONITOR_INTERVAL_SECONDS",))
        bld_int = _first_env(env, ("MAPS_BUILD_INTERVAL_SECONDS",))
        mult = _first_env(env, ("MAPS_ALERT_OVERDUE_MULTIPLIER",))
        return cls(
            monthly_cost_warn_usd=(
                parse_positive_finite_float(warn_usd, "MAPS_ALERT_COST_WARN_USD")
                if warn_usd
                else DEFAULT_MONTHLY_COST_WARN_USD
            ),
            monthly_cost_critical_usd=(
                parse_positive_finite_float(crit_usd, "MAPS_ALERT_COST_CRITICAL_USD")
                if crit_usd
                else DEFAULT_MONTHLY_COST_CRITICAL_USD
            ),
            monthly_egress_warn_gb=(
                parse_positive_finite_float(warn_gb, "MAPS_ALERT_EGRESS_WARN_GB")
                if warn_gb
                else DEFAULT_MONTHLY_EGRESS_WARN_GB
            ),
            monthly_egress_critical_gb=(
                parse_positive_finite_float(crit_gb, "MAPS_ALERT_EGRESS_CRITICAL_GB")
                if crit_gb
                else DEFAULT_MONTHLY_EGRESS_CRITICAL_GB
            ),
            consecutive_build_failures_critical=(
                parse_positive_int(consec, "MAPS_ALERT_CONSECUTIVE_FAILURES", minimum=1)
                if consec
                else DEFAULT_CONSECUTIVE_FAILURES_CRITICAL
            ),
            monitor_interval_seconds=(
                parse_positive_int(mon_int, "MAPS_MONITOR_INTERVAL_SECONDS", minimum=60)
                if mon_int
                else DEFAULT_MONITOR_INTERVAL_SECONDS
            ),
            build_interval_seconds=(
                parse_positive_int(bld_int, "MAPS_BUILD_INTERVAL_SECONDS", minimum=60)
                if bld_int
                else DEFAULT_BUILD_INTERVAL_SECONDS
            ),
            overdue_multiplier=(
                parse_positive_finite_float(mult, "MAPS_ALERT_OVERDUE_MULTIPLIER")
                if mult
                else DEFAULT_OVERDUE_MULTIPLIER
            ),
        )


@dataclass(frozen=True)
class PipelineConfig:
    """Validated runtime configuration for isolated map build, publication, and retention."""

    environment: str = "development"
    backend: str = "s3"
    topology: TopologyConfig | None = None
    candidate_dir: Path | None = None
    published_dir: Path | None = None
    catalog_root: Path | None = None
    public_base_url: str | None = None
    upload_timeout_seconds: float = DEFAULT_UPLOAD_TIMEOUT_SECONDS
    read_timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS
    retain_editions: int = DEFAULT_RETAIN_EDITIONS
    candidate_expiry_days: int = DEFAULT_CANDIDATE_EXPIRY_DAYS
    tmp_expiry_days: int = DEFAULT_TMP_EXPIRY_DAYS
    alert_webhook_url: str | None = None
    alert_policy: AlertPolicy = field(default_factory=AlertPolicy)
    actor: str = "maps-builder"
    allow_insecure_loopback_webhook: bool = False

    def __post_init__(self) -> None:
        if self.backend not in ("s3", "local"):
            raise PipelineConfigError(
                f"Invalid MAPS_STORAGE_BACKEND {self.backend!r}: expected 's3' or 'local'",
                code="invalid_backend",
            )
        upload_t = parse_positive_finite_float(
            self.upload_timeout_seconds, "upload_timeout_seconds"
        )
        read_t = parse_positive_finite_float(self.read_timeout_seconds, "read_timeout_seconds")
        http_t = parse_positive_finite_float(self.http_timeout_seconds, "http_timeout_seconds")
        retain = parse_positive_int(self.retain_editions, "retain_editions", minimum=1)
        cand_days = parse_positive_int(
            self.candidate_expiry_days, "candidate_expiry_days", minimum=1
        )
        tmp_days = parse_positive_int(self.tmp_expiry_days, "tmp_expiry_days", minimum=1)
        object.__setattr__(self, "upload_timeout_seconds", upload_t)
        object.__setattr__(self, "read_timeout_seconds", read_t)
        object.__setattr__(self, "http_timeout_seconds", http_t)
        object.__setattr__(self, "retain_editions", retain)
        object.__setattr__(self, "candidate_expiry_days", cand_days)
        object.__setattr__(self, "tmp_expiry_days", tmp_days)
        if not self.actor or not str(self.actor).strip():
            raise PipelineConfigError("actor must be non-empty", code="invalid_actor")
        if self.alert_webhook_url is not None:
            validated_hook = validate_alert_webhook_url(
                self.alert_webhook_url,
                allow_insecure_loopback=self.allow_insecure_loopback_webhook,
            )
            object.__setattr__(self, "alert_webhook_url", validated_hook)
        if self.backend == "s3" and self.topology is None:
            raise PipelineConfigError(
                "S3 backend requires a validated builder TopologyConfig",
                code="missing_topology",
            )

    def __repr__(self) -> str:
        hook = "[CONFIGURED]" if self.alert_webhook_url else None
        return (
            f"PipelineConfig(environment={self.environment!r}, backend={self.backend!r}, "
            f"upload_timeout_seconds={self.upload_timeout_seconds!r}, "
            f"read_timeout_seconds={self.read_timeout_seconds!r}, "
            f"retain_editions={self.retain_editions!r}, alert_webhook_url={hook!r})"
        )

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        backend: str | None = None,
        allow_insecure_loopback_webhook: bool = False,
    ) -> PipelineConfig:
        """Load builder/pipeline config from environment variables.

        In S3 mode, delegates to ``TopologyConfig.for_builder_from_env()`` so ANY
        ``MAPS_RESTRICTED_*`` variable or candidate/published bucket collision fails fast.
        In local directory mode (``MAPS_STORAGE_BACKEND=local``), ``MAPS_RESTRICTED_DIR``
        is deliberately ignored and never read, written, or stated.
        """
        env = os.environ if environ is None else environ
        environment = (_first_env(env, ("MAPS_ENV",)) or "development").lower()
        resolved_backend = (
            backend or _first_env(env, ("MAPS_STORAGE_BACKEND",)) or "s3"
        ).strip().lower()
        if resolved_backend not in ("s3", "local"):
            raise PipelineConfigError(
                f"Invalid MAPS_STORAGE_BACKEND {resolved_backend!r}: expected 's3' or 'local'",
                code="invalid_backend",
            )

        raw_upload = _first_env(
            env, ("MAPS_S3_UPLOAD_TIMEOUT_SECONDS", "MAPS_UPLOAD_TIMEOUT_SECONDS")
        )
        upload_timeout = (
            parse_positive_finite_float(raw_upload, "MAPS_S3_UPLOAD_TIMEOUT_SECONDS")
            if raw_upload
            else DEFAULT_UPLOAD_TIMEOUT_SECONDS
        )
        raw_read = _first_env(
            env, ("MAPS_S3_READ_TIMEOUT_SECONDS", "MAPS_SOCKET_TIMEOUT_SECONDS")
        )
        read_timeout = (
            parse_positive_finite_float(raw_read, "MAPS_S3_READ_TIMEOUT_SECONDS")
            if raw_read
            else DEFAULT_READ_TIMEOUT_SECONDS
        )
        raw_http = _first_env(env, ("MAPS_HTTP_TIMEOUT_SECONDS",))
        http_timeout = (
            parse_positive_finite_float(raw_http, "MAPS_HTTP_TIMEOUT_SECONDS")
            if raw_http
            else DEFAULT_HTTP_TIMEOUT_SECONDS
        )
        raw_retain = _first_env(env, ("MAPS_RETAIN_EDITIONS",))
        retain = (
            parse_positive_int(raw_retain, "MAPS_RETAIN_EDITIONS", minimum=1)
            if raw_retain
            else DEFAULT_RETAIN_EDITIONS
        )
        raw_cand_days = _first_env(env, ("MAPS_CANDIDATE_EXPIRY_DAYS",))
        cand_days = (
            parse_positive_int(raw_cand_days, "MAPS_CANDIDATE_EXPIRY_DAYS", minimum=1)
            if raw_cand_days
            else DEFAULT_CANDIDATE_EXPIRY_DAYS
        )
        raw_tmp_days = _first_env(env, ("MAPS_TMP_EXPIRY_DAYS",))
        tmp_days = (
            parse_positive_int(raw_tmp_days, "MAPS_TMP_EXPIRY_DAYS", minimum=1)
            if raw_tmp_days
            else DEFAULT_TMP_EXPIRY_DAYS
        )

        raw_hook = _first_env(env, ("MAPS_ALERT_WEBHOOK_URL",))
        webhook_url = (
            validate_alert_webhook_url(
                raw_hook, allow_insecure_loopback=allow_insecure_loopback_webhook
            )
            if raw_hook
            else None
        )
        public_base_url = _first_env(env, ("MAPS_PUBLIC_BASE_URL", "MAPS_BASE_URL")) or None
        raw_catalog_root = _first_env(env, ("MAPS_CATALOG_ROOT",))
        catalog_root = Path(raw_catalog_root) if raw_catalog_root else None
        actor = _first_env(env, ("MAPS_PIPELINE_ACTOR",)) or "maps-builder"
        alert_policy = AlertPolicy.from_env(env)

        if resolved_backend == "s3":
            try:
                topology = TopologyConfig.for_builder_from_env(env)
            except StorageConfigurationError as exc:
                raise PipelineConfigError(str(exc), code="invalid_s3_topology") from exc
            return cls(
                environment=environment,
                backend="s3",
                topology=topology,
                catalog_root=catalog_root,
                public_base_url=public_base_url,
                upload_timeout_seconds=upload_timeout,
                read_timeout_seconds=read_timeout,
                http_timeout_seconds=http_timeout,
                retain_editions=retain,
                candidate_expiry_days=cand_days,
                tmp_expiry_days=tmp_days,
                alert_webhook_url=webhook_url,
                alert_policy=alert_policy,
                actor=actor,
                allow_insecure_loopback_webhook=allow_insecure_loopback_webhook,
            )

        raw_cand = _first_env(env, ("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR"))
        raw_pub = _first_env(env, ("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR"))
        return cls(
            environment=environment,
            backend="local",
            topology=None,
            candidate_dir=Path(raw_cand) if raw_cand else None,
            published_dir=Path(raw_pub) if raw_pub else None,
            catalog_root=catalog_root,
            public_base_url=public_base_url,
            upload_timeout_seconds=upload_timeout,
            read_timeout_seconds=read_timeout,
            http_timeout_seconds=http_timeout,
            retain_editions=retain,
            candidate_expiry_days=cand_days,
            tmp_expiry_days=tmp_days,
            alert_webhook_url=webhook_url,
            alert_policy=alert_policy,
            actor=actor,
            allow_insecure_loopback_webhook=allow_insecure_loopback_webhook,
        )


@dataclass(frozen=True)
class MonitorConfig:
    """Validated read-only configuration for scheduled map delivery & manifest monitoring."""

    environment: str = "development"
    backend: str = "s3"
    topology: TopologyConfig | None = None
    published_dir: Path | None = None
    candidate_dir: Path | None = None
    catalog_root: Path | None = None
    public_base_url: str | None = None
    origin: str = DEFAULT_ORIGIN
    read_timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS
    alert_webhook_url: str | None = None
    alert_policy: AlertPolicy = field(default_factory=AlertPolicy)
    allow_insecure_loopback_webhook: bool = False

    def __post_init__(self) -> None:
        if self.backend not in ("s3", "local"):
            raise PipelineConfigError(
                f"Invalid monitor backend {self.backend!r}: expected 's3' or 'local'",
                code="invalid_backend",
            )
        read_t = parse_positive_finite_float(self.read_timeout_seconds, "read_timeout_seconds")
        http_t = parse_positive_finite_float(self.http_timeout_seconds, "http_timeout_seconds")
        object.__setattr__(self, "read_timeout_seconds", read_t)
        object.__setattr__(self, "http_timeout_seconds", http_t)
        if self.alert_webhook_url is not None:
            validated_hook = validate_alert_webhook_url(
                self.alert_webhook_url,
                allow_insecure_loopback=self.allow_insecure_loopback_webhook,
            )
            object.__setattr__(self, "alert_webhook_url", validated_hook)

    def __repr__(self) -> str:
        hook = "[CONFIGURED]" if self.alert_webhook_url else None
        return (
            f"MonitorConfig(environment={self.environment!r}, backend={self.backend!r}, "
            f"read_timeout_seconds={self.read_timeout_seconds!r}, "
            f"public_base_url={self.public_base_url!r}, alert_webhook_url={hook!r})"
        )

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        backend: str | None = None,
        allow_insecure_loopback_webhook: bool = False,
    ) -> MonitorConfig:
        """Load least-privilege read-only monitor config (map-published RO ONLY in S3 mode)."""
        env = os.environ if environ is None else environ
        environment = (_first_env(env, ("MAPS_ENV",)) or "development").lower()
        resolved_backend = (
            backend or _first_env(env, ("MAPS_STORAGE_BACKEND",)) or "s3"
        ).strip().lower()
        if resolved_backend not in ("s3", "local"):
            raise PipelineConfigError(
                f"Invalid MAPS_STORAGE_BACKEND {resolved_backend!r}: expected 's3' or 'local'",
                code="invalid_backend",
            )

        raw_read = _first_env(
            env, ("MAPS_S3_READ_TIMEOUT_SECONDS", "MAPS_SOCKET_TIMEOUT_SECONDS")
        )
        read_timeout = (
            parse_positive_finite_float(raw_read, "MAPS_S3_READ_TIMEOUT_SECONDS")
            if raw_read
            else DEFAULT_READ_TIMEOUT_SECONDS
        )
        raw_http = _first_env(env, ("MAPS_HTTP_TIMEOUT_SECONDS",))
        http_timeout = (
            parse_positive_finite_float(raw_http, "MAPS_HTTP_TIMEOUT_SECONDS")
            if raw_http
            else DEFAULT_HTTP_TIMEOUT_SECONDS
        )
        raw_hook = _first_env(env, ("MAPS_ALERT_WEBHOOK_URL",))
        webhook_url = (
            validate_alert_webhook_url(
                raw_hook, allow_insecure_loopback=allow_insecure_loopback_webhook
            )
            if raw_hook
            else None
        )
        public_base_url = _first_env(env, ("MAPS_PUBLIC_BASE_URL", "MAPS_BASE_URL")) or None
        origin = _first_env(env, ("MAPS_MONITOR_ORIGIN",)) or DEFAULT_ORIGIN
        raw_catalog_root = _first_env(env, ("MAPS_CATALOG_ROOT",))
        catalog_root = Path(raw_catalog_root) if raw_catalog_root else None
        alert_policy = AlertPolicy.from_env(env)

        if resolved_backend == "s3":
            try:
                topology = TopologyConfig.for_delivery_from_env(env)
            except StorageConfigurationError as exc:
                raise PipelineConfigError(str(exc), code="invalid_monitor_topology") from exc
            return cls(
                environment=environment,
                backend="s3",
                topology=topology,
                catalog_root=catalog_root,
                public_base_url=public_base_url,
                origin=origin,
                read_timeout_seconds=read_timeout,
                http_timeout_seconds=http_timeout,
                alert_webhook_url=webhook_url,
                alert_policy=alert_policy,
                allow_insecure_loopback_webhook=allow_insecure_loopback_webhook,
            )

        raw_pub = _first_env(env, ("MAPS_PUBLISHED_DIR", "PUBLISHED_DIR"))
        raw_cand = _first_env(env, ("MAPS_CANDIDATE_DIR", "CANDIDATE_DIR"))
        return cls(
            environment=environment,
            backend="local",
            topology=None,
            published_dir=Path(raw_pub) if raw_pub else None,
            candidate_dir=Path(raw_cand) if raw_cand else None,
            catalog_root=catalog_root,
            public_base_url=public_base_url,
            origin=origin,
            read_timeout_seconds=read_timeout,
            http_timeout_seconds=http_timeout,
            alert_webhook_url=webhook_url,
            alert_policy=alert_policy,
            allow_insecure_loopback_webhook=allow_insecure_loopback_webhook,
        )
