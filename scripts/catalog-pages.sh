#!/usr/bin/env bash
set -euo pipefail

url="${PAGES_URL:-https://town-of-provincetown.github.io/data-catalog}"
url="${url%/}"
run="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
sha="${GITHUB_SHA:-$(git rev-parse HEAD)}"
remote="${CATALOG_GIT_REMOTE:-origin}"
hold="refs/tags/production-hold"
# The Pages cache ignores query strings and can keep an old copy for 10 minutes
# at each of two layers. Allow both before treating a release as failed.
settle_seconds="${PAGES_SETTLE_SECONDS:-1200}"
wait_interval="${PAGES_WAIT_INTERVAL:-5}"
wait_attempts="${PAGES_WAIT_ATTEMPTS:-$((settle_seconds / 5))}"
artifact_wait_attempts="${ARTIFACT_WAIT_ATTEMPTS:-30}"
artifact_wait_interval="${ARTIFACT_WAIT_INTERVAL:-2}"

tip() { git ls-remote "$remote" "$1" | cut -f1; }

marker() { curl -fsS --max-time 15 "$url/publication.txt?run=$run-$RANDOM"; }

# A Pages edge may still serve this deployment's preview after the byte check.
# Never wait through a different publication or accept an unreadable marker.
confirm_marker() {
  local attempt current
  for ((attempt = 1; ; attempt++)); do
    current="$(marker)" || { echo "Production marker fetch failed" >&2; return 1; }
    case "$current" in
      "$run-production") return 0 ;;
      "$run-preview") echo "Still seeing this run's preview after verification ($attempt)" >&2 ;;
      *) echo "Unexpected publication marker after verification" >&2; return 1 ;;
    esac
    if ((attempt >= 3 && $(date +%s) >= ${PAGES_DEADLINE:-0})); then return 1; fi
    sleep "$wait_interval"
  done
}

wait_for() {
  local expected="$1"
  local attempt current=""
  for ((attempt = 1; attempt <= wait_attempts; attempt++)); do
    current="$(marker 2>/dev/null || true)"
    if [[ "$current" == "$expected" ]]; then
      return 0
    fi
    if [[ -n "${PAGES_DEADLINE:-}" ]] && (($(date +%s) >= PAGES_DEADLINE)); then break; fi
    if ((attempt < wait_attempts)); then
      sleep "$wait_interval"
    fi
  done
  echo "Timed out waiting for live publication marker $expected (last=$current)" >&2
  return 1
}

check_head_and_hold() {
  local head_tip hold_tip
  head_tip="$(tip refs/heads/production)"
  test "$head_tip" = "$sha"
  hold_tip="$(tip "$hold")"
  test -z "$hold_tip"
}

validate_release_bundle() {
  local target="$1"
  local prior_dir="${2:-}"
  if [[ "${ROLLING_FORECAST:-false}" == true ]]; then
    python -B -m scripts.rolling_forecast verify "$target" "${prior_dir:?Missing prior release}"
  elif [[ -f forecast/release-candidate.json ]]; then
    if [[ -n "$prior_dir" ]]; then
      python -B -m scripts.release_catalog "$target" "$prior_dir"
    else
      python -B -m scripts.release_catalog "$target"
    fi
    jq -e '.simulated_outage == false and .summary.total_feeds > 0 and .summary.fresh == .summary.total_feeds and all(.feeds[]; .status == "fresh" and (.expires_at | fromdateiso8601) > now)' "$target/data/operational-health.json" >/dev/null
  else
    if [[ -n "$prior_dir" ]]; then
      python -B -m scripts.release_catalog --allow-expired-baseline "$target" "$prior_dir"
    else
      python -B -m scripts.release_catalog --allow-expired-baseline "$target"
    fi
    jq -e '.simulated_outage == false and .summary.total_feeds > 0' "$target/data/operational-health.json" >/dev/null
  fi
}

capture_prior() {
  python -B -m scripts.pages_snapshot capture prior
  if [[ "${SPATIAL_FORECAST:-false}" == true ]]; then
    python -B -m forecast.spatial.pages retain prior
  fi
}

