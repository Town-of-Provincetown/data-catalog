"""Anonymous archive API, with no bucket credentials or network."""
from hashlib import sha256
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch

from deploy.railway.history import app


DAY = "2026-12-23"


def response(data):
    return {"Body": BytesIO(data), "ContentLength": len(data)}


class HistoryApiTests(unittest.TestCase):
    def setUp(self):
        self.s3 = Mock(spec=["list_objects_v2", "get_object"])
        store = patch.object(app, "storage", return_value=(self.s3, "public"))
        store.start()
        self.addCleanup(store.stop)
        self.addCleanup(app.pointer.cache_clear)
        self.addCleanup(app.list_day.cache_clear)

    def call(self, path, method="GET", expect=200):
        start = Mock()
        data = b"".join(app.application({"REQUEST_METHOD": method, "PATH_INFO": path}, start))
        status, headers = start.call_args.args
        headers = dict(headers)
        self.assertEqual(int(status[:3]), expect)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        self.assertEqual(headers["Content-Length"], str(len(data)) if method != "HEAD" else headers["Content-Length"])
        if expect != 200:
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn(b"sensitive", data)
        return data, headers

    def test_health_checks_storage(self):
        self.s3.list_objects_v2.return_value = {}
        self.assertTrue(json.loads(self.call("/health")[0])["ok"])
        self.s3.list_objects_v2.assert_called_once_with(Bucket="public", Prefix="v1/days/", MaxKeys=1)
        self.s3.list_objects_v2.side_effect = OSError("sensitive")
        self.call("/health", expect=503)

    def test_strict_routes(self):
        for path in ("/", "/v1/days/2026-02-30.json", "/v1/days/2026-2-01.json",
                     "/v1/objects/../private", "/v1/objects/" + "a"*63,
                     "/v1/editions/" + "a"*64, "/v1/objects/" + "a"*64 + "/"):
            self.call(path, expect=404)
        for method in ("PUT", "POST", "DELETE", "OPTIONS"):
            self.call("/health", method, expect=405)
        self.assertFalse(self.s3.mock_calls)

    def test_listing(self):
        records = {}
        for hour, digest in [("07", "b"*64), ("06", "b"*64), ("05", "c"*64)]:
            key = f"v1/days/{DAY}/{hour}0000-{digest}.json"
            records[key] = app.encode({
                "sha256": digest, "captured_at": f"{DAY}T{hour}:00:00Z",
                "generated_at": f"{DAY}T04:55:00Z", "edition": f"{DAY}.1234",
                "extra": "sensitive",
            })
        self.s3.list_objects_v2.side_effect = [
            {"Contents": [{"Key": next(iter(records))}], "IsTruncated": True, "NextContinuationToken": "p2"},
            {"Contents": [{"Key": key} for key in list(records)[1:] + ["v1/other"]]},
        ]
        self.s3.get_object.side_effect = lambda Bucket, Key: response(records[Key])
        data, headers = self.call(f"/v1/days/{DAY}.json")
        self.assertEqual(headers["Cache-Control"], "public, max-age=30")
        doc = json.loads(data)
        self.assertEqual(doc["version"], 1)
        self.assertEqual([r["sha256"] for r in doc["editions"]], ["c"*64, "b"*64])
        self.assertNotIn(b"sensitive", data)
        self.assertEqual(self.s3.get_object.call_count, 3)

    def test_empty_and_mixed_days(self):
        self.s3.list_objects_v2.return_value = {}
        self.assertEqual(json.loads(self.call(f"/v1/days/{DAY}.json")[0])["editions"], [])
        key = f"v1/days/2026-12-24/000000-{'a'*64}.json"
        self.s3.list_objects_v2.return_value = {"Contents": [{"Key": key}]}
        self.s3.get_object.return_value = response(app.encode({
            "sha256": "a"*64, "captured_at": f"{DAY}T00:00:00Z",
            "generated_at": f"{DAY}T00:00:00Z", "edition": f"{DAY}.1234",
        }))
        self.call("/v1/days/2026-12-24.json", expect=503)

    def test_object_head_and_get(self):
        data = b"grid"
        path = "/v1/objects/" + sha256(data).hexdigest()
        self.s3.get_object.side_effect = [response(data), response(data)]
        head, headers = self.call(path, "HEAD")
        self.assertEqual(head, b"")
        self.assertEqual(headers["Content-Length"], "4")
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        self.assertIn("immutable", headers["Cache-Control"])
        self.assertEqual(self.call(path)[0], data)
        self.s3.get_object.assert_called_with(Bucket="public", Key=path[1:])

    def test_invalid_edition_requires_explicit_previous_digest(self):
        prior = b'{"version":1}'
        current = b'{"version":2}'
        self.s3.get_object.side_effect = [response(prior), response(prior)]
        prefix = "/v1/editions/"
        self.call(prefix + sha256(current).hexdigest() + ".json", expect=503)
        self.assertEqual(self.s3.get_object.call_count, 1)
        self.assertFalse(self.s3.list_objects_v2.called)
        data, headers = self.call(prefix + sha256(prior).hexdigest() + ".json")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(data, prior)

    def test_missing_oversized_truncated_and_corrupt_object(self):
        missing = OSError("sensitive")
        missing.response = {"Error": {"Code": "NoSuchKey"}}
        self.s3.get_object.side_effect = [
            missing, dict(response(b"a"), ContentLength=app.MAX_OBJECT + 1),
            dict(response(b"a"), ContentLength=2), response(b"wrong"),
        ]
        for expected in (404, 503, 503, 503):
            self.call("/v1/objects/" + "a"*64, expect=expected)
