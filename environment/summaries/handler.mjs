/**
 * Read-only WeatherLink summary handler (#134).
 * Computes summaries cleanly from store.range() without calling any Davis endpoint.
 */

import { easternDayWindowUtc, easternHoursInDay, easternMonthWindowUtc, buildPeriodSummary } from './aggregator.mjs';

export async function getWeatherSummaries({
  store,
  station = 'harbor-weather',
  periodKind = 'daily',
  period = null, // YYYY-MM-DD (daily or hourly breakdown of day) or YYYY-MM (monthly)
  startUtc = null,
  endUtc = null,
  pageLimit = 500,
} = {}) {
  if (!store || typeof store.range !== 'function') {
    throw new Error('getWeatherSummaries requires a valid store exposing range()');
  }
  if (periodKind === 'daily') {
    const win = easternDayWindowUtc(period);
    const summary = await buildPeriodSummary({
      store,
      station,
      periodKind: 'daily',
      periodLabelEastern: win.period_label_eastern,
      windowStartUtc: win.window_start_utc,
      windowEndUtc: win.window_end_utc,
      pageLimit,
    });
    return { version: 1, dataset: 'weather.summary-harbor', station, summaries: [summary] };
  }
  if (periodKind === 'hourly') {
    const hours = easternHoursInDay(period);
    const summaries = [];
    for (const h of hours) {
      summaries.push(
        await buildPeriodSummary({
          store,
          station,
          periodKind: 'hourly',
          periodLabelEastern: h.period_label_eastern,
          windowStartUtc: h.window_start_utc,
          windowEndUtc: h.window_end_utc,
          pageLimit,
        })
      );
    }
    return { version: 1, dataset: 'weather.summary-harbor', station, summaries };
  }
  if (periodKind === 'monthly') {
    const win = easternMonthWindowUtc(period);
    const summary = await buildPeriodSummary({
      store,
      station,
      periodKind: 'monthly',
      periodLabelEastern: win.period_label_eastern,
      windowStartUtc: win.window_start_utc,
      windowEndUtc: win.window_end_utc,
      pageLimit,
    });
    return { version: 1, dataset: 'weather.summary-harbor', station, summaries: [summary] };
  }
  if (startUtc && endUtc) {
    const summary = await buildPeriodSummary({
      store,
      station,
      periodKind,
      periodLabelEastern: period || startUtc.slice(0, 10),
      windowStartUtc: startUtc,
      windowEndUtc: endUtc,
      pageLimit,
    });
    return { version: 1, dataset: 'weather.summary-harbor', station, summaries: [summary] };
  }
  throw new Error(`Unsupported summary query periodKind=${periodKind}`);
}
