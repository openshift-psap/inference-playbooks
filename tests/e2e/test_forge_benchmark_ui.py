"""Isolated browser proof of Forge evidence presentation; no CDN/network needed."""
import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

REPO = Path(__file__).resolve().parents[2]


def test_mixed_workload_discovery_and_filtered_evidence(benchmark_page):
    page = benchmark_page
    entry = {'id': 'mixed', 'model_id': 'synthetic', 'validation': {},
             'platform': {'stack': 'vllm', 'version': 'v1'},
             'workload_profile': 'guidellm-8k1k', 'evidence': []}
    workloads = [{'harness': 'guidellm', 'key': 'IP-8k/1k'},
                 {'harness': 'aiperf', 'key': 'aiperf-agentx-128k'}]
    for harness in ('guidellm', 'aiperf'):
        entry['evidence'].append({'run': {'run_id': harness, 'harness': harness,
            'platform': entry['platform'], 'workload': {'expectations': {'workloads': workloads}}},
            'result': {'metrics': {}}})
    page.evaluate('(entry) => { window.testEntry = entry; CATALOG = {entries: [entry]}; state.modelId = entry.model_id; }', entry)
    for selected, runs in [('agentic', ['aiperf']), ('8k1k', ['guidellm']), ('', ['guidellm', 'aiperf'])]:
        assert page.evaluate('selected => { state.filters = {workload: selected}; return matchingEntries().map(e => e.id); }', selected) == ['mixed']
        page.evaluate('document.getElementById("app").replaceChildren(renderBenchmark(testEntry))')
        assert page.locator('.evidence-detail > summary').all_text_contents() == [f'Run: {run}' for run in runs]
    # A different platform or unknown workload must not confer agentic coverage.
    page.evaluate('testEntry.evidence[1].run.platform = {stack: "rhoai", version: "v1"}')
    assert not page.evaluate('matchesWorkload(testEntry, "agentic")')
    page.evaluate('testEntry.evidence[1].run.platform = testEntry.platform; testEntry.evidence[1].run.workload.expectations.workloads[1].key = "unknown"')
    assert not page.evaluate('matchesWorkload(testEntry, "agentic")')
    page.evaluate('testEntry.evidence = []')
    assert page.evaluate('matchesWorkload(testEntry, "8k1k")')


@pytest.fixture
def benchmark_page(page):
    page.set_content('<div id="app"></div>')
    page.add_script_tag(content='window.chartConfigs = []; window.Chart = class { constructor(canvas, config) { chartConfigs.push(config); } destroy() {} };')
    for script in ('comparison.js', 'comparison-selection.js', 'evidence-attribution.js', 'app.js'):
        page.add_script_tag(content=(REPO / 'site' / script).read_text())
    return page


def draw(page, sweep, completeness=None):
    page.evaluate('([sweep, completeness]) => { document.getElementById("app").replaceChildren(renderSweepCharts(sweep, completeness)); }',
                  [sweep, completeness])


def test_summary_uses_measured_peak_and_its_latencies(benchmark_page):
    draw(benchmark_page, [
        {'concurrency': 16, 'output_tok_s': 400, 'ttft_ms_p50': 90, 'itl_ms_p95': 8},
        {'concurrency': 32, 'output_tok_s': 575, 'ttft_ms_p50': 120, 'itl_ms_p95': 12.5},
        {'concurrency': 64, 'output_tok_s': 126, 'ttft_ms_p50': 800, 'itl_ms_p95': 42},
    ], 'full-sweep')
    expect(benchmark_page.locator('.stat-card__value')).to_have_text(['575', '120ms', '12.5ms'])
    expect(benchmark_page.locator('.stat-card__label')).to_have_text(['Peak output tok/s', 'TTFT p50', 'ITL p95'])
    expect(benchmark_page.locator('.stat-card__sub')).to_have_text(['at C=32'] * 3)


def test_peak_tie_prefers_lower_concurrency_without_borrowing_latency(benchmark_page):
    draw(benchmark_page, [
        {'concurrency': 8, 'output_tok_s': 200, 'ttft_ms_p50': 80},
        {'concurrency': 4, 'output_tok_s': 200, 'ttft_ms_p50': None},
        {'concurrency': 16, 'output_tok_s': None, 'itl_ms_p95': 45},
    ])
    expect(benchmark_page.locator('.stat-card__value')).to_have_text(['200'])
    expect(benchmark_page.locator('.stat-card__sub')).to_have_text(['at C=4'])


