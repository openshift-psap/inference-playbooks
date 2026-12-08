"""Execute the public pure JS API with adversarial selections."""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

def test_selection_storage_failure_preserves_pending_changes():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
global.window = {};
let saved = JSON.stringify({version: 1, run_ids: ['saved']});
let failWrite = true, failRead = false;
global.sessionStorage = {
  getItem() { if (failRead) throw Error('blocked'); return saved; },
  setItem(key, value) { if (failWrite) throw Error('quota'); saved = value; }
};
require('./site/comparison-selection.js');
const s = window.ComparisonSelection;
assert.deepEqual(s.read().run_ids, ['saved']);
assert.equal(s.toggle('new', true), false);
assert.deepEqual(s.read().run_ids, ['saved', 'new']);
assert.equal(s.toggle('saved', false), false);
assert.deepEqual(s.read().run_ids, ['new']);
failWrite = false;
assert.equal(s.write(s.read()), true);
assert.deepEqual(JSON.parse(saved).run_ids, ['new']);
failRead = true;
assert.deepEqual(s.read().run_ids, ['new']);
assert(s.readFailed());
failRead = false;
s.read();
assert(!s.readFailed());
"""], cwd=REPO, check=True)


def test_shared_comparison_contract():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const c = require('./site/comparison.js');
function run(id, key = 'agentx-128k', loads = [1, 4], harness = 'aiperf') {
  return {id, workload: {key, harness}, eligibility: {eligible: true, reasons: []},
    completeness: 'smoke', points: loads.map(concurrency => ({
      id: `${id}:${concurrency}`, load: {kind: 'concurrency', concurrency},
      metrics: {output_tok_s: 0, tpot_ms_p50: null}, issues: [], source: {pointer: '/sweep/0'}
    }))};
}
const a = run('a'), b = run('b', 'agentx-128k', [4, 8]);
assert.deepEqual(c.resolveRunIds([a, b], ['b', 'a', 'a', 'missing']), {runs: [b, a], unknownIds: ['missing']});
assert.equal(c.groupRuns([a, b]).groups.length, 1);
assert.equal(c.groupRuns([a, run('u', 'agentx-unlimited')]).groups.length, 2);
assert.deepEqual(c.evaluateSelection([a, b]).commonLoads, [{kind: 'concurrency', concurrency: 4}]);
assert.equal(c.evaluateSelection([a, b]).unmatchedLoads[0].points[0].load.concurrency, 1);
assert.equal(c.selectLoad([a, b], {kind: 'concurrency', concurrency: 4}).rows.length, 2);
assert.equal(c.selectLoad([a, b], {kind: 'concurrency', concurrency: 1}).rows.length, 0);
assert.equal(c.selectLoad([a, b], {kind: 'concurrency', concurrency: 4, request_rate: 10}).rows.length, 0);
assert(c.evaluateSelection([a, run('c', 'agentx-128k', [8])]).reasons.includes('no-common-load'));
assert(c.evaluateSelection([a, run('c', 'agentx-unlimited')]).reasons.includes('different-workload-keys'));
assert(c.evaluateSelection([a, run('c', 'agentx-128k', [1], 'guidellm')]).reasons.includes('harness-mismatch'));
assert(c.evaluateSelection([a, a]).reasons.includes('duplicate-run'));
assert(c.evaluateSelection([run('a', 'agentx', [1, 1])]).reasons.includes('duplicate-load'));
assert.equal(c.metricValue(a.points[0], 'output_tok_s').value, 0);
assert.equal(c.metricValue(a.points[0], 'tpot_ms_p50').reason, 'not-recorded');
assert.equal(c.metricValue(a.points[0], 'ttft_ms_p95').reason, 'not-recorded');
a.points[0].metrics.output_tok_s = Infinity;
assert.equal(c.metricValue(a.points[0], 'output_tok_s').reason, 'invalid-metric');
assert.equal(c.metricDefinition('not-defined', []), null);
// Sweep plots retain each run's own load axis; matched-point policy stays strict.
const disjoint = [run('low', 'same', [16, 24, 32]), run('high', 'same', [112, 128, 144, 160])];
assert(c.evaluateSelection(disjoint).reasons.includes('no-common-load'));
assert(c.evaluateSweepSelection(disjoint).eligible);
assert.deepEqual(c.sweepSeries(disjoint, 'output_tok_s').series.map(s => s.points.map(p => p.x)),
  [[16, 24, 32], [112, 128, 144, 160]]);
assert.equal(c.sweepSeries(disjoint, 'tpot_ms_p50').series[0].points[0].y, null);
assert.equal(c.sweepSeries(disjoint, 'output_tok_s').series[0].points[0].y, 0);
const manual = disjoint.map(r => ({...r, evidence_source: 'local-aiperf',
  workload: {key: null, harness: 'aiperf', recorded_profile: 'agentx-1m'},
  eligibility: {eligible: false, reasons: ['missing-approved-key']}}));
assert(c.evaluateSweepSelection(manual).eligible);
assert.deepEqual(c.evaluateSweepSelection(manual).warnings, ['unverified-manual-profile']);
assert.equal(c.evaluateSelection(manual).eligible, false);
assert.equal(c.groupRuns(manual).groups[0].unverified, true);
assert(c.evaluateSweepSelection([manual[0], disjoint[1]]).reasons.includes('mixed-workload-identity'));
assert(c.evaluateSweepSelection([run('x', '128k'), run('y', 'unlimited')]).reasons.includes('different-workload-keys'));
manual[1].workload = {...manual[1].workload, recorded_profile: 'other'};
assert(c.evaluateSweepSelection(manual).reasons.includes('different-recorded-profiles'));
manual[1].workload.recorded_profile = 'agentx-1m';
manual[1].eligibility.reasons.push('unsupported-load');
assert(c.evaluateSweepSelection(manual).reasons.includes('unsupported-load'));
disjoint[0].points[1].metrics.output_tok_s = null;
const series = c.sweepSeries(disjoint, 'output_tok_s');
assert.equal(series.series[0].points[1].reason, 'not-recorded');
assert.equal(series.series[0].points[1].x, 24);
"""], cwd=REPO, check=True)
