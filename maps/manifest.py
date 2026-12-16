"""Strict loader, serialization, schema access, and catalog parent lookup for map manifests."""

from __future__ import annotations

import errno
import functools
import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 5 * 1024 * 1024

PACKAGE_DIR = Path(__file__).resolve().parent
MANIFEST_SCHEMA_PATH = PACKAGE_DIR / "schema" / "v1" / "manifest.schema.json"
DEFAULT_CATALOG_ROOT = PACKAGE_DIR.parent

UNKNOWN_TOKENS: frozenset[str] = frozenset(
    {"", "unknown", "pending", "tbd", "n/a", "unverified", "none"}
)

# Exact parity with scripts/catalog/checks.py:181-188, assembled from
# concatenated literals so source text contains no raw private-path or PII tokens.
PRIVATE = re.compile(
    "(?i)(?:"
    + "/" + "Users/"
    + "|" + "/" + "home/"
    + "|" + "/" + "Volumes/"
    + r"|[a-z]:[\\/]+" + "Users" + r"[\\/]|\\\\[a-z0-9.-]+\\|"
    + r"(?:file|smb)://|https?://(?:localhost|127\.|10\.|192\.168\.|[^/\s]+\.internal\b)|"
    + r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:github_pat_|gh[pousr]_)[\w]{20,}|"
    + r"(?:token|password|api[_-]?key|signature)\s*[\x22']?\s*[:=]\s*[\x22']?[\w-]{6,}|"
    + r"\b\d{3}-\d{2}-\d{4}\b|[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|"
    + r"\b(?:"
    + "s" + "sn"
    + "|" + "social_security" + "_number"
    + "|" + "owner" + "_name"
    + "|" + "home" + "_phone"
    + "|" + "personal" + "_email"
    + r")\b)"
)

SAFE_DUP_KEY_RE = re.compile(r"\A[A-Za-z0-9_.-]{1,64}\Z")
SAFE_CATALOG_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]*\Z")
SAFE_CATALOG_EDITION_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]+\Z")
_UNSAFE_LABEL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")

HEIGHT_QUANTITIES: frozenset[str] = frozenset(
    {
        "elevation",
        "depth",
        "bathymetry",
        "topobathymetry",
        "topobathy",
        "water_level",
        "inundation",
        "reach",
        "flood",
        "flood_reach",
        "flood_depth",
        "wave_height",
        "sounding",
        "surge",
        "height",
        "sea_level",
        "mean_sea_level",
        "relative_sea_level",
    }
)

LENGTH_UNITS: frozenset[str] = frozenset({"m", "ft", "ftUS"})

LENGTH_UNIT_ALIASES: dict[str, str] = {
    "m": "m",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "ft": "ft",
    "foot": "ft",
    "feet": "ft",
    "ftus": "ftUS",
    "ft_us": "ftUS",
    "us_ft": "ftUS",
    "usft": "ftUS",
    "sft": "ftUS",
    "us_survey_ft": "ftUS",
    "us_survey_foot": "ftUS",
    "us_survey_feet": "ftUS",
    "survey_foot": "ftUS",
    "survey_feet": "ftUS",
    "dm": "dm",
    "decimeter": "dm",
    "decimeters": "dm",
    "decimetre": "dm",
    "decimetres": "dm",
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "centimetre": "cm",
    "centimetres": "cm",
    "mm": "mm",
    "millimeter": "mm",
    "millimeters": "mm",
    "millimetre": "mm",
    "millimetres": "mm",
    "km": "km",
    "kilometer": "km",
    "kilometers": "km",
    "kilometre": "km",
    "kilometres": "km",
    "in": "in",
    "inch": "in",
    "inches": "in",
    "yd": "yd",
    "yard": "yd",
    "yards": "yd",
    "fathom": "fathom",
    "fathoms": "fathom",
}

INTEGER_DTYPE_RANGES: dict[str, tuple[int, int]] = {
    "int8": (-128, 127),
    "uint8": (0, 255),
    "int16": (-32768, 32767),
    "uint16": (0, 65535),
    "int32": (-2147483648, 2147483647),
    "uint32": (0, 4294967295),
}


