"""Native export replay must prove numbers without claiming execution attestation."""
import json
from pathlib import Path
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from import_local_aiperf import import_run
from local_aiperf import checksum, json_load, normalize, replay_run
from validate import validate_benchmark_run

ROOT = Path(__file__).resolve().parents[1]


def export(concurrency=4):
    # Synthetic minimal native 1.4 shape, matching PR #130. No contributor data.
    return {'schema_version': '1.4', 'aiperf_version': '1.0.9', 'was_cancelled': False,
            'input_config': {
                'models': {'items': [{'name': 'example/model'}]},
                'datasets': [{'dataset': 'example-traces', 'max_context_length': 1048576}],
                'phases': [{'kind': 'profiling', 'type': 'concurrency', 'concurrency': concurrency,
                            'duration': 3600, 'timing_mode': 'agentic_replay'}],
                'artifacts': {'dir': '/redacted'}, 'scenario': 'agentx'},
            'time_to_first_token': {'unit': 'sec', 'avg': 0.2, 'p50': 0.1},
            'inter_token_latency': {'unit': 'ms', 'avg': 3},
            'request_count': {'unit': 'requests', 'avg': 100.0},
            'output_token_throughput': {'unit': 'tokens/sec', 'avg': 20},
            'benchmark_duration': {'unit': 'sec', 'avg': 3599}}


def run():
    return {'schema_version': 2, 'run_id': 'manual-example', 'recipe_id': 'example',
            'evidence_source': 'local-aiperf', 'harness': 'aiperf', 'deployment_scope': 'multi-node',
            'hardware_profile': 'hardware-profiles/example.yaml', 'hardware_profile_revision': 1,
            'platform': {'stack': 'vllm', 'version': 'historical-dev'},
            'environment': {'qualification': 'Manual contributor run; image digest not recorded.'},
            'command': 'aiperf profile <sanitized recorded invocation>', 'result': 'result.json',
            'local_aiperf': {'normalizer_version': 1}, 'workload': {'profile': 'agentx-1m'},
            'artifacts': [{'type': 'raw-output', 'path': 'raw/c4.json'}]}


def test_units_missing_and_reference_selection():
    result, workload = normalize([export(8), export(4)], run(), 'nvidia-example-x8')
    assert result['reference_concurrency'] == 8
    assert result['metrics']['ttft_ms_avg'] == 200
    assert result['metrics']['ttft_ms_p90'] is None
    assert result['metrics']['total_requests'] == 100
    assert 'total_tok_s' not in result['metrics']
    assert result['completeness'] == 'partial'
    assert workload['input_config']['datasets'][0]['max_context_length'] == 1048576
    assert 'concurrency' not in workload['input_config']['phases'][0]
    assert 'dir' not in workload['input_config']['artifacts']


def test_explicit_expected_coverage_not_point_count():
    metadata = run()
    metadata['local_aiperf']['expected_concurrencies'] = [4]
    assert normalize([export()], metadata, 'gpu')[0]['completeness'] == 'full-sweep'
    metadata['local_aiperf']['expected_concurrencies'] = [4, 8]
    assert normalize([export()], metadata, 'gpu')[0]['completeness'] == 'partial'


@pytest.mark.parametrize('edit', [
    lambda d: d.update(schema_version='2.0'),
    lambda d: d.update(was_cancelled=True),
    lambda d: d.update(metadata={'submission_valid': False}),
    lambda d: d['input_config']['phases'][0].update(concurrency=1.5),
    lambda d: d['input_config']['phases'][0].update(concurrency=True),
    lambda d: d['time_to_first_token'].update(unit='tokens'),
    lambda d: d['time_to_first_token'].update(avg=float('inf')),
    lambda d: d['time_to_first_token'].update(avg=-1),
    lambda d: d['request_count'].update(avg=3.2),
])
def test_invalid_exports(edit):
    document = export()
    edit(document)
    with pytest.raises(ValueError):
        normalize([document], run(), 'gpu')


def test_duplicate_and_mixed_workload():
    with pytest.raises(ValueError, match='duplicate concurrency'):
        normalize([export(), export()], run(), 'gpu')
    document = export(8)
    document['input_config']['datasets'][0]['max_context_length'] = 128000
    with pytest.raises(ValueError, match='mixed'):
        normalize([export(), document], run(), 'gpu')
    metadata = run()
    metadata['workload']['profile'] = 'aiperf-agentx-unlimited-context'
    with pytest.raises(ValueError, match='context cap'):
        normalize([export()], metadata, 'gpu')


def test_strict_json():
    for text in ('{"x": 1, "x": 2}', '{"x": NaN}', '{"x": 1e999}', '{"x": -1e999}'):
        with pytest.raises(ValueError):
            json_load(text)


def test_finite_json_floats_are_preserved():
    assert json_load('{"duration": 3.6e3, "ratio": 0.95, "offset": -0.25}') == {
        'duration': 3600.0, 'ratio': 0.95, 'offset': -0.25}


