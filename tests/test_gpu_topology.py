import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from gpu_allocation import validate_gpu_allocation
from gpu_topology import (UnknownAllocation, declared_allocation, deployment_total,
                          gpu_resource_for_profile, runtime_allocation, validate_declaration)
from import_contributor import validate_allocation_export


def pod(gpus=2):
    return {'containers': [{'name': 'main', 'resources': {
        'requests': {'nvidia.com/gpu': str(gpus)},
        'limits': {'nvidia.com/gpu': str(gpus)}}}]}


def deployment(replicas=3):
    return {'apiVersion': 'apps/v1', 'kind': 'Deployment',
            'spec': {'replicas': replicas, 'template': {'spec': pod()}}}


@pytest.mark.parametrize(('vendor', 'resource'), [
    ('nvidia', 'nvidia.com/gpu'),
    ('amd', 'amd.com/gpu'),
])
def test_gpu_resource_matches_profile_vendor(vendor, resource):
    assert gpu_resource_for_profile({'accelerators': {'vendor': vendor}}) == resource


def test_gpu_resource_defaults_to_nvidia_when_vendor_is_omitted():
    assert gpu_resource_for_profile({}) == 'nvidia.com/gpu'


def test_final_topology_uses_resources_and_replicas():
    doc = deployment()
    doc['spec']['template']['spec']['containers'][0]['args'] = ['--tensor-parallel-size', '99']
    assert deployment_total([doc]) == 6
    lws = {'apiVersion': 'leaderworkerset.x-k8s.io/v1', 'kind': 'LeaderWorkerSet',
           'spec': {'replicas': 2, 'leaderWorkerTemplate': {'size': 3,
                    'leaderTemplate': {'spec': pod(1)}, 'workerTemplate': {'spec': pod(4)}}}}
    assert deployment_total([lws]) == 18


def test_platform_declaration_replaces_count_and_absence_stays_unknown():
    recipe = {'deployment': {'scope': 'single-node', 'gpu_allocation': {'total_gpus': 2}}}
    override = {'gpu_allocation': {'total_gpus': 6}}
    validate_declaration(recipe, override, [deployment()])
    assert declared_allocation({}, {}) is None
    validate_declaration({}, {}, [{'kind': 'Unknown'}])
    with pytest.raises(ValueError, match='differs'):
        validate_declaration(recipe, {}, [deployment()])


@pytest.mark.parametrize('mutate', [
    lambda d: d['spec'].update(replicas=True),
    lambda d: d['spec'].update(replicas=0),
    lambda d: d['spec']['template']['spec'].update(resourceClaims=[{}]),
    lambda d: d['spec']['template']['spec'].update(initContainers=[{}]),
    lambda d: d['spec']['template']['spec']['containers'][0]['resources']['limits'].update({'nvidia.com/gpu': '0.5'}),
    lambda d: d.update(kind='StatefulSet'),
])
def test_unsupported_topology_is_explicit(mutate):
    doc = deployment()
    mutate(doc)
    with pytest.raises(UnknownAllocation):
        deployment_total([doc])


def test_llmi_controller_expansion_not_guessed_from_parallelism():
    doc = {'apiVersion': 'serving.kserve.io/v1alpha2', 'kind': 'LLMInferenceService',
           'spec': {'replicas': 2, 'template': pod(8), 'parallelism': {'tensor': 8}}}
    assert deployment_total([doc]) == 16
    doc['spec']['parallelism']['pipeline'] = 2
    with pytest.raises(UnknownAllocation, match='controller-expanded'):
        deployment_total([doc])


def test_run_source_requires_exact_checksummed_integer(tmp_path):
    raw = b'{"deployment":{"total_gpus":6}}'
    (tmp_path / 'allocation.json').write_bytes(raw)
    run = {'gpu_allocation': {'total_gpus': 6, 'scope': 'deployment',
           'source': {'artifact': 'allocation.json', 'pointer': '/deployment/total_gpus'}},
           'artifacts': [{'path': 'allocation.json', 'checksum': 'sha256:' + hashlib.sha256(raw).hexdigest()}]}
    validate_gpu_allocation(tmp_path, run)
    run['gpu_allocation']['total_gpus'] = True
    with pytest.raises(ValueError):
        validate_gpu_allocation(tmp_path, run)
    run['gpu_allocation']['total_gpus'] = 6
    (tmp_path / 'allocation.json').write_bytes(b'{"deployment":{"total_gpus":8}}')
    with pytest.raises(ValueError, match='checksum'):
        validate_gpu_allocation(tmp_path, run)


def test_contributor_capture_and_replay_rejects_changed_observations():
    runtime = {'launch': deployment(), **{phase: {'items': [
        {'spec': pod()} for _ in range(3)]} for phase in ('pods_before', 'pods_after')}}
    allocation = runtime_allocation(runtime)
    assert allocation['deployment']['total_gpus'] == 6
    files = {'runtime.json': json.dumps(runtime).encode(),
             'allocation.json': json.dumps(allocation).encode()}
    assert validate_allocation_export(files) == 6
    changed = copy.deepcopy(allocation)
    changed['deployment']['total_gpus'] = 8
    files['allocation.json'] = json.dumps(changed).encode()
    with pytest.raises(ValueError, match='differs'):
        validate_allocation_export(files)
    runtime['pods_after']['items'].pop()
    with pytest.raises(ValueError, match='runtime GPU'):
        runtime_allocation(runtime)
    assert validate_allocation_export({}) is None  # Legacy evidence remains unknown.


@pytest.mark.parametrize('value', [None, {}, {'total_gpus': 0}, {'total_gpus': True},
                                   {'total_gpus': 1.5}, {'total_gpus': 2, 'scope': 'host'}])
def test_recipe_schema_rejects_invalid_declarations(value):
    schema = json.loads((ROOT / 'schema/recipe.schema.json').read_text())
    assert list(Draft202012Validator(
        schema['properties']['deployment']['properties']['gpu_allocation']).iter_errors(value))


def test_pinned_manifest_declaration_checked_after_platform_override(tmp_path):
    from contributor_fixtures import build_source_repo
    from render import render_recipe
    repo, root, _ = build_source_repo(tmp_path)
    recipe = yaml.safe_load((root / 'recipe.yaml').read_text())
    recipe['deployment']['gpu_allocation'] = {'total_gpus': 99}
    recipe['platforms'][0].update(
        pinned_manifest='manifests/vllm-v0.24.0/deployment.yaml', pinned_reason='Synthetic test')
    (root / 'recipe.yaml').write_text(yaml.safe_dump(recipe))
    _, errors = render_recipe(repo, root / 'recipe.yaml', dry_run=True)
    assert any('differs from final manifest total 1' in error for error in errors)
    (root / 'platforms/vllm.yaml').write_text('gpu_allocation:\n  total_gpus: 1\n')
    _, errors = render_recipe(repo, root / 'recipe.yaml', dry_run=True)
    assert not errors
