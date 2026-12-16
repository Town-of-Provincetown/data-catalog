"""Independent coalesced HTTP Range extractor for New England Protomaps PMTiles (#194).

Extracts bbox ``[-74.0, 40.5, -66.5, 47.6]`` across ``z0-z14`` directly from pinned
``https://build.protomaps.com/20261216.pmtiles`` (resolved from
``https://build-metadata.protomaps.dev/builds.json``) with zero external CLI binaries
and zero third-party HTTP dependencies. Supports both lossless 5-layer basemap filtering
(``--layers basemap``: ``earth``, ``water``, ``places``, ``roads``, ``boundaries``) and
verbatim 9-layer copy (``--layers all``).
"""

from __future__ import annotations

import bisect
import concurrent.futures
import gzip
import http.client
import json
import os
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from maps.builders.global_basemap._tiles import (
    bbox_to_tile_ranges,
    filter_mvt_layers,
    lonlat_to_zxy,
    read_pmtiles_tile,
    verify_pmtiles,
    write_pmtiles_v3_file,
)
from maps.server.pmtiles import (
    HEADER_SIZE,
    MAX_LEAF_DEPTH,
    ROOT_DIRECTORY_PROBE_BYTES,
    Compression,
    DirectoryEntry,
    PMTilesError,
    PMTilesHeader,
    TileType,
    decode_directory,
    tileid_to_zxy,
    zxy_to_tileid,
)

BUILDER_DIR = Path(__file__).resolve().parent
SOURCES_PATH = BUILDER_DIR / "sources.json"
MANIFEST_PATH = BUILDER_DIR / "manifest.json"

ASSET_ID = "basemap.protomaps-new-england"
DEFAULT_EDITION = "2026-12-16.1"
DEFAULT_FILENAME = "protomaps-new-england.pmtiles"
DEFAULT_PUBLIC_BASE_URL = "https://maps-delivery-production.up.railway.app"
PROTOMAPS_METADATA_URL = "https://build-metadata.protomaps.dev/builds.json"
PROTOMAPS_PINNED_ARCHIVE_URL = "https://build.protomaps.com/20261216.pmtiles"

NE_BOUNDS: tuple[float, float, float, float] = (-74.0, 40.5, -66.5, 47.6)
NE_CENTER: tuple[float, float, int] = (-70.1846, 42.0528, 10)
NE_MINZOOM = 0
NE_MAXZOOM = 14

BASEMAP_LAYERS: tuple[str, ...] = ("earth", "water", "places", "roads", "boundaries")
ALL_UPSTREAM_LAYERS: tuple[str, ...] = (
    "boundaries",
    "buildings",
    "earth",
    "landcover",
    "landuse",
    "places",
    "pois",
    "roads",
    "water",
)

DEFAULT_MAX_GAP_BYTES = 64 * 1024  # 64 KiB
DEFAULT_MAX_CHUNK_BYTES = 16 * 1024 * 1024  # 16 MiB
DEFAULT_FETCH_WORKERS = 6


@dataclass(frozen=True)
class CoalescedSpan:
    """Coalesced HTTP Range byte span covering one or more source tile blobs."""

    start: int
    end: int  # exclusive, relative to tile_data_offset
    blobs: tuple[tuple[int, int], ...]  # (offset, length) relative to tile_data_offset

    @property
    def length(self) -> int:
        return self.end - self.start


def load_sources(sources_path: Path | str = SOURCES_PATH) -> dict[str, Any]:
    """Load the pinned Protomaps upstream metadata configuration JSON."""
    return json.loads(Path(sources_path).read_text(encoding="utf-8"))


