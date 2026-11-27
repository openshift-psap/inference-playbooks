"""Synthetic RC identities only; no GPU or registry access."""
import copy
import json
import subprocess
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))

from private_images import (binding, public_image, resolve_private, replace_serving_images,
                            sanitize_runtime, assert_no_private_tokens, private_tokens, request_binding)
from render import merge_overrides
from engine_versions import resolve_engine, engine_errors
from contributor_bundle import json_bytes, json_load, runtime_identity, write_archive
from import_contributor import import_bundle, replay_run
from test_contributor import source as public_source, evidence as public_evidence, commit
from validate import load_schema, load_schema_registry, validate_document

PRIVATE = {'image_visibility': 'private', 'image_env': 'RHOAI_36_RC_IMAGE'}
SECRET = 'restricted.example.org/internal/runtime:secret-rc2'


@pytest.fixture
def evidence(tmp_path):
    repo, root, deployment = public_source.__wrapped__(tmp_path)
    recipe = yaml.safe_load((root / 'recipe.yaml').read_text())
    recipe['serving'].pop('image')
    recipe['serving'].update(PRIVATE)
    (root / 'recipe.yaml').write_text(yaml.safe_dump(recipe))
    deployment['spec']['template']['spec']['containers'][0]['image'] = public_image(PRIVATE)
    (root / 'manifests/vllm-v0.24.0/deployment.yaml').write_text(yaml.safe_dump(deployment))
    commit(repo)
    return public_evidence.__wrapped__((repo, root, deployment), tmp_path)


def sanitized(evidence):
    repo, root, request, files, _, _ = evidence
    runtime = json_load(files['runtime.json'])
    for key in ('launch', 'pods_before', 'pods_after'):
        runtime[key] = replace_serving_images(runtime[key], public_image(PRIVATE), SECRET)
    recipe = yaml.safe_load((root / 'recipe.yaml').read_text())
    assert runtime_identity({**runtime, '_recipe': recipe}, request)[1] == 'sha256:' + 'c' * 64
    runtime, tokens = sanitize_runtime(runtime, PRIVATE, SECRET)
    from public_metrics import project_native
    from contributor_bundle import checksum
    original = json_bytes({'benchmarks': [{'metrics': {'request_totals': {'successful': 100}}}]})
    projected = project_native(original, 'guidellm')
    files = dict(files, **{'raw/harness-0.json': json_bytes(projected)})
    runtime['native_exports'] = [{'path': 'raw/harness-0.json', 'original_checksum': checksum(original),
                                 'export_checksum': checksum(files['raw/harness-0.json']),
                                 'projection': projected['_public_evidence']}]
    files = dict(files, **{'runtime.json': json_bytes(runtime)})
    assert_no_private_tokens(files, tokens)
    return files


def test_private_binding_does_not_read_environment(monkeypatch):
    monkeypatch.setenv('RHOAI_36_RC_IMAGE', SECRET)
    merged = merge_overrides({'image': 'public.example.org/runtime:old', 'engine': {'old': True}}, PRIVATE)
    assert merged['image'] == public_image(PRIVATE)
    assert SECRET not in repr(merged) and 'engine' not in merged
    switched = merge_overrides(PRIVATE, {'image': 'public.example.org/runtime:ga'})
    assert 'image_env' not in switched and 'image_visibility' not in switched


@pytest.mark.parametrize('value', [{**PRIVATE, 'image': SECRET}, {'image_env': 'RC_IMAGE'},
                                  {**PRIVATE, 'image_env': 'BAD;NAME'}, {'image_visibility': 'private'}])
def test_ambiguous_binding_rejected(value):
    with pytest.raises(ValueError):
        binding(value)


def test_missing_private_value_never_echoes_input():
    for value in ('', 'private', 'bad value SECRET', 'registry.example.org/runtime:$(SECRET)',
                  'user:SECRET@registry.example.org/runtime:rc'):
        with pytest.raises(ValueError, match='missing or invalid') as error:
            resolve_private(PRIVATE, {'RHOAI_36_RC_IMAGE': value})
        assert 'SECRET' not in str(error.value)
    assert resolve_private(PRIVATE, {'RHOAI_36_RC_IMAGE': SECRET}) == SECRET


