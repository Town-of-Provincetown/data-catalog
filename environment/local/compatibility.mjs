/**
 * WeatherLink Live (6100) / AirLink local API hardware & LAN host compatibility evaluator (#136).
 * Outdoor sensor suite or standard WeatherLink console alone does NOT satisfy compatibility.
 */

export const SUPPORTED_LOCAL_RECEIVERS = Object.freeze(['weatherlink-live-6100', 'airlink-7210']);
export const DEFAULT_LOCAL_STORAGE_BYTES_PER_ROW = 450;

export function estimateLocalStorageRate({ httpIntervalS = 10, udpIntervalS = 2.5, bytesPerRow = DEFAULT_LOCAL_STORAGE_BYTES_PER_ROW } = {}) {
  const httpRowsPerDay = Math.floor(86400 / httpIntervalS);
  const udpRowsPerDay = Math.floor(86400 / udpIntervalS);
  return {
    http_interval_s: httpIntervalS,
    udp_interval_s: udpIntervalS,
    http_rows_per_day: httpRowsPerDay,
    udp_rows_per_day: udpRowsPerDay,
    http_mib_per_year: Number(((httpRowsPerDay * 365 * bytesPerRow) / (1024 * 1024)).toFixed(1)),
    udp_mib_per_year: Number(((udpRowsPerDay * 365 * bytesPerRow) / (1024 * 1024)).toFixed(1)),
  };
}

export function evaluateLocalCompatibility(probe = {}) {
  const receiverModel = String(probe.receiverModel || '').trim().toLowerCase();
  const hasHardwareMatch = SUPPORTED_LOCAL_RECEIVERS.includes(receiverModel) && probe.localApiReachable === true;
  const hasSameSubnetHost = probe.approvedSameNetworkHost === true;
  const outdoorSuiteOnly = Boolean(probe.outdoorSensorSuiteOnly || probe.consoleOnly);

  const blockers = [];
  if (outdoorSuiteOnly || !hasHardwareMatch) {
    blockers.push(
      'Unverified WeatherLink Live (6100) / AirLink local API compatibility (outdoor ISS sensor suite or console alone is insufficient).'
    );
  }
  if (!hasSameSubnetHost) {
    blockers.push('No approved same-network Town host confirmed for local HTTP/UDP forwarding.');
  }

  const compatible = hasHardwareMatch && hasSameSubnetHost && !outdoorSuiteOnly;
  return {
    compatible,
    recommendation: compatible ? 'Conditional-Go' : 'No-Go',
    pilot_status: compatible ? 'pilot-ready' : 'pilot-not-run',
    blockers,
    storage_estimate: estimateLocalStorageRate(),
    alternatives: [
      {
        option: 'Cloud WeatherLink v2 polling only (#132/#133/#134/#135)',
        hardware_cost_usd: 0,
        ops_overhead: 'Low (Railway cron + PostgreSQL already built)',
        recommended: true,
      },
      {
        option: 'Add WeatherLink Live 6100 + dedicated LAN gateway + UPS + cellular/VLAN maintenance',
        hardware_cost_usd: 375,
        ops_overhead: 'High (on-site host patching, LAN monitoring, VLAN rules)',
        recommended: false,
      },
    ],
  };
}
