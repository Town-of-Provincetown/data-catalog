"""Pure-Python raster codecs for #199 Elevation, Topobathymetry, and Harbor Depth.

Implements zero-Pillow PNG encoding/decoding (zlib + struct + numpy), Mapzen/MapLibre
Terrarium RGB encoding/decoding, vectorized Horn shaded relief RGBA rendering, and
little-endian signed Int16 numeric grid encoding/decoding with strict nodata
preservation (``-32768`` maps to ``NaN`` BEFORE scaling — never ``-655.36`` or ``0.0``).
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import Any

import numpy as np

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
INT16_NODATA = -32768
INT16_DEFAULT_SCALE = 0.02
TERRARIUM_NODATA_M = -32768.0
FEET_TO_METERS = 0.3048


# ---------------------------------------------------------------------------
# Pure-Python PNG Encoder, Validator, and Decoder (Filter Type 0)
# ---------------------------------------------------------------------------


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _encode_png_array(arr: np.ndarray, *, color_type: int, channels: int) -> bytes:
    if arr.ndim != 3 or arr.shape[2] != channels:
        raise ValueError(f"Expected (H, W, {channels}) uint8 array, got shape {arr.shape}")
    height, width = int(arr.shape[0]), int(arr.shape[1])
    if width < 1 or height < 1:
        raise ValueError(f"PNG dimensions must be >= 1x1, got {width}x{height}")

    data_u8 = np.ascontiguousarray(arr, dtype=np.uint8)
    row_bytes = width * channels
    # Prepend filter-type-0 byte to every scanline in a single vectorized buffer
    raw_scanlines = np.zeros((height, row_bytes + 1), dtype=np.uint8)
    raw_scanlines[:, 1:] = data_u8.reshape(height, row_bytes)
    compressed = zlib.compress(raw_scanlines.tobytes(), level=6)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def encode_png_rgb(rgb: np.ndarray) -> bytes:
    """Encode an ``(H, W, 3)`` ``uint8`` RGB array as a valid 8-bit PNG."""
    return _encode_png_array(rgb, color_type=2, channels=3)


def encode_png_rgba(rgba: np.ndarray) -> bytes:
    """Encode an ``(H, W, 4)`` ``uint8`` RGBA array as a valid 8-bit PNG."""
    return _encode_png_array(rgba, color_type=6, channels=4)


def inspect_png(data: bytes) -> dict[str, int]:
    """Validate PNG signature, chunk CRCs, and return IHDR metadata."""
    if len(data) < 33 or not data.startswith(PNG_SIGNATURE):
        raise ValueError("Invalid PNG signature")
    pos = len(PNG_SIGNATURE)
    ihdr_info: dict[str, int] | None = None
    saw_idat = False
    saw_iend = False
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        crc_end = chunk_end + 4
        if crc_end > len(data):
            raise ValueError(f"Truncated PNG chunk {chunk_type!r}")
        payload = data[chunk_start:chunk_end]
        expected_crc = struct.unpack(">I", data[chunk_end:crc_end])[0]
        actual_crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise ValueError(f"PNG CRC mismatch in chunk {chunk_type!r}")
        if chunk_type == b"IHDR":
            if length != 13:
                raise ValueError(f"Invalid IHDR length: {length}")
            w, h, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", payload)
            ihdr_info = {
                "width": w,
                "height": h,
                "bit_depth": bit_depth,
                "color_type": color_type,
                "compression": comp,
                "filter": flt,
                "interlace": interlace,
            }
        elif chunk_type == b"IDAT":
            saw_idat = True
        elif chunk_type == b"IEND":
            saw_iend = True
            break
        pos = crc_end

    if ihdr_info is None or not saw_idat or not saw_iend:
        raise ValueError("PNG missing required IHDR, IDAT, or IEND chunk")
    return ihdr_info


def decode_png(data: bytes) -> np.ndarray:
    """Decode an 8-bit filter-0 RGB/RGBA PNG back into an ``(H, W, C)`` ``uint8`` array."""
    info = inspect_png(data)
    if info["bit_depth"] != 8 or info["interlace"] != 0:
        raise ValueError(f"Unsupported PNG format for decode_png: {info}")
    channels_by_type = {2: 3, 6: 4}
    channels = channels_by_type.get(info["color_type"])
    if channels is None:
        raise ValueError(f"Unsupported PNG color_type: {info['color_type']}")

    pos = len(PNG_SIGNATURE)
    idat_parts: list[bytes] = []
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        if chunk_type == b"IDAT":
            idat_parts.append(payload)
        elif chunk_type == b"IEND":
            break
        pos += 12 + length

    raw = zlib.decompress(b"".join(idat_parts))
    width, height = info["width"], info["height"]
    stride = width * channels + 1
    if len(raw) != height * stride:
        raise ValueError(f"Unexpected decompressed PNG size: {len(raw)} vs {height * stride}")
    scanlines = np.frombuffer(raw, dtype=np.uint8).reshape(height, stride)
    if np.any(scanlines[:, 0] != 0):
        raise ValueError("decode_png supports filter-type-0 scanlines only")
    return scanlines[:, 1:].reshape(height, width, channels).copy()


# ---------------------------------------------------------------------------
# Terrarium RGB Elevation Codec (NAVD88 meters)
# ---------------------------------------------------------------------------


def encode_terrarium_rgb(
    elev_m: np.ndarray,
    nodata_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Encode NAVD88 meters into Mapzen/MapLibre Terrarium ``(H, W, 3)`` ``uint8`` RGB.

    Formula: ``elev_m = (R * 256 + G + B / 256) - 32768.0``.
    Nodata cells (where ``nodata_mask`` is True or ``elev_m`` is non-finite) are
    explicitly encoded as ``(0, 0, 0)`` (``-32768.0 m``), never ``0.0 m``.
    """
    arr = np.asarray(elev_m, dtype=np.float64)
    mask = ~np.isfinite(arr)
    if nodata_mask is not None:
        mask = mask | np.asarray(nodata_mask, dtype=bool)

    safe_m = np.where(mask, 0.0, arr)
    shifted = np.clip(safe_m + 32768.0, 0.0, 65535.99609375)
    scaled = np.rint(shifted * 256.0).astype(np.int64)
    scaled = np.clip(scaled, 1, (256**3) - 1)  # Reserve (0, 0, 0) exclusively for nodata

    r = ((scaled >> 16) & 0xFF).astype(np.uint8)
    g = ((scaled >> 8) & 0xFF).astype(np.uint8)
    b = (scaled & 0xFF).astype(np.uint8)

    r = np.where(mask, np.uint8(0), r)
    g = np.where(mask, np.uint8(0), g)
    b = np.where(mask, np.uint8(0), b)
    return np.stack((r, g, b), axis=-1)


