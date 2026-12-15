-- Source access/retention registry and least-privilege role grants (#143, #139)

CREATE TABLE IF NOT EXISTS obs_source_policies (
  source TEXT PRIMARY KEY CHECK (source IN ('usgs', 'weatherlink', 'synthetic')),
  public_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
  staff_only_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
  restricted_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
  retention_policy TEXT NOT NULL DEFAULT 'indefinite',
  allow_public_export BOOLEAN NOT NULL DEFAULT TRUE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO obs_source_policies (source, public_fields, staff_only_fields, restricted_fields, retention_policy, allow_public_export)
VALUES
  (
    'usgs',
    '["gage_height_ft_navd88"]'::jsonb,
    '[]'::jsonb,
    '[]'::jsonb,
    'indefinite',
    TRUE
  ),
  (
    'weatherlink',
    '["wind_speed_kt","wind_speed_avg_2m_kt","wind_speed_avg_10m_kt","wind_gust_kt","wind_gust_2m_kt","wind_from_deg_true","wind_gust_from_deg_true","temp_f","temp_hi_f","temp_lo_f","rh_pct","dew_point_f","bar_sea_level_inhg","bar_sea_level_hpa","bar_absolute_inhg","bar_trend_inhg_3h","rain_rate_in_hr","rain_in","rain_day_cumulative_in","solar_wm2","uv_index"]'::jsonb,
    '["battery_status","rx_state"]'::jsonb,
    '["station_id","did","lsid","tx_id"]'::jsonb,
    'indefinite',
    TRUE
  ),
  (
    'synthetic',
    '[]'::jsonb,
    '[]'::jsonb,
    '["station_id","did","lsid","tx_id"]'::jsonb,
    'ephemeral-test',
    FALSE
  )
ON CONFLICT (source) DO UPDATE SET
  public_fields = EXCLUDED.public_fields,
  staff_only_fields = EXCLUDED.staff_only_fields,
  restricted_fields = EXCLUDED.restricted_fields,
  retention_policy = EXCLUDED.retention_policy,
  allow_public_export = EXCLUDED.allow_public_export,
  updated_at = NOW();

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'obs_read') THEN
    GRANT USAGE ON SCHEMA public TO obs_read;
    GRANT SELECT ON ALL TABLES IN SCHEMA public TO obs_read;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO obs_read;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'obs_write') THEN
    GRANT USAGE ON SCHEMA public TO obs_write;
    GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO obs_write;
    GRANT DELETE ON obs_locks TO obs_write;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO obs_write;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE ON TABLES TO obs_write;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO obs_write;
  END IF;
END $$;
