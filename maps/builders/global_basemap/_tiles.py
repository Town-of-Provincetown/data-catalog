"""Shared PMTiles v3 verification, lossless MVT protobuf layer filtering, and tile utilities.

Pure Python 3.12 stdlib + ``maps.server.pmtiles`` at import time so verification,
layer inspection/filtering, and Range telemetry run cleanly inside the lean catalog
environment (``scripts/catalog/requirements.txt``). Optional geometry and vector-tile
compilation dependencies (``shapely``, ``mapbox_vector_tile``, ``pmtiles``) are
lazy-imported only inside live build helpers.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import shutil
import tempfile
import threading
import zlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from maps.server.pmtiles import (
    HEADER_SIZE,
    MAX_LEAF_DEPTH,
    ROOT_DIRECTORY_PROBE_BYTES,
    Compression,
    DirectoryEntry,
    PMTilesError,
    PMTilesHeader,
    PMTilesHttpReader,
    TileType,
    decode_directory,
    find_tile_entry,
    tileid_to_zxy,
    zxy_to_tileid,
)

WEB_MERCATOR_MAX_LAT = 85.05112877980659
EARTH_RADIUS_M = 6378137.0
EARTH_HALF_CIRCUMFERENCE = math.pi * EARTH_RADIUS_M  # 20037508.342789244
DEFAULT_MVT_EXTENT = 4096
DEFAULT_BUFFER_PIXELS = 64

_ALLOWED_COMPRESSIONS = frozenset({Compression.NONE, Compression.GZIP})
_CHUNK_BYTES = 1024 * 1024


# --- Web Mercator & Coordinate Math (Pure Stdlib) ---


def clamp_lon(lon: float) -> float:
    """Clamp longitude to finite WGS84 bounds ``[-180.0, 180.0]``."""
    return max(-180.0, min(180.0, float(lon)))


def clamp_lat(lat: float) -> float:
    """Clamp latitude to Web Mercator limits ``[-85.05112878, 85.05112878]``."""
    return max(-WEB_MERCATOR_MAX_LAT, min(WEB_MERCATOR_MAX_LAT, float(lat)))


def lonlat_to_3857(lon: float, lat: float) -> tuple[float, float]:
    """Convert WGS84 ``(lon, lat)`` to EPSG:3857 Web Mercator meters with polar clamping."""
    clamped_lon = clamp_lon(lon)
    clamped_lat = clamp_lat(lat)
    x = EARTH_RADIUS_M * math.radians(clamped_lon)
    y = EARTH_RADIUS_M * math.log(math.tan(math.pi / 4.0 + math.radians(clamped_lat) / 2.0))
    return (x, y)


def lonlat_to_zxy(lon: float, lat: float, z: int) -> tuple[int, int, int]:
    """Convert WGS84 ``(lon, lat)`` to clamped XYZ tile coordinates ``(z, x, y)``."""
    if z < 0 or z > 30:
        raise ValueError(f"Zoom out of range [0, 30]: {z}")
    n = 1 << z
    clamped_lon = clamp_lon(lon)
    clamped_lat = clamp_lat(lat)
    x = int((clamped_lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(clamped_lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    x = max(0, min(n - 1, x))
    y = max(0, min(n - 1, y))
    return (z, x, y)


def tile_bounds_3857(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Return ``(left, bottom, right, top)`` EPSG:3857 bounds for XYZ tile ``(z, x, y)``."""
    n = 1 << z
    tile_span = (2.0 * EARTH_HALF_CIRCUMFERENCE) / n
    left = -EARTH_HALF_CIRCUMFERENCE + x * tile_span
    right = left + tile_span
    top = EARTH_HALF_CIRCUMFERENCE - y * tile_span
    bottom = top - tile_span
    return (left, bottom, right, top)


def bbox_to_tile_ranges(
    west: float,
    south: float,
    east: float,
    north: float,
    z: int,
) -> tuple[int, int, int, int]:
    """Return inclusive ``(x_min, x_max, y_min, y_max)`` XYZ tile bounds covering bbox."""
    if west >= east or south >= north:
        raise ValueError(f"Invalid bbox: {(west, south, east, north)!r}")
    n = 1 << z
    # Slightly inset east/north boundaries when aligned with exact tile edges
    # unless the bbox spans the full globe.
    eps = 1e-9
    w_clamped = clamp_lon(west)
    e_clamped = clamp_lon(east)
    s_clamped = clamp_lat(south)
    n_clamped = clamp_lat(north)

    _, x_min, y_max = lonlat_to_zxy(w_clamped, s_clamped + (eps if s_clamped + eps < n_clamped else 0.0), z)
    _, x_max, y_min = lonlat_to_zxy(e_clamped - (eps if e_clamped - eps > w_clamped else 0.0), n_clamped - (eps if n_clamped - eps > s_clamped else 0.0), z)
    if e_clamped >= 180.0:
        x_max = n - 1
    if w_clamped <= -180.0:
        x_min = 0
    if n_clamped >= WEB_MERCATOR_MAX_LAT - 1e-6:
        y_min = 0
    if s_clamped <= -WEB_MERCATOR_MAX_LAT + 1e-6:
        y_max = n - 1
    return (min(x_min, x_max), max(x_min, x_max), min(y_min, y_max), max(y_min, y_max))


