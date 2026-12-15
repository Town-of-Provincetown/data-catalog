"""Unified read-only HTTP API router and adapters for V4 observations (#144)."""

from .app import ObservationAPI, build_default_api
from .handlers import ProviderAdapter, StationRegistry, StoreProviderAdapter
from .rate_limit import RateLimiter
from .redaction import sanitize_error_message, sanitize_log_entry, sanitize_public_observation

__all__ = [
    "ObservationAPI",
    "ProviderAdapter",
    "RateLimiter",
    "StationRegistry",
    "StoreProviderAdapter",
    "build_default_api",
    "sanitize_error_message",
    "sanitize_log_entry",
    "sanitize_public_observation",
]
