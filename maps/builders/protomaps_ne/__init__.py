"""Detailed New England Protomaps PMTiles extractor and pure-stdlib verifier (#194).

Pure Python 3.12 stdlib + ``maps.server.pmtiles`` at import time.
"""

from __future__ import annotations

from maps.builders.global_basemap._tiles import (
    filter_mvt_layers,
    inspect_mvt_layer_names,
    lonlat_to_zxy,
    read_pmtiles_header,
    read_pmtiles_metadata,
    read_pmtiles_tile,
    sha256_file,
    verify_pmtiles,
)
from maps.builders.protomaps_ne.build import (
    ALL_UPSTREAM_LAYERS,
    ASSET_ID,
    BASEMAP_LAYERS,
    DEFAULT_EDITION,
    DEFAULT_FILENAME,
    NE_BOUNDS,
    NE_CENTER,
    NE_MAXZOOM,
    NE_MINZOOM,
    PROTOMAPS_METADATA_URL,
    PROTOMAPS_PINNED_ARCHIVE_URL,
    CoalescedSpan,
    build_protomaps_manifest,
    build_protomaps_ne,
    coalesce_byte_ranges,
    enumerate_bbox_tile_ids,
    load_sources,
    resolve_pinned_build_metadata,
)

validate_pmtiles = verify_pmtiles

__all__ = [
    "ALL_UPSTREAM_LAYERS",
    "ASSET_ID",
    "BASEMAP_LAYERS",
    "CoalescedSpan",
    "DEFAULT_EDITION",
    "DEFAULT_FILENAME",
    "NE_BOUNDS",
    "NE_CENTER",
    "NE_MAXZOOM",
    "NE_MINZOOM",
    "PROTOMAPS_METADATA_URL",
    "PROTOMAPS_PINNED_ARCHIVE_URL",
    "build_protomaps_manifest",
    "build_protomaps_ne",
    "coalesce_byte_ranges",
    "enumerate_bbox_tile_ids",
    "filter_mvt_layers",
    "inspect_mvt_layer_names",
    "load_sources",
    "lonlat_to_zxy",
    "read_pmtiles_header",
    "read_pmtiles_metadata",
    "read_pmtiles_tile",
    "resolve_pinned_build_metadata",
    "sha256_file",
    "validate_pmtiles",
    "verify_pmtiles",
]