# --- Hashing Helpers ---


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str) -> str:
    """Return lowercase hexadecimal SHA-256 digest of file at ``path`` (streaming)."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_BYTES)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# --- Pure-Stdlib Lossless Top-Level MVT v2 Protobuf Layer Filter ---


def _read_pb_varint(buf: bytes | memoryview, pos: int, end: int) -> tuple[int, int]:
    """Decode unsigned protobuf varint inside ``buf[pos:end]``."""
    result = 0
    shift = 0
    while pos < end:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("Protobuf varint exceeds 64 bits")
    raise ValueError("Truncated protobuf varint")


def _skip_pb_field(buf: bytes | memoryview, pos: int, end: int, wire_type: int) -> int:
    """Advance ``pos`` past a protobuf field value of ``wire_type``."""
    if wire_type == 0:  # varint
        _, pos = _read_pb_varint(buf, pos, end)
        return pos
    if wire_type == 1:  # 64-bit
        if pos + 8 > end:
            raise ValueError("Truncated 64-bit protobuf field")
        return pos + 8
    if wire_type == 2:  # length-delimited
        length, pos = _read_pb_varint(buf, pos, end)
        if pos + length > end:
            raise ValueError("Truncated length-delimited protobuf field")
        return pos + length
    if wire_type == 5:  # 32-bit
        if pos + 4 > end:
            raise ValueError("Truncated 32-bit protobuf field")
        return pos + 4
    if wire_type == 3:  # deprecated start group
        while pos < end:
            tag, pos = _read_pb_varint(buf, pos, end)
            wt = tag & 0x7
            if wt == 4:
                return pos
            pos = _skip_pb_field(buf, pos, end, wt)
        raise ValueError("Unterminated protobuf group")
    raise ValueError(f"Invalid protobuf wire type: {wire_type}")


def _extract_layer_name(buf: bytes | memoryview, start: int, end: int) -> str | None:
    """Extract ``Layer.name`` (field 1, wire type 2) from an MVT ``Layer`` message."""
    pos = start
    while pos < end:
        tag, pos = _read_pb_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == 1 and wire_type == 2:
            name_len, pos = _read_pb_varint(buf, pos, end)
            if pos + name_len > end:
                raise ValueError("Truncated MVT Layer.name field")
            return bytes(buf[pos : pos + name_len]).decode("utf-8")
        pos = _skip_pb_field(buf, pos, end, wire_type)
    return None


def iter_mvt_layers(raw_mvt: bytes) -> list[tuple[str, bytes]]:
    """Scan top-level MVT ``Tile.layers`` (field 3, wire type 2) losslessly.

    Returns ``[(layer_name, exact_top_level_field_bytes), ...]`` without decoding
    any geometries, keys, or values.
    """
    if not raw_mvt:
        return []
    view = memoryview(raw_mvt)
    pos = 0
    total = len(view)
    layers: list[tuple[str, bytes]] = []
    while pos < total:
        field_start = pos
        tag, pos = _read_pb_varint(view, pos, total)
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == 0:
            raise ValueError("Invalid protobuf field number 0 in MVT Tile")
        if field_num == 3 and wire_type == 2:
            payload_len, pos = _read_pb_varint(view, pos, total)
            payload_end = pos + payload_len
            if payload_end > total:
                raise ValueError("Truncated MVT Tile.layers payload")
            layer_name = _extract_layer_name(view, pos, payload_end)
            if layer_name is None:
                raise ValueError("MVT Layer message missing required name (field 1)")
            layers.append((layer_name, bytes(view[field_start:payload_end])))
            pos = payload_end
        else:
            pos = _skip_pb_field(view, pos, total, wire_type)
    return layers


def inspect_mvt_layer_names(raw_mvt: bytes) -> list[str]:
    """Return ordered list of MVT layer names present in an uncompressed MVT tile."""
    return [name for name, _ in iter_mvt_layers(raw_mvt)]


def filter_mvt_layers(
    raw_mvt: bytes,
    allowed_layers: set[str] | frozenset[str] | Sequence[str],
) -> bytes:
    """Filter top-level MVT ``Tile.layers`` to ``allowed_layers`` bit-for-bit losslessly.

    Retained layers are copied verbatim as exact original protobuf wire bytes without
    decoding or re-quantizing geometries. Returns ``b""`` if no allowed layers remain.
    """
    if not raw_mvt:
        return b""
    allowed = allowed_layers if isinstance(allowed_layers, (set, frozenset)) else frozenset(allowed_layers)
    kept = [raw_field for name, raw_field in iter_mvt_layers(raw_mvt) if name in allowed]
    if not kept:
        return b""
    return b"".join(kept)


# --- Pure-Stdlib PMTiles v3 Random-Access Reader & Strict Verifier ---


def _decompress_pmtiles_bytes(data: bytes, compression: Compression) -> bytes:
    if compression is Compression.NONE:
        return data
    if compression is Compression.GZIP:
        try:
            return gzip.decompress(data)
        except (OSError, zlib.error) as exc:
            raise PMTilesError(f"Gzip decompression failed: {exc}") from exc
    raise PMTilesError(f"Unsupported PMTiles compression: {compression.name}")


def _decode_pmtiles_directory(
    data: bytes,
    *,
    compression: Compression,
) -> list[DirectoryEntry]:
    try:
        return decode_directory(data, compression=compression)
    except (OSError, zlib.error) as exc:
        raise PMTilesError(f"Directory decompression failed: {exc}") from exc


def read_pmtiles_header(path: Path | str) -> PMTilesHeader:
    """Read and unpack the 127-byte PMTiles v3 header from a local file."""
    with Path(path).open("rb") as fh:
        raw = fh.read(HEADER_SIZE)
    return PMTilesHeader.unpack(raw)


def read_pmtiles_metadata(path: Path | str) -> dict[str, Any]:
    """Read and parse the JSON metadata section of a local PMTiles v3 archive."""
    p = Path(path)
    with p.open("rb") as fh:
        hdr = PMTilesHeader.unpack(fh.read(HEADER_SIZE))
        if hdr.metadata_length == 0:
            return {}
        fh.seek(hdr.metadata_offset)
        raw_meta = fh.read(hdr.metadata_length)
    if len(raw_meta) != hdr.metadata_length:
        raise PMTilesError("Truncated PMTiles metadata section")
    decompressed = _decompress_pmtiles_bytes(raw_meta, hdr.internal_compression)
    parsed = json.loads(decompressed.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise PMTilesError("PMTiles metadata must be a JSON object")
    return parsed


def read_pmtiles_tile(
    path: Path | str,
    z: int,
    x: int,
    y: int,
    *,
    decompress: bool = True,
) -> bytes | None:
    """Random-access read a single ``(z, x, y)`` tile from a local PMTiles v3 file."""
    p = Path(path)
    tile_id = zxy_to_tileid(z, x, y)
    with p.open("rb") as fh:
        hdr = PMTilesHeader.unpack(fh.read(HEADER_SIZE))
        fh.seek(hdr.root_dir_offset)
        root_raw = fh.read(hdr.root_dir_length)
        if len(root_raw) != hdr.root_dir_length:
            raise PMTilesError("Truncated PMTiles root directory")
        entries: Sequence[DirectoryEntry] = _decode_pmtiles_directory(
            root_raw, compression=hdr.internal_compression
        )
        tile_entry: DirectoryEntry | None = None
        for _ in range(MAX_LEAF_DEPTH + 1):
            found = find_tile_entry(entries, tile_id)
            if found is None:
                return None
            if found.run_length > 0:
                tile_entry = found
                break
            fh.seek(hdr.leaf_dirs_offset + found.offset)
            leaf_raw = fh.read(found.length)
            if len(leaf_raw) != found.length:
                raise PMTilesError("Truncated PMTiles leaf directory")
            entries = _decode_pmtiles_directory(leaf_raw, compression=hdr.internal_compression)
        else:
            raise PMTilesError("Exceeded PMTiles v3 maximum leaf directory depth")

        if tile_entry is None:
            return None
        fh.seek(hdr.tile_data_offset + tile_entry.offset)
        raw_tile = fh.read(tile_entry.length)
        if len(raw_tile) != tile_entry.length:
            raise PMTilesError("Truncated PMTiles tile payload")
        if decompress:
            return _decompress_pmtiles_bytes(raw_tile, hdr.tile_compression)
        return raw_tile


def _extract_vector_layers(metadata: Mapping[str, Any]) -> list[str]:
    names: list[str] = []
    vls = metadata.get("vector_layers")
    if isinstance(vls, list):
        for entry in vls:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                names.append(entry["id"])
            elif isinstance(entry, str):
                names.append(entry)
    return names


def _select_manifest_asset_for_path(
    manifest: Mapping[str, Any],
    archive_path: Path,
) -> Mapping[str, Any] | None:
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        return None
    target_name = archive_path.name.lower()
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        url = asset.get("url")
        if isinstance(url, str) and Path(urlsplit(url).path).name.lower() == target_name:
            return asset
    if len(assets) == 1 and isinstance(assets[0], Mapping):
        return assets[0]
    return None


def verify_pmtiles(
    path: Path | str,
    *,
    expected_sha256: str | None = None,
    manifest_path: Path | str | None = None,
    expected_minzoom: int | None = None,
    expected_maxzoom: int | None = None,
    required_layers: Sequence[str] | None = None,
    expected_bounds: tuple[float, float, float, float] | None = None,
    bounds_tolerance: float = 0.2,
    sample_tiles: Sequence[tuple[int, int, int]] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Verify PMTiles v3 binary integrity, directories, metadata, sample MVT tiles, and checksum.

    Returns ``{"ok": True, ...}`` on success or ``{"ok": False, "error": ..., "errors": [...]}``
    on failure (raising ``ValueError`` when ``strict=True``). Pure stdlib + ``maps.server.pmtiles``.
    """
    p = Path(path)
    errors: list[str] = []

    def _fail(msg: str) -> dict[str, Any]:
        errors.append(msg)
        if strict:
            raise ValueError(msg)
        return {"ok": False, "path": str(p), "error": errors[0], "errors": list(errors)}

    if not p.exists() or not p.is_file():
        return _fail(f"PMTiles archive does not exist or is not a regular file: {p}")

    size_bytes = p.stat().st_size
    if size_bytes < HEADER_SIZE:
        return _fail(
            f"PMTiles archive truncated ({size_bytes} bytes < minimum {HEADER_SIZE}-byte header)"
        )

    try:
        with p.open("rb") as fh:
            hdr_bytes = fh.read(HEADER_SIZE)
            header = PMTilesHeader.unpack(hdr_bytes)

            if header.spec_version != 3:
                return _fail(f"Expected PMTiles spec_version 3, got {header.spec_version}")
            if not header.clustered:
                return _fail("PMTiles v3 archive must be clustered (clustered=True)")
            if header.internal_compression not in _ALLOWED_COMPRESSIONS:
                return _fail(
                    f"Unsupported PMTiles internal_compression: {header.internal_compression.name}"
                )
            if header.tile_compression not in _ALLOWED_COMPRESSIONS:
                return _fail(
                    f"Unsupported PMTiles tile_compression: {header.tile_compression.name}"
                )
            if header.tile_type is not TileType.MVT:
                return _fail(f"Expected MVT tile_type, got {header.tile_type.name}")
            if header.addressed_tiles_count < 1:
                return _fail("PMTiles archive contains 0 addressed tiles")

            # Header bounds sanity.
            w, s, e, n = header.bounds
            if not all(math.isfinite(c) for c in (w, s, e, n)):
                return _fail(f"Non-finite PMTiles header bounds: {header.bounds}")
            if not (-180.0 <= w < e <= 180.0 and -90.0 <= s < n <= 90.0):
                return _fail(f"Invalid WGS84 PMTiles header bounds: {header.bounds}")

            # Structural offset / length bounds against file size.
            if header.root_dir_offset + header.root_dir_length > ROOT_DIRECTORY_PROBE_BYTES:
                return _fail(
                    f"Header + root directory ({header.root_dir_offset + header.root_dir_length} B) "
                    f"exceeds 16,384-byte probe limit"
                )
            for label, off, length in (
                ("root_dir", header.root_dir_offset, header.root_dir_length),
                ("metadata", header.metadata_offset, header.metadata_length),
                ("leaf_dirs", header.leaf_dirs_offset, header.leaf_dirs_length),
                ("tile_data", header.tile_data_offset, header.tile_data_length),
            ):
                if off + length > size_bytes:
                    return _fail(
                        f"PMTiles {label} range [{off}, {off + length}) exceeds file size {size_bytes}"
                    )

            # Decode root directory.
            fh.seek(header.root_dir_offset)
            root_raw = fh.read(header.root_dir_length)
            if len(root_raw) != header.root_dir_length:
                return _fail("Truncated PMTiles root directory")
            root_entries = _decode_pmtiles_directory(
                root_raw, compression=header.internal_compression
            )

            # Traverse & validate leaf directories (tracking observed zoom bounds and sample tiles).
            leaf_dir_count = 0
            first_tile_entry: DirectoryEntry | None = None
            last_tile_entry: DirectoryEntry | None = None
            tail_tile_entry: DirectoryEntry | None = None
            tail_end = -1
            min_tile_id: int | None = None
            max_tile_id: int | None = None

            def _record_tile_entry(ent: DirectoryEntry) -> None:
                nonlocal first_tile_entry, last_tile_entry, tail_tile_entry, tail_end
                nonlocal min_tile_id, max_tile_id
                if ent.tile_id < 0 or ent.run_length <= 0:
                    raise PMTilesError(
                        f"Invalid tile directory entry: tile_id={ent.tile_id}, run_length={ent.run_length}"
                    )
                if ent.offset < 0 or ent.length < 0 or ent.offset + ent.length > header.tile_data_length:
                    raise PMTilesError(
                        f"Tile entry {ent.tile_id} slice [{ent.offset}, {ent.offset + ent.length}) "
                        f"exceeds tile_data_length {header.tile_data_length}"
                    )
                start_id = ent.tile_id
                end_id = ent.tile_id + ent.run_length - 1
                if min_tile_id is None or start_id < min_tile_id:
                    min_tile_id = start_id
                if max_tile_id is None or end_id > max_tile_id:
                    max_tile_id = end_id
                if first_tile_entry is None:
                    first_tile_entry = ent
                last_tile_entry = ent
                end_pos = ent.offset + ent.length
                if end_pos > tail_end:
                    tail_end = end_pos
                    tail_tile_entry = ent

            def _walk_directory(entries: Sequence[DirectoryEntry], depth: int) -> None:
                nonlocal leaf_dir_count
                for entry in entries:
                    if entry.run_length == 0:
                        if depth >= MAX_LEAF_DEPTH:
                            raise PMTilesError("Exceeded PMTiles v3 maximum leaf directory depth")
                        leaf_dir_count += 1
                        if (
                            entry.offset < 0
                            or entry.length <= 0
                            or entry.offset + entry.length > header.leaf_dirs_length
                        ):
                            raise PMTilesError(
                                f"Leaf pointer {entry.tile_id} slice [{entry.offset}, {entry.offset + entry.length}) "
                                f"exceeds leaf_dirs_length {header.leaf_dirs_length}"
                            )
                        fh.seek(header.leaf_dirs_offset + entry.offset)
                        leaf_raw = fh.read(entry.length)
                        if len(leaf_raw) != entry.length:
                            raise PMTilesError(
                                f"Truncated leaf directory at offset {entry.offset}"
                            )
                        leaf_entries = _decode_pmtiles_directory(
                            leaf_raw, compression=header.internal_compression
                        )
                        _walk_directory(leaf_entries, depth + 1)
                    else:
                        _record_tile_entry(entry)

            _walk_directory(root_entries, 0)

            if min_tile_id is None or max_tile_id is None:
                return _fail("PMTiles directories contain 0 tile entries")
            observed_min_zoom, _, _ = tileid_to_zxy(min_tile_id)
            observed_max_zoom, _, _ = tileid_to_zxy(max_tile_id)
            if observed_min_zoom < header.min_zoom or observed_max_zoom > header.max_zoom:
                return _fail(
                    f"Directory tile zoom range [{observed_min_zoom}, {observed_max_zoom}] "
                    f"exceeds header zoom bounds [{header.min_zoom}, {header.max_zoom}]"
                )

            # Decode and validate metadata JSON.
            metadata: dict[str, Any] = {}
            if header.metadata_length > 0:
                fh.seek(header.metadata_offset)
                meta_raw = fh.read(header.metadata_length)
                meta_text = _decompress_pmtiles_bytes(
                    meta_raw, header.internal_compression
                ).decode("utf-8")
                if "pierkeeper" in meta_text.lower():
                    return _fail("PMTiles metadata contains forbidden 'pierkeeper' reference")
                parsed_meta = json.loads(meta_text)
                if not isinstance(parsed_meta, dict):
                    return _fail("PMTiles metadata JSON must be an object")
                if "pierkeeper" in json.dumps(parsed_meta, ensure_ascii=False).lower():
                    return _fail("PMTiles metadata contains forbidden 'pierkeeper' reference")
                metadata = parsed_meta

            vector_layers = _extract_vector_layers(metadata)

            # Decompress and MVT-frame-check first, last, and tail-most tiles
            # (catches trailing bit-flips even when expected_sha256 is omitted!).
            probe_entries: list[DirectoryEntry] = []
            seen_offsets: set[tuple[int, int]] = set()
            for cand in (first_tile_entry, last_tile_entry, tail_tile_entry):
                if cand is not None:
                    key = (cand.offset, cand.length)
                    if key not in seen_offsets:
                        seen_offsets.add(key)
                        probe_entries.append(cand)

            samples_checked = 0
            for ent in probe_entries:
                fh.seek(header.tile_data_offset + ent.offset)
                raw_tile = fh.read(ent.length)
                if len(raw_tile) != ent.length:
                    return _fail(f"Truncated tile bytes at offset {ent.offset}")
                mvt_bytes = _decompress_pmtiles_bytes(raw_tile, header.tile_compression)
                inspect_mvt_layer_names(mvt_bytes)
                samples_checked += 1

            # Check explicit caller-supplied sample tiles if requested.
            if sample_tiles:
                for tz, tx, ty in sample_tiles:
                    mvt_bytes = read_pmtiles_tile(p, tz, tx, ty, decompress=True)
                    if not mvt_bytes:
                        return _fail(f"Required sample tile {(tz, tx, ty)} missing or empty")
                    inspect_mvt_layer_names(mvt_bytes)
                    samples_checked += 1

    except (
        PMTilesError,
        ValueError,
        OverflowError,
        OSError,
        EOFError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        zlib.error,
    ) as exc:
        return _fail(f"PMTiles structural verification failed: {exc}")

    # Optional manifest alignment checks (pure stdlib JSON read).
    manifest_sha: str | None = None
    manifest_size: int | None = None
    manifest_minzoom: int | None = None
    manifest_maxzoom: int | None = None
    manifest_bounds: tuple[float, float, float, float] | None = None
    manifest_layers: list[str] = []
    if manifest_path is not None:
        mp = Path(manifest_path)
        if not mp.is_file():
            return _fail(f"Manifest path not found: {mp}")
        try:
            manifest_doc = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return _fail(f"Unable to parse manifest {mp}: {exc}")
        asset = _select_manifest_asset_for_path(manifest_doc, p)
        if asset is None:
            return _fail(f"No matching asset found in manifest {mp} for {p.name}")
        if isinstance(asset.get("sha256"), str) and asset["sha256"]:
            manifest_sha = asset["sha256"].lower()
        if isinstance(asset.get("size_bytes"), int):
            manifest_size = asset["size_bytes"]
        if isinstance(asset.get("minzoom"), int):
            manifest_minzoom = asset["minzoom"]
        if isinstance(asset.get("maxzoom"), int):
            manifest_maxzoom = asset["maxzoom"]
        if isinstance(asset.get("bounds"), list) and len(asset["bounds"]) == 4:
            manifest_bounds = tuple(float(c) for c in asset["bounds"])
        raw_source_layers = asset.get("source_layers")
        if isinstance(raw_source_layers, list):
            manifest_layers = [
                layer for layer in raw_source_layers if isinstance(layer, str) and layer.strip()
            ]

    # Compute streaming SHA-256 and validate checksum & size expectations.
    actual_sha256 = sha256_file(p)
    target_sha = expected_sha256.lower() if expected_sha256 else manifest_sha
    if target_sha and actual_sha256 != target_sha:
        return _fail(f"SHA-256 mismatch: expected {target_sha}, actual {actual_sha256}")
    if manifest_sha and expected_sha256 and manifest_sha != expected_sha256.lower():
        return _fail(
            f"Manifest SHA-256 ({manifest_sha}) disagrees with expected_sha256 ({expected_sha256})"
        )
    if manifest_size is not None and size_bytes != manifest_size:
        return _fail(f"File size mismatch: manifest {manifest_size} != actual {size_bytes}")

    # Zoom & layer & bounds expectations.
    minz_req = expected_minzoom if expected_minzoom is not None else manifest_minzoom
    maxz_req = expected_maxzoom if expected_maxzoom is not None else manifest_maxzoom
    if minz_req is not None and header.min_zoom != minz_req:
        return _fail(f"Header min_zoom {header.min_zoom} != expected {minz_req}")
    if maxz_req is not None and header.max_zoom != maxz_req:
        return _fail(f"Header max_zoom {header.max_zoom} != expected {maxz_req}")
    if minz_req is not None and observed_min_zoom < minz_req:
        return _fail(
            f"Directory contains tile at zoom {observed_min_zoom} < expected minzoom {minz_req}"
        )
    if maxz_req is not None and observed_max_zoom > maxz_req:
        return _fail(
            f"Directory contains tile at zoom {observed_max_zoom} > expected maxzoom {maxz_req}"
        )

    effective_required_layers: list[str] = []
    seen_req_lower: set[str] = set()
    for layer in (*(required_layers or ()), *manifest_layers):
        lower = layer.lower()
        if lower not in seen_req_lower:
            seen_req_lower.add(lower)
            effective_required_layers.append(layer)

    if effective_required_layers:
        present_lower = {layer.lower() for layer in vector_layers}
        missing = [
            layer for layer in effective_required_layers if layer.lower() not in present_lower
        ]
        if missing:
            return _fail(
                f"PMTiles metadata missing required vector_layers {missing} (found {vector_layers})"
            )

    bounds_req = expected_bounds if expected_bounds is not None else manifest_bounds
    if bounds_req is not None:
        for got, exp in zip(header.bounds, bounds_req):
            if abs(got - exp) > bounds_tolerance:
                return _fail(
                    f"Header bounds {header.bounds} diverge from expected {bounds_req} "
                    f"(tolerance {bounds_tolerance})"
                )

    return {
        "ok": True,
        "path": str(p),
        "size_bytes": size_bytes,
        "sha256": actual_sha256,
        "spec_version": header.spec_version,
        "tile_type": header.tile_type.name,
        "internal_compression": header.internal_compression.name,
        "tile_compression": header.tile_compression.name,
        "clustered": header.clustered,
        "min_zoom": header.min_zoom,
        "max_zoom": header.max_zoom,
        "observed_min_zoom": observed_min_zoom,
        "observed_max_zoom": observed_max_zoom,
        "bounds": [round(c, 7) for c in header.bounds],
        "center": [round(header.center[0], 7), round(header.center[1], 7), header.center[2]],
        "addressed_tiles_count": header.addressed_tiles_count,
        "tile_entries_count": header.tile_entries_count,
        "tile_contents_count": header.tile_contents_count,
        "root_dir_bytes": header.root_dir_length,
        "leaf_dir_count": leaf_dir_count,
        "vector_layers": sorted(vector_layers),
        "metadata": metadata,
        "samples_checked": samples_checked,
    }


