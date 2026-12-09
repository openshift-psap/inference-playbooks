"""Evidence-backed maturity, independent of engine resolution and author origin."""
import copy
import json
import subprocess
from pathlib import Path
import sys

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
from recipe_maturity import apply_maturity
from recipe_inputs import configuration_digest
from fetch_forge_evidence import import_parent, tested_inputs as compare_tested_inputs
from model_coverage import _platform_status
from test_forge_evidence import kpis, intake, variant_intake, parent_intake, commit_evidence


@pytest.fixture
def validated(parent_intake, request):
    repo, path, revision, client, parent, _, raw = parent_intake
    document = json.loads(raw)
    for test in document['tests']:
        if test['labels'].get('benchmark_tool') == 'guidellm':
            test['labels']['benchmark_key'] = 'IP-8k/1k'
            for metric in test['kpis']:
                if metric.get('is_curve'):
                    metric['values'].append([16, metric['values'][-1][1]])
                if metric['kpi_id'] == 'playbooks_failed_requests':
                    metric['values'] = [[point[0], 3] for point in metric['values']]
    if hasattr(request, 'param'):
        workload, coverage = request.param
        original = next(test for test in document['tests'] if test['labels']['benchmark_tool'] == 'aiperf')
        document['tests'] = []
        for concurrency in (4, 8, 16):
            test = copy.deepcopy(original)
            test['labels'].update(benchmark_key=workload, concurrency=str(concurrency))
            document['tests'].append(test)
        if coverage == 'full-sweep':
            parent['data']['tags'].append({'key': 'playbooks.expected_concurrencies',
                                          'value': json.dumps({'aiperf': [4, 8, 16]})})
    client.kpis = lambda _: ('01__test/002__postprocessing/kpis/kpis.json', json.dumps(document).encode())
    recipe = yaml.safe_load(path.read_text())
    recipe.update(maturity='day-zero', authorship={'author': 'owner', 'pr': 34})
    path.write_text(yaml.safe_dump(recipe))
    (repo / 'OWNERS').write_text('approvers: [owner, kpouget]\nreviewers: [owner]\n')
    import_parent(client, repo, 'd' * 32, revision, 34, 123, require_parent=True)
    commit_evidence(repo)
    return repo, path, revision


def evaluate(repo, path):
    recipe = yaml.safe_load(path.read_text())
    evidence = []
    for reference in recipe['benchmark_runs']:
        run_path = path.parent / reference
        evidence.append({'run': yaml.safe_load(run_path.read_text()),
                         'result': json.loads((run_path.parent / 'result.json').read_text()),
                         'source': {'path': run_path.relative_to(repo).as_posix()}})
    entry = {'blocked': False, 'platform': {'stack': 'vllm', 'version': '0.24.0'},
             'maturity': recipe['maturity'], 'engine': {'state': 'unknown'}, 'evidence': evidence}
    apply_maturity(repo, path, recipe, entry, evidence)
    return entry


def test_partial_success_with_request_errors_and_unknown_engine(validated):
    repo, path, _ = validated
    entry = evaluate(repo, path)
    assert entry['validation']['state'] == 'benchmark-validated'
    assert entry['validation']['completeness'] == 'partial'
    assert entry['maturity_labels'] == ['validated']
    assert _platform_status(entry, entry['platform'])['status'] == 'validated'
    assert _platform_status(entry, {'stack': 'rhoai', 'version': '3.6'})['status'] != 'validated'
    guide = next(item for item in entry['evidence'] if item['run']['harness'] == 'guidellm')
    assert any(point['failed_requests'] for point in guide['result']['sweep'])


@pytest.mark.parametrize('author,labels', [
    ('owner', ['validated']), ('kpouget', ['validated']), ('outside', ['contributed', 'validated']),
])
def test_original_author_and_documentation_edits_preserve_validation(validated, author, labels):
    repo, path, revision = validated
    recipe = yaml.safe_load(path.read_text())
    recipe['authorship']['author'] = author
    recipe['deployment']['status'] = {'state': 'verified', 'method': 'Reviewed Forge evidence'}
    path.write_text(yaml.safe_dump(recipe))
    (path.parent / 'guides').mkdir()
    (path.parent / 'guides/deployment.md').write_text('Updated walkthrough')
    assert evaluate(repo, path)['maturity_labels'] == labels
    compare_tested_inputs(repo, path.relative_to(repo).as_posix(), revision)


