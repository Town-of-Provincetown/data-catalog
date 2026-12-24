/**
 * Opens the Town observation database for the WeatherLink workers.
 * The pg driver loads here only, so fixture runs and tests need no installed packages.
 */

import { WeatherLinkPgStore } from './pg_store.mjs';

const TIMESTAMPTZ_OID = 1184;

export async function openWeatherLinkStore({ dsn = process.env.OBS_DB_WRITE_URL, mode = 'live' } = {}) {
  if (!dsn) throw new Error('A live WeatherLink run requires OBS_DB_WRITE_URL');
  const { default: pg } = await import('pg');
  const types = {
    // The observation contract uses UTC strings that end in Z, not Date objects.
    getTypeParser(oid, format) {
      if (oid === TIMESTAMPTZ_OID && format !== 'binary') {
        const parse = pg.types.getTypeParser(oid, format);
        return value => parse(value).toISOString().replace('.000Z', 'Z');
      }
      return pg.types.getTypeParser(oid, format);
    },
  };
  const client = new pg.Client({ connectionString: dsn, types, connectionTimeoutMillis: 15000 });
  await client.connect();
  const db = {
    query: (sql, params) => client.query(sql, params),
    async withTransaction(fn) {
      await client.query('BEGIN');
      try {
        const out = await fn(db);
        await client.query('COMMIT');
        return out;
      } catch (err) {
        await client.query('ROLLBACK').catch(() => {});
        throw err;
      }
    },
  };
  return { store: new WeatherLinkPgStore({ db, mode }), close: () => client.end() };
}
