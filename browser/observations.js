/* Station & Observation views for Town of Provincetown Data Catalog Browser (#146) */
(function (rootScope) {
  "use strict";

  const EASTERN_TZ = "America/New_York";
  const BLOCKED_KEYS = new Set(["station_id", "did", "lsid", "tx_id", "device_id", "battery_status", "rx_state"]);

  function formatUtcAndEastern(utcIso) {
    if (!utcIso || typeof utcIso !== "string") {
      return { utc: null, eastern: "Unknown", tzShort: "ET" };
    }
    const ms = Date.parse(utcIso);
    if (!Number.isFinite(ms)) {
      return { utc: utcIso, eastern: "Unknown", tzShort: "ET" };
    }
    const dt = new Date(ms);
    const fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: EASTERN_TZ,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
      timeZoneName: "short",
    });
    const parts = Object.fromEntries(fmt.formatToParts(dt).map((p) => [p.type, p.value]));
    const tzShort = parts.timeZoneName === "EDT" ? "EDT" : "EST";
    const offset = tzShort === "EDT" ? "-04:00" : "-05:00";
    const isoUtc = dt.toISOString().replace(/\.\d{3}Z$/, "Z");
    const eastern = `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute} ${tzShort} (${offset})`;
    return { utc: isoUtc, eastern, tzShort, offset };
  }

  function evaluateAgeAtReadTime(observedAtIso, expiresAtIso, maxAgeSeconds, nowMs) {
    const curMs = Number.isFinite(nowMs) ? nowMs : Date.now();
    if (!observedAtIso) {
      return { status: "missing", age_seconds: null, stale: true, expires_at: expiresAtIso || null };
    }
    const obsMs = Date.parse(observedAtIso);
    if (!Number.isFinite(obsMs)) {
      return { status: "missing", age_seconds: null, stale: true, expires_at: expiresAtIso || null };
    }
    const ageS = Math.max(0, Math.floor((curMs - obsMs) / 1000));
    const expMs = expiresAtIso ? Date.parse(expiresAtIso) : NaN;
    const stale =
      (Number.isFinite(expMs) && curMs > expMs) ||
      (typeof maxAgeSeconds === "number" && maxAgeSeconds > 0 && ageS > maxAgeSeconds);
    return {
      status: stale ? "stale" : "fresh",
      age_seconds: ageS,
      stale,
      expires_at: expiresAtIso || null,
    };
  }

  function scrubPublicValues(values) {
    const out = {};
    for (const [k, v] of Object.entries(values || {})) {
      if (BLOCKED_KEYS.has(k)) continue;
      out[k] = v;
    }
    return out;
  }

  function describeStationState(stationEntry, healthEntry, nowMs) {
    if (!stationEntry) return { badge: "unavailable", label: "Unavailable", candidateOnly: false };
    if (stationEntry.restricted) {
      return { badge: "failed", label: "Restricted — Access Denied", candidateOnly: true };
    }
    if (stationEntry.candidate_only) {
      return {
        badge: "candidate",
        label: "Candidate metadata only (no live or history data offered)",
        candidateOnly: true,
      };
    }
    if (healthEntry && healthEntry.status === "unreachable") {
      return { badge: "failed", label: "Live readings not available", candidateOnly: false };
    }
    if (!healthEntry && stationEntry.api_links && stationEntry.api_links.latest) {
      return { badge: "unknown", label: "Loading live readings", candidateOnly: false };
    }
    if (!healthEntry) {
      return { badge: "unknown", label: "Offline / No live health telemetry", candidateOnly: false };
    }
    if (healthEntry.status === "provider_failure" || healthEntry.upstream_offline) {
      return {
        badge: "failed",
        label: "Upstream offline — retaining last verified observation",
        candidateOnly: false,
      };
    }
    if (healthEntry.status === "missing_data") {
      return { badge: "failed", label: "Missing data", candidateOnly: false };
    }
    const fresh = evaluateAgeAtReadTime(
      healthEntry.last_observation || healthEntry.source_time,
      healthEntry.expires_at,
      stationEntry.max_age_seconds,
      nowMs
    );
    if (fresh.stale) {
      return {
        badge: "stale",
        label: `Stale (${fresh.age_seconds ?? "?"}s old; expired ${healthEntry.expires_at || "?"})`,
        candidateOnly: false,
      };
    }
    if (healthEntry.status === "partial") {
      return { badge: "stale", label: "Partial sensors online", candidateOnly: false };
    }
    return {
      badge: "fresh",
      label: `Fresh (${fresh.age_seconds ?? 0}s old)`,
      candidateOnly: false,
    };
  }

  function formatHistoryRows(rows, stepSeconds) {
    const cleaned = (rows || []).map((r) => {
      const ts = formatUtcAndEastern(r.observed_at);
      return {
        observed_at_utc: ts.utc,
        observed_at_eastern: ts.eastern,
        quality: r.quality || "unknown",
        values: scrubPublicValues(r.values),
        units: r.units || {},
      };
    });
    const gaps = [];
    const msList = cleaned
      .map((r) => Date.parse(r.observed_at_utc))
      .filter((n) => Number.isFinite(n))
      .sort((a, b) => a - b);
    if (stepSeconds && stepSeconds > 0) {
      for (let i = 1; i < msList.length; i += 1) {
        const diffS = Math.floor((msList[i] - msList[i - 1]) / 1000);
        if (diffS > stepSeconds) {
          const missing = Math.floor(diffS / stepSeconds) - 1;
          if (missing >= 1) {
            gaps.push({
              start_utc: new Date(msList[i - 1]).toISOString().replace(/\.\d{3}Z$/, "Z"),
              end_utc: new Date(msList[i]).toISOString().replace(/\.\d{3}Z$/, "Z"),
              missing_intervals: missing,
            });
          }
        }
      }
    }
    return { rows: cleaned, gaps };
  }

  // Fields shown in the live panel, in reading order: [sensor, field, label, unit, decimals].
  const LIVE_FIELDS = [
    ["outdoor", "wind_speed_avg_10m_kt", "Wind, 10-minute average", "kn", 0],
    ["outdoor", "wind_from_deg_true", "Wind from", "", 0],
    ["outdoor", "wind_gust_kt", "Gust, last 10 minutes", "kn", 0],
    ["outdoor", "temp_f", "Air temperature", "°F", 1],
    ["outdoor", "rh_pct", "Humidity", "%", 0],
    ["outdoor", "dew_point_f", "Dew point", "°F", 1],
    ["barometer", "bar_absolute_inhg", "Station pressure", "inHg", 2],
    ["barometer", "bar_trend_inhg_3h", "Pressure change, 3 hours", "inHg", 2],
    ["outdoor", "rain_rate_in_hr", "Rain rate", "in/hr", 2],
    ["outdoor", "rain_day_cumulative_in", "Rain today", "in", 2],
    ["gage_height", "gage_height_ft_navd88", "Water level", "ft NAVD88", 2],
  ];
  const COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];

  function formatLatestReadings(payload) {
    const out = [];
    const sensors = (payload && payload.sensors) || {};
    for (const [sensor, field, label, unit, decimals] of LIVE_FIELDS) {
      const entry = sensors[sensor];
      const value = entry && entry.values ? entry.values[field] : null;
      if (typeof value !== "number" || !Number.isFinite(value)) continue;
      let text = `${value.toFixed(decimals)}${unit ? ` ${unit}` : ""}`;
      if (field === "wind_from_deg_true") text = `${COMPASS[Math.round(value / 22.5) % 16]} (${text}° true)`;
      out.push({ label, text });
    }
    return out;
  }

  // Convert a latest response to the health shape that describeStationState reads.
  // Use the oldest sensor, so one late sensor makes the station stale.
  function healthFromLatest(payload) {
    const entries = Object.values((payload && payload.sensors) || {}).filter((s) => s && s.observed_at);
    if (!entries.length) return { status: "missing_data", upstream_offline: Boolean(payload && payload.upstream_offline) };
    const oldest = entries.reduce((a, b) => (Date.parse(a.observed_at) <= Date.parse(b.observed_at) ? a : b));
    return {
      status: payload.status,
      upstream_offline: Boolean(payload.upstream_offline),
      last_observation: oldest.observed_at,
      expires_at: oldest.expires_at || null,
    };
  }

  const exported = {
    formatLatestReadings,
    healthFromLatest,
    EASTERN_TZ,
    formatUtcAndEastern,
    evaluateAgeAtReadTime,
    scrubPublicValues,
    describeStationState,
    formatHistoryRows,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  }
  rootScope.ObservationsBrowser = exported;
})(typeof globalThis !== "undefined" ? globalThis : window);
