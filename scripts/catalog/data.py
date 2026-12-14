"""Discovery, schema validation and deterministic release-review output."""

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 5 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pairs(items):
    result = dict(items)
    require(len(result) == len(items), "duplicate JSON key")
    return result


def number(text):
    result = float(text)
    require(math.isfinite(result), "non-finite JSON number")
    return result


def load(path):
    require(path.stat().st_size <= MAX_BYTES, f"{path.name} exceeds the Git size limit")
    return json.loads(
        path.read_text(encoding="utf-8"),
        object_pairs_hook=pairs,
        parse_constant=number,
        parse_float=number,
    )


def validator(name):
    spec = load(ROOT / "schemas" / "v1" / f"{name}.schema.json")
    Draft202012Validator.check_schema(spec)
    return Draft202012Validator(spec, format_checker=FormatChecker())


def identity(record):
    return record["id"], record["edition"]


def validate(schema, value, path):
    error = next(schema.iter_errors(value), None)
    if error:
        # Do not echo possibly private values from a rejected record into CI logs.
        raise ValueError(f"{path} {error.json_path} failed {error.validator}")


@dataclass
class Catalog:
    root: Path
    records: list
    manifests: dict
    expected: set

    @classmethod
    def read(cls, root=ROOT):
        schemas = {name: validator(name) for name in ("record", "dependencies")}
        records, manifests = [], {}
        for folder in ("products", "inventory"):
            for file in sorted((root / folder).rglob("*")):
                path = file.relative_to(root)
                require(not file.is_symlink(), f"{path} cannot be a symlink")
                if not file.is_file():
                    continue
                require(len(path.parts) >= 3, f"{path} needs a survey key")
                key = path.parts[1]
                require(re.fullmatch("[a-z][a-z0-9]*(-[a-z0-9]+)*", key), f"{path} invalid survey key")
                if folder == "products" and path.parts[2] == "records":
                    record = load(file)
                    validate(schemas["record"], record, path)
                    expected = Path(
                        "products", record["owner"], "records", record["id"], record["edition"] + ".json"
                    )
                    require(expected == path, f"{path} ID, edition or owner mismatch")
                    records.append(record)
                elif folder == "inventory" and file.name == "dependencies.json":
                    entry = load(file)
                    validate(schemas["dependencies"], entry, path)
                    require(
                        len(path.parts) == 3 and entry["consumer"] == key, f"{path} consumer mismatch"
                    )
                    manifests[key] = entry
                elif folder == "products" and file.suffix == ".json" and path.parts[2] != "data":
                    extra = load(file)
                    require(
                        not isinstance(extra, dict) or not {"id", "edition"} <= extra.keys(),
                        f"{path} place editions under records/",
                    )
        census = root / "inventory/coverage/keys.json"
        if census.exists():
            keys = load(census)
            require(
                isinstance(keys, list)
                and keys
                and all(isinstance(k, str) and re.fullmatch("[a-z][a-z0-9-]*", k) for k in keys)
                and len(keys) == len(set(keys)),
                "invalid coverage ledger",
            )
        else:
            inventory = (root / "docs/inventory.md").read_text(encoding="utf-8")
            keys = re.findall(r"^\| [^|]+ \| \x60([a-z0-9-]+)\x60 \|", inventory, re.MULTILINE)
            require(keys, "no survey keys found in the inventory")
        return cls(root, sorted(records, key=identity), manifests, set(keys))

    def artifact(self, record):
        base = self.root / "products" / record["owner"]
        path = Path(record["distribution"]["path"])
        require(
            not path.is_absolute()
            and path.parts[:1] == ("data",)
            and ".." not in path.parts
            and (base / path).resolve().is_relative_to(base / "data"),
            f"{identity(record)} unsafe distribution path",
        )
        file = base / path
        require(
            file.is_file() and file.stat().st_size <= MAX_BYTES,
            f"{identity(record)} missing or oversized file",
        )
        return file

    def outputs(self):
        missing = sorted(self.expected - self.manifests.keys())
        extra = sorted(self.manifests.keys() - self.expected)
        index = {"schema_version": 1, "records": self.records, "dependencies": self.manifests}
        coverage = {
            "missing": missing,
            "unexpected": extra,
            "unapproved": [identity(r) for r in self.records if r["status"] == "candidate"],
        }
        summary = [
            "# Catalog review",
            "",
            (f"{len(self.records)} editions, {len(self.manifests)} consumer manifests."),
            "",
            "| ID | Edition | Owner | Status |",
            "| --- | --- | --- | --- |",
        ]
        for r in self.records:
            summary.append("| " + " | ".join(r[k] for k in ("id", "edition", "owner", "status")) + " |")
        summary += [
            "",
            "Missing surveys — " + (", ".join(missing) or "none"),
            "Additional surveys — " + (", ".join(extra) or "none"),
        ]

        def encode(data):
            return json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"

        return {
            "index.json": encode(index),
            "coverage.json": encode(coverage),
            "summary.md": "\n".join(summary) + "\n",
        }
