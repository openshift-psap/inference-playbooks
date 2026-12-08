/* Approved-identity observed sweeps only. Derived values never modify recorded metrics. */
(function (root) {
  'use strict';
  const comparison = typeof module !== 'undefined' && module.exports ? require('./comparison.js') : root.Comparison;
  const percentiles = ['p50', 'p95', 'p99'];
  const definition = {id: 'output_tok_s_per_gpu', label: 'Output throughput per GPU',
    unit: 'tokens/s/GPU', statistic: 'derived from recorded output throughput'};
  function project(runs, percentile = 'p95') {
    const evaluation = comparison.evaluateParetoSelection(runs);
    const observed = {excluded: evaluation.reasons, rows: evaluation.eligible
      ? runs.flatMap(run => [...run.points].sort((a, b) => a.load.concurrency - b.load.concurrency)
        .map(point => ({run, point}))) : []};
    const coverage = Object.fromEntries(percentiles.map(p => [p, observed.rows.filter(({point}) => {
      const metric = comparison.metricValue(point, `itl_ms_${p}`);
      return metric.value !== null && metric.value >= 0;
    }).length]));
    if (!percentiles.includes(percentile))
      return {points: [], excluded: ['unsupported-percentile'], coverage, total: observed.rows.length};
    const points = observed.rows.map(({run, point}) => {
      const output = comparison.metricValue(point, 'output_tok_s');
      const latency = comparison.metricValue(point, `itl_ms_${percentile}`);
      const allocation = run.tested?.gpu_allocation;
      const reasons = [];
      if (!Number.isSafeInteger(allocation?.total_gpus) || allocation.total_gpus <= 0
          || allocation.scope !== 'deployment'
          || (['configuration-derived', 'recipe-derived'].includes(allocation.kind)
            ? !allocation.derivation?.operands?.length || !allocation.derivation?.formula
            : !allocation.source?.pointer)
          || !allocation.source?.path || !allocation.source?.checksum) reasons.push('unknown-tested-gpu-allocation');
      if (output.reason || output.value < 0) reasons.push(`output-throughput: ${output.reason || 'negative-metric'}`);
      if (latency.reason || latency.value < 0) reasons.push(`ITL ${percentile}: ${latency.reason || 'negative-metric'}`);
      const throughput = reasons.length ? null : output.value / allocation.total_gpus;
      return {id: point.id, run, point, output, latency, allocation, throughput,
        status: reasons.length ? 'not-plotted' : 'frontier', reasons};
    });
    for (const point of points) {
      if (point.status === 'not-plotted') continue;
      if (points.some(other => other.status !== 'not-plotted'
          && other.throughput >= point.throughput && other.latency.value <= point.latency.value
          && (other.throughput > point.throughput || other.latency.value < point.latency.value)))
        point.status = 'dominated';
    }
    return {points, excluded: observed.excluded, coverage, total: observed.rows.length};
  }
  const api = {project, percentiles, definition};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.Pareto = api;
})(globalThis);
