-- Every NWPS water level forecast run for PVHM3, and how each did at high tide.

CREATE TABLE IF NOT EXISTS water_forecast_runs (
  issued_at TIMESTAMPTZ NOT NULL,
  content_hash TEXT NOT NULL,
  -- [[UTC time, ft MLLW], ...]
  points JSONB NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('nwps', 'iem')),
  first_retrieved_at TIMESTAMPTZ NOT NULL,
  -- Mean recent miss (forecast minus observed, ft) known when the run came out.
  recent_miss_ft DOUBLE PRECISION,
  -- True when recent_miss_ft was set as the run arrived. False when worked out later.
  recent_miss_live BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (issued_at, content_hash)
);

CREATE TABLE IF NOT EXISTS water_forecast_highs (
  high_at TIMESTAMPTZ PRIMARY KEY,
  tide_ft DOUBLE PRECISION NOT NULL,
  -- Highest pier gauge reading near the predicted high, converted to ft MLLW. Null when the gauge has a gap.
  observed_ft DOUBLE PRECISION,
  observed_at TIMESTAMPTZ,
  provisional BOOLEAN NOT NULL DEFAULT TRUE,
  checked_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS water_forecast_scores (
  high_at TIMESTAMPTZ NOT NULL REFERENCES water_forecast_highs(high_at) ON DELETE RESTRICT,
  issued_at TIMESTAMPTZ NOT NULL,
  content_hash TEXT NOT NULL,
  forecast_ft DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (high_at, issued_at, content_hash),
  FOREIGN KEY (issued_at, content_hash) REFERENCES water_forecast_runs(issued_at, content_hash) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_water_forecast_highs_observed
  ON water_forecast_highs (observed_ft DESC) WHERE observed_ft IS NOT NULL;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'obs_read') THEN
    GRANT SELECT ON water_forecast_runs, water_forecast_highs, water_forecast_scores TO obs_read;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'obs_write') THEN
    GRANT SELECT, INSERT, UPDATE ON water_forecast_runs, water_forecast_highs, water_forecast_scores TO obs_write;
  END IF;
END $$;
