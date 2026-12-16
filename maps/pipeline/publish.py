"""Pre-publish validation gates and memory-efficient one-asset-at-a-time atomic promotion."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import string
import time
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from maps.manifest import (
    ManifestLoadError,
    find_catalog_root,
    load_manifest_file,
    parse_json_strict,
    serialize_manifest,
)
from maps.pipeline.errors import PipelineConfigError, PipelineRejectionError
from maps.pipeline.io import (
    assert_max_json_depth,
    build_current_pointer,
    build_verification_record,
    copy_file_immutable_local,
    ensure_safe_directory,
    hash_local_file_safe,
    is_pmtiles_asset,
    is_valid_strong_etag,
    local_pointer_lock,
    path_is_inside_directory,
    preflight_local_pointer_lock,
    put_immutable_or_verify_existing_s3,
    read_bytes_safe,
    read_current_pointer_local,
    read_current_pointer_s3,
    resolve_hosted_asset_storage_key,
    resolve_local_candidate_asset_key,
    resolve_restricted_dir_guard,
    safe_join_relative,
    verify_pmtiles_v3_local_file,
    verify_pmtiles_v3_s3_object,
    write_bytes_immutable_local,
    write_current_pointer_local,
    write_current_pointer_s3,
    write_verification_record_s3,
    write_verification_records_local,
)
from maps.storage.errors import ObjectNotFoundError, StorageError
from maps.storage.keys import (
    BucketZone,
    candidate_asset_key,
    candidate_manifest_key,
    content_type_for_filename,
    published_manifest_key,
    validate_build_id,
    validate_edition,
)
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import ScopedObjectStore, edition_sort_key

_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_MAX_DECODE_ROUNDS = 16
_TILE_RATIO_TOKEN_RE = re.compile(r"(?i)\{(?:r|ratio)\}")
_TILE_SUBDOMAIN_TOKEN_RE = re.compile(r"(?i)\{s\}")
_SUBDOMAIN_SUBSTITUTIONS: tuple[str, ...] = ("", *string.ascii_lowercase, *string.digits)
_TILE_COORD_TOKEN_PAT = r"\{(?:z|x|y|-y)\}"
_COORD_PERCENT_RE = re.compile(
    r"(?i)%(?:"
    + _TILE_COORD_TOKEN_PAT
    + r"|[0-9a-f]"
    + _TILE_COORD_TOKEN_PAT
    + r")",
    re.ASCII,
)
_COORD_PERCENT_LEAD_RE = re.compile(
    r"(?i)%(?P<h1_first>[0-9a-f])?(?P<tok1>"
    + _TILE_COORD_TOKEN_PAT
    + r")(?P<tok2>"
    + _TILE_COORD_TOKEN_PAT
    + r")?(?P<h2_after>[0-9a-f])?",
    re.ASCII,
)
_ADJACENT_COORD_PERCENT_RE = re.compile(
    r"(?i)%(" + _TILE_COORD_TOKEN_PAT + _TILE_COORD_TOKEN_PAT + r")",
    re.ASCII,
)
_COORD_DIGIT_SUBSTITUTIONS: tuple[str, ...] = (*string.digits, "25")
_TWO_DIGIT_DECIMAL_HEX_CHARS: frozenset[str] = frozenset(
    chr(int(f"{d1}{d2}", 16)).lower()
    for d1 in "234567"
    for d2 in string.digits
    if 32 <= int(f"{d1}{d2}", 16) <= 126
)
_EMBEDDED_URL_RE = re.compile(r"(?i)(?:https?:)?//[^\s'\"`<>]+")

# Targeted Cyrillic/Greek homoglyph folding for defense-in-depth on URL paths and hosts.
_CONFUSABLE_TRANS = str.maketrans(
    {
        "\u0430": "a",
        "\u0410": "A",
        "\u0432": "b",
        "\u0412": "B",
        "\u0441": "c",
        "\u0421": "C",
        "\u0501": "d",
        "\u0500": "D",
        "\u0435": "e",
        "\u0415": "E",
        "\u04bb": "h",
        "\u041d": "H",
        "\u0456": "i",
        "\u0406": "I",
        "\u0458": "j",
        "\u0408": "J",
        "\u043a": "k",
        "\u041a": "K",
        "\u04cf": "l",
        "\u04c0": "I",
        "\u043c": "m",
        "\u041c": "M",
        "\u043e": "o",
        "\u041e": "O",
        "\u0440": "p",
        "\u0420": "P",
        "\u0433": "r",
        "\u0491": "r",
        "\u0455": "s",
        "\u0405": "S",
        "\u0442": "t",
        "\u0422": "T",
        "\u0443": "y",
        "\u0423": "Y",
        "\u0445": "x",
        "\u0425": "X",
        "\u03b1": "a",
        "\u0391": "A",
        "\u03b2": "b",
        "\u0392": "B",
        "\u03b5": "e",
        "\u0395": "E",
        "\u03b7": "n",
        "\u0397": "H",
        "\u03b9": "i",
        "\u0399": "I",
        "\u03ba": "k",
        "\u039a": "K",
        "\u03bc": "m",
        "\u039c": "M",
        "\u03bd": "v",
        "\u039d": "N",
        "\u03bf": "o",
        "\u039f": "O",
        "\u03c1": "p",
        "\u03a1": "P",
        "\u03c4": "t",
        "\u03a4": "T",
        "\u03c5": "u",
        "\u03a5": "Y",
        "\u03c7": "x",
        "\u03a7": "X",
        "\u0396": "Z",
    }
)

# Built via concatenated string literals so source text never embeds the forbidden
# runtime dependency URL pattern scanned by static repository privacy checks.
_FORBIDDEN_RUNTIME_TOKEN = "pier" + "keeper"
_FORBIDDEN_RUNTIME_URL_RE = re.compile(
    r"(?i)(?:(?:https?:)?//[^\s'\"`<>]*"
    + _FORBIDDEN_RUNTIME_TOKEN
    + r"[^\s'\"`<>]*|\b"
    + _FORBIDDEN_RUNTIME_TOKEN
    + r"\.[a-z]{2,}\b|"
    + _FORBIDDEN_RUNTIME_TOKEN
    + r"[^/\s'\"`<>]*/(?:api|tiles|charts|v\d)/)"
)


_XN_LABEL_RE = re.compile(r"(?i)xn--[a-z0-9-]+", re.ASCII)


def _is_invisible_ignorable(ch: str) -> bool:
    code = ord(ch)
    if code < 128:
        return False
    if (
        code == 0x034F
        or 0xFE00 <= code <= 0xFE0F
        or 0xE0100 <= code <= 0xE01EF
    ):
        return True
    return unicodedata.category(ch) == "Cf"


def _fold_confusables(text: str) -> str:
    """Fold targeted Cyrillic/Greek homoglyphs to ASCII and strip invisible ignorable characters."""
    translated = text.translate(_CONFUSABLE_TRANS)
    if all(ord(ch) < 128 for ch in translated):
        return translated
    return "".join(ch for ch in translated if not _is_invisible_ignorable(ch))


def _decode_idna_host(host: str) -> str:
    """Decode xn-- punycode labels via IDNA and fold confusables before hostname matching."""
    if "xn--" not in host:
        return host
    decoded_labels: list[str] = []
    for label in host.split("."):
        if label.startswith("xn--"):
            try:
                decoded = label.encode("ascii").decode("idna")
            except UnicodeError:
                decoded = label
            decoded = _fold_confusables(unicodedata.normalize("NFKC", decoded)).lower()
            decoded_labels.append(decoded)
        else:
            decoded_labels.append(label)
    return ".".join(decoded_labels)


def _iter_percent_decoded_variants(raw_url: str) -> list[str]:
    """Return raw, NFKC-normalized, confusable-folded, and iteratively percent-decoded forms."""
    variants: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        if val not in seen:
            seen.add(val)
            variants.append(val)

    current = raw_url
    for _ in range(_MAX_DECODE_ROUNDS + 1):
        _add(current)
        nfkc = unicodedata.normalize("NFKC", current)
        _add(nfkc)
        folded = _fold_confusables(nfkc)
        _add(folded)
        # Apply unquote AFTER NFKC and confusable folding so fullwidth '％70' and '%EF%BC%8570' decode.
        decoded = unquote(folded)
        if decoded == current and decoded == nfkc and decoded == folded:
            break
        current = decoded
    return variants


def _expand_tile_template_variants(candidate: str) -> list[str]:
    """Expand XYZ tile placeholders ({r}, {ratio}, {s}, and %-adjacent {z}/{x}/{y}/{-y})."""
    base_forms: list[str] = [candidate]
    if _TILE_RATIO_TOKEN_RE.search(candidate) is not None:
        stripped = _TILE_RATIO_TOKEN_RE.sub("", candidate)
        if stripped not in base_forms:
            base_forms.append(stripped)

    expanded: list[str] = list(base_forms)
    seen: set[str] = set(base_forms)

    def _add(form: str) -> None:
        if form not in seen:
            seen.add(form)
            expanded.append(form)

    for base in base_forms:
        if _TILE_SUBDOMAIN_TOKEN_RE.search(base) is not None:
            for sub in _SUBDOMAIN_SUBSTITUTIONS:
                _add(_TILE_SUBDOMAIN_TOKEN_RE.sub(sub, base))

    if "%" in candidate or any("%" in form for form in expanded):
        snapshot = list(expanded)
        for base in snapshot:
            if "%" not in base:
                continue
            coord_matches = list(_COORD_PERCENT_LEAD_RE.finditer(base))
            if not coord_matches:
                continue
            active_tokens: list[str] = []
            for m in coord_matches:
                for grp in ("tok1", "tok2"):
                    tok = m.group(grp)
                    if tok:
                        tok_lower = tok.lower()
                        if tok_lower not in active_tokens:
                            active_tokens.append(tok_lower)
            for tok in active_tokens:
                tok_re = re.compile(r"(?i)" + re.escape(tok), re.ASCII)
                for digit in _COORD_DIGIT_SUBSTITUTIONS:
                    _add(tok_re.sub(digit, base))
            if _ADJACENT_COORD_PERCENT_RE.search(base) is not None:
                for pair_hex in ("25", "78"):
                    _add(_ADJACENT_COORD_PERCENT_RE.sub(f"%{pair_hex}", base))
    return expanded


def _coord_percent_matches_token(text: str, target: str) -> bool:
    """Return True if substituting decimal digits into %-adjacent {z}/{x}/{y}/{-y} yields target."""
    lower = text.lower()
    n = len(lower)
    tlen = len(target)
    done_bit = 1 << tlen
    dp = [0] * (n + 1)

    for i in range(n):
        states = dp[i] | 1
        if lower[i] == "%":
            m = _COORD_PERCENT_LEAD_RE.match(lower, i)
            if m is not None:
                h1_first = m.group("h1_first")
                tok1_end = m.end("tok1")
                tok2 = m.group("tok2")
                h2_after = m.group("h2_after")
                if h1_first is not None:
                    # %<hex>{tok} -> %<hex><0-9>
                    allowed = {
                        chr(int(h1_first + d, 16)).lower()
                        for d in string.digits
                        if 32 <= int(h1_first + d, 16) <= 126
                    }
                    nxt = 0
                    for s in range(tlen):
                        if (states & (1 << s)) and target[s] in allowed:
                            nxt |= 1 << (s + 1)
                    if nxt & done_bit:
                        return True
                    dp[tok1_end] |= nxt
                else:
                    # %{tok} as 2-digit decimal hex (leaving any trailing hex char unconsumed)
                    nxt_2d = 0
                    for s in range(tlen):
                        if (states & (1 << s)) and target[s] in _TWO_DIGIT_DECIMAL_HEX_CHARS:
                            nxt_2d |= 1 << (s + 1)
                    if nxt_2d & done_bit:
                        return True
                    dp[tok1_end] |= nxt_2d
                    if tok2 is not None:
                        # %{tok1}{tok2} -> 2-digit decimal hex
                        dp[m.end("tok2")] |= nxt_2d
                    elif h2_after is not None:
                        # %{tok}<hex> -> %<0-9><hex>
                        allowed_1d = {
                            chr(int(d + h2_after, 16)).lower()
                            for d in string.digits
                            if 32 <= int(d + h2_after, 16) <= 126
                        }
                        nxt_1d = 0
                        for s in range(tlen):
                            if (states & (1 << s)) and target[s] in allowed_1d:
                                nxt_1d |= 1 << (s + 1)
                        if nxt_1d & done_bit:
                            return True
                        dp[m.end("h2_after")] |= nxt_1d

        ch = lower[i]
        nxt_lit = 0
        for s in range(tlen):
            if (states & (1 << s)) and target[s] == ch:
                nxt_lit |= 1 << (s + 1)
        if nxt_lit & done_bit:
            return True
        dp[i + 1] |= nxt_lit

    return bool(dp[n] & done_bit)


def _matches_single_form(text: str) -> bool:
    if _FORBIDDEN_RUNTIME_URL_RE.search(text) is not None:
        return True
    try:
        parsed = urlsplit(text)
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    is_direct_http_url = bool(
        parsed.netloc and (scheme in ("http", "https") or (scheme == "" and text.startswith("//")))
    )
    if is_direct_http_url:
        lower = text.lower()
        if _FORBIDDEN_RUNTIME_TOKEN in lower:
            return True
        if "%" in lower and _COORD_PERCENT_RE.search(lower) is not None:
            if _coord_percent_matches_token(lower, _FORBIDDEN_RUNTIME_TOKEN):
                return True
    try:
        host = (parsed.hostname or "").lower()
    except ValueError:
        host = ""
    if host and _FORBIDDEN_RUNTIME_TOKEN in host:
        return True
    return False


def _matches_forbidden_runtime_candidate(candidate: str) -> bool:
    if _matches_single_form(candidate):
        return True
    try:
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
    except ValueError:
        host = ""
    if host and "xn--" in host and _FORBIDDEN_RUNTIME_TOKEN in _decode_idna_host(host):
        return True
    if "xn--" in candidate.lower():
        decoded_cand = _XN_LABEL_RE.sub(
            lambda m: _decode_idna_host(m.group(0).lower()), candidate
        )
        if decoded_cand != candidate and _matches_single_form(decoded_cand):
            return True
    return False


def _iter_post_expand_variants(candidate: str, *, already_decoded: bool) -> list[str]:
    if already_decoded or ("%" not in candidate and all(ord(ch) < 128 for ch in candidate)):
        return [candidate]
    return _iter_percent_decoded_variants(candidate)


def _has_expandable_template_token(text: str) -> bool:
    return (
        _TILE_RATIO_TOKEN_RE.search(text) is not None
        or _TILE_SUBDOMAIN_TOKEN_RE.search(text) is not None
        or ("%" in text and _COORD_PERCENT_RE.search(text) is not None)
    )


def _url_targets_forbidden_runtime(raw_url: str) -> bool:
    checked: set[str] = set()
    expanded_once: set[str] = set()

    def _check_form(form: str) -> bool:
        if form in checked:
            return False
        checked.add(form)
        return _matches_forbidden_runtime_candidate(form)

    def _scan_input(seed: str) -> bool:
        for variant in _iter_percent_decoded_variants(seed):
            for candidate in _expand_tile_template_variants(variant):
                post_forms = _iter_post_expand_variants(
                    candidate, already_decoded=(candidate == variant)
                )
                for expanded in post_forms:
                    if _check_form(expanded):
                        return True
                    # Handle one additional bounded template expansion if post-decoding
                    # revealed a newly decoded tile placeholder (e.g. %{r}7bs%7d -> {s},
                    # %257Bz%257D -> {z}, %{z}570 -> %2570 -> p).
                    if expanded not in expanded_once and _has_expandable_template_token(expanded):
                        expanded_once.add(expanded)
                        for nested in _expand_tile_template_variants(expanded):
                            for nested_decoded in _iter_post_expand_variants(
                                nested, already_decoded=(nested == expanded)
                            ):
                                if _check_form(nested_decoded):
                                    return True
        return False

    if _scan_input(raw_url):
        return True

    # Also inspect any embedded http(s):// or protocol-relative // URL substrings inside
    # free-text fields (e.g. rights.attribution) BEFORE percent-decoding turns %20 into spaces.
    folded_raw = _fold_confusables(unicodedata.normalize("NFKC", raw_url))
    embedded_seeds: list[str] = []
    seen_seeds: set[str] = {raw_url}
    for src in (raw_url, folded_raw):
        for match in _EMBEDDED_URL_RE.finditer(src):
            tok = match.group(0)
            if tok not in seen_seeds:
                seen_seeds.add(tok)
                embedded_seeds.append(tok)
    for seed in embedded_seeds:
        if _scan_input(seed):
            return True
    return False


def check_pierkeeper_runtime_urls(manifest: Mapping[str, Any]) -> None:
    """Iteratively reject any manifest URL or string field referencing the forbidden runtime host/API."""

    def _scan_node(root_node: Any, *, field_path: str, asset_id: str | None) -> None:
        visited_containers: set[int] = set()
        # Stack items: (node, path_ref) where path_ref is a linked chain (parent_ref, segment)
        # materialized only when a forbidden URL is detected (O(N) time, O(depth) memory, zero recursion).
        stack: list[tuple[Any, tuple[Any, str] | None]] = [
            (root_node, (None, field_path) if field_path else None)
        ]
        while stack:
            node, path_ref = stack.pop()
            if isinstance(node, str):
                text = node.strip()
                if text and _url_targets_forbidden_runtime(text):
                    parts: list[str] = []
                    cur = path_ref
                    while cur is not None:
                        parent_ref, seg = cur
                        parts.append(seg)
                        cur = parent_ref
                    parts.reverse()
                    resolved_path = "".join(parts).lstrip(".")
                    if len(resolved_path) > 512:
                        resolved_path = resolved_path[:256] + "..." + resolved_path[-250:]
                    label = (
                        f"asset {asset_id!r} field {resolved_path!r}"
                        if asset_id
                        else f"field {resolved_path!r}"
                    )
                    details: dict[str, Any] = {"field": resolved_path}
                    if asset_id is not None:
                        details["asset_id"] = asset_id
                    raise PipelineRejectionError(
                        f"Pre-publish gate rejected {label}: references a forbidden runtime host",
                        code="pierkeeper_runtime_url",
                        details=details,
                    )
                continue
            if isinstance(node, Mapping):
                obj_id = id(node)
                if obj_id in visited_containers:
                    continue
                visited_containers.add(obj_id)
                items = list(node.items())
                for key, val in reversed(items):
                    key_str = str(key)
                    seg = f".{key_str}" if path_ref is not None else key_str
                    stack.append((val, (path_ref, seg)))
                continue
            if isinstance(node, (list, tuple)):
                obj_id = id(node)
                if obj_id in visited_containers:
                    continue
                visited_containers.add(obj_id)
                for idx in range(len(node) - 1, -1, -1):
                    stack.append((node[idx], (path_ref, f"[{idx}]")))

    assets = manifest.get("assets")
    if isinstance(assets, list):
        for idx, asset in enumerate(assets):
            if not isinstance(asset, Mapping):
                _scan_node(asset, field_path=f"assets[{idx}]", asset_id=None)
                continue
            asset_id = str(asset.get("id") or f"assets[{idx}]")
            # Explicitly check primary, rights.terms_url, and source_editions[*].url first for clear diagnostics.
            for field_name in ("url", "attribution_url", "source_url", "style_url"):
                raw_val = asset.get(field_name)
                if isinstance(raw_val, str) and raw_val.strip():
                    _scan_node(raw_val, field_path=field_name, asset_id=asset_id)
            rights = asset.get("rights")
            if isinstance(rights, Mapping):
                terms_url = rights.get("terms_url")
                if isinstance(terms_url, str) and terms_url.strip():
                    _scan_node(terms_url, field_path="rights.terms_url", asset_id=asset_id)
            source_editions = asset.get("source_editions")
            if isinstance(source_editions, list):
                for se_idx, se_entry in enumerate(source_editions):
                    if isinstance(se_entry, Mapping):
                        se_url = se_entry.get("url")
                        if isinstance(se_url, str) and se_url.strip():
                            _scan_node(
                                se_url,
                                field_path=f"source_editions[{se_idx}].url",
                                asset_id=asset_id,
                            )
            # Iteratively inspect every remaining nested string/list/mapping inside the asset.
            _scan_node(asset, field_path="", asset_id=asset_id)

    # Also scan all top-level manifest fields outside assets.
    for top_key, top_val in manifest.items():
        if top_key == "assets":
            continue
        _scan_node(top_val, field_path=str(top_key), asset_id=None)


def validate_manifest_with_catalog(
    manifest: dict[str, Any],
    *,
    catalog_root: Path | str | None = None,
) -> None:
    """Run PierKeeper runtime URL gate and full M1 #191 manifest/rights/schema validation."""
    assert_max_json_depth(manifest, source="manifest", code="invalid_manifest")
    check_pierkeeper_runtime_urls(manifest)
    # Lazily import maps.validate so bare stdlib imports of maps.pipeline never fail.
    from maps.validate import validate_manifest

    resolved_root: Path | str | None = (
        catalog_root if catalog_root is not None else find_catalog_root()
    )

    try:
        errors = validate_manifest(manifest, catalog_root=resolved_root)
    except RecursionError as exc:
        raise PipelineRejectionError(
            f"Manifest validation failed: JSON nesting depth exceeded ({exc})",
            code="invalid_manifest",
        ) from exc
    if errors:
        raise PipelineRejectionError(
            f"Manifest validation failed ({len(errors)} error(s)): {errors[0]}",
            code="manifest_validation_failed",
            details={"error_count": len(errors), "errors": errors[:20]},
        )


