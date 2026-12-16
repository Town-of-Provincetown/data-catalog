"""Provincetown Global Satellite and MassGIS Aerial Imagery integration (#200).

Produces a strictly ``delivery_mode: "direct"`` v1 map manifest and imagery transition /
outage fallback policy referencing ``imagery.satellite@2026-12-14.1`` (NASA GIBS Blue Marble
z0-z8 and EOX Sentinel-2 Cloudless z7-z13) and ``imagery.aerial@2026-12-14.1`` (MassGIS
Spring 2023 Statewide Orthoimagery z14-z18).

ZERO imagery tile bytes are ever cached to disk, committed to Git, or hosted in Town
Railway Object Storage because upstream catalog parents enforce
``rights.redistribution: "prohibited"``.
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from maps.builders.buildings.mvt import lonlat_to_tile_xy
from maps.manifest import serialize_manifest
from maps.validate import assert_valid_manifest

# ---------------------------------------------------------------------------
# Constants & Canonical Direct-Access Upstream Templates
# ---------------------------------------------------------------------------

DEFAULT_EDITION = "2026-12-16.1"
DEFAULT_PUBLISHED_AT = "2026-12-16T12:00:00Z"
DEFAULT_CATALOG_REVISION = "v1.0.0"

GLOBAL_WEB_MERCATOR_BOUNDS: tuple[float, float, float, float] = (
    -180.0,
    -85.051129,
    180.0,
    85.051129,
)
MASSGIS_ORTHO_BOUNDS: tuple[float, float, float, float] = (
    -70.2585,
    42.023,
    -70.1393,
    42.0902,
)

GIBS_ASSET_ID = "imagery.satellite-gibs-bluemarble"
EOX_ASSET_ID = "imagery.satellite-eox-s2cloudless"
MASSGIS_ASSET_ID = "imagery.aerial-massgis-2023"

GIBS_TILE_URL = (
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
    "BlueMarble_ShadedRelief_Bathymetry/default/GoogleMapsCompatible_Level8/{z}/{y}/{x}.jpeg"
)
EOX_TILE_URL = (
    "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg"
)
MASSGIS_TILE_URL = (
    "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "orthos2023/MapServer/tile/{z}/{y}/{x}"
)

MACMILLAN_PIER_PROBE_LONLAT: tuple[float, float] = (-70.184311611, 42.050976855)
OFFSHORE_OUT_OF_COVERAGE_LONLAT: tuple[float, float] = (-69.5, 42.0)
WATERFRONT_LANDMARK_IDS: tuple[str, ...] = (
    "macmillan_pier_t_head",
    "long_point_light",
    "pilgrim_monument",
)
ORTHO_BAKED_WATER_LEVEL_NAVD88_FT = 4.35
DEFAULT_ORIGIN = "https://town-of-provincetown.github.io"

UNAVAILABLE_BADGE_TEXT = "Imagery unavailable — showing vector basemap"
OFFLINE_BADGE_TEXT = "Imagery unavailable (offline) — showing vector basemap"


# ---------------------------------------------------------------------------
# Direct-Access Manifest Builder (ZERO Railway Hosting)
# ---------------------------------------------------------------------------


def build_imagery_manifest(
    *,
    edition: str = DEFAULT_EDITION,
    published_at: str = DEFAULT_PUBLISHED_AT,
    catalog_revision: str = DEFAULT_CATALOG_REVISION,
) -> dict[str, Any]:
    """Build a schema-valid v1 direct-access imagery manifest for #200."""
    return {
        "schema_version": 1,
        "manifest_id": "local-imagery",
        "edition": edition,
        "status": "published",
        "published_at": published_at,
        "catalog_revision": catalog_revision,
        "title": "Provincetown Direct-Access Satellite and MassGIS Aerial Imagery",
        "description": (
            "Direct-access public satellite and Spring 2023 MassGIS orthophoto layer definitions "
            "referencing imagery.satellite@2026-12-14.1 and imagery.aerial@2026-12-14.1. "
            "All assets enforce delivery_mode: direct and rights.redistribution: prohibited; "
            "zero imagery bytes are mirrored or hosted in Town object storage."
        ),
        "assets": [
            {
                "id": GIBS_ASSET_ID,
                "edition": edition,
                "title": "NASA GIBS Blue Marble Shaded Relief & Bathymetry (z0-z8)",
                "description": (
                    "Global low-zoom satellite base imagery streamed directly from NASA Earthdata "
                    "GIBS WMTS (GoogleMapsCompatible_Level8, z0-z8)."
                ),
                "kind": "raster",
                "format": "xyz",
                "encoding": "jpeg",
                "tile_size": 256,
                "tile_scheme": "wmts_zyx",
                "delivery_mode": "direct",
                "url": GIBS_TILE_URL,
                "bounds": list(GLOBAL_WEB_MERCATOR_BOUNDS),
                "minzoom": 0,
                "maxzoom": 8,
                "crs": "EPSG:3857",
                "units": "unitless",
                "quantity": "imagery",
                "contains_elevation_or_depth": False,
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "resolution": {
                    "description": "256x256 px Web Mercator JPEG tiles (NASA GIBS GoogleMapsCompatible_Level8, z0-z8)"
                },
                "rights": {
                    "access": "public",
                    "redistribution": "prohibited",
                    "license": "NASA Earthdata Public Domain (Blue Marble); direct WMTS access only per imagery.satellite",
                    "attribution": "NASA Blue Marble (GIBS)",
                    "cache": "Standard browser HTTP caching only; no server-side mirroring or bulk redistribution.",
                    "display_warning": (
                        "Direct third-party streaming only; fall back to local vector basemap and "
                        "display an Imagery unavailable notice when offline or upstream returns HTTP 503."
                    ),
                },
                "limitations": [
                    "Direct client streaming only; never cached or hosted in Town Railway Object Storage.",
                    "Low-resolution global overview (z0-z8); transitions to mid-zoom satellite imagery at z7-z13.",
                ],
                "parents": [
                    {"id": "imagery.satellite", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "NASA Earthdata GIBS",
                        "source": "BlueMarble_ShadedRelief_Bathymetry (GoogleMapsCompatible_Level8)",
                        "url": "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/1.0.0/WMTSCapabilities.xml",
                        "vintage": "2024",
                    }
                ],
            },
            {
                "id": EOX_ASSET_ID,
                "edition": edition,
                "title": "EOxCloudless Sentinel-2 Global Mosaic (z7-z13)",
                "description": (
                    "Regional mid-zoom cloudless Sentinel-2 satellite mosaic streamed directly from "
                    "EOX::Maps WMTS (z7-z13) and acting as offshore fallback beyond local aerial bounds."
                ),
                "kind": "raster",
                "format": "xyz",
                "encoding": "jpeg",
                "tile_size": 256,
                "tile_scheme": "wmts_zyx",
                "delivery_mode": "direct",
                "url": EOX_TILE_URL,
                "bounds": list(GLOBAL_WEB_MERCATOR_BOUNDS),
                "minzoom": 7,
                "maxzoom": 13,
                "crs": "EPSG:3857",
                "units": "unitless",
                "quantity": "imagery",
                "contains_elevation_or_depth": False,
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "resolution": {
                    "value": 10.0,
                    "units": "m",
                },
                "rights": {
                    "access": "public",
                    "redistribution": "prohibited",
                    "license": "CC BY 4.0 (EOxCloudless Sentinel-2 by EOX IT Services GmbH); direct access only, no bulk redistribution",
                    "attribution": "EOxCloudless by EOX IT Services GmbH (CC BY 4.0) / EOX::Maps",
                    "cache": "Standard browser HTTP caching only; no server-side mirroring or tile redistribution.",
                    "display_warning": (
                        "Annual cloudless Sentinel-2 mosaic (~10 m); direct third-party streaming only; "
                        "may lag shoreline changes; not for cadastral or navigational positioning."
                    ),
                },
                "limitations": [
                    "Direct client streaming only; no server-side proxying, mirroring, or bulk download.",
                    "Covers global ocean and Cape Cod Bay offshore beyond local aerial orthophoto extent; falls back to vector basemap if unavailable.",
                ],
                "parents": [
                    {"id": "imagery.satellite", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "EOX IT Services GmbH",
                        "source": "s2cloudless_3857 WMTS",
                        "url": "https://tiles.maps.eox.at/wmts/1.0.0/WMTSCapabilities.xml",
                        "vintage": "2024",
                    }
                ],
            },
            {
                "id": MASSGIS_ASSET_ID,
                "edition": edition,
                "title": "MassGIS Spring 2023 Statewide Orthoimagery — Provincetown (z14-z18)",
                "description": (
                    "High-resolution leaf-off Spring 2023 aerial orthophotography streamed directly "
                    "from MassGIS ArcGIS Tile Server over Provincetown coverage bounds "
                    "[-70.2585, 42.023, -70.1393, 42.0902]."
                ),
                "kind": "raster",
                "format": "xyz",
                "encoding": "jpeg",
                "tile_size": 256,
                "tile_scheme": "wmts_zyx",
                "delivery_mode": "direct",
                "url": MASSGIS_TILE_URL,
                "bounds": list(MASSGIS_ORTHO_BOUNDS),
                "minzoom": 14,
                "maxzoom": 18,
                "crs": "EPSG:3857",
                "units": "unitless",
                "quantity": "imagery",
                "contains_elevation_or_depth": False,
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "resolution": {
                    "description": "Spring 2023 leaf-off 15 cm orthophotos streamed at z14-z18 (256x256 px Web Mercator tiles)"
                },
                "rights": {
                    "access": "public",
                    "redistribution": "prohibited",
                    "license": "MassGIS Public Open Data (Commonwealth of Massachusetts EOEA / MassGIS); direct tile streaming only",
                    "attribution": "MassGIS Spring 2023 Statewide Orthoimagery · Commonwealth of Massachusetts EOEA / MassGIS",
                    "cache": "Standard browser HTTP caching only; never mirror or host MassGIS tiles in Town storage.",
                    "display_warning": (
                        "Direct third-party access only (redistribution prohibited). Coverage is limited "
                        "to Massachusetts land/harbor bounds; offshore HTTP 404 transitions cleanly to "
                        "global satellite imagery, and upstream 503 or offline mode falls back to the "
                        "vector basemap with an Imagery unavailable badge. The Spring 2023 orthophoto "
                        "captures a single baked-in water level (~+4.35 ft NAVD88) and is NOT a tide "
                        "gauge or water-level measurement."
                    ),
                },
                "limitations": [
                    "Direct upstream streaming only; never uploaded to Railway Object Storage.",
                    "Returns HTTP 404 outside Massachusetts coverage bounds; clients fall back to underlying global satellite tiles offshore.",
                    "Spring 2023 orthophoto water plane (+4.35 ft NAVD88) is static capture imagery, never a tide gauge.",
                ],
                "parents": [
                    {"id": "imagery.aerial", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "MassGIS (Bureau of Geographic Information)",
                        "source": "orthos2023 MapServer (Spring 2023 leaf-off statewide orthoimagery)",
                        "url": "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/orthos2023/MapServer",
                        "vintage": "2023-04",
                    }
                ],
            },
        ],
    }


