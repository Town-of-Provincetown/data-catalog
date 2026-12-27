"""The register itself: what each dataset is, who publishes it, and the small public files kept in Git."""
from __future__ import annotations

import csv
from functools import lru_cache
import json
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
MAX_ROWS = 200


def _order(edition: str) -> tuple[str, int]:
    day, _, number = edition.partition(".")
    return day, int(number or 0)


@lru_cache(maxsize=1)
def records() -> dict[str, dict]:
    """The newest usable edition of each dataset. An excluded edition never replaces an approved one."""
    newest: dict[str, dict] = {}
    for path in sorted((ROOT / "products").glob("*/records/*/*.json")):
        record = json.loads(path.read_text())
        record["_folder"] = path.parents[2]
        held = newest.get(record["id"])
        rank = (record["status"] != "excluded", _order(record["edition"]))
        if not held or rank > (held["status"] != "excluded", _order(held["edition"])):
            newest[record["id"]] = record
    return newest


def _brief(record: dict) -> dict:
    return {"id": record["id"], "title": record["title"], "provider": record["provider"],
            "status": record["status"], "access": record["rights"]["access"],
            "synthetic": record["synthetic"], "can_read_rows": _readable(record)}


def _readable(record: dict) -> bool:
    return (record["status"] == "approved" and record["rights"]["access"] == "public"
            and record["distribution"].get("kind") == "file"
            and str(record["distribution"].get("path", "")).endswith((".csv", ".json", ".geojson")))


def search(query: str, limit: int) -> dict:
    words = query.lower().split()
    scored = []
    for record in records().values():
        name = f"{record['id']} {record['title']}".lower()
        body = json.dumps({key: value for key, value in record.items() if key != "_folder"}).lower()
        if all(word in body for word in words):
            scored.append((-sum(word in name for word in words), record["id"], record))
    scored.sort(key=lambda entry: entry[:2])
    return {"found": len(scored), "datasets": [_brief(record) for *_, record in scored[:limit]]}


def describe(dataset: str, rows: int, contains: str) -> dict:
    record = records().get(dataset)
    if not record:
        raise ToolError(f"There is no dataset '{dataset}'. Use search_catalog to find the id.")
    result = {key: value for key, value in record.items() if key != "_folder"}
    if not rows:
        return {"record": result}
    if not _readable(record):
        raise ToolError(f"'{dataset}' has no public file to read here. Ask again with rows set to 0 to see "
                        "where the data lives and who to ask.")
    folder = record["_folder"].resolve()
    path = (folder / record["distribution"]["path"]).resolve()
    if not path.is_relative_to(folder):
        raise ToolError("This record points outside its folder, so the file was not read.")
    text = path.read_text()
    if path.suffix == ".csv":
        items = list(csv.DictReader(text.splitlines()))
    else:
        body = json.loads(text)
        if isinstance(body, dict) and body.get("type") == "FeatureCollection":
            items = body["features"]
        else:
            items = body if isinstance(body, list) else [body]
    if contains:
        items = [item for item in items if contains.lower() in json.dumps(item).lower()]
    return {"id": dataset, "edition": record["edition"], "synthetic": record["synthetic"],
            "quality": record.get("quality"), "attribution": record["rights"].get("attribution"),
            "matching_rows": len(items), "rows": items[:rows]}
