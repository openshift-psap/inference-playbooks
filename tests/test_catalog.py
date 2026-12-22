"""v4 contract tests; measurement/compatibility fixtures are deliberately synthetic."""
import copy
import json
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
from catalog import build_catalog, build_identity, canonical, site_settings, validation_badge, evidence_attribution
from render import render_recipe

BUILD = {'source_sha': 'a' * 40, 'dirty': False}


@pytest.fixture
def repo(tmp_path):
    # Contributor evidence replays its tested Git snapshot. Keep that history
    # while copying current inputs so tests also exercise uncommitted changes.
    subprocess.run(['git', 'clone', '--quiet', '--shared', '--no-checkout', str(REPO), str(tmp_path)], check=True)
    for name in ('models', 'schema', 'templates', 'hardware-profiles', 'engine-versions'):
        shutil.copytree(REPO / name, tmp_path / name)
    shutil.copyfile(REPO / 'OWNERS', tmp_path / 'OWNERS')
    return tmp_path


def catalog(repo=REPO):
    return build_catalog(repo, BUILD)


def test_authored_checkpoint_change_retains_historical_evidence(repo):
    from forge_model_identity import tested_model_identity
    from recipe_inputs import configuration_digest
    path = repo / 'models/deepseek-v4.1-flash/recipes/h200-x8-tp8-dspark5/recipe.yaml'
    recipe = yaml.safe_load(path.read_text())
    recipe['authorship'] = {'author': 'thameem-abbas', 'pr': 210}
    path.write_text(yaml.safe_dump(recipe))
    model = yaml.safe_load((path.parents[2] / 'model.yaml').read_text())
    receipt_path = next(path.parent.glob('results/*/forge-import.json'))
    receipt = json.loads(receipt_path.read_text())
    receipt['version'] = 2
    for output in receipt['outputs']:
        output['configuration_sha256'] = configuration_digest(repo, path, {'stack': 'rhoai', 'version': '3.6'})
        output['tested_model'] = tested_model_identity(recipe, model)
    receipt_path.write_text(json.dumps(receipt))
    subprocess.run(['git', 'add', '.'], cwd=repo, check=True)
    subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'user.name=Test',
                    '-c', 'user.email=test@example.com', 'commit', '-qm', 'Reviewed fixture'], cwd=repo, check=True)
    before = next(entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == recipe['recipe_id'])
    assert before['maturity'] == 'validated'
    recipe['serving']['model'] = 'different/checkpoint'
    path.write_text(yaml.safe_dump(recipe))
    after = next(entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == recipe['recipe_id'])
    assert after['maturity'] == 'day-zero'
    assert after['evidence'] == before['evidence']


def write_settings(repo, settings):
    (repo / 'site').mkdir(exist_ok=True)
    (repo / 'site/settings.yaml').write_text(yaml.safe_dump(settings))


@pytest.mark.parametrize('settings', [
    None, [], {'unknown': {}}, {'featured': None}, {'featured': []},
    {'featured': {}}, {'featured': {'model_id': 'm', 'stack': 's'}},
    {'featured': {'model_id': 'm', 'stack': 's', 'version': 3.6}},
    {'featured': {'model_id': 'm', 'stack': '', 'version': 'v'}},
    {'featured': {'model_id': 'm', 'stack': 's', 'version': 'v', 'recipe_id': None}},
    {'featured': {'model_id': 'm', 'stack': 's', 'version': 'v', 'typo': 'r'}},
])
def test_malformed_site_settings_fail(tmp_path, settings):
    write_settings(tmp_path, settings)
    with pytest.raises(ValueError, match='site/settings.yaml'):
        site_settings(tmp_path)


def test_duplicate_site_setting_rejected(tmp_path):
    write_settings(tmp_path, {})
    (tmp_path / 'site/settings.yaml').write_text('featured: {}\nfeatured: {}\n')
    with pytest.raises(ValueError, match='site/settings.yaml'):
        site_settings(tmp_path)