def test_private_engine_is_bound_to_variable_not_ga_index():
    serving = {**PRIVATE, 'image_usage': {'kind': 'custom', 'note': 'Pre-release runtime'},
               'engine': {'name': 'vllm', 'version': '0.28.0', 'image_env': 'RHOAI_36_RC_IMAGE',
                          'source': 'https://example.org/public-build-notes'}}
    index = {'variants': ['cuda'], 'releases': [{'version': '3.6', 'vllm_version': '0.31.0'}]}
    assert resolve_engine(serving, {}, {'stack': 'rhoai', 'version': '3.6'}, index)['version'] == '0.28.0'
    assert not engine_errors(serving, {}, {'stack': 'rhoai', 'version': '3.6'}, index, True)
    assert engine_errors(serving, {**PRIVATE, 'image_env': 'OTHER_RC'}, {}, index, True)
    default = {**PRIVATE, 'image_usage': {'kind': 'default', 'variant': 'cuda'}}
    resolved = resolve_engine(default, {}, {'stack': 'rhoai', 'version': '3.6'}, index)
    assert resolved['state'] != 'resolved' and resolved['version'] != '0.31.0'


def test_private_archive_import_and_offline_replay(evidence, tmp_path):
    repo, root, request, _, _, _ = evidence
    files = sanitized(evidence)
    bundle = tmp_path / 'private-evidence.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    path = root / 'results' / json_load(files['result.json'])['run_id'] / 'run.yaml'
    run = yaml.safe_load(path.read_text())
    assert run['environment']['image_visibility'] == 'private'
    assert 'image_digest' not in run['environment']
    assert_no_private_tokens({p.name: p.read_bytes() for p in path.parent.iterdir()}, private_tokens(SECRET, ['sha256:' + 'c' * 64]))
    replay_run(repo, path, run)
    # A later public recipe image does not rewrite the historical run or its policy.
    recipe = yaml.safe_load((root / 'recipe.yaml').read_text())
    recipe['serving'].pop('image_env')
    recipe['serving'].pop('image_visibility')
    recipe['serving']['image'] = 'public.example.org/runtime:ga'
    (root / 'recipe.yaml').write_text(yaml.safe_dump(recipe))
    replay_run(repo, path, run)


def test_private_launch_and_runtime_must_still_match(evidence, tmp_path):
    repo, _, request, _, _, _ = evidence
    files = sanitized(evidence)
    runtime = json_load(files['runtime.json'])
    runtime['pods_after']['items'][0]['spec']['containers'][0]['args'].append('--changed')
    files['runtime.json'] = json_bytes(runtime)
    bundle = tmp_path / 'bad.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    with pytest.raises(ValueError, match='configuration differs'):
        import_bundle(repo, bundle, digest, apply=False, reviewed=False)


def test_missing_or_public_policy_cannot_accept_withheld_digest(evidence, tmp_path):
    repo, _, request, _, _, _ = evidence
    files = sanitized(evidence)
    runtime = json_load(files['runtime.json'])
    runtime.pop('image_visibility')
    files['runtime.json'] = json_bytes(runtime)
    bundle = tmp_path / 'bad.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    with pytest.raises(ValueError, match='visibility differs'):
        import_bundle(repo, bundle, digest, apply=False, reviewed=False)


@pytest.mark.parametrize('leak', [SECRET, 'restricted.example.org', 'internal/runtime', 'sha256:' + 'c' * 64])
def test_leak_guard_covers_free_text_and_nested_artifacts(leak):
    with pytest.raises(ValueError, match='private image identifier'):
        assert_no_private_tokens({'kpis.json': json_bytes({'nested': [{'log': leak}]})},
                                 private_tokens(SECRET, ['sha256:' + 'c' * 64]))


@pytest.mark.parametrize('location', ['filename', 'envelope', 'payload'])
def test_archive_guard_rejects_before_creating_file(tmp_path, location):
    request, files = {}, {'safe.json': b'{}'}
    if location == 'filename':
        files = {SECRET + '.json': b'{}'}
    elif location == 'envelope':
        request['unexpected'] = SECRET
    else:
        files['safe.json'] = SECRET.encode()
    path = tmp_path / 'evidence.tar.gz'
    with pytest.raises(ValueError, match='private image identifier'):
        write_archive(path, request, 'failed', files, private_tokens=private_tokens(SECRET))
    assert not path.exists()


