"""Time-indexed spatial forecast grids, audits, sampling, and Railway publication (#206)."""

from forecast.spatial.audit import run_source_audit
from forecast.spatial.builder import build_spatial_artifacts, load_spatial_bundle
from forecast.spatial.manifest import build_spatial_assets, build_combined_manifest
from forecast.spatial.sampler import (
    circular_lerp_deg,
    compare_with_provider_samples,
    compute_mslp_tendency_3h,
    is_outside_model_coverage,
    rotate_hrrr_wind_lcc_to_earth,
    sample_grid_bilinear,
)
from forecast.spatial.stations import (
    KNOWN_STATION_CAVEATS,
    normalize_kpvc_metar,
    normalize_pvhm3_observation,
    normalize_usgs_observation,
)
from forecast.spatial.validator import (
    SpatialValidationError,
    validate_spatial_bundle,
    verify_artifact_checksums,
)

__all__ = [
    "KNOWN_STATION_CAVEATS",
    "SpatialValidationError",
    "build_combined_manifest",
    "build_spatial_artifacts",
    "build_spatial_assets",
    "circular_lerp_deg",
    "compare_with_provider_samples",
    "compute_mslp_tendency_3h",
    "is_outside_model_coverage",
    "load_spatial_bundle",
    "normalize_kpvc_metar",
    "normalize_pvhm3_observation",
    "normalize_usgs_observation",
    "rotate_hrrr_wind_lcc_to_earth",
    "run_source_audit",
    "sample_grid_bilinear",
    "validate_spatial_bundle",
    "verify_artifact_checksums",
]