preserve_live_baseline() {
  python -B - <<'PY'
import json
import shutil
import tempfile
from pathlib import Path

from forecast.snapshot import restore
from forecast.timegrid import parse_utc
from forecast.validator import validate_health_report

prior_data = Path("prior/data")
browser_data = Path("browser/data")
prior_forecasts = prior_data / "forecasts"
browser_forecasts = browser_data / "forecasts"

prior_idx = json.loads((prior_forecasts / "index.json").read_text(encoding="utf-8"))
browser_idx = json.loads((browser_forecasts / "index.json").read_text(encoding="utf-8"))

prior_ds = prior_idx["datasets"]
browser_ds = browser_idx["datasets"]
prior_has_newer_forecast = any(
    prior_ds[d]["current_run"] > browser_ds[d]["current_run"]
    for d in prior_ds
    if d in browser_ds
)
browser_has_newer_forecast = any(
    browser_ds[d]["current_run"] > prior_ds[d]["current_run"]
    for d in browser_ds
    if d in prior_ds
)

prior_health_path = prior_data / "operational-health.json"
browser_health_path = browser_data / "operational-health.json"
prior_health = json.loads(prior_health_path.read_text(encoding="utf-8"))
validate_health_report(prior_health)
browser_health = json.loads(browser_health_path.read_text(encoding="utf-8"))
use_prior_health = (
    prior_health.get("simulated_outage") is False
    and parse_utc(prior_health["generated_at"]) > parse_utc(browser_health["generated_at"])
)

if prior_has_newer_forecast and not browser_has_newer_forecast:
    if use_prior_health:
        restore(prior_data, browser_data)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            staging_dir = Path(tmp)
            shutil.copytree(prior_forecasts, staging_dir / "forecasts")
            restore(staging_dir, browser_data)
elif use_prior_health:
    with tempfile.TemporaryDirectory() as tmp:
        staging_dir = Path(tmp)
        shutil.copyfile(prior_health_path, staging_dir / "operational-health.json")
        restore(staging_dir, browser_data)
PY
}