def test_registry_port_does_not_hide_hostname():
    with pytest.raises(ValueError, match='private image identifier'):
        assert_no_private_tokens({'log': 'restricted.example.org'},
                                 private_tokens('restricted.example.org:5000/team/runtime:rc7'))


@pytest.mark.parametrize('registry', ['quay.io', 'registry.example.org:5000'])
def test_shared_registry_archive_preserves_private_identifier_guards(tmp_path, registry):
    image = registry + '/private-team/runtime:rc7'
    harness = registry + '/public/harness@sha256:' + 'b' * 64
    tokens = private_tokens(image, ['sha256:' + 'c' * 64], public_images=[harness])
    request = {'harness_image': harness}
    target = tmp_path / 'ok.tar.gz'
    write_archive(target, request, 'succeeded', {'metrics.json': b'{"throughput": 123}'},
                  private_tokens=tokens)
    assert target.exists()
    for index, leak in enumerate((image, registry + '/private-team/runtime',
                                  'private-team/runtime', 'sha256:' + 'c' * 64, 'c' * 64)):
        for location in ('payload', 'path', 'envelope'):
            target = tmp_path / f'{index}-{location}.tar.gz'
            files = {leak if location == 'path' else 'metrics.json':
                     leak.encode() if location == 'payload' else b'{}'}
            envelope = dict(request, diagnostic=leak) if location == 'envelope' else request
            with pytest.raises(ValueError, match='private image identifier'):
                write_archive(target, envelope, 'succeeded', files, private_tokens=tokens)
            assert not target.exists()


def test_public_registry_context_does_not_exempt_private_host_or_other_port():
    for public in ('quay.io/public/harness:v1', 'restricted.example.org/public/harness:v1',
                   'not an image restricted.example.org:5000/public/harness:v1'):
        tokens = private_tokens('restricted.example.org:5000/team/runtime:rc7', public_images=[public])
        with pytest.raises(ValueError, match='private image identifier'):
            assert_no_private_tokens({'runtime': b'restricted.example.org'}, tokens)


@pytest.mark.parametrize('private', [False, True])
@pytest.mark.parametrize('same_name', [False, True])
def test_lws_rejects_extra_wrong_image_worker_but_ignores_sidecars(private, same_name):
    from fetch_forge_evidence import distributed_serving_values
    image = public_image(PRIVATE) if private else 'public.example.org/runtime:v1'
    def server(name):
        return {'name': name, 'image': image, 'command': ['vllm', 'serve'], 'args': ['example/model']}
    leader = server('vllm' if same_name else 'vllm-leader')
    worker = server('vllm' if same_name else 'vllm-worker')
    manifest = {'kind': 'LeaderWorkerSet', 'spec': {'leaderWorkerTemplate': {
        'leaderTemplate': {'spec': {'containers': [leader]}},
        'workerTemplate': {'spec': {'containers': [worker]}}}}}
    def pod(container):
        return {'kind': 'Pod', 'spec': {'containers': [copy.deepcopy(container),
                    {'name': 'sidecar', 'image': 'public.example.org/helper:v1'}]},
                'status': {'containerStatuses': [{'name': container['name'], 'ready': True,
                    'imageID': 'private' if private else 'sha256:' + 'c' * 64}]}}
    pods = {'kind': 'List', 'items': [pod(leader), pod(worker), pod(worker)]}
    assert distributed_serving_values(manifest, pods, 'example/model', private=private)[0] == 'main'
    pods['items'][2]['spec']['containers'][0]['image'] = 'public.example.org/wrong:v1'
    with pytest.raises(ValueError, match='runtime serving image disagrees'):
        distributed_serving_values(manifest, pods, 'example/model', private=private)