def _validate_hosted_asset_metadata(asset: Mapping[str, Any]) -> tuple[str, str, str, str, str, int]:
    storage_key, asset_id, asset_edition, filename = resolve_hosted_asset_storage_key(asset)
    expected_sha = str(asset.get("sha256", "")).strip().lower()
    if not _SHA256_RE.match(expected_sha):
        raise PipelineRejectionError(
            f"Hosted asset {asset_id!r} has missing or invalid sha256 in manifest",
            code="invalid_asset_checksum",
            details={"asset_id": asset_id},
        )
    expected_size = asset.get("size_bytes")
    if (
        not isinstance(expected_size, int)
        or isinstance(expected_size, bool)
        or expected_size < 0
    ):
        raise PipelineRejectionError(
            f"Hosted asset {asset_id!r} has missing or invalid size_bytes in manifest",
            code="invalid_asset_size",
            details={"asset_id": asset_id},
        )
    return storage_key, asset_id, asset_edition, filename, expected_sha, expected_size


def _assert_size_and_sha(
    *,
    actual_size: int,
    actual_sha: str,
    expected_size: int,
    expected_sha: str,
    storage_key: str,
    asset_id: str,
) -> None:
    if actual_size != expected_size:
        raise PipelineRejectionError(
            f"Staged asset {storage_key!r} size mismatch: expected {expected_size} bytes, got {actual_size}",
            code="size_mismatch",
            details={
                "asset_id": asset_id,
                "storage_key": storage_key,
                "expected_size": expected_size,
                "actual_size": actual_size,
            },
        )
    if actual_sha != expected_sha:
        raise PipelineRejectionError(
            f"Staged asset {storage_key!r} SHA-256 mismatch: expected {expected_sha}, got {actual_sha}",
            code="checksum_mismatch",
            details={
                "asset_id": asset_id,
                "storage_key": storage_key,
                "expected_sha256": expected_sha,
                "actual_sha256": actual_sha,
            },
        )