def resolve_pinned_build_metadata(
    *,
    metadata_url: str = PROTOMAPS_METADATA_URL,
    archive_key: str = "20261216.pmtiles",
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Fetch builds.json from build-metadata.protomaps.dev and locate ``archive_key``."""
    req = urllib.request.Request(
        metadata_url,
        headers={"User-Agent": "provincetown-data-catalog-protomaps-extractor/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} reading {metadata_url}")
        builds = json.loads(resp.read().decode("utf-8"))
    if not isinstance(builds, list):
        raise ValueError(f"Expected JSON list from {metadata_url}")
    for entry in builds:
        if isinstance(entry, dict) and entry.get("key") == archive_key:
            return entry
    raise LookupError(f"Pinned build {archive_key!r} not found in {metadata_url}")


def enumerate_bbox_tile_ids(
    bounds: tuple[float, float, float, float],
    min_zoom: int,
    max_zoom: int,
) -> list[int]:
    """Return strictly ascending Hilbert ``tile_id`` list for all tiles intersecting ``bounds``."""
    west, south, east, north = bounds
    all_ids: list[int] = []
    for z in range(min_zoom, max_zoom + 1):
        x_min, x_max, y_min, y_max = bbox_to_tile_ranges(west, south, east, north, z)
        z_ids = [
            zxy_to_tileid(z, x, y)
            for x in range(x_min, x_max + 1)
            for y in range(y_min, y_max + 1)
        ]
        z_ids.sort()
        all_ids.extend(z_ids)
    return all_ids


def coalesce_byte_ranges(
    blobs: Sequence[tuple[int, int]],
    *,
    max_gap: int = DEFAULT_MAX_GAP_BYTES,
    max_chunk: int = DEFAULT_MAX_CHUNK_BYTES,
) -> list[CoalescedSpan]:
    """Coalesce sorted unique ``(offset, length)`` tile blobs into bounded HTTP Range spans."""
    if not blobs:
        return []
    ordered = sorted(set(blobs))
    spans: list[CoalescedSpan] = []

    cur_start, first_len = ordered[0]
    cur_end = cur_start + first_len
    cur_blobs: list[tuple[int, int]] = [(cur_start, first_len)]

    for off, length in ordered[1:]:
        end = off + length
        gap = off - cur_end
        merged_size = max(cur_end, end) - cur_start
        if gap <= max_gap and merged_size <= max_chunk:
            if end > cur_end:
                cur_end = end
            cur_blobs.append((off, length))
        else:
            spans.append(CoalescedSpan(start=cur_start, end=cur_end, blobs=tuple(cur_blobs)))
            cur_start = off
            cur_end = end
            cur_blobs = [(off, length)]

    spans.append(CoalescedSpan(start=cur_start, end=cur_end, blobs=tuple(cur_blobs)))
    return spans


class _HttpRangeClient:
    """Thread-safe pure-stdlib HTTP/HTTPS Range client with per-thread keep-alive & retry."""

    def __init__(self, url: str, *, timeout: float = 60.0, max_retries: int = 5) -> None:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"Unsupported URL for Range extraction: {url!r}")
        self.url = url
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._target = parsed.path or "/"
        if parsed.query:
            self._target = f"{self._target}?{parsed.query}"
        self._timeout = float(timeout)
        self._max_retries = max_retries
        self._ssl_ctx = ssl.create_default_context() if self._scheme == "https" else None
        self._local = threading.local()
        self._lock = threading.Lock()
        self._conns: list[http.client.HTTPConnection] = []

    def _get_conn(self) -> http.client.HTTPConnection:
        conn: http.client.HTTPConnection | None = getattr(self._local, "conn", None)
        if conn is None:
            if self._scheme == "https":
                conn = http.client.HTTPSConnection(
                    self._host,
                    self._port,
                    timeout=self._timeout,
                    context=self._ssl_ctx,
                )
            else:
                conn = http.client.HTTPConnection(
                    self._host,
                    self._port,
                    timeout=self._timeout,
                )
            self._local.conn = conn
            with self._lock:
                self._conns.append(conn)
        return conn

    def _reset_conn(self) -> None:
        conn: http.client.HTTPConnection | None = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    def close(self) -> None:
        with self._lock:
            for conn in self._conns:
                try:
                    conn.close()
                except Exception:
                    pass
            self._conns.clear()

    def fetch_range(self, start: int, length: int, *, allow_clamp: bool = False) -> bytes:
        """Fetch exact byte slice ``[start, start + length)`` via HTTP Range."""
        if start < 0 or length <= 0:
            raise ValueError(f"Invalid range request: start={start}, length={length}")
        end = start + length - 1
        range_header = f"bytes={start}-{end}"
        headers = {
            "Range": range_header,
            "User-Agent": "provincetown-data-catalog-protomaps-extractor/1.0",
            "Accept-Encoding": "identity",
            "Connection": "keep-alive",
        }

        last_err: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                conn = self._get_conn()
                conn.request("GET", self._target, headers=headers)
                resp = conn.getresponse()
                body = resp.read()
                status = resp.status
                if status == 206:
                    if not allow_clamp and len(body) != length:
                        raise RuntimeError(
                            f"Short HTTP 206 read for {range_header}: got {len(body)} of {length} bytes"
                        )
                    return body
                if status == 200 and start == 0 and allow_clamp:
                    return body[:length]
                if status in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"Transient HTTP {status} for {range_header}")
                raise PMTilesError(f"Unexpected HTTP {status} for {self.url} ({range_header})")
            except (http.client.HTTPException, OSError, RuntimeError) as exc:
                last_err = exc
                self._reset_conn()
                if attempt < self._max_retries:
                    time.sleep(min(0.5 * (2 ** (attempt - 1)), 8.0))
        raise RuntimeError(f"Range fetch {range_header} failed after {self._max_retries} attempts: {last_err}")


def _decompress_internal(data: bytes, compression: Compression) -> bytes:
    if compression is Compression.NONE:
        return data
    if compression is Compression.GZIP:
        return gzip.decompress(data)
    raise PMTilesError(f"Unsupported PMTiles internal_compression: {compression.name}")


def _filter_gzip_mvt_batch(
    items: list[tuple[int, int, bytes]],
    allowed_layers: frozenset[str],
    source_is_gzip: bool,
) -> list[tuple[int, int, bytes]]:
    """Worker function: losslessly filter a batch of unique MVT tile blobs to ``allowed_layers``."""
    out: list[tuple[int, int, bytes]] = []
    for off, length, raw_blob in items:
        raw_mvt = gzip.decompress(raw_blob) if source_is_gzip else raw_blob
        filtered_mvt = filter_mvt_layers(raw_mvt, allowed_layers)
        if not filtered_mvt:
            out.append((off, length, b""))
        elif source_is_gzip and filtered_mvt == raw_mvt:
            # Zero layers removed -> preserve exact upstream GZIP bytes without recompressing.
            out.append((off, length, raw_blob))
        else:
            out.append((off, length, gzip.compress(filtered_mvt, compresslevel=6, mtime=0)))
    return out


def _resolve_directory_targets(
    client: _HttpRangeClient,
    header: PMTilesHeader,
    root_entries: Sequence[DirectoryEntry],
    target_ids: list[int],
    *,
    fetch_workers: int = DEFAULT_FETCH_WORKERS,
) -> tuple[list[tuple[int, int, int]], int]:
    """Traverse root + overlapping leaf directories and resolve ``[(tile_id, offset, length), ...]``."""
    resolved: list[tuple[int, int, int]] = []
    leaf_fetches = 0

    def _walk(entries: Sequence[DirectoryEntry], tids: list[int], depth: int) -> None:
        nonlocal leaf_fetches
        if not tids or not entries:
            return
        if depth > MAX_LEAF_DEPTH:
            raise PMTilesError("Exceeded PMTiles v3 maximum leaf directory depth")

        pending_leaves: list[tuple[DirectoryEntry, list[int]]] = []
        n_entries = len(entries)
        for idx, entry in enumerate(entries):
            lo_id = entry.tile_id
            if entry.run_length > 0:
                hi_id = entry.tile_id + entry.run_length
            else:
                hi_id = entries[idx + 1].tile_id if idx + 1 < n_entries else (tids[-1] + 1)

            left = bisect.bisect_left(tids, lo_id)
            right = bisect.bisect_left(tids, hi_id)
            if left >= right:
                continue
            sub_tids = tids[left:right]
            if entry.run_length > 0:
                for tid in sub_tids:
                    resolved.append((tid, entry.offset, entry.length))
            else:
                pending_leaves.append((entry, sub_tids))

        if not pending_leaves:
            return

        # Fetch needed leaf directories concurrently via HTTP Range.
        def _fetch_leaf(ent: DirectoryEntry) -> list[DirectoryEntry]:
            raw = client.fetch_range(header.leaf_dirs_offset + ent.offset, ent.length)
            return decode_directory(raw, compression=header.internal_compression)

        leaf_fetches += len(pending_leaves)
        if len(pending_leaves) == 1 or fetch_workers <= 1:
            for ent, sub_tids in pending_leaves:
                _walk(_fetch_leaf(ent), sub_tids, depth + 1)
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(fetch_workers, len(pending_leaves))
            ) as pool:
                leaf_lists = list(pool.map(_fetch_leaf, [ent for ent, _ in pending_leaves]))
            for leaf_entries, (_ent, sub_tids) in zip(leaf_lists, pending_leaves):
                _walk(leaf_entries, sub_tids, depth + 1)

    _walk(root_entries, target_ids, 0)
    resolved.sort(key=lambda item: item[0])
    return resolved, leaf_fetches


def build_protomaps_manifest(
    *,
    sha256: str,
    size_bytes: int,
    edition: str = DEFAULT_EDITION,
    published_at: str = "2026-12-16T10:50:00Z",
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL,
    filename: str = DEFAULT_FILENAME,
    layers_mode: str = "basemap",
    sources_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a #191-validated Protomaps New England manifest dict (strictly zero forbidden strings)."""
    cfg = sources_cfg if sources_cfg is not None else load_sources()
    base = public_base_url.rstrip("/")
    asset_url = f"{base}/v1/maps/editions/{ASSET_ID}/{edition}/{filename}"
    source_layers = list(BASEMAP_LAYERS if layers_mode == "basemap" else ALL_UPSTREAM_LAYERS)

    return {
        "schema_version": 1,
        "manifest_id": "basemap-protomaps-ne-v5-1",
        "edition": edition,
        "status": "published",
        "published_at": published_at,
        "catalog_revision": "v1.0.0",
        "title": "Detailed New England Protomaps Vector Basemap (V5.1)",
        "description": (
            "Detailed New England (z0-z14) OpenStreetMap vector basemap extracted directly from "
            "pinned Protomaps build 20261216.pmtiles (v4.15.2) across [-74.0, 40.5, -66.5, 47.6]."
        ),
        "assets": [
            {
                "id": ASSET_ID,
                "edition": edition,
                "title": "Protomaps New England Vector Basemap (z0-z14)",
                "description": (
                    "Deterministic PMTiles v3 MVT extract over New England (Cape Cod Bay, "
                    "Provincetown, and regional coastline, settlements, roads, and boundaries) "
                    "compiled via coalesced HTTP Range extraction with lossless protobuf layer filtering."
                ),
                "kind": "vector",
                "format": "pmtiles",
                "encoding": "mvt",
                "quantity": "basemap",
                "delivery_mode": "hosted",
                "url": asset_url,
                "sha256": sha256,
                "size_bytes": size_bytes,
                "bounds": list(NE_BOUNDS),
                "minzoom": NE_MINZOOM,
                "maxzoom": NE_MAXZOOM,
                "resolution": {
                    "description": f"z0-z14 Protomaps OSM vector tiles ({', '.join(source_layers)})"
                },
                "crs": "EPSG:3857",
                "units": "unitless",
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "source_layers": source_layers,
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": str(cfg.get("license", "ODbL-1.0")),
                    "attribution": str(cfg.get("attribution", "© OpenStreetMap contributors; Protomaps")),
                    "display_warning": (
                        "Not for navigation. Derived from OpenStreetMap via Protomaps for "
                        "regional coastal and municipal reference display."
                    ),
                    "cache": "PMTiles v3 archive served with Accept-Ranges: bytes and immutable edition URLs.",
                    "terms_url": str(
                        cfg.get("license_url", "https://opendatacommons.org/licenses/odbl/1-0/")
                    ),
                },
                "parents": [
                    {
                        "id": "boundaries.municipal",
                        "edition": "2026-12-14.1",
                    }
                ],
                "source_editions": [
                    {
                        "id": "protomaps-20261216",
                        "provider": "Protomaps / OpenStreetMap",
                        "edition": f"{cfg.get('archive_key', '20261216.pmtiles')} (v{cfg.get('basemaps_version', '4.15.2')})",
                        "updated_at": str(cfg.get("osm_replication_time", "2026-12-16T04:00:00Z")),
                        "url": str(cfg.get("archive_url", PROTOMAPS_PINNED_ARCHIVE_URL)),
                    }
                ],
                "limitations": [
                    "Clipped strictly to New England bounds [-74.0, 40.5, -66.5, 47.6] at z0-z14; clients panning outside these bounds fall back to basemap.global.",
                    "Retains core basemap layers (earth, water, places, roads, boundaries) via lossless top-level protobuf filtering; detailed local Provincetown buildings and municipal overlays are published separately.",
                ],
            }
        ],
    }


