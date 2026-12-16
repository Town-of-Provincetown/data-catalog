"""Schema, geographic, rights, privacy, and catalog-parent validator for v1 map manifests."""

from __future__ import annotations

import argparse
import datetime as dt
import functools
import ipaddress
import json
import math
import re
import string
import struct
import sys
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit

from jsonschema import Draft202012Validator, FormatChecker
from pyproj import CRS
from pyproj.exceptions import CRSError

from .manifest import (
    HEIGHT_QUANTITIES,
    INTEGER_DTYPE_RANGES,
    LENGTH_UNIT_ALIASES,
    LENGTH_UNITS,
    MANIFEST_SCHEMA_PATH,
    MAX_MANIFEST_BYTES,
    PRIVATE,
    SAFE_DUP_KEY_RE,
    SCHEMA_VERSION,
    UNKNOWN_TOKENS,
    ManifestLoadError,
    _safe_path_label,
    find_catalog_root,
    load_catalog_records,
    load_schema,
    parse_json_strict,
    read_utf8_file_strict,
)

MANIFEST_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{1,63}\Z")
ASSET_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{1,80}\Z")
EDITION_RE = re.compile(r"\A([0-9]{4})-([0-9]{2})-([0-9]{2})\.([0-9]+)\Z")
UTC_TIMESTAMP_RE = re.compile(
    r"\A([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,9}))?Z\Z"
)
SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
CRS_RE = re.compile(r"\AEPSG:([1-9][0-9]*)\Z")
EPSG_RE = CRS_RE
PARENT_ID_RE = re.compile(r"\A[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*\Z")
PARENT_EDITION_RE = re.compile(r"\A[a-z0-9]+(?:[.-][a-z0-9]+)*\Z")
DNS_LABEL_RE = re.compile(r"\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
DNS_TLD_RE = re.compile(r"\A(?:[a-z]{2,}|xn--[a-z0-9-]{2,})\Z")
SAFE_TOKEN_RE = re.compile(r"\A[A-Za-z0-9_.-]{1,32}\Z")
TEMPLATE_TOKEN_RE = re.compile(r"\{([^{}]*)\}")
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

MAX_PERCENT_DECODE_ROUNDS = 16
ALLOWED_TEMPLATE_TOKENS: frozenset[str] = frozenset({"z", "x", "y", "-y", "r", "ratio", "s"})
_SUBDOMAIN_SUBSTITUTIONS: tuple[str, ...] = ("", *string.ascii_lowercase, *string.digits)
FORBIDDEN_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal", ".lan")
FORBIDDEN_BUCKET_LABELS: frozenset[str] = frozenset({"map-candidates", "map-restricted"})
FORBIDDEN_HOSTED_HOST_LABELS: frozenset[str] = FORBIDDEN_BUCKET_LABELS
FORBIDDEN_HOSTED_SEGMENTS: frozenset[str] = frozenset(
    {"candidate", "candidates", "map-candidates", "restricted", "map-restricted"}
)
FORBIDDEN_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("192.88.99.0/24"),
)
IPV6_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")
FORBIDDEN_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("fec0::/10"),
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
    ipaddress.IPv6Network("::ffff:0:0/96"),
    ipaddress.IPv6Network("::ffff:0:0:0/96"),
    ipaddress.IPv6Network("2001:20::/28"),
    ipaddress.IPv6Network("2001:30::/28"),
)
ALLOWED_FORMATS_BY_KIND: dict[str, frozenset[str]] = {
    "vector": frozenset({"pmtiles", "xyz"}),
    "raster": frozenset({"pmtiles", "xyz", "terrarium"}),
    "numeric_grid": frozenset({"int16-grid", "uint8-grid", "float32-grid", "json", "terrarium"}),
    "geojson": frozenset({"geojson"}),
}
ALLOWED_KINDS: frozenset[str] = frozenset(ALLOWED_FORMATS_BY_KIND.keys())
ALLOWED_FORMATS: frozenset[str] = frozenset().union(*ALLOWED_FORMATS_BY_KIND.values())
ALLOWED_DTYPES: frozenset[str] = frozenset(
    {"int8", "uint8", "int16", "uint16", "int32", "uint32", "float32", "float64"}
)
FORMAT_TO_DTYPE: dict[str, str] = {
    "int16-grid": "int16",
    "uint8-grid": "uint8",
    "float32-grid": "float32",
}
MULTI_BYTE_DTYPES: frozenset[str] = frozenset(
    {"int16", "uint16", "int32", "uint32", "float32", "float64"}
)
ALLOWED_VERTICAL_DATUMS: frozenset[str] = frozenset({"NAVD88", "MLLW", "MLW", "LMSL", "MSL"})
ALLOWED_VERTICAL_POSITIVE: frozenset[str] = frozenset({"up", "down"})
ALLOWED_REDISTRIBUTION: frozenset[str] = frozenset({"permitted", "prohibited", "conditional"})
CATALOG_ACCESS_VALUES: frozenset[str] = frozenset(
    {"public", "reference-only", "restricted", "internal", "private", "unknown"}
)
CATALOG_STATUS_VALUES: frozenset[str] = frozenset(
    {"approved", "candidate", "excluded", "superseded", "draft", "deprecated", "unknown"}
)
CATALOG_REVIEW_VALUES: frozenset[str] = frozenset({"approved", "pending", "rejected", "unknown"})
CATALOG_REDIST_VALUES: frozenset[str] = frozenset(
    {"permitted", "prohibited", "conditional", "unknown"}
)

HEIGHT_ID_KEYWORDS: tuple[str, ...] = (
    "elevation",
    "depth",
    "bathy",
    "topobathy",
    "water-level",
    "water_level",
    "inundation",
    "flood",
    "reach",
    "sounding",
    "shoal",
    "surge",
    "wave-height",
    "wave_height",
    "dem",
    "dtm",
    "dsm",
    "height",
)

HEIGHT_QUANTITY_TOKENS: frozenset[str] = frozenset(
    {
        "elevation",
        "depth",
        "bathymetry",
        "topobathymetry",
        "topobathy",
        "inundation",
        "flood",
        "sounding",
        "soundings",
        "surge",
    }
)
HEIGHT_QUANTITY_SUBSTRINGS: tuple[str, ...] = (
    "water_level",
    "wave_height",
    "flood_reach",
    "tide_height",
    "tidal_height",
    "sea_level_rise",
    "sea_level_anomaly",
    "sea_level_height",
    "water_surface_height",
    "water_surface_level",
    "water_surface_elevation",
)

CREDENTIAL_KEY_NAMES: frozenset[str] = frozenset(
    {
        "tok" + "en",
        "pass" + "word",
        "passwd",
        "api" + "_key",
        "apikey",
        "signa" + "ture",
        "sec" + "ret",
        "access_" + "token",
        "auth_" + "token",
        "private_" + "key",
        "client_" + "secret",
        "bearer_" + "token",
        "x_api_" + "key",
        "secret_" + "key",
    }
)