# ---------------------------------------------------------------------------
# Coverage Transition, Outage & Offline Resolution State Machine
# ---------------------------------------------------------------------------


def _point_in_bounds(lon: float, lat: float, bounds: Sequence[float]) -> bool:
    west, south, east, north = (float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3]))
    return west <= lon <= east and south <= lat <= north


def _provider_is_healthy(asset_id: str, provider_status: Mapping[str, Any] | None) -> tuple[bool, Any]:
    if not provider_status:
        return (True, 200)
    aliases: dict[str, tuple[str, ...]] = {
        MASSGIS_ASSET_ID: (MASSGIS_ASSET_ID, "massgis", "orthos2023", "aerial"),
        EOX_ASSET_ID: (EOX_ASSET_ID, "eox", "s2cloudless"),
        GIBS_ASSET_ID: (GIBS_ASSET_ID, "gibs", "nasa", "bluemarble"),
    }
    for key in aliases.get(asset_id, (asset_id,)):
        if key in provider_status:
            status = provider_status[key]
            if isinstance(status, bool):
                return (status, 200 if status else 503)
            if isinstance(status, int):
                return (status == 200, status)
            low = str(status).strip().lower()
            return (low in ("200", "ok", "healthy", "up"), status)
    return (True, 200)


def _format_tile_url(template: str, lon: float, lat: float, zoom: int) -> tuple[str, int, int, int]:
    fx, fy = lonlat_to_tile_xy(lon, lat, zoom)
    limit = (1 << zoom) - 1
    tx = max(0, min(limit, int(math.floor(fx))))
    ty = max(0, min(limit, int(math.floor(fy))))
    url = template.replace("{z}", str(zoom)).replace("{x}", str(tx)).replace("{y}", str(ty))
    return (url, zoom, tx, ty)