def test_single_point_summary(benchmark_page):
    draw(benchmark_page, [{'concurrency': 1, 'output_tok_s': 42.2, 'ttft_ms_avg': 14.8,
                           'itl_ms_avg': 3.26, 'context_overflow_rate': 0}])
    expect(benchmark_page.locator('.stat-card__value')).to_have_text(['42', '0.0%', '15ms', '3.3ms'])
    expect(benchmark_page.locator('.stat-card__sub')).to_have_text(['at C=1'] * 4)


def test_peak_summary_skips_invalid_metrics_and_keeps_zero(benchmark_page):
    draw(benchmark_page, [{'concurrency': 4, 'output_tok_s': 80, 'ttft_ms_p50': 0,
                           'ttft_ms_p95': float('inf'), 'itl_ms_avg': float('nan'),
                           'context_overflow_rate': '0.5'}])
    expect(benchmark_page.locator('.stat-card__value')).to_have_text(['80', '0ms'])


def test_no_valid_throughput_preserves_latency_chart_without_a_peak(benchmark_page):
    draw(benchmark_page, [{'concurrency': c, 'output_tok_s': value, 'ttft_ms_p50': c * 10}
                          for c, value in [(1, None), (2, -1), (4, 'invalid')]])
    expect(benchmark_page.locator('.stat-card')).to_have_count(0)
    expect(benchmark_page.locator('canvas')).to_have_count(1)


def test_smoke_stats_without_charts(benchmark_page):
    points = [{'concurrency': c, 'output_tok_s': c * 10, 'ttft_ms_avg': 12} for c in (1, 5)]
    draw(benchmark_page, points, 'smoke')
    expect(benchmark_page.locator('.stat-card')).to_have_count(2)
    expect(benchmark_page.locator('canvas')).to_have_count(0)


def show_direct_runs(page, *items):
    platform = {'stack': 'vllm', 'version': 'v1'}
    for item in items:
        item['run']['platform'] = platform
    page.evaluate('entry => document.getElementById("app").replaceChildren(renderBenchmark(entry))',
                  {'platform': platform, 'validation': {}, 'evidence': items})


def test_private_image_qualification_is_visible_beside_results(benchmark_page):
    item = {'run': {'run_id': 'private-rc', 'harness': 'guidellm',
                    'environment': {'image_visibility': 'private'}},
            'result': {'metrics': {'output_tok_s': 1200}}}
    show_direct_runs(benchmark_page, item)
    expect(benchmark_page.locator('.evidence-qualification')).to_be_visible()
    expect(benchmark_page.locator('.evidence-qualification')).to_contain_text('private pre-release image')
    assert benchmark_page.locator('.evidence-detail').get_attribute('open') is None
    expect(benchmark_page.locator('.benchmark-run .evidence-qualification')).to_be_visible()
    assert 'sha256:' not in benchmark_page.locator('#app').inner_text()


@pytest.mark.parametrize('missing_p90', [False, True])
def test_full_sweep_percentile_series(benchmark_page, missing_p90):
    points = json.loads((REPO / 'tests/fixtures/sample-sweep-guidellm.json').read_text())['sweep']
    if missing_p90:
        for point in points:
            point['ttft_ms_p90'] = None
            point['itl_ms_p90'] = None
    draw(benchmark_page, points, 'full-sweep')
    expect(benchmark_page.locator('canvas')).to_have_count(3)
    series = benchmark_page.evaluate('chartConfigs[0].data.datasets')
    assert [s['label'] for s in series] == (['p50', 'p95', 'p99'] if missing_p90 else ['p50', 'p90', 'p95', 'p99'])
    assert next(s for s in series if s['label'] == 'p99')['hidden'] is True
    assert next(s for s in series if s['label'] == 'p50')['hidden'] is False


def test_missing_chart_library_preserves_stats_and_evidence(benchmark_page):
    points = json.loads((REPO / 'tests/fixtures/sample-sweep-guidellm.json').read_text())['sweep']
    errors = []
    benchmark_page.on('pageerror', lambda error: errors.append(str(error)))
    benchmark_page.evaluate('delete window.Chart')
    item = {'run': {'run_id': 'full-sweep', 'harness': 'guidellm'},
            'result': {'metrics': {'output_tok_s': 1120}, 'sweep': points,
                       'completeness': 'full-sweep'}}
    show_direct_runs(benchmark_page, item)
    expect(benchmark_page.locator('.stat-card').first).to_be_visible()
    expect(benchmark_page.get_by_text('Charts unavailable.', exact=False)).to_be_visible()
    expect(benchmark_page.locator('canvas')).to_have_count(0)
    benchmark_page.get_by_text('Run: full-sweep', exact=True).click()
    expect(benchmark_page.locator('details').get_by_text('1120', exact=True)).to_be_visible()
    assert errors == []