case "${1:-}" in
  wait-artifact)
    name="${2:?Expected artifact name}"
    endpoint="repos/${GITHUB_REPOSITORY:?}/actions/runs/${GITHUB_RUN_ID:?}/artifacts"
    for ((attempt = 1; attempt <= artifact_wait_attempts; attempt++)); do
      if ! payload="$(gh api --paginate "$endpoint")"; then
        if ((attempt < artifact_wait_attempts)); then
          sleep "$artifact_wait_interval"
          continue
        fi
        echo "Failed querying artifacts for run $GITHUB_RUN_ID" >&2
        exit 1
      fi
      count=$(printf '%s\n' "$payload" | jq -s --arg name "$name" '[.[].artifacts[] | select(.name == $name and .expired == false)] | length')
      if [[ "$count" -eq 1 ]]; then
        echo "Found artifact $name in run $GITHUB_RUN_ID"
        exit 0
      fi
      if [[ "$count" -gt 1 ]]; then
        echo "Multiple artifacts named $name found in run $GITHUB_RUN_ID (count=$count)" >&2
        exit 1
      fi
      if ((attempt < artifact_wait_attempts)); then
        sleep "$artifact_wait_interval"
      fi
    done
    echo "Timed out waiting for artifact $name in run $GITHUB_RUN_ID" >&2
    exit 1
    ;;

  capture-models)
    check_head_and_hold
    test ! -f forecast/release-candidate.json
    capture_prior
    test "$(cat prior/revision.txt)" = "$sha"
    ;;

  preview)
    check_head_and_hold
    rm -rf preview candidate
    source_dir=browser
    if [[ "${ROLLING_FORECAST:-false}" == true ]]; then
      source_dir=rolling
      test "$(cat prior/revision.txt)" = "$sha"
    else
      rm -rf prior
      capture_prior
      if [[ ! -f forecast/release-candidate.json ]]; then
        preserve_live_baseline
      fi
    fi
    validate_release_bundle "$source_dir" prior
    if [[ "${SPATIAL_FORECAST:-false}" == true ]]; then
      python -B -m forecast.spatial.pages attach "$source_dir" prior
    fi
    cp -R prior preview
    rm -rf preview/staging
    mkdir -p preview/staging
    cp -R "$source_dir"/. preview/staging/
    rm -rf preview/staging/__pycache__
    printf '%s\n' "$sha" > preview/staging/revision.txt
    printf '%s-staging\n' "$sha" > preview/staging/publication.txt
    printf '%s-preview\n' "$run" > preview/publication.txt
    cp -R "$source_dir" candidate
    rm -rf candidate/staging candidate/__pycache__
    mkdir -p candidate/staging
    cp -R "$source_dir"/. candidate/staging/
    rm -rf candidate/staging/__pycache__
    printf '%s\n' "$sha" > candidate/revision.txt
    printf '%s-production\n' "$run" > candidate/publication.txt
    printf '%s\n' "$sha" > candidate/staging/revision.txt
    printf '%s-staging\n' "$sha" > candidate/staging/publication.txt
    python -B -m scripts.pages_snapshot verify prior
    digest=$(python -B -m scripts.pages_snapshot digest candidate)
    if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
      printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
    fi
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      printf 'Package digest %s\n' "$digest" >> "$GITHUB_STEP_SUMMARY"
      if [[ -f forecast/release-candidate.json ]]; then
        cat forecast/release-candidate.json >> "$GITHUB_STEP_SUMMARY"
      fi
    fi
    ;;

  staged)
    wait_for "$run-preview"
    python -B -m scripts.pages_snapshot verify preview
    current_marker="$(marker)"
    test "$current_marker" = "$run-preview"
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      digest="$(python -B -m scripts.pages_snapshot digest candidate)"
      printf 'Verified staged preview for %s at %s/staging/ (digest %s).\n' "$sha" "$url" "$digest" >> "$GITHUB_STEP_SUMMARY"
    fi
    ;;

  guard)
    check_head_and_hold
    validate_release_bundle candidate prior
    if [[ "${SPATIAL_FORECAST:-false}" == true ]]; then
      python -B -m forecast.spatial.pages check candidate prior
    fi
    current_marker="$(marker)"
    test "$current_marker" = "$run-preview"
    python -B -m scripts.pages_snapshot verify preview
    current_marker="$(marker)"
    test "$current_marker" = "$run-preview"
    ;;

  confirm)
    # Stay inside the job that checked the approved preview and downloaded digest.
    # Retry only verification, never the deployment or data import.
    # Both passes share one deadline so that the job can still set a hold.
    export PAGES_DEADLINE="$(($(date +%s) + settle_seconds))"
    for pass in 1 2; do
      check_head_and_hold
      test "$(python -B -m scripts.pages_snapshot digest candidate)" = "${DIGEST:?Missing approved digest}"
      validate_release_bundle candidate prior
      if bash "$0" verify; then
        check_head_and_hold
        confirm_marker
        check_head_and_hold
        echo "Verified approved live catalog $sha on pass $pass"
        exit 0
      fi
    done
    exit 1 ;;

  verify)
    wait_for "$run-production"
    python -B -m scripts.pages_snapshot verify-production candidate
    confirm_marker
    ;;

  failed)
    echo "::error::Catalog production held. Review deployment and dataset state."
    head_tip="$(tip refs/heads/production)"
    test "$head_tip" = "$sha"
    current_hold="$(tip "$hold")"
    if [[ -z "$current_hold" ]]; then
      git push "$remote" "$sha:$hold"
    else
      test "$current_hold" = "$sha"
    fi
    python -B -m scripts.release_catalog --allow-expired-baseline prior
    live_marker="$(marker 2>/dev/null || true)"
    case "$live_marker" in
      "$run-preview") python -B -m scripts.pages_snapshot verify preview ;;
      "$run-production")
        test "$(tip refs/heads/production)" = "$sha"
        test "$(marker)" = "$run-production"
        echo "restore=true" >> "$GITHUB_OUTPUT" ;;
      *) echo "Unknown or newer publication. Keep the hold." >&2; exit 1 ;;
    esac
    ;;

  restored)
    wait_for "$run-preview"
    python -B -m scripts.pages_snapshot verify-restored preview
    ;;

  *)
    echo "Usage: $0 {wait-artifact <name>|capture-models|preview|staged|guard|confirm|verify|failed|restored}" >&2
    exit 2
    ;;
esac
