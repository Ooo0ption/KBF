type Metrics = { error_rate?: unknown; cp99_p0?: unknown };

export function metricTone(metrics?: Metrics | null): 'above' | 'within' | 'neutral' {
  const error = metrics?.error_rate, threshold = metrics?.cp99_p0;
  if (typeof error !== 'number' || !Number.isFinite(error) || error < 0 || error > 1 ||
      typeof threshold !== 'number' || !Number.isFinite(threshold) || threshold < 0 || threshold > 1) return 'neutral';
  // Compare the engine's full-precision values, never rounded display percentages.
  return error > threshold ? 'above' : 'within';
}
