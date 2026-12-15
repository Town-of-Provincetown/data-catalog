"""Deterministic relationship & reconciliation tests for Milestone 11 (#36)."""

import json
import unittest
from pathlib import Path

from scripts.catalog.checks import MAX_BYTES, PRIVATE, geospatial, integrity, publication, vertical
from scripts.catalog.data import ROOT, Catalog, identity

REL_DIR = ROOT / "registry" / "relationships"
REPORT_PATH = ROOT / "reports" / "reconciliation" / "v1-reconciliation.md"


class RelationshipsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog.read(ROOT)
        cls.records = {identity(r): r for r in cls.catalog.records}
        cls.frozen_index = json.loads((ROOT / "releases" / "v1" / "index.json").read_text(encoding="utf-8"))
        cls.frozen_records = {identity(r): r for r in cls.frozen_index["records"]}
        cls.graph = json.loads((REL_DIR / "graph.json").read_text(encoding="utf-8"))
        cls.editions = json.loads((REL_DIR / "editions.json").read_text(encoding="utf-8"))
        cls.coverage_keys = json.loads(
            (ROOT / "inventory" / "coverage" / "keys.json").read_text(encoding="utf-8")
        )
        cls.coverage_ledger = json.loads(
            (ROOT / "inventory" / "coverage" / "ledger.json").read_text(encoding="utf-8")
        )
        cls.gis_reconcil = json.loads(
            (ROOT / "inventory" / "gis-register" / "reconciliation.json").read_text(encoding="utf-8")
        )
        cls.report_text = REPORT_PATH.read_text(encoding="utf-8")

    def test_catalog_core_validators_pass(self):
        integrity(self.catalog)
        geospatial(self.catalog)
        publication(self.catalog)

    def test_owned_files_privacy_and_size(self):
        for folder in (REL_DIR, REPORT_PATH.parent):
            for path in sorted(folder.rglob("*")):
                if not path.is_file():
                    continue
                self.assertFalse(path.is_symlink(), f"{path} cannot be a symlink")
                self.assertLessEqual(path.stat().st_size, MAX_BYTES, f"{path} exceeds 5 MiB")
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("\0", text, f"{path} contains NUL byte")
                self.assertIsNone(PRIVATE.search(text), f"{path} matched PRIVATE heuristic")

    def test_zero_ambiguous_owners_and_exact_record_coverage(self):
        owners_by_id = {}
        for r in self.catalog.records:
            prev = owners_by_id.setdefault(r["id"], r["owner"])
            self.assertEqual(prev, r["owner"], f"Ambiguous owner for {r['id']}")

        frozen_owners = {r["id"]: r["owner"] for r in self.frozen_index["records"]}
        graph_records = self.graph["nodes"]["records"]
        self.assertEqual(len(graph_records), 80)
        self.assertEqual(len(graph_records), len(self.frozen_records))
        self.assertEqual(len(frozen_owners), 79)
        self.assertGreaterEqual(len(self.catalog.records), len(self.frozen_records))
        self.assertTrue(set(self.frozen_records.keys()) <= set(self.records.keys()))

        graph_keys = [(n["id"], n["edition"]) for n in graph_records]
        self.assertEqual(len(graph_keys), len(set(graph_keys)), "Duplicate record in graph.json")
        self.assertEqual(set(graph_keys), set(self.frozen_records.keys()))

        for node in graph_records:
            rec = self.records[(node["id"], node["edition"])]
            self.assertEqual(node["owner"], rec["owner"])
            self.assertEqual(node["status"], rec["status"])
            self.assertEqual(node["role"], rec["role"])
            self.assertEqual(node["distribution_kind"], rec["distribution"]["kind"])
            self.assertEqual(node["consumers"], rec["consumers"])

    def test_zero_orphaned_reads(self):
        graph_reads = {
            (e["consumer"], e["target"]["id"], e["target"]["edition"])
            for e in self.graph["edges"]["manifest_read_edges"]
        }
        manifest_reads = set()
        for consumer, manifest in self.catalog.manifests.items():
            for item in manifest["reads"]:
                key = identity(item)
                self.assertIn(key, self.records, f"{consumer} reads missing record {key}")
                self.assertIn(
                    consumer,
                    self.records[key]["consumers"],
                    f"{consumer} missing from {key}.consumers",
                )
                manifest_reads.add((consumer, key[0], key[1]))
        self.assertEqual(len(manifest_reads), 137)
        self.assertEqual(graph_reads, manifest_reads)

    def test_zero_unresolved_coverage_consumers(self):
        ledger_keys = {c["key"] for c in self.coverage_ledger["consumers"]}
        graph_consumers = set(self.graph["nodes"]["consumers"].keys())
        manifest_keys = set(self.catalog.manifests.keys())
        coverage_set = set(self.coverage_keys)

        self.assertEqual(len(self.coverage_keys), 30)
        self.assertEqual(coverage_set, manifest_keys)
        self.assertEqual(coverage_set, ledger_keys)
        self.assertEqual(coverage_set, graph_consumers)

        outputs = self.catalog.outputs()
        coverage_out = json.loads(outputs["coverage.json"])
        self.assertEqual(coverage_out["missing"], [])
        self.assertEqual(coverage_out["unexpected"], [])

    def test_zero_missing_gis_register_rows(self):
        rows = self.gis_reconcil["rows"]
        self.assertEqual(len(rows), 33)
        self.assertEqual([r["row_key"] for r in rows], [f"gis-reg-{i:02d}" for i in range(1, 34)])

        graph_rows = set()
        for node in self.graph["nodes"]["records"]:
            graph_rows.update(node["gis_register_rows"])
        self.assertEqual(graph_rows, {r["row_key"] for r in rows})

        excluded_reg_rows = {
            r["row_key"]
            for r in self.editions["quarantine_and_exclusion_register"]["excluded_gis_register_rows"]
        }
        expected_excluded = {
            r["row_key"] for r in rows if r["publication_clearance"] == "excluded"
        }
        self.assertEqual(excluded_reg_rows, expected_excluded)
        self.assertEqual(len(excluded_reg_rows), 9)
        self.assertIn("gis-reg-13", excluded_reg_rows)

    def test_cross_datum_and_lineage_edges_valid_and_acyclic(self):
        for edge in self.graph["edges"]["parent_edges"]:
            src = (edge["from"]["id"], edge["from"]["edition"])
            dst = (edge["to"]["id"], edge["to"]["edition"])
            self.assertIn(src, self.records)
            self.assertIn(dst, self.records)
            v_src = vertical(self.records[src]["spatial"])
            v_dst = vertical(self.records[dst]["spatial"])
            if v_dst is not None:
                self.assertIn(v_src, (None, v_dst))

        for edge in self.graph["edges"]["supersedes_edges"]:
            src = (edge["from"]["id"], edge["from"]["edition"])
            dst = (edge["to"]["id"], edge["to"]["edition"])
            self.assertIn(src, self.records)
            self.assertIn(dst, self.records)
            self.assertEqual(src[0], dst[0])
        self.assertEqual(len(self.graph["edges"]["supersedes_edges"]), 1)
        self.assertEqual(
            self.graph["edges"]["supersedes_edges"][0]["from"],
            {"id": "harbor.mooring-evidence", "edition": "2026-12-14.0"},
        )
        self.assertEqual(
            self.graph["edges"]["supersedes_edges"][0]["to"],
            {"id": "harbor.mooring-evidence", "edition": "2026-12-14.1"},
        )

        for edge in self.graph["edges"]["cross_datum_and_lineage_edges"]:
            src = (edge["from"]["id"], edge["from"]["edition"])
            dst = (edge["to"]["id"], edge["to"]["edition"])
            self.assertIn(src, self.records, f"Unresolved cross-datum source {src}")
            self.assertIn(dst, self.records, f"Unresolved cross-datum target {dst}")
            self.assertNotEqual(src, dst)
            med = edge["mediated_by_manifest"]
            if med is not None:
                self.assertIn(med, self.catalog.manifests)

    def test_quarantine_and_exclusion_register_exact(self):
        reg = self.editions["quarantine_and_exclusion_register"]
        cand_keys = {(x["id"], x["edition"]) for x in reg["candidate_records"]}
        excl_keys = {(x["id"], x["edition"]) for x in reg["excluded_records"]}

        frozen_cand = {k for k, r in self.frozen_records.items() if r["status"] == "candidate"}
        frozen_excl = {k for k, r in self.frozen_records.items() if r["status"] == "excluded"}
        self.assertEqual(len(frozen_cand), 11)
        self.assertEqual(len(frozen_excl), 2)
        self.assertEqual(cand_keys, frozen_cand)
        self.assertEqual(excl_keys, frozen_excl)

        for k, r in self.records.items():
            if r["status"] in ("candidate", "excluded"):
                self.assertEqual(
                    r["distribution"]["kind"],
                    "metadata",
                    f"Quarantined record {k} must use metadata distribution",
                )
            elif r["status"] == "approved":
                self.assertNotEqual(r["distribution"]["kind"], "metadata")
                for p in r["parents"]:
                    self.assertEqual(self.records[identity(p)]["status"], "approved")

    def test_overlapping_pairs_and_report_coverage(self):
        expected_pairs = {
            "water_weather",
            "parcels_built",
            "bathy_terrain_flood_marine",
            "wind_pack_built_flood",
            "lean_lex",
            "habitat_chart_towns_marine",
            "mooring_inventory",
            "coverage_gis_register_surveys",
        }
        resolutions = self.editions["overlapping_pair_resolutions"]
        self.assertEqual(set(resolutions.keys()), expected_pairs)

        for key, pair in resolutions.items():
            for field in (
                "canonical_sources",
                "derived_products",
                "derived_consumers",
                "competing_working_copy",
                "excluded_sources",
                "quarantined_exports",
                "composite_quarantined",
                "downstream_products",
                "evidence_and_drafts",
                "operational_references",
            ):
                for rid in pair.get(field, []):
                    if "@" in rid:
                        rec_id, rec_ed = rid.split("@", 1)
                    else:
                        rec_id, rec_ed = rid, "2026-12-14.1"
                    self.assertIn((rec_id, rec_ed), self.records, f"{key}: unknown {rid}")

        for rid in ("imagery.aerial", "imagery.satellite"):
            key = (rid, "2026-12-14.1")
            self.assertIn("qgis", self.records[key]["consumers"])
            qgis_reads = {identity(x) for x in self.catalog.manifests["qgis"]["reads"]}
            self.assertIn(key, qgis_reads)

        pack_reads = {identity(x) for x in self.catalog.manifests["pack"]["reads"]}
        self.assertIn(("imagery.satellite", "2026-12-14.1"), pack_reads)
        self.assertIn("pack", self.records[("imagery.satellite", "2026-12-14.1")]["consumers"])

        # Verify report covers every required pair and critical reconciliation markers
        for marker in (
            "PVHM3",
            "8446121",
            "America/New_York",
            "parcels20.shp",
            "EPSG:2249",
            "EPSG:26986",
            "structures25",
            "3,282",
            "M_TO_FT",
            "3.280839895",
            "4.95",
            "5.28",
            "5.462",
            "law.state-mgl-c90b",
            "Section52.txt",
            "13249",
            "harbor.mooring-evidence",
            "harbor.places",
            "qgis",
            "world",
        ):
            self.assertIn(marker, self.report_text, f"Report missing marker {marker}")


if __name__ == "__main__":
    unittest.main()
