"""Combined Railway S3 publication, atomic rollback, and rejection drills (#206)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from forecast.spatial.builder import build_spatial_artifacts
from forecast.spatial.manifest import (
    DEFAULT_RAILWAY_BASE_URL,
    build_combined_manifest,
    build_spatial_assets,
)
from forecast.spatial.validator import (
    SpatialValidationError,
    validate_freshness,
    validate_spatial_bundle,
    verify_artifact_checksums,
)
from maps.pipeline.config import PipelineConfig
from maps.pipeline.io import build_builder_s3_stores
from maps.pipeline.publish import publish_candidate_s3
from maps.pipeline.rollback import rollback_published_s3
from maps.pipeline.stage import stage_candidate_s3

RAILWAY_PROJECT_ID = "fc8ed281-ca3d-4d88-bb30-27974c2c5df2"
RAILWAY_ENV_ID = "d0c1bbbd-6563-4211-8eec-a29b9abdec84"
RAILWAY_BUILDER_SERVICE_ID = "f9919885-d15e-430e-bebc-089b7469406d"


def fetch_railway_builder_env(*, token: str | None = None) -> dict[str, str]:
    """Fetch maps-builder runtime variables into memory (never log or persist)."""
    tok = token or os.environ.get("RAILWAY_API_TOKEN")
    if not tok:
        raise RuntimeError("RAILWAY_API_TOKEN environment variable is required")
    query = (
        f'query {{ variables(projectId: "{RAILWAY_PROJECT_ID}", '
        f'environmentId: "{RAILWAY_ENV_ID}", '
        f'serviceId: "{RAILWAY_BUILDER_SERVICE_ID}") }}'
    )
    req = urllib.request.Request(
        "https://backboard.railway.com/graphql/v2",
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
            "User-Agent": "TownOfProvincetown-DataCatalog/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    raw_vars = payload.get("data", {}).get("variables")
    if not isinstance(raw_vars, dict) or not raw_vars:
        raise RuntimeError("Railway GraphQL returned no variables for maps-builder")
    return {str(k): str(v) for k, v in raw_vars.items()}


def fetch_live_manifest(
    *,
    edition: str = "current",
    base_url: str = DEFAULT_RAILWAY_BASE_URL,
) -> dict[str, Any]:
    """Fetch live current pointer or immutable edition manifest over HTTPS."""
    base = base_url.rstrip("/")
    if edition == "current":
        with urllib.request.urlopen(f"{base}/v1/maps/manifests/current.json", timeout=20) as resp:
            ptr = json.loads(resp.read().decode("utf-8"))
        edition = ptr["edition"]
    with urllib.request.urlopen(
        f"{base}/v1/maps/manifests/{edition}/manifest.json", timeout=20
    ) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ensure_cached_prior_assets(
    base_manifest: dict[str, Any],
    *,
    skip_ids: set[str],
    cache_dir: Path,
) -> dict[str, Path]:
    """Ensure every unchanged hosted asset in base_manifest is cached locally and SHA-verified."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, Path] = {}
    for asset in base_manifest.get("assets", []):
        if asset.get("delivery_mode") != "hosted":
            continue
        aid = asset["id"]
        if aid in skip_ids:
            continue
        expected_sha = asset["sha256"]
        expected_size = int(asset["size_bytes"])
        filename = str(asset["url"]).rsplit("/", 1)[-1]
        local_path = cache_dir / f"{aid}__{asset['edition']}__{filename}"
        valid = False
        if local_path.is_file() and local_path.stat().st_size == expected_size:
            h = hashlib.sha256()
            with local_path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    h.update(chunk)
            valid = h.hexdigest() == expected_sha
        if not valid:
            req = urllib.request.Request(
                asset["url"],
                headers={"User-Agent": "TownOfProvincetown-DataCatalog/1.0"},
            )
            h = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=180) as resp, local_path.open("wb") as out:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
            if local_path.stat().st_size != expected_size or h.hexdigest() != expected_sha:
                local_path.unlink(missing_ok=True)
                raise RuntimeError(f"Cached prior asset checksum/size mismatch for {aid}")
        artifacts[aid] = local_path
    return artifacts