@pytest.mark.parametrize('validated', [
    ('aiperf-agentx-128k', 'partial'), ('aiperf-agentx-1m', 'partial'),
    ('aiperf-agentx-128k', 'full-sweep'), ('aiperf-agentx-1m', 'full-sweep'),
], indirect=True)
def test_both_aiperf_profiles_qualify(validated):
    repo, path, _ = validated
    entry = evaluate(repo, path)
    assert entry['maturity'] == 'validated'
    assert entry['validation']['workloads'][0] in {'aiperf-agentx-128k', 'aiperf-agentx-1m'}


@pytest.mark.parametrize('change', ['serving', 'manifest', 'override', 'config', 'hardware', 'model', 'new-manifest'])
def test_serving_edits_invalidate_without_mutating_evidence(validated, change):
    repo, path, _ = validated
    if change == 'serving':
        recipe = yaml.safe_load(path.read_text())
        recipe['serving']['model'] = 'different/model'
        path.write_text(yaml.safe_dump(recipe))
    else:
        target = {
            'manifest': path.parent / 'manifests/vllm-0.24.0/deployment.yaml',
            'override': path.parent / 'platforms/vllm.yaml',
            'config': path.parent / 'config/patch.yaml',
            'hardware': repo / 'hardware-profiles/test.yaml',
            'model': repo / 'models/test/model.yaml',
            'new-manifest': path.parent / 'manifests/vllm-0.24.0/extra.yaml',
        }[change]
        if change == 'model':
            model = yaml.safe_load(target.read_text())
            model['huggingface_id'] = 'different/model'
            target.write_text(yaml.safe_dump(model))
        else:
            target.write_text((target.read_text() if target.exists() else '') + '\nchanged: true\n')
    entry = evaluate(repo, path)
    assert entry['maturity'] == 'day-zero'
    assert 'Serving inputs changed' in entry['validation']['reason']


def test_other_platform_changes_do_not_invalidate(validated):
    repo, path, _ = validated
    recipe = yaml.safe_load(path.read_text())
    recipe['platforms'].append({'stack': 'rhoai', 'version': '3.6', 'overrides': 'platforms/rhoai.yaml'})
    path.write_text(yaml.safe_dump(recipe))
    (path.parent / 'platforms/rhoai.yaml').write_text('{}')
    assert evaluate(repo, path)['maturity'] == 'validated'
    recipe = yaml.safe_load(path.read_text())
    entry = {'blocked': False, 'platform': {'stack': 'rhoai', 'version': '3.6'}}
    apply_maturity(repo, path, recipe, entry, evaluate(repo, path)['evidence'])
    assert entry['maturity'] == 'day-zero'


@pytest.mark.parametrize('change', ['smoke', 'workload', 'non-forge', 'blocked'])
def test_ineligible_evidence(validated, change):
    repo, path, _ = validated
    original = evaluate(repo, path)
    entry = {**original, 'blocked': change == 'blocked'}
    evidence = copy.deepcopy(original['evidence'])
    for item in evidence:
        if change == 'smoke':
            item['result']['completeness'] = 'smoke'
        elif change == 'workload':
            item['run']['workload']['tests'] = [{'benchmark_tool': 'guidellm', 'benchmark_key': 'other'}]
        elif change == 'non-forge':
            item['run']['evidence_source'] = 'contributor-forge'
    apply_maturity(repo, path, yaml.safe_load(path.read_text()), entry, evidence)
    assert entry['validation']['state'] == 'none'


def test_dirty_evidence_cannot_validate(validated):
    repo, path, _ = validated
    run = next(path.parent.glob('results/*/run.yaml'))
    run.write_text(run.read_text() + '\n')
    assert evaluate(repo, path)['validation']['state'] == 'none'


def test_legacy_migration_is_explicit(validated):
    repo, path, _ = validated
    receipt_path = next(path.parent.glob('results/*/forge-import.json'))
    receipt = json.loads(receipt_path.read_text())
    receipt['version'] = 1
    for output in receipt['outputs']:
        output.pop('configuration_sha256')
        output.pop('tested_model')
    receipt_path.write_text(json.dumps(receipt))
    commit_evidence(repo)
    assert 'reviewed configuration binding' in evaluate(repo, path)['validation']['reason']
    recipe = yaml.safe_load(path.read_text())
    recipe.pop('authorship')
    entry = {'maturity': 'day-zero', 'validation': {'state': 'none'}}
    apply_maturity(repo, path, recipe, entry, [])
    assert entry == {'maturity': 'day-zero', 'validation': {'state': 'none'}}


