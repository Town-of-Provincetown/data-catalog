"""Provincetown direct-access satellite and MassGIS aerial imagery integration (#200)."""

from __future__ import annotations

from maps.builders.imagery.builder import (
    DEFAULT_CATALOG_REVISION,
    DEFAULT_EDITION,
    DEFAULT_PUBLISHED_AT,
    EOX_ASSET_ID,
    EOX_TILE_URL,
    GIBS_ASSET_ID,
    GIBS_TILE_URL,
    GLOBAL_WEB_MERCATOR_BOUNDS,
    MASSGIS_ASSET_ID,
    MASSGIS_ORTHO_BOUNDS,
    MASSGIS_TILE_URL,
    OFFLINE_BADGE_TEXT,
    ORTHO_BAKED_WATER_LEVEL_NAVD88_FT,
    UNAVAILABLE_BADGE_TEXT,
    build_imagery,
    build_imagery_manifest,
    build_imagery_policy,
    resolve_imagery_source,
    verify_imagery_endpoints,
    verify_waterfront_landmarks,
)

__all__ = [
    "DEFAULT_CATALOG_REVISION",
    "DEFAULT_EDITION",
    "DEFAULT_PUBLISHED_AT",
    "EOX_ASSET_ID",
    "EOX_TILE_URL",
    "GIBS_ASSET_ID",
    "GIBS_TILE_URL",
    "GLOBAL_WEB_MERCATOR_BOUNDS",
    "MASSGIS_ASSET_ID",
    "MASSGIS_ORTHO_BOUNDS",
    "MASSGIS_TILE_URL",
    "OFFLINE_BADGE_TEXT",
    "ORTHO_BAKED_WATER_LEVEL_NAVD88_FT",
    "UNAVAILABLE_BADGE_TEXT",
    "build_imagery",
    "build_imagery_manifest",
    "build_imagery_policy",
    "resolve_imagery_source",
    "verify_imagery_endpoints",
    "verify_waterfront_landmarks",
]
