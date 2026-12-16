"""Lightweight global vector basemap builder and PMTiles v3 verifier (#193).

Pure Python 3.12 stdlib + ``maps.server.pmtiles`` at import time.
"""

from __future__ import annotations

from maps.builders.global_basemap._tiles import (
    WEB_MERCATOR_MAX_LAT,
    bbox_to_tile_ranges,
    filter_mvt_layers,
    inspect_mvt_layer_names,
    lonlat_to_3857,
    lonlat_to_zxy,
    measure_range_pan_telemetry,
    read_pmtiles_header,
    read_pmtiles_metadata,
    read_pmtiles_tile,
    sha256_file,
    verify_pmtiles,
)
from maps.builders.global_basemap.build import (
    ASSET_ID,
    DEFAULT_EDITION,
    DEFAULT_FILENAME,
    GLOBAL_BOUNDS,
    GLOBAL_MAXZOOM,
    GLOBAL_MINZOOM,
    REQUIRED_LAYERS,
    build_global_basemap,
    build_global_manifest,
    check_north_atlantic_seam,
    load_sources,
)

validate_pmtiles = verify_pmtiles

__all__ = [
    "ASSET_ID",
    "DEFAULT_EDITION",
    "DEFAULT_FILENAME",
    "GLOBAL_BOUNDS",
    "GLOBAL_MAXZOOM",
    "GLOBAL_MINZOOM",
    "REQUIRED_LAYERS",
    "WEB_MERCATOR_MAX_LAT",
    "bbox_to_tile_ranges",
    "build_global_basemap",
    "build_global_manifest",
    "check_north_atlantic_seam",
    "filter_mvt_layers",
    "inspect_mvt_layer_names",
    "load_sources",
    "lonlat_to_3857",
    "lonlat_to_zxy",
    "measure_range_pan_telemetry",
    "read_pmtiles_header",
    "read_pmtiles_metadata",
    "read_pmtiles_tile",
    "sha256_file",
    "validate_pmtiles",
    "verify_pmtiles",
]
