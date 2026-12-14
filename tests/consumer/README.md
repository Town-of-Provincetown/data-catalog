# V2 Consumer Comparison & Verification Harness

Reusable checks for Milestone 2 consumer migrations (`#39`–`#71`). Run from the `data-catalog` repository root using Python 3.12+ (`-B` avoids writing `__pycache__` inside the checkout).

## Commands

```sh
python -B -m tests.consumer.harness version <pin-manifest.json>
python -B -m tests.consumer.harness stale-feed <feed-check.json>
python -B -m tests.consumer.harness unavailable-input <fixture.json>
python -B -m tests.consumer.harness confidentiality <file-or-dir>...
python -B -m tests.consumer.harness offline <offline-manifest.json> [--base-dir <dir>]
python -B -m tests.consumer.harness rollback <rollback-transcript.json>
python -B -m tests.consumer.harness compare <before.json> <after.json> [--tolerance 1e-6]
python -B -m tests.consumer.harness evidence --consumer <key> --v2-issue <#NN> --pr-url <url> --environment <env> --results-json <results.json>
```

## Subcommand Contracts

- **`version`**: Verifies `release_version == "v1.0.0"`, `schema_version == 1`, non-deferred consumer status, non-excluded catalog records, and `file` artifact SHA-256 digests against [`migrations/v2/baseline/pin.json`](../../migrations/v2/baseline/pin.json) and [`releases/v1/index.json`](../../releases/v1/index.json).
- **`stale-feed`**: Evaluates `source_timestamp` vs `checked_at` (UTC) against the record's `update.max_age_seconds`. Flags an HTTP 200 response with a stale observation as `stale` (non-zero exit).
- **`unavailable-input`**: Verifies `http_error`, `timeout`, `malformed`, `empty_payload`, or `missing_file` cases surface an explicit error/degraded state and never silently fall back to synthetic data.
- **`confidentiality`**: Scans files for catalog `PRIVATE` patterns, internal filesystem paths, forbidden PII columns, and leaked payloads from restricted metadata-only records.
- **`offline`**: Verifies offline bundle SHA-256 digests on disk, rejects unpinned `runtime_urls`, and requires `synthetic_labeled: true` on `synthetic: true` records.
- **`rollback`**: Verifies a rollback transcript preserves the prior binding, restores the expected prior release/checksum, and leaves immutable catalog files unchanged.
- **`compare`**: Compares `before` and `after` snapshots at identical `location`, `time_utc`, `time_local_tz`, `datum`, `crs`, and `synthetic` metadata with numeric tolerance.
- **`evidence`**: Formats a sanitized Markdown table ready to post on the consumer's V2 GitHub issue.

## Running the Baseline & Harness Test Suite

```sh
TMPDIR=/private/tmp /tmp/catalog-venv/bin/python -B -m unittest discover -s tests/consumer -v
```
