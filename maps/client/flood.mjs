/**
 * Shared connected-water reach, verified vertical datum, and building exposure client (#210, #211).
 * Zero-build ESM shared by data-catalog and harbormaster-forecast.
 */

export const BENCHMARK_STATION = 'NOAA NWPS PVHM3 / CO-OPS 8446121';
export const TIDAL_EPOCH = '1983-2001';
export const ORTHOMETRIC_EPOCH = '1988';
export const DOMAIN_BBOX_WGS84 = Object.freeze([-70.26, 42.02, -70.13, 42.10]);

export const VERIFIED_OFFSETS_FT = Object.freeze({
  NAVD88_MINUS_MLLW: 5.462,
  MLW_MINUS_MLLW: 0.328,
  NAVD88_MINUS_MLW: 5.134,
});

export const QUARANTINED_LEGACY_OFFSETS_FT = Object.freeze([5.28, 4.95]);
export const SUPPORTED_VERTICAL_DATUMS = Object.freeze(['NAVD88', 'MLLW', 'MLW']);
export const EXPOSURE_NOTICE = 'Potential exposure — not observed damage';
export const DEM_UNCERTAINTY_NOTICE = 'DEM vertical uncertainty (0.33 ft RMSE)';

export const FLOOD_GRID_SPECS = Object.freeze({
  core: Object.freeze({
    id: 'core',
    nx: 512,
    nz: 384,
    xMin: -8000.0,
    xMax: 8000.0,
    zMin: -6000.0,
    zMax: 6000.0,
    dx: 31.25,
    dz: 31.25,
    scaleFt: 0.02,
    nodata: -32768,
  }),
  town: Object.freeze({
    id: 'town',
    nx: 512,
    nz: 384,
    xMin: -20000.0,
    xMax: 12000.0,
    zMin: -14000.0,
    zMax: 10000.0,
    dx: 62.5,
    dz: 62.5,
    scaleFt: 0.02,
    nodata: -32768,
  }),
});

export const COVERAGE_OUTLIER_STRUCT_IDS = Object.freeze(['308222_864240']);

const HEIGHT_ABOVE_MLLW_FT = Object.freeze({
  MLLW: 0.0,
  MLW: 0.328,
  NAVD88: 5.462,
});

export class VerticalDatumError extends Error {
  constructor(message) {
    super(message);
    this.name = 'VerticalDatumError';
    this.code = 'VERTICAL_DATUM_ERROR';
  }
}

export function convertWaterLevel(
  valueFt,
  fromDatum,
  toDatum,
  { units = 'ft', epoch = null, lon = null, lat = null } = {},
) {
  if (typeof valueFt !== 'number' || !Number.isFinite(valueFt)) {
    throw new VerticalDatumError(`Water level must be a finite number, got ${valueFt}`);
  }
  if (units !== 'ft' && units !== 'ftUS') {
    throw new VerticalDatumError(`Unsupported vertical units: ${units}`);
  }
  if (!SUPPORTED_VERTICAL_DATUMS.includes(fromDatum)) {
    throw new VerticalDatumError(`Unsupported source datum: ${fromDatum}`);
  }
  if (!SUPPORTED_VERTICAL_DATUMS.includes(toDatum)) {
    throw new VerticalDatumError(`Unsupported target datum: ${toDatum}`);
  }
  if (epoch !== null && epoch !== undefined) {
    const clean = String(epoch).trim();
    if (!clean) throw new VerticalDatumError('Empty vertical epoch');
    if ((fromDatum === 'MLLW' || fromDatum === 'MLW') && clean !== TIDAL_EPOCH) {
      throw new VerticalDatumError(`Invalid tidal epoch ${clean}; expected ${TIDAL_EPOCH}`);
    }
    if (fromDatum === 'NAVD88' && clean !== ORTHOMETRIC_EPOCH) {
      throw new VerticalDatumError(`Invalid NAVD88 epoch ${clean}; expected ${ORTHOMETRIC_EPOCH}`);
    }
  }
  if (lon !== null || lat !== null) {
    if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
      throw new VerticalDatumError(`Invalid coordinates (${lon}, ${lat})`);
    }
    const [w, s, e, n] = DOMAIN_BBOX_WGS84;
    if (lon < w || lon > e || lat < s || lat > n) {
      throw new VerticalDatumError(`Coordinates (${lon}, ${lat}) outside verified Provincetown datum domain`);
    }
  }
  const delta = Math.round((HEIGHT_ABOVE_MLLW_FT[fromDatum] - HEIGHT_ABOVE_MLLW_FT[toDatum]) * 1000) / 1000;
  let converted = Math.round((valueFt + delta) * 10000) / 10000;
  if (Object.is(converted, -0) || converted === 0) converted = 0;
  return {
    value_ft: converted,
    from_datum: fromDatum,
    to_datum: toDatum,
    offset_applied_ft: delta,
    station: BENCHMARK_STATION,
    tidal_epoch: TIDAL_EPOCH,
    orthometric_epoch: ORTHOMETRIC_EPOCH,
    units: 'ft',
    uncertainty_ft: 0.05,
  };
}