PII_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "owner" + "_name",
        "owner",
        "owner1",
        "owner2",
        "owner" + "_addr",
        "owner" + "_address",
        "own_addr",
        "own_addr1",
        "own_addr2",
        "own_co",
        "own_city",
        "own_state",
        "own_zip",
        "mailing_address",
        "mailing_addr",
        "mail_addr",
        "mail_addr1",
        "mail_addr2",
        "mail_address",
        "mail_city",
        "mail_state",
        "mail_zip",
        "s" + "sn",
        "social_security" + "_number",
        "home" + "_phone",
        "personal" + "_email",
        "mooring_holder",
        "vessel_owner",
        "licensee",
        "permittee",
        "applicant_name",
        "issued_to",
        "holder",
    }
)


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _is_known(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() not in UNKNOWN_TOKENS


def _has_private_content(text: str) -> bool:
    candidates = [text]
    unescaped = text.replace("\\'", "'").replace('\\"', '"')
    if unescaped != text:
        candidates.append(unescaped)
    if "%" in text:
        decoded, _ = _decode_path_fully(text)
        if decoded != text:
            candidates.append(decoded)
            decoded_unesc = decoded.replace("\\'", "'").replace('\\"', '"')
            if decoded_unesc != decoded:
                candidates.append(decoded_unesc)
    return any(PRIVATE.search(candidate) is not None for candidate in candidates)


def _scrub(message: str) -> str:
    if "\0" in message or _has_private_content(message):
        return "privacy: possible private path, credential, or PII detected (redacted)"
    if _has_surrogate(message):
        return message.encode("unicode_escape", errors="backslashreplace").decode("ascii")
    return message


def _safe_repr(value: Any) -> str:
    if isinstance(value, str):
        if "\0" in value or _has_private_content(value):
            return "'<redacted>'"
        if len(value) > 128:
            return "'<truncated>'"
        rendered = repr(value)
        if _has_private_content(rendered):
            return "'<redacted>'"
        return rendered
    if _is_strict_int(value) and value.bit_length() > 1024:
        return "'<oversized-int>'"
    try:
        rendered = repr(value)
    except (ValueError, RecursionError):
        return "'<oversized-value>'"
    if _has_private_content(rendered):
        return "'<redacted>'"
    if len(rendered) > 128:
        return "'<truncated>'"
    return rendered


def _normalize_credential_key(key: str) -> str:
    return re.sub(r"[\s._-]+", "_", key.strip().lower()).strip("_")


def _safe_sort_str(value: Any) -> str:
    if isinstance(value, str):
        return value
    if _is_strict_int(value):
        return "<oversized-int>" if value.bit_length() > 1024 else str(value)
    try:
        return str(value)
    except (ValueError, RecursionError):
        return "<oversized-value>"


def _format_catalog_enum(value: Any, allowed: frozenset[str]) -> str:
    if isinstance(value, str) and value in allowed:
        return repr(value)
    return "<invalid>"


def _is_pii_field_name(name: Any) -> bool:
    if not isinstance(name, str):
        return False
    norm = re.sub(r"[\s._-]+", "_", name.strip().lower()).strip("_")
    return norm in PII_FIELD_NAMES


def _is_non_empty_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _has_control_char(text: str) -> bool:
    return any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in text)


def _has_surrogate(text: str) -> bool:
    return _SURROGATE_RE.search(text) is not None


def _sanitize_display_path(raw_path: str) -> str:
    if "\0" in raw_path or _has_control_char(raw_path) or _has_surrogate(raw_path):
        return raw_path.encode("unicode_escape", errors="backslashreplace").decode("ascii")
    return raw_path


def _is_global_unicast_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        not address.is_global
        or address.is_multicast
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
        or getattr(address, "is_site_local", False)
    ):
        return False
    if isinstance(address, ipaddress.IPv4Address):
        if any(address in net for net in FORBIDDEN_IPV4_NETWORKS):
            return False
    elif isinstance(address, ipaddress.IPv6Address):
        if (
            address not in IPV6_GLOBAL_UNICAST
            or address.scope_id is not None
            or any(address in net for net in FORBIDDEN_IPV6_NETWORKS)
            or (
                address.ipv4_mapped is not None
                and not _is_global_unicast_ip(address.ipv4_mapped)
            )
            or (
                address.sixtofour is not None
                and not _is_global_unicast_ip(address.sixtofour)
            )
            or address.teredo is not None
        ):
            return False
    return True


def _canonical_length_unit(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    norm = re.sub(r"[\s._-]+", "_", value.strip().lower()).strip("_")
    return LENGTH_UNIT_ALIASES.get(norm)


def _normalize_quantity(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return re.sub(r"[\s._-]+", "_", value.strip().lower()).strip("_")


def _is_height_quantity(normalized_quantity: str | None) -> bool:
    if not normalized_quantity:
        return False
    if normalized_quantity in HEIGHT_QUANTITIES:
        return True
    tokens = [tok for tok in normalized_quantity.split("_") if tok]
    if any(tok in HEIGHT_QUANTITY_TOKENS for tok in tokens):
        return True
    if any(sub in normalized_quantity for sub in HEIGHT_QUANTITY_SUBSTRINGS):
        return True
    return False


def _format_json_path(parts: list[Any] | tuple[Any, ...]) -> str:
    out = "$"
    for part in parts:
        if _is_strict_int(part):
            if part.bit_length() > 1024:
                out += "[<oversized-int>]"
            else:
                out += f"[{part}]"
        elif isinstance(part, str) and (
            part in ("<redacted>", "<non-str-key>")
            or (SAFE_DUP_KEY_RE.fullmatch(part) and not _has_private_content(part))
        ):
            out += f".{part}"
        else:
            out += ".<redacted>"
    return out


def _format_schema_error(err: Any) -> str:
    """Format a jsonschema ValidationError without echoing untrusted raw instance values."""
    validator = err.validator
    if validator == "required":
        return _scrub(err.message)
    if validator == "additionalProperties":
        if isinstance(err.instance, dict) and isinstance(err.schema, dict):
            allowed = set(err.schema.get("properties", {}).keys())
            extras = [k for k in err.instance.keys() if k not in allowed]
            safe_extras = sorted(
                {
                    k
                    if (
                        isinstance(k, str)
                        and SAFE_DUP_KEY_RE.fullmatch(k)
                        and not _has_private_content(k)
                        and _normalize_credential_key(k) not in CREDENTIAL_KEY_NAMES
                    )
                    else "<redacted>"
                    for k in extras
                }
            )
            if safe_extras:
                return f"additional properties are not allowed ({', '.join(safe_extras)})"
        return "additional properties are not allowed"
    if validator == "type":
        return f"value has invalid type (expected {err.validator_value})"
    if validator == "pattern":
        return "value does not match required pattern"
    if validator == "enum":
        return "value is not an allowed value"
    if validator == "const":
        return f"value must equal {err.validator_value!r}"
    if validator in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        return f"value violates {validator} ({err.validator_value})"
    if validator in ("minItems", "maxItems"):
        return f"array length violates {validator} ({err.validator_value})"
    if validator == "uniqueItems":
        return "array items must be unique"
    if validator == "items":
        return "unexpected additional array items"
    if validator == "minProperties":
        return f"object must have at least {err.validator_value} properties"
    if validator == "format":
        return f"value is not a valid {err.validator_value!r}"
    if validator == "dependentRequired":
        if isinstance(err.instance, dict) and isinstance(err.validator_value, dict):
            missing: list[str] = []
            for prop, deps in err.validator_value.items():
                if prop in err.instance:
                    for dep in deps:
                        if dep not in err.instance:
                            missing.append(f"{dep!r} is required when {prop!r} is present")
            if missing:
                return "; ".join(missing)
        return "missing required dependent property"
    if validator in ("oneOf", "anyOf"):
        return f"value does not satisfy schema {validator} constraint"
    return f"value failed schema {validator} validation"


def _parse_utc_timestamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    match = UTC_TIMESTAMP_RE.fullmatch(value)
    if not match:
        return None
    year, month, day, hour, minute, second, frac = match.groups()
    microsecond = int(frac[:6].ljust(6, "0")) if frac else 0
    try:
        return dt.datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second),
            microsecond,
            tzinfo=dt.timezone.utc,
        )
    except ValueError:
        return None


def _is_valid_edition_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    match = EDITION_RE.fullmatch(value)
    if not match:
        return False
    year, month, day, _ = match.groups()
    try:
        dt.date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True


def _decode_path_fully(
    raw_path: str, max_rounds: int = MAX_PERCENT_DECODE_ROUNDS
) -> tuple[str, bool]:
    """Iteratively percent-decode until convergence or max_rounds.

    Returns (decoded_text, converged).
    """
    cur = raw_path
    for _ in range(max_rounds):
        nxt = unquote(cur)
        if nxt == cur:
            return cur, True
        cur = nxt
    return cur, unquote(cur) == cur


def _has_path_traversal(
    raw_path: str,
    decoded_path: str | None = None,
    allow_tile_templates: bool = False,
) -> bool:
    if decoded_path is None:
        decoded_path, _ = _decode_path_fully(raw_path)
    for candidate in (raw_path, decoded_path):
        if "\\" in candidate:
            return True
        for seg in candidate.split("/"):
            clean_seg = seg.split(";", 1)[0].lower()
            if any(
                expanded == ".."
                for expanded in _expand_tile_subdomain_candidates(clean_seg, allow_tile_templates)
            ):
                return True
    return False


