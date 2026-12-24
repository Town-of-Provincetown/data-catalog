"""Anonymous read-only WSGI gateway for the dedicated public history bucket."""
from contextlib import closing
from datetime import date, datetime
from functools import lru_cache
from hashlib import sha256
import json
import os
import re
import time

HASH = r"[0-9a-f]{64}"
DAY = re.compile(r"/v1/days/([0-9]{4}-[0-9]{2}-[0-9]{2})\.json")
OBJECT = re.compile(rf"/v1/objects/({HASH})")
EDITION = re.compile(rf"/v1/editions/({HASH})\.json")
MAX_OBJECT = 16 * 1024 * 1024
MAX_DAILY = 512
JSON = "application/json"
IMMUTABLE = "public, max-age=31536000, immutable"


@lru_cache(maxsize=1)
def storage():
    import boto3
    from botocore.config import Config

    auth = json.loads(os.environ["HISTORY_READER"])
    client = boto3.client(
        "s3", endpoint_url=auth["endpoint"], region_name=auth["region"],
        aws_access_key_id=auth["accessKeyId"], aws_secret_access_key=auth["secretAccessKey"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"},
                      connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 2}),
    )
    return client, auth["bucketName"]


def fetch(key, limit):
    client, bucket = storage()
    result = client.get_object(Bucket=bucket, Key=key)
    with closing(result["Body"]) as body:
        size = result["ContentLength"]
        if not 0 < size <= limit:
            raise ValueError("Bad length")
        data = body.read(limit + 1)
        if len(data) != size:
            raise ValueError("Incomplete read")
        return data


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


def utc(stamp):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp):
        raise ValueError("Invalid UTC timestamp")
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


@lru_cache(maxsize=1024)
def pointer(key, day, clock, digest):
    doc = json.loads(fetch(key, 4096))
    captured = utc(doc["captured_at"])
    utc(doc["generated_at"])
    if (doc["sha256"] != digest or captured.date().isoformat() != day
            or captured.strftime("%H%M%S") != clock
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]{1,20}", doc["edition"])):
        raise ValueError("Invalid pointer")
    return {field: doc[field] for field in ("sha256", "captured_at", "generated_at", "edition")}


@lru_cache(maxsize=96)
def list_day(day, cache_window):
    client, bucket = storage()
    prefix = f"v1/days/{day}/"
    keys = set()
    page = {}
    while True:
        result = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=MAX_DAILY + 1, **page)
        before = len(keys)
        keys.update(row["Key"] for row in result.get("Contents", ()))
        if len(keys) > MAX_DAILY:
            raise ValueError("Day overflow")
        if not result.get("IsTruncated"):
            break
        if len(keys) == before:
            raise ValueError("Pagination stalled")
        page["ContinuationToken"] = result["NextContinuationToken"]

    unique = {}
    for key in sorted(keys):
        match = re.fullmatch(re.escape(prefix) + rf"([0-9]{{6}})-({HASH})\.json", key)
        if match:
            clock, digest = match.groups()
            unique[digest] = pointer(key, day, clock, digest)
    entries = sorted(unique.values(), key=lambda row: (row["captured_at"], row["sha256"]))
    return encode({"version": 1, "editions": entries})


def route(path):
    if path == "/health":
        client, bucket = storage()
        client.list_objects_v2(Bucket=bucket, Prefix="v1/days/", MaxKeys=1)
        return b'{"ok":true}', JSON, "no-store"
    day = DAY.fullmatch(path)
    if day:
        try:
            date.fromisoformat(day[1])
        except ValueError:
            return None
        return list_day(day[1], int(time.monotonic() // 30)), JSON, "public, max-age=30"
    edition = EDITION.fullmatch(path)
    match = edition or OBJECT.fullmatch(path)
    if match:
        data = fetch(path[1:], MAX_OBJECT)
        if sha256(data).hexdigest() != match[1]:
            raise ValueError("Invalid digest")
        if edition and not isinstance(json.loads(data), dict):
            raise ValueError("Invalid edition")
        return data, JSON if edition else "application/octet-stream", IMMUTABLE
    return None


def application(environ, start_response):
    method = environ.get("REQUEST_METHOD")
    headers = [("Access-Control-Allow-Origin", "*"), ("X-Content-Type-Options", "nosniff")]
    status = "404 Not Found"
    response = None
    if method not in ("GET", "HEAD"):
        status = "405 Method Not Allowed"
        headers.append(("Allow", "GET, HEAD"))
    else:
        try:
            response = route(environ.get("PATH_INFO", ""))
            if response:
                status = "200 OK"
        except Exception as error:
            # Never forward upstream diagnostics, credentials or object paths.
            code = getattr(error, "response", {}).get("Error", {}).get("Code")
            if code not in ("NoSuchKey", "404"):
                status = "503 Service Unavailable"
                print("History read failed:", type(error).__name__, flush=True)
    data, mime, cache = response or (encode({"error": status}), JSON, "no-store")
    headers.extend([("Content-Type", mime), ("Content-Length", str(len(data))), ("Cache-Control", cache)])
    start_response(status, headers)
    return [b"" if method == "HEAD" else data]