def test_featured_catalog_preserves_entries_and_omission(repo, capsys):
    original = catalog(repo)
    assert 'featured' not in original
    write_settings(repo, {})
    assert catalog(repo) == original
    entry = next(entry for entry in original['entries'] if not entry['blocked'])
    featured = {'model_id': entry['model_id'], **entry['platform']}
    for exact in (featured, {**featured, 'recipe_id': entry['recipe_id']}):
        write_settings(repo, {'featured': exact})
        assert catalog(repo) == {**original, 'featured': exact}
        assert 'featured target unavailable' not in capsys.readouterr().err
    for missing in ('model_id', 'stack', 'version', 'recipe_id'):
        target = {**featured, missing: 'missing'}
        write_settings(repo, {'featured': target})
        assert catalog(repo) == {**original, 'featured': target}
        assert 'featured target unavailable' in capsys.readouterr().err


def test_blocked_featured_warns(repo, capsys):
    path = gemma_path(repo)
    recipe = yaml.safe_load(path.read_text())
    recipe['platforms'][0].update(blocked=True, reason='Synthetic blocked target')
    path.write_text(yaml.safe_dump(recipe))
    original = catalog(repo)
    entry = next(entry for entry in original['entries'] if entry['blocked'])
    featured = {'model_id': entry['model_id'], **entry['platform'], 'recipe_id': entry['recipe_id']}
    write_settings(repo, {'featured': featured})
    assert catalog(repo)['featured'] == featured
    assert 'featured target unavailable' in capsys.readouterr().err


def gemma_path(repo):
    return next(repo.glob('models/gemma-4/recipes/*/recipe.yaml'))


def clone_recipe(repo, name):
    original = gemma_path(repo)
    destination = original.parent.parent / name
    shutil.copytree(original.parent, destination)
    recipe = yaml.safe_load(original.read_text())
    # Synthetic identities must not inherit the source recipe's measured runs.
    recipe.pop('benchmark_runs', None)
    recipe['maturity'] = 'day-zero'
    recipe['recipe_id'] = name
    path = destination / 'recipe.yaml'
    path.write_text(yaml.safe_dump(recipe))
    return path, recipe


def test_current_entries_follow_repository_inputs():
    result = catalog()
    assert result['schema_version'] == 2
    recipes = [yaml.safe_load(path.read_text()) for path in REPO.glob('models/*/recipes/*/recipe.yaml')]
    assert len(result['entries']) == sum(len(recipe['platforms']) for recipe in recipes)
    assert {model['id'] for model in result['models']} == {recipe['model_id'] for recipe in recipes}
    for entry in result['entries']:
        path = REPO / entry['source']['path']
        recipe = yaml.safe_load(path.read_text())
        expected = [str((path.parent / reference).relative_to(REPO))
                    for reference in recipe.get('benchmark_runs', [])]
        assert [evidence['source']['path'] for evidence in entry['evidence']] == expected
        if 'authorship' in recipe:
            assert entry['authorship'] == recipe['authorship']
            assert entry['declared_maturity'] == recipe['maturity']
            assert (entry['maturity'] in ('validated', 'production')) == (
                entry['validation']['state'] == 'benchmark-validated')
        else:
            assert entry['maturity'] == recipe['maturity']
        assert entry['quantization'] == recipe.get('quantization')
        assert entry['custom_labels'] == recipe.get('custom_labels', [])
        if 'authorship' not in recipe and recipe['maturity'] not in ('validated', 'production'):
            assert entry['validation']['state'] == 'none'
    assert len({entry['id'] for entry in result['entries']}) == len(result['entries'])


def test_deterministic_exact_artifacts_and_allocation():
    assert canonical(catalog()) == canonical(catalog())
    for entry in catalog()['entries']:
        for artifact in entry['artifacts']:
            assert artifact['body'].encode() == (REPO / artifact['source']['path']).read_bytes()
        assert entry['commands'] == []
    gemma = next(entry for entry in catalog()['entries'] if entry['model_id'] == 'gemma-4')
    assert gemma['hardware']['data']['accelerators']['count_per_node'] == 8
    assert gemma['gpu_allocation']['declared_gpus_per_replica'] == 1