def _expand_tile_subdomain_candidates(text: str, allow_tile_templates: bool) -> list[str]:
    if not allow_tile_templates:
        return [text]
    base_forms: list[str] = [text]
    for token in ("{r}", "{ratio}"):
        for existing in list(base_forms):
            if token in existing:
                stripped = existing.replace(token, "")
                if stripped not in base_forms:
                    base_forms.append(stripped)
    candidates: list[str] = list(base_forms)
    seen: set[str] = set(base_forms)
    for base in base_forms:
        if "{s}" in base:
            for sub in _SUBDOMAIN_SUBSTITUTIONS:
                expanded = base.replace("{s}", sub)
                if expanded not in seen:
                    seen.add(expanded)
                    candidates.append(expanded)
    return candidates


def _validate_public_url(
    url: Any,
    path_prefix: str,
    errors: list[str],
    *,
    allow_tile_templates: bool = False,
) -> SplitResult | None:
    if not isinstance(url, str) or not url:
        errors.append(f"{path_prefix}: url: must be a non-empty https:// string")
        return None
    if (
        any(ch.isspace() for ch in url)
        or _has_control_char(url)
        or _has_surrogate(url)
        or "\\" in url
        or "\0" in url
    ):
        errors.append(
            f"{path_prefix}: url: contains forbidden whitespace, control character, surrogate, backslash, or NUL"
        )
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        errors.append(f"{path_prefix}: url: malformed URL")
        return None

    if parsed.scheme != "https":
        errors.append(f"{path_prefix}: url: must use https:// scheme")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        errors.append(f"{path_prefix}: url: embedded credentials are forbidden")

    hostport = parsed.netloc.rsplit("@", 1)[-1]
    if hostport.endswith(":"):
        errors.append(f"{path_prefix}: url: empty port specification is forbidden")

    try:
        port = parsed.port
    except ValueError:
        errors.append(f"{path_prefix}: url: malformed or out-of-range port")
    else:
        if port is not None and not (1 <= port <= 65535):
            errors.append(f"{path_prefix}: url: port must be between 1 and 65535")

    host = parsed.hostname or ""
    host_lower = host.lower()
    host_norm = host_lower[:-1] if host_lower.endswith(".") else host_lower
    if not host_norm or host_norm == "localhost":
        errors.append(f"{path_prefix}: url: must use a public fully qualified domain name")
    elif host_norm.endswith(FORBIDDEN_HOST_SUFFIXES):
        errors.append(f"{path_prefix}: url: internal/local hostnames are forbidden")
    else:
        try:
            address = ipaddress.ip_address(host_norm)
        except ValueError:
            labels = host_norm.split(".")
            if len(labels) < 2 or len(host_norm) > 253 or any(not lbl for lbl in labels):
                errors.append(
                    f"{path_prefix}: url: must use a public fully qualified domain name"
                )
            else:
                tld = labels[-1]
                non_tld = labels[:-1]
                labels_valid = bool(DNS_TLD_RE.fullmatch(tld)) and bool(DNS_LABEL_RE.fullmatch(tld))
                for lbl in non_tld:
                    check_lbl = lbl.replace("{s}", "s") if allow_tile_templates else lbl
                    if not DNS_LABEL_RE.fullmatch(check_lbl):
                        labels_valid = False
                        break
                if not labels_valid:
                    errors.append(
                        f"{path_prefix}: url: must use a valid public DNS hostname"
                    )
        else:
            if host_lower.endswith("."):
                errors.append(
                    f"{path_prefix}: url: malformed IP literal with trailing dot is forbidden"
                )
            elif not _is_global_unicast_ip(address):
                errors.append(f"{path_prefix}: url: non-global IP addresses are forbidden")

    # Town-specific restricted/candidate storage bucket isolation applies to ALL URLs.
    if host_norm:
        bucket_host_hit = False
        for lbl in (lbl for lbl in host_norm.split(".") if lbl):
            for cand in _expand_tile_subdomain_candidates(lbl, allow_tile_templates):
                if any(bucket in cand for bucket in FORBIDDEN_BUCKET_LABELS):
                    errors.append(
                        f"{path_prefix}: url: URLs cannot reference restricted or candidate storage bucket hostname"
                    )
                    bucket_host_hit = True
                    break
            if bucket_host_hit:
                break

    decoded_path, path_converged = _decode_path_fully(parsed.path)
    decoded_url, url_converged = _decode_path_fully(url)
    if not path_converged or not url_converged:
        errors.append(
            f"{path_prefix}: url: excessive nested percent-encoding is forbidden"
        )

    if (
        _has_control_char(decoded_url)
        or _has_control_char(decoded_path)
        or _has_surrogate(decoded_url)
        or _has_surrogate(decoded_path)
    ):
        errors.append(
            f"{path_prefix}: url: percent-decoded control characters, surrogates, or NUL bytes are forbidden"
        )

    raw_segments = [seg.split(";", 1)[0].lower() for seg in parsed.path.split("/") if seg]
    decoded_segments = [seg.split(";", 1)[0].lower() for seg in decoded_path.split("/") if seg]
    seen_bucket_seg = False
    for seg_list in (raw_segments, decoded_segments):
        if seen_bucket_seg:
            break
        for seg in seg_list:
            for cand in _expand_tile_subdomain_candidates(seg, allow_tile_templates):
                matched_bucket = next(
                    (bucket for bucket in FORBIDDEN_BUCKET_LABELS if bucket in cand),
                    None,
                )
                if matched_bucket is not None:
                    errors.append(
                        f"{path_prefix}: url: URLs cannot reference restricted or candidate storage bucket segment {matched_bucket!r}"
                    )
                    seen_bucket_seg = True
                    break
            if seen_bucket_seg:
                break

    if _has_path_traversal(parsed.path, decoded_path, allow_tile_templates=allow_tile_templates):
        errors.append(f"{path_prefix}: url: path traversal segments ('..') are forbidden")

    if _has_private_content(decoded_url):
        errors.append(
            f"{path_prefix}: privacy: possible private path, credential, or PII detected in URL"
        )

    if not allow_tile_templates:
        if "{" in url or "}" in url or "{" in decoded_url or "}" in decoded_url:
            errors.append(f"{path_prefix}: url: template placeholders are not allowed here")

    return parsed


def _validate_wgs84_bounds(bounds: Any, path_prefix: str, errors: list[str]) -> None:
    if not isinstance(bounds, list) or len(bounds) != 4:
        errors.append(f"{path_prefix}: bounds: must be a 4-element [west, south, east, north] array")
        return
    if not all(_is_finite_number(v) for v in bounds):
        errors.append(f"{path_prefix}: bounds: all four coordinates must be finite numbers (not bool)")
        return
    west, south, east, north = (float(v) for v in bounds)
    if not (-180.0 <= west <= 180.0 and -180.0 <= east <= 180.0):
        errors.append(f"{path_prefix}: bounds: longitudes must be within [-180, 180]")
    if not (-90.0 <= south <= 90.0 and -90.0 <= north <= 90.0):
        errors.append(f"{path_prefix}: bounds: latitudes must be within [-90, 90]")
    if not (west < east):
        errors.append(f"{path_prefix}: bounds: west ({west}) must be strictly less than east ({east})")
    if not (south < north):
        errors.append(
            f"{path_prefix}: bounds: south ({south}) must be strictly less than north ({north})"
        )


def _validate_crs_code(code: Any, path_prefix: str, errors: list[str]) -> CRS | None:
    if not isinstance(code, str):
        errors.append(f"{path_prefix}: crs: must be an EPSG code string")
        return None
    match = CRS_RE.fullmatch(code)
    if not match:
        errors.append(f"{path_prefix}: crs: expected 'EPSG:<code>'")
        return None
    digits = match.group(1)
    if len(digits) > 9:
        errors.append(f"{path_prefix}: crs: unknown EPSG code")
        return None
    try:
        epsg_int = int(digits)
        crs = CRS.from_epsg(epsg_int)
    except (CRSError, ValueError, OverflowError):
        errors.append(f"{path_prefix}: crs: unknown EPSG code {code!r}")
        return None
    if (
        crs.is_compound
        or crs.is_vertical
        or not (crs.is_geographic or crs.is_projected)
        or len(crs.axis_info) != 2
    ):
        errors.append(
            f"{path_prefix}: crs: {code!r} must be a 2D horizontal geographic or projected CRS"
        )
        return None
    return crs