def test_provenance_links_and_no_cross_run_sweep(benchmark_page):
    run = {'run_id': 'test-run', 'harness': 'aiperf', 'environment': {}, 'forge': {
        'mlflow_run_url': 'https://mlflow.example/#/experiments/470/runs/child',
        'mlflow_tracking_uri': 'https://mlflow.example', 'mlflow_experiment_id': '470',
        'mlflow_parent_run_id': 'parent', 'mlflow_workspace': 'forge-sandbox',
        'tested_revision': 'a' * 40, 'completeness': 'smoke'}}
    item = {'run': run, 'result': {'metrics': {}, 'sweep': [
        {'concurrency': c, 'output_tok_s': c * 10} for c in (1, 5)]}}
    show_direct_runs(benchmark_page, item, item)
    expect(benchmark_page.locator('canvas')).to_have_count(0)
    expect(benchmark_page.locator('.stat-card')).to_have_count(2)
    expect(benchmark_page.get_by_role('link', name='View run in MLflow', include_hidden=True)).to_have_count(2)
    expect(benchmark_page.get_by_role('link', name='View Forge execution', include_hidden=True)).to_have_count(2)
    item['run']['forge']['mlflow_run_url'] = 'javascript:alert(1)'
    item['run']['forge']['mlflow_tracking_uri'] = 'https://user:password@mlflow.example'
    benchmark_page.evaluate('(item) => { document.getElementById("app").replaceChildren(renderEvidenceDetail(item, {validation: {}})); }', item)
    expect(benchmark_page.locator('a')).to_have_count(0)


def manual_entry():
    platform = {'stack': 'vllm', 'version': '0.33.0rc1.dev573'}
    return {'id': 'manual', 'model_id': 'synthetic', 'validation': {}, 'maturity': 'contributed',
            'platform': platform, 'workload_profile': 'aiperf-agentx-1m', 'evidence': [{
                'run': {'run_id': 'manual-agentx', 'evidence_source': 'local-aiperf', 'harness': 'aiperf',
                        'platform': platform, 'environment': {
                            'vllm_version': platform['version'], 'image_reference': 'example.org/vllm:historical',
                            'qualification': 'Historical development image; digest not recorded. <b>untrusted</b>'},
                        'workload': {'profile': 'aiperf-agentx-1m', 'input_config': {'scenario': 'agentx',
                                     'datasets': [{'name': 'main', 'max_context_length': 1048576}]}}},
                'result': {'metrics': {'output_tok_s': 1600}, 'completeness': 'partial', 'sweep': [
                    {'concurrency': c, 'output_tok_s': c * 10} for c in (160, 3, 17)]}}]}


def test_manual_run_filter_charts_and_visible_provenance(benchmark_page):
    page = benchmark_page
    entry = manual_entry()
    page.evaluate('entry => { window.testEntry = entry; state.filters = {workload: "agentic"}; document.getElementById("app").replaceChildren(renderBenchmark(entry)); }', entry)
    expect(page.locator('.benchmark-run')).to_have_count(1)
    expect(page.locator('.evidence-qualification').first).to_contain_text('Manually collected AIPerf')
    expect(page.get_by_text('Historical development image; digest not recorded. <b>untrusted</b>', exact=True)).to_be_visible()
    expect(page.locator('.benchmark-run b')).to_have_count(0)
    expect(page.get_by_text('1,048,576 tokens', exact=False)).to_be_visible()
    expect(page.get_by_text('vllm 0.33.0rc1.dev573', exact=True).first).to_be_visible()
    expect(page.get_by_text('example.org/vllm:historical', exact=True).first).to_be_visible()
    assert page.locator('.evidence-detail').get_attribute('open') is None
    assert page.evaluate('chartConfigs[0].data.labels') == ['3', '17', '160']
    expect(page.locator('.stat-card')).to_contain_text('at C=160')
    expect(page.locator('.benchmark-run > h3')).to_have_text('manual-agentx · partial')
    page.get_by_text('Run: manual-agentx', exact=True).click()
    expect(page.locator('.evidence-detail')).to_contain_text('vllm 0.33.0rc1.dev573')
    expect(page.locator('.evidence-detail')).to_contain_text('example.org/vllm:historical')