def test_configuration_binding_survives_checkout_without_tested_history(validated, tmp_path):
    repo, path, _ = validated
    clone = tmp_path / 'shallow'
    subprocess.run(['git', 'clone', '--quiet', '--depth=1', repo.as_uri(), str(clone)], check=True)
    assert evaluate(clone, clone / path.relative_to(repo))['maturity'] == 'validated'


def test_repeat_import_does_not_upgrade_legacy_receipt(parent_intake):
    repo, path, revision, client, _, _, _ = parent_intake
    import_parent(client, repo, 'd' * 32, revision, 34, 123, require_parent=True)
    receipt_path = next(path.parent.glob('results/*/forge-import.json'))
    receipt = json.loads(receipt_path.read_text())
    assert receipt['version'] == 2
    receipt['version'] = 1
    for output in receipt['outputs']:
        output.pop('configuration_sha256')
        output.pop('tested_model')
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
    commit_evidence(repo)
    before = receipt_path.read_bytes()
    import_parent(client, repo, 'd' * 32, revision, 34, 123, require_parent=True)
    assert receipt_path.read_bytes() == before


def test_model_comment_and_unrelated_variant_preserve_receipt(parent_intake):
    repo, path, revision, client, _, _, _ = parent_intake
    import_parent(client, repo, 'd' * 32, revision, 34, 123, require_parent=True)
    receipt_path = next(path.parent.glob('results/*/forge-import.json'))
    before = receipt_path.read_bytes()
    model_path = repo / 'models/test/model.yaml'
    model = yaml.safe_load(model_path.read_text())
    model['quantizations'].append({'name': 'new-variant', 'huggingface_id': 'example/unrelated'})
    model_path.write_text(yaml.safe_dump(model) + '\n# Documentation-only edit\n')
    import_parent(client, repo, 'd' * 32, revision, 34, 123, require_parent=True)
    assert receipt_path.read_bytes() == before


@pytest.mark.parametrize('committed', [False, True])
def test_non_forge_edits_preserve_validation(validated, committed):
    repo, path, _ = validated
    directory = path.parent / 'results/local'
    directory.mkdir()
    run_path = directory / 'run.yaml'
    run_path.write_text('evidence_source: local-guidellm\nrun_id: local\n')
    (directory / 'result.json').write_text('{}')
    recipe = yaml.safe_load(path.read_text())
    recipe['benchmark_runs'].append('results/local/run.yaml')
    path.write_text(yaml.safe_dump(recipe))
    if committed:
        commit_evidence(repo)
    run_path.write_text(run_path.read_text() + '\n')
    assert evaluate(repo, path)['maturity'] == 'validated'


def test_dirty_forge_relabel_cannot_bypass_admission(validated):
    repo, path, _ = validated
    run_path = next(path.parent.glob('results/*/run.yaml'))
    run = yaml.safe_load(run_path.read_text())
    run['evidence_source'] = 'local-guidellm'
    run_path.write_text(yaml.safe_dump(run))
    assert evaluate(repo, path)['validation']['state'] == 'none'


def test_checkpoint_change_preserves_historical_replay(validated):
    from validate import validate_benchmark_run
    repo, path, _ = validated
    recipe = yaml.safe_load(path.read_text())
    recipe['serving']['model'] = 'different/model'
    path.write_text(yaml.safe_dump(recipe))
    for run_path in path.parent.glob('results/*/run.yaml'):
        errors, _ = validate_benchmark_run(repo, run_path, yaml.safe_load(run_path.read_text()))
        assert not errors
    assert evaluate(repo, path)['maturity'] == 'day-zero'


def test_model_presentation_preserves_validation(validated):
    repo, path, _ = validated
    model_path = repo / 'models/test/model.yaml'
    model = yaml.safe_load(model_path.read_text())
    model['presentation'] = {'description': 'New description'}
    model['quantizations'].append({'name': 'unrelated', 'huggingface_id': 'other/checkpoint'})
    model_path.write_text(yaml.safe_dump(model) + '\n# A comment\n')
    assert evaluate(repo, path)['maturity'] == 'validated'