def _pre_schema_walk(root: Any, errors: list[str]) -> list[str]:
    """Iterative walk checking privacy, NUL bytes, surrogates, non-str keys, and finite numeric range.

    Returns any detected privacy errors separately so validate_manifest() can fail closed
    without running jsonschema or repr()-interpolating checks on privacy-tainted input.
    """
    privacy_errors: list[str] = []
    stack: list[tuple[Any, list[Any]]] = [(root, [])]
    while stack:
        node, path = stack.pop()
        path_str = _format_json_path(path)
        if isinstance(node, dict):
            children: list[tuple[Any, list[Any]]] = []
            for key, value in node.items():
                if not isinstance(key, str):
                    errors.append(f"{path_str}: type: object keys must be strings")
                    children.append((value, [*path, "<non-str-key>"]))
                    continue
                norm_key = _normalize_credential_key(key)
                key_non_converging = "%" in key and not _decode_path_fully(key)[1]
                if "\0" in key:
                    privacy_errors.append(f"{path_str}: privacy: NUL byte detected in object key")
                    children.append((value, [*path, "<redacted>"]))
                elif _has_private_content(key):
                    privacy_errors.append(
                        f"{path_str}: privacy: possible private path, credential, or PII detected in key"
                    )
                    children.append((value, [*path, "<redacted>"]))
                elif key_non_converging:
                    privacy_errors.append(
                        f"{path_str}: privacy: excessive nested percent-encoding detected in key (redacted)"
                    )
                    children.append((value, [*path, "<redacted>"]))
                elif norm_key in CREDENTIAL_KEY_NAMES and _is_non_empty_value(value):
                    privacy_errors.append(
                        f"{path_str}: privacy: possible credential object key detected (redacted)"
                    )
                    children.append((value, [*path, "<redacted>"]))
                elif _has_surrogate(key):
                    errors.append(
                        f"{path_str}: unicode: unpaired UTF-16 surrogate code point is forbidden in object key"
                    )
                    children.append((value, [*path, "<redacted>"]))
                else:
                    children.append((value, [*path, key]))
            for child in reversed(children):
                stack.append(child)
        elif isinstance(node, list):
            for idx in range(len(node) - 1, -1, -1):
                stack.append((node[idx], [*path, idx]))
        elif isinstance(node, bool):
            continue
        elif isinstance(node, float):
            if not math.isfinite(node):
                errors.append(f"{path_str}: number: non-finite float (NaN/Infinity) is forbidden")
        elif isinstance(node, int):
            try:
                finite = math.isfinite(float(node))
            except OverflowError:
                finite = False
            if not finite:
                errors.append(
                    f"{path_str}: number: numeric value out of finite IEEE-754 range"
                )
        elif isinstance(node, str):
            if "\0" in node:
                privacy_errors.append(f"{path_str}: privacy: NUL byte detected in string value")
            elif _has_private_content(node):
                privacy_errors.append(
                    f"{path_str}: privacy: possible private path, credential, or PII detected"
                )
            elif "%" in node and not _decode_path_fully(node)[1]:
                privacy_errors.append(
                    f"{path_str}: privacy: excessive nested percent-encoding detected (redacted)"
                )
            elif _has_surrogate(node):
                errors.append(
                    f"{path_str}: unicode: unpaired UTF-16 surrogate code point is forbidden"
                )
    return privacy_errors


@functools.lru_cache(maxsize=4)
def _get_schema_validator(schema_path: Path = MANIFEST_SCHEMA_PATH) -> Draft202012Validator:
    schema = load_schema(schema_path)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _has_structured_vertical(record: dict[str, Any]) -> bool:
    spatial = record.get("spatial")
    if not isinstance(spatial, dict):
        return False
    vertical = spatial.get("vertical")
    return isinstance(vertical, dict) and bool(vertical.get("datum"))


def _asset_id_has_height_keyword(asset_id: str) -> bool:
    lowered = asset_id.lower()
    tokens = re.split(r"[._-]+", lowered)
    for kw in HEIGHT_ID_KEYWORDS:
        if "-" in kw or "_" in kw:
            if kw in lowered:
                return True
        elif kw in tokens or (len(kw) >= 5 and kw in lowered):
            return True
    return False


def _validate_resolution(res: Any, path_prefix: str, errors: list[str]) -> None:
    if isinstance(res, dict):
        if "value" in res:
            val = res["value"]
            if not _is_finite_number(val) or float(val) <= 0:
                errors.append(f"{path_prefix}.resolution.value: must be a positive finite number")
        if "units" in res:
            res_units = res["units"]
            if not _is_known(res_units):
                errors.append(
                    f"{path_prefix}.resolution.units: must be a known, non-placeholder unit string"
                )
            elif res_units != res_units.strip():
                errors.append(
                    f"{path_prefix}.resolution.units: leading or trailing whitespace is not allowed"
                )
        if "degrees" in res:
            deg = res["degrees"]
            if not _is_finite_number(deg) or float(deg) <= 0:
                errors.append(f"{path_prefix}.resolution.degrees: must be a positive finite number")
    elif not _is_finite_number(res) or float(res) <= 0:
        errors.append(f"{path_prefix}.resolution: must be a positive finite number or object")


def _validate_grid(
    asset: dict[str, Any],
    path_prefix: str,
    errors: list[str],
    *,
    parsed_crs: CRS | None = None,
) -> None:
    grid = asset.get("grid")
    if not isinstance(grid, dict):
        errors.append(f"{path_prefix}.grid: must be an object")
        return

    for dim in ("width", "height"):
        val = grid.get(dim)
        if not _is_strict_int(val) or val < 1:
            errors.append(f"{path_prefix}.grid.{dim}: must be a strict integer >= 1")

    cell_size = grid.get("cell_size")
    if isinstance(cell_size, list):
        if len(cell_size) != 2 or not all(_is_finite_number(v) and float(v) > 0 for v in cell_size):
            errors.append(
                f"{path_prefix}.grid.cell_size: 2-element array must contain positive finite numbers"
            )
        if "cell_size_y" in grid:
            errors.append(
                f"{path_prefix}.grid.cell_size_y: cannot be set when cell_size is a 2-element array"
            )
    elif not _is_finite_number(cell_size) or float(cell_size) <= 0:
        errors.append(f"{path_prefix}.grid.cell_size: must be a positive finite number")

    if "cell_size_y" in grid:
        csy = grid["cell_size_y"]
        if not _is_finite_number(csy) or float(csy) <= 0:
            errors.append(f"{path_prefix}.grid.cell_size_y: must be a positive finite number")

    scale = grid.get("scale")
    if not _is_finite_number(scale) or float(scale) <= 0:
        errors.append(f"{path_prefix}.grid.scale: must be a positive finite number")

    for num_field in ("origin_x", "origin_y", "offset"):
        val = grid.get(num_field)
        if not _is_finite_number(val):
            errors.append(f"{path_prefix}.grid.{num_field}: must be a finite number (not bool)")

    dtype = grid.get("dtype")
    byte_order = grid.get("byte_order")
    fmt = asset.get("format")
    expected_dtype = FORMAT_TO_DTYPE.get(fmt) if isinstance(fmt, str) else None
    if expected_dtype is not None and dtype != expected_dtype:
        if isinstance(dtype, str) and dtype in ALLOWED_DTYPES:
            errors.append(
                f"{path_prefix}.grid.dtype: format {fmt!r} requires dtype {expected_dtype!r}, "
                f"got {dtype!r}"
            )
        else:
            errors.append(
                f"{path_prefix}.grid.dtype: format {fmt!r} requires dtype {expected_dtype!r}"
            )
    if (
        fmt not in ("json", "terrarium")
        and isinstance(dtype, str)
        and dtype in MULTI_BYTE_DTYPES
        and byte_order == "none"
    ):
        errors.append(
            f"{path_prefix}.grid.byte_order: multi-byte binary dtype {dtype!r} "
            f"cannot use byte_order 'none'"
        )

    if "units" in grid:
        grid_units = grid["units"]
        if not _is_known(grid_units):
            errors.append(
                f"{path_prefix}.grid.units: must be a known, non-placeholder unit string"
            )
        elif grid_units != grid_units.strip():
            errors.append(
                f"{path_prefix}.grid.units: leading or trailing whitespace is not allowed"
            )
        elif (
            parsed_crs is not None
            and parsed_crs.is_projected
            and len(parsed_crs.axis_info) == 2
        ):
            axis_unit_0 = _canonical_length_unit(parsed_crs.axis_info[0].unit_name)
            axis_unit_1 = _canonical_length_unit(parsed_crs.axis_info[1].unit_name)
            if axis_unit_0 is not None and axis_unit_0 == axis_unit_1:
                grid_unit_canon = _canonical_length_unit(grid_units)
                if grid_unit_canon != axis_unit_0:
                    crs_code = asset.get("crs")
                    errors.append(
                        f"{path_prefix}.grid.units: projected CRS {crs_code!r} horizontal axis unit "
                        f"is {axis_unit_0!r}, which does not match grid.units"
                    )

    if "nodata" in asset:
        nodata = asset["nodata"]
        if isinstance(nodata, bool):
            errors.append(f"{path_prefix}.nodata: boolean values are not valid numeric nodata")
        elif isinstance(nodata, (int, float)):
            if not _is_finite_number(nodata):
                errors.append(f"{path_prefix}.nodata: must be finite")
            elif isinstance(dtype, str) and dtype in INTEGER_DTYPE_RANGES:
                lo, hi = INTEGER_DTYPE_RANGES[dtype]
                if not _is_strict_int(nodata) or not (lo <= nodata <= hi):
                    errors.append(
                        f"{path_prefix}.nodata: integer dtype {dtype!r} requires integer nodata in [{lo}, {hi}]"
                    )
            elif dtype == "float32":
                try:
                    packed = struct.pack("<f", float(nodata))
                    unpacked = struct.unpack("<f", packed)[0]
                except OverflowError:
                    unpacked = float("inf")
                if not math.isfinite(unpacked):
                    errors.append(
                        f"{path_prefix}.nodata: float32 dtype requires nodata representable as a finite IEEE-754 float32"
                    )
        elif isinstance(nodata, str):
            if isinstance(dtype, str) and dtype in INTEGER_DTYPE_RANGES:
                errors.append(
                    f"{path_prefix}.nodata: integer dtype {dtype!r} does not allow string nodata"
                )