def test_manual_historical_platform_is_not_relabelled_by_filter(benchmark_page):
    page = benchmark_page
    entry = manual_entry()
    entry['platform'] = {'stack': 'vllm', 'version': 'v0.34.0'}
    page.evaluate('entry => { window.testEntry = entry; state.filters = {}; document.getElementById("app").replaceChildren(renderBenchmark(entry)); }', entry)
    expect(page.get_by_text('vllm 0.33.0rc1.dev573', exact=True).first).to_be_visible()
    expect(page.locator('.benchmark-run > .evidence-qualification').first).to_contain_text('not independent validation')
    expect(page.locator('.benchmark-run > .evidence-qualification').first).to_contain_text('equivalence')
    page.evaluate('state.filters = {workload: "agentic"}; document.getElementById("app").replaceChildren(renderBenchmark(testEntry))')
    expect(page.get_by_text('No benchmark evidence identified for this workload and platform', exact=True)).to_be_visible()


def test_manual_unknown_cap_and_full_sweep_do_not_imply_validation(benchmark_page):
    entry = manual_entry()
    entry['evidence'][0]['run']['workload']['input_config']['datasets'] = [{'name': 'main'}]
    entry['evidence'][0]['result']['completeness'] = 'full-sweep'
    benchmark_page.evaluate('entry => document.getElementById("app").replaceChildren(renderBenchmark(entry))', entry)
    expect(benchmark_page.get_by_text('Not recorded', exact=False).first).to_be_visible()
    expect(benchmark_page.locator('.evidence-qualification').first).to_contain_text('coverage')
    expect(benchmark_page.locator('.status-badge--verified')).to_have_count(0)


def test_mixed_origins_qualified_before_numbers_and_filter_transitions(benchmark_page):
    page = benchmark_page
    entry = manual_entry()
    entry['engine'] = {'version': '0.34.0'}
    entry['evidence'] = []
    source = {'url': 'https://github.com/example/repo/blob/' + 'a' * 40 + '/run.yaml'}
    for origin in ('same-platform', 'other-platform', 'unknown'):
        platform = entry['platform'] if origin == 'same-platform' else {'stack': 'rhoai', 'version': '3.5'}
        entry['evidence'].append({
            'run': {'run_id': origin, 'harness': 'aiperf', 'platform': platform,
                    'environment': {'vllm_version': '0.24.0', 'image_visibility': 'private'},
                    'workload': {'expectations': {'workloads': [{'harness': 'aiperf', 'key': 'aiperf-agentx-128k'}]}}},
            'attribution': {
                'origin': origin, 'tested_platform': platform if origin != 'unknown' else None,
                'configuration': {'state': 'mismatch' if origin == 'same-platform' else 'unproven',
                                  'reason': 'Configuration differs.' if origin == 'same-platform' else 'Configuration equivalence unproven.'},
                'origin_entry_id': 'origin-current' if origin == 'other-platform' else None,
                'run_source': source, 'result_source': source,
                'tested_revision_source': {'url': 'https://github.com/example/repo/tree/' + 'b' * 40},
                'source_note': 'Exact tested manifest link is unavailable.'},
            'result': {'metrics': {}, 'completeness': 'smoke', 'sweep': [{'concurrency': 1, 'output_tok_s': 42}]}})
    page.evaluate('entry => {window.testEntry = entry; state.filters = {}; document.getElementById("app").replaceChildren(renderBenchmark(entry));}', entry)
    expect(page.locator('.companion-notice')).to_have_count(0)
    blocks = page.locator('.evidence-attribution')
    expect(blocks.nth(0)).to_contain_text('Measured on vllm')
    expect(blocks.nth(0)).to_contain_text('Configuration differs.')
    expect(blocks.nth(0)).not_to_contain_text('was not benchmarked')
    expect(blocks).to_have_count(1)
    assert page.locator('.benchmark-run').evaluate_all("""runs => runs.every(run =>
        !!(run.querySelector('.evidence-attribution').compareDocumentPosition(run.querySelector('.stat-card')) & Node.DOCUMENT_POSITION_FOLLOWING)
        && !run.querySelector('details').open)""")
    expect(page.locator('.benchmark-run > .evidence-qualification')).to_have_count(1)
    expect(blocks.get_by_role('link', name='Tested recipe revision')).to_have_attribute('href', 'https://github.com/example/repo/tree/' + 'b' * 40)
    assert 'derived' not in page.locator('#app').inner_text().lower()
    page.evaluate('state.filters = {workload: "agentic"}; document.getElementById("app").replaceChildren(renderBenchmark(testEntry))')
    expect(page.locator('.benchmark-run')).to_have_count(1)
    expect(page.locator('.companion-notice')).to_have_count(0)
    page.evaluate('state.filters = {}; document.getElementById("app").replaceChildren(renderBenchmark(testEntry))')
    expect(page.locator('.benchmark-run')).to_have_count(1)