@pytest.mark.parametrize('quantization', [None, 'FP8'])
def test_quantization_is_explicit_not_inferred_from_checkpoint(repo, quantization):
    path = gemma_path(repo)
    recipe = yaml.safe_load(path.read_text())
    recipe['serving']['model'] = 'synthetic/checkpoint-FP8'
    recipe.pop('benchmark_runs', None)
    recipe['maturity'] = 'day-zero'
    if quantization:
        recipe['quantization'] = quantization
    else:
        recipe.pop('quantization', None)
    path.write_text(yaml.safe_dump(recipe))
    render_recipe(repo, path)
    entry = next(entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == recipe['recipe_id'])
    assert entry['quantization'] == quantization


def test_quickstart_commands_and_expected_results_retain_source(repo):
    path = gemma_path(repo)
    recipe = yaml.safe_load(path.read_text())
    notes_path = path.parent / recipe['notes']
    notes = yaml.safe_load(notes_path.read_text())
    notes['quickstart'] = [
        {'step': 'Existing prose', 'detail': 'Review the source manifests.'},
        {'step': 'Inspect', 'commands': 'oc get pods\noc get services', 'expected': 'Inspect the status.'},
    ]
    notes_path.write_text(yaml.safe_dump(notes))
    entry = next(entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == recipe['recipe_id'])
    assert entry['notes']['quickstart'] == notes['quickstart']


@pytest.mark.parametrize('field, value', [('commands', ''), ('expected', ''), ('commands', ['oc get pods']), ('expected', 42)])
def test_invalid_quickstart_fields_fail_validation(repo, field, value):
    path = gemma_path(repo)
    recipe = yaml.safe_load(path.read_text())
    notes_path = path.parent / recipe['notes']
    notes = yaml.safe_load(notes_path.read_text())
    notes['quickstart'] = [{'step': 'Inspect', field: value}]
    notes_path.write_text(yaml.safe_dump(notes))
    with pytest.raises(ValueError):
        catalog(repo)


def test_platform_versions_and_colliding_filter_dimensions(repo):
    path, recipe = clone_recipe(repo, 'synthetic-ambiguous')
    recipe['platforms'].append({**recipe['platforms'][0], 'version': 'v0.25.0'})
    path.write_text(yaml.safe_dump(recipe))
    render_recipe(repo, path)
    entries = [entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == 'synthetic-ambiguous']
    assert len(entries) == 2
    assert len({entry['id'] for entry in entries}) == 2
    assert len({entry['hardware']['accelerator_key'] for entry in entries}) == 1


def test_custom_labels_round_trip_preserves_deployment_and_evidence(repo):
    path, recipe = clone_recipe(repo, 'synthetic-labels')
    recipe['platforms'].append({**recipe['platforms'][0], 'version': 'v0.25.0',
                                'blocked': True, 'reason': 'Synthetic blocker'})
    path.write_text(yaml.safe_dump(recipe))
    render_recipe(repo, path)
    before = catalog(repo)
    recipe['custom_labels'] = ['kv-cache-maximized', 'latency']
    path.write_text(yaml.safe_dump(recipe))
    source = path.read_bytes()
    render_recipe(repo, path)
    assert path.read_bytes() == source
    after = catalog(repo)
    assert canonical(after) == canonical(catalog(repo))
    labeled = [entry for entry in after['entries'] if entry['recipe_id'] == recipe['recipe_id']]
    assert len(labeled) == 2 and any(entry['blocked'] for entry in labeled)
    assert all(entry['custom_labels'] == recipe['custom_labels'] for entry in labeled)
    # Every other catalog value, including artifact bytes and compatibility,
    # maturity and evidence badges, must remain identical.
    for entry in after['entries']:
        entry['custom_labels'] = []
    assert after == before