class ManifestLoadError(ValueError):
    """Raised when a manifest, schema, or catalog record file cannot be safely loaded."""


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ManifestLoadError("Duplicate JSON object key detected")
        result[key] = value
    return result


def _reject_constant(token: str) -> Any:
    raise ManifestLoadError(f"Non-finite JSON numeric constant is forbidden: {token!r}")


def _parse_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ManifestLoadError("Non-finite JSON float is forbidden")
    return value


def parse_json_strict(text: str, source: str = "<string>") -> Any:
    """Parse JSON text strictly, rejecting NUL bytes, duplicate keys, and NaN/Infinity."""
    if "\0" in text:
        raise ManifestLoadError(f"{source}: NUL byte is not allowed in JSON text")
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
            parse_float=_parse_finite_float,
        )
    except ManifestLoadError:
        raise
    except json.JSONDecodeError as exc:
        raise ManifestLoadError(
            f"{source}: invalid JSON ({exc.msg} at line {exc.lineno}, col {exc.colno})"
        ) from exc
    except RecursionError as exc:
        raise ManifestLoadError(f"{source}: JSON nesting depth exceeds safe limit") from exc
    except ValueError as exc:
        raise ManifestLoadError(f"{source}: invalid JSON value ({exc})") from exc


def _has_nul_in_path(path: Path | str) -> bool:
    return "\0" in str(path)


def _safe_path_label(name: str, fallback: str = "<file>") -> str:
    if (
        not name
        or len(name) > 128
        or _UNSAFE_LABEL_CHAR_RE.search(name) is not None
        or PRIVATE.search(name) is not None
    ):
        return fallback
    return name


def _resolve_strict_no_leak(path: Path | str) -> str:
    try:
        return os.path.realpath(path, strict=True)
    except RuntimeError as exc:
        raise ManifestLoadError("Unable to read file (Symlink loop)") from exc
    except OSError as exc:
        raise ManifestLoadError(
            f"Unable to read file ({exc.strerror or type(exc).__name__})"
        ) from exc
    except ValueError as exc:
        raise ManifestLoadError("Invalid file path") from exc


def _lstat_no_symlink(
    path: Path | str,
    label: str,
    *,
    allow_missing: bool = False,
) -> os.stat_result | None:
    try:
        st = os.lstat(path)
    except FileNotFoundError as exc:
        if allow_missing:
            return None
        raise ManifestLoadError(f"{label}: file not found") from exc
    except OSError as exc:
        raise ManifestLoadError(
            f"Unable to read file ({exc.strerror or type(exc).__name__})"
        ) from exc
    except ValueError as exc:
        raise ManifestLoadError("Invalid file path") from exc
    if stat.S_ISLNK(st.st_mode):
        raise ManifestLoadError(f"{label}: symlinks are not allowed")
    return st


def _scandir_sorted(directory: Path | str) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(directory) as it:
            return sorted(it, key=lambda entry: entry.name)
    except OSError as exc:
        raise ManifestLoadError(
            f"Unable to read file ({exc.strerror or type(exc).__name__})"
        ) from exc