def _validate_temporal(temporal: Any, path_prefix: str, errors: list[str]) -> None:
    if not isinstance(temporal, dict):
        errors.append(f"{path_prefix}.temporal: must be an object")
        return

    parsed_times: dict[str, dt.datetime] = {}
    for field in ("run_time", "issued_at", "expires_at", "valid_from", "valid_to"):
        if field in temporal:
            ts = _parse_utc_timestamp(temporal[field])
            if ts is None:
                errors.append(f"{path_prefix}.temporal.{field}: invalid UTC RFC 3339 timestamp")
            else:
                parsed_times[field] = ts

    if "issued_at" in parsed_times and "expires_at" in parsed_times:
        if not (parsed_times["expires_at"] > parsed_times["issued_at"]):
            errors.append(f"{path_prefix}.temporal: expires_at must be strictly after issued_at")

    if "valid_from" in parsed_times and "valid_to" in parsed_times:
        if not (parsed_times["valid_from"] <= parsed_times["valid_to"]):
            errors.append(f"{path_prefix}.temporal: valid_from must be <= valid_to")

    if "native_step_seconds" in temporal:
        step = temporal["native_step_seconds"]
        if not _is_strict_int(step) or step < 1:
            errors.append(
                f"{path_prefix}.temporal.native_step_seconds: must be a strict integer >= 1"
            )

    if "valid_times" in temporal:
        raw_list = temporal["valid_times"]
        if isinstance(raw_list, list):
            vt_parsed: list[dt.datetime] = []
            for idx, item in enumerate(raw_list):
                ts = _parse_utc_timestamp(item)
                if ts is None:
                    errors.append(
                        f"{path_prefix}.temporal.valid_times[{idx}]: invalid UTC RFC 3339 timestamp"
                    )
                else:
                    vt_parsed.append(ts)
            for idx in range(1, len(vt_parsed)):
                if not (vt_parsed[idx] > vt_parsed[idx - 1]):
                    errors.append(
                        f"{path_prefix}.temporal.valid_times: timestamps must be strictly increasing"
                    )
                    break
            if vt_parsed:
                if "valid_from" in parsed_times and vt_parsed[0] < parsed_times["valid_from"]:
                    errors.append(
                        f"{path_prefix}.temporal.valid_times: first timestamp precedes valid_from"
                    )
                if "valid_to" in parsed_times and vt_parsed[-1] > parsed_times["valid_to"]:
                    errors.append(
                        f"{path_prefix}.temporal.valid_times: last timestamp exceeds valid_to"
                    )