def decode_terrarium_rgb(
    rgb: np.ndarray,
    *,
    nodata_to_nan: bool = True,
) -> np.ndarray:
    """Decode Terrarium ``(H, W, 3)`` ``uint8`` RGB back into NAVD88 meters (``float64``)."""
    arr = np.asarray(rgb, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected (H, W, 3+) RGB array, got shape {arr.shape}")
    r = arr[..., 0].astype(np.float64)
    g = arr[..., 1].astype(np.float64)
    b = arr[..., 2].astype(np.float64)
    elev_m = (r * 256.0 + g + b / 256.0) - 32768.0
    if nodata_to_nan:
        is_nodata = (arr[..., 0] == 0) & (arr[..., 1] == 0) & (arr[..., 2] == 0)
        elev_m = np.where(is_nodata, np.nan, elev_m)
    return elev_m


# ---------------------------------------------------------------------------
# Vectorized Horn Hillshade & Hypsometric/Bathymetric Tint Renderer
# ---------------------------------------------------------------------------


def render_hillshade_rgba(
    elev_ft: np.ndarray,
    cell_size_ft: float,
    nodata_mask: np.ndarray | None = None,
    *,
    azimuth_deg: float = 315.0,
    altitude_deg: float = 45.0,
    z_factor: float = 2.0,
) -> np.ndarray:
    """Render a shaded-relief RGBA ``uint8`` image using vectorized Horn slope/aspect.

    Applies subtle bathymetric/hypsometric coastal tinting modulated by NW hillshade
    illumination, setting ``alpha = 0`` strictly on every nodata pixel.
    """
    arr = np.asarray(elev_ft, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D elevation array, got shape {arr.shape}")
    if cell_size_ft <= 0 or not math.isfinite(cell_size_ft):
        raise ValueError(f"cell_size_ft must be positive finite, got {cell_size_ft!r}")

    mask = ~np.isfinite(arr)
    if nodata_mask is not None:
        mask = mask | np.asarray(nodata_mask, dtype=bool)

    if np.all(mask):
        return np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)

    fill_val = float(np.nanmedian(arr[~mask]))
    filled = np.where(mask, fill_val, arr)

    # Row 0 is North (Y increases southward); column 0 is West (X increases eastward)
    dz_dy, dz_dx = np.gradient(filled, float(cell_size_ft))
    slope = np.arctan(float(z_factor) * np.hypot(dz_dx, dz_dy))
    aspect = np.arctan2(dz_dy, -dz_dx)

    azimuth_rad = math.radians(360.0 - float(azimuth_deg) + 90.0)
    zenith_rad = math.radians(90.0 - float(altitude_deg))
    shade = (
        math.cos(zenith_rad) * np.cos(slope)
        + math.sin(zenith_rad) * np.sin(slope) * np.cos(azimuth_rad - aspect)
    )
    shade = np.clip(shade, 0.0, 1.0)
    # Enhance visual relief contrast gently while keeping soft natural shading
    light = 0.42 + 0.58 * shade

    # Piecewise-linear coastal topobathymetric color stops (elev_ft NAVD88 -> R, G, B)
    stops_ft = np.array([-160.0, -60.0, -20.0, -2.0, 0.0, 6.0, 25.0, 65.0, 115.0], dtype=np.float64)
    stop_r = np.array([28.0, 48.0, 74.0, 126.0, 198.0, 224.0, 184.0, 152.0, 196.0], dtype=np.float64)
    stop_g = np.array([66.0, 102.0, 144.0, 188.0, 206.0, 214.0, 196.0, 174.0, 184.0], dtype=np.float64)
    stop_b = np.array([112.0, 152.0, 186.0, 204.0, 178.0, 172.0, 146.0, 128.0, 158.0], dtype=np.float64)

    base_r = np.interp(filled, stops_ft, stop_r)
    base_g = np.interp(filled, stops_ft, stop_g)
    base_b = np.interp(filled, stops_ft, stop_b)

    out_r = np.clip(np.rint(base_r * light), 0, 255).astype(np.uint8)
    out_g = np.clip(np.rint(base_g * light), 0, 255).astype(np.uint8)
    out_b = np.clip(np.rint(base_b * light), 0, 255).astype(np.uint8)
    out_a = np.where(mask, np.uint8(0), np.uint8(255))

    out_r = np.where(mask, np.uint8(0), out_r)
    out_g = np.where(mask, np.uint8(0), out_g)
    out_b = np.where(mask, np.uint8(0), out_b)
    return np.stack((out_r, out_g, out_b, out_a), axis=-1)


# ---------------------------------------------------------------------------
# Little-Endian Int16 Numeric Grid Codec (Canonical #199 Decoder Contract)
# ---------------------------------------------------------------------------


def encode_int16_grid(
    elev_ft: np.ndarray,
    *,
    scale: float = INT16_DEFAULT_SCALE,
    offset: float = 0.0,
    nodata: int = INT16_NODATA,
) -> bytes:
    """Encode a float elevation array (NAVD88 ft) to little-endian signed Int16 bytes.

    Non-finite cells are encoded as ``nodata`` (``-32768``). Valid finite values are
    clamped strictly to ``[-32767, 32767]`` so they never collide with ``-32768``.
    """
    if scale <= 0 or not math.isfinite(scale):
        raise ValueError(f"scale must be positive finite, got {scale!r}")
    arr = np.asarray(elev_ft, dtype=np.float64)
    mask = ~np.isfinite(arr)
    safe = np.where(mask, 0.0, arr)
    quant = np.rint((safe - float(offset)) / float(scale)).astype(np.int64)
    quant = np.clip(quant, -32767, 32767)
    out = np.where(mask, int(nodata), quant).astype("<i2")
    return out.tobytes()


def decode_int16_grid(
    raw_or_path: bytes | bytearray | memoryview | str | Path,
    *,
    width: int | None = None,
    height: int | None = None,
    scale: float = INT16_DEFAULT_SCALE,
    offset: float = 0.0,
    nodata: int = INT16_NODATA,
) -> np.ndarray:
    """Decode little-endian Int16 elevation bytes or file path into ``float64`` NAVD88 ft.

    Converts every ``raw == nodata`` (default ``-32768``) cell strictly to
    ``float("nan")`` BEFORE applying ``raw * scale + offset`` so ``-32768``
    NEVER becomes ``-655.36`` or ``0.0``.

    Returns a 1D ``np.ndarray`` when ``width``/``height`` are omitted, or a 2D
    ``(height, width)`` array when both dimensions are provided.
    """
    if isinstance(raw_or_path, (str, Path)):
        raw_bytes: bytes | bytearray | memoryview = Path(raw_or_path).read_bytes()
    elif isinstance(raw_or_path, (bytes, bytearray, memoryview)):
        raw_bytes = raw_or_path
    else:
        raise TypeError(
            f"Expected bytes-like object or file path, got {type(raw_or_path).__name__}"
        )

    if len(raw_bytes) % 2 != 0:
        raise ValueError(f"Int16 grid buffer length must be even, got {len(raw_bytes)} bytes")
    if scale <= 0 or not math.isfinite(scale):
        raise ValueError(f"scale must be positive finite, got {scale!r}")

    raw_i16 = np.frombuffer(raw_bytes, dtype="<i2")
    out = np.full(raw_i16.shape, np.nan, dtype=np.float64)
    valid = raw_i16 != int(nodata)
    out[valid] = raw_i16[valid].astype(np.float64) * float(scale) + float(offset)

    if width is not None or height is not None:
        if width is None or height is None:
            raise ValueError("width and height must be provided together")
        if width * height != out.size:
            raise ValueError(
                f"Grid shape ({height}, {width}) does not match {out.size} decoded Int16 cells"
            )
        return out.reshape(height, width)
    return out
