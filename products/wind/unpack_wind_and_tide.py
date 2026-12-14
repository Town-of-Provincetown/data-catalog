"""Reproducible unpack and verification helpers for Wind & Tide embedded payloads."""

import base64
import gzip
import json
import math
import re
import struct
from pathlib import Path


def extract_embedded_payload(html_text):
    """Extract and decompress the gzip+base64 payload embedded in wind-and-tide/index.html."""
    match = re.search(r"atob\(['\"]([A-Za-z0-9+/=]{1000,})['\"]\)", html_text)
    if not match:
        raise ValueError("Embedded gzip+base64 payload not found in HTML")
    raw = gzip.decompress(base64.b64decode(match.group(1)))
    return json.loads(raw.decode("utf-8"))


def decode_grid(b64_text):
    """Decode a 512x384 little-endian Int16 grid from base64."""
    raw = base64.b64decode(b64_text)
    if len(raw) != 512 * 384 * 2:
        raise ValueError(f"Expected 393216 bytes for 512x384 Int16 grid, got {len(raw)}")
    return struct.unpack(f"<{512 * 384}h", raw)


def reach_mllw_assumed(x, z, core_grid, town_grid, offset_ft=5.28):
    """Mirror wind-and-tide reach(x, z) bilinear lookup with local NAVD88->MLLW assumption."""
    fine = abs(x) < 7984 and abs(z) < 5984
    grid = core_grid if fine else town_grid
    cell = 31.25 if fine else 62.5
    u = (x + (8000.0 if fine else 20000.0)) / cell - 0.5
    v = (z + (6000.0 if fine else 14000.0)) / cell - 0.5
    if u < 0 or v < 0 or u >= 511 or v >= 383:
        return float("nan")
    i, j = math.floor(u), math.floor(v)
    a, b = u - i, v - j
    k = j * 512 + i
    navd88_ft = 0.02 * (
        (1 - b) * ((1 - a) * grid[k] + a * grid[k + 1])
        + b * ((1 - a) * grid[k + 512] + a * grid[k + 513])
    )
    return offset_ft + navd88_ft
