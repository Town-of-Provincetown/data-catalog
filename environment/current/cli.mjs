/**
 * One-shot CLI entrypoint for Railway 5-minute WeatherLink current cron (#132, #139).
 */

import { MemoryObservationStore } from '../../observations/contract.mjs';
import { openWeatherLinkStore } from '../archive/pg_db.mjs';
import { DavisWeatherLinkClient, scrubSensitiveText } from './davis_client.mjs';
import { collectCurrentOnce } from './collector.mjs';

const args = new Set(process.argv.slice(2));
const fixtureMode = args.has('--fixture');

async function main() {
  const opened = fixtureMode ? null : await openWeatherLinkStore();
  const store = opened?.store ?? new MemoryObservationStore({ mode: 'test' });
  const client = fixtureMode
    ? {
        async getCurrent() {
          return {
            synthetic: true,
            sensors: [
              {
                sensor_type: 45,
                data: [
                  {
                    ts: 1767225600,
                    wind_speed_last: 12,
                    wind_speed_avg_last_2_min: 11,
                    wind_speed_avg_last_10_min: 10.5,
                    wind_speed_hi_last_10_min: 16,
                    wind_dir_last: 350,
                    temp: 35.2,
                    hum: 74,
                    dew_point: 28.0,
                    rain_rate_last_in: 0,
                  },
                ],
              },
              {
                sensor_type: 242,
                data: [
                  {
                    ts: 1767225600,
                    bar_sea_level: 29.95,
                    bar_absolute: 29.92,
                    bar_trend: -0.04,
                  },
                ],
              },
            ],
          };
        },
      }
    : new DavisWeatherLinkClient();

  try {
    const res = await collectCurrentOnce({
      client,
      store,
      now: fixtureMode ? new Date('2026-01-01T00:01:00Z') : new Date(),
      priorHealth: opened ? await store.latestHealthEvent('weather.observed-harbor') : null,
      mode: fixtureMode ? 'test' : 'live',
    });
    if (opened) await store.recordHealthEvent(res.health);
    console.log(scrubSensitiveText(JSON.stringify(res)));
    process.exitCode = res.ok ? 0 : 1;
  } finally {
    await opened?.close();
  }
}

main().catch(err => {
  console.error(scrubSensitiveText(err?.message || 'CLI failure'));
  process.exit(1);
});