def _validate_asset(
    asset: Any,
    idx: int,
    seen_ids: set[str],
    catalog_records: dict[tuple[str, str], dict[str, Any]] | None,
    errors: list[str],
) -> None:
    prefix = f"$.assets[{idx}]"
    if not isinstance(asset, dict):
        errors.append(f"{prefix}: must be an object")
        return

    asset_id = asset.get("id")
    if isinstance(asset_id, str):
        id_valid_format = bool(ASSET_ID_RE.fullmatch(asset_id))
        if not id_valid_format:
            errors.append(
                f"{prefix}.id: must match ^[a-z0-9][a-z0-9._-]{{1,80}}$ without trailing newline"
            )
        if ".." in asset_id:
            errors.append(f"{prefix}.id: '..' path traversal sequence is forbidden in asset ID")
        if asset_id in seen_ids:
            if id_valid_format and not _has_private_content(asset_id):
                errors.append(f"{prefix}.id: duplicate asset id {asset_id!r}")
            else:
                errors.append(f"{prefix}.id: duplicate asset id")
        else:
            seen_ids.add(asset_id)

    edition = asset.get("edition")
    if isinstance(edition, str) and not _is_valid_edition_date(edition):
        if EDITION_RE.fullmatch(edition) and len(edition) <= 32:
            errors.append(f"{prefix}.edition: invalid calendar date in edition {edition!r}")
        else:
            errors.append(f"{prefix}.edition: invalid calendar date or format in edition")

    kind = asset.get("kind")
    fmt = asset.get("format")
    delivery_mode = asset.get("delivery_mode")

    # Kind <-> Format compatibility
    if isinstance(kind, str) and isinstance(fmt, str):
        allowed_formats = ALLOWED_FORMATS_BY_KIND.get(kind)
        if allowed_formats is not None and fmt not in allowed_formats:
            if fmt in ALLOWED_FORMATS:
                errors.append(
                    f"{prefix}.format: format {fmt!r} is incompatible with kind {kind!r}"
                )
            else:
                errors.append(
                    f"{prefix}.format: format is incompatible with kind {kind!r}"
                )

    # Bounds
    if "bounds" in asset:
        _validate_wgs84_bounds(asset["bounds"], prefix, errors)

    # Zoom checks (strict int, rejecting bool)
    zoom_required = kind in ("vector", "raster") or fmt in ("pmtiles", "xyz", "terrarium")
    has_min = "minzoom" in asset
    has_max = "maxzoom" in asset
    if zoom_required and (not has_min or not has_max):
        if (
            isinstance(kind, str)
            and kind in ALLOWED_KINDS
            and isinstance(fmt, str)
            and fmt in ALLOWED_FORMATS
        ):
            errors.append(f"{prefix}: zoom: minzoom and maxzoom are required for {kind}/{fmt}")
        else:
            errors.append(f"{prefix}: zoom: minzoom and maxzoom are required for tiled assets")
    if has_min != has_max:
        errors.append(f"{prefix}: zoom: minzoom and maxzoom must be specified together")
    if has_min and has_max:
        minz, maxz = asset["minzoom"], asset["maxzoom"]
        if not _is_strict_int(minz) or not _is_strict_int(maxz):
            errors.append(f"{prefix}: zoom: minzoom and maxzoom must be strict integers (not bool)")
        elif not (0 <= minz <= maxz <= 24):
            if -1000 <= minz <= 1000 and -1000 <= maxz <= 1000:
                errors.append(
                    f"{prefix}: zoom: require 0 <= minzoom ({minz}) <= maxzoom ({maxz}) <= 24"
                )
            else:
                errors.append(
                    f"{prefix}: zoom: minzoom must be <= maxzoom and within [0, 24]"
                )

    if "tile_size" in asset:
        ts = asset["tile_size"]
        if not _is_strict_int(ts) or ts not in (256, 512):
            errors.append(
                f"{prefix}.tile_size: must be strict integer 256 or 512 (not float or bool)"
            )

    if "resolution" in asset:
        _validate_resolution(asset["resolution"], prefix, errors)

    # URL & delivery mode checks
    url = asset.get("url")
    is_direct_tile = delivery_mode == "direct" and fmt in ("xyz", "terrarium")
    parsed_url = _validate_public_url(url, prefix, errors, allow_tile_templates=is_direct_tile)

    if isinstance(url, str) and parsed_url is not None:
        decoded_path, _ = _decode_path_fully(parsed_url.path)
        raw_segments = [seg.split(";", 1)[0].lower() for seg in parsed_url.path.split("/") if seg]
        decoded_segments = [seg.split(";", 1)[0].lower() for seg in decoded_path.split("/") if seg]
        if delivery_mode == "hosted":
            seen_bad_seg = False
            for seg_list in (raw_segments, decoded_segments):
                if seen_bad_seg:
                    break
                for seg in seg_list:
                    if seg in FORBIDDEN_HOSTED_SEGMENTS and seg not in FORBIDDEN_BUCKET_LABELS:
                        errors.append(
                            f"{prefix}.url: hosted URLs cannot reference restricted or candidate zone segment {seg!r}"
                        )
                        seen_bad_seg = True
                        break
        elif is_direct_tile:
            decoded_url, _ = _decode_path_fully(url)
            # Verify balanced braces and allowed tokens on BOTH raw and converged decoded URL
            unbalanced = False
            unknown_tokens_set: set[str] = set()
            for candidate_url in (url, decoded_url):
                stripped = TEMPLATE_TOKEN_RE.sub("", candidate_url)
                if "{" in stripped or "}" in stripped:
                    unbalanced = True
                for tok in TEMPLATE_TOKEN_RE.findall(candidate_url):
                    if tok not in ALLOWED_TEMPLATE_TOKENS:
                        unknown_tokens_set.add(tok)
            if unbalanced:
                errors.append(f"{prefix}.url: unbalanced or nested braces in tile template")
            if unknown_tokens_set:
                errors.append(
                    f"{prefix}.url: unsupported tile template placeholder(s) detected"
                )
            url_without_fragment = url.split("#", 1)[0]
            raw_token_set = set(TEMPLATE_TOKEN_RE.findall(url_without_fragment))
            if not (
                "z" in raw_token_set
                and "x" in raw_token_set
                and ("y" in raw_token_set or "-y" in raw_token_set)
            ):
                errors.append(
                    f"{prefix}.url: direct {fmt!r} tile URL must include {{z}}, {{x}}, and {{y}} (or {{-y}})"
                )

    # Hosted & direct integrity checks
    if delivery_mode == "hosted":
        sha = asset.get("sha256")
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            errors.append(
                f"{prefix}.sha256: delivery_mode 'hosted' requires a 64-character lowercase hex sha256"
            )
        size_bytes = asset.get("size_bytes")
        if not _is_strict_int(size_bytes) or size_bytes < 0:
            errors.append(
                f"{prefix}.size_bytes: delivery_mode 'hosted' requires a non-negative integer size_bytes"
            )
    else:
        if "sha256" in asset and asset["sha256"] is not None:
            sha = asset["sha256"]
            if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
                errors.append(
                    f"{prefix}.sha256: must be a 64-character lowercase hex sha256 or null"
                )
        if "size_bytes" in asset and asset["size_bytes"] is not None:
            if not _is_strict_int(asset["size_bytes"]) or asset["size_bytes"] < 0:
                errors.append(f"{prefix}.size_bytes: must be a non-negative integer or null")

    # CRS checks
    parsed_crs: CRS | None = None
    if "crs" in asset:
        parsed_crs = _validate_crs_code(asset["crs"], prefix, errors)
    if "working_crs" in asset:
        _validate_crs_code(asset["working_crs"], f"{prefix}.working_crs", errors)

    # Grid & nodata checks
    if kind == "numeric_grid" or "grid" in asset:
        if kind == "numeric_grid" and "grid" not in asset:
            errors.append(f"{prefix}.grid: required for numeric_grid assets")
        elif "grid" in asset:
            _validate_grid(asset, prefix, errors, parsed_crs=parsed_crs)

    if "nodata" in asset:
        nodata_val = asset["nodata"]
        if isinstance(nodata_val, bool):
            errors.append(f"{prefix}.nodata: boolean values are not allowed")
        elif isinstance(nodata_val, str) and not nodata_val.strip():
            errors.append(f"{prefix}.nodata: string nodata cannot be empty or whitespace-only")

    feature_id_field = asset.get("feature_id_field")
    if isinstance(feature_id_field, str):
        if feature_id_field != feature_id_field.strip():
            errors.append(
                f"{prefix}.feature_id_field: leading or trailing whitespace is not allowed"
            )
        if _is_pii_field_name(feature_id_field):
            errors.append(
                f"{prefix}.feature_id_field: prohibited personal/owner field name detected"
            )

    # Units, Quantity & Rights checks
    units = asset.get("units")
    if not _is_known(units):
        errors.append(f"{prefix}.units: must be a known, non-placeholder unit string")
    elif isinstance(units, str) and units != units.strip():
        errors.append(f"{prefix}.units: leading or trailing whitespace is not allowed")

    quantity = asset.get("quantity")
    if isinstance(quantity, str) and quantity != quantity.strip():
        errors.append(f"{prefix}.quantity: leading or trailing whitespace is not allowed")

    rights = asset.get("rights")
    if isinstance(rights, dict):
        if rights.get("access") != "public":
            errors.append(f"{prefix}.rights.access: public map manifests require rights.access == 'public'")
        redistribution = rights.get("redistribution")
        if not isinstance(redistribution, str) or redistribution not in ALLOWED_REDISTRIBUTION:
            errors.append(
                f"{prefix}.rights.redistribution: must be one of permitted, prohibited, conditional"
            )
        if delivery_mode == "hosted" and redistribution == "prohibited":
            errors.append(
                f"{prefix}.rights.redistribution: delivery_mode 'hosted' cannot have redistribution 'prohibited'"
            )
        if not _is_known(rights.get("license")):
            errors.append(f"{prefix}.rights.license: must be a known license string")
        if not _is_known(rights.get("attribution")):
            errors.append(f"{prefix}.rights.attribution: must be a known attribution string")
        if "terms_url" in rights:
            _validate_public_url(rights["terms_url"], f"{prefix}.rights.terms_url", errors)
        if isinstance(rights.get("fields"), list):
            for f_idx, field_name in enumerate(rights["fields"]):
                if _is_pii_field_name(field_name):
                    errors.append(
                        f"{prefix}.rights.fields[{f_idx}]: prohibited personal/owner field name detected"
                    )

    # Source editions checks
    source_editions = asset.get("source_editions")
    if isinstance(source_editions, list):
        for se_idx, item in enumerate(source_editions):
            if not isinstance(item, dict):
                continue
            se_prefix = f"{prefix}.source_editions[{se_idx}]"
            if "coverage_bounds" in item:
                _validate_wgs84_bounds(item["coverage_bounds"], se_prefix, errors)
            if "url" in item:
                _validate_public_url(item["url"], f"{se_prefix}.url", errors)

    # Temporal checks
    if "temporal" in asset:
        _validate_temporal(asset["temporal"], prefix, errors)

    # Parents deduplication & catalog resolution
    parents = asset.get("parents")
    resolved_parents: list[tuple[str, str, dict[str, Any]]] = []
    if isinstance(parents, list):
        seen_parents: set[tuple[str, str]] = set()
        for p_idx, parent in enumerate(parents):
            if not isinstance(parent, dict):
                continue
            p_id = parent.get("id")
            p_ed = parent.get("edition")
            if not isinstance(p_id, str) or not isinstance(p_ed, str):
                continue
            parent_format_ok = True
            if len(p_id) > 128 or not PARENT_ID_RE.fullmatch(p_id):
                errors.append(f"{prefix}.parents[{p_idx}].id: invalid catalog parent ID format")
                parent_format_ok = False
            if len(p_ed) > 64 or not PARENT_EDITION_RE.fullmatch(p_ed):
                errors.append(
                    f"{prefix}.parents[{p_idx}].edition: invalid catalog parent edition format"
                )
                parent_format_ok = False
            if not parent_format_ok:
                continue
            key = (p_id, p_ed)
            if key in seen_parents:
                errors.append(
                    f"{prefix}.parents[{p_idx}]: duplicate parent reference {p_id}@{p_ed}"
                )
                continue
            seen_parents.add(key)

            if catalog_records is None:
                continue
            rec = catalog_records.get(key)
            if rec is None:
                errors.append(
                    f"{prefix}.parents[{p_idx}]: catalog parent {p_id}@{p_ed} not found in catalog"
                )
                continue
            resolved_parents.append((p_id, p_ed, rec))

            p_status = rec.get("status")
            p_rights = rec.get("rights") if isinstance(rec.get("rights"), dict) else {}
            p_access = p_rights.get("access")
            p_review = p_rights.get("review")
            p_redist = p_rights.get("redistribution")
            p_dist = rec.get("distribution") if isinstance(rec.get("distribution"), dict) else {}
            p_dist_kind = p_dist.get("kind")

            if p_access != "public":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: restricted or non-public catalog parent "
                    f"{p_id}@{p_ed} (rights.access={_format_catalog_enum(p_access, CATALOG_ACCESS_VALUES)}) "
                    f"is forbidden in public manifests"
                )
            if p_status != "approved":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: catalog parent {p_id}@{p_ed} has status="
                    f"{_format_catalog_enum(p_status, CATALOG_STATUS_VALUES)}; "
                    f"only 'approved' parents are allowed in public manifests"
                )
            if p_review != "approved":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: catalog parent {p_id}@{p_ed} has rights.review="
                    f"{_format_catalog_enum(p_review, CATALOG_REVIEW_VALUES)}; "
                    f"only 'approved' parents are allowed"
                )
            if p_dist_kind == "metadata":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: metadata-only catalog parent {p_id}@{p_ed} "
                    f"cannot back a public map asset"
                )
            if not isinstance(p_redist, str) or p_redist not in ALLOWED_REDISTRIBUTION:
                errors.append(
                    f"{prefix}.parents[{p_idx}]: catalog parent {p_id}@{p_ed} has unresolved "
                    f"rights.redistribution={_format_catalog_enum(p_redist, CATALOG_REDIST_VALUES)}; "
                    f"cannot publish public map asset"
                )
            if delivery_mode == "hosted" and p_redist != "permitted":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: delivery_mode 'hosted' is forbidden for catalog "
                    f"parent {p_id}@{p_ed} with rights.redistribution="
                    f"{_format_catalog_enum(p_redist, CATALOG_REDIST_VALUES)}"
                )
            if delivery_mode == "direct" and isinstance(rights, dict):
                asset_redist = rights.get("redistribution")
                if p_redist == "prohibited" and asset_redist != "prohibited":
                    errors.append(
                        f"{prefix}.rights.redistribution: direct asset referencing prohibited parent "
                        f"{p_id}@{p_ed} must declare rights.redistribution == 'prohibited'"
                    )
                elif p_redist == "conditional" and asset_redist == "permitted":
                    errors.append(
                        f"{prefix}.rights.redistribution: direct asset referencing conditional parent "
                        f"{p_id}@{p_ed} cannot declare rights.redistribution == 'permitted' "
                        f"(must be 'conditional' or 'prohibited')"
                    )
            if rec.get("synthetic") is True:
                if asset.get("synthetic") is not True:
                    errors.append(
                        f"{prefix}.synthetic: asset referencing synthetic parent {p_id}@{p_ed} "
                        f"must set synthetic: true"
                    )
                if not isinstance(rights, dict) or not _is_known(rights.get("display_warning")):
                    errors.append(
                        f"{prefix}.rights.display_warning: asset referencing synthetic parent "
                        f"{p_id}@{p_ed} must include a non-empty rights.display_warning"
                    )

    if asset.get("synthetic") is True:
        if not isinstance(rights, dict) or not _is_known(rights.get("display_warning")):
            errors.append(
                f"{prefix}.rights.display_warning: synthetic assets (synthetic: true) "
                f"must include a non-empty rights.display_warning"
            )

    # Vertical datum & height semantics
    contains_height = asset.get("contains_elevation_or_depth")
    normalized_quantity = _normalize_quantity(quantity)
    quantity_is_height = _is_height_quantity(normalized_quantity)
    parent_has_vertical = any(_has_structured_vertical(rec) for _, _, rec in resolved_parents)
    canonical_unit = _canonical_length_unit(units)
    units_is_length = canonical_unit is not None
    id_has_height_kw = isinstance(asset_id, str) and _asset_id_has_height_keyword(asset_id)

    numeric_grid_is_height = kind == "numeric_grid" and (
        "quantity" not in asset
        or quantity_is_height
        or units_is_length
        or parent_has_vertical
        or id_has_height_kw
    )
    parent_vertical_length = parent_has_vertical and units_is_length

    if contains_height is False and (
        fmt == "terrarium"
        or quantity_is_height
        or numeric_grid_is_height
        or parent_vertical_length
    ):
        errors.append(
            f"{prefix}.contains_elevation_or_depth: cannot be false on a terrarium, "
            f"height/depth quantity, height/elevation numeric_grid, "
            f"or length-unit asset referencing a vertical catalog parent"
        )

    height_triggered = (
        contains_height is True
        or quantity_is_height
        or fmt == "terrarium"
        or numeric_grid_is_height
        or parent_vertical_length
        or (
            contains_height is not False
            and parent_has_vertical
            and id_has_height_kw
        )
    )

    vdatum = asset.get("vertical_datum")
    if height_triggered and not isinstance(vdatum, dict):
        errors.append(
            f"{prefix}.vertical_datum: vertical_datum is required for elevation, depth, "
            f"bathymetry, water-level, flood/reach, and terrarium assets"
        )

    if (kind == "numeric_grid" or (kind == "raster" and height_triggered)) and "nodata" not in asset:
        errors.append(
            f"{prefix}.nodata: nodata is required for numeric_grid and elevation/depth raster assets"
        )

    if isinstance(vdatum, dict):
        vd_datum = vdatum.get("datum")
        if not isinstance(vd_datum, str) or vd_datum not in ALLOWED_VERTICAL_DATUMS:
            errors.append(
                f"{prefix}.vertical_datum.datum: unsupported datum "
                f"(must be one of NAVD88, MLLW, MLW, LMSL, MSL)"
            )
        if not _is_known(vdatum.get("epoch")):
            errors.append(f"{prefix}.vertical_datum.epoch: epoch must be a known, non-placeholder string")
        vd_units = vdatum.get("units")
        if not isinstance(vd_units, str) or vd_units not in LENGTH_UNITS:
            errors.append(f"{prefix}.vertical_datum.units: must be one of m, ft, ftUS")
        vd_positive = vdatum.get("positive")
        if not isinstance(vd_positive, str) or vd_positive not in ALLOWED_VERTICAL_POSITIVE:
            errors.append(f"{prefix}.vertical_datum.positive: must be 'up' or 'down'")
        if (
            units_is_length
            and isinstance(vd_units, str)
            and vd_units in LENGTH_UNITS
            and canonical_unit != vd_units
        ):
            errors.append(
                f"{prefix}.vertical_datum.units: asset units ({canonical_unit!r}) must match "
                f"vertical_datum.units ({vd_units!r})"
            )


