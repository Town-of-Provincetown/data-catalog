"""Pure-Python Mapbox Vector Tile (MVT v2.1) encoder/decoder and PMTiles v3 builder.

Uses only Python 3.12 stdlib, Shapely (from scripts/catalog/requirements.txt), and
the repository's pure-stdlib ``maps.server.pmtiles`` codec. Reusable across M4
vector builders (#197 buildings, #198 roads/pier, #201 marine).
"""

from __future__ import annotations

import gzip
import math
import struct
from collections.abc import Mapping, Sequence
from typing import Any

from shapely import STRtree, clip_by_rect, make_valid
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiLineString,
    MultiPoint,
    MultiPolygon,
    Point,
    Polygon,
    shape,
)
from shapely.geometry.base import BaseGeometry

from maps.server.pmtiles import (
    Compression,
    TileType,
    build_pmtiles_v3,
    decode_varint,
    encode_varint,
)

MVT_VERSION = 2
DEFAULT_EXTENT = 4096
DEFAULT_BUFFER = 64
WEB_MERCATOR_MAX_LAT = 85.05112877980659

# MVT v2.1 GeomType enum values
GEOM_UNKNOWN = 0
GEOM_POINT = 1
GEOM_LINESTRING = 2
GEOM_POLYGON = 3

# MVT v2.1 Command IDs
CMD_MOVE_TO = 1
CMD_LINE_TO = 2
CMD_CLOSE_PATH = 7

# Protobuf wire types
WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_LEN = 2
WIRE_FIXED32 = 5

# Protobuf 64-bit integer limits for MVT v2.1 varint wire encoding
UINT64_MAX = (1 << 64) - 1
SINT64_MIN = -(1 << 63)
SINT64_MAX = (1 << 63) - 1


# ---------------------------------------------------------------------------
# Web Mercator Tile Math
# ---------------------------------------------------------------------------


def lonlat_to_tile_xy(lon: float, lat: float, z: int) -> tuple[float, float]:
    """Convert WGS84 ``(lon, lat)`` to fractional Web Mercator tile ``(x, y)`` at zoom ``z``."""
    n = float(1 << z)
    x = (lon + 180.0) / 360.0 * n
    clamped_lat = max(-WEB_MERCATOR_MAX_LAT, min(WEB_MERCATOR_MAX_LAT, lat))
    lat_rad = math.radians(clamped_lat)
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return (x, y)


