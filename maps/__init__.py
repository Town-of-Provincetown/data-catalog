"""Provincetown Data Catalog v1 map asset manifests and validator."""

from __future__ import annotations

import importlib
from typing import Any

from .manifest import (
    DEFAULT_CATALOG_ROOT,
    HEIGHT_QUANTITIES,
    INTEGER_DTYPE_RANGES,
    LENGTH_UNITS,
    MANIFEST_SCHEMA_PATH,
    MAX_MANIFEST_BYTES,
    SCHEMA_VERSION,
    UNKNOWN_TOKENS,
    ManifestLoadError,
    find_catalog_root,
    get_asset,
    iter_assets,
    load_catalog_records,
    load_json_strict,
    load_manifest_file,
    load_schema,
    serialize_manifest,
)

_VALIDATE_EXPORTS = frozenset(
    {
        "PRIVATE",
        "assert_valid_manifest",
        "validate_manifest",
        "validate_manifest_file",
    }
)

__all__ = [
    "DEFAULT_CATALOG_ROOT",
    "HEIGHT_QUANTITIES",
    "INTEGER_DTYPE_RANGES",
    "LENGTH_UNITS",
    "MANIFEST_SCHEMA_PATH",
    "MAX_MANIFEST_BYTES",
    "PRIVATE",
    "SCHEMA_VERSION",
    "UNKNOWN_TOKENS",
    "ManifestLoadError",
    "assert_valid_manifest",
    "find_catalog_root",
    "get_asset",
    "iter_assets",
    "load_catalog_records",
    "load_json_strict",
    "load_manifest_file",
    "load_schema",
    "serialize_manifest",
    "validate_manifest",
    "validate_manifest_file",
]


def __getattr__(name: str) -> Any:
    if name in _VALIDATE_EXPORTS:
        module = importlib.import_module(".validate", __name__)
        value = getattr(module, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
