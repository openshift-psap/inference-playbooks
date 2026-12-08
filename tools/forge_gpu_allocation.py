"""Intake of Forge's optional, producer-recorded allocation.json artifact."""
import hashlib
import json
import re

from gpu_allocation import _reject_constant, _unique_object

TEST_DIR = '01__test/001__inference_playbooks_test_dir'


def _keys(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected.split()):
        raise ValueError('unsupported Forge GPU allocation export fields')


def read_allocation(artifact, bundle, recipe, platform, revision):
    """Preserve producer bytes, bind attribution; never fill legacy missing totals."""
    declaration = bundle.get('gpu_allocation')
    if declaration is None:
        return None
    raw = artifact(TEST_DIR + '/allocation.json')
    record = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    _keys(record, 'deployment provenance')
    deployment = record.get('deployment', {})
    provenance = record.get('provenance', {})
    _keys(deployment, 'total_gpus scope kind name declared_total_gpus declared_by reconciled pods roles')
    _keys(provenance, 'recipe_id recipe_path recipe_revision platform evidence method')
    total = deployment.get('total_gpus')
    if (type(total) is not int or total <= 0
            or total != declaration.get('total_gpus')
            or deployment.get('declared_total_gpus') != total
            or deployment.get('declared_by') != declaration.get('declared_by')
            or deployment.get('scope') != 'deployment'
            or deployment.get('reconciled') is not True):
        raise ValueError('Forge GPU allocation declaration/reconciliation mismatch')
    if (provenance.get('recipe_revision') != revision
            or provenance.get('recipe_path') != bundle['recipe_path']
            or provenance.get('recipe_id') != recipe['recipe_id']
            or provenance.get('platform') != {key: platform[key] for key in ('stack', 'version')}):
        raise ValueError('Forge GPU allocation tested attribution mismatch')
    evidence = provenance.get('evidence', {})
    _keys(evidence, 'source_bundle submitted_bundle runtime_pods')
    for name in ('source', 'submitted'):
        if evidence.get(name + '_bundle') != {
                'path': f'src/{name}-bundle.yaml', 'sha256': bundle[name + '_bundle_sha256']}:
            raise ValueError('Forge GPU allocation bundle provenance mismatch')
    _keys(evidence['runtime_pods'], 'path sha256')
    pods_source = evidence['runtime_pods']
    if (not isinstance(pods_source['path'], str) or not re.fullmatch(
            r'(?:[0-9]+__capture_(?:lws|llmisvc)_state/)?artifacts/(?:deployment|leaderworkerset|llminferenceservice)\.pods\.yaml',
            pods_source['path'])
            or not isinstance(pods_source['sha256'], str)
            or not re.fullmatch(r'[a-f0-9]{64}', pods_source['sha256'])):
        raise ValueError('unsupported Forge GPU allocation pod provenance')
    if hashlib.sha256(artifact(TEST_DIR + '/' + pods_source['path']).encode()).hexdigest() != pods_source['sha256']:
        raise ValueError('Forge GPU allocation pod provenance checksum mismatch')
    roles = deployment['roles']
    if not isinstance(roles, list) or not roles:
        raise ValueError('Forge GPU allocation roles required')
    seen = set()
    for role in roles:
        _keys(role, 'role component replicas gpus_per_replica total_gpus')
        identity = (role['role'], role['component'])
        if (role['role'] not in ('prefill', 'decode')
                or role['component'] not in ('serving', 'leader', 'worker')
                or identity in seen
                or any(type(role[key]) is not int or role[key] < 0
                       for key in ('replicas', 'gpus_per_replica', 'total_gpus'))
                or role['replicas'] < 1
                or role['replicas'] * role['gpus_per_replica'] != role['total_gpus']):
            raise ValueError('invalid Forge GPU allocation role')
        seen.add(identity)
    if (sum(role['total_gpus'] for role in roles) != total
            or type(deployment['pods']) is not int
            or sum(role['replicas'] for role in roles) != deployment['pods']):
        raise ValueError('Forge GPU allocation role totals disagree')
    from fetch_forge_evidence import safe_artifact
    safe_artifact(record)
    return {'raw': raw, 'total_gpus': total,
            'checksum': 'sha256:' + hashlib.sha256(raw.encode()).hexdigest()}