def validate_manifest(data: Any, catalog_root: Path | str | None = None) -> list[str]:
    """Validate an in-memory map manifest dict against schema, semantic, privacy, and catalog rules.

    Returns an ordered list of human-readable error strings (empty list means valid).
    """
    errors: list[str] = []

    if not isinstance(data, dict):
        return ["$: type: manifest root must be a JSON object"]

    # 1. Pre-schema iterative deep walk (privacy, NUL bytes, non-str keys, non-finite numbers)
    privacy_errors = _pre_schema_walk(data, errors)
    if privacy_errors:
        deduped_privacy: list[str] = []
        seen_privacy: set[str] = set()
        for err in privacy_errors:
            clean = _scrub(err)
            if clean not in seen_privacy:
                seen_privacy.add(clean)
                deduped_privacy.append(clean)
        return deduped_privacy

    # 2. JSON Schema Draft 2020-12 validation
    try:
        validator = _get_schema_validator()
    except Exception as exc:
        errors.append(f"$: schema: failed to load manifest schema ({type(exc).__name__}: {_scrub(str(exc))})")
    else:
        try:
            schema_errors = sorted(
                validator.iter_errors(data),
                key=lambda err: (
                    [_safe_sort_str(p) for p in err.path],
                    err.validator,
                    _safe_sort_str(err.message),
                ),
            )
        except RecursionError:
            errors.append("$: schema: manifest nesting depth exceeds safe limit")
        except ValueError:
            errors.append(
                "$: schema: manifest contains numeric value exceeding safe conversion limits"
            )
        else:
            for err in schema_errors:
                jpath = _format_json_path(list(err.path))
                msg = _scrub(_format_schema_error(err))
                errors.append(f"{jpath}: schema.{err.validator}: {msg}")

    # 3. Top-level strict Python type, ID, date, and timestamp checks
    sv = data.get("schema_version")
    if not (_is_strict_int(sv) and sv == SCHEMA_VERSION):
        errors.append(
            f"$.schema_version: must be integer {SCHEMA_VERSION} (bool is not allowed)"
        )

    manifest_id = data.get("manifest_id")
    if isinstance(manifest_id, str):
        if not MANIFEST_ID_RE.fullmatch(manifest_id):
            errors.append(
                "$.manifest_id: must match ^[a-z0-9][a-z0-9._-]{1,63}$ without trailing newline"
            )
        if ".." in manifest_id:
            errors.append("$.manifest_id: '..' path traversal sequence is forbidden")

    edition = data.get("edition")
    if isinstance(edition, str) and not _is_valid_edition_date(edition):
        if EDITION_RE.fullmatch(edition) and len(edition) <= 32:
            errors.append(f"$.edition: invalid calendar date in edition {edition!r}")
        else:
            errors.append("$.edition: invalid calendar date or format in edition")

    published_at = data.get("published_at")
    if isinstance(published_at, str) and _parse_utc_timestamp(published_at) is None:
        errors.append("$.published_at: must be a valid UTC RFC 3339 timestamp ending in 'Z'")

    supersedes = data.get("supersedes")
    if isinstance(supersedes, dict):
        sup_id = supersedes.get("manifest_id")
        if isinstance(sup_id, str):
            if not MANIFEST_ID_RE.fullmatch(sup_id):
                errors.append(
                    "$.supersedes.manifest_id: must match ^[a-z0-9][a-z0-9._-]{1,63}$ without trailing newline"
                )
            if ".." in sup_id:
                errors.append("$.supersedes.manifest_id: '..' path traversal sequence is forbidden")
        sup_ed = supersedes.get("edition")
        if isinstance(sup_ed, str) and not _is_valid_edition_date(sup_ed):
            if EDITION_RE.fullmatch(sup_ed) and len(sup_ed) <= 32:
                errors.append(f"$.supersedes.edition: invalid calendar date in edition {sup_ed!r}")
            else:
                errors.append("$.supersedes.edition: invalid calendar date or format in edition")
        if "sha256" in supersedes and supersedes["sha256"] is not None:
            sup_sha = supersedes["sha256"]
            if not isinstance(sup_sha, str) or not SHA256_RE.fullmatch(sup_sha):
                errors.append(
                    "$.supersedes.sha256: must be a 64-character lowercase hex sha256"
                )
        if (
            isinstance(sup_id, str)
            and isinstance(sup_ed, str)
            and sup_id == manifest_id
            and sup_ed == edition
        ):
            errors.append(
                "$.supersedes: manifest cannot supersede its own (manifest_id, edition)"
            )

    # 4. Catalog parent records loading
    catalog_records: dict[tuple[str, str], dict[str, Any]] | None = None
    if catalog_root is not None:
        if "\0" in str(catalog_root):
            errors.append("$: catalog: Invalid path: NUL byte is not allowed")
        elif isinstance(catalog_root, str) and not catalog_root.strip():
            errors.append("$: catalog: Catalog root path cannot be empty or whitespace")
        else:
            try:
                catalog_records = load_catalog_records(catalog_root)
            except ManifestLoadError as exc:
                errors.append(f"$: catalog: {_scrub(str(exc))}")
    else:
        discovered = find_catalog_root()
        if discovered is None:
            errors.append("$: catalog: could not locate catalog root (provide catalog_root)")
        else:
            try:
                catalog_records = load_catalog_records(discovered)
            except ManifestLoadError as exc:
                errors.append(f"$: catalog: {_scrub(str(exc))}")

    # 5. Per-asset semantic & policy checks
    assets = data.get("assets")
    if isinstance(assets, list):
        seen_ids: set[str] = set()
        for idx, asset in enumerate(assets):
            _validate_asset(asset, idx, seen_ids, catalog_records, errors)

    # Deduplicate while preserving deterministic order and scrubbing any accidental private strings.
    deduped: list[str] = []
    seen_msgs: set[str] = set()
    for err in errors:
        clean = _scrub(err)
        if clean not in seen_msgs:
            seen_msgs.add(clean)
            deduped.append(clean)
    return deduped