@pytest.fixture
def staged(tmp_path):
    (tmp_path / 'schema').mkdir()
    for name in ('benchmark-run', 'benchmark-result'):
        (tmp_path / 'schema' / f'{name}.schema.json').write_bytes(
            (ROOT / 'schema' / f'{name}.schema.json').read_bytes())
    (tmp_path / 'hardware-profiles').mkdir()
    (tmp_path / 'hardware-profiles/example.yaml').write_text(
        'profile_revision: 1\naccelerator_key: nvidia-example-x8\n')
    path = tmp_path / 'models/example/recipes/example/results/manual-example/run.yaml'
    path.parent.mkdir(parents=True)
    (path.parent / 'raw').mkdir()
    (path.parent / 'raw/c4.json').write_text(json.dumps(export()))
    path.write_text(yaml.safe_dump(run()))
    recipe = path.parent.parent.parent / 'recipe.yaml'
    recipe.write_text('recipe_id: example\nmaturity: contributed\ndeployment:\n  scope: multi-node\n'
                      'hardware_profile: hardware-profiles/example.yaml\n')
    return tmp_path, path, recipe


def test_import_dry_run_apply_idempotence_and_offline_validation(staged):
    repo, path, recipe = staged
    before = {p: p.read_bytes() for p in repo.rglob('*') if p.is_file()}
    assert import_run(repo, path)['applied'] is False
    assert before == {p: p.read_bytes() for p in repo.rglob('*') if p.is_file()}
    with pytest.raises(ValueError, match='reviewed'):
        import_run(repo, path, apply=True)
    import_run(repo, path, apply=True, reviewed=True)
    metadata = yaml.safe_load(path.read_text())
    result = replay_run(repo, path, metadata)
    assert result['run_id'] == 'manual-example'
    assert metadata['platform']['version'] == 'historical-dev'
    assert 'image_digest' not in metadata['environment']
    assert yaml.safe_load(recipe.read_text())['maturity'] == 'contributed'
    assert validate_benchmark_run(repo, path, metadata)[0] == []
    before = {p: p.read_bytes() for p in repo.rglob('*') if p.is_file()}
    import_run(repo, path, apply=True, reviewed=True)
    assert before == {p: p.read_bytes() for p in repo.rglob('*') if p.is_file()}


@pytest.mark.parametrize('kind', ['raw', 'result', 'workload', 'checksum', 'escape', 'size'])
def test_offline_tampering_rejected(staged, kind):
    repo, path, _ = staged
    import_run(repo, path, apply=True, reviewed=True)
    metadata = yaml.safe_load(path.read_text())
    if kind == 'raw':
        (path.parent / 'raw/c4.json').write_text(json.dumps(export(8)))
    elif kind == 'result':
        result_path = path.parent / 'result.json'
        result = json.loads(result_path.read_text())
        result['metrics']['output_tok_s'] = 999
        result_path.write_text(json.dumps(result))
    elif kind == 'workload':
        metadata['workload']['input_config']['datasets'][0]['max_context_length'] = 128000
    elif kind == 'checksum':
        metadata['artifacts'][0]['checksum'] = 'sha256:' + '0' * 64
    elif kind == 'escape':
        metadata['artifacts'][0]['path'] = '../../../../../../../outside.json'
    else:
        metadata['artifacts'][0]['size_bytes'] = 0
    assert validate_benchmark_run(repo, path, metadata)[0]


def test_conflicting_import_never_overwrites(staged):
    repo, path, _ = staged
    (path.parent / 'result.json').write_text('{}')
    with pytest.raises(ValueError, match='existing result differs'):
        import_run(repo, path, apply=True, reviewed=True)
    assert (path.parent / 'result.json').read_text() == '{}'


def test_overflow_in_workload_is_rejected_by_import_and_validation(staged):
    repo, path, _ = staged
    import_run(repo, path, apply=True, reviewed=True)
    raw_path = path.parent / 'raw/c4.json'
    document = export()
    document['input_config']['phases'][0]['duration'] = 'overflow'
    raw = json.dumps(document).replace('"overflow"', '1e999').encode()
    raw_path.write_bytes(raw)
    metadata = yaml.safe_load(path.read_text())
    metadata['artifacts'][0].update(checksum=checksum(raw), size_bytes=len(raw))
    path.write_text(yaml.safe_dump(metadata))
    with pytest.raises(ValueError, match='non-finite JSON number'):
        import_run(repo, path)
    errors, _ = validate_benchmark_run(repo, path, metadata)
    assert any('non-finite JSON number' in error for error in errors)


@pytest.mark.parametrize('visibility', [None, 'public', 'private'])
def test_visibility_policy_is_shared_by_import_and_validation(staged, visibility):
    repo, path, _ = staged
    import_run(repo, path, apply=True, reviewed=True)
    metadata = yaml.safe_load(path.read_text())
    if visibility is not None:
        metadata['environment']['image_visibility'] = visibility
    path.write_text(yaml.safe_dump(metadata))
    if visibility == 'private':
        with pytest.raises(ValueError, match='private-image exports'):
            import_run(repo, path)
        errors, _ = validate_benchmark_run(repo, path, metadata)
        assert any('private-image exports' in error for error in errors)
    else:
        assert import_run(repo, path)['applied'] is False
        assert validate_benchmark_run(repo, path, metadata)[0] == []
