"""Pure-stdlib spec-exact PMTiles v3 codec, deterministic fixture builder, and HTTP Range reader."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import re
import ssl
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import Any
from urllib.parse import urlsplit

PMTILES_MAGIC = b"PMTiles"
PMTILES_SPEC_VERSION = 3
HEADER_FORMAT = "<7sB11Q6B4iB2i"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
assert HEADER_SIZE == 127, f"PMTiles v3 header must be exactly 127 bytes, got {HEADER_SIZE}"

ROOT_DIRECTORY_PROBE_BYTES = 16384
MAX_LEAF_DEPTH = 4

_CONTENT_RANGE_RE = re.compile(
    r"\Abytes ([0-9]{1,20})-([0-9]{1,20})/([0-9]{1,20})\Z", re.ASCII
)


class PMTilesError(ValueError):
    """Raised on malformed PMTiles v3 binary data or invalid HTTP Range responses."""


class Compression(IntEnum):
    """PMTiles v3 compression enumeration."""

    UNKNOWN = 0
    NONE = 1
    GZIP = 2
    BROTLI = 3
    ZSTD = 4


class TileType(IntEnum):
    """PMTiles v3 tile payload type enumeration."""

    UNKNOWN = 0
    MVT = 1
    PNG = 2
    JPEG = 3
    WEBP = 4
    AVIF = 5
    MLT = 6


@dataclass(frozen=True)
class PMTilesHeader:
    """Spec-exact 127-byte PMTiles v3 archive header."""

    root_dir_offset: int
    root_dir_length: int
    metadata_offset: int
    metadata_length: int
    leaf_dirs_offset: int
    leaf_dirs_length: int
    tile_data_offset: int
    tile_data_length: int
    addressed_tiles_count: int
    tile_entries_count: int
    tile_contents_count: int
    clustered: bool
    internal_compression: Compression
    tile_compression: Compression
    tile_type: TileType
    min_zoom: int
    max_zoom: int
    min_lon_e7: int
    min_lat_e7: int
    max_lon_e7: int
    max_lat_e7: int
    center_zoom: int
    center_lon_e7: int
    center_lat_e7: int
    spec_version: int = PMTILES_SPEC_VERSION

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (
            self.min_lon_e7 / 1e7,
            self.min_lat_e7 / 1e7,
            self.max_lon_e7 / 1e7,
            self.max_lat_e7 / 1e7,
        )

    @property
    def center(self) -> tuple[float, float, int]:
        return (self.center_lon_e7 / 1e7, self.center_lat_e7 / 1e7, self.center_zoom)

    def pack(self) -> bytes:
        if self.spec_version != PMTILES_SPEC_VERSION:
            raise PMTilesError(f"Unsupported PMTiles spec version: {self.spec_version}")
        if self.min_zoom > self.max_zoom:
            raise PMTilesError(
                f"min_zoom ({self.min_zoom}) must be <= max_zoom ({self.max_zoom})"
            )
        if self.root_dir_offset + self.root_dir_length > ROOT_DIRECTORY_PROBE_BYTES:
            raise PMTilesError(
                "PMTiles v3 requires header + root directory to fit within first 16,384 bytes"
            )
        packed = struct.pack(
            HEADER_FORMAT,
            PMTILES_MAGIC,
            self.spec_version,
            self.root_dir_offset,
            self.root_dir_length,
            self.metadata_offset,
            self.metadata_length,
            self.leaf_dirs_offset,
            self.leaf_dirs_length,
            self.tile_data_offset,
            self.tile_data_length,
            self.addressed_tiles_count,
            self.tile_entries_count,
            self.tile_contents_count,
            1 if self.clustered else 0,
            int(self.internal_compression),
            int(self.tile_compression),
            int(self.tile_type),
            self.min_zoom,
            self.max_zoom,
            self.min_lon_e7,
            self.min_lat_e7,
            self.max_lon_e7,
            self.max_lat_e7,
            self.center_zoom,
            self.center_lon_e7,
            self.center_lat_e7,
        )
        assert len(packed) == HEADER_SIZE
        return packed

    @classmethod
    def unpack(cls, data: bytes | memoryview) -> PMTilesHeader:
        if len(data) < HEADER_SIZE:
            raise PMTilesError(
                f"PMTiles header requires at least {HEADER_SIZE} bytes, got {len(data)}"
            )
        fields = struct.unpack(HEADER_FORMAT, data[:HEADER_SIZE])
        magic, spec_version = fields[0], fields[1]
        if magic != PMTILES_MAGIC:
            raise PMTilesError(f"Invalid PMTiles magic bytes: {magic!r}")
        if spec_version != PMTILES_SPEC_VERSION:
            raise PMTilesError(f"Unsupported PMTiles spec version: {spec_version}")
        try:
            internal_comp = Compression(fields[14])
            tile_comp = Compression(fields[15])
            tile_type = TileType(fields[16])
        except ValueError as exc:
            raise PMTilesError(f"Unknown PMTiles enum code in header: {exc}") from exc
        header = cls(
            root_dir_offset=fields[2],
            root_dir_length=fields[3],
            metadata_offset=fields[4],
            metadata_length=fields[5],
            leaf_dirs_offset=fields[6],
            leaf_dirs_length=fields[7],
            tile_data_offset=fields[8],
            tile_data_length=fields[9],
            addressed_tiles_count=fields[10],
            tile_entries_count=fields[11],
            tile_contents_count=fields[12],
            clustered=bool(fields[13]),
            internal_compression=internal_comp,
            tile_compression=tile_comp,
            tile_type=tile_type,
            min_zoom=fields[17],
            max_zoom=fields[18],
            min_lon_e7=fields[19],
            min_lat_e7=fields[20],
            max_lon_e7=fields[21],
            max_lat_e7=fields[22],
            center_zoom=fields[23],
            center_lon_e7=fields[24],
            center_lat_e7=fields[25],
            spec_version=spec_version,
        )
        if header.min_zoom > header.max_zoom:
            raise PMTilesError(
                f"Header min_zoom ({header.min_zoom}) > max_zoom ({header.max_zoom})"
            )
        return header


@dataclass(frozen=True)
class DirectoryEntry:
    """Single PMTiles v3 directory entry (tile run if run_length > 0, leaf pointer if 0)."""

    tile_id: int
    offset: int
    length: int
    run_length: int


@dataclass(frozen=True)
class PMTilesTransferReport:
    """Measured signed-out partial-read transfer telemetry for a PMTiles v3 tile lookup."""

    url: str
    archive_size_bytes: int
    http_requests: int
    status_codes: tuple[int, ...]
    ranges_requested: tuple[str, ...]
    wire_bytes_transferred: int
    savings_percent: float
    etag: str
    access_control_allow_origin: str | None
    target_tile: tuple[int, int, int]
    tile_size_bytes: int
    tile_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "archive_size_bytes": self.archive_size_bytes,
            "http_requests": self.http_requests,
            "status_codes": list(self.status_codes),
            "ranges_requested": list(self.ranges_requested),
            "wire_bytes_transferred": self.wire_bytes_transferred,
            "savings_percent": self.savings_percent,
            "etag": self.etag,
            "access_control_allow_origin": self.access_control_allow_origin,
            "target_tile": list(self.target_tile),
            "tile_size_bytes": self.tile_size_bytes,
            "tile_sha256": self.tile_sha256,
        }


# --- Hilbert curve (z, x, y) <-> tile_id ---


def _rotate(n: int, x: int, y: int, rx: int, ry: int) -> tuple[int, int]:
    if ry == 0:
        if rx != 0:
            x = n - 1 - x
            y = n - 1 - y
        x, y = y, x
    return x, y


def zxy_to_tileid(z: int, x: int, y: int) -> int:
    """Convert Web Mercator tile coordinates ``(z, x, y)`` to PMTiles v3 Hilbert ``tile_id``."""
    if z < 0 or z > 31:
        raise ValueError(f"Tile zoom out of range [0, 31]: {z}")
    limit = 1 << z
    if not (0 <= x < limit and 0 <= y < limit):
        raise ValueError(f"Tile coordinates ({x}, {y}) out of range for zoom {z}")
    acc = ((1 << (z * 2)) - 1) // 3
    for a in range(z - 1, -1, -1):
        s = 1 << a
        rx = s & x
        ry = s & y
        acc += ((3 * rx) ^ ry) << a
        x, y = _rotate(s, x, y, rx, ry)
    return acc


def tileid_to_zxy(tile_id: int) -> tuple[int, int, int]:
    """Convert PMTiles v3 Hilbert ``tile_id`` back to Web Mercator ``(z, x, y)``."""
    if tile_id < 0:
        raise ValueError(f"tile_id must be non-negative: {tile_id}")
    z = ((3 * tile_id + 1).bit_length() - 1) // 2
    if z >= 32:
        raise OverflowError(f"tile_id zoom {z} exceeds 64-bit PMTiles limit")
    acc = ((1 << (z * 2)) - 1) // 3
    pos = tile_id - acc
    x = 0
    y = 0
    s = 1
    n = 1 << z
    while s < n:
        rx = (pos // 2) & s
        ry = (pos ^ rx) & s
        x, y = _rotate(s, x, y, rx, ry)
        x += rx
        y += ry
        pos >>= 1
        s <<= 1
    return z, x, y


# --- LEB128 Varints & Compression ---


def encode_varint(value: int) -> bytes:
    """Encode a non-negative integer as unsigned Protobuf LEB128 varint."""
    if value < 0:
        raise ValueError(f"Varint value must be non-negative: {value}")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_varint(data: bytes | memoryview, pos: int) -> tuple[int, int]:
    """Decode unsigned LEB128 varint starting at ``pos``, returning ``(value, next_pos)``."""
    result = 0
    shift = 0
    length = len(data)
    while pos < length:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 63:
            raise PMTilesError("LEB128 varint exceeds 64-bit limit")
    raise PMTilesError("Truncated LEB128 varint in PMTiles directory")


def _compress_bytes(data: bytes, compression: Compression) -> bytes:
    if compression is Compression.NONE:
        return data
    if compression is Compression.GZIP:
        return gzip.compress(data, mtime=0)
    raise PMTilesError(f"Unsupported PMTiles write compression: {compression.name}")


def _decompress_bytes(data: bytes, compression: Compression) -> bytes:
    if compression is Compression.NONE:
        return data
    if compression is Compression.GZIP:
        try:
            return gzip.decompress(data)
        except OSError as exc:
            raise PMTilesError(f"Invalid gzip stream in PMTiles archive: {exc}") from exc
    raise PMTilesError(f"Unsupported PMTiles read compression: {compression.name}")


# --- Columnar Directory Codec ---


def encode_directory(
    entries: Sequence[DirectoryEntry],
    *,
    compression: Compression = Compression.NONE,
) -> bytes:
    """Serialize PMTiles v3 directory entries using 5-part columnar LEB128 encoding."""
    if not entries:
        raise PMTilesError("PMTiles directory must contain at least one entry")

    buf = bytearray()
    buf.extend(encode_varint(len(entries)))

    # 1. Delta-encoded TileIDs (entries must be strictly sorted ascending by tile_id).
    last_id = 0
    for idx, entry in enumerate(entries):
        if idx > 0 and entry.tile_id <= entries[idx - 1].tile_id:
            raise PMTilesError(
                f"Directory entries must be strictly ascending by tile_id: "
                f"{entries[idx - 1].tile_id} >= {entry.tile_id}"
            )
        if entry.offset < 0 or entry.length <= 0 or entry.run_length < 0:
            raise PMTilesError(f"Invalid directory entry: {entry!r}")
        buf.extend(encode_varint(entry.tile_id - last_id))
        last_id = entry.tile_id

    # 2. Run lengths.
    for entry in entries:
        buf.extend(encode_varint(entry.run_length))

    # 3. Lengths.
    for entry in entries:
        buf.extend(encode_varint(entry.length))

    # 4. Offsets (0 signals contiguous blob immediately following previous entry).
    for idx, entry in enumerate(entries):
        if idx > 0 and entry.offset == entries[idx - 1].offset + entries[idx - 1].length:
            buf.extend(encode_varint(0))
        else:
            buf.extend(encode_varint(entry.offset + 1))

    return _compress_bytes(bytes(buf), compression)


def decode_directory(
    data: bytes,
    *,
    compression: Compression = Compression.NONE,
) -> list[DirectoryEntry]:
    """Deserialize PMTiles v3 5-part columnar LEB128 directory."""
    raw = _decompress_bytes(data, compression)
    if not raw:
        raise PMTilesError("Empty PMTiles directory buffer")

    pos = 0
    num_entries, pos = decode_varint(raw, pos)
    if num_entries == 0:
        raise PMTilesError("PMTiles directory has 0 entries")

    tile_ids: list[int] = []
    last_id = 0
    for _ in range(num_entries):
        delta, pos = decode_varint(raw, pos)
        last_id += delta
        tile_ids.append(last_id)

    run_lengths: list[int] = []
    for _ in range(num_entries):
        rl, pos = decode_varint(raw, pos)
        run_lengths.append(rl)

    lengths: list[int] = []
    for _ in range(num_entries):
        length, pos = decode_varint(raw, pos)
        lengths.append(length)

    offsets: list[int] = []
    for idx in range(num_entries):
        raw_offset, pos = decode_varint(raw, pos)
        if idx > 0 and raw_offset == 0:
            offsets.append(offsets[idx - 1] + lengths[idx - 1])
        else:
            if raw_offset == 0:
                raise PMTilesError("First PMTiles directory entry cannot have raw offset 0")
            offsets.append(raw_offset - 1)

    if pos != len(raw):
        raise PMTilesError(
            f"Trailing unparsed bytes in PMTiles directory ({len(raw) - pos} remaining)"
        )

    return [
        DirectoryEntry(
            tile_id=tile_ids[i],
            offset=offsets[i],
            length=lengths[i],
            run_length=run_lengths[i],
        )
        for i in range(num_entries)
    ]


def find_tile_entry(
    entries: Sequence[DirectoryEntry],
    tile_id: int,
) -> DirectoryEntry | None:
    """Binary search a PMTiles v3 directory for ``tile_id`` (supporting RLE runs and leaf pointers)."""
    lo = 0
    hi = len(entries) - 1
    while lo <= hi:
        mid = (lo + hi) >> 1
        cmp = tile_id - entries[mid].tile_id
        if cmp > 0:
            lo = mid + 1
        elif cmp < 0:
            hi = mid - 1
        else:
            return entries[mid]

    if hi >= 0:
        prev = entries[hi]
        if prev.run_length == 0:
            return prev
        if tile_id - prev.tile_id < prev.run_length:
            return prev
    return None


# --- Deterministic PMTiles v3 Builder ---


def build_pmtiles_v3(
    tiles: Mapping[tuple[int, int, int], bytes],
    *,
    metadata: Mapping[str, Any],
    bounds: tuple[float, float, float, float] = (-70.25, 42.00, -70.10, 42.10),
    center: tuple[float, float, int] = (-70.184, 42.050, 12),
    tile_type: TileType = TileType.MVT,
    internal_compression: Compression = Compression.GZIP,
    tile_compression: Compression = Compression.GZIP,
    force_leaf_threshold: int | None = None,
) -> bytes:
    """Build a deterministic, spec-compliant PMTiles v3 archive in memory."""
    if not tiles:
        raise PMTilesError("Cannot build PMTiles v3 archive with zero tiles")
    if tile_type is TileType.MVT and "vector_layers" not in metadata:
        raise PMTilesError("MVT PMTiles v3 metadata must include 'vector_layers'")
    if force_leaf_threshold is not None and force_leaf_threshold < 1:
        raise PMTilesError("force_leaf_threshold must be >= 1")

    indexed: list[tuple[int, int, bytes]] = []
    min_zoom = 31
    max_zoom = 0
    for (z, x, y), payload in tiles.items():
        tile_id = zxy_to_tileid(z, x, y)
        min_zoom = min(min_zoom, z)
        max_zoom = max(max_zoom, z)
        indexed.append((tile_id, z, bytes(payload)))
    indexed.sort(key=lambda item: item[0])

    # Build clustered tile data section with deduplication and consecutive RLE runs.
    tile_data_parts: list[bytes] = []
    blob_locations: dict[bytes, tuple[int, int]] = {}
    current_offset = 0
    tile_entries: list[DirectoryEntry] = []

    for tile_id, _z, raw_payload in indexed:
        compressed_payload = _compress_bytes(raw_payload, tile_compression)
        loc = blob_locations.get(compressed_payload)
        if loc is None:
            offset = current_offset
            length = len(compressed_payload)
            blob_locations[compressed_payload] = (offset, length)
            tile_data_parts.append(compressed_payload)
            current_offset += length
        else:
            offset, length = loc

        if tile_entries:
            prev = tile_entries[-1]
            if (
                prev.offset == offset
                and prev.length == length
                and prev.tile_id + prev.run_length == tile_id
            ):
                tile_entries[-1] = DirectoryEntry(
                    tile_id=prev.tile_id,
                    offset=prev.offset,
                    length=prev.length,
                    run_length=prev.run_length + 1,
                )
                continue

        tile_entries.append(
            DirectoryEntry(
                tile_id=tile_id,
                offset=offset,
                length=length,
                run_length=1,
            )
        )

    tile_data_blob = b"".join(tile_data_parts)

    # Build root directory and optional leaf directories.
    if force_leaf_threshold is not None and len(tile_entries) > force_leaf_threshold:
        leaf_parts: list[bytes] = []
        root_entries: list[DirectoryEntry] = []
        leaf_offset = 0
        for start_idx in range(0, len(tile_entries), force_leaf_threshold):
            chunk = tile_entries[start_idx : start_idx + force_leaf_threshold]
            encoded_leaf = encode_directory(chunk, compression=internal_compression)
            root_entries.append(
                DirectoryEntry(
                    tile_id=chunk[0].tile_id,
                    offset=leaf_offset,
                    length=len(encoded_leaf),
                    run_length=0,
                )
            )
            leaf_parts.append(encoded_leaf)
            leaf_offset += len(encoded_leaf)
        leaf_dirs_blob = b"".join(leaf_parts)
        root_dir_bytes = encode_directory(root_entries, compression=internal_compression)
    else:
        leaf_dirs_blob = b""
        root_dir_bytes = encode_directory(tile_entries, compression=internal_compression)

    metadata_raw = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    metadata_bytes = _compress_bytes(metadata_raw, internal_compression)

    root_dir_offset = HEADER_SIZE
    root_dir_length = len(root_dir_bytes)
    if root_dir_offset + root_dir_length > ROOT_DIRECTORY_PROBE_BYTES:
        raise PMTilesError(
            f"Root directory ({root_dir_length} bytes) exceeds 16,384-byte PMTiles v3 header+root limit"
        )

    metadata_offset = root_dir_offset + root_dir_length
    metadata_length = len(metadata_bytes)

    if leaf_dirs_blob:
        leaf_dirs_offset = metadata_offset + metadata_length
        leaf_dirs_length = len(leaf_dirs_blob)
        tile_data_offset = leaf_dirs_offset + leaf_dirs_length
    else:
        leaf_dirs_offset = 0
        leaf_dirs_length = 0
        tile_data_offset = metadata_offset + metadata_length

    min_lon, min_lat, max_lon, max_lat = bounds
    center_lon, center_lat, center_zoom = center

    header = PMTilesHeader(
        root_dir_offset=root_dir_offset,
        root_dir_length=root_dir_length,
        metadata_offset=metadata_offset,
        metadata_length=metadata_length,
        leaf_dirs_offset=leaf_dirs_offset,
        leaf_dirs_length=leaf_dirs_length,
        tile_data_offset=tile_data_offset,
        tile_data_length=len(tile_data_blob),
        addressed_tiles_count=len(indexed),
        tile_entries_count=len(tile_entries),
        tile_contents_count=len(blob_locations),
        clustered=True,
        internal_compression=internal_compression,
        tile_compression=tile_compression,
        tile_type=tile_type,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        min_lon_e7=round(min_lon * 1e7),
        min_lat_e7=round(min_lat * 1e7),
        max_lon_e7=round(max_lon * 1e7),
        max_lat_e7=round(max_lat * 1e7),
        center_zoom=center_zoom,
        center_lon_e7=round(center_lon * 1e7),
        center_lat_e7=round(center_lat * 1e7),
    )

    return header.pack() + root_dir_bytes + metadata_bytes + leaf_dirs_blob + tile_data_blob


def _deterministic_tile_payload(z: int, x: int, y: int, size_bytes: int) -> bytes:
    """Generate a deterministic, unique, incompressible payload of exact ``size_bytes``."""
    tag = f"PTWN-V5-TILE:{z}/{x}/{y}:".encode("ascii")
    if size_bytes <= len(tag):
        return tag[:size_bytes]
    rem = size_bytes - len(tag)
    digest_bytes = hashlib.shake_256(
        f"provincetown-pmtiles-fixture-v3:{z}/{x}/{y}:{size_bytes}".encode("ascii")
    ).digest(rem)
    return tag + digest_bytes


def build_provincetown_fixture_pmtiles(
    *,
    extra_tiles: int = 40,
    tile_payload_bytes: int = 16384,
) -> tuple[bytes, dict[tuple[int, int, int], bytes]]:
    """Build a deterministic ~720 KiB Provincetown Harbor PMTiles v3 fixture archive.

    Includes Provincetown Harbor tiles ``(0,0,0)``, ``(6,19,23)``, ``(10,312,379)``,
    and ``(12,1249,1519)`` (Hilbert ID ``7798353``) plus ``extra_tiles`` neighboring
    z12 tiles so total archive size is >> a single partial-read tile fetch.
    """
    if extra_tiles < 0:
        raise ValueError("extra_tiles must be >= 0")
    if tile_payload_bytes < 32:
        raise ValueError("tile_payload_bytes must be >= 32")

    coords: list[tuple[int, int, int]] = [
        (0, 0, 0),
        (6, 19, 23),
        (10, 312, 379),
        (12, 1249, 1519),
    ]
    # Add deterministic neighboring z12 tiles surrounding Provincetown Harbor.
    added = 0
    radius = 1
    while added < extra_tiles:
        for dx in range(-radius, radius + 1):
            for dy in range(-radius, radius + 1):
                if added >= extra_tiles:
                    break
                if max(abs(dx), abs(dy)) != radius:
                    continue
                cand = (12, 1249 + dx, 1519 + dy)
                if cand not in coords:
                    coords.append(cand)
                    added += 1
        radius += 1

    tiles: dict[tuple[int, int, int], bytes] = {
        coord: _deterministic_tile_payload(*coord, tile_payload_bytes)
        for coord in coords
    }
    metadata = {
        "name": "Provincetown Harbor Delivery Fixture",
        "description": "Deterministic synthetic PMTiles v3 fixture for HTTP Range verification (#190).",
        "attribution": "Town of Provincetown Data Catalog (Synthetic Test Fixture)",
        "type": "baselayer",
        "version": "1.0.0",
        "vector_layers": [
            {
                "id": "provincetown_fixture",
                "fields": {"name": "String"},
                "minzoom": 0,
                "maxzoom": 12,
            }
        ],
    }
    archive = build_pmtiles_v3(
        tiles,
        metadata=metadata,
        bounds=(-70.25, 42.00, -70.10, 42.10),
        center=(-70.184, 42.050, 12),
        tile_type=TileType.MVT,
        internal_compression=Compression.GZIP,
        tile_compression=Compression.GZIP,
    )
    return archive, tiles


# --- Signed-Out HTTP/HTTPS Range Reader ---


def _validate_strong_etag_header(raw_etag: str | None) -> str:
    if not raw_etag:
        raise PMTilesError("Server response omitted required ETag header")
    trimmed = raw_etag.strip()
    if trimmed.startswith(("W/", "w/")):
        raise PMTilesError(
            f"Server returned weak ETag {trimmed!r}; pmtiles.js requires a strong quoted ETag"
        )
    if len(trimmed) < 3 or not (trimmed.startswith('"') and trimmed.endswith('"')):
        raise PMTilesError(f"Server returned malformed strong ETag: {trimmed!r}")
    return trimmed


class PMTilesHttpReader:
    """Signed-out HTTP/HTTPS PMTiles v3 partial-read client mirroring ``pmtiles.js``.

    Never sends Authorization or Cookie headers. Validates strong quoted ETags,
    initial 16,384-byte probe clamping, leaf directory traversal, and exact wire bytes.
    """

    def __init__(
        self,
        url: str,
        *,
        origin: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"Invalid PMTiles URL: {url!r}")
        self._url = url
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._target = parsed.path or "/"
        if parsed.query:
            self._target = f"{self._target}?{parsed.query}"
        self._origin = origin
        self._timeout = float(timeout)
        self._ssl_context = (
            ssl.create_default_context() if self._scheme == "https" else None
        )

        self._header: PMTilesHeader | None = None
        self._root_entries: list[DirectoryEntry] | None = None
        self._initial_probe: bytes | None = None

        self._archive_size_bytes: int = 0
        self._http_requests: int = 0
        self._status_codes: list[int] = []
        self._ranges_requested: list[str] = []
        self._wire_bytes_transferred: int = 0
        self._etag: str = ""
        self._acao: str | None = None

    @property
    def url(self) -> str:
        return self._url

    @property
    def etag(self) -> str:
        return self._etag

    @property
    def archive_size_bytes(self) -> int:
        return self._archive_size_bytes

    @property
    def wire_bytes_transferred(self) -> int:
        return self._wire_bytes_transferred

    @property
    def http_requests(self) -> int:
        return self._http_requests

    def _open_connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=self._timeout,
                context=self._ssl_context,
            )
        return http.client.HTTPConnection(
            self._host,
            self._port,
            timeout=self._timeout,
        )

    def _fetch_range(
        self,
        start: int,
        end: int,
        *,
        allow_clamp: bool = False,
    ) -> tuple[bytes, dict[str, str]]:
        if start < 0 or end < start:
            raise ValueError(f"Invalid byte range ({start}, {end})")
        range_spec = f"bytes={start}-{end}"
        req_headers: dict[str, str] = {
            "Range": range_spec,
            "Connection": "close",
        }
        if self._origin:
            req_headers["Origin"] = self._origin

        conn = self._open_connection()
        try:
            conn.request("GET", self._target, headers=req_headers)
            resp = conn.getresponse()
            try:
                body = resp.read()
                headers = {k.lower(): v for k, v in resp.getheaders()}
                status = resp.status
            finally:
                resp.close()
        finally:
            conn.close()

        self._http_requests += 1
        self._status_codes.append(status)
        self._ranges_requested.append(range_spec)
        self._wire_bytes_transferred += len(body)

        if status != 206:
            raise PMTilesError(
                f"Expected HTTP 206 Partial Content for {range_spec}, got HTTP {status}"
            )

        content_range = headers.get("content-range", "")
        cr_match = _CONTENT_RANGE_RE.fullmatch(content_range.strip())
        if not cr_match:
            raise PMTilesError(f"Missing or malformed Content-Range header: {content_range!r}")
        cr_start, cr_end, cr_total = (int(g) for g in cr_match.groups())
        if cr_total <= 0 or start >= cr_total:
            raise PMTilesError(
                f"Content-Range {content_range!r} invalid for requested range {range_spec!r}"
            )
        if allow_clamp:
            expected_end = min(end, cr_total - 1)
        else:
            if end >= cr_total:
                raise PMTilesError(
                    f"Requested range {range_spec!r} extends past archive size {cr_total} "
                    f"(Content-Range {content_range!r})"
                )
            expected_end = end
        expected_len = expected_end - start + 1
        if cr_start != start or cr_end != expected_end or len(body) != expected_len:
            raise PMTilesError(
                f"Content-Range {content_range!r} inconsistent with request {range_spec!r} "
                f"(expected bytes {start}-{expected_end}/{cr_total}, got {len(body)} bytes)"
            )
        if self._archive_size_bytes and cr_total != self._archive_size_bytes:
            raise PMTilesError(
                f"Archive total size changed mid-read: {self._archive_size_bytes} -> {cr_total}"
            )

        strong_etag = _validate_strong_etag_header(headers.get("etag"))
        if self._etag and strong_etag != self._etag:
            raise PMTilesError(
                f"Archive ETag changed mid-read: {self._etag!r} -> {strong_etag!r}"
            )
        self._etag = strong_etag
        self._archive_size_bytes = cr_total
        if "access-control-allow-origin" in headers:
            self._acao = headers["access-control-allow-origin"]

        return body, headers

    def load_header_and_root(self) -> tuple[PMTilesHeader, list[DirectoryEntry]]:
        """Fetch ``Range: bytes=0-16383`` once and unpack the 127-byte header and root directory."""
        if self._header is not None and self._root_entries is not None:
            return self._header, self._root_entries

        probe, _headers = self._fetch_range(
            0, ROOT_DIRECTORY_PROBE_BYTES - 1, allow_clamp=True
        )
        header = PMTilesHeader.unpack(probe)
        root_end = header.root_dir_offset + header.root_dir_length
        if root_end > len(probe):
            raise PMTilesError(
                f"Root directory slice [{header.root_dir_offset}:{root_end}] "
                f"exceeds initial probe length {len(probe)}"
            )
        root_bytes = probe[header.root_dir_offset : root_end]
        root_entries = decode_directory(
            root_bytes, compression=header.internal_compression
        )
        self._header = header
        self._root_entries = root_entries
        self._initial_probe = probe
        return header, root_entries

    def read_metadata(self) -> dict[str, Any]:
        """Read and parse the PMTiles v3 JSON metadata section (using probe buffer if already fetched)."""
        header, _root = self.load_header_and_root()
        if header.metadata_length == 0:
            return {}
        meta_start = header.metadata_offset
        meta_end = meta_start + header.metadata_length
        if self._initial_probe is not None and meta_end <= len(self._initial_probe):
            raw_meta = self._initial_probe[meta_start:meta_end]
        else:
            raw_meta, _ = self._fetch_range(meta_start, meta_end - 1)
        decompressed = _decompress_bytes(raw_meta, header.internal_compression)
        parsed = json.loads(decompressed.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise PMTilesError("PMTiles metadata JSON must be an object")
        return parsed

    def read_tile(self, z: int, x: int, y: int) -> tuple[bytes | None, PMTilesTransferReport]:
        """Resolve and fetch a single ``(z, x, y)`` tile via minimal HTTP Range requests."""
        header, entries = self.load_header_and_root()
        tile_id = zxy_to_tileid(z, x, y)

        tile_entry: DirectoryEntry | None = None
        current_entries: Sequence[DirectoryEntry] = entries
        for _depth in range(MAX_LEAF_DEPTH + 1):
            found = find_tile_entry(current_entries, tile_id)
            if found is None:
                tile_entry = None
                break
            if found.run_length > 0:
                tile_entry = found
                break
            # Follow leaf directory pointer (run_length == 0).
            leaf_start = header.leaf_dirs_offset + found.offset
            leaf_end = leaf_start + found.length
            if self._initial_probe is not None and leaf_end <= len(self._initial_probe):
                leaf_bytes = self._initial_probe[leaf_start:leaf_end]
            else:
                leaf_bytes, _ = self._fetch_range(leaf_start, leaf_end - 1)
            current_entries = decode_directory(
                leaf_bytes, compression=header.internal_compression
            )
        else:
            raise PMTilesError("Exceeded PMTiles v3 maximum leaf directory depth (4)")

        if tile_entry is None:
            savings = (
                round((1.0 - self._wire_bytes_transferred / self._archive_size_bytes) * 100.0, 2)
                if self._archive_size_bytes > 0
                else 0.0
            )
            return None, PMTilesTransferReport(
                url=self._url,
                archive_size_bytes=self._archive_size_bytes,
                http_requests=self._http_requests,
                status_codes=tuple(self._status_codes),
                ranges_requested=tuple(self._ranges_requested),
                wire_bytes_transferred=self._wire_bytes_transferred,
                savings_percent=savings,
                etag=self._etag,
                access_control_allow_origin=self._acao,
                target_tile=(z, x, y),
                tile_size_bytes=0,
                tile_sha256="",
            )

        tile_start = header.tile_data_offset + tile_entry.offset
        tile_end = tile_start + tile_entry.length - 1
        raw_tile, _ = self._fetch_range(tile_start, tile_end)
        tile_bytes = _decompress_bytes(raw_tile, header.tile_compression)
        savings = (
            round((1.0 - self._wire_bytes_transferred / self._archive_size_bytes) * 100.0, 2)
            if self._archive_size_bytes > 0
            else 0.0
        )
        report = PMTilesTransferReport(
            url=self._url,
            archive_size_bytes=self._archive_size_bytes,
            http_requests=self._http_requests,
            status_codes=tuple(self._status_codes),
            ranges_requested=tuple(self._ranges_requested),
            wire_bytes_transferred=self._wire_bytes_transferred,
            savings_percent=savings,
            etag=self._etag,
            access_control_allow_origin=self._acao,
            target_tile=(z, x, y),
            tile_size_bytes=len(tile_bytes),
            tile_sha256=hashlib.sha256(tile_bytes).hexdigest(),
        )
        return tile_bytes, report
