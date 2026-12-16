"""Provincetown Elevation, Topobathymetry, and Harbor Depth builder package (#199)."""

from __future__ import annotations

from maps.builders.elevation.builder import (
    DEFAULT_BASE_URL,
    DEFAULT_CATALOG_REVISION,
    DEFAULT_EDITION,
    OFFICIAL_NAVD88_ABOVE_MLLW_FT,
    OFFICIAL_NAVD88_ABOVE_MLW_FT,
    FeatheredTier,
    MultiResTopobathySampler,
    build_elevation,
    sample_terrarium_pmtiles_point,
)
from maps.builders.elevation.raster import (
    FEET_TO_METERS,
    INT16_DEFAULT_SCALE,
    INT16_NODATA,
    PNG_SIGNATURE,
    TERRARIUM_NODATA_M,
    decode_geotiff_float32,
    decode_int16_grid,
    decode_png,
    decode_terrarium_rgb,
    encode_int16_grid,
    encode_png_rgb,
    encode_png_rgba,
    encode_terrarium_rgb,
    inspect_png,
    render_hillshade_rgba,
)

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_CATALOG_REVISION",
    "DEFAULT_EDITION",
    "FEET_TO_METERS",
    "INT16_DEFAULT_SCALE",
    "INT16_NODATA",
    "OFFICIAL_NAVD88_ABOVE_MLLW_FT",
    "OFFICIAL_NAVD88_ABOVE_MLW_FT",
    "PNG_SIGNATURE",
    "TERRARIUM_NODATA_M",
    "FeatheredTier",
    "MultiResTopobathySampler",
    "build_elevation",
    "decode_geotiff_float32",
    "decode_int16_grid",
    "decode_png",
    "decode_terrarium_rgb",
    "encode_int16_grid",
    "encode_png_rgb",
    "encode_png_rgba",
    "encode_terrarium_rgb",
    "inspect_png",
    "render_hillshade_rgba",
    "sample_terrarium_pmtiles_point",
]
