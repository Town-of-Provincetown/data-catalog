/**
 * Shared observation store contract for #132, #133, #134, #143, and #144.
 * Maps putBatch, latest, and range semantics directly to the #138 envelope.
 */

export const REQUIRED_STORE_METHODS = Object.freeze(['putBatch', 'latest', 'range']);

export function validateStoreAdapter(store) {
  if (!store || typeof store !== 'object') {
    throw new Error('Observation store adapter must be an object');
  }
  for (const method of REQUIRED_STORE_METHODS) {
    if (typeof store[method] !== 'function') {
      throw new Error(`Observation store adapter missing required method: ${method}`);
    }
  }
  return store;
}

export function normalizeRangeParams({
  station,
  start,
  end,
  kind = null,
  cursor = null,
  limit = 500,
  includeWithdrawn = false,
  expectedStepSeconds = null,
} = {}) {
  if (!station || typeof station !== 'string') {
    throw new Error('Range query requires station');
  }
  if (!start || !end) {
    throw new Error('Range query requires start and end UTC ISO timestamps');
  }
  if (!Number.isInteger(limit) || limit < 1 || limit > 5000) {
    throw new Error('Range limit must be an integer between 1 and 5000');
  }
  return {
    station,
    start,
    end,
    kind,
    cursor,
    limit,
    includeWithdrawn: Boolean(includeWithdrawn),
    expectedStepSeconds,
  };
}