@pytest.mark.parametrize('tag', ['v1', 'private'])
def test_common_tags_do_not_match_public_markers(tag):
    assert_no_private_tokens({'runtime': json_bytes({'apiVersion': 'apps/v1', 'imageID': 'private'})},
                             private_tokens('restricted.example.org/internal/runtime:' + tag))


def test_private_status_cannot_retain_image_reference():
    from private_images import observed_digest
    with pytest.raises(ValueError, match='withheld'):
        observed_digest({'imageID': 'private', 'image': SECRET}, private=True)


def test_runtime_builder_excludes_unapproved_observations(evidence):
    runtime = json_load(evidence[3]['runtime.json'])
    runtime['diagnostics'] = {'message': SECRET}
    for key in ('launch', 'pods_before', 'pods_after'):
        runtime[key] = replace_serving_images(runtime[key], public_image(PRIVATE), SECRET)
    for key in ('pods_before', 'pods_after'):
        pod = runtime[key]['items'][0]
        pod['metadata'] = {'annotations': {'diagnostic': SECRET}}
        pod['spec']['containers'][0]['terminationMessagePath'] = SECRET
        pod['status']['message'] = SECRET
        pod['status']['containerStatuses'][0]['state'] = {'terminated': {'message': SECRET}}
    result, tokens = sanitize_runtime(runtime, PRIVATE, SECRET)
    assert 'diagnostics' not in result
    for key in ('pods_before', 'pods_after'):
        pod = result[key]['items'][0]
        assert 'metadata' not in pod
        assert 'terminationMessagePath' not in pod['spec']['containers'][0]
        assert set(pod['status']) == {'containerStatuses'}
        assert set(pod['status']['containerStatuses'][0]) == {'name', 'ready', 'imageID'}
    assert_no_private_tokens({'runtime.json': json_bytes(result)}, tokens)


def test_failed_execution_never_archives_inputs(evidence, tmp_path, monkeypatch):
    import run_contributor as runner
    _, _, request, files, _, _ = evidence
    inputs = tmp_path / 'execution-inputs'
    for name in request['inputs']:
        path = inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files['inputs/' + name])
    forge = tmp_path / 'forge'
    forge.mkdir()
    (forge / 'REVISION').write_text(request['forge_revision'])
    monkeypatch.setenv(PRIVATE['image_env'], SECRET)
    def failed_preflight(*args):
        raise ValueError(SECRET)
    monkeypatch.setattr(runner, 'preflight', failed_preflight)
    output = tmp_path / 'execution-output'
    assert runner.execute(request, inputs, output, 'synthetic', 'synthetic', forge, 60) == 1
    assert not (output / 'evidence.tar.gz').exists()
    assert not (output / 'evidence.tar.gz.sha256').exists()
    assert json_load((output / 'progress.json').read_bytes())['outcome'] == 'failed'
    assert SECRET in (output / 'private-diagnostics/execution-error.txt').read_text()


@pytest.mark.parametrize('path', ['team//runtime', '/runtime', 'team/runtime/'])
def test_private_repository_requires_nonempty_components(path):
    with pytest.raises(ValueError, match='missing or invalid'):
        resolve_private(PRIVATE, {PRIVATE['image_env']: f'registry.example.org/{path}:rc7'})


def test_launcher_forwards_only_variable_name(evidence, tmp_path):
    launcher = (tmp_path / 'package/run.sh').read_text()
    assert '-e RHOAI_36_RC_IMAGE' in launcher
    assert SECRET not in launcher
    subprocess.run(['sh', '-n', str(tmp_path / 'package/run.sh')], check=True)


def test_schema_enforces_private_public_exclusion(evidence):
    repo, root, _, _, _, _ = evidence
    recipe = yaml.safe_load((root / 'recipe.yaml').read_text())
    schema, registry = load_schema(repo, 'recipe'), load_schema_registry(repo)
    assert not validate_document(root / 'recipe.yaml', recipe, schema, registry)
    recipe['serving']['image'] = SECRET
    assert validate_document(root / 'recipe.yaml', recipe, schema, registry)
    for overrides in ({**PRIVATE, 'image': SECRET}, {'image_env': 'RC'},
                      {**PRIVATE, 'image_env': 'RC_IMAGE\n'},
                      {'image_visibility': 'public', 'image_env': 'RC', 'image': 'public.example.org/runtime:ga'}):
        assert validate_document(root / 'platforms/vllm.yaml', overrides,
                                 load_schema(repo, 'platform-overrides'), registry)


