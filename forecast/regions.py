"""Canonical regional views, verification points, and model coverage helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RegionSpec:
    id: str
    label: str
    bbox_wgs84: tuple[float, float, float, float]  # west, south, east, north
    step_deg: float
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "bbox_wgs84": list(self.bbox_wgs84),
            "step_deg": self.step_deg,
            "description": self.description,
        }


REGIONS: dict[str, RegionSpec] = {
    "harbor": RegionSpec(
        id="harbor",
        label="Harbor",
        bbox_wgs84=(-70.26, 42.01, -70.13, 42.09),
        step_deg=0.02,
        description="Provincetown Harbor, Long Point, and MacMillan Pier waterfront",
    ),
    "cape-cod-bay": RegionSpec(
        id="cape-cod-bay",
        label="Cape Cod Bay",
        bbox_wgs84=(-70.75, 41.68, -69.95, 42.15),
        step_deg=0.10,
        description="Cape Cod Bay fetch and approaches to Provincetown Harbor",
    ),
    "new-england": RegionSpec(
        id="new-england",
        label="New England",
        bbox_wgs84=(-71.50, 40.75, -66.50, 44.50),
        step_deg=0.50,
        description="Southern New England, Cape Cod, and Gulf of Maine coastal waters",
    ),
    "northeast": RegionSpec(
        id="northeast",
        label="Northeast",
        bbox_wgs84=(-77.00, 36.00, -64.00, 45.50),
        step_deg=1.00,
        description="US Northeast and Mid-Atlantic continental shelf storm track",
    ),
    "north-atlantic": RegionSpec(
        id="north-atlantic",
        label="North Atlantic",
        bbox_wgs84=(-82.00, 20.00, -10.00, 62.00),
        step_deg=4.00,
        description="Basin-scale North Atlantic synoptic storm and swell generation area",
    ),
}

REGION_ORDER: tuple[str, ...] = (
    "harbor",
    "cape-cod-bay",
    "new-england",
    "northeast",
    "north-atlantic",
)

CANONICAL_STATIONS: dict[str, dict[str, Any]] = {
    "macmillan_pier": {
        "name": "MacMillan Pier (PVHM3)",
        "lon": -70.1822,
        "lat": 42.0497,
        "notes": "Provincetown Harbor primary waterfront reference gauge",
    },
    "kpvc_airport": {
        "name": "Provincetown Airport (KPVC)",
        "lon": -70.2168,
        "lat": 42.0761,
        "notes": "NWS ASOS/METAR station 2.6 miles NW of MacMillan Pier",
    },
    "cape_cod_bay": {
        "name": "Cape Cod Bay Mid-Bay",
        "lon": -70.3000,
        "lat": 41.9000,
        "notes": "Open water wave/wind verification point in Cape Cod Bay",
    },
    "offshore_gulf_of_maine": {
        "name": "Offshore Gulf of Maine",
        "lon": -69.5000,
        "lat": 42.2500,
        "notes": "Offshore deep-water verification point east of Cape Cod",
    },
    "inland_cape_cod": {
        "name": "Inland Cape Cod (0.16 deg Land Check)",
        "lon": -70.3000,
        "lat": 41.7000,
        "notes": "Mid-Cape point masked as land in 0.16 deg GFS-Wave; highlights 0.25 deg coastal resolution limit",
    },
    "inland_new_england": {
        "name": "Inland New England (Land Mask Check)",
        "lon": -71.5000,
        "lat": 42.5000,
        "notes": "Inland Massachusetts point used to verify all marine wave models mask land as null",
    },
    "east_north_atlantic": {
        "name": "Eastern North Atlantic",
        "lon": -50.0000,
        "lat": 40.0000,
        "notes": "Open North Atlantic point outside NOAA HRRR CONUS coverage",
    },
}


def build_region_grid(region_id: str) -> tuple[list[float], list[float]]:
    """Return sorted (longitudes, latitudes) axes for a canonical regional view."""
    if region_id not in REGIONS:
        raise ValueError(f"Unknown regional view: {region_id}")
    spec = REGIONS[region_id]
    west, south, east, north = spec.bbox_wgs84
    step = spec.step_deg

    lons: list[float] = []
    cur = west
    while cur <= east + 1e-9:
        lons.append(round(cur, 4))
        cur += step

    lats: list[float] = []
    cur = south
    while cur <= north + 1e-9:
        lats.append(round(cur, 4))
        cur += step

    return lons, lats


def point_in_bbox(lon: float, lat: float, bbox: tuple[float, float, float, float] | list[float]) -> bool:
    west, south, east, north = bbox
    return west <= lon <= east and south <= lat <= north


def bbox_intersection(
    a: tuple[float, float, float, float] | list[float],
    b: tuple[float, float, float, float] | list[float],
) -> list[float] | None:
    west = max(a[0], b[0])
    south = max(a[1], b[1])
    east = min(a[2], b[2])
    north = min(a[3], b[3])
    if west > east or south > north:
        return None
    return [round(west, 4), round(south, 4), round(east, 4), round(north, 4)]


def compute_view_coverage(
    region_id: str,
    lons: list[float],
    lats: list[float],
    *,
    domain_mask: list[bool] | None = None,
    value_mask: list[bool] | None = None,
    domain_bbox_wgs84: tuple[float, float, float, float] | list[float] | None = None,
    domain_gap_note: str | None = None,
    land_mask_note: str | None = None,
) -> dict[str, Any]:
    """Summarize geographic domain coverage and masked/missing grid points for a region.

    domain_mask[i] is True when grid point i falls inside the model's geographic domain.
    value_mask[i] is True when grid point i has a non-null physical value (e.g. ocean cell for waves).
    """
    spec = REGIONS[region_id]
    total = len(lons) * len(lats)
    if domain_mask is None:
        if domain_bbox_wgs84 is not None:
            domain_mask = [
                point_in_bbox(lon, lat, domain_bbox_wgs84)
                for lat in lats
                for lon in lons
            ]
        else:
            domain_mask = [True] * total
    if value_mask is None:
        value_mask = list(domain_mask)

    if len(domain_mask) != total or len(value_mask) != total:
        raise ValueError(f"Mask length mismatch for region {region_id}")

    in_domain_coords: list[tuple[float, float]] = []
    idx = 0
    for lat in lats:
        for lon in lons:
            if domain_mask[idx]:
                in_domain_coords.append((lon, lat))
            idx += 1

    in_domain_count = len(in_domain_coords)
    valid_count = sum(1 for d, v in zip(domain_mask, value_mask) if d and v)
    outside_domain_count = total - in_domain_count
    masked_inside_domain = in_domain_count - valid_count

    gaps: list[str] = []
    if in_domain_count == 0:
        status = "unavailable"
        covered_bbox = None
        gaps.append(
            domain_gap_note
            or f"Region '{spec.label}' lies completely outside model domain coverage."
        )
    elif outside_domain_count > 0:
        status = "partial"
        covered_bbox = [
            min(c[0] for c in in_domain_coords),
            min(c[1] for c in in_domain_coords),
            max(c[0] for c in in_domain_coords),
            max(c[1] for c in in_domain_coords),
        ]
        gaps.append(
            domain_gap_note
            or f"{outside_domain_count} of {total} grid points fall outside model domain coverage."
        )
    elif valid_count == 0:
        status = "unavailable"
        covered_bbox = list(spec.bbox_wgs84)
        gaps.append(land_mask_note or "All points in view are masked or missing.")
    else:
        status = "full"
        covered_bbox = list(spec.bbox_wgs84)

    if masked_inside_domain > 0 and status != "unavailable":
        gaps.append(
            land_mask_note
            or f"{masked_inside_domain} of {in_domain_count} in-domain points are masked (land or missing cell = null)."
        )

    return {
        "status": status,
        "region_bbox_wgs84": list(spec.bbox_wgs84),
        "covered_bbox_wgs84": covered_bbox,
        "point_count": total,
        "valid_point_count": valid_count,
        "masked_or_gap_points": total - valid_count,
        "gaps": gaps,
    }