@pytest.mark.parametrize('labels', [None, ['duplicate', 'duplicate'], ['latency-oriented'], ['Invalid']])
def test_invalid_custom_labels_fail_catalog(repo, labels):
    path = gemma_path(repo)
    recipe = yaml.safe_load(path.read_text())
    recipe['custom_labels'] = labels
    path.write_text(yaml.safe_dump(recipe))
    with pytest.raises(ValueError):
        catalog(repo)


def test_profile_identity_is_not_erased_by_accelerator_group(repo):
    original_id = yaml.safe_load(gemma_path(repo).read_text())['recipe_id']
    path, recipe = clone_recipe(repo, 'synthetic-other-profile')
    profile = yaml.safe_load((repo / recipe['hardware_profile']).read_text())
    profile['profile_id'] = 'synthetic-profile'
    profile['profile_revision'] += 1
    (repo / 'hardware-profiles/synthetic-profile.yaml').write_text(yaml.safe_dump(profile))
    recipe['hardware_profile'] = 'hardware-profiles/synthetic-profile.yaml'
    path.write_text(yaml.safe_dump(recipe))
    render_recipe(repo, path)
    entries = [entry for entry in catalog(repo)['entries'] if entry['recipe_id'] in (original_id, recipe['recipe_id'])]
    assert len({entry['hardware']['accelerator_key'] for entry in entries}) == 1
    assert len({entry['hardware']['path'] for entry in entries}) == 2


def test_mi355x_profile_is_exposed_in_catalog(repo):
    path, recipe = clone_recipe(repo, 'synthetic-mi355x')
    recipe['hardware_profile'] = 'hardware-profiles/amd-mi355x-oam-8x-r1.yaml'
    path.write_text(yaml.safe_dump(recipe))
    _, errors = render_recipe(repo, path)
    assert not errors, errors

    entry = next(entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == recipe['recipe_id'])
    assert entry['hardware']['data']['accelerators']['vendor'] == 'amd'
    assert entry['hardware']['data']['accelerators']['model'] == 'MI355X'


def test_blocked_platform_and_optional_notes(repo):
    path, recipe = clone_recipe(repo, 'synthetic-blocked')
    recipe.pop('notes', None)
    recipe['platforms'][0].update(blocked=True, reason='Explicit synthetic blocker')
    path.write_text(yaml.safe_dump(recipe))
    entry = next(entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == recipe['recipe_id'])
    assert entry['blocked'] and entry['reason'] == 'Explicit synthetic blocker'
    assert entry['artifacts'] == [] and entry['notes'] is None


def test_model_without_recipes_and_empty_catalog(tmp_path):
    for directory in ('schema', 'engine-versions'):
        shutil.copytree(REPO / directory, tmp_path / directory)
    assert catalog(tmp_path)['models'] == []
    model_dir = tmp_path / 'models/bare'
    model_dir.mkdir(parents=True)
    (model_dir / 'model.yaml').write_text('schema_version: 1\nmodel_id: bare\nname: Bare\nfamily: X\nquantizations: [{name: FP8}]\n')
    result = catalog(tmp_path)
    assert result['models'][0]['entry_ids'] == [] and result['entries'] == []


@pytest.mark.parametrize('kind', ['duplicate-key', 'duplicate-entry', 'missing-ref', 'malformed'])
def test_required_input_failures_are_visible(repo, kind):
    path = gemma_path(repo)
    recipe = yaml.safe_load(path.read_text())
    if kind == 'duplicate-key':
        path.write_text(path.read_text() + '\nmodel_id: gemma-4\n')
    elif kind == 'duplicate-entry':
        recipe['platforms'].append(recipe['platforms'][0])
        path.write_text(yaml.safe_dump(recipe))
    elif kind == 'missing-ref':
        recipe['hardware_profile'] = 'hardware-profiles/missing.yaml'
        path.write_text(yaml.safe_dump(recipe))
    else:
        path.write_text('invalid: [\n')
    with pytest.raises((ValueError, yaml.YAMLError)):
        catalog(repo)


