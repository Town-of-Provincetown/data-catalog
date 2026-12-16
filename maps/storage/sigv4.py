"""Pure-stdlib AWS Signature Version 4 (AWS4-HMAC-SHA256) signer and verifier for S3."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from urllib.parse import quote, unquote

from maps.storage.errors import StoragePermissionError

EMPTY_PAYLOAD_SHA256 = (
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
)
ALGORITHM = "AWS4-HMAC-SHA256"

_AMZ_DATE_RE = re.compile(r"\A([0-9]{8})T([0-9]{6})Z\Z", re.ASCII)
_HEX64_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z", re.ASCII)
_AUTH_RE = re.compile(
    r"\AAWS4-HMAC-SHA256\s+"
    r"Credential=(?P<credential>[^,\s]+),\s*"
    r"SignedHeaders=(?P<signed_headers>[^,\s]+),\s*"
    r"Signature=(?P<signature>[0-9a-fA-F]{64})\Z",
    re.ASCII,
)
_WHITESPACE_RE = re.compile(r"\s+")


class SigV4AuthError(StoragePermissionError):
    """Typed SigV4 authentication error carrying an S3 XML error code."""


def sha256_hex(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def canonical_uri(path: str) -> str:
    """Return S3 SigV4 canonical URI without double-encoding percent-encoded segments."""
    if not path or path == "/":
        return "/"
    normalized = path if path.startswith("/") else "/" + path
    segments = normalized.split("/")
    encoded = [quote(unquote(seg), safe="-_.~") for seg in segments]
    return "/".join(encoded)


def canonical_query_string(
    params: Mapping[str, str] | Sequence[tuple[str, str]] | None,
) -> str:
    """Return AWS SigV4 canonical query string sorted by encoded key then value."""
    if not params:
        return ""
    if isinstance(params, Mapping):
        items = list(params.items())
    else:
        items = list(params)
    encoded_pairs = [
        (quote(str(k), safe="-_.~"), quote(str(v), safe="-_.~")) for k, v in items
    ]
    encoded_pairs.sort(key=lambda pair: (pair[0], pair[1]))
    return "&".join(f"{k}={v}" for k, v in encoded_pairs)


def derive_signing_key(
    secret_access_key: str,
    date_stamp: str,
    region: str,
    service: str = "s3",
) -> bytes:
    """Derive the AWS4-HMAC-SHA256 signing key."""
    k_date = hmac.new(
        ("AWS4" + secret_access_key).encode("utf-8"),
        date_stamp.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    k_region = hmac.new(k_date, region.encode("utf-8"), hashlib.sha256).digest()
    k_service = hmac.new(k_region, service.encode("utf-8"), hashlib.sha256).digest()
    return hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()


def _normalize_header_value(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", str(value).strip())


def _canonical_headers_block(
    lower_headers: Mapping[str, str], signed_header_names: Sequence[str]
) -> str:
    return "".join(
        f"{name}:{_normalize_header_value(lower_headers[name])}\n"
        for name in signed_header_names
    )


def sign_s3_request(
    method: str,
    path: str,
    query_params: Mapping[str, str] | Sequence[tuple[str, str]] | None,
    headers: Mapping[str, str],
    payload: bytes,
    *,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    service: str = "s3",
    amz_date: str | None = None,
) -> dict[str, str]:
    """Sign an S3 HTTP request with AWS4-HMAC-SHA256 and return signed headers."""
    if not access_key_id or not secret_access_key:
        raise ValueError("access_key_id and secret_access_key are required for SigV4 signing")
    if amz_date is None:
        amz_date = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    match = _AMZ_DATE_RE.match(amz_date)
    if not match:
        raise ValueError(f"Invalid amz_date format (expected YYYYMMDDTHHMMSSZ): {amz_date!r}")
    try:
        datetime.strptime(amz_date, "%Y%m%dT%H%M%SZ")
    except ValueError as exc:
        raise ValueError(f"Invalid calendar timestamp in amz_date: {amz_date!r}") from exc
    date_stamp = match.group(1)
    signing_region = region.strip() or "us-east-1"

    lower_headers: dict[str, str] = {}
    for k, v in headers.items():
        lk = k.strip().lower()
        if lk != "authorization":
            lower_headers[lk] = str(v)

    if "host" not in lower_headers or not lower_headers["host"].strip():
        raise ValueError("Host header is required for SigV4 signing")

    payload_hash = sha256_hex(payload)
    lower_headers["x-amz-date"] = amz_date
    lower_headers["x-amz-content-sha256"] = payload_hash

    signed_header_names = sorted(lower_headers.keys())
    signed_headers = ";".join(signed_header_names)
    canonical_headers = _canonical_headers_block(lower_headers, signed_header_names)
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri(path),
            canonical_query_string(query_params),
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    credential_scope = f"{date_stamp}/{signing_region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            ALGORITHM,
            amz_date,
            credential_scope,
            sha256_hex(canonical_request.encode("utf-8")),
        ]
    )
    signing_key = derive_signing_key(
        secret_access_key, date_stamp, signing_region, service=service
    )
    signature = hmac.new(
        signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    lower_headers["authorization"] = (
        f"{ALGORITHM} "
        f"Credential={access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, "
        f"Signature={signature}"
    )
    return lower_headers


def verify_s3_request(
    method: str,
    path: str,
    query_params: Mapping[str, str] | Sequence[tuple[str, str]] | None,
    headers: Mapping[str, str],
    payload: bytes,
    *,
    lookup_secret: Callable[[str], str | None],
    expected_region: str | None = None,
    expected_service: str = "s3",
    now: datetime | None = None,
    max_clock_skew_seconds: int = 900,
) -> str:
    """Verify an incoming AWS4-HMAC-SHA256 request and return the verified access_key_id."""
    lower_headers = {k.strip().lower(): str(v) for k, v in headers.items()}
    auth_header = lower_headers.get("authorization", "").strip()
    if not auth_header:
        raise SigV4AuthError("Access Denied", code="AccessDenied", status=403)

    auth_match = _AUTH_RE.match(auth_header)
    if not auth_match:
        raise SigV4AuthError(
            "Malformed Authorization header",
            code="AuthorizationHeaderMalformed",
            status=403,
        )

    credential_parts = auth_match.group("credential").split("/")
    if len(credential_parts) != 5:
        raise SigV4AuthError(
            "Malformed Credential scope in Authorization header",
            code="AuthorizationHeaderMalformed",
            status=403,
        )
    access_key_id, date_stamp, region, service, terminator = credential_parts
    if (
        not access_key_id
        or len(date_stamp) != 8
        or not (date_stamp.isascii() and date_stamp.isdigit())
        or not region
        or service != expected_service
        or terminator != "aws4_request"
    ):
        raise SigV4AuthError(
            "Invalid Credential scope fields",
            code="AuthorizationHeaderMalformed",
            status=403,
        )

    if expected_region is not None and region != expected_region:
        raise SigV4AuthError(
            f"Credential region {region!r} does not match expected region {expected_region!r}",
            code="AuthorizationHeaderMalformed",
            status=403,
        )

    amz_date = lower_headers.get("x-amz-date", "").strip()
    date_match = _AMZ_DATE_RE.match(amz_date)
    if not date_match or date_match.group(1) != date_stamp:
        raise SigV4AuthError(
            "Missing or mismatched x-amz-date header",
            code="AuthorizationHeaderMalformed",
            status=403,
        )

    try:
        request_dt = datetime.strptime(amz_date, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError as exc:
        raise SigV4AuthError(
            "Unparseable x-amz-date timestamp",
            code="AuthorizationHeaderMalformed",
            status=403,
        ) from exc

    now_dt = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    if abs((now_dt - request_dt).total_seconds()) > max_clock_skew_seconds:
        raise SigV4AuthError(
            "The difference between the request time and the current time is too large",
            code="RequestTimeTooSkewed",
            status=403,
        )

    signed_header_names = auth_match.group("signed_headers").split(";")
    if (
        not signed_header_names
        or any(not name or name != name.lower() for name in signed_header_names)
        or signed_header_names != sorted(set(signed_header_names))
    ):
        raise SigV4AuthError(
            "Invalid SignedHeaders list in Authorization header",
            code="AuthorizationHeaderMalformed",
            status=403,
        )

    signed_header_set = set(signed_header_names)
    required_signed = {"host", "x-amz-date", "x-amz-content-sha256"}
    if not required_signed.issubset(signed_header_set):
        raise SigV4AuthError(
            "Required headers (host, x-amz-date, x-amz-content-sha256) must be signed",
            code="AuthorizationHeaderMalformed",
            status=403,
        )

    unsigned_amz = sorted(
        name
        for name in lower_headers
        if name.startswith("x-amz-") and name not in signed_header_set
    )
    if unsigned_amz:
        raise SigV4AuthError(
            f"All x-amz-* headers must be signed; unsigned header(s): {', '.join(unsigned_amz)}",
            code="AuthorizationHeaderMalformed",
            status=403,
        )

    for name in signed_header_names:
        if name not in lower_headers:
            raise SigV4AuthError(
                f"Declared signed header missing from request: {name}",
                code="AuthorizationHeaderMalformed",
                status=403,
            )

    claimed_hash = lower_headers["x-amz-content-sha256"].strip().lower()
    if not _HEX64_RE.match(claimed_hash):
        raise SigV4AuthError(
            "Invalid x-amz-content-sha256 digest format",
            code="XAmzContentSHA256Mismatch",
            status=403,
        )
    actual_hash = sha256_hex(payload)
    if not hmac.compare_digest(claimed_hash, actual_hash):
        raise SigV4AuthError(
            "The provided x-amz-content-sha256 did not match what was computed",
            code="XAmzContentSHA256Mismatch",
            status=403,
        )

    secret_access_key = lookup_secret(access_key_id)
    if secret_access_key is None:
        raise SigV4AuthError(
            "The AWS Access Key Id you provided does not exist in our records",
            code="InvalidAccessKeyId",
            status=403,
        )

    canonical_headers = _canonical_headers_block(lower_headers, signed_header_names)
    signed_headers_str = ";".join(signed_header_names)
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri(path),
            canonical_query_string(query_params),
            canonical_headers,
            signed_headers_str,
            claimed_hash,
        ]
    )
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            ALGORITHM,
            amz_date,
            credential_scope,
            sha256_hex(canonical_request.encode("utf-8")),
        ]
    )
    signing_key = derive_signing_key(
        secret_access_key, date_stamp, region, service=service
    )
    expected_signature = hmac.new(
        signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    provided_signature = auth_match.group("signature").lower()
    if not hmac.compare_digest(provided_signature, expected_signature):
        raise SigV4AuthError(
            "The request signature we calculated does not match the signature you provided",
            code="SignatureDoesNotMatch",
            status=403,
        )

    return access_key_id