def read_utf8_file_strict(path: Path | str, max_bytes: int = MAX_MANIFEST_BYTES) -> str:
    """Read a regular, non-symlink UTF-8 file up to max_bytes without NUL bytes."""
    if _has_nul_in_path(path):
        raise ManifestLoadError("Invalid path: NUL byte is not allowed")
    if isinstance(path, str) and not path.strip():
        raise ManifestLoadError("<file>: file path cannot be empty")
    file_path = Path(path)
    label = _safe_path_label(file_path.name, "<file>")
    st = _lstat_no_symlink(file_path, label)
    assert st is not None
    if not stat.S_ISREG(st.st_mode):
        raise ManifestLoadError(f"{label}: path is not a regular file")
    if st.st_size > max_bytes:
        raise ManifestLoadError(
            f"{label}: file size {st.st_size} exceeds limit of {max_bytes} bytes"
        )

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(file_path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ManifestLoadError(f"{label}: symlinks are not allowed") from exc
        raise ManifestLoadError(
            f"Unable to read file ({exc.strerror or type(exc).__name__})"
        ) from exc
    except ValueError as exc:
        raise ManifestLoadError("Invalid file path") from exc

    try:
        fd_st = os.fstat(fd)
        if not stat.S_ISREG(fd_st.st_mode):
            raise ManifestLoadError(f"{label}: path is not a regular file")
        if fd_st.st_size > max_bytes:
            raise ManifestLoadError(
                f"{label}: file size {fd_st.st_size} exceeds limit of {max_bytes} bytes"
            )
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
        raw = b"".join(chunks)
    except ManifestLoadError:
        raise
    except OSError as exc:
        raise ManifestLoadError(
            f"Unable to read file ({exc.strerror or type(exc).__name__})"
        ) from exc
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass

    if len(raw) > max_bytes:
        raise ManifestLoadError(
            f"{label}: file size {len(raw)} exceeds limit of {max_bytes} bytes"
        )
    if b"\x00" in raw:
        raise ManifestLoadError(f"{label}: NUL byte is not allowed")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestLoadError(f"{label}: invalid UTF-8 encoding ({exc.reason})") from exc


def load_json_strict(path: Path | str, max_bytes: int = MAX_MANIFEST_BYTES) -> Any:
    """Strictly load a JSON file from disk."""
    file_path = Path(path)
    label = _safe_path_label(file_path.name, "<file>")
    text = read_utf8_file_strict(file_path, max_bytes=max_bytes)
    return parse_json_strict(text, source=label)


def load_manifest_file(path: Path | str) -> dict[str, Any]:
    """Strictly load a map manifest JSON file and verify its root is a JSON object."""
    file_path = Path(path)
    label = _safe_path_label(file_path.name, "<file>")
    data = load_json_strict(file_path, max_bytes=MAX_MANIFEST_BYTES)
    if not isinstance(data, dict):
        raise ManifestLoadError(f"{label}: manifest root must be a JSON object")
    return data


def serialize_manifest(manifest: dict[str, Any]) -> str:
    """Serialize a manifest deterministically as formatted UTF-8 JSON."""
    return json.dumps(manifest, sort_keys=True, indent=2, allow_nan=False) + "\n"


@functools.lru_cache(maxsize=4)
def _load_schema_cached(resolved_path: Path) -> dict[str, Any]:
    data = load_json_strict(resolved_path, max_bytes=MAX_MANIFEST_BYTES)
    if not isinstance(data, dict):
        label = _safe_path_label(resolved_path.name, "<file>")
        raise ManifestLoadError(f"{label}: schema root must be a JSON object")
    return data


def load_schema(schema_path: Path | str = MANIFEST_SCHEMA_PATH) -> dict[str, Any]:
    """Load the map manifest JSON Schema (cached by resolved path)."""
    if _has_nul_in_path(schema_path):
        raise ManifestLoadError("Invalid path: NUL byte is not allowed")
    if isinstance(schema_path, str) and not schema_path.strip():
        raise ManifestLoadError("<file>: file path cannot be empty")
    file_path = Path(schema_path)
    label = _safe_path_label(file_path.name, "<file>")
    st = _lstat_no_symlink(file_path, label)
    assert st is not None
    if not stat.S_ISREG(st.st_mode):
        raise ManifestLoadError(f"{label}: path is not a regular file")
    resolved = Path(_resolve_strict_no_leak(file_path))
    return _load_schema_cached(resolved)


def _is_full_catalog_root(directory: Path) -> bool:
    if _has_nul_in_path(directory):
        return False
    try:
        return (directory / "products").is_dir() and (
            directory / "schemas" / "v1" / "record.schema.json"
        ).is_file()
    except (OSError, ValueError, RuntimeError):
        return False


def _is_catalog_root(directory: Path) -> bool:
    if _has_nul_in_path(directory):
        return False
    try:
        return (directory / "products").is_dir() or (
            directory / "releases" / "v1" / "index.json"
        ).is_file()
    except (OSError, ValueError, RuntimeError):
        return False


def find_catalog_root(start: Path | str | None = None) -> Path | None:
    """Locate the enclosing data-catalog root directory, if present."""
    seeds: list[Path] = []
    if start is not None and not _has_nul_in_path(start):
        try:
            resolved = Path(start).resolve()
            seeds.append(resolved if resolved.is_dir() else resolved.parent)
        except (OSError, ValueError, RuntimeError):
            pass
    try:
        seeds.append(Path.cwd().resolve())
    except (OSError, ValueError, RuntimeError):
        pass
    try:
        seeds.append(DEFAULT_CATALOG_ROOT.resolve())
    except (OSError, ValueError, RuntimeError):
        pass

    for seed in seeds:
        ancestors = (seed, *seed.parents)
        for directory in ancestors:
            if _is_full_catalog_root(directory):
                return directory
        for directory in ancestors:
            if _is_catalog_root(directory):
                return directory
    return None


def _format_duplicate_catalog_record_error(source: str, rec_id: str, rec_edition: str) -> str:
    if (
        len(rec_id) <= 128
        and SAFE_CATALOG_ID_RE.fullmatch(rec_id) is not None
        and PRIVATE.search(rec_id) is None
        and len(rec_edition) <= 64
        and SAFE_CATALOG_EDITION_RE.fullmatch(rec_edition) is not None
    ):
        return f"{source}: duplicate catalog record {rec_id}@{rec_edition}"
    return f"{source}: duplicate catalog record"


def load_catalog_records(catalog_root: Path | str) -> dict[tuple[str, str], dict[str, Any]]:
    """Index catalog records by (id, edition) from products/ or releases/v1/index.json.

    Never falls back to another directory if the provided catalog_root is missing or invalid.
    """
    if _has_nul_in_path(catalog_root):
        raise ManifestLoadError("Invalid path: NUL byte is not allowed")
    if isinstance(catalog_root, str) and not catalog_root.strip():
        raise ManifestLoadError("Catalog root path cannot be empty or whitespace")
    root = Path(catalog_root)
    root_label = _safe_path_label(root.name, "<catalog_root>")
    try:
        root_st = os.lstat(root)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise ManifestLoadError(f"Catalog root is not a directory: {root_label}") from exc
    except OSError as exc:
        raise ManifestLoadError(
            f"Unable to read file ({exc.strerror or type(exc).__name__})"
        ) from exc
    except ValueError as exc:
        raise ManifestLoadError("Invalid path: NUL byte is not allowed") from exc
    if stat.S_ISLNK(root_st.st_mode):
        raise ManifestLoadError(f"{root_label}: symlinks are not allowed")
    if not stat.S_ISDIR(root_st.st_mode):
        raise ManifestLoadError(f"Catalog root is not a directory: {root_label}")

    root_resolved = _resolve_strict_no_leak(root)
    root_prefix = root_resolved if root_resolved.endswith(os.sep) else root_resolved + os.sep

    products_dir = os.path.join(root, "products")
    products_st = _lstat_no_symlink(products_dir, "products", allow_missing=True)
    if products_st is not None and stat.S_ISDIR(products_st.st_mode):
        records: dict[tuple[str, str], dict[str, Any]] = {}
        for tool_entry in _scandir_sorted(products_dir):
            tool_label = _safe_path_label(tool_entry.name, "<product>")
            tool_path = tool_entry.path
            tool_st = _lstat_no_symlink(tool_path, f"products/{tool_label}")
            assert tool_st is not None
            if not stat.S_ISDIR(tool_st.st_mode):
                continue
            _scandir_sorted(tool_path)
            records_dir = os.path.join(tool_path, "records")
            records_st = _lstat_no_symlink(
                records_dir, f"products/{tool_label}/records", allow_missing=True
            )
            if records_st is None or not stat.S_ISDIR(records_st.st_mode):
                continue
            for rec_dir_entry in _scandir_sorted(records_dir):
                rec_label = _safe_path_label(rec_dir_entry.name, "<record>")
                rec_dir_path = rec_dir_entry.path
                rec_dir_st = _lstat_no_symlink(
                    rec_dir_path, f"products/{tool_label}/records/{rec_label}"
                )
                assert rec_dir_st is not None
                if not stat.S_ISDIR(rec_dir_st.st_mode):
                    continue
                for leaf_entry in _scandir_sorted(rec_dir_path):
                    if not leaf_entry.name.endswith(".json"):
                        continue
                    leaf_label = _safe_path_label(leaf_entry.name, "<file>")
                    rel_label = f"{tool_label}/records/{rec_label}/{leaf_label}"
                    leaf_path = leaf_entry.path
                    leaf_st = _lstat_no_symlink(leaf_path, rel_label)
                    assert leaf_st is not None
                    if not stat.S_ISREG(leaf_st.st_mode):
                        continue
                    leaf_resolved = _resolve_strict_no_leak(leaf_path)
                    if not leaf_resolved.startswith(root_prefix):
                        raise ManifestLoadError(f"{rel_label}: path escapes catalog root")
                    record = load_json_strict(leaf_path)
                    if not isinstance(record, dict):
                        raise ManifestLoadError(f"{rel_label}: catalog record must be a JSON object")
                    rec_id = record.get("id")
                    rec_edition = record.get("edition")
                    if not isinstance(rec_id, str) or not isinstance(rec_edition, str):
                        raise ManifestLoadError(
                            f"{rel_label}: catalog record missing string id/edition"
                        )
                    key = (rec_id, rec_edition)
                    if key in records:
                        raise ManifestLoadError(
                            _format_duplicate_catalog_record_error(rel_label, rec_id, rec_edition)
                        )
                    records[key] = record
        return records

    releases_dir = os.path.join(root, "releases")
    releases_st = _lstat_no_symlink(releases_dir, "releases", allow_missing=True)
    if releases_st is not None and stat.S_ISDIR(releases_st.st_mode):
        _scandir_sorted(releases_dir)
        releases_v1 = os.path.join(releases_dir, "v1")
        releases_v1_st = _lstat_no_symlink(releases_v1, "releases/v1", allow_missing=True)
        if releases_v1_st is not None and stat.S_ISDIR(releases_v1_st.st_mode):
            _scandir_sorted(releases_v1)
            release_index = os.path.join(releases_v1, "index.json")
            index_st = _lstat_no_symlink(
                release_index, "releases/v1/index.json", allow_missing=True
            )
            if index_st is not None and stat.S_ISREG(index_st.st_mode):
                index_resolved = _resolve_strict_no_leak(release_index)
                if not index_resolved.startswith(root_prefix):
                    raise ManifestLoadError("releases/v1/index.json: path escapes catalog root")
                payload = load_json_strict(release_index)
                if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
                    raise ManifestLoadError(
                        "releases/v1/index.json: invalid release index format"
                    )
                records = {}
                for idx, record in enumerate(payload["records"]):
                    if not isinstance(record, dict):
                        raise ManifestLoadError(
                            f"releases/v1/index.json: records[{idx}] is not an object"
                        )
                    rec_id = record.get("id")
                    rec_edition = record.get("edition")
                    if not isinstance(rec_id, str) or not isinstance(rec_edition, str):
                        raise ManifestLoadError(
                            f"releases/v1/index.json: records[{idx}] missing id/edition"
                        )
                    key = (rec_id, rec_edition)
                    if key in records:
                        raise ManifestLoadError(
                            _format_duplicate_catalog_record_error(
                                "releases/v1/index.json", rec_id, rec_edition
                            )
                        )
                    records[key] = record
                return records

    raise ManifestLoadError(
        f"Catalog root contains neither products/ nor releases/v1/index.json: {root_label}"
    )


def iter_assets(manifest: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield asset descriptor dicts from a manifest."""
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        return
    for asset in assets:
        if isinstance(asset, dict):
            yield asset


def get_asset(manifest: dict[str, Any], asset_id: str) -> dict[str, Any] | None:
    """Return the first asset matching asset_id, or None if not present."""
    for asset in iter_assets(manifest):
        if asset.get("id") == asset_id:
            return asset
    return None
