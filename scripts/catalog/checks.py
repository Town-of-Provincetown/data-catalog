"""Deterministic checks. No provider requests or private inputs."""

import csv
import hashlib
import ipaddress
import re
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from urllib.parse import urlsplit

from pyproj import CRS
from pyproj.exceptions import CRSError
from shapely.geometry import shape

from .data import MAX_BYTES, identity, load, require

UNKNOWN = {"", "unknown", "pending", "tbd", "n/a", "unverified", "none"}


def known(value):
    return value.strip().lower() not in UNKNOWN


def times(record):
    label = identity(record)
    t = record["time"]
    dist = record["distribution"]
    checked = datetime.fromisoformat(record["update"]["checked_at"])
    retrieved = datetime.fromisoformat(record["retrieved_at"])
    require(checked >= retrieved, f"{label} check predates retrieval")
    if dist["kind"] in ("service", "metadata", "reference"):
        # Descriptors describe the interface. They cannot claim a live reading.
        require("observed_at" not in t, f"{label} keep readings separate from descriptors")
        return
    expected = {
        "observation": ["observed_at"],
        "forecast": ["run_at", "issued_at", "valid_from", "valid_to"],
        "astronomical": ["valid_from", "valid_to"],
        "simulation": ["valid_from", "valid_to"],
    }
    require(all(k in t for k in expected.get(t["meaning"], [])), f"{label} incomplete time evidence")
    for first, last in (("run_at", "issued_at"), ("valid_from", "valid_to")):
        if first in t and last in t:
            require(
                datetime.fromisoformat(t[first]) <= datetime.fromisoformat(t[last]),
                f"{label} invalid time range",
            )
    for field in ("issued_at", "observed_at"):
        if field in t:
            require(datetime.fromisoformat(t[field]) <= retrieved, f"{label} invalid retrieval time")
    if t["meaning"] == "observation":
        require(
            all(word not in record["title"].lower().split() for word in ("live", "current")),
            f"{label} snapshots must be time-stamped, never presented as live",
        )


def integrity(catalog):
    owners, records = {}, {}
    graph = TopologicalSorter()
    for r in catalog.records:
        key = identity(r)
        require(owners.setdefault(r["id"], r["owner"]) == r["owner"], f"{key} conflicting owners")
        require(key not in records, f"{key} duplicate edition")
        records[key] = r
        times(r)
        for field in ("provider", "steward", "citation", "source_key"):
            require(known(r[field]), f"{key} missing {field}")
        if r["distribution"]["kind"] == "file":
            digest = hashlib.sha256(catalog.artifact(r).read_bytes()).hexdigest()
            require(digest == r["distribution"]["sha256"], f"{key} checksum mismatch")
    for key, r in records.items():
        refs = list(map(identity, r["parents"]))
        if r["supersedes"]:
            previous = identity(r["supersedes"])
            require(previous[0] == key[0], f"{key} supersedes another ID")
            refs.append(previous)
        for ref in refs:
            require(ref in records, f"{key} unresolved edition {ref}")
            if ref in map(identity, r["parents"]):
                require(not records[ref]["synthetic"] or r["synthetic"], f"{key} lost simulation label")
                require(
                    r["status"] != "approved" or records[ref]["status"] == "approved",
                    f"{key} unapproved parent",
                )
        graph.add(key, *refs)
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("cyclic edition dependencies") from exc
    for consumer, manifest in catalog.manifests.items():
        for read in manifest["reads"]:
            ref = identity(read)
            require(ref in records, f"{consumer} unresolved read {ref}")
            require(consumer in records[ref]["consumers"], f"{consumer} missing from {ref}")


def vertical(spatial):
    if spatial == "non-spatial" or spatial["vertical"] == "none":
        return None
    v = spatial["vertical"]
    if v == "unknown" or not all(known(part) for part in v.values()):
        return "unknown"
    return v["datum"], v["epoch"], v["units"], v["positive"]


def geojson(catalog, r):
    spatial, key = r["spatial"], identity(r)
    require(spatial != "non-spatial", f"{key} GeoJSON requires spatial metadata")
    west, south, east, north = spatial["bbox_wgs84"]
    data = load(catalog.artifact(r))
    require(
        isinstance(data, dict)
        and data.get("type") == "FeatureCollection"
        and isinstance(data.get("features"), list)
        and data["features"],
        f"{key} expected a nonempty FeatureCollection",
    )
    for feature in data["features"]:
        require(
            isinstance(feature, dict)
            and feature.get("type") == "Feature"
            and isinstance(feature.get("geometry"), dict),
            f"{key} missing geometry",
        )
        geom = shape(feature["geometry"])
        require(geom.is_valid and not geom.is_empty, f"{key} invalid geometry")
        require(
            not geom.has_z or vertical(spatial) not in (None, "unknown"),
            f"{key} elevation without vertical reference",
        )
        require(spatial["geometry"] in (geom.geom_type, "Mixed"), f"{key} geometry mismatch")
        x0, y0, x1, y1 = geom.bounds
        require(
            west <= x0 <= x1 <= east and south <= y0 <= y1 <= north, f"{key} geometry outside coverage"
        )