def resolve_imagery_source(
    lon: float,
    lat: float,
    zoom: int,
    *,
    manifest: Mapping[str, Any] | None = None,
    provider_status: Mapping[str, Any] | None = None,
    online: bool = True,
) -> dict[str, Any]:
    """Resolve the active direct imagery source or vector fallback for ``(lon, lat, zoom)``.

    Implements the documented transition & degradation rules:
    - Offline mode (``online=False``): immediate vector basemap fallback + unavailable badge.
    - ``z >= 14`` inside MassGIS bounds: MassGIS 2023 -> EOX s2cloudless -> NASA GIBS -> vector fallback.
    - ``z >= 14`` outside MassGIS bounds (offshore 404): EOX s2cloudless (overzoom) -> NASA GIBS -> vector fallback.
    - ``7 <= z <= 13``: EOX s2cloudless -> NASA GIBS -> vector fallback.
    - ``0 <= z <= 6``: NASA GIBS -> vector fallback.
    """
    if not online:
        return {
            "mode": "vector_fallback",
            "imagery_available": False,
            "asset_id": None,
            "tile_url": None,
            "reason": "offline",
            "badge_text": OFFLINE_BADGE_TEXT,
            "attribution": "Town of Provincetown Vector Basemap",
            "failed_providers": [],
        }

    mf = manifest if manifest is not None else build_imagery_manifest()
    by_id = {str(a["id"]): a for a in mf.get("assets", [])}
    z_int = max(0, min(22, int(zoom)))

    massgis = by_id.get(MASSGIS_ASSET_ID)
    eox = by_id.get(EOX_ASSET_ID)
    gibs = by_id.get(GIBS_ASSET_ID)

    in_massgis = massgis is not None and _point_in_bounds(lon, lat, massgis["bounds"])
    fallback_from: str | None = None
    fallback_reason: str | None = None

    candidates: list[tuple[dict[str, Any], int, bool]] = []
    if z_int >= 14:
        if in_massgis and massgis is not None:
            mg_z = min(z_int, int(massgis["maxzoom"]))
            candidates.append((massgis, mg_z, z_int > int(massgis["maxzoom"])))
        else:
            fallback_from = MASSGIS_ASSET_ID
            fallback_reason = "outside_massgis_coverage_404"
        if eox is not None:
            candidates.append((eox, min(z_int, int(eox["maxzoom"])), True))
        if gibs is not None:
            candidates.append((gibs, min(z_int, int(gibs["maxzoom"])), True))
    elif z_int >= 7:
        if eox is not None:
            candidates.append((eox, min(z_int, int(eox["maxzoom"])), False))
        if gibs is not None:
            candidates.append((gibs, min(z_int, int(gibs["maxzoom"])), z_int > int(gibs["maxzoom"])))
    else:
        if gibs is not None:
            candidates.append((gibs, max(int(gibs["minzoom"]), min(z_int, int(gibs["maxzoom"]))), False))

    failed: list[dict[str, Any]] = []
    for asset, eff_z, overzoom in candidates:
        aid = str(asset["id"])
        ok, status = _provider_is_healthy(aid, provider_status)
        if not ok:
            failed.append({"asset_id": aid, "status": status})
            if fallback_from is None:
                fallback_from = aid
                fallback_reason = f"provider_status_{status}"
            continue
        tile_url, uz, ux, uy = _format_tile_url(str(asset["url"]), lon, lat, eff_z)
        return {
            "mode": "direct_imagery",
            "imagery_available": True,
            "asset_id": aid,
            "delivery_mode": asset["delivery_mode"],
            "requested_zoom": z_int,
            "effective_zoom": uz,
            "overzoom": overzoom,
            "tile_xyz": {"z": uz, "x": ux, "y": uy},
            "tile_url": tile_url,
            "attribution": asset["rights"]["attribution"],
            "fallback_from": fallback_from,
            "fallback_reason": fallback_reason,
            "failed_providers": failed,
            "badge_text": None,
        }

    return {
        "mode": "vector_fallback",
        "imagery_available": False,
        "asset_id": None,
        "tile_url": None,
        "reason": "upstream_unavailable",
        "badge_text": UNAVAILABLE_BADGE_TEXT,
        "attribution": "Town of Provincetown Vector Basemap",
        "failed_providers": failed,
    }


