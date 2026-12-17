"""CLI for Town of Provincetown V5.3 spatial weather pipeline (#206)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from forecast.spatial.audit import run_source_audit
from forecast.spatial.builder import build_spatial_artifacts, load_spatial_bundle
from forecast.spatial.publish import (
    drill_rollback_on_railway,
    publish_spatial_to_railway,
    verify_rejection_guards,
)
from forecast.spatial.validator import validate_spatial_bundle, verify_artifact_checksums


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="V5.3 spatial weather pipeline (#206)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("audit", help="Run #119-#123 source and license audit")

    p_build = sub.add_parser("build", help="Build spatial packs and bandwidth report")
    p_build.add_argument("--edition", default="2026-12-16.6")
    p_build.add_argument("--out-dir", type=Path, default=None)

    p_val = sub.add_parser("validate", help="Validate built packs and rejection guards")
    p_val.add_argument("--out-dir", type=Path, required=True)

    p_pub = sub.add_parser("publish", help="Publish combined edition to live Railway S3")
    p_pub.add_argument("--edition", default="2026-12-16.6")
    p_pub.add_argument("--base-edition", default="current")
    p_pub.add_argument("--catalog-revision", default=None)

    p_rb = sub.add_parser("rollback", help="Rollback live Railway pointer")
    p_rb.add_argument("--target", required=True)
    p_rb.add_argument("--expected-current", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "audit":
        print(json.dumps(run_source_audit("."), indent=2))
        return 0
    if args.cmd == "build":
        res = build_spatial_artifacts(
            edition=args.edition,
            pack_out_dir=args.out_dir,
            write_repo_artifacts=True,
        )
        print(json.dumps(res["bandwidth_report"], indent=2))
        return 0
    if args.cmd == "validate":
        res = build_spatial_artifacts(pack_out_dir=args.out_dir, write_repo_artifacts=False)
        packs = load_spatial_bundle(args.out_dir)
        val = validate_spatial_bundle(packs, enforce_freshness=False)
        verify_artifact_checksums(args.out_dir, res["asset_summaries"])
        guards = verify_rejection_guards(res, args.out_dir)
        print(json.dumps({"validation": val, "guards": guards}, indent=2))
        return 0 if all(guards.values()) else 1
    if args.cmd == "publish":
        res = publish_spatial_to_railway(
            edition=args.edition,
            base_edition=args.base_edition,
            catalog_revision=args.catalog_revision,
        )
        print(json.dumps(res, indent=2, default=str))
        return 0
    if args.cmd == "rollback":
        res = drill_rollback_on_railway(
            target_edition=args.target,
            expected_current=args.expected_current,
        )
        print(json.dumps(res, indent=2, default=str))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
