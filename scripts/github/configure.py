"""Verify or install Town-of-Provincetown/data-catalog protections with gh."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = "Town-of-Provincetown/data-catalog"
ROOT = Path(__file__).resolve().parents[2]
POLICY = json.loads((ROOT / ".github/rulesets/protect-production.json").read_text())
MERGE = {
    "allow_auto_merge": True,
    "allow_squash_merge": True,
    "allow_merge_commit": False,
    "allow_rebase_merge": False,
    "delete_branch_on_merge": True,
}
SECURITY = {
    "security_and_analysis": {
        "secret_scanning": {"status": "enabled"},
        "secret_scanning_push_protection": {"status": "enabled"},
    }
}


def api(path="", method="GET", data=None):
    cmd = ["gh", "api", "--hostname", "github.com", "--method", method, f"repos/{REPO}{path}"]
    if data is not None:
        cmd.extend(["--input", "-"])
    result = subprocess.run(
        cmd, text=True, input=json.dumps(data) if data else None, capture_output=True, check=False
    )
    if result.returncode:
        raise RuntimeError(f"{method} {path or REPO} failed. {result.stderr.strip()}")
    return json.loads(result.stdout)


def matches(actual, desired):
    """Allow GitHub response metadata but require the configured values and list membership."""
    if isinstance(desired, dict):
        return isinstance(actual, dict) and all(
            key in actual and matches(actual[key], value) for key, value in desired.items()
        )
    if isinstance(desired, list):
        return (
            isinstance(actual, list)
            and len(desired) == len(actual)
            and all(any(matches(entry, item) for entry in actual) for item in desired)
        )
    return actual == desired


def preflight():
    if api()["default_branch"] != "production":
        raise RuntimeError(
            "Expected production as the default branch. Review the policy before applying."
        )
    sha = api("/branches/production")["commit"]["sha"]
    if api("/codeowners/errors?ref=production")["errors"]:
        raise RuntimeError("Resolve CODEOWNERS errors first.")
    runs = api(f"/commits/{sha}/check-runs?filter=latest&per_page=100")["check_runs"]
    checks = next(
        rule["parameters"]["required_status_checks"]
        for rule in POLICY["rules"]
        if rule["type"] == "required_status_checks"
    )
    for check in checks:
        found = [
            run
            for run in runs
            if run["name"] == check["context"]
            and run["app"]["id"] == check["integration_id"]
            and run["head_sha"] == sha
        ]
        if len(found) != 1 or found[0]["conclusion"] != "success":
            raise RuntimeError(f"Wait for a successful and unique {check['context']} on {sha}.")
    print(f"Verified CODEOWNERS and {len(checks)} successful Actions checks on production at {sha}.")
    return sha


def protect(apply, sha):
    current = api("/rulesets?includes_parents=false&per_page=100")
    existing = [item for item in current if item["name"] == POLICY["name"]]
    if len(existing) > 1 or len(current) == 100:
        raise RuntimeError("Ambiguous ruleset inventory. Inspect the repository settings.")
    if not existing:
        if not apply:
            raise RuntimeError("Protect production is absent.")
        if api("/branches/production")["commit"]["sha"] != sha:
            raise RuntimeError("Production changed during verification. Run again.")
        item = api("/rulesets", "POST", POLICY)
    else:
        item = existing[0]
    ruleset = api(f"/rulesets/{item['id']}")
    if not matches(ruleset, POLICY):
        raise RuntimeError("Existing ruleset differs. Review manually to avoid overwriting protection.")
    effective = api("/rules/branches/production?per_page=100")
    types = {rule["type"] for rule in effective if rule.get("ruleset_id") == item["id"]}
    if not types.issuperset(rule["type"] for rule in POLICY["rules"]):
        raise RuntimeError("GitHub does not yet report every rule as effective on production.")
    print("Verified active production ruleset.")


def configure(apply=False):
    sha = preflight()
    failures = []
    try:
        protect(apply, sha)
    except RuntimeError as exc:
        failures.append(str(exc))
    for label, settings in (("Merge options", MERGE), ("Secret scanning and push protection", SECURITY)):
        try:
            if not matches(api(), settings) and apply:
                api("", "PATCH", settings)
            if not matches(api(), settings):
                raise RuntimeError(f"{label} are missing or not visible to this account.")
            print(f"{label} verified.")
        except RuntimeError as exc:
            failures.append(str(exc))
    if failures:
        raise RuntimeError("\n".join(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="create missing protection and apply settings"
    )
    try:
        configure(parser.parse_args().apply)
    except (RuntimeError, OSError) as error:
        sys.exit(str(error))