# ---------------------------------------------------------------------------
# Waterfront Landmark Alignment & Live Direct Endpoint Probing
# ---------------------------------------------------------------------------


def verify_waterfront_landmarks(
    manifest: Mapping[str, Any],
    control_points: Mapping[str, Any],
) -> dict[str, Any]:
    """Verify waterfront landmarks lie strictly inside MassGIS bounds and MassGIS inside satellite bounds."""
    by_id = {str(a["id"]): a for a in manifest.get("assets", [])}
    massgis = by_id[MASSGIS_ASSET_ID]
    eox = by_id[EOX_ASSET_ID]
    gibs = by_id[GIBS_ASSET_ID]

    mw, ms, me, mn = [float(v) for v in massgis["bounds"]]
    cp_by_id = {p["id"]: p for p in control_points["control_points"]}

    landmarks: list[dict[str, Any]] = []
    all_inside = True
    for cp_id in WATERFRONT_LANDMARK_IDS:
        cp = cp_by_id[cp_id]
        lon, lat = float(cp["epsg4326_lonlat"][0]), float(cp["epsg4326_lonlat"][1])
        inside = _point_in_bounds(lon, lat, [mw, ms, me, mn])
        all_inside = all_inside and inside
        _, z15, x15, y15 = _format_tile_url(str(massgis["url"]), lon, lat, 15)
        _, z17, x17, y17 = _format_tile_url(str(massgis["url"]), lon, lat, 17)
        landmarks.append(
            {
                "id": cp_id,
                "name": cp["name"],
                "lonlat": [lon, lat],
                "inside_massgis_bounds": inside,
                "massgis_tile_z15": {"z": z15, "x": x15, "y": y15},
                "massgis_tile_z17": {"z": z17, "x": x17, "y": y17},
            }
        )

    sat_encloses_massgis = True
    for sat in (gibs, eox):
        sw, ss, se, sn = [float(v) for v in sat["bounds"]]
        if not (sw < mw and se > me and ss < ms and sn > mn):
            sat_encloses_massgis = False

    return {
        "massgis_crs": massgis["crs"],
        "massgis_bounds": [mw, ms, me, mn],
        "all_landmarks_inside_massgis": all_inside,
        "satellite_strictly_encloses_massgis": sat_encloses_massgis,
        "landmarks": landmarks,
    }