def synthetic_evidence():
    entry = copy.deepcopy(catalog()['entries'][0])
    entry['maturity'] = 'validated'
    entry['engine'] = {'state': 'resolved', 'version': '0.24.0'}
    entry['compatibility_signature'].update(model_revision='synthetic-model-revision', workload_sha256='b' * 64)
    environment = {'platform': {'stack': 'rhoai', 'version': 'synthetic'}, 'vllm_version': '0.24.0',
                   'image': 'registry.example.org/synthetic@sha256:' + 'c' * 64,
                   'catalog_compatibility': copy.deepcopy(entry['compatibility_signature'])}
    return entry, [{'run': {'run_id': 'synthetic-run', 'environment': environment}}]


def test_badges_preserve_cross_stack_attribution_and_earlier_engine():
    entry, evidence = synthetic_evidence()
    badge = validation_badge(entry, evidence)
    assert badge['state'] == 'same-engine' and badge['tested_platform']['stack'] == 'rhoai'
    assert badge['tested_platform'] != entry['platform']
    entry['engine']['version'] = '0.25.0'
    badge = validation_badge(entry, evidence)
    assert badge['state'] == 'earlier-engine' and badge['tested_engine'] == '0.24.0'


@pytest.mark.parametrize('origin', ['same', 'stack', 'version', 'legacy', 'missing', 'conflicting', 'incomplete'])
@pytest.mark.parametrize('proof', ['proven', 'unproven', 'mismatch'])
def test_per_run_attribution_is_independent_and_preserves_evidence(origin, proof):
    entry, evidence = synthetic_evidence()
    item = evidence[0]
    run = item['run']
    platform = copy.deepcopy(entry['platform'])
    if origin == 'stack':
        platform['stack'] = 'other'
    if origin == 'version':
        platform['version'] = 'different'
    run['platform'] = platform
    run['environment']['platform'] = copy.deepcopy(platform)
    if origin == 'legacy':
        del run['platform']
    elif origin == 'missing':
        del run['platform']
        del run['environment']['platform']
    elif origin == 'conflicting':
        run['environment']['platform']['version'] = 'conflict'
    elif origin == 'incomplete':
        run['platform'] = {'stack': platform['stack']}
    if proof == 'unproven':
        del run['environment']['catalog_compatibility']
    elif proof == 'mismatch':
        run['environment']['catalog_compatibility']['parallelism'] = {'tp': 999}
    entry['maturity'] = 'contributed'
    entry['validation'] = {'run_id': 'another-run'}
    run['environment']['image_visibility'] = 'private'
    run['forge'] = {'tested_revision': 'f' * 40}
    item['source'] = {'path': 'results/run.yaml', 'url': None}
    original = copy.deepcopy(item)
    origin_id = json.dumps([entry['model_id'], entry['recipe_id'], platform['stack'], platform['version']], separators=(',', ':'))
    result = evidence_attribution(entry, item, {origin_id})
    expected = 'unknown' if origin in ('missing', 'conflicting', 'incomplete') else 'other-platform' if origin in ('stack', 'version') else 'same-platform'
    assert result['origin'] == expected
    assert result['configuration']['state'] == proof
    if proof == 'unproven':
        assert result['configuration']['reason'] == 'Configuration comparison metadata was not recorded for this run.'
    assert result['origin_entry_id'] == (None if expected == 'unknown' else origin_id)
    assert result['tested_manifest_source'] is None
    assert result['tested_revision_source']['url'].endswith('/tree/' + 'f' * 40)
    assert result['run_source']['url'] is None
    assert 'image' not in json.dumps(result)
    assert item == original
    assert evidence_attribution(entry, item, set())['origin_entry_id'] is None
    assert result['engine_relation'] == 'same-engine'
    entry['engine']['version'] = '0.25.0'
    assert evidence_attribution(entry, item, set())['engine_relation'] == 'earlier-engine'


