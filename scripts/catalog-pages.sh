#!/usr/bin/env bash
set -euo pipefail
url=https://town-of-provincetown.github.io/data-catalog
run=$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT
hold=refs/tags/production-hold
tip() { git ls-remote origin "$1" | cut -f1; }
marker() { curl -fsS --max-time 15 "$url/publication.txt?run=$run-$RANDOM"; }
wait_for() {
  for i in {1..24}; do
    if [[ $(marker) == "$1" ]]; then return 0; fi
    sleep 5
  done
  return 1
}
fresh() {
  test "$(tip refs/heads/production)" = "$GITHUB_SHA"
  test "$(tip refs/heads/staging)" = "$STAGING"
  test "$(tip refs/heads/development)" = "$DEVELOPMENT"
  test -z "$(tip "$hold")"
  python -m scripts.release_catalog browser prior
  jq -e '.simulated_outage == false and .summary.total_feeds > 0 and .summary.fresh == .summary.total_feeds and all(.feeds[]; .status=="fresh" and (.expires_at|fromdateiso8601)>now)' browser/data/operational-health.json >/dev/null
}
case "$1" in
  preview)
    test "$(git rev-parse "$STAGING^{tree}")" = "$(git rev-parse "$GITHUB_SHA^{tree}")"
    python -m scripts.pages_snapshot capture prior
    fresh
    cp -R prior preview
    for stage in development staging; do
      mkdir "preview/$stage"
      ref=$STAGING
      if [[ $stage == development ]]; then ref=$DEVELOPMENT; fi
      git archive "$ref:browser" | tar -xf - -C "preview/$stage"
      if [[ $stage == staging ]]; then cp -R browser/. preview/staging/; fi
      echo "$ref" > "preview/$stage/revision.txt"
    done
    echo "$run-preview" > preview/publication.txt
    cp -R preview candidate
    cp -R browser/. candidate/
    echo "$run-production" > candidate/publication.txt
    echo "$GITHUB_SHA" > candidate/revision.txt
    python -m scripts.pages_snapshot verify prior ;;
  staged)
    wait_for "$run-preview"
    python -m scripts.pages_snapshot verify preview
    echo "Tested $STAGING for $GITHUB_SHA. Restore the verified preview root on failure. Never overwrite a later marker." >> "$GITHUB_STEP_SUMMARY" ;;
  guard)
    fresh
    test "$(marker)" = "$run-preview"
    python -m scripts.pages_snapshot verify preview
    test "$(marker)" = "$run-preview"
    git push origin "$GITHUB_SHA:$hold" ;;
  verify)
    wait_for "$run-production"
    python -m scripts.pages_snapshot verify candidate
    test "$(marker)" = "$run-production"
    git push --force-with-lease="$hold:$GITHUB_SHA" origin ":$hold" ;;
  failed)
    echo "::error::Catalog production held. Review deployment and dataset state."
    test "$(tip "$hold")" = "$GITHUB_SHA"
    test "$(tip refs/heads/production)" = "$GITHUB_SHA"
    case "$(marker)" in
      "$run-preview") python -m scripts.pages_snapshot verify preview ;;
      "$run-production")
        python -m scripts.release_catalog prior
        test "$(marker)" = "$run-production"
        echo restore=true >> "$GITHUB_OUTPUT" ;;
      *) exit 1 ;;
    esac ;;
  restored)
    wait_for "$run-preview"
    python -m scripts.pages_snapshot verify preview ;;
  *) exit 2 ;;
esac