def _probe_single_tile_url(url: str, *, timeout: float, origin: str) -> dict[str, Any]:
    """Send a lightweight GET probe with Origin header and immediately discard tile bytes."""
    req = urllib.request.Request(
        url,
        headers={
            "Origin": origin,
            "User-Agent": "ProvincetownDataCatalog/1.0 (+https://github.com/Town-of-Provincetown/data-catalog)",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(resp.status)
            headers = {k.lower(): v for k, v in resp.headers.items()}
            payload = resp.read()
            is_jpeg = payload[:3] == b"\xff\xd8\xff"
            is_png = payload[:8] == b"\x89PNG\r\n\x1a\n"
            byte_len = len(payload)
            del payload
            return {
                "url": url,
                "status": status,
                "content_type": headers.get("content-type"),
                "access_control_allow_origin": headers.get("access-control-allow-origin"),
                "cache_control": headers.get("cache-control"),
                "payload_bytes": byte_len,
                "image_format_detected": "jpeg" if is_jpeg else ("png" if is_png else "other"),
                "tiles_stored_locally": False,
            }
    except urllib.error.HTTPError as err:
        try:
            return {
                "url": url,
                "status": int(err.code),
                "content_type": err.headers.get("Content-Type") if err.headers else None,
                "access_control_allow_origin": (
                    err.headers.get("Access-Control-Allow-Origin") if err.headers else None
                ),
                "tiles_stored_locally": False,
            }
        finally:
            err.close()
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        reason = getattr(err, "reason", err)
        return {
            "url": url,
            "status": None,
            "error_type": type(err).__name__,
            "error": str(reason),
            "tiles_stored_locally": False,
        }


def verify_imagery_endpoints(
    manifest: Mapping[str, Any],
    *,
    timeout: float = 12.0,
    origin: str = DEFAULT_ORIGIN,
) -> dict[str, Any]:
    """Verify live direct-access tile endpoints without storing or mirroring any tile bytes."""
    by_id = {str(a["id"]): a for a in manifest.get("assets", [])}
    pier_lon, pier_lat = MACMILLAN_PIER_PROBE_LONLAT
    off_lon, off_lat = OFFSHORE_OUT_OF_COVERAGE_LONLAT

    gibs_url, _, _, _ = _format_tile_url(str(by_id[GIBS_ASSET_ID]["url"]), pier_lon, pier_lat, 4)
    eox_url, _, _, _ = _format_tile_url(str(by_id[EOX_ASSET_ID]["url"]), pier_lon, pier_lat, 10)
    mg15_url, _, _, _ = _format_tile_url(str(by_id[MASSGIS_ASSET_ID]["url"]), pier_lon, pier_lat, 15)
    mg17_url, _, _, _ = _format_tile_url(str(by_id[MASSGIS_ASSET_ID]["url"]), pier_lon, pier_lat, 17)
    mg_off_url, _, _, _ = _format_tile_url(str(by_id[MASSGIS_ASSET_ID]["url"]), off_lon, off_lat, 15)

    probes = {
        "gibs_z4_pier": _probe_single_tile_url(gibs_url, timeout=timeout, origin=origin),
        "eox_z10_pier": _probe_single_tile_url(eox_url, timeout=timeout, origin=origin),
        "massgis_z15_pier": _probe_single_tile_url(mg15_url, timeout=timeout, origin=origin),
        "massgis_z17_pier": _probe_single_tile_url(mg17_url, timeout=timeout, origin=origin),
        "massgis_z15_offshore_404": _probe_single_tile_url(mg_off_url, timeout=timeout, origin=origin),
    }
    all_expected = (
        probes["gibs_z4_pier"]["status"] == 200
        and probes["eox_z10_pier"]["status"] == 200
        and probes["massgis_z15_pier"]["status"] == 200
        and probes["massgis_z17_pier"]["status"] == 200
        and probes["massgis_z15_offshore_404"]["status"] == 404
    )
    return {
        "status": "verified_live" if all_expected else "degraded",
        "origin_probed": origin,
        "all_expected_statuses_matched": all_expected,
        "tiles_cached_or_mirrored": False,
        "probes": probes,
    }


# ---------------------------------------------------------------------------
# Policy Document & End-to-End Build Orchestrator
# ---------------------------------------------------------------------------


def build_imagery_policy(
    *,
    manifest: Mapping[str, Any],
    control_points: Mapping[str, Any],
    live_probe: Mapping[str, Any] | None = None,
    mode: str = "offline",
) -> dict[str, Any]:
    """Assemble imagery_policy.json documenting rights, zoom transitions, fallback contract, and QA."""
    pier_lon, pier_lat = MACMILLAN_PIER_PROBE_LONLAT
    off_lon, off_lat = OFFSHORE_OUT_OF_COVERAGE_LONLAT
    landmarks = verify_waterfront_landmarks(manifest, control_points)

    sample_transitions = {
        "z4_pier": resolve_imagery_source(pier_lon, pier_lat, 4, manifest=manifest),
        "z10_pier": resolve_imagery_source(pier_lon, pier_lat, 10, manifest=manifest),
        "z15_pier": resolve_imagery_source(pier_lon, pier_lat, 15, manifest=manifest),
        "z15_offshore_404_fallback": resolve_imagery_source(off_lon, off_lat, 15, manifest=manifest),
        "z15_all_503_vector_fallback": resolve_imagery_source(
            pier_lon,
            pier_lat,
            15,
            manifest=manifest,
            provider_status={MASSGIS_ASSET_ID: 503, EOX_ASSET_ID: 503, GIBS_ASSET_ID: 503},
        ),
        "z15_offline_vector_fallback": resolve_imagery_source(
            pier_lon,
            pier_lat,
            15,
            manifest=manifest,
            online=False,
        ),
    }

    return {
        "mode": mode,
        "edition": manifest["edition"],
        "delivery_policy": {
            "delivery_mode": "direct",
            "railway_hosting_allowed": False,
            "server_mirroring_allowed": False,
            "permitted_caching": "Standard browser HTTP cache headers only; zero server-side caching or bulk redistribution.",
            "excluded_sources": [
                "Third-party street/imagery sources without public direct-display rights (such as reference-only tiles)."
            ],
        },
        "providers": [
            {
                "asset_id": a["id"],
                "parent": a["parents"][0],
                "delivery_mode": a["delivery_mode"],
                "redistribution": a["rights"]["redistribution"],
                "access": a["rights"]["access"],
                "license": a["rights"]["license"],
                "attribution": a["rights"]["attribution"],
                "minzoom": a["minzoom"],
                "maxzoom": a["maxzoom"],
                "bounds": a["bounds"],
                "crs": a["crs"],
                "tile_scheme": a["tile_scheme"],
                "vintage": a["source_editions"][0]["vintage"],
                "url_template": a["url"],
            }
            for a in manifest["assets"]
        ],
        "zoom_transitions": [
            {"zoom_range": "z0-z6", "primary_asset_id": GIBS_ASSET_ID, "fallback_asset_id": None},
            {"zoom_range": "z7-z13", "primary_asset_id": EOX_ASSET_ID, "fallback_asset_id": GIBS_ASSET_ID},
            {
                "zoom_range": "z14-z18 (inside MassGIS Provincetown bounds)",
                "primary_asset_id": MASSGIS_ASSET_ID,
                "fallback_asset_id": EOX_ASSET_ID,
            },
            {
                "zoom_range": "z14-z18 (outside MassGIS bounds / offshore HTTP 404)",
                "primary_asset_id": EOX_ASSET_ID,
                "fallback_asset_id": GIBS_ASSET_ID,
            },
        ],
        "preview_fallback_contract": {
            "query_parameter": "?style=satellite",
            "style_toggle_selector": '[data-style="satellite"], button:has-text("Satellite")',
            "monitored_hosts": [
                "tiles.arcgis.com",
                "tiles.maps.eox.at",
                "gibs.earthdata.nasa.gov",
            ],
            "on_offshore_404": "Keep MassGIS transparent offshore and display underlying EOX/GIBS satellite tile without error.",
            "on_upstream_503_or_timeout": {
                "fallback_layer": "Hosted vector basemap (M3/M4 PMTiles)",
                "visible_badge_text": UNAVAILABLE_BADGE_TEXT,
                "canvas_must_remain_visible": True,
                "zero_uncaught_pageerrors": True,
            },
            "on_offline_mode": {
                "fallback_layer": "Hosted/cached vector basemap",
                "visible_badge_text": OFFLINE_BADGE_TEXT,
                "canvas_must_remain_visible": True,
                "zero_uncaught_pageerrors": True,
            },
        },
        "water_plane_caveat": {
            "ortho_baked_water_level_navd88_ft": ORTHO_BAKED_WATER_LEVEL_NAVD88_FT,
            "is_tide_gauge": False,
            "quantity": "imagery",
            "note": (
                "MassGIS Spring 2023 orthoimagery captures a single static tidal state (~+4.35 ft NAVD88). "
                "It is strictly visual imagery and must never be interpreted as a tide gauge or water-level measurement."
            ),
        },
        "waterfront_landmark_alignment": landmarks,
        "transition_verification_samples": sample_transitions,
        "live_endpoint_verification": live_probe
        if live_probe is not None
        else {"status": "offline_skipped", "tiles_cached_or_mirrored": False},
    }


def build_imagery(
    *,
    mode: str = "offline",
    out_dir: Path | str,
    catalog_root: Path | str | None = None,
    edition: str = DEFAULT_EDITION,
    published_at: str = DEFAULT_PUBLISHED_AT,
    catalog_revision: str = DEFAULT_CATALOG_REVISION,
    update_checked_in: bool = False,
) -> dict[str, Any]:
    """Build and validate #200 direct-access imagery manifest and transition/fallback policy."""
    if mode not in ("offline", "live"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'offline' or 'live'")

    root = Path(catalog_root).resolve() if catalog_root is not None else Path(__file__).resolve().parents[3]
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    control_points = json.loads(
        (root / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8")
    )
    manifest_doc = build_imagery_manifest(
        edition=edition,
        published_at=published_at,
        catalog_revision=catalog_revision,
    )
    assert_valid_manifest(manifest_doc, catalog_root=root)

    live_probe = verify_imagery_endpoints(manifest_doc) if mode == "live" else None
    policy_doc = build_imagery_policy(
        manifest=manifest_doc,
        control_points=control_points,
        live_probe=live_probe,
        mode=mode,
    )

    manifest_text = serialize_manifest(manifest_doc)
    policy_text = json.dumps(policy_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    (out_root / "manifest.json").write_text(manifest_text, encoding="utf-8")
    (out_root / "imagery_policy.json").write_text(policy_text, encoding="utf-8")

    if update_checked_in:
        builder_dir = root / "maps" / "builders" / "imagery"
        (builder_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")
        (builder_dir / "imagery_policy.json").write_text(policy_text, encoding="utf-8")

    return {
        "mode": mode,
        "asset_count": len(manifest_doc["assets"]),
        "all_direct": all(a["delivery_mode"] == "direct" for a in manifest_doc["assets"]),
        "all_prohibited_redistribution": all(
            a["rights"]["redistribution"] == "prohibited" for a in manifest_doc["assets"]
        ),
        "landmarks_verified": policy_doc["waterfront_landmark_alignment"]["all_landmarks_inside_massgis"],
        "satellite_encloses_massgis": policy_doc["waterfront_landmark_alignment"]["satellite_strictly_encloses_massgis"],
        "live_probe_status": policy_doc["live_endpoint_verification"]["status"],
        "manifest": manifest_doc,
        "policy": policy_doc,
    }
