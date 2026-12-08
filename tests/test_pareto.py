"""Pure frontend Pareto projection; allocation replay is tested separately."""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def test_pareto_pure_api():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const p = require('./site/pareto.js');
const comparison = require('./site/comparison.js');
const project = p.project;
const load = {kind: 'concurrency', concurrency: 4};
function run(id, throughput, latency, count = 2) {
  return {id, tested: {gpu_allocation: {total_gpus: count, scope: 'deployment',
      source: {path: 'allocation.json', pointer: '/total', checksum: 'sha256:test'}}},
    workload: {key: 'approved', harness: 'aiperf'}, eligibility: {eligible: true, reasons: []},
    points: [{id: id + ':4', load, issues: [], source: {pointer: '/sweep/0'},
      metrics: {output_tok_s: throughput * count, itl_ms_p95: latency}}]};
}
const runs = [run('a', 100, 10), run('b', 90, 20), run('c', 120, 20), run('d', 100, 10)];
const before = JSON.stringify(runs);
const statuses = rows => Object.fromEntries(rows.points.map(p => [p.id, p.status]));
assert.deepEqual(statuses(project(runs)), {'a:4':'frontier','b:4':'dominated','c:4':'frontier','d:4':'frontier'});
assert.deepEqual(statuses(project([...runs].reverse())), statuses(project(runs)));
assert.equal(JSON.stringify(runs), before);
assert.equal(project([runs[1]]).points[0].status, 'frontier');
assert.equal(project([run('zero', 0, 0)]).points[0].status, 'frontier');
assert.equal(project([]).points.length, 0);
assert.equal(project(runs).points.length, 4);
assert.equal(project(runs, 'avg').points.length, 0);
assert.equal(project(runs, 'p50').points[0].status, 'not-plotted');
assert.deepEqual(project(runs).coverage, {p50: 0, p95: 4, p99: 0});
for (const value of [null, undefined, '1', true, NaN, Infinity, -1]) {
  const r = run('invalid', 1, 1); r.points[0].metrics.itl_ms_p95 = value;
  assert.equal(project([r]).points[0].status, 'not-plotted');
  r.points[0].metrics.itl_ms_p95 = 1; r.points[0].metrics.output_tok_s = value;
  assert.equal(project([r]).points[0].status, 'not-plotted');
}
for (const count of [null, 0, -1, 1.5, true, '2', Infinity]) {
  const r = run('allocation', 2, 1); r.tested.gpu_allocation.total_gpus = count;
  assert.equal(project([r]).points[0].status, 'not-plotted');
}
for (const kind of ['configuration-derived', 'recipe-derived']) {
  const r = run(kind, 100, 10);
  r.tested.gpu_allocation.kind = kind;
  delete r.tested.gpu_allocation.source.pointer;
  assert.equal(project([r]).points[0].status, 'not-plotted');
  r.tested.gpu_allocation.derivation = {formula: '2 * 1', operands: [{pointer:'/replicas', value:2}]};
  assert.equal(project([r]).points[0].status, 'frontier');
}
const unequal = [run('large', 100, 10, 8), run('small', 110, 10, 1)];
assert.equal(project(unequal).points[0].status, 'dominated');
const manual = run('manual', 1, 1); manual.workload.key = null;
assert.equal(project([manual]).points.length, 0);
const other = run('other', 1, 1); other.workload.key = 'different';
assert.equal(project([runs[0], other]).points.length, 0);
const close = [run('close-a', 100, 10), run('close-b', 100.00000001, 10)];
assert.equal(project(close).points[0].status, 'dominated');
const across = [run('across', 100, 10), run('disjoint', 90, 20)];
across[0].points.push({...across[0].points[0], id:'across:8',
  load:{kind:'concurrency', concurrency:8}});
across[1].points[0].load = {kind:'concurrency', concurrency:16};
across[1].points[0].id = 'disjoint:16';
assert.equal(comparison.evaluateSelection(across).eligible, false);
assert.equal(comparison.evaluateSweepSelection(across).eligible, true);
assert.equal(comparison.evaluateParetoSelection(across).eligible, true);
assert.deepEqual(statuses(project(across)), {
  'across:4':'frontier', 'across:8':'frontier', 'disjoint:16':'dominated'});
assert.deepEqual(project(across).coverage, {p50:0, p95:3, p99:0});
across[0].points[1].metrics = {output_tok_s:240, itl_ms_p95:9, itl_ms_p50:5};
assert.deepEqual(statuses(project([across[0]])), {'across:4':'dominated', 'across:8':'frontier'});
assert.deepEqual(project(across).coverage, {p50:1, p95:3, p99:0});
manual.evidence_source = 'local-aiperf';
manual.workload.recorded_profile = 'manual-profile';
manual.eligibility = {eligible:false, reasons:['missing-approved-key']};
assert.equal(comparison.evaluateSweepSelection([manual]).eligible, true);
assert.equal(comparison.evaluateParetoSelection([manual]).eligible, false);
assert.equal(project([manual]).points.length, 0);
"""], cwd=REPO, check=True)