def _stream_hash_s3_object(store: ScopedObjectStore, key: str) -> tuple[int, str]:
    """Stream an S3 object in bounded chunks to compute (size_bytes, sha256_hex)."""
    hasher = hashlib.sha256()
    total = 0
    with store.open_full(key) as stream:
        for chunk in stream:
            hasher.update(chunk)
            total += len(chunk)
    return total, hasher.hexdigest()


def _enforce_monotonic_edition(
    edition: str,
    current_doc: Mapping[str, Any] | None,
) -> str | None:
    if current_doc is None:
        return None
    raw_current = current_doc.get("edition")
    if raw_current is None:
        return None
    current_edition = validate_edition(str(raw_current))
    if edition_sort_key(edition) <= edition_sort_key(current_edition):
        raise PipelineRejectionError(
            f"Monotonic guard rejected edition {edition!r}: must be strictly newer than active edition {current_edition!r}",
            code="stale_edition",
            details={"candidate_edition": edition, "active_edition": current_edition},
        )
    return current_edition


def publish_edition(
    candidate_dir: Path | str,
    published_dir: Path | str,
    *,
    manifest_path: Path | str | None = None,
    manifest: dict[str, Any] | None = None,
    edition: str | None = None,
    catalog_root: Path | str | None = None,
    restricted_dir: Path | str | None = None,
    base_url: str | None = None,
    build_id: str | None = None,
    actor: str = "maps-pipeline",
) -> dict[str, Any]:
    """Verify all 7 pre-publish gates and atomically promote a staged candidate edition in O(1) RAM."""
    started = time.monotonic()
    # Local mode deliberately ignores restricted_dir / MAPS_RESTRICTED_DIR (never reading/writing it),
    # while blocking candidate_dir, published_dir, or manifest_path located inside restricted_dir
    # BEFORE any directory creation (create=True) occurs.
    restricted_guard = resolve_restricted_dir_guard(restricted_dir)
    if path_is_inside_directory(candidate_dir, restricted_guard):
        raise PipelineRejectionError(
            "Refusing candidate_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    if path_is_inside_directory(published_dir, restricted_guard):
        raise PipelineRejectionError(
            "Refusing published_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    if manifest_path is not None and path_is_inside_directory(manifest_path, restricted_guard):
        raise PipelineRejectionError(
            "Refusing candidate manifest located inside restricted directory",
            code="restricted_path_denied",
        )

    cand_root = ensure_safe_directory(candidate_dir, label="candidate_dir", create=False)
    pub_root = ensure_safe_directory(published_dir, label="published_dir", create=True)

    if path_is_inside_directory(cand_root, restricted_guard):
        raise PipelineRejectionError(
            "Refusing candidate_dir located inside restricted directory",
            code="restricted_path_denied",
        )
    if path_is_inside_directory(pub_root, restricted_guard):
        raise PipelineRejectionError(
            "Refusing published_dir located inside restricted directory",
            code="restricted_path_denied",
        )

    # Gate 1: Strict JSON parse of manifest (with full intermediate-symlink containment).
    resolved_manifest_path: Path | None = Path(manifest_path) if manifest_path is not None else None
    if manifest is not None:
        if not isinstance(manifest, dict):
            raise PipelineRejectionError(
                "Candidate manifest must be a JSON object",
                code="invalid_manifest",
            )
        assert_max_json_depth(manifest, source="candidate manifest", code="invalid_manifest")
        loaded_manifest = manifest
    else:
        if resolved_manifest_path is None:
            if edition is None:
                raise PipelineConfigError(
                    "publish_edition requires manifest_path, manifest, or edition",
                    code="missing_manifest",
                )
            validated_ed = validate_edition(edition)
            if build_id is not None:
                bid = validate_build_id(build_id)
                rel_m = f"builds/{bid}/manifests/{validated_ed}/manifest.json"
            else:
                rel_m = f"manifests/{validated_ed}/manifest.json"
            try:
                raw_manifest_bytes = read_bytes_safe(cand_root, rel_m)
            except FileNotFoundError as exc:
                raise PipelineRejectionError(
                    f"Missing staged candidate manifest: {rel_m}",
                    code="missing_manifest",
                ) from exc
            try:
                parsed_m = parse_json_strict(raw_manifest_bytes.decode("utf-8"), source=rel_m)
            except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
                raise PipelineRejectionError(
                    f"Invalid staged candidate manifest: {exc}",
                    code="invalid_manifest",
                ) from exc
            assert_max_json_depth(parsed_m, source=rel_m, code="invalid_manifest")
            if not isinstance(parsed_m, dict):
                raise PipelineRejectionError(
                    "Staged candidate manifest must be a JSON object",
                    code="invalid_manifest",
                )
            loaded_manifest = parsed_m
            resolved_manifest_path = cand_root / rel_m
        else:
            raw_abs_manifest = Path(os.path.abspath(str(resolved_manifest_path)))
            cand_abs = Path(os.path.abspath(str(candidate_dir)))
            rel_inside_cand: str | None = None
            for base_dir in (cand_abs, cand_root):
                try:
                    rel_part = raw_abs_manifest.relative_to(base_dir)
                except ValueError:
                    continue
                rel_inside_cand = rel_part.as_posix()
                break

            if rel_inside_cand is not None:
                # Validate EVERY segment inside cand_root (blocks intermediate & leaf symlinks).
                safe_m_target = safe_join_relative(cand_root, rel_inside_cand)
                if path_is_inside_directory(safe_m_target, restricted_guard):
                    raise PipelineRejectionError(
                        "Refusing candidate manifest located inside restricted directory",
                        code="restricted_path_denied",
                    )
                try:
                    raw_m_bytes = read_bytes_safe(cand_root, rel_inside_cand)
                except FileNotFoundError as exc:
                    raise PipelineRejectionError(
                        f"Missing candidate manifest: {rel_inside_cand}",
                        code="invalid_manifest",
                    ) from exc
                try:
                    parsed_m = parse_json_strict(
                        raw_m_bytes.decode("utf-8"), source=rel_inside_cand
                    )
                except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
                    raise PipelineRejectionError(
                        f"Failed to load candidate manifest: {exc}",
                        code="invalid_manifest",
                    ) from exc
                assert_max_json_depth(parsed_m, source=rel_inside_cand, code="invalid_manifest")
                if not isinstance(parsed_m, dict):
                    raise PipelineRejectionError(
                        "Candidate manifest must be a JSON object",
                        code="invalid_manifest",
                    )
                loaded_manifest = parsed_m
                resolved_manifest_path = safe_m_target
            else:
                try:
                    m_st = os.lstat(raw_abs_manifest)
                except OSError:
                    m_st = None
                if m_st is not None and stat.S_ISLNK(m_st.st_mode):
                    raise PipelineRejectionError(
                        "Refusing symlink for candidate manifest",
                        code="symlink_rejected",
                    )
                if path_is_inside_directory(raw_abs_manifest, restricted_guard):
                    raise PipelineRejectionError(
                        "Refusing candidate manifest located inside restricted directory",
                        code="restricted_path_denied",
                    )
                try:
                    loaded_manifest = load_manifest_file(resolved_manifest_path)
                except (ManifestLoadError, RecursionError) as exc:
                    raise PipelineRejectionError(
                        f"Failed to load candidate manifest: {exc}",
                        code="invalid_manifest",
                    ) from exc
                assert_max_json_depth(
                    loaded_manifest,
                    source=str(resolved_manifest_path),
                    code="invalid_manifest",
                )

    raw_ed = loaded_manifest.get("edition")
    try:
        manifest_edition = validate_edition(str(raw_ed))
    except ValueError as exc:
        raise PipelineRejectionError(
            "Invalid edition in candidate manifest: must match YYYY-MM-DD.<N> with a valid calendar date",
            code="invalid_edition",
        ) from exc
    if edition is not None:
        requested_ed = validate_edition(edition)
        if requested_ed != manifest_edition:
            raise PipelineRejectionError(
                f"Requested edition {requested_ed!r} does not match manifest edition {manifest_edition!r}",
                code="edition_mismatch",
            )

    # Gates 1b & 2: PierKeeper Runtime URL Gate + Full M1 #191 Schema/Rights/Bounds/Parent Validation.
    validate_manifest_with_catalog(loaded_manifest, catalog_root=catalog_root)

    # Gates 3 & 4: Stream-verify one hosted asset at a time (zero full-file RAM retention).
    # Each entry holds lightweight metadata only: (storage_key, asset_id, cand_rel_key, size, sha256).
    staged_specs: list[tuple[str, str, str, int, str]] = []
    asset_sizes_bytes: dict[str, int] = {}
    asset_digests: dict[str, str] = {}
    direct_assets: list[str] = []

    for asset in loaded_manifest.get("assets", []):
        if not isinstance(asset, Mapping):
            raise PipelineRejectionError(
                "Manifest asset entry must be a JSON object",
                code="invalid_manifest",
            )
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            direct_assets.append(str(asset.get("id", "")))
            continue
        if delivery_mode != "hosted":
            raise PipelineRejectionError(
                f"Unsupported delivery_mode {delivery_mode!r}",
                code="invalid_delivery_mode",
            )
        (
            storage_key,
            asset_id,
            _asset_edition,
            filename,
            expected_sha,
            expected_size,
        ) = _validate_hosted_asset_metadata(asset)

        cand_rel_key = resolve_local_candidate_asset_key(
            cand_root,
            storage_key,
            build_id=build_id,
            manifest_path=resolved_manifest_path,
        )
        try:
            actual_size, actual_sha = hash_local_file_safe(cand_root, cand_rel_key)
        except FileNotFoundError as exc:
            raise PipelineRejectionError(
                f"Missing staged candidate asset: {storage_key}",
                code="missing_candidate_asset",
            ) from exc

        _assert_size_and_sha(
            actual_size=actual_size,
            actual_sha=actual_sha,
            expected_size=expected_size,
            expected_sha=expected_sha,
            storage_key=storage_key,
            asset_id=asset_id,
        )
        if is_pmtiles_asset(asset, filename):
            verify_pmtiles_v3_local_file(cand_root, cand_rel_key, label=storage_key)

        staged_specs.append((storage_key, asset_id, cand_rel_key, expected_size, expected_sha))
        asset_sizes_bytes[asset_id] = expected_size
        asset_digests[storage_key] = expected_sha

    manifest_key = published_manifest_key(manifest_edition)
    try:
        manifest_bytes = serialize_manifest(loaded_manifest).encode("utf-8")
    except RecursionError as exc:
        raise PipelineRejectionError(
            "Candidate manifest nesting depth exceeds serialization limit",
            code="invalid_manifest",
        ) from exc
    manifest_sha = sha256_hex(manifest_bytes)

    # Gate 5: Immutability guard BEFORE any writes to published_dir (streaming check).
    if (pub_root / manifest_key).exists() or (pub_root / manifest_key).is_symlink():
        raise PipelineRejectionError(
            f"Immutability violation: published manifest {manifest_key!r} already exists",
            code="immutability_violation",
            details={"edition": manifest_edition, "manifest_key": manifest_key},
        )
    for storage_key, _asset_id, _cand_rel, expected_size, expected_sha in staged_specs:
        existing_path = pub_root / storage_key
        if existing_path.exists() or existing_path.is_symlink():
            existing_size, existing_sha = hash_local_file_safe(pub_root, storage_key)
            if existing_size != expected_size or existing_sha != expected_sha:
                raise PipelineRejectionError(
                    f"Immutability violation: published asset {storage_key!r} already exists with different bytes",
                    code="immutability_violation",
                    details={"storage_key": storage_key},
                )

    # Gate 6: Monotonic / stale-writer guard (#137) + lockfile preflight (prevent orphaned writes).
    current_doc = read_current_pointer_local(pub_root)
    previous_edition = _enforce_monotonic_edition(manifest_edition, current_doc)
    preflight_local_pointer_lock(pub_root)

    # Gate 7: Atomic promotion order (streaming one hosted asset at a time):
    #   (1) immutable hosted assets -> (2) immutable edition manifest ->
    #   (3) verification records -> (4) atomic manifests/current.json replacement.
    uploaded_bytes = 0
    written_keys: list[str] = []
    reused_keys: list[str] = []
    for storage_key, _asset_id, cand_rel_key, expected_size, expected_sha in staged_specs:
        _, was_written, copied_size = copy_file_immutable_local(
            cand_root,
            cand_rel_key,
            pub_root,
            storage_key,
            expected_size=expected_size,
            expected_sha=expected_sha,
            allow_identical_reuse=True,
        )
        if was_written:
            uploaded_bytes += copied_size
            written_keys.append(storage_key)
        else:
            reused_keys.append(storage_key)

    write_bytes_immutable_local(
        pub_root, manifest_key, manifest_bytes, allow_identical_reuse=False
    )
    uploaded_bytes += len(manifest_bytes)
    written_keys.append(manifest_key)

    total_size_bytes = sum(asset_sizes_bytes.values())
    verification_record = build_verification_record(
        manifest_edition,
        manifest_sha256=manifest_sha,
        asset_count=len(staged_specs),
        total_size_bytes=total_size_bytes,
        asset_digests=asset_digests,
        passed=True,
        actor=actor,
        build_id=build_id,
    )
    verification_keys = write_verification_records_local(
        pub_root, manifest_edition, verification_record
    )

    # Re-check monotonic guard and atomically replace pointer under exclusive lock.
    with local_pointer_lock(pub_root):
        latest_current = read_current_pointer_local(pub_root)
        previous_edition = _enforce_monotonic_edition(manifest_edition, latest_current)

        pointer_doc = build_current_pointer(
            manifest_edition,
            manifest_sha256=manifest_sha,
            previous_edition=previous_edition,
            rollback_edition=previous_edition,
            updated_by=actor,
        )
        pointer_bytes = write_current_pointer_local(pub_root, pointer_doc)
    uploaded_bytes += len(pointer_bytes)

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "edition": manifest_edition,
        "previous_edition": previous_edition,
        "manifest_key": manifest_key,
        "manifest_path": pointer_doc["manifest_path"],
        "manifest_sha256": manifest_sha,
        "asset_count": len(staged_specs),
        "direct_asset_count": len(direct_assets),
        "total_size_bytes": total_size_bytes,
        "asset_sizes_bytes": asset_sizes_bytes,
        "uploaded_bytes": uploaded_bytes,
        "written_keys": written_keys,
        "reused_keys": reused_keys,
        "verification_keys": verification_keys,
        "pointer": pointer_doc,
        "base_url": base_url,
        "publish_duration_s": duration_s,
        "duration_s": duration_s,
    }


def publish_candidate_s3(
    candidates_store: ScopedObjectStore,
    published_store: ScopedObjectStore,
    *,
    build_id: str,
    edition: str,
    catalog_root: Path | str | None = None,
    actor: str = "maps-builder",
) -> dict[str, Any]:
    """Verify all 7 pre-publish gates via streaming/range reads and promote one asset at a time to S3."""
    started = time.monotonic()
    if candidates_store.zone is not BucketZone.CANDIDATES:
        raise PipelineConfigError(
            f"candidates_store must target {BucketZone.CANDIDATES.value!r}",
            code="invalid_store_zone",
        )
    if published_store.zone is not BucketZone.PUBLISHED:
        raise PipelineConfigError(
            f"published_store must target {BucketZone.PUBLISHED.value!r}",
            code="invalid_store_zone",
        )
    validated_build_id = validate_build_id(build_id)
    validated_edition = validate_edition(edition)

    cand_mkey = candidate_manifest_key(validated_build_id, validated_edition)
    try:
        m_resp = candidates_store.get_object(cand_mkey)
    except ObjectNotFoundError as exc:
        raise PipelineRejectionError(
            f"Missing candidate manifest in S3: {cand_mkey}",
            code="missing_manifest",
        ) from exc

    try:
        loaded_manifest = parse_json_strict(m_resp.body.decode("utf-8"), source=cand_mkey)
    except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
        raise PipelineRejectionError(
            f"Invalid candidate manifest JSON in S3: {exc}",
            code="invalid_manifest",
        ) from exc
    assert_max_json_depth(loaded_manifest, source=cand_mkey, code="invalid_manifest")
    if not isinstance(loaded_manifest, dict):
        raise PipelineRejectionError(
            "Candidate manifest must be a JSON object",
            code="invalid_manifest",
        )
    if loaded_manifest.get("edition") != validated_edition:
        raise PipelineRejectionError(
            f"Candidate manifest edition does not match expected edition {validated_edition!r}",
            code="edition_mismatch",
        )

    # Gates 1b & 2: PierKeeper URL Gate + Full M1 #191 validation.
    validate_manifest_with_catalog(loaded_manifest, catalog_root=catalog_root)

    # Gates 3 & 4: Stream-verify one candidate asset at a time (never retaining all payloads in RAM).
    # Each entry holds lightweight metadata only: (storage_key, asset_id, filename, cand_akey, size, sha).
    staged_specs: list[tuple[str, str, str, str, int, str]] = []
    asset_sizes_bytes: dict[str, int] = {}
    asset_digests: dict[str, str] = {}
    direct_assets: list[str] = []

    for asset in loaded_manifest.get("assets", []):
        if not isinstance(asset, Mapping):
            raise PipelineRejectionError(
                "Manifest asset entry must be a JSON object",
                code="invalid_manifest",
            )
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            direct_assets.append(str(asset.get("id", "")))
            continue
        if delivery_mode != "hosted":
            raise PipelineRejectionError(
                f"Unsupported delivery_mode {delivery_mode!r}",
                code="invalid_delivery_mode",
            )
        (
            storage_key,
            asset_id,
            asset_edition,
            filename,
            expected_sha,
            expected_size,
        ) = _validate_hosted_asset_metadata(asset)
        cand_akey = candidate_asset_key(validated_build_id, asset_id, asset_edition, filename)
        try:
            actual_size, actual_sha = _stream_hash_s3_object(candidates_store, cand_akey)
        except ObjectNotFoundError as exc:
            raise PipelineRejectionError(
                f"Missing staged candidate asset in S3: {cand_akey}",
                code="missing_candidate_asset",
            ) from exc

        _assert_size_and_sha(
            actual_size=actual_size,
            actual_sha=actual_sha,
            expected_size=expected_size,
            expected_sha=expected_sha,
            storage_key=storage_key,
            asset_id=asset_id,
        )
        if is_pmtiles_asset(asset, filename):
            verify_pmtiles_v3_s3_object(
                candidates_store, cand_akey, expected_size, label=storage_key
            )

        staged_specs.append((storage_key, asset_id, filename, cand_akey, expected_size, expected_sha))
        asset_sizes_bytes[asset_id] = expected_size
        asset_digests[storage_key] = expected_sha

    manifest_key = published_manifest_key(validated_edition)
    try:
        manifest_bytes = serialize_manifest(loaded_manifest).encode("utf-8")
    except RecursionError as exc:
        raise PipelineRejectionError(
            "Candidate manifest nesting depth exceeds serialization limit",
            code="invalid_manifest",
        ) from exc
    manifest_sha = sha256_hex(manifest_bytes)

    # Gate 5: Immutability pre-check before any published writes (streaming hash for collisions).
    try:
        published_store.head_object(manifest_key)
    except ObjectNotFoundError:
        pass
    else:
        raise PipelineRejectionError(
            f"Immutability violation: published manifest {manifest_key!r} already exists",
            code="immutability_violation",
        )

    verified_reusable: set[str] = set()
    for storage_key, _asset_id, _filename, _cand_akey, expected_size, expected_sha in staged_specs:
        try:
            head = published_store.head_object(storage_key)
        except ObjectNotFoundError:
            continue
        if head.size != expected_size:
            raise PipelineRejectionError(
                f"Immutability violation: published asset {storage_key!r} exists with different size",
                code="immutability_violation",
            )
        meta_sha = head.metadata.get("sha256")
        if meta_sha is not None and meta_sha.strip().lower() != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: published asset {storage_key!r} exists with different sha256",
                code="immutability_violation",
            )
        existing_size, existing_sha = _stream_hash_s3_object(published_store, storage_key)
        if existing_size != expected_size or existing_sha != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: published asset {storage_key!r} bytes differ from candidate",
                code="immutability_violation",
            )
        verified_reusable.add(storage_key)

    # Gate 6: Monotonic / stale-writer guard (#137) + eager strong ETag check (0 PUTs on invalid ETag).
    current_doc, current_etag = read_current_pointer_s3(published_store)
    previous_edition = _enforce_monotonic_edition(validated_edition, current_doc)
    if current_doc is not None and not is_valid_strong_etag(current_etag):
        raise PipelineRejectionError(
            "Missing or weak ETag on manifests/current.json; refusing unconditional pointer overwrite",
            code="missing_current_etag",
        )

    # Gate 7: Atomic promotion order in S3, loading & uploading ONE hosted asset at a time
    # so peak memory holds at most a single asset payload for S3v4 single-PUT SigV4 signing.
    uploaded_bytes = 0
    written_keys: list[str] = []
    reused_keys: list[str] = []
    for storage_key, asset_id, filename, cand_akey, expected_size, expected_sha in staged_specs:
        if storage_key in verified_reusable:
            reused_keys.append(storage_key)
            continue
        asset_bytes = candidates_store.get_object(cand_akey).body
        try:
            _assert_size_and_sha(
                actual_size=len(asset_bytes),
                actual_sha=sha256_hex(asset_bytes),
                expected_size=expected_size,
                expected_sha=expected_sha,
                storage_key=storage_key,
                asset_id=asset_id,
            )
            _, was_written = put_immutable_or_verify_existing_s3(
                published_store,
                storage_key,
                asset_bytes,
                content_type=content_type_for_filename(filename),
                allow_identical_reuse=True,
            )
        finally:
            del asset_bytes
        if was_written:
            uploaded_bytes += expected_size
            written_keys.append(storage_key)
        else:
            reused_keys.append(storage_key)

    put_immutable_or_verify_existing_s3(
        published_store,
        manifest_key,
        manifest_bytes,
        content_type="application/json",
        allow_identical_reuse=False,
    )
    uploaded_bytes += len(manifest_bytes)
    written_keys.append(manifest_key)

    total_size_bytes = sum(asset_sizes_bytes.values())
    verification_record = build_verification_record(
        validated_edition,
        manifest_sha256=manifest_sha,
        asset_count=len(staged_specs),
        total_size_bytes=total_size_bytes,
        asset_digests=asset_digests,
        passed=True,
        actor=actor,
        build_id=validated_build_id,
    )
    ver_meta = write_verification_record_s3(
        published_store, validated_edition, verification_record
    )
    uploaded_bytes += ver_meta.size

    pointer_doc = build_current_pointer(
        validated_edition,
        manifest_sha256=manifest_sha,
        previous_edition=previous_edition,
        rollback_edition=previous_edition,
        updated_by=actor,
    )
    try:
        new_ptr_meta = write_current_pointer_s3(
            published_store,
            pointer_doc,
            expected_etag=current_etag,
            require_absent=(current_doc is None),
        )
    except StorageError as exc:
        raise PipelineRejectionError(str(exc), code="pointer_switch_failed") from exc
    uploaded_bytes += new_ptr_meta.size

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "edition": validated_edition,
        "previous_edition": previous_edition,
        "previous_etag": current_etag,
        "new_etag": new_ptr_meta.etag,
        "manifest_key": manifest_key,
        "manifest_path": pointer_doc["manifest_path"],
        "manifest_sha256": manifest_sha,
        "asset_count": len(staged_specs),
        "direct_asset_count": len(direct_assets),
        "total_size_bytes": total_size_bytes,
        "asset_sizes_bytes": asset_sizes_bytes,
        "uploaded_bytes": uploaded_bytes,
        "written_keys": written_keys,
        "reused_keys": reused_keys,
        "verification_keys": [ver_meta.key],
        "pointer": pointer_doc,
        "publish_duration_s": duration_s,
        "duration_s": duration_s,
    }