def _validate_manifest_file_with_count(
    path: Path | str, catalog_root: Path | str | None = None
) -> tuple[list[str], int | None]:
    """Validate a manifest file once and also return its asset count when valid."""
    if "\0" in str(path):
        return ["$: load: Invalid path: NUL byte is not allowed"], None
    if isinstance(path, str) and not path.strip():
        return ["$: load: <file>: file path cannot be empty"], None
    file_path = Path(path)
    try:
        raw_text = read_utf8_file_strict(file_path, max_bytes=MAX_MANIFEST_BYTES)
    except ManifestLoadError as exc:
        return [f"$: load: {_scrub(str(exc))}"], None

    if _has_private_content(raw_text):
        return ["$: privacy: possible private path, credential, or PII detected in manifest file"], None

    try:
        data = parse_json_strict(raw_text, source=_safe_path_label(file_path.name, "<file>"))
    except ManifestLoadError as exc:
        return [f"$: load: {_scrub(str(exc))}"], None

    resolved_root: Path | str | None = catalog_root
    if resolved_root is None:
        try:
            start_dir: Path | None = file_path.resolve().parent
        except (OSError, ValueError, RuntimeError):
            start_dir = None
        resolved_root = find_catalog_root(start=start_dir)

    errors = validate_manifest(data, catalog_root=resolved_root)
    if errors:
        return errors, None
    asset_count = (
        len(data["assets"])
        if isinstance(data, dict) and isinstance(data.get("assets"), list)
        else None
    )
    return [], asset_count


def validate_manifest_file(
    path: Path | str, catalog_root: Path | str | None = None
) -> list[str]:
    """Validate a map manifest JSON file on disk (including raw UTF-8, size, symlink, and privacy checks)."""
    errors, _ = _validate_manifest_file_with_count(path, catalog_root=catalog_root)
    return errors


def assert_valid_manifest(data: Any, catalog_root: Path | str | None = None) -> None:
    """Raise ValueError with all structured errors if the manifest is invalid."""
    errors = validate_manifest(data, catalog_root=catalog_root)
    if errors:
        raise ValueError("Invalid map manifest:\n" + "\n".join(f"  - {e}" for e in errors))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m maps.validate",
        description="Validate v1 Provincetown map asset manifest files against schema and catalog policy.",
    )
    parser.add_argument(
        "manifests",
        nargs="+",
        help="One or more map manifest JSON file paths to validate.",
    )
    parser.add_argument(
        "--catalog-root",
        default=None,
        help="Path to the data-catalog repository root (auto-detected if omitted).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON validation results to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    results: list[dict[str, Any]] = []
    all_valid = True

    for raw_path in args.manifests:
        errors, asset_count = _validate_manifest_file_with_count(
            raw_path, catalog_root=args.catalog_root
        )
        valid = not errors
        if not valid:
            all_valid = False
        results.append(
            {
                "path": raw_path,
                "valid": valid,
                "asset_count": asset_count,
                "errors": errors,
            }
        )

    if args.as_json:
        print(
            json.dumps(
                {"valid": all_valid, "results": results},
                sort_keys=True,
                indent=2,
            )
        )
    else:
        for item in results:
            display_path = _sanitize_display_path(item["path"])
            if item["valid"]:
                count = item["asset_count"]
                suffix = f" ({count} assets)" if count is not None else ""
                print(f"OK: {display_path}{suffix}")
            else:
                print(f"INVALID: {display_path}", file=sys.stderr)
                for err in item["errors"]:
                    print(f"  - {err}", file=sys.stderr)

    return 0 if all_valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
