/* Shared comparison semantics. No DOM, storage, chart or catalog-browser policy. */
(function (root) {
  'use strict';
  const unique = values => [...new Set(values)];
  const loadKey = load => load?.kind === 'concurrency' && Number.isInteger(load.concurrency) && load.concurrency > 0
    && Object.keys(load).every(key => ['kind', 'concurrency'].includes(key)) ? String(load.concurrency) : null;
  const getComparisonRuns = catalog => catalog?.comparison?.version === 1 ? catalog.comparison.runs : [];
  // A recorded manual profile permits a qualified sweep, not approved-key equivalence.
  const manualProfile = run => run.evidence_source === 'local-aiperf'
    && typeof run.workload.recorded_profile === 'string' && run.workload.recorded_profile.trim()
    && !run.workload.key;
  function resolveRunIds(runs, ids) {
    const index = new Map(runs.map(run => [run.id, run]));
    return { runs: unique(ids).filter(id => index.has(id)).map(id => index.get(id)),
      unknownIds: unique(ids).filter(id => !index.has(id)) };
  }
  function groupRuns(runs) {
    const groups = new Map(), ineligible = [];
    for (const run of runs) {
      if (!evaluateSweepSelection([run]).eligible) { ineligible.push(run); continue; }
      const manual = manualProfile(run), key = manual ? run.workload.recorded_profile : run.workload.key;
      const id = JSON.stringify([manual ? 'recorded-profile' : 'approved-key', key, run.workload.harness]);
      if (!groups.has(id)) groups.set(id, {id, key, harness: run.workload.harness, unverified: Boolean(manual), runs: []});
      groups.get(id).runs.push(run);
    }
    return { groups: [...groups.values()].sort((a, b) => a.id.localeCompare(b.id)), ineligible };
  }
  function evaluate(runs, sweep, requireCommonLoad = !sweep) {
    const reasons = [], warnings = [], loads = [];
    if (!runs.length) reasons.push('no-selection');
    if (unique(runs.map(run => run.id)).length !== runs.length) reasons.push('duplicate-run');
    const manual = sweep ? runs.filter(manualProfile) : [];
    if (manual.length && manual.length !== runs.length) reasons.push('mixed-workload-identity');
    if (unique(manual.map(run => run.workload.recorded_profile)).length > 1) reasons.push('different-recorded-profiles');
    if (unique(runs.filter(run => !manual.includes(run)).map(run => run.workload.key)).length > 1) reasons.push('different-workload-keys');
    if (unique(runs.map(run => run.workload.harness)).length > 1) reasons.push('harness-mismatch');
    for (const run of runs) {
      const qualifiedManual = manual.includes(run);
      if ((!run.workload.key && !qualifiedManual) || !run.workload.harness) reasons.push('missing-workload-identity');
      const blocking = run.eligibility.reasons.filter(reason => !qualifiedManual || reason !== 'missing-approved-key');
      if (blocking.length) reasons.push(...blocking);
      if (!run.eligibility.eligible && (!qualifiedManual || blocking.length)) reasons.push('ineligible-run');
      if (qualifiedManual) warnings.push('unverified-manual-profile');
      const keys = run.points.map(point => loadKey(point.load));
      if (!keys.length) reasons.push('missing-load');
      if (keys.includes(null)) reasons.push('unsupported-load');
      if (unique(keys).length !== keys.length) reasons.push('duplicate-load');
      loads.push(keys.filter(key => key !== null));
    }
    const common = loads.length ? loads[0].filter(key => loads.every(keys => keys.includes(key))) : [];
    const commonLoads = unique(common).map(Number).sort((a, b) => a - b).map(concurrency => ({kind: 'concurrency', concurrency}));
    if (requireCommonLoad && runs.length && !commonLoads.length) reasons.push('no-common-load');
    return { eligible: !reasons.length, reasons: unique(reasons), warnings: unique(warnings), commonLoads,
      unmatchedLoads: runs.map(run => ({run_id: run.id, points: run.points.filter(point => !common.includes(loadKey(point.load)))})) };
  }
  const evaluateSelection = runs => evaluate(runs, false);
  const evaluateSweepSelection = runs => evaluate(runs, true);
  const evaluateParetoSelection = runs => evaluate(runs, false, false);
  function selectLoad(runs, load) {
    const evaluation = evaluateSelection(runs), key = loadKey(load);
    if (!evaluation.eligible || key === null || !evaluation.commonLoads.some(value => loadKey(value) === key))
      return {rows: [], excluded: unique([...evaluation.reasons, 'select-common-load']), sources: []};
    const rows = runs.map(run => ({run, point: run.points.find(point => loadKey(point.load) === key)}));
    return {rows, excluded: [], sources: rows.map(row => row.point.source)};
  }
  function metricValue(point, id) {
    const value = point.metrics[id];
    const issue = point.issues.find(issue => issue.metric === id);
    const reason = issue?.reason || (value == null ? 'not-recorded'
      : typeof value !== 'number' || !Number.isFinite(value) ? 'invalid-metric' : null);
    return {value: reason ? null : value, reason, pointer: `${point.source.pointer}/${id}`};
  }
  function sweepSeries(runs, metricId) {
    const evaluation = evaluateSweepSelection(runs);
    if (!evaluation.eligible) return {series: [], excluded: evaluation.reasons, warnings: evaluation.warnings};
    return {series: runs.map(run => ({
      run,
      points: [...run.points].sort((a, b) => a.load.concurrency - b.load.concurrency).map(point => {
        const metric = metricValue(point, metricId);
        return {id: point.id, x: point.load.concurrency, y: metric.value, reason: metric.reason,
          source: {...point.source, pointer: metric.pointer}};
      })
    })), excluded: [], warnings: evaluation.warnings};
  }
  const metricDefinition = (id, definitions) => definitions.find(metric => metric.id === id) || null;
  const api = {getComparisonRuns, resolveRunIds, groupRuns, evaluateSelection, evaluateSweepSelection,
    evaluateParetoSelection, selectLoad, sweepSeries, metricDefinition, metricValue};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.Comparison = api;
})(globalThis);