def test_catalog_projection_attribution_does_not_mutate_recorded_runs():
    entries = catalog()['entries']
    for entry in entries:
        for item in entry['evidence']:
            assert 'attribution' not in item['run']
            assert item['run'] == yaml.safe_load(item['run_body'])
            assert item['result'] == json.loads(item['result_body'])
            assert item['attribution']['run_id'] == item['run']['run_id']
            for other in entries:
                if other is entry:
                    continue
                for peer in other['evidence']:
                    if peer['run']['run_id'] == item['run']['run_id']:
                        assert peer is not item
                        assert peer['attribution'] is not item['attribution']


@pytest.mark.parametrize('failure', ['unknown-engine', 'opaque-engine', 'config-mismatch', 'no-model-revision', 'no-digest', 'unvalidated'])
def test_badges_do_not_inherit_without_proof(failure):
    entry, evidence = synthetic_evidence()
    if failure == 'unknown-engine': entry['engine']['state'] = 'unknown'
    elif failure == 'opaque-engine': entry['engine']['version'] = '0.25.0+vendor.1'
    elif failure == 'config-mismatch': evidence[0]['run']['environment']['catalog_compatibility']['parallelism'] = {'tp': 99}
    elif failure == 'no-model-revision': entry['compatibility_signature']['model_revision'] = None
    elif failure == 'no-digest': evidence[0]['run']['environment']['image'] = 'registry.example.org/synthetic:tag'
    else: entry['maturity'] = 'contributed'
    assert validation_badge(entry, evidence)['state'] == 'none'


def test_stdout_is_json_and_does_not_modify_tracked_catalog(tmp_path):
    result = subprocess.run([sys.executable, 'tools/catalog.py', '--stdout'], cwd=REPO, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    dirty = build_identity(REPO)['dirty']
    assert json.loads(result.stdout)['build']['dirty'] == dirty
    assert all((entry['source']['url'] is None) == dirty for entry in json.loads(result.stdout)['entries'])


@pytest.fixture
def snapshot_repo(tmp_path):
    for name in ('schema', 'templates', 'engine-versions'):
        shutil.copytree(REPO / name, tmp_path / name)

    def write(relative, data):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data))
        return path

    # Match the historical model identity, but supply no current benchmark runs.
    write('models/glm-5.2/model.yaml', {
        'schema_version': 2, 'model_id': 'glm-5.2', 'name': 'Synthetic GLM',
        'family': 'Synthetic', 'quantizations': [{'name': 'FP8'}],
        'source': 'huggingface', 'huggingface_id': 'example/synthetic',
        'model_type': 'synthetic', 'architectures': ['SyntheticForCausalLM'],
    })
    profile = 'hardware-profiles/h200.yaml'
    write(profile, {
        'schema_version': 1, 'kind': 'hardware-profile', 'profile_id': 'h200',
        'profile_revision': 1, 'accelerator_key': 'nvidia-h200-x8',
        'correction_log': [{'revision': 1, 'summary': 'Synthetic profile'}],
        'accelerators': {'vendor': 'nvidia', 'model': 'h200', 'count_per_node': 8},
    })
    directory = Path('models/glm-5.2/recipes/synthetic')
    write(directory / 'platforms/rhoai-3.6.yaml', {})
    path = write(directory / 'recipe.yaml', {
        'schema_version': 4, 'recipe_id': 'synthetic', 'model_id': 'glm-5.2',
        'platforms': [{'stack': 'rhoai', 'version': '3.6', 'overrides': 'platforms/rhoai-3.6.yaml'}],
        'hardware_profile': profile, 'workload_profile': 'guidellm-8k1k',
        'deployment_mode': 'tp8', 'optimization_intent': 'latency', 'maturity': 'day-zero',
        'deployment': {'scope': 'single-node'},
        'serving': {'image_selection': 'controller', 'model': 'example/synthetic',
                    'parallelism': {'mode': 'tp', 'tp': 8}, 'args': [], 'port': 8000},
    })
    render_recipe(tmp_path, path)
    return tmp_path