def publish_spatial_to_railway(
    *,
    edition: str = "2026-12-16.6",
    base_edition: str = "current",
    catalog_root: Path | str = ".",
    base_url: str = DEFAULT_RAILWAY_BASE_URL,
    cache_dir: Path | str = "/tmp/ptown_maps_cache",
    catalog_revision: str | None = None,
    build_id: str | None = None,
) -> dict[str, Any]:
    """Build V5.3 spatial packs, combine with base_manifest, stage, and publish to Railway S3."""
    root = Path(catalog_root)
    with tempfile.TemporaryDirectory(prefix="ptown-m6-build-") as tmp_str:
        tmp_dir = Path(tmp_str)
        built = build_spatial_artifacts(
            edition=edition,
            catalog_root=root,
            pack_out_dir=tmp_dir,
            write_repo_artifacts=True,
        )
        validate_spatial_bundle(built["packs"], enforce_freshness=False)
        verify_artifact_checksums(tmp_dir, built["asset_summaries"])

        base_manifest = fetch_live_manifest(edition=base_edition, base_url=base_url)
        new_assets = build_spatial_assets(built, edition=edition, base_url=base_url)
        combined = build_combined_manifest(
            base_manifest,
            new_assets,
            edition=edition,
            catalog_root=root,
            catalog_revision=catalog_revision,
        )

        new_ids = {a["id"] for a in new_assets}
        artifacts_map = _ensure_cached_prior_assets(
            base_manifest, skip_ids=new_ids, cache_dir=Path(cache_dir)
        )
        for a in new_assets:
            filename = str(a["url"]).rsplit("/", 1)[-1]
            artifacts_map[a["id"]] = tmp_dir / filename

        env_vars = fetch_railway_builder_env()
        cfg = PipelineConfig.from_env(env_vars, backend="s3")
        cand_store, pub_store = build_builder_s3_stores(cfg)

        bid = build_id or f"m6-{edition.replace('.', '-')}"
        staged = stage_candidate_s3(
            cand_store,
            build_id=bid,
            manifest=combined,
            artifacts=artifacts_map,
        )
        published = publish_candidate_s3(
            cand_store,
            pub_store,
            build_id=bid,
            edition=edition,
            catalog_root=root,
            actor="m6-spatial-publisher",
        )
        return {
            "edition": edition,
            "staged": staged,
            "published": published,
            "asset_count": len(combined["assets"]),
            "new_assets": sorted(new_ids),
        }


def drill_rollback_on_railway(
    *,
    target_edition: str,
    expected_current: str,
    catalog_root: Path | str = ".",
) -> dict[str, Any]:
    """Execute live Railway S3 pointer rollback to target_edition."""
    env_vars = fetch_railway_builder_env()
    cfg = PipelineConfig.from_env(env_vars, backend="s3")
    _, pub_store = build_builder_s3_stores(cfg)
    return rollback_published_s3(
        pub_store,
        target_edition,
        expected_current=expected_current,
        catalog_root=catalog_root,
        actor="m6-rollback-drill",
    )


def verify_rejection_guards(built: dict[str, Any], pack_dir: Path | str) -> dict[str, bool]:
    """Verify corrupt checksum and stale/expired run rejection fail closed."""
    bad_summary = json.loads(json.dumps(built["asset_summaries"]))
    first_id = next(iter(bad_summary))
    bad_summary[first_id]["sha256"] = "0" * 64
    corrupt_rejected = False
    try:
        verify_artifact_checksums(pack_dir, bad_summary)
    except SpatialValidationError:
        corrupt_rejected = True

    stale_rejected = False
    try:
        first_pack = next(iter(built["packs"].values()))
        validate_freshness(first_pack)
    except SpatialValidationError:
        stale_rejected = True

    return {
        "corrupt_checksum_rejected": corrupt_rejected,
        "stale_run_rejected": stale_rejected,
    }
