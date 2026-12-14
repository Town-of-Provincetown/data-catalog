"""Deep privacy, staff-hierarchy redaction, and withheld-field regression tests."""

from __future__ import annotations

import csv
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SCAN_DIRS = ("products", "inventory", "docs", "standards", "registry", "reports", "releases")
EXTRA_FILES = (ROOT / "README.md",)

# Build patterns without embedding forbidden literal strings in source.
STAFF_FOLDER_RE = re.compile(
    r"(?i)(?:"
    r"\bonedrive\b|\bsharepoint\b|"
    r"01\s+Source\s+Data|02\s+Working\s+Data|03\s+Projects?\b|04\s+QField|(?<!\d-)05\s+Export\b|"
    r"Media[,]\s*Data[,]\s*and\s*Maps"
    r")"
)
NOTION_RE = re.compile(r"(?i)(?:notion\.so|notion\.com|collection[:]/[/])")
LOCAL_PATH_RE = re.compile(
    r"(?i)(?:"
    + "/" + "Users/"
    + "|" + "/" + "home/"
    + "|" + "/" + "Volumes/"
    + r"|(?<![a-zA-Z0-9_])[a-z]:[\\/]+|\\\\[a-z0-9.-]+\\"
    r")"
)
CONTACT_SECRET_RE = re.compile(
    r"(?i)(?:"
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|"
    r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)|"
    r"\b\d{3}-\d{2}-\d{4}\b|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?:github_pat_|gh[pousr]_|sk-|AKIA)[\w-]{10,}"
    r")"
)
FORBIDDEN_DATA_KEY_RE = re.compile(
    r"(?i)^(?:"
    + "|".join(
        [
            "licensee",
            "owner" + "_name",
            "owner" + "_addr",
            "holder",
            "issued_to",
            "permittee",
            "applicant_name",
            "mailing_addr",
            "mail_address",
            "home" + "_phone",
            "personal" + "_email",
            "s" + "sn",
            "social_security" + "_number",
            "mooring_holder",
            "vessel_owner",
        ]
    )
    + r")$"
)


def _iter_repo_files() -> list[Path]:
    files: list[Path] = [p for p in EXTRA_FILES if p.is_file()]
    for area in SCAN_DIRS:
        base = ROOT / area
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
                files.append(p)
    return files


class DeepPrivacyRegressionTests(unittest.TestCase):
    def test_no_staff_folders_notion_urls_local_paths_or_contacts(self) -> None:
        violations: list[str] = []
        checks = (
            ("staff_folder", STAFF_FOLDER_RE),
            ("notion_url", NOTION_RE),
            ("local_path", LOCAL_PATH_RE),
            ("contact_or_secret", CONTACT_SECRET_RE),
        )
        for path in _iter_repo_files():
            rel = str(path.relative_to(ROOT))
            text = path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                for label, pattern in checks:
                    match = pattern.search(line)
                    if match:
                        violations.append(f"{rel}:{lineno} [{label}] {match.group(0)!r}")
        self.assertEqual(violations, [], "Deep privacy violations detected:\n" + "\n".join(violations))

    def test_no_forbidden_holder_or_owner_keys_in_data_artifacts(self) -> None:
        violations: list[str] = []
        for path in sorted((ROOT / "products").rglob("data/*")):
            if not path.is_file():
                continue
            rel = str(path.relative_to(ROOT))
            if path.suffix == ".csv":
                with path.open(encoding="utf-8", newline="") as handle:
                    header = next(csv.reader(handle, strict=True), [])
                for col in header:
                    if FORBIDDEN_DATA_KEY_RE.match(col):
                        violations.append(f"{rel} CSV column {col!r}")
            elif path.suffix == ".geojson":
                gj = json.loads(path.read_text(encoding="utf-8"))
                for idx, feat in enumerate(gj.get("features", [])):
                    for key in feat.get("properties", {}):
                        if FORBIDDEN_DATA_KEY_RE.match(key):
                            violations.append(f"{rel} feature[{idx}] property {key!r}")
            elif path.suffix == ".json":
                obj = json.loads(path.read_text(encoding="utf-8"))
                rows = obj if isinstance(obj, list) else [obj]
                for idx, row in enumerate(rows):
                    if isinstance(row, dict):
                        for key in row:
                            if FORBIDDEN_DATA_KEY_RE.match(key):
                                violations.append(f"{rel} row[{idx}] key {key!r}")
        self.assertEqual(violations, [], "Forbidden data keys detected:\n" + "\n".join(violations))

    def test_excluded_and_candidate_records_leak_no_distributions(self) -> None:
        index = json.loads((ROOT / "releases" / "v1" / "index.json").read_text(encoding="utf-8"))
        for rec in index["records"]:
            if rec["status"] in ("excluded", "candidate"):
                dist = rec["distribution"]
                self.assertEqual(dist["kind"], "metadata", f"{rec['id']} must be metadata-only")
                self.assertEqual(set(dist.keys()), {"kind", "reason"}, f"{rec['id']} leaked distribution keys")


if __name__ == "__main__":
    unittest.main()