def test_old_snapshot_claims_do_not_become_current_evidence(snapshot_repo):
    snapshot = snapshot_repo / 'catalog/catalog.json'
    snapshot.parent.mkdir()
    shutil.copyfile(REPO / 'tests/fixtures/pr17-original-catalog.json', snapshot)
    entry, = catalog(snapshot_repo)['entries']
    original = json.loads(snapshot.read_text())
    assert any(model['id'] == entry['model_id'] and model['validated'] is True for model in original['models'])
    assert entry['validation']['state'] == 'none'
    assert entry['evidence'] == []


def attach_synthetic_run(repo):
    path = gemma_path(repo)
    recipe = yaml.safe_load(path.read_text())
    directory = path.parent / 'results/synthetic-run'
    directory.mkdir(parents=True)
    raw = b'{"zero":0,"synthetic":true}\n'
    (directory / 'raw.json').write_bytes(raw)
    profile = yaml.safe_load((repo / recipe['hardware_profile']).read_text())
    run = {'schema_version': 1, 'run_id': 'synthetic-run', 'recipe_id': recipe['recipe_id'],
           'deployment_scope': recipe['deployment']['scope'], 'hardware_profile': recipe['hardware_profile'],
           'hardware_profile_revision': profile['profile_revision'], 'harness': 'synthetic-fixture', 'result': 'result.json',
           'artifacts': [{'type': 'raw-output', 'path': 'raw.json', 'checksum': 'sha256:' + hashlib.sha256(raw).hexdigest()}]}
    result = {'schema_version': 1, 'run_id': 'synthetic-run', 'deployment_scope': run['deployment_scope'],
              'accelerator_key': profile['accelerator_key'], 'metrics': {
                  'zero': {'value': 0, 'unit': None, 'statistic': 'unknown-statistic', 'alien': 'kept'}, 'missing': None},
              'raw_metrics': {'unfamiliar': 'preserved'}}
    (directory / 'run.yaml').write_text(yaml.safe_dump(run))
    (directory / 'result.json').write_text(json.dumps(result))
    recipe['benchmark_runs'] = ['results/synthetic-run/run.yaml']
    path.write_text(yaml.safe_dump(recipe))
    return directory, run, result


def test_only_referenced_metrics_preserve_zero_unknown_and_raw_content(repo):
    directory, run, result = attach_synthetic_run(repo)
    (directory / 'unreferenced.json').write_text('{"metrics":{"fabricated":9999}}')
    entry = next(entry for entry in catalog(repo)['entries'] if entry['recipe_id'] == run['recipe_id'])
    evidence = entry['evidence'][0]
    assert evidence['result'] == result
    assert evidence['run'] == run
    assert evidence['run_body'] == (directory / 'run.yaml').read_text()
    assert evidence['result_body'] == (directory / 'result.json').read_text()
    assert 'fabricated' not in evidence['result']['metrics']
    assert entry['validation']['state'] == 'none'


@pytest.mark.parametrize('failure', ['run-id', 'recipe-id', 'scope', 'profile', 'checksum'])
def test_mismatched_or_tampered_evidence_fails(repo, failure):
    directory, run, result = attach_synthetic_run(repo)
    if failure == 'run-id': result['run_id'] = 'different-run'
    elif failure == 'recipe-id': run['recipe_id'] = 'different-recipe'
    elif failure == 'scope': result['deployment_scope'] = 'multi-node'
    elif failure == 'profile': result['accelerator_key'] = 'different-accelerators'
    else: (directory / 'raw.json').write_text('tampered')
    (directory / 'run.yaml').write_text(yaml.safe_dump(run))
    (directory / 'result.json').write_text(json.dumps(result))
    with pytest.raises(ValueError): catalog(repo)
