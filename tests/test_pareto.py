"""Pure frontend Pareto projection; allocation replay is tested separately."""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def test_pareto_pure_api():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const p = require('./site/pareto.js');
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
assert.deepEqual(statuses(p.project(runs, load)), {'a:4':'frontier','b:4':'dominated','c:4':'frontier','d:4':'frontier'});
assert.deepEqual(statuses(p.project([...runs].reverse(), load)), statuses(p.project(runs, load)));
assert.equal(JSON.stringify(runs), before);
assert.equal(p.project([runs[1]], load).points[0].status, 'frontier');
assert.equal(p.project([run('zero', 0, 0)], load).points[0].status, 'frontier');
assert.equal(p.project([], load).points.length, 0);
assert.equal(p.project(runs, {...load, concurrency: 8}).points.length, 0);
assert.equal(p.project(runs, load, 'avg').points.length, 0);
assert.equal(p.project(runs, load, 'p50').points[0].status, 'not-plotted');
assert.deepEqual(p.project(runs, load).coverage, {p50: 0, p95: 4, p99: 0});
for (const value of [null, undefined, '1', true, NaN, Infinity, -1]) {
  const r = run('invalid', 1, 1); r.points[0].metrics.itl_ms_p95 = value;
  assert.equal(p.project([r], load).points[0].status, 'not-plotted');
  r.points[0].metrics.itl_ms_p95 = 1; r.points[0].metrics.output_tok_s = value;
  assert.equal(p.project([r], load).points[0].status, 'not-plotted');
}
for (const count of [null, 0, -1, 1.5, true, '2', Infinity]) {
  const r = run('allocation', 2, 1); r.tested.gpu_allocation.total_gpus = count;
  assert.equal(p.project([r], load).points[0].status, 'not-plotted');
}
for (const kind of ['configuration-derived', 'recipe-derived']) {
  const r = run(kind, 100, 10);
  r.tested.gpu_allocation.kind = kind;
  delete r.tested.gpu_allocation.source.pointer;
  assert.equal(p.project([r], load).points[0].status, 'not-plotted');
  r.tested.gpu_allocation.derivation = {formula: '2 * 1', operands: [{pointer:'/replicas', value:2}]};
  assert.equal(p.project([r], load).points[0].status, 'frontier');
}
const unequal = [run('large', 100, 10, 8), run('small', 110, 10, 1)];
assert.equal(p.project(unequal, load).points[0].status, 'dominated');
const manual = run('manual', 1, 1); manual.workload.key = null;
assert.equal(p.project([manual], load).points.length, 0);
const other = run('other', 1, 1); other.workload.key = 'different';
assert.equal(p.project([runs[0], other], load).points.length, 0);
const close = [run('close-a', 100, 10), run('close-b', 100.00000001, 10)];
assert.equal(p.project(close, load).points[0].status, 'dominated');
"""], cwd=REPO, check=True)