export function decodeInt16Grid(buffer, spec) {
  const s = typeof spec === 'string' ? FLOOD_GRID_SPECS[spec] : spec;
  if (!s) throw new Error(`Unknown grid spec: ${spec}`);
  const expectedBytes = s.nx * s.nz * 2;
  const view = buffer instanceof ArrayBuffer
    ? new DataView(buffer)
    : ArrayBuffer.isView(buffer)
      ? new DataView(buffer.buffer, buffer.byteOffset, buffer.byteLength)
      : null;
  if (!view || view.byteLength !== expectedBytes) {
    throw new Error(`Expected ${expectedBytes} bytes for ${s.id} grid, got ${view?.byteLength}`);
  }
  const values = new Float64Array(s.nx * s.nz);
  const nodata = s.nodata ?? -32768;
  const scale = s.scaleFt ?? 0.02;
  for (let i = 0; i < values.length; i += 1) {
    const raw = view.getInt16(i * 2, true);
    values[i] = raw === nodata ? Number.NaN : raw * scale;
  }
  return { spec: s, values };
}

export function isInsideGridBounds(spec, x, z) {
  return (
    Number.isFinite(x) &&
    Number.isFinite(z) &&
    x >= spec.xMin &&
    x <= spec.xMax &&
    z >= spec.zMin &&
    z <= spec.zMax
  );
}

export function sampleGridBilinear(gridObj, x, z) {
  const { spec, values } = gridObj || {};
  if (!spec || !values || !isInsideGridBounds(spec, x, z)) return Number.NaN;
  const u = (x - spec.xMin) / spec.dx;
  const v = (z - spec.zMin) / spec.dz;
  const c0 = Math.min(Math.max(Math.floor(u), 0), spec.nx - 1);
  const r0 = Math.min(Math.max(Math.floor(v), 0), spec.nz - 1);
  const c1 = Math.min(c0 + 1, spec.nx - 1);
  const r1 = Math.min(r0 + 1, spec.nz - 1);
  const tx = Math.min(Math.max(u - c0, 0), 1);
  const ty = Math.min(Math.max(v - r0, 0), 1);

  const v00 = values[r0 * spec.nx + c0];
  const v10 = values[r0 * spec.nx + c1];
  const v01 = values[r1 * spec.nx + c0];
  const v11 = values[r1 * spec.nx + c1];
  if (![v00, v10, v01, v11].every(Number.isFinite)) {
    return Number.NaN;
  }
  const top = (1 - tx) * v00 + tx * v10;
  const bot = (1 - tx) * v01 + tx * v11;
  return (1 - ty) * top + ty * bot;
}

export function evaluateConnectedWater({
  reachGrid,
  demGrid,
  waterLevelFt,
  datum = 'MLLW',
  epoch = TIDAL_EPOCH,
  lon = null,
  lat = null,
  x,
  z,
} = {}) {
  const conv = convertWaterLevel(waterLevelFt, datum, 'NAVD88', { epoch, lon, lat });
  const waterNavd88 = conv.value_ft;
  const reachFt = sampleGridBilinear(reachGrid, x, z);
  const demFt = sampleGridBilinear(demGrid, x, z);

  if (!Number.isFinite(reachFt) || !Number.isFinite(demFt)) {
    return {
      available: false,
      outside_coverage: true,
      status: 'outside_coverage',
      water_level_navd88_ft: waterNavd88,
      reach_navd88_ft: null,
      dem_navd88_ft: null,
      depth_ft: null,
      wet: false,
      disconnected: false,
      exposure_notice: EXPOSURE_NOTICE,
      uncertainty_notice: DEM_UNCERTAINTY_NOTICE,
    };
  }

  const belowWater = waterNavd88 > demFt;
  const wet = belowWater && waterNavd88 >= reachFt;
  const disconnected = belowWater && !wet;
  const depthFt = wet ? Math.round((waterNavd88 - demFt) * 1000) / 1000 : 0;

  return {
    available: true,
    outside_coverage: false,
    status: wet ? 'wet' : disconnected ? 'disconnected' : 'dry',
    water_level_navd88_ft: waterNavd88,
    reach_navd88_ft: Math.round(reachFt * 1000) / 1000,
    dem_navd88_ft: Math.round(demFt * 1000) / 1000,
    depth_ft: depthFt,
    wet,
    disconnected,
    exposure_notice: EXPOSURE_NOTICE,
    uncertainty_notice: DEM_UNCERTAINTY_NOTICE,
  };
}

