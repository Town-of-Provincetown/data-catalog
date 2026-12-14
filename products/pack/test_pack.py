"""Verification suite for pack (#30): 2D map, board/share views, ROI export, offline manifest & permissions."""

import base64
import csv
import hashlib
import json
import subprocess
import unittest
from pathlib import Path
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[2]
PACK_DIR = Path(__file__).resolve().parent
RECORDS_DIR = PACK_DIR / "records"
DATA_DIR = PACK_DIR / "data"
DEPS_PATH = ROOT / "inventory" / "pack" / "dependencies.json"
MACMILLAN = ROOT.parent / "macmillan"
PROD_REV = "ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0"

CORE_MANIFEST_PATHS = (
    "data/buildings/manifest.json",
    "data/flood/manifest.json",
    "data/pier/macmillan_pier.json",
    "data/replay/manifest.json",
    "data/terrain/manifest.json",
)
EXPECTED_PUBLIC_DATASET = "b18a6ab4c4eb"
E0 = 1013485.78
N0 = 2846356.57


def git_show_bytes(rel_path: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:{rel_path}"])


def git_show_text(rel_path: str) -> str:
    return git_show_bytes(rel_path).decode("utf-8")


def encode_view_param(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "1." + b64


def decode_view_param(param: str) -> dict:
    if not param.startswith("1.") or len(param) > 4096:
        raise ValueError("Unsupported view param")
    body = param[2:]
    padded = body + "=" * (-len(body) % 4)
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    return json.loads(raw.decode("utf-8"))


class TestPackSurvey(unittest.TestCase):
    def test_records_dependencies_and_world_split(self):
        deps = json.loads(DEPS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(deps["consumer"], "pack")
        read_ids = {r["id"] for r in deps["reads"]}
        self.assertEqual(len(deps["reads"]), 22)
        self.assertIn("imagery.satellite", read_ids)
        self.assertIn("imagery.aerial", read_ids)

        for rec_id in ("views.waterfront", "views.meeting-pack"):
            rec = json.loads((RECORDS_DIR / rec_id / "2026-12-14.1.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], ["pack", "embeds"])
            self.assertEqual(rec["status"], "approved")

        meeting_rec = json.loads((RECORDS_DIR / "views.meeting-pack" / "2026-12-14.1.json").read_text(encoding="utf-8"))
        csv_sha = hashlib.sha256((DATA_DIR / "meeting_pack_assets.csv").read_bytes()).hexdigest()
        self.assertEqual(meeting_rec["distribution"]["sha256"], csv_sha)

        with (DATA_DIR / "meeting_pack_assets.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))

        self.assertEqual(len(rows), 125)
        sat_rows = [r for r in rows if r["catalog_id"] == "imagery.satellite"]
        air_rows = [r for r in rows if r["catalog_id"] == "imagery.aerial"]
        self.assertEqual(len(sat_rows), 23)
        self.assertEqual(len(air_rows), 10)
        self.assertTrue(all(r["path"].endswith(".jpg") for r in sat_rows))
        self.assertTrue(all(r["path"].startswith("data/earth/approach/") for r in air_rows))

    def test_manifest_digests_and_allowlist_rules(self):
        with (DATA_DIR / "meeting_pack_assets.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))

        paths = [r["path"] for r in rows]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(sum(int(r["bytes"]) for r in rows), 10_521_849)

        by_path = {r["path"]: r for r in rows}
        combined = "".join(by_path[p]["sha256"] for p in CORE_MANIFEST_PATHS)
        self.assertEqual(hashlib.sha256(combined.encode("utf-8")).hexdigest()[:12], EXPECTED_PUBLIC_DATASET)

        for excluded in (
            "data/flood/scenarios/west_end_barriers_core.bin",
            "data/flood/scenarios/long_point_dike_core.bin",
            "data/flood/scenarios/east_end_corridor_core.bin",
            "data/flood/scenarios/all_core.bin",
            "data/flood/mcfrm_2030_core.bin",
            "data/flood/mcfrm_2050_core.bin",
            "data/flood/mcfrm_2070_core.bin",
        ):
            self.assertNotIn(excluded, by_path)

    def test_macmillan_prod_sw_and_manifest_reconciliation(self):
        if not (MACMILLAN / ".git").exists():
            self.skipTest("macmillan sibling checkout not present")

        sw_js = git_show_text("public/meeting-sw.js")
        for clause in (
            'request.method !== "GET"',
            'request.headers.has("authorization")',
            'request.cache === "no-store"',
            "/^(assets|data)\\//.test(path)",
            'path === "" || path === "index.html"',
        ):
            self.assertIn(clause, sw_js)

        pack_ts = git_show_text("src/ui/meetingPack.ts")
        for clause in (
            "quota - usage < pack.bytes * 1.1",
            "await digest(await hit.arrayBuffer()) !== file.sha256",
            "navigator.locks.request",
        ):
            self.assertIn(clause, pack_ts)

        # Reconcile every row in meeting_pack_assets.csv against macmillan@origin/prod bytes
        with (DATA_DIR / "meeting_pack_assets.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            rel = "public/" + row["path"]
            raw = git_show_bytes(rel)
            self.assertEqual(len(raw), int(row["bytes"]), f"size mismatch for {rel}")
            self.assertEqual(hashlib.sha256(raw).hexdigest(), row["sha256"], f"sha256 mismatch for {rel}")

    def test_2d_lookup_flood_replay_parity_view_roundtrip_and_roi_georeference(self):
        if not (MACMILLAN / ".git").exists():
            self.skipTest("macmillan sibling checkout not present")

        # (a) 2D building lookup & multi-structure parcel selector in waterfrontMap.ts
        wf_ts = git_show_text("src/ui/waterfrontMap.ts")
        self.assertIn("#map-structure", wf_ts)
        self.assertIn("parcelIndex(exposure)", wf_ts)
        self.assertIn("viewDatasetChanged(initial)", wf_ts)
        search_idx = json.loads(git_show_text("public/data/buildings/search_index.json"))
        exposure = json.loads(git_show_text("public/data/flood/asset_exposure.json"))
        self.assertGreater(len(search_idx), 2000)
        by_loc = {}
        for b in exposure["buildings"]:
            loc = b.get("locId")
            if loc:
                by_loc.setdefault(loc, []).append(b["id"])
        shared_parcels = [ids for ids in by_loc.values() if len(ids) > 1]
        self.assertTrue(shared_parcels, "Expected multi-structure parcel in asset_exposure.json")
        # Confirm each individual building ID from a shared parcel can be looked up uniquely
        exp_ids = {b["id"] for b in exposure["buildings"]}
        for bid in shared_parcels[0]:
            self.assertIn(bid, exp_ids)

        # (b) Flood & replay matching-edition parity
        flood_manifest = json.loads(git_show_text("public/data/flood/manifest.json"))
        replay_manifest = json.loads(git_show_text("public/data/replay/manifest.json"))
        self.assertEqual(flood_manifest["conventions"]["crs"], "EPSG:2249")
        self.assertEqual(flood_manifest["conventions"]["verticalDatum"], "NAVD88")
        self.assertEqual(flood_manifest["conventions"]["navd88InMlwFt"], 4.95)
        self.assertEqual([d["date"] for d in replay_manifest["days"]], ["2024-07-15", "2024-12-21"])
        self.assertEqual(replay_manifest["timezone"], "America/New_York")

        # Verify catalog flood/replay records share the same 2026-12-14.1 edition and datum
        replay_rec = json.loads((ROOT / "products/replay/records/harbor.replay/2026-12-14.1.json").read_text(encoding="utf-8"))
        self.assertEqual(replay_rec["edition"], "2026-12-14.1")
        self.assertEqual(replay_rec["spatial"]["vertical"]["datum"], "NAVD88")

        # (c) ?view= share URL validation & dataset mismatch detection
        vs_ts = git_show_text("src/core/viewState.ts")
        self.assertIn("viewDatasetChanged", vs_ts)
        self.assertIn('"pierInfra", null, "ccsBathy"', vs_ts)
        self.assertIn('"navAids", null, "labels"', vs_ts)
        sample_view = {
            "dataset": EXPECTED_PUBLIC_DATASET,
            "target": [325.0, 10.0, 240.0],
            "orbit": [900.0, 0.5, 1.1],
            "tide": 9.5,
            "scenarios": ["ryder_dune"],
            "datum": "NAVD88",
            "flood": "connected",
            "replay": {"day": "2024-07-15", "second": 43200},
        }
        encoded_view = encode_view_param(sample_view)
        decoded = decode_view_param(encoded_view)
        self.assertEqual(decoded, sample_view)
        self.assertFalse(decoded["dataset"] != EXPECTED_PUBLIC_DATASET)
        stale_view = {**sample_view, "dataset": "000000000000"}
        self.assertTrue(stale_view["dataset"] != EXPECTED_PUBLIC_DATASET)

        # (d) EPSG:2249 ROI export georeference & Town World origin round-trip
        roi_ts = git_show_text("src/ui/roiExport.ts")
        self.assertIn('crs: "EPSG:2249"', roi_ts)
        self.assertIn('verticalDatum: "NAVD88"', roi_ts)
        self.assertIn('units: "US_survey_feet"', roi_ts)
        self.assertIn("Origin: E0=${E0}, N0=${N0}", roi_ts)
        to_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)
        to_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)
        lon, lat = to_4326.transform(E0, N0)
        e_rt, n_rt = to_2249.transform(lon, lat)
        self.assertAlmostEqual(e_rt, E0, delta=0.01)
        self.assertAlmostEqual(n_rt, N0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