def tile_bounds_wgs84(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Return ``(west, south, east, north)`` WGS84 bounds for Web Mercator tile ``(z, x, y)``."""
    n = float(1 << z)
    west = x / n * 360.0 - 180.0
    east = (x + 1) / n * 360.0 - 180.0
    north = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return (west, south, east, north)


def tiles_covering_bounds(
    bounds: tuple[float, float, float, float],
    z: int,
) -> list[tuple[int, int, int]]:
    """Return sorted ``(z, x, y)`` tiles covering WGS84 ``(west, south, east, north)``."""
    west, south, east, north = bounds
    limit = (1 << z) - 1
    x0_f, y0_f = lonlat_to_tile_xy(west, north, z)
    x1_f, y1_f = lonlat_to_tile_xy(east, south, z)
    x_min = max(0, min(limit, int(math.floor(x0_f))))
    x_max = max(0, min(limit, int(math.floor(x1_f))))
    y_min = max(0, min(limit, int(math.floor(y0_f))))
    y_max = max(0, min(limit, int(math.floor(y1_f))))
    return [(z, tx, ty) for tx in range(x_min, x_max + 1) for ty in range(y_min, y_max + 1)]


def lonlat_to_tile_px(
    lon: float,
    lat: float,
    z: int,
    tx: int,
    ty: int,
    extent: int = DEFAULT_EXTENT,
) -> tuple[int, int]:
    """Project WGS84 ``(lon, lat)`` to integer tile pixel coordinates (Y-down)."""
    fx, fy = lonlat_to_tile_xy(lon, lat, z)
    px = int(round((fx - tx) * extent))
    py = int(round((fy - ty) * extent))
    return (px, py)


# ---------------------------------------------------------------------------
# Protobuf Wire Helpers
# ---------------------------------------------------------------------------


def zigzag_encode(value: int) -> int:
    """ZigZag-encode a signed integer for Protobuf sint32/sint64."""
    return (value << 1) ^ (-1 if value < 0 else 0) if value < 0 else (value << 1)


def zigzag_decode(value: int) -> int:
    """Decode a ZigZag-encoded unsigned integer."""
    return (value >> 1) ^ -(value & 1)


def _encode_tag(field_number: int, wire_type: int) -> bytes:
    return encode_varint((field_number << 3) | wire_type)


def _encode_len_delimited(field_number: int, payload: bytes) -> bytes:
    return _encode_tag(field_number, WIRE_LEN) + encode_varint(len(payload)) + payload


def _encode_packed_uint32(field_number: int, values: Sequence[int]) -> bytes:
    if not values:
        return b""
    buf = bytearray()
    for val in values:
        buf.extend(encode_varint(val))
    return _encode_len_delimited(field_number, bytes(buf))


def _encode_mvt_value(value: Any) -> bytes:
    """Encode a Python scalar into an MVT v2.1 ``Tile.Value`` message."""
    if isinstance(value, bool):
        return _encode_tag(7, WIRE_VARINT) + encode_varint(1 if value else 0)
    if isinstance(value, int):
        if value >= 0:
            if value > UINT64_MAX:
                raise OverflowError(
                    f"MVT uint64 property value exceeds 64-bit range [0, {UINT64_MAX}]: {value}"
                )
            return _encode_tag(5, WIRE_VARINT) + encode_varint(value)
        if value < SINT64_MIN:
            raise OverflowError(
                f"MVT sint64 property value exceeds 64-bit range [{SINT64_MIN}, {SINT64_MAX}]: {value}"
            )
        return _encode_tag(6, WIRE_VARINT) + encode_varint(zigzag_encode(value))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float cannot be encoded in MVT value: {value!r}")
        return _encode_tag(3, WIRE_FIXED64) + struct.pack("<d", value)
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _encode_len_delimited(1, raw)
    raise TypeError(f"Unsupported MVT property value type: {type(value).__name__}")


def _cmd_int(cmd_id: int, count: int) -> int:
    return (cmd_id & 0x7) | (count << 3)


# ---------------------------------------------------------------------------
# MVT v2.1 Geometry Command Encoding
# ---------------------------------------------------------------------------


def _collapse_consecutive(pts: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for pt in pts:
        if not out or out[-1] != pt:
            out.append(pt)
    return out


def _signed_area2_tile_space(ring: Sequence[tuple[int, int]]) -> int:
    """Twice the signed shoelace area in Y-down tile pixel coordinates.

    In MVT v2.1 (X-right, Y-down), positive area corresponds to a visually
    clockwise exterior ring, and negative area corresponds to a visually
    counter-clockwise interior hole ring.
    """
    n = len(ring)
    if n < 3:
        return 0
    total = 0
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        total += x0 * y1 - x1 * y0
    return total


def _quantize_ring(
    coords: Sequence[tuple[float, ...]],
    z: int,
    tx: int,
    ty: int,
    extent: int,
    *,
    is_exterior: bool,
) -> list[tuple[int, int]] | None:
    raw_pts = [lonlat_to_tile_px(float(c[0]), float(c[1]), z, tx, ty, extent) for c in coords]
    pts = _collapse_consecutive(raw_pts)
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        return None
    area2 = _signed_area2_tile_space(pts)
    if area2 == 0:
        return None
    if is_exterior and area2 < 0:
        pts.reverse()
    elif not is_exterior and area2 > 0:
        pts.reverse()
    return pts


def _expected_dim_family(geom: BaseGeometry) -> int | None:
    """Return MVT GeomType family for typed geometries, or None for GeometryCollection."""
    if isinstance(geom, (Polygon, MultiPolygon)):
        return GEOM_POLYGON
    if isinstance(geom, (LineString, MultiLineString)):
        return GEOM_LINESTRING
    if isinstance(geom, (Point, MultiPoint)):
        return GEOM_POINT
    return None


def _repair_preserving_dim(geom: BaseGeometry) -> BaseGeometry:
    """Repair an invalid geometry via make_valid while preserving its original dimension family."""
    if geom.is_valid:
        return geom
    orig_dim = _expected_dim_family(geom)
    repaired = make_valid(geom)
    if orig_dim is None or repaired.is_empty:
        return repaired
    points, lines, polys = _extract_geoms_by_dim(repaired)
    if orig_dim == GEOM_POLYGON:
        if not polys:
            return GeometryCollection()
        return polys[0] if len(polys) == 1 else MultiPolygon(polys)
    if orig_dim == GEOM_LINESTRING:
        if not lines:
            return GeometryCollection()
        return lines[0] if len(lines) == 1 else MultiLineString(lines)
    if not points:
        return GeometryCollection()
    return points[0] if len(points) == 1 else MultiPoint(points)


def _extract_geoms_by_dim(geom: BaseGeometry) -> tuple[list[Point], list[LineString], list[Polygon]]:
    points: list[Point] = []
    lines: list[LineString] = []
    polys: list[Polygon] = []

    def _visit(g: BaseGeometry) -> None:
        if g.is_empty:
            return
        if isinstance(g, Point):
            points.append(g)
        elif isinstance(g, MultiPoint):
            points.extend(p for p in g.geoms if not p.is_empty)
        elif isinstance(g, LineString):
            lines.append(g)
        elif isinstance(g, MultiLineString):
            lines.extend(ls for ls in g.geoms if not ls.is_empty)
        elif isinstance(g, Polygon):
            polys.append(g)
        elif isinstance(g, MultiPolygon):
            polys.extend(p for p in g.geoms if not p.is_empty)
        elif isinstance(g, GeometryCollection):
            for sub in g.geoms:
                _visit(sub)

    _visit(geom)
    return (points, lines, polys)


def _encode_points_cmd(
    points: Sequence[Point],
    z: int,
    tx: int,
    ty: int,
    extent: int,
) -> list[int]:
    if not points:
        return []
    cmds: list[int] = [_cmd_int(CMD_MOVE_TO, len(points))]
    cx = 0
    cy = 0
    for pt in points:
        px, py = lonlat_to_tile_px(pt.x, pt.y, z, tx, ty, extent)
        cmds.append(zigzag_encode(px - cx))
        cmds.append(zigzag_encode(py - cy))
        cx, cy = px, py
    return cmds


def _encode_lines_cmd(
    lines: Sequence[LineString],
    z: int,
    tx: int,
    ty: int,
    extent: int,
) -> list[int]:
    cmds: list[int] = []
    cx = 0
    cy = 0
    for ls in lines:
        raw = [lonlat_to_tile_px(float(c[0]), float(c[1]), z, tx, ty, extent) for c in ls.coords]
        pts = _collapse_consecutive(raw)
        if len(pts) < 2:
            continue
        x0, y0 = pts[0]
        cmds.append(_cmd_int(CMD_MOVE_TO, 1))
        cmds.append(zigzag_encode(x0 - cx))
        cmds.append(zigzag_encode(y0 - cy))
        cx, cy = x0, y0
        cmds.append(_cmd_int(CMD_LINE_TO, len(pts) - 1))
        for px, py in pts[1:]:
            cmds.append(zigzag_encode(px - cx))
            cmds.append(zigzag_encode(py - cy))
            cx, cy = px, py
    return cmds


def _encode_polygons_cmd(
    polys: Sequence[Polygon],
    z: int,
    tx: int,
    ty: int,
    extent: int,
) -> list[int]:
    cmds: list[int] = []
    cx = 0
    cy = 0
    for poly in polys:
        ext_pts = _quantize_ring(list(poly.exterior.coords), z, tx, ty, extent, is_exterior=True)
        if ext_pts is None:
            continue
        rings_to_emit = [ext_pts]
        for interior in poly.interiors:
            hole_pts = _quantize_ring(list(interior.coords), z, tx, ty, extent, is_exterior=False)
            if hole_pts is not None:
                rings_to_emit.append(hole_pts)

        for ring in rings_to_emit:
            x0, y0 = ring[0]
            cmds.append(_cmd_int(CMD_MOVE_TO, 1))
            cmds.append(zigzag_encode(x0 - cx))
            cmds.append(zigzag_encode(y0 - cy))
            cx, cy = x0, y0
            cmds.append(_cmd_int(CMD_LINE_TO, len(ring) - 1))
            for px, py in ring[1:]:
                cmds.append(zigzag_encode(px - cx))
                cmds.append(zigzag_encode(py - cy))
                cx, cy = px, py
            cmds.append(_cmd_int(CMD_CLOSE_PATH, 1))
    return cmds


def encode_mvt_layer(
    name: str,
    features: Sequence[tuple[int | None, BaseGeometry, Mapping[str, Any]]],
    z: int,
    tx: int,
    ty: int,
    *,
    extent: int = DEFAULT_EXTENT,
    buffer: int = DEFAULT_BUFFER,
) -> bytes | None:
    """Encode a single clipped MVT v2.1 ``Tile.Layer`` message, or ``None`` if empty."""
    west, south, east, north = tile_bounds_wgs84(z, tx, ty)
    buf_lon = (east - west) * (buffer / float(extent))
    buf_lat = (north - south) * (buffer / float(extent))
    clip_w = west - buf_lon
    clip_s = south - buf_lat
    clip_e = east + buf_lon
    clip_n = north + buf_lat

    keys_list: list[str] = []
    key_index: dict[str, int] = {}
    values_raw: list[bytes] = []
    val_index: dict[tuple[type, Any], int] = {}
    encoded_features: list[bytes] = []

    for feat_id, geom, props in features:
        if geom.is_empty:
            continue
        orig_dim = _expected_dim_family(geom)
        g = _repair_preserving_dim(geom)
        if g.is_empty:
            continue
        if isinstance(g, (Point, MultiPoint)):
            pts_all = [g] if isinstance(g, Point) else list(g.geoms)
            pts_in = [p for p in pts_all if clip_w <= p.x <= clip_e and clip_s <= p.y <= clip_n]
            if not pts_in:
                continue
            clipped: BaseGeometry = pts_in[0] if len(pts_in) == 1 else MultiPoint(pts_in)
        else:
            clipped = clip_by_rect(g, clip_w, clip_s, clip_e, clip_n)
            if clipped.is_empty:
                continue

        points, lines, polys = _extract_geoms_by_dim(clipped)
        if orig_dim == GEOM_POLYGON:
            if not polys:
                continue
            geom_type = GEOM_POLYGON
            geom_cmds = _encode_polygons_cmd(polys, z, tx, ty, extent)
        elif orig_dim == GEOM_LINESTRING:
            if not lines:
                continue
            geom_type = GEOM_LINESTRING
            geom_cmds = _encode_lines_cmd(lines, z, tx, ty, extent)
        elif orig_dim == GEOM_POINT:
            if not points:
                continue
            geom_type = GEOM_POINT
            geom_cmds = _encode_points_cmd(points, z, tx, ty, extent)
        elif polys:
            geom_type = GEOM_POLYGON
            geom_cmds = _encode_polygons_cmd(polys, z, tx, ty, extent)
        elif lines:
            geom_type = GEOM_LINESTRING
            geom_cmds = _encode_lines_cmd(lines, z, tx, ty, extent)
        elif points:
            geom_type = GEOM_POINT
            geom_cmds = _encode_points_cmd(points, z, tx, ty, extent)
        else:
            continue

        if not geom_cmds:
            continue

        tags: list[int] = []
        for k in sorted(props.keys()):
            v = props[k]
            if v is None:
                continue
            if isinstance(v, float) and not math.isfinite(v):
                continue
            if not isinstance(v, (bool, int, float, str)):
                continue
            k_idx = key_index.get(k)
            if k_idx is None:
                k_idx = len(keys_list)
                keys_list.append(k)
                key_index[k] = k_idx
            v_key = (type(v), v)
            v_idx = val_index.get(v_key)
            if v_idx is None:
                v_idx = len(values_raw)
                values_raw.append(_encode_mvt_value(v))
                val_index[v_key] = v_idx
            tags.append(k_idx)
            tags.append(v_idx)

        feat_buf = bytearray()
        if feat_id is not None:
            if isinstance(feat_id, bool) or not isinstance(feat_id, int):
                raise TypeError(
                    f"MVT feature id must be an int or None, got {type(feat_id).__name__}"
                )
            if feat_id < 0 or feat_id > UINT64_MAX:
                raise OverflowError(
                    f"MVT uint64 feature id out of range [0, {UINT64_MAX}]: {feat_id}"
                )
            feat_buf.extend(_encode_tag(1, WIRE_VARINT))
            feat_buf.extend(encode_varint(feat_id))
        if tags:
            feat_buf.extend(_encode_packed_uint32(2, tags))
        feat_buf.extend(_encode_tag(3, WIRE_VARINT))
        feat_buf.extend(encode_varint(geom_type))
        feat_buf.extend(_encode_packed_uint32(4, geom_cmds))
        encoded_features.append(bytes(feat_buf))

    if not encoded_features:
        return None

    layer_buf = bytearray()
    layer_buf.extend(_encode_tag(15, WIRE_VARINT))
    layer_buf.extend(encode_varint(MVT_VERSION))
    layer_buf.extend(_encode_len_delimited(1, name.encode("utf-8")))
    for feat_bytes in encoded_features:
        layer_buf.extend(_encode_len_delimited(2, feat_bytes))
    for key_str in keys_list:
        layer_buf.extend(_encode_len_delimited(3, key_str.encode("utf-8")))
    for val_bytes in values_raw:
        layer_buf.extend(_encode_len_delimited(4, val_bytes))
    layer_buf.extend(_encode_tag(5, WIRE_VARINT))
    layer_buf.extend(encode_varint(extent))
    return bytes(layer_buf)


def encode_mvt_tile(
    layers: Mapping[str, Sequence[tuple[int | None, BaseGeometry, Mapping[str, Any]]]],
    z: int,
    tx: int,
    ty: int,
    *,
    extent: int = DEFAULT_EXTENT,
    buffer: int = DEFAULT_BUFFER,
) -> bytes:
    """Encode an MVT v2.1 ``Tile`` containing one or more clipped layers."""
    tile_buf = bytearray()
    for layer_name in sorted(layers.keys()):
        layer_bytes = encode_mvt_layer(
            layer_name,
            layers[layer_name],
            z,
            tx,
            ty,
            extent=extent,
            buffer=buffer,
        )
        if layer_bytes is not None:
            tile_buf.extend(_encode_len_delimited(3, layer_bytes))
    return bytes(tile_buf)


# ---------------------------------------------------------------------------
# MVT v2.1 Round-Trip Decoder (Verification & Testing)
# ---------------------------------------------------------------------------


def _read_packed_varints(buf: bytes) -> list[int]:
    out: list[int] = []
    pos = 0
    while pos < len(buf):
        val, pos = decode_varint(buf, pos)
        out.append(val)
    return out


def _decode_mvt_value(buf: bytes) -> Any:
    pos = 0
    result: Any = None
    while pos < len(buf):
        tag, pos = decode_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == 1 and wire_type == WIRE_LEN:
            length, pos = decode_varint(buf, pos)
            result = buf[pos : pos + length].decode("utf-8")
            pos += length
        elif field_num == 2 and wire_type == WIRE_FIXED32:
            result = struct.unpack("<f", buf[pos : pos + 4])[0]
            pos += 4
        elif field_num == 3 and wire_type == WIRE_FIXED64:
            result = struct.unpack("<d", buf[pos : pos + 8])[0]
            pos += 8
        elif field_num == 4 and wire_type == WIRE_VARINT:
            raw, pos = decode_varint(buf, pos)
            result = raw - (1 << 64) if raw >= (1 << 63) else raw
        elif field_num == 5 and wire_type == WIRE_VARINT:
            result, pos = decode_varint(buf, pos)
        elif field_num == 6 and wire_type == WIRE_VARINT:
            raw, pos = decode_varint(buf, pos)
            result = zigzag_decode(raw)
        elif field_num == 7 and wire_type == WIRE_VARINT:
            raw, pos = decode_varint(buf, pos)
            result = bool(raw)
        else:
            pos = _skip_wire_value(buf, pos, wire_type)
    return result


def _skip_wire_value(buf: bytes, pos: int, wire_type: int) -> int:
    if wire_type == WIRE_VARINT:
        _, pos = decode_varint(buf, pos)
        return pos
    if wire_type == WIRE_FIXED64:
        return pos + 8
    if wire_type == WIRE_LEN:
        length, pos = decode_varint(buf, pos)
        return pos + length
    if wire_type == WIRE_FIXED32:
        return pos + 4
    raise ValueError(f"Unsupported protobuf wire type: {wire_type}")


def _decode_geometry_commands(geom_type: int, cmds: Sequence[int]) -> list[list[tuple[int, int]]]:
    parts: list[list[tuple[int, int]]] = []
    current: list[tuple[int, int]] = []
    cx = 0
    cy = 0
    i = 0
    n = len(cmds)
    while i < n:
        cmd_int = cmds[i]
        i += 1
        cmd_id = cmd_int & 0x7
        count = cmd_int >> 3
        if cmd_id == CMD_MOVE_TO:
            for _ in range(count):
                dx = zigzag_decode(cmds[i])
                dy = zigzag_decode(cmds[i + 1])
                i += 2
                cx += dx
                cy += dy
                if geom_type == GEOM_POINT:
                    parts.append([(cx, cy)])
                else:
                    if current:
                        parts.append(current)
                    current = [(cx, cy)]
        elif cmd_id == CMD_LINE_TO:
            for _ in range(count):
                dx = zigzag_decode(cmds[i])
                dy = zigzag_decode(cmds[i + 1])
                i += 2
                cx += dx
                cy += dy
                current.append((cx, cy))
        elif cmd_id == CMD_CLOSE_PATH:
            if current:
                if current[0] != current[-1]:
                    current.append(current[0])
                parts.append(current)
                current = []
        else:
            raise ValueError(f"Unknown MVT command id: {cmd_id}")
    if current:
        parts.append(current)
    return parts


def _decode_mvt_feature(
    buf: bytes,
    keys: Sequence[str],
    values: Sequence[Any],
) -> dict[str, Any]:
    pos = 0
    feat_id: int | None = None
    tags: list[int] = []
    geom_type = GEOM_UNKNOWN
    geom_cmds: list[int] = []
    while pos < len(buf):
        tag, pos = decode_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == 1 and wire_type == WIRE_VARINT:
            feat_id, pos = decode_varint(buf, pos)
        elif field_num == 2 and wire_type == WIRE_LEN:
            length, pos = decode_varint(buf, pos)
            tags.extend(_read_packed_varints(buf[pos : pos + length]))
            pos += length
        elif field_num == 3 and wire_type == WIRE_VARINT:
            geom_type, pos = decode_varint(buf, pos)
        elif field_num == 4 and wire_type == WIRE_LEN:
            length, pos = decode_varint(buf, pos)
            geom_cmds.extend(_read_packed_varints(buf[pos : pos + length]))
            pos += length
        else:
            pos = _skip_wire_value(buf, pos, wire_type)

    props: dict[str, Any] = {}
    for idx in range(0, len(tags) - 1, 2):
        props[keys[tags[idx]]] = values[tags[idx + 1]]

    type_names = {
        GEOM_UNKNOWN: "UNKNOWN",
        GEOM_POINT: "Point",
        GEOM_LINESTRING: "LineString",
        GEOM_POLYGON: "Polygon",
    }
    return {
        "id": feat_id,
        "type": type_names.get(geom_type, "UNKNOWN"),
        "properties": props,
        "geometry": _decode_geometry_commands(geom_type, geom_cmds),
    }


def _decode_mvt_layer(buf: bytes) -> dict[str, Any]:
    pos = 0
    version = 1
    name = ""
    extent = DEFAULT_EXTENT
    raw_features: list[bytes] = []
    keys: list[str] = []
    values: list[Any] = []
    while pos < len(buf):
        tag, pos = decode_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == 15 and wire_type == WIRE_VARINT:
            version, pos = decode_varint(buf, pos)
        elif field_num == 1 and wire_type == WIRE_LEN:
            length, pos = decode_varint(buf, pos)
            name = buf[pos : pos + length].decode("utf-8")
            pos += length
        elif field_num == 2 and wire_type == WIRE_LEN:
            length, pos = decode_varint(buf, pos)
            raw_features.append(buf[pos : pos + length])
            pos += length
        elif field_num == 3 and wire_type == WIRE_LEN:
            length, pos = decode_varint(buf, pos)
            keys.append(buf[pos : pos + length].decode("utf-8"))
            pos += length
        elif field_num == 4 and wire_type == WIRE_LEN:
            length, pos = decode_varint(buf, pos)
            values.append(_decode_mvt_value(buf[pos : pos + length]))
            pos += length
        elif field_num == 5 and wire_type == WIRE_VARINT:
            extent, pos = decode_varint(buf, pos)
        else:
            pos = _skip_wire_value(buf, pos, wire_type)

    features = [_decode_mvt_feature(fb, keys, values) for fb in raw_features]
    return {
        "version": version,
        "name": name,
        "extent": extent,
        "features": features,
    }


def decode_mvt_tile(data: bytes) -> dict[str, dict[str, Any]]:
    """Decode raw or gzip-compressed MVT v2.1 tile bytes keyed by layer name."""
    raw = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
    pos = 0
    layers: dict[str, dict[str, Any]] = {}
    while pos < len(raw):
        tag, pos = decode_varint(raw, pos)
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == 3 and wire_type == WIRE_LEN:
            length, pos = decode_varint(raw, pos)
            layer = _decode_mvt_layer(raw[pos : pos + length])
            layers[layer["name"]] = layer
            pos += length
        else:
            pos = _skip_wire_value(raw, pos, wire_type)
    return layers


# ---------------------------------------------------------------------------
# Vector PMTiles v3 Archive Builder
# ---------------------------------------------------------------------------


def _infer_field_type(value: Any) -> str:
    if isinstance(value, bool):
        return "Boolean"
    if isinstance(value, (int, float)):
        return "Number"
    return "String"


def build_vector_pmtiles(
    layers: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    minzoom: int,
    maxzoom: int,
    bounds: tuple[float, float, float, float],
    center: tuple[float, float, int],
    extent: int = DEFAULT_EXTENT,
    buffer: int = DEFAULT_BUFFER,
    metadata_extra: Mapping[str, Any] | None = None,
) -> bytes:
    """Build a deterministic MVT v2.1 PMTiles v3 archive from GeoJSON-like layer dicts.

    Each feature mapping must provide ``"geometry"`` (GeoJSON dict or Shapely geometry)
    and ``"properties"`` (dict), and may provide an integer ``"mvt_id"`` or ``"id"``.
    """
    if minzoom < 0 or maxzoom < minzoom or maxzoom > 24:
        raise ValueError(f"Invalid zoom range [{minzoom}, {maxzoom}]")

    prepared: dict[str, tuple[list[tuple[int | None, BaseGeometry, dict[str, Any]]], STRtree]] = {}
    vector_layers_meta: list[dict[str, Any]] = []

    for layer_name in sorted(layers.keys()):
        raw_feats = layers[layer_name]
        items: list[tuple[int | None, BaseGeometry, dict[str, Any]]] = []
        geoms: list[BaseGeometry] = []
        fields_meta: dict[str, str] = {}

        for idx, feat in enumerate(raw_feats):
            g_raw = feat.get("geometry")
            if g_raw is None:
                continue
            geom = g_raw if isinstance(g_raw, BaseGeometry) else shape(g_raw)
            if geom.is_empty:
                continue
            geom = _repair_preserving_dim(geom)
            if geom.is_empty:
                continue
            props = dict(feat.get("properties") or {})
            for pk, pv in props.items():
                if pv is not None and pk not in fields_meta:
                    fields_meta[pk] = _infer_field_type(pv)
            raw_id = feat.get("mvt_id") if "mvt_id" in feat else feat.get("id")
            if isinstance(raw_id, int) and not isinstance(raw_id, bool):
                if raw_id > UINT64_MAX:
                    raise OverflowError(
                        f"MVT uint64 feature id out of range [0, {UINT64_MAX}]: {raw_id}"
                    )
                feat_id: int | None = raw_id if raw_id >= 0 else idx + 1
            else:
                feat_id = idx + 1
            items.append((feat_id, geom, props))
            geoms.append(geom)

        if items:
            prepared[layer_name] = (items, STRtree(geoms))
        vector_layers_meta.append(
            {
                "id": layer_name,
                "fields": dict(sorted(fields_meta.items())),
                "minzoom": minzoom,
                "maxzoom": maxzoom,
            }
        )

    tiles: dict[tuple[int, int, int], bytes] = {}
    for z in range(minzoom, maxzoom + 1):
        for _z, tx, ty in tiles_covering_bounds(bounds, z):
            west, south, east, north = tile_bounds_wgs84(z, tx, ty)
            buf_lon = (east - west) * (buffer / float(extent))
            buf_lat = (north - south) * (buffer / float(extent))
            tile_box = Polygon.from_bounds(
                west - buf_lon,
                south - buf_lat,
                east + buf_lon,
                north + buf_lat,
            )
            tile_layers: dict[str, list[tuple[int | None, BaseGeometry, dict[str, Any]]]] = {}
            for layer_name, (items, tree) in prepared.items():
                hit_indices = tree.query(tile_box, predicate="intersects")
                if len(hit_indices) > 0:
                    sorted_hits = sorted(int(i) for i in hit_indices)
                    tile_layers[layer_name] = [items[i] for i in sorted_hits]
            if not tile_layers:
                continue
            tile_bytes = encode_mvt_tile(
                tile_layers,
                z,
                tx,
                ty,
                extent=extent,
                buffer=buffer,
            )
            if tile_bytes:
                tiles[(z, tx, ty)] = tile_bytes

    metadata: dict[str, Any] = {
        "format": "pbf",
        "type": "overlay",
        "minzoom": str(minzoom),
        "maxzoom": str(maxzoom),
        "vector_layers": vector_layers_meta,
    }
    if metadata_extra:
        metadata.update(dict(metadata_extra))

    leaf_threshold = 2048 if len(tiles) > 2048 else None
    return build_pmtiles_v3(
        tiles,
        metadata=metadata,
        bounds=bounds,
        center=center,
        tile_type=TileType.MVT,
        internal_compression=Compression.GZIP,
        tile_compression=Compression.GZIP,
        force_leaf_threshold=leaf_threshold,
    )
