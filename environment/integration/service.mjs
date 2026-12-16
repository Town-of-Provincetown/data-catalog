/**
 * Multi-station WeatherLink service registry, access control, direct-URL denial, and read-only handlers (#135).
 */

import { PUBLIC_FIELDS, STAFF_ONLY_FIELDS, RESTRICTED_FIELDS, projectByAccessTier } from '../contract/contract.mjs';
import { getLatestReading } from '../current/handler.mjs';
import { getHistoryRange, getMonthlyExport } from '../archive/handler.mjs';
import { getWeatherSummaries } from '../summaries/handler.mjs';

const BLOCKED_DIRECT_FIELDS = new Set([...STAFF_ONLY_FIELDS, ...RESTRICTED_FIELDS, 'station_id', 'did', 'lsid', 'tx_id']);

export class WeatherLinkServiceRouter {
  constructor({ store } = {}) {
    if (!store) throw new Error('WeatherLinkServiceRouter requires a store');
    this.store = store;
    this.stations = new Map();
  }

  registerStation({
    station,
    title,
    edition = '2026-12-15.1',
    status = 'candidate',
    access = 'public',
    synthetic = false,
    location = { latitude: 42.0497, longitude: -70.1822 },
  }) {
    const isPublished = status === 'approved' && access === 'public';
    const base = `/v1/environment/stations/${station}`;
    this.stations.set(station, {
      station,
      provider: 'Town of Provincetown via Davis WeatherLink',
      steward: 'Town of Provincetown Harbormaster',
      title,
      edition,
      status,
      access,
      synthetic,
      location,
      attribution: 'Town of Provincetown via Davis WeatherLink',
      permitted_fields: [...PUBLIC_FIELDS],
      links: {
        self: base,
        latest: isPublished ? `${base}/latest` : null,
        history: isPublished ? `${base}/history` : null,
        summaries: isPublished ? `${base}/summaries` : null,
        exports: isPublished ? `${base}/exports` : null,
      },
    });
  }

  _requireStationAndPermitted(station, query = {}) {
    const reg = this.stations.get(station);
    if (!reg) {
      return { status: 404, error: { code: 'station_not_found', message: `Unknown station ${station}` } };
    }
    const requestedFields = query.fields ? String(query.fields).split(',').map(s => s.trim()) : [];
    const tier = query.tier ? String(query.tier) : 'public';
    if (tier !== 'public' || requestedFields.some(f => BLOCKED_DIRECT_FIELDS.has(f))) {
      return {
        status: 403,
        error: { code: 'access_restricted', message: 'Requested tier or diagnostic/device field is restricted from public access' },
      };
    }
    if (reg.access === 'restricted' || reg.access === 'staff-only' || reg.status === 'excluded') {
      return { status: 403, error: { code: 'access_restricted', message: 'Station access is restricted' } };
    }
    if (reg.status !== 'approved') {
      return {
        status: 403,
        error: {
          code: 'candidate_metadata_only',
          message: 'WeatherLink candidate station is metadata-only pending Davis v2 credentials and steward release',
        },
      };
    }
    return { status: 200, reg };
  }

  async handle(path, { query = {}, now = new Date() } = {}) {
    const m = /^\/v1\/environment\/stations\/([a-z0-9-]+)(?:\/(latest|history|summaries|exports))?$/.exec(path);
    if (!m) {
      return { status: 404, body: { error: { code: 'not_found', message: 'Unknown route' } } };
    }
    const [, station, route] = m;
    const reg = this.stations.get(station);
    if (!route) {
      if (!reg) return { status: 404, body: { error: { code: 'station_not_found', message: 'Unknown station' } } };
      if (reg.access === 'restricted' || reg.access === 'staff-only') {
        return { status: 403, body: { error: { code: 'access_restricted', message: 'Station access restricted' } } };
      }
      return { status: 200, body: { version: 1, ...reg } };
    }

    const gate = this._requireStationAndPermitted(station, query);
    if (gate.status !== 200) {
      return { status: gate.status, body: { version: 1, error: gate.error } };
    }

    if (route === 'latest') {
      return {
        status: 200,
        body: getLatestReading({ store: this.store, station, now, maxAgeSeconds: 900 }),
      };
    }
    if (route === 'history') {
      const res = await getHistoryRange({
        store: this.store,
        station,
        start: query.start,
        end: query.end,
        kind: query.kind || 'archive',
        cursor: query.cursor || null,
        limit: query.limit ? Number(query.limit) : 500,
      });
      res.rows = res.rows.map(r => projectByAccessTier(r, 'public'));
      return { status: 200, body: res };
    }
    if (route === 'summaries') {
      const res = await getWeatherSummaries({
        store: this.store,
        station,
        periodKind: query.period_kind || 'daily',
        period: query.period,
      });
      return { status: 200, body: res };
    }
    if (route === 'exports') {
      const { exported, manifest } = await getMonthlyExport({
        store: this.store,
        station,
        yearMonth: query.month || '2026-12',
        format: query.format || 'json',
      });
      return { status: 200, body: { exported, manifest } };
    }
    return { status: 404, body: { error: { code: 'not_found', message: 'Unsupported route' } } };
  }
}
