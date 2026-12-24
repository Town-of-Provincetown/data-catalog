"""Bounded anonymous station capture for historical playback only.

Retain observation gaps and stale evidence. Never substitute the current
forecast for a missing earlier issuance, or use this data for live displays.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import re
from urllib.request import Request, build_opener

from products.water.usgs import (
    USER_AGENT, USGS_SERIES_ID, USGS_SITE_ID, build_continuous_url,
    parse_iso_utc, parse_usgs_feature,
)
from .public_monitor import NoRedirect
from .timegrid import format_utc as iso

NWPS = 'https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow'
TIDES = 'https://api.tidesandcurrents.noaa.gov/api/prod/datagetter'
WIND = 'https://api.weather.gov/stations/KPVC/observations'
MAX_BYTES = 4 * 1024 * 1024
NWPS_CREDIT = 'NOAA National Water Prediction Service (NWPS)'
SERIES = {
    'water.observed': ('nwps', 'PVHM3', 'observation', NWPS_CREDIT, 1200),
    'water.forecast': ('nwps', 'PVHM3', 'forecast', NWPS_CREDIT, 21600),
    'water.astronomical': ('coops', '8446121', 'astronomical', 'NOAA CO-OPS', 86400),
    'water.observed-usgs-macmillan': ('usgs', USGS_SITE_ID, 'observation',
        'U.S. Geological Survey (USGS) National Water Information System, station '
        + USGS_SITE_ID + ', via Town of Provincetown', 1200),
    'wind.observed': ('kpvc', 'KPVC', 'observation', 'NOAA National Weather Service', 5400),
}


def fetch(url):
    req = Request(url, headers={'User-Agent': USER_AGENT})
    with build_opener(NoRedirect).open(req, timeout=12) as response:
        return response.read(MAX_BYTES + 1)


def requests(start, end, horizon):
    return {
        'nwps': NWPS,
        'coops': (TIDES + '?product=predictions&application=ptown-harbor-tools'
                  '&station=8446121&datum=MLLW&units=english&time_zone=gmt&format=json'
                  f'&begin_date={start:%Y%m%d}&end_date={horizon:%Y%m%d}'),
        'usgs': build_continuous_url(iso(start), iso(end), limit=500),
        'kpvc': f'{WIND}?start={iso(start)}&end={iso(end)}&limit=500',
    }


def value(raw):
    if isinstance(raw, str) and re.fullmatch(r'-?\d+(?:\.\d+)?', raw):
        raw = float(raw)
    if type(raw) in (float, int) and math.isfinite(raw) and raw > -900:
        return raw
    return None


def wind(field, unit='km_h-1', maximum=math.inf):
    number = value(field.get('value'))
    if (not field.get('synthetic') and field.get('unitCode') == 'wmoUnit:' + unit
            and field.get('qualityControl') == 'V' and number is not None
            and 0 <= number <= maximum):
        return number
    return None


def rows(source, kind, doc, retrieved):
    if source == 'nwps':
        block = doc['forecast' if kind == 'forecast' else 'observed']
        if block.get('synthetic') or block['primaryName'] != 'Tide Height' or block['primaryUnits'] != 'ft':
            return
        for row in block['data']:
            if not row.get('synthetic'):
                yield row['validTime'], dict(value=value(row.get('primary')), quality=None)
    elif source == 'coops':
        for row in doc['predictions']:
            if not row.get('synthetic'):
                yield row['t'].replace(' ', 'T') + ':00Z', dict(value=value(row['v']), quality=None)
    elif source == 'usgs':
        for feature in doc['features']:
            if feature['properties']['time_series_id'] != USGS_SERIES_ID:
                raise ValueError
            item = parse_usgs_feature(feature, retrieved_at=retrieved)
            if item['approval_status'] not in ('Approved', 'Provisional'):
                continue
            qualifier = item['qualifier']
            if qualifier is not None and not re.fullmatch(r"[\w,. '\[\]-]{0,128}", qualifier):
                raise ValueError
            yield item['observed_at'], dict(
                value=value(feature['properties']['value']),
                quality=dict(approval=item['approval_status'], qualifier=qualifier),
                provider_revised_at=item['provider_revised_at'])
    else:
        for feature in doc['features']:
            p = feature['properties']
            if (p['station'] != WIND.rsplit('/', 1)[0] or feature.get('synthetic')
                    or p.get('synthetic')):
                continue
            quality = {}
            for key, field in [('speed', 'windSpeed'), ('gust', 'windGust'), ('direction', 'windDirection')]:
                code = (p.get(field) or {}).get('qualityControl')
                quality[key] = code if isinstance(code, str) and re.fullmatch('[A-Z]', code) else None
            yield p['timestamp'], dict(
                value=wind(p.get('windSpeed') or {}), quality=quality,
                gust=wind(p.get('windGust') or {}),
                direction=wind(p.get('windDirection') or {}, 'degree_(angle)', 360))


def series(config, url, doc, start, end, horizon, now):
    source, station, kind, credit, ttl = config
    water = station != 'KPVC'
    result = dict(station=station, kind=kind, source=url, attribution=credit,
                  retrieved_at=iso(now), issued_at=None, status='missing', points=[],
                  reference_at=None, expires_at=None, units='ft' if water else 'km/h',
                  datum=None)
    if water:
        result.update(datum='NAVD88' if source == 'usgs' else 'MLLW',
                      epoch='1988' if source == 'usgs' else '1983-2001')
    else:
        result.update(direction_units='degrees')
    if doc is None:
        return result
    try:
        issued = None
        if kind == 'forecast':
            issued = parse_iso_utc(doc['forecast']['issuedTime'])
            if issued > now:
                return result
        points = {}
        for stamp, sample in rows(source, kind, doc, iso(now)):
            t = parse_iso_utc(stamp)
            if not start <= t < (end if kind == 'observation' else horizon) or (issued and t < issued):
                continue
            if t in points and points[t] != sample:
                points[t] = dict(value=None, quality=None)
            else:
                points[t] = sample
        if not points or not any(s['value'] is not None for s in points.values()):
            return result
        reference = max(points) if kind == 'observation' else issued or now
        expiry = reference + timedelta(seconds=ttl)
        result.update(points=[dict(valid_at=iso(t), **points[t]) for t in sorted(points)],
                      issued_at=iso(issued) if issued else None,
                      status='stale' if now >= expiry else 'fresh',
                      reference_at=iso(reference), expires_at=iso(expiry))
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        pass
    return result


def capture(*, get=fetch, now=None, day=None, days=1):
    """Read two hours of observations and 72 h of guidance, or up to two completed UTC days."""
    if type(days) is not int or days not in (1, 2) or (day is None and days != 1):
        raise ValueError("Invalid historical window")
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    start, end, horizon = now - timedelta(hours=2), now, now + timedelta(hours=72)
    if day is not None:
        start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
        end = horizon = start + timedelta(days=days)
        if end > now:
            raise ValueError('Incomplete UTC day')
    urls = requests(start, end, horizon)

    def load(url):
        try:
            raw = get(url)
            if len(raw) > MAX_BYTES:
                return None
            doc = json.loads(raw)
            # NWS supplies a cursor to *older* reports even on short bounded
            # responses. Retain exact points only, never follow cursor URLs.
            if url.startswith(WIND) and len(doc['features']) >= 500:
                return None
            if (not doc.get('synthetic')
                    and not any(link.get('rel') == 'next' for link in doc.get('links', []))):
                return doc
        except Exception:
            # No agency error bodies, headers or URLs in logs. Isolate outages.
            pass
        return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        docs = dict(zip(urls, pool.map(load, urls.values())))
    return {key: series(cfg, urls[cfg[0]], docs[cfg[0]], start, end, horizon, now)
            for key, cfg in SERIES.items()}