def geospatial(catalog):
    records = {identity(r): r for r in catalog.records}
    for r in catalog.records:
        key, spatial = identity(r), r["spatial"]
        d = r["distribution"]
        if d["kind"] == "file" and d["format"] == "geojson":
            geojson(catalog, r)
        if spatial == "non-spatial":
            continue
        west, south, east, north = spatial["bbox_wgs84"]
        require(
            -180 <= west <= east <= 180 and -90 <= south <= north <= 90, f"{key} invalid WGS84 bounds"
        )
        if d["kind"] == "metadata" and not r["parents"]:
            continue
        for field in ("native_crs", "working_crs"):
            code = spatial[field]
            require(re.fullmatch(r"EPSG:\d+", code), f"{key} expected an EPSG code")
            try:
                crs = CRS.from_epsg(int(code.split(":")[1]))
            except CRSError as exc:
                raise ValueError(f"{key} unknown CRS") from exc
            require(crs.is_geographic or crs.is_projected, f"{key} missing horizontal CRS")
            if field == "native_crs":
                require(
                    crs.axis_info[0].unit_name == spatial["horizontal_units"],
                    f"{key} horizontal unit mismatch",
                )
        v = vertical(spatial)
        require(
            v != "unknown" and known(spatial["axes"]), f"{key} unresolved axes or vertical reference"
        )
        for parent in r["parents"]:
            src = records.get(identity(parent))
            if src and v:
                original = vertical(src["spatial"])
                require(
                    original in (None, v), f"{key} incompatible vertical datum, epoch, sign or units"
                )


# Heuristics supplement the steward's review and GitHub secret scanning.
PRIVATE = re.compile(
    r"(?i)(?:/Users/|/home/|/Volumes/|[a-z]:[\\/]+Users[\\/]|\\\\[a-z0-9.-]+\\|"
    r"(?:file|smb)://|https?://(?:localhost|127\.|10\.|192\.168\.|[^/\s]+\.internal\b)|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:github_pat_|gh[pousr]_)[\w]{20,}|"
    r"(?:token|password|api[_-]?key|signature)\s*[\x22']?\s*[:=]\s*[\x22']?[\w-]{6,}|"
    r"\b\d{3}-\d{2}-\d{4}\b|[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|"
    r"\b(?:ssn|social_security_number|owner_name|home_phone|personal_email)\b)"
)


def public_url(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    require(
        parsed.scheme == "https"
        and "." in host
        and not parsed.username
        and not parsed.password
        and not host.endswith((".local", ".internal", ".lan"))
        and "\\" not in url,
        "unsafe or unresolved provider URL",
    )
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    require(address.is_global, "private provider address")


def check_fields(file, d, allow):
    require(file.suffix.lower() == "." + d["format"], f"{file.name} incorrect extension")
    if d["format"] == "csv":
        with file.open(encoding="utf-8", newline="") as handle:
            rows = csv.reader(handle, strict=True)
            fields = next(rows, [])
            require(
                fields and len(fields) == len(set(fields)) and set(fields) <= allow,
                f"{file.name} unapproved or duplicate columns",
            )
            for row in rows:
                require(len(row) == len(fields), f"{file.name} incorrect CSV width")
    else:
        data = load(file)
        if d["format"] == "geojson":
            rows = [f["properties"] for f in data["features"]]
        else:
            rows = data if isinstance(data, list) else [data]
        for row in rows:
            require(
                isinstance(row, dict)
                and row.keys() <= allow
                and all(not isinstance(value, (dict, list)) for value in row.values()),
                f"{file.name} unapproved fields or nested values",
            )


def publication(catalog):
    listed = set()
    for r in catalog.records:
        rights, d, key = r["rights"], r["distribution"], identity(r)
        if d["kind"] != "metadata":
            for field in ("license", "evidence", "attribution"):
                require(known(rights[field]), f"{key} missing rights evidence")
            require(r["status"] != "excluded", f"{key} excluded record has distribution")
        if "url" in d:
            public_url(d["url"])
        if d["kind"] == "file":
            path = catalog.artifact(r)
            listed.add(path)
            check_fields(path, d, set(rights["fields"]))
    for area in ("products", "inventory"):
        for path in (catalog.root / area).rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(catalog.root)
            require(path.stat().st_size <= MAX_BYTES, f"{relative} oversized file")
            if (
                relative.parts[2] == "data"
                or path.suffix.lower() in (".geojson", ".csv")
                and area == "products"
            ):
                require(path in listed, f"{relative} unregistered artifact")
            text = path.read_text(encoding="utf-8")
            require(
                "\0" not in text and not PRIVATE.search(text), f"{relative} possible private content"
            )
