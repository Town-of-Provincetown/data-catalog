/**
 * Server-side Davis WeatherLink v2 HTTP client (#132).
 * Exposes getCurrent() and getHistoric(startIso, endIso) with managed secrets,
 * URL/header/error scrubbing, and bounded retries for 429 and transient errors.
 */

import { utcToDavisEpoch } from '../../observations/contract.mjs';

const DEFAULT_BASE_URL = 'https://api.weatherlink.com/v2';

export function scrubSensitiveText(text, secrets = []) {
  let out = String(text ?? '');
  for (const sec of secrets) {
    if (sec && String(sec).length >= 3) {
      out = out.split(String(sec)).join('[REDACTED]');
    }
  }
  out = out.replace(/(api[-_]?key|api[-_]?secret|x-api-secret|authorization)=([^&\s]+)/gi, '$1=[REDACTED]');
  out = out.replace(/(https?:\/\/)([^:@\s]+):([^@\s]+)@/gi, '$1[REDACTED]:[REDACTED]@');
  return out;
}

export class DavisWeatherLinkClient {
  constructor({
    apiKey = process.env.WEATHERLINK_API_KEY,
    apiSecret = process.env.WEATHERLINK_API_SECRET,
    stationId = process.env.WEATHERLINK_STATION_ID,
    baseUrl = DEFAULT_BASE_URL,
    fetchImpl = globalThis.fetch,
    sleepImpl = ms => new Promise(resolve => setTimeout(resolve, ms)),
    maxRetries = 3,
    backoffMs = [250, 750, 1500],
    timeoutMs = 15000,
  } = {}) {
    this._apiKey = apiKey;
    this._apiSecret = apiSecret;
    this._stationId = stationId;
    this._baseUrl = baseUrl.replace(/\/+$/, '');
    this._fetch = fetchImpl;
    this._sleep = sleepImpl;
    this._maxRetries = maxRetries;
    this._backoffMs = backoffMs;
    this._timeoutMs = timeoutMs;
  }

  _requireSecrets(stationIdOverride = null) {
    const sid = stationIdOverride ?? this._stationId;
    if (!this._apiKey || !this._apiSecret || !sid) {
      throw new Error('Missing managed Davis WeatherLink credentials or station binding');
    }
    return { apiKey: this._apiKey, apiSecret: this._apiSecret, stationId: sid };
  }

  _secretList(stationIdOverride = null) {
    return [this._apiKey, this._apiSecret, stationIdOverride ?? this._stationId].filter(Boolean);
  }

  async _request(pathSegment, queryParams = {}, stationIdOverride = null) {
    const { apiKey, apiSecret } = this._requireSecrets(stationIdOverride);
    const params = new URLSearchParams({ ...queryParams, 'api-key': apiKey });
    const url = `${this._baseUrl}${pathSegment}?${params.toString()}`;
    const secrets = this._secretList(stationIdOverride);

    for (let attempt = 0; attempt <= this._maxRetries; attempt += 1) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), this._timeoutMs);
      try {
        const resp = await this._fetch(url, {
          method: 'GET',
          headers: {
            Accept: 'application/json',
            'X-Api-Secret': apiSecret,
          },
          signal: controller.signal,
        });
        clearTimeout(timer);

        if (resp.ok) {
          return await resp.json();
        }
        const retryable = resp.status === 429 || (resp.status >= 500 && resp.status <= 599);
        if (retryable && attempt < this._maxRetries) {
          const retryAfterHeader = resp.headers?.get?.('retry-after');
          const retryMs =
            retryAfterHeader && /^\d+$/.test(retryAfterHeader)
              ? Math.min(Number(retryAfterHeader) * 1000, 10000)
              : this._backoffMs[Math.min(attempt, this._backoffMs.length - 1)];
          await this._sleep(retryMs);
          continue;
        }
        throw new Error(`Davis WeatherLink HTTP ${resp.status} for ${scrubSensitiveText(pathSegment, secrets)}`);
      } catch (err) {
        clearTimeout(timer);
        if (attempt < this._maxRetries && !/HTTP 40[0134]/.test(String(err?.message || ''))) {
          const waitMs = this._backoffMs[Math.min(attempt, this._backoffMs.length - 1)];
          await this._sleep(waitMs);
          continue;
        }
        throw new Error(scrubSensitiveText(err?.message || 'Davis request failed', secrets));
      }
    }
    throw new Error('Davis WeatherLink request exhausted retries');
  }

  async getCurrent(stationId = null) {
    const { stationId: sid } = this._requireSecrets(stationId);
    return this._request(`/current/${encodeURIComponent(sid)}`, {}, sid);
  }

  async getHistoric(arg1, arg2, arg3 = null) {
    let stationId = null;
    let startIso;
    let endIso;
    if (arg3 !== null) {
      stationId = arg1;
      startIso = arg2;
      endIso = arg3;
    } else {
      startIso = arg1;
      endIso = arg2;
    }
    const { stationId: sid } = this._requireSecrets(stationId);
    const startEpoch = utcToDavisEpoch(startIso);
    const endEpoch = utcToDavisEpoch(endIso);
    if (endEpoch <= startEpoch) {
      throw new Error('Historic window end must be strictly after start');
    }
    if (endEpoch - startEpoch > 86400) {
      throw new Error('Davis WeatherLink historic query exceeds 24-hour (86400s) window limit');
    }
    return this._request(
      `/historic/${encodeURIComponent(sid)}`,
      {
        'start-timestamp': String(startEpoch),
        'end-timestamp': String(endEpoch),
      },
      sid
    );
  }
}