def _build_filtered_metadata(
    upstream_meta: Mapping[str, Any],
    *,
    retained_layers: tuple[str, ...],
    bounds: tuple[float, float, float, float],
    center: tuple[float, float, int],
    min_zoom: int,
    max_zoom: int,
    edition: str,
    attribution: str,
) -> dict[str, Any]:
    allowed_set = set(retained_layers)
    filtered_vls: list[dict[str, Any]] = []
    raw_vls = upstream_meta.get("vector_layers")
    if isinstance(raw_vls, list):
        for entry in raw_vls:
            if not isinstance(entry, Mapping):
                continue
            lid = entry.get("id")
            if isinstance(lid, str) and lid in allowed_set:
                vl_copy = dict(entry)
                if isinstance(vl_copy.get("minzoom"), int):
                    vl_copy["minzoom"] = max(min_zoom, vl_copy["minzoom"])
                if isinstance(vl_copy.get("maxzoom"), int):
                    vl_copy["maxzoom"] = min(max_zoom, vl_copy["maxzoom"])
                filtered_vls.append(vl_copy)
    # Fallback if upstream metadata omitted a layer definition.
    found_ids = {vl["id"] for vl in filtered_vls}
    for lid in retained_layers:
        if lid not in found_ids:
            filtered_vls.append({"id": lid, "minzoom": min_zoom, "maxzoom": max_zoom, "fields": {}})

    filtered_vls.sort(key=lambda vl: retained_layers.index(vl["id"]) if vl["id"] in retained_layers else 999)

    return {
        "name": "Provincetown Data Catalog Protomaps New England Basemap",
        "description": (
            f"Detailed New England vector basemap (z{min_zoom}-z{max_zoom}) extracted from "
            "pinned Protomaps build 20261216.pmtiles (v4.15.2, ODbL-1.0)."
        ),
        "attribution": attribution,
        "type": "baselayer",
        "format": "pbf",
        "version": edition,
        "bounds": ",".join(str(v) for v in bounds),
        "center": f"{center[0]},{center[1]},{center[2]}",
        "minzoom": str(min_zoom),
        "maxzoom": str(max_zoom),
        "vector_layers": filtered_vls,
    }