# --- Pure-Stdlib Real HTTP 206 Partial-Read Regional-Pan Telemetry ---


def measure_range_pan_telemetry(
    archive_path: Path | str,
    *,
    asset_id: str,
    edition: str,
    filename: str,
    viewpoints: Sequence[tuple[str, float, float, int]],
    published_root: Path | None = None,
    origin: str = "https://town-of-provincetown.github.io",
) -> dict[str, Any]:
    """Measure genuine HTTP 206 partial-read transfer telemetry across a regional pan.

    Starts a local ``MapsDeliveryHTTPServer`` bound to an ephemeral loopback port,
    reads metadata and each regional pan viewpoint through a single signed-out
    ``PMTilesHttpReader`` session, and returns privacy-safe telemetry (no local paths
    or loopback URLs).
    """
    from maps.server.app import MapsDeliveryApp
    from maps.server.config import DeliveryConfig
    from maps.server.http_server import MapsDeliveryHTTPServer
    from maps.storage.fs_store import FilesystemObjectStore
    from maps.storage.keys import BucketZone, published_edition_key
    from maps.storage.policy import PrincipalRole
    from maps.storage.store import ScopedObjectStore

    src = Path(archive_path)
    if not src.is_file():
        raise FileNotFoundError(f"PMTiles archive not found: {src}")

    rel_key = published_edition_key(asset_id, edition, filename)
    route_path = f"/v1/maps/{rel_key}"

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if published_root is not None and (Path(published_root) / rel_key).is_file():
            serve_dir = Path(published_root)
        else:
            tmp_ctx = tempfile.TemporaryDirectory(prefix="m3_range_telemetry_")
            serve_dir = Path(tmp_ctx.name)
            dest = serve_dir / rel_key
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

        raw_store = FilesystemObjectStore(serve_dir, zone=BucketZone.PUBLISHED)
        scoped_store = ScopedObjectStore(
            raw_store,
            zone=BucketZone.PUBLISHED,
            role=PrincipalRole.DELIVERY,
        )
        config = DeliveryConfig(
            host="127.0.0.1",
            port=1,
            env="development",
            allowed_origins=(origin, "http://127.0.0.1:*"),
        )
        app = MapsDeliveryApp(scoped_store, config)
        server = MapsDeliveryHTTPServer(app, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            reader = PMTilesHttpReader(f"{server.base_url}{route_path}", origin=origin, timeout=30.0)
            reader.load_header_and_root()
            reader.read_metadata()

            pan_steps: list[dict[str, Any]] = []
            seen_zxy: set[tuple[int, int, int]] = set()
            last_report = None
            for label, lon, lat, z in viewpoints:
                tz, tx, ty = lonlat_to_zxy(lon, lat, z)
                if (tz, tx, ty) in seen_zxy:
                    continue
                seen_zxy.add((tz, tx, ty))
                tile_bytes, report = reader.read_tile(tz, tx, ty)
                last_report = report
                pan_steps.append(
                    {
                        "label": label,
                        "lon": lon,
                        "lat": lat,
                        "zxy": [tz, tx, ty],
                        "tile_found": tile_bytes is not None and len(tile_bytes) > 0,
                        "tile_size_bytes": len(tile_bytes) if tile_bytes else 0,
                        "tile_sha256": report.tile_sha256,
                    }
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    if last_report is None:
        raise ValueError("viewpoints must contain at least one tile coordinate")

    archive_size = last_report.archive_size_bytes
    wire_bytes = last_report.wire_bytes_transferred
    savings_pct = (
        round((1.0 - wire_bytes / archive_size) * 100.0, 2) if archive_size > 0 else 0.0
    )
    return {
        "asset_id": asset_id,
        "edition": edition,
        "route_path": route_path,
        "archive_size_bytes": archive_size,
        "http_requests": last_report.http_requests,
        "status_codes": list(last_report.status_codes),
        "all_206": all(code == 206 for code in last_report.status_codes),
        "ranges_requested": list(last_report.ranges_requested),
        "wire_bytes_transferred": wire_bytes,
        "bytes_transferred": wire_bytes,
        "savings_percent": savings_pct,
        "partial_read_proven": wire_bytes < archive_size,
        "access_control_allow_origin": last_report.access_control_allow_origin,
        "tiles_fetched": len(pan_steps),
        "all_tiles_found": all(step["tile_found"] for step in pan_steps),
        "pan_steps": pan_steps,
    }


# --- Lazy-Imported Spatial Projection, MVT v2 Encoding & PMTiles v3 Writing ---


def project_geojson_geometry_3857(geom_dict: Mapping[str, Any]) -> Any:
    """Convert a WGS84 GeoJSON geometry mapping to a valid EPSG:3857 Shapely geometry."""
    import numpy as np
    from shapely import make_valid, transform
    from shapely.geometry import shape

    geom = shape(geom_dict)
    if geom.is_empty:
        return geom

    def _to_mercator(coords: Any) -> Any:
        lon = np.clip(coords[:, 0], -180.0, 180.0)
        lat = np.clip(coords[:, 1], -WEB_MERCATOR_MAX_LAT, WEB_MERCATOR_MAX_LAT)
        x = EARTH_RADIUS_M * np.radians(lon)
        y = EARTH_RADIUS_M * np.log(np.tan(np.pi / 4.0 + np.radians(lat) / 2.0))
        return np.column_stack((x, y))

    projected = transform(geom, _to_mercator)
    if not projected.is_valid:
        projected = make_valid(projected)
    return projected


def _extract_matching_geoms(geom: Any, want_dim: int) -> list[Any]:
    """Extract non-empty geometries matching topological dimension (0=pt, 1=line, 2=poly)."""
    if geom is None or geom.is_empty:
        return []
    gtype = geom.geom_type
    if want_dim == 0:
        if gtype == "Point":
            return [geom]
        if gtype == "MultiPoint":
            return [g for g in geom.geoms if not g.is_empty]
    elif want_dim == 1:
        if gtype == "LineString":
            return [geom]
        if gtype == "MultiLineString":
            return [g for g in geom.geoms if not g.is_empty]
    elif want_dim == 2:
        if gtype == "Polygon":
            return [geom]
        if gtype == "MultiPolygon":
            return [g for g in geom.geoms if not g.is_empty]
    if gtype == "GeometryCollection":
        out: list[Any] = []
        for sub in geom.geoms:
            out.extend(_extract_matching_geoms(sub, want_dim))
        return out
    return []


def _geom_dimension(geom: Any) -> int:
    gtype = geom.geom_type
    if gtype in ("Point", "MultiPoint"):
        return 0
    if gtype in ("LineString", "MultiLineString"):
        return 1
    if gtype in ("Polygon", "MultiPolygon"):
        return 2
    return -1


def encode_mvt_tile(
    z: int,
    x: int,
    y: int,
    layer_features: Mapping[str, Sequence[tuple[Any, dict[str, Any]]]],
    *,
    extent: int = DEFAULT_MVT_EXTENT,
    buffer_pixels: int = DEFAULT_BUFFER_PIXELS,
    simplify_tolerance_px: float = 0.0,
) -> bytes:
    """Clip EPSG:3857 geometries with tile buffer and encode an MVT v2 protobuf tile.

    Uses ``y_coord_down=False`` on Y-up EPSG:3857 coordinates so MVT tile orientation
    matches MapLibre / slippy-tile conventions without Y-axis inversion.
    """
    import mapbox_vector_tile
    from shapely import make_valid
    from shapely.geometry import box

    left, bottom, right, top = tile_bounds_3857(z, x, y)
    tile_width = right - left
    buf_m = tile_width * (float(buffer_pixels) / float(extent))

    # Clamp buffer vertically to Web Mercator world limits while preserving interior overlap.
    clip_box = box(
        left - buf_m,
        max(-EARTH_HALF_CIRCUMFERENCE, bottom - buf_m),
        right + buf_m,
        min(EARTH_HALF_CIRCUMFERENCE, top + buf_m),
    )
    simplify_m = tile_width * (float(simplify_tolerance_px) / float(extent)) if simplify_tolerance_px > 0 else 0.0

    mvt_layers: list[dict[str, Any]] = []
    for layer_name, feats in layer_features.items():
        encoded_feats: list[dict[str, Any]] = []
        for geom, props in feats:
            if geom is None or geom.is_empty:
                continue
            dim = _geom_dimension(geom)
            if dim == 0:
                if not clip_box.intersects(geom):
                    continue
                clipped_list = _extract_matching_geoms(geom, 0)
            else:
                try:
                    clipped = geom.intersection(clip_box)
                except Exception:
                    clipped = make_valid(geom).intersection(clip_box)
                if clipped.is_empty:
                    continue
                if simplify_m > 0.0:
                    clipped = clipped.simplify(simplify_m, preserve_topology=True)
                    if not clipped.is_valid:
                        clipped = make_valid(clipped)
                clipped_list = _extract_matching_geoms(clipped, dim)
            for part in clipped_list:
                if part.is_empty:
                    continue
                encoded_feats.append({"geometry": part, "properties": props})
        if encoded_feats:
            mvt_layers.append({"name": layer_name, "features": encoded_feats})

    if not mvt_layers:
        return b""

    return mapbox_vector_tile.encode(
        mvt_layers,
        default_options={
            "quantize_bounds": (left, bottom, right, top),
            "extents": extent,
            "y_coord_down": False,
        },
    )


def _canonicalize_json(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {str(k): _canonicalize_json(obj[k]) for k in sorted(obj.keys(), key=str)}
    if isinstance(obj, list):
        return [_canonicalize_json(v) for v in obj]
    return obj


def write_pmtiles_v3_file(
    out_path: Path | str,
    tile_iter: Iterable[tuple[int, int, int, bytes]],
    *,
    metadata: Mapping[str, Any],
    bounds: tuple[float, float, float, float],
    center: tuple[float, float, int],
    min_zoom: int,
    max_zoom: int,
    precompressed_gzip: bool = False,
) -> dict[str, Any]:
    """Deterministically write a Hilbert-ordered GZIP PMTiles v3 MVT archive via ``pmtiles.writer.Writer``.

    ``tile_iter`` yields ``(z, x, y, payload_bytes)`` (either pre-sorted by Hilbert ``tile_id``
    or arbitrary order — if out of order, caller should pre-sort; this writer checks monotonic
    order and raises if non-monotonic so ``clustered=True`` is guaranteed!).
    """
    from pmtiles.tile import Compression as PMCompression
    from pmtiles.tile import TileType as PMTileType
    from pmtiles.writer import Writer

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + f".tmp.{os.getpid()}")

    tiles_written = 0
    last_tile_id = -1
    observed_min_z: int | None = None
    observed_max_z: int | None = None

    try:
        with tmp_path.open("wb") as fh:
            writer = Writer(fh)
            for z, x, y, payload in tile_iter:
                if not payload:
                    continue
                tile_id = zxy_to_tileid(z, x, y)
                if tile_id <= last_tile_id:
                    raise ValueError(
                        f"Tiles must be yielded in strictly ascending Hilbert tile_id order "
                        f"({tile_id} <= {last_tile_id} at {(z, x, y)})"
                    )
                last_tile_id = tile_id
                blob = payload if precompressed_gzip else gzip.compress(payload, mtime=0)
                writer.write_tile(tile_id, blob)
                tiles_written += 1
                if observed_min_z is None or z < observed_min_z:
                    observed_min_z = z
                if observed_max_z is None or z > observed_max_z:
                    observed_max_z = z

            if tiles_written == 0:
                raise ValueError("Refusing to write empty PMTiles v3 archive (0 tiles)")

            w, s, e, n = bounds
            cx, cy, cz = center
            header_dict: dict[str, Any] = {
                "tile_type": PMTileType.MVT,
                "tile_compression": PMCompression.GZIP,
                "min_zoom": min_zoom,
                "max_zoom": max_zoom,
                "min_lon_e7": round(w * 1e7),
                "min_lat_e7": round(s * 1e7),
                "max_lon_e7": round(e * 1e7),
                "max_lat_e7": round(n * 1e7),
                "center_zoom": int(cz),
                "center_lon_e7": round(cx * 1e7),
                "center_lat_e7": round(cy * 1e7),
            }
            canonical_meta = _canonicalize_json(dict(metadata))
            writer.finalize(header_dict, canonical_meta)

        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    return {
        "path": str(target),
        "size_bytes": target.stat().st_size,
        "sha256": sha256_file(target),
        "tiles_written": tiles_written,
        "observed_min_zoom": observed_min_z,
        "observed_max_zoom": observed_max_z,
    }
