import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from forge_gpu_allocation import TEST_DIR, read_allocation


def fixture():
    bundle = {'gpu_allocation': {'total_gpus': 4, 'declared_by': 'recipe'},
              'recipe_path': 'models/test/recipes/test/recipe.yaml',
              'source_bundle_sha256': 'b' * 64, 'submitted_bundle_sha256': 'c' * 64}
    platform = {'stack': 'vllm', 'version': 'v0.24.0'}
    pods = 'kind: List\nitems: []\n'  # Checksum fixture, not execution attestation.
    record = {
        'deployment': {'total_gpus': 4, 'scope': 'deployment', 'kind': 'Deployment',
                       'name': 'test', 'declared_total_gpus': 4, 'declared_by': 'recipe',
                       'reconciled': True, 'pods': 2, 'roles': [{
                           'role': 'decode', 'component': 'serving', 'replicas': 2,
                           'gpus_per_replica': 2, 'total_gpus': 4}]},
        'provenance': {
            'recipe_id': 'test', 'recipe_path': bundle['recipe_path'],
            'recipe_revision': 'a' * 40, 'platform': platform,
            'evidence': {
                'source_bundle': {'path': 'src/source-bundle.yaml', 'sha256': 'b' * 64},
                'submitted_bundle': {'path': 'src/submitted-bundle.yaml', 'sha256': 'c' * 64},
                'runtime_pods': {'path': 'artifacts/deployment.pods.yaml',
                                 'sha256': hashlib.sha256(pods.encode()).hexdigest()}},
            'method': 'Synthetic test; no benchmark claim.'}}
    return bundle, platform, pods, record


def read(bundle, platform, pods, record):
    files = {TEST_DIR + '/allocation.json': json.dumps(record) + '\n',
             TEST_DIR + '/artifacts/deployment.pods.yaml': pods}
    return read_allocation(files.__getitem__, bundle, {'recipe_id': 'test'}, platform, 'a' * 40)


def test_preserve_exact_producer_bytes_and_pointer_scalar():
    bundle, platform, pods, record = fixture()
    result = read(bundle, platform, pods, record)
    assert result['total_gpus'] == 4
    assert result['raw'] == json.dumps(record) + '\n'
    assert result['checksum'] == 'sha256:' + hashlib.sha256(result['raw'].encode()).hexdigest()
    assert read_allocation(lambda _: pytest.fail('legacy source should not be fetched'),
                           {}, {}, {}, '') is None


@pytest.mark.parametrize('mutate', [
    lambda r: r['deployment'].update(total_gpus=True),
    lambda r: r['deployment'].update(total_gpus=8),
    lambda r: r['deployment'].update(reconciled=False),
    lambda r: r['deployment'].update(pods=3),
    lambda r: r['deployment']['roles'][0].update(replicas=4),
    lambda r: r['provenance'].update(recipe_revision='d' * 40),
    lambda r: r['provenance'].update(platform={'stack': 'rhoai', 'version': '3.5'}),
    lambda r: r['provenance']['evidence']['runtime_pods'].update(path='../../outside'),
    lambda r: r['provenance']['evidence']['runtime_pods'].update(sha256='d' * 64),
    lambda r: r['provenance']['evidence']['source_bundle'].update(sha256='d' * 64),
    lambda r: r.update(arbitrary_diagnostics={'image': 'private.invalid/test'}),
])
def test_reject_mismatched_or_unapproved_exports(mutate):
    bundle, platform, pods, record = fixture()
    record = copy.deepcopy(record)
    mutate(record)
    with pytest.raises(ValueError):
        read(bundle, platform, pods, record)