@pytest.mark.parametrize('mutation', ['image', 'replicas', 'revision', 'status_image'])
def test_private_deployment_runtime_requires_complete_matching_identity(mutation):
    from fetch_forge_evidence import distributed_serving_values
    server = {'name': 'vllm', 'image': public_image(PRIVATE),
              'command': ['vllm', 'serve'], 'args': ['example/model']}
    launch = {'kind': 'Deployment', 'spec': {'replicas': 2, 'template': {'spec': {'containers': [server]}}}}
    pod = {'kind': 'Pod', 'spec': {'containers': [copy.deepcopy(server)]},
           'status': {'containerStatuses': [{'name': 'vllm', 'ready': True, 'imageID': 'private'}]}}
    pods = {'kind': 'List', 'items': [copy.deepcopy(pod), copy.deepcopy(pod)]}
    assert distributed_serving_values(launch, pods, 'example/model', private=True) == ('main', None)
    if mutation == 'image':
        pods['items'][1]['spec']['containers'][0]['image'] = 'public.example.org/runtime:other'
    elif mutation == 'replicas':
        pods['items'].pop()
    elif mutation == 'revision':
        pods['items'][1]['spec']['containers'][0]['args'] += ['--revision', 'other']
    else:
        pods['items'][1]['status']['containerStatuses'][0]['image'] = SECRET
    with pytest.raises(ValueError):
        distributed_serving_values(launch, pods, 'example/model', private=True)


def test_badge_and_tracker_preserve_private_attribution_without_digest():
    from catalog import validation_badge
    from model_coverage import _validation_applies
    signature = {'model_revision': 'test-revision', 'workload_sha256': 'test-workload',
                 'final_runtime': [{'args': ['unchanged']}]}
    platform = {'stack': 'rhoai', 'version': '3.6'}
    entry = {'blocked': False, 'maturity': 'validated', 'engine': {'state': 'resolved', 'version': '0.28.0'},
             'compatibility_signature': signature}
    evidence = [{'run': {'run_id': 'private-run', 'evidence_source': 'contributor-forge', 'environment': {
        'image_visibility': 'private', 'platform': platform, 'vllm_version': '0.28.0',
        'catalog_compatibility': copy.deepcopy(signature)}}}]
    entry['evidence'] = evidence
    badge = validation_badge(entry, evidence)
    assert badge['state'] == 'same-engine' and badge['tested_image'] is None
    assert 'pre-release' in badge['label']
    assert _validation_applies(entry, platform)[1]
    evidence[0]['run']['environment']['catalog_compatibility']['final_runtime'] = []
    assert not _validation_applies(entry, platform)[1]


def test_private_binding_replaces_all_distributed_roles():
    placeholder = public_image(PRIVATE)
    document = {'spec': {'leaderWorkerTemplate': {
        key: {'spec': {'containers': [{'name': name, 'image': placeholder}]}}
        for key, name in [('leaderTemplate', 'vllm-leader'), ('workerTemplate', 'vllm-worker')]}}}
    replaced = replace_serving_images(document, placeholder, SECRET)
    assert repr(replaced).count(SECRET) == 2
    assert SECRET not in repr(document)
    document['spec']['leaderWorkerTemplate']['workerTemplate']['spec']['containers'][0]['image'] = 'other'
    with pytest.raises(ValueError, match='differs from declared'):
        replace_serving_images(document, placeholder, SECRET)


def test_private_recipe_renders_placeholder_even_with_secret_environment(evidence, monkeypatch):
    from render import render_recipe
    repo, root, _, _, _, _ = evidence
    shutil.copytree(REPO / 'templates', repo / 'templates')
    monkeypatch.setenv('RHOAI_36_RC_IMAGE', SECRET)
    rendered, errors = render_recipe(repo, root / 'recipe.yaml', dry_run=True)
    assert not errors
    assert public_image(PRIVATE) in rendered and SECRET not in rendered
