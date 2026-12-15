-- V4 Environmental Observations & Revisions Schema (#143)
-- Shared across USGS MacMillan Pier and Davis WeatherLink collectors, workers, and read API.

CREATE TABLE IF NOT EXISTS obs_schema_migrations (
  version TEXT PRIMARY KEY,
  checksum TEXT NOT NULL,
  applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS obs_series (
  series_id BIGSERIAL PRIMARY KEY,
  station TEXT NOT NULL CHECK (station ~ '^[a-z][a-z0-9-]*$'),
  sensor TEXT NOT NULL CHECK (sensor ~ '^[a-z][a-z0-9_-]*$'),
  source TEXT NOT NULL CHECK (source IN ('usgs', 'weatherlink', 'synthetic')),
  provider_series_id TEXT,
  dataset TEXT NOT NULL,
  edition TEXT NOT NULL,
  access_tier TEXT NOT NULL DEFAULT 'public' CHECK (access_tier IN ('public', 'staff-only', 'restricted')),
  retention_policy TEXT NOT NULL DEFAULT 'indefinite',
  synthetic BOOLEAN NOT NULL DEFAULT FALSE,
  vertical_reference_json JSONB,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (station, sensor, source)
);

CREATE TABLE IF NOT EXISTS obs_revisions (
  revision_id BIGSERIAL PRIMARY KEY,
  series_id BIGINT NOT NULL REFERENCES obs_series(series_id) ON DELETE RESTRICT,
  kind TEXT NOT NULL CHECK (kind IN ('current', 'archive', 'local', 'derived_summary', 'simulation')),
  observed_at TIMESTAMPTZ NOT NULL,
  interval_s INTEGER NOT NULL DEFAULT 0 CHECK (interval_s >= 0),
  window_start_at TIMESTAMPTZ,
  window_end_at TIMESTAMPTZ,
  revision_num INTEGER NOT NULL CHECK (revision_num >= 1),
  content_hash TEXT NOT NULL,
  provider_revised_at TIMESTAMPTZ NOT NULL,
  first_retrieved_at TIMESTAMPTZ NOT NULL,
  last_retrieved_at TIMESTAMPTZ NOT NULL,
  expires_at TIMESTAMPTZ,
  values_json JSONB NOT NULL,
  units_json JSONB NOT NULL DEFAULT '{}'::jsonb,
  quality TEXT NOT NULL CHECK (quality IN ('ok', 'provisional', 'approved', 'partial', 'suspect', 'missing', 'withdrawn')),
  approval_status TEXT,
  qualifier TEXT,
  permitted_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
  mapping_version TEXT NOT NULL,
  attribution TEXT NOT NULL,
  vertical_reference_json JSONB,
  is_withdrawn BOOLEAN NOT NULL DEFAULT FALSE,
  is_accepted BOOLEAN NOT NULL DEFAULT TRUE,
  UNIQUE (series_id, kind, observed_at, interval_s, revision_num),
  CHECK (window_end_at IS NULL OR window_start_at IS NULL OR window_end_at >= window_start_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_obs_revisions_one_accepted
  ON obs_revisions (series_id, kind, observed_at, interval_s)
  WHERE is_accepted = TRUE;

CREATE INDEX IF NOT EXISTS idx_obs_revisions_latest
  ON obs_revisions (series_id, kind, observed_at DESC)
  WHERE is_accepted = TRUE AND is_withdrawn = FALSE;

CREATE INDEX IF NOT EXISTS idx_obs_revisions_range
  ON obs_revisions (observed_at ASC, series_id ASC, kind ASC, interval_s ASC)
  WHERE is_accepted = TRUE;

CREATE TABLE IF NOT EXISTS obs_checkpoints (
  job_key TEXT PRIMARY KEY,
  checkpoint_json JSONB NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS obs_locks (
  lock_key TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS obs_summary_invalidation (
  invalidation_id BIGSERIAL PRIMARY KEY,
  station TEXT NOT NULL,
  source TEXT NOT NULL,
  min_observed_at TIMESTAMPTZ NOT NULL,
  max_observed_at TIMESTAMPTZ NOT NULL,
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processed')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  processed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_obs_invalidation_pending
  ON obs_summary_invalidation (station, source, status, min_observed_at)
  WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS obs_health_events (
  event_id BIGSERIAL PRIMARY KEY,
  feed_id TEXT NOT NULL,
  station TEXT NOT NULL,
  source TEXT NOT NULL,
  status TEXT NOT NULL,
  synthetic BOOLEAN NOT NULL DEFAULT FALSE,
  payload_json JSONB NOT NULL,
  recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_obs_health_latest
  ON obs_health_events (feed_id, recorded_at DESC);

CREATE TABLE IF NOT EXISTS obs_summaries (
  summary_id BIGSERIAL PRIMARY KEY,
  station TEXT NOT NULL,
  source TEXT NOT NULL,
  period_kind TEXT NOT NULL CHECK (period_kind IN ('hourly', 'daily', 'monthly')),
  period_label_eastern TEXT NOT NULL,
  window_start_utc TIMESTAMPTZ NOT NULL,
  window_end_utc TIMESTAMPTZ NOT NULL,
  parent_edition TEXT NOT NULL,
  calculation_version TEXT NOT NULL,
  summary_json JSONB NOT NULL,
  is_current BOOLEAN NOT NULL DEFAULT TRUE,
  computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (station, source, period_kind, period_label_eastern, parent_edition, calculation_version)
);