def build_protomaps_ne(
    output_path: Path | str,
    *,
    source_url: str | None = None,
    bounds: tuple[float, float, float, float] = NE_BOUNDS,
    center: tuple[float, float, int] = NE_CENTER,
    min_zoom: int = NE_MINZOOM,
    max_zoom: int = NE_MAXZOOM,
    layers_mode: str = "basemap",
    edition: str = DEFAULT_EDITION,
    max_gap: int = DEFAULT_MAX_GAP_BYTES,
    max_chunk: int = DEFAULT_MAX_CHUNK_BYTES,
    fetch_workers: int = DEFAULT_FETCH_WORKERS,
    filter_workers: int | None = None,
    sources_path: Path | str = SOURCES_PATH,
    manifest_out: Path | str | None = None,
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL,
    verify_clipping: bool = True,
) -> dict[str, Any]:
    """Extract New England z0-z14 tiles from pinned Protomaps via coalesced HTTP Range."""
    if layers_mode not in ("basemap", "all"):
        raise ValueError(f"layers_mode must be 'basemap' or 'all', got {layers_mode!r}")
    if min_zoom < 0 or max_zoom < min_zoom or max_zoom > 15:
        raise ValueError(f"Unsupported zoom range: {min_zoom}..{max_zoom}")

    started = time.monotonic()
    cfg = load_sources(sources_path)
    archive_url = source_url or str(cfg.get("archive_url", PROTOMAPS_PINNED_ARCHIVE_URL))
    retained_layers = BASEMAP_LAYERS if layers_mode == "basemap" else ALL_UPSTREAM_LAYERS
    allowed_set = frozenset(retained_layers)

    client = _HttpRangeClient(archive_url, timeout=60.0)
    try:
        # 1. Fetch initial 16 KiB header + root directory probe.
        probe = client.fetch_range(0, ROOT_DIRECTORY_PROBE_BYTES, allow_clamp=True)
        src_hdr = PMTilesHeader.unpack(probe)
        if src_hdr.spec_version != 3 or src_hdr.tile_type is not TileType.MVT:
            raise PMTilesError(
                f"Expected PMTiles v3 MVT source archive, got v{src_hdr.spec_version} {src_hdr.tile_type}"
            )
        if src_hdr.tile_compression not in (Compression.NONE, Compression.GZIP):
            raise PMTilesError(f"Unsupported source tile_compression: {src_hdr.tile_compression}")

        root_end = src_hdr.root_dir_offset + src_hdr.root_dir_length
        root_bytes = probe[src_hdr.root_dir_offset : root_end]
        root_entries = decode_directory(root_bytes, compression=src_hdr.internal_compression)

        meta_end = src_hdr.metadata_offset + src_hdr.metadata_length
        if src_hdr.metadata_length == 0:
            upstream_meta: dict[str, Any] = {}
        elif meta_end <= len(probe):
            meta_raw = probe[src_hdr.metadata_offset : meta_end]
            upstream_meta = json.loads(
                _decompress_internal(meta_raw, src_hdr.internal_compression).decode("utf-8")
            )
        else:
            meta_raw = client.fetch_range(src_hdr.metadata_offset, src_hdr.metadata_length)
            upstream_meta = json.loads(
                _decompress_internal(meta_raw, src_hdr.internal_compression).decode("utf-8")
            )

        # 2. Enumerate strictly clipped NE bbox tile IDs & resolve via root + leaf dirs.
        target_ids = enumerate_bbox_tile_ids(bounds, min_zoom, max_zoom)
        resolved, leaf_fetches = _resolve_directory_targets(
            client,
            src_hdr,
            root_entries,
            target_ids,
            fetch_workers=fetch_workers,
        )
        if not resolved:
            raise PMTilesError(f"No tiles resolved for bounds={bounds} z={min_zoom}..{max_zoom}")

        unique_blobs = sorted({(off, length) for _tid, off, length in resolved})
        spans = coalesce_byte_ranges(unique_blobs, max_gap=max_gap, max_chunk=max_chunk)

        wire_bytes_fetched = sum(s.length for s in spans)
        raw_unique_bytes = sum(length for _off, length in unique_blobs)
        source_is_gzip = src_hdr.tile_compression is Compression.GZIP

        # 3. Stream coalesced Range spans -> optional parallel lossless MVT layer filter -> pack file.
        blob_pack_index: dict[tuple[int, int], tuple[int, int]] = {}
        dropped_empty_blobs = 0
        cpu_count = os.cpu_count() or 2
        proc_workers = filter_workers if filter_workers is not None else min(4, cpu_count)
        use_proc_pool = (
            layers_mode == "basemap" and len(unique_blobs) >= 500 and proc_workers > 1
        )

        with tempfile.TemporaryFile() as pack_fh:
            pack_cursor = 0

            def _fetch_span(span: CoalescedSpan) -> tuple[CoalescedSpan, bytes]:
                data = client.fetch_range(src_hdr.tile_data_offset + span.start, span.length)
                return span, data

            def _write_processed(results: Sequence[tuple[int, int, bytes]]) -> None:
                nonlocal pack_cursor, dropped_empty_blobs
                for off, length, out_blob in results:
                    if not out_blob:
                        dropped_empty_blobs += 1
                        continue
                    pack_fh.write(out_blob)
                    blob_pack_index[(off, length)] = (pack_cursor, len(out_blob))
                    pack_cursor += len(out_blob)

            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, fetch_workers)) as net_pool:
                proc_pool = (
                    concurrent.futures.ProcessPoolExecutor(max_workers=proc_workers)
                    if use_proc_pool
                    else None
                )
                try:
                    # Sliding window keeps at most max_inflight spans (<= ~12 * 16 MiB) in memory.
                    max_inflight = max(2, fetch_workers * 2)
                    span_iter = iter(spans)
                    inflight: set[concurrent.futures.Future[tuple[CoalescedSpan, bytes]]] = set()

                    for _ in range(max_inflight):
                        nxt = next(span_iter, None)
                        if nxt is None:
                            break
                        inflight.add(net_pool.submit(_fetch_span, nxt))

                    while inflight:
                        done, inflight = concurrent.futures.wait(
                            inflight, return_when=concurrent.futures.FIRST_COMPLETED
                        )
                        for fut in done:
                            nxt = next(span_iter, None)
                            if nxt is not None:
                                inflight.add(net_pool.submit(_fetch_span, nxt))

                            span, chunk_bytes = fut.result()
                            items = [
                                (
                                    off,
                                    length,
                                    chunk_bytes[off - span.start : off - span.start + length],
                                )
                                for off, length in span.blobs
                            ]
                            if layers_mode == "all":
                                if source_is_gzip:
                                    _write_processed(items)
                                else:
                                    _write_processed(
                                        [
                                            (off, length, gzip.compress(b, compresslevel=6, mtime=0))
                                            for off, length, b in items
                                        ]
                                    )
                            elif proc_pool is not None and len(items) >= 64:
                                sub_size = max(32, (len(items) + proc_workers - 1) // proc_workers)
                                batches = [
                                    items[i : i + sub_size] for i in range(0, len(items), sub_size)
                                ]
                                futs = [
                                    proc_pool.submit(
                                        _filter_gzip_mvt_batch, batch, allowed_set, source_is_gzip
                                    )
                                    for batch in batches
                                ]
                                for pf in futs:
                                    _write_processed(pf.result())
                            else:
                                _write_processed(
                                    _filter_gzip_mvt_batch(items, allowed_set, source_is_gzip)
                                )
                finally:
                    if proc_pool is not None:
                        proc_pool.shutdown(wait=True)

            # 4. Write deterministic Hilbert-ordered PMTiles v3 archive from pack_fh.
            def _tile_stream():
                last_key: tuple[int, int] | None = None
                last_bytes: bytes = b""
                for tid, off, length in resolved:
                    loc = blob_pack_index.get((off, length))
                    if loc is None:
                        continue
                    if (off, length) != last_key:
                        p_off, p_len = loc
                        pack_fh.seek(p_off)
                        last_bytes = pack_fh.read(p_len)
                        last_key = (off, length)
                    z, x, y = tileid_to_zxy(tid)
                    yield (z, x, y, last_bytes)

            metadata = _build_filtered_metadata(
                upstream_meta,
                retained_layers=retained_layers,
                bounds=bounds,
                center=center,
                min_zoom=min_zoom,
                max_zoom=max_zoom,
                edition=edition,
                attribution=str(cfg.get("attribution", "© OpenStreetMap contributors; Protomaps")),
            )

            out_file = Path(output_path)
            write_info = write_pmtiles_v3_file(
                out_file,
                _tile_stream(),
                metadata=metadata,
                bounds=bounds,
                center=center,
                min_zoom=min_zoom,
                max_zoom=max_zoom,
                precompressed_gzip=True,
            )
    finally:
        client.close()

    # 5. Verify output archive structure, SHA-256, and strict NE clipping hygiene.
    sample_tiles: list[tuple[int, int, int]] = []
    if verify_clipping and min_zoom <= 0 and max_zoom >= 14:
        sample_tiles = [
            lonlat_to_zxy(-70.35, 41.92, 8),  # Cape Cod Bay z8
            lonlat_to_zxy(-70.184311611, 42.050976855, 0),
            lonlat_to_zxy(-70.184311611, 42.050976855, 9),
            lonlat_to_zxy(-70.184311611, 42.050976855, 10),
            lonlat_to_zxy(-70.184311611, 42.050976855, 12),
            lonlat_to_zxy(-70.184311611, 42.050976855, 14),
        ]

    verify_res = verify_pmtiles(
        out_file,
        expected_sha256=write_info["sha256"],
        expected_minzoom=min_zoom,
        expected_maxzoom=max_zoom,
        required_layers=("earth", "water", "places"),
        expected_bounds=bounds,
        sample_tiles=sample_tiles,
        strict=True,
    )

    if verify_clipping and max_zoom >= 12:
        for label, lon, lat in (("mid_atlantic", -40.0, 42.0), ("west_coast", -120.0, 35.0)):
            tz, tx, ty = lonlat_to_zxy(lon, lat, 12)
            leaked = read_pmtiles_tile(out_file, tz, tx, ty, decompress=False)
            if leaked is not None:
                raise ValueError(f"Clipping violation: tile leaked outside NE bbox at {label} {(tz, tx, ty)}")

    manifest_doc = build_protomaps_manifest(
        sha256=write_info["sha256"],
        size_bytes=write_info["size_bytes"],
        edition=edition,
        public_base_url=public_base_url,
        filename=out_file.name,
        layers_mode=layers_mode,
        sources_cfg=cfg,
    )
    if manifest_out is not None:
        m_path = Path(manifest_out)
        m_path.parent.mkdir(parents=True, exist_ok=True)
        m_path.write_text(json.dumps(manifest_doc, indent=2) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "archive": str(out_file),
        "size_bytes": write_info["size_bytes"],
        "sha256": write_info["sha256"],
        "layers_mode": layers_mode,
        "retained_layers": list(retained_layers),
        "addressed_tiles_resolved": len(resolved),
        "tiles_written": write_info["tiles_written"],
        "unique_source_blobs": len(unique_blobs),
        "dropped_empty_blobs": dropped_empty_blobs,
        "leaf_dir_fetches": leaf_fetches,
        "coalesced_range_requests": len(spans),
        "wire_bytes_fetched": wire_bytes_fetched,
        "raw_unique_bytes": raw_unique_bytes,
        "overfetch_percent": round(
            ((wire_bytes_fetched - raw_unique_bytes) / raw_unique_bytes * 100.0)
            if raw_unique_bytes > 0
            else 0.0,
            2,
        ),
        "duration_seconds": round(time.monotonic() - started, 2),
        "verification": verify_res,
        "manifest": manifest_doc,
    }