export function evaluateBuildingExposure(
  buildings,
  {
    coreReachGrid = null,
    coreDemGrid = null,
    townReachGrid = null,
    townDemGrid = null,
    waterLevelFt,
    datum = 'MLLW',
    epoch = TIDAL_EPOCH,
    mode = 'operational',
  } = {},
) {
  const conv = convertWaterLevel(waterLevelFt, datum, 'NAVD88', { epoch });
  const waterNavd88 = conv.value_ft;

  let floodedCount = 0;
  let dryCount = 0;
  let disconnectedCount = 0;
  let outsideCoverageCount = 0;
  const outsideCoverageIds = [];
  const seenExposedLocIds = new Set();
  let exposedTotalValUsd = 0;
  const items = [];

  for (const b of buildings || []) {
    const structId = String(b.struct_id ?? b.id ?? '');
    const x = Number(b.x);
    const z = Number(b.z);
    const isKnownOutlier = COVERAGE_OUTLIER_STRUCT_IDS.includes(structId);

    let reachFt = Number.NaN;
    let demFt = Number.NaN;
    let gridUsed = null;

    if (!isKnownOutlier && coreReachGrid && coreDemGrid && isInsideGridBounds(coreReachGrid.spec, x, z)) {
      const cr = sampleGridBilinear(coreReachGrid, x, z);
      const cd = sampleGridBilinear(coreDemGrid, x, z);
      if (Number.isFinite(cr) && Number.isFinite(cd)) {
        reachFt = cr;
        demFt = cd;
        gridUsed = 'core';
      }
    }
    if (!isKnownOutlier && gridUsed === null && townReachGrid && townDemGrid && isInsideGridBounds(townReachGrid.spec, x, z)) {
      const tr = sampleGridBilinear(townReachGrid, x, z);
      const td = sampleGridBilinear(townDemGrid, x, z);
      if (Number.isFinite(tr) && Number.isFinite(td)) {
        reachFt = tr;
        demFt = td;
        gridUsed = 'town';
      }
    }

    if (isKnownOutlier || !Number.isFinite(reachFt) || !Number.isFinite(demFt)) {
      outsideCoverageCount += 1;
      outsideCoverageIds.push(structId);
      items.push({
        struct_id: structId,
        loc_id: b.loc_id ?? null,
        addr: b.addr ?? null,
        status: 'outside_coverage',
        outside_coverage: true,
        wet: false,
        depth_ft: null,
      });
      continue;
    }

    const groundFt = Number.isFinite(Number(b.ground_ft)) ? Number(b.ground_ft) : demFt;
    const belowWater = waterNavd88 > groundFt;
    const wet = belowWater && waterNavd88 >= reachFt;
    const disconnected = belowWater && !wet;
    const depthFt = wet ? Math.round((waterNavd88 - groundFt) * 100) / 100 : 0;

    if (wet) {
      floodedCount += 1;
      const locId = b.loc_id ? String(b.loc_id).trim() : '';
      if (locId && !seenExposedLocIds.has(locId)) {
        seenExposedLocIds.add(locId);
        const tv = Number(b.total_val ?? 0);
        if (Number.isFinite(tv) && tv > 0) exposedTotalValUsd += tv;
      }
    } else if (disconnected) {
      disconnectedCount += 1;
    } else {
      dryCount += 1;
    }

    items.push({
      struct_id: structId,
      loc_id: b.loc_id ?? null,
      addr: b.addr ?? null,
      grid: gridUsed,
      status: wet ? 'wet' : disconnected ? 'disconnected' : 'dry',
      outside_coverage: false,
      wet,
      disconnected,
      depth_ft: depthFt,
      reach_navd88_ft: Math.round(reachFt * 100) / 100,
    });
  }

  return {
    mode: mode === 'operational' ? 'operational' : 'scenario',
    datum_station: BENCHMARK_STATION,
    input_datum: datum,
    input_epoch: epoch,
    water_level_input_ft: waterLevelFt,
    water_level_navd88_ft: waterNavd88,
    offset_applied_ft: conv.offset_applied_ft,
    exposure_notice: EXPOSURE_NOTICE,
    uncertainty_notice: DEM_UNCERTAINTY_NOTICE,
    flooded_count: floodedCount,
    dry_count: dryCount,
    disconnected_count: disconnectedCount,
    outside_coverage_count: outsideCoverageCount,
    outside_coverage_ids: outsideCoverageIds,
    exposed_parcel_count: seenExposedLocIds.size,
    exposed_total_val_usd: Math.round(exposedTotalValUsd),
    buildings: items,
  };
}

export function evaluateWaterGaugeIntegrity({
  observed = null,
  expectedDatum = 'MLLW',
  maxAgeMinutes = 20,
  nowMs = Date.now(),
} = {}) {
  if (!observed || observed.value == null || !Number.isFinite(Number(observed.value))) {
    return { valid: false, status: 'unavailable', reason: 'missing_observation' };
  }
  if (observed.datum && observed.datum !== expectedDatum) {
    return {
      valid: false,
      status: 'datum_mismatch',
      reason: `Expected ${expectedDatum}, got ${observed.datum}`,
    };
  }
  const ts = Date.parse(observed.valid_time || observed.validTime || '');
  if (!Number.isFinite(ts) || nowMs - ts > maxAgeMinutes * 60 * 1000) {
    return { valid: false, status: 'stale', reason: 'observation_stale' };
  }
  return { valid: true, status: 'active', reason: null };
}
