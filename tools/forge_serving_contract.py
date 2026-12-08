"""Bind captured launch configuration to the selected manifest at the tested SHA."""
import copy
import hashlib
import re
import subprocess
from pathlib import PurePosixPath

from recipe_evidence import load_unique_yaml_all


def hf_model_reference(uri):
    """Separate the repository and optional declared revision of a KServe HF URI."""
    match = re.fullmatch(
        r'hf://([A-Za-z0-9_-]+/[A-Za-z0-9_.-]+)(?::([A-Za-z0-9_./-]+))?', uri)
    if not match or any(part in {'', '.', '..'} for part in
                        (match[1] + '/' + (match[2] or 'main')).split('/')):
        raise ValueError('unsupported LLMInferenceService HF model URI')
    return match[1], match[2]


def cached_model_uri(manifest, captured):
    """Bind an exact HF source to the controller's recorded LocalModelCache PVC."""
    uri = manifest['spec']['model']['uri']
    metadata = manifest.get('metadata', {})
    actual = captured.get('metadata', {})
    if (captured.get('kind') != 'LLMInferenceService' or
            captured.get('apiVersion') != manifest.get('apiVersion') or
            not metadata.get('name') or actual.get('name') != metadata['name'] or
            actual.get('namespace') != metadata.get('namespace') or
            captured.get('spec', {}).get('model', {}).get('uri') != uri):
        raise ValueError('captured LocalModelCache service disagrees with tested launch')
    prefix = 'internal.serving.kserve.io/'
    annotations = actual.get('annotations', {})
    claim = annotations.get(prefix + 'localmodel-pvc-name', '')
    if (not actual.get('labels', {}).get(prefix + 'localmodel') or
            annotations.get(prefix + 'localmodel-sourceuri') != uri or
            not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', claim)):
        raise ValueError('captured LocalModelCache source or PVC is missing or mismatched')
    # KServe GetStorageKey / BuildCachedPVCURI: exact URI SHA-256, first 16 hex.
    key = hashlib.sha256(uri.encode()).hexdigest()[:16]
    return f'pvc://{claim}/models/{key}'


def model_mount_matches(pod, container, uri, model):
    """Bind a controller-generated local path to its declared PVC, not an HF ID."""
    if uri.startswith('hf://'):
        return model == hf_model_reference(uri)[0]
    if not uri.startswith('pvc://') or not isinstance(model, str):
        return False
    claim, _, directory = uri.removeprefix('pvc://').partition('/')
    if (not claim or PurePosixPath(directory).is_absolute() or '..' in PurePosixPath(directory).parts
            or not PurePosixPath(model).is_absolute()):
        return False
    source_volumes = pod['spec'].get('volumes', [])
    volumes = {volume['name']: volume for volume in source_volumes}
    if len(volumes) != len(source_volumes):
        return False
    for mount in container.get('volumeMounts', []):
        volume = volumes.get(mount.get('name'), {})
        if volume.get('persistentVolumeClaim', {}).get('claimName') != claim or 'subPathExpr' in mount:
            continue
        if mount.get('subPath', '').rstrip('/') == directory.rstrip('/'):
            expected = mount.get('mountPath')
        elif not mount.get('subPath'):
            expected = str(PurePosixPath(mount.get('mountPath', '')) / directory)
        else:
            continue
        if model == expected:
            return True
    return False


def _labels(actual, expected, additions):
    """Remove only Forge's known additive run labels, never authored labels."""
    metadata = actual.get('metadata', {})
    baseline = expected.get('metadata', {})
    labels = metadata.get('labels', {})
    for key, value in additions.items():
        if key not in baseline.get('labels', {}) and key in labels:
            if labels[key] != value:
                raise ValueError('captured launch has an invalid Forge label')
            del labels[key]
    if not labels and 'labels' not in baseline:
        metadata.pop('labels', None)
    if not metadata and 'metadata' not in expected:
        actual.pop('metadata', None)


def _pod(actual, expected, allow_uid_removal=True):
    # Forge's _strip_hardcoded_uid removes only the pod-level UID and appends
    # HOME=/tmp, USER=nobody when absent. No other security/env drift is ignored.
    if (allow_uid_removal and 'runAsUser' not in actual.get('securityContext', {}) and
            'runAsUser' in expected.get('securityContext', {})):
        del expected['securityContext']['runAsUser']
    baseline = {container['name']: container for container in expected.get('containers', [])}
    for container in actual.get('containers', []):
        original = baseline.get(container.get('name'), {})
        declared = {entry['name'] for entry in original.get('env', [])}
        container['env'] = [entry for entry in container.get('env', [])
                            if not (entry.get('name') not in declared and entry in (
                                {'name': 'HOME', 'value': '/tmp'}, {'name': 'USER', 'value': 'nobody'}))]
        if not container['env'] and 'env' not in original:
            container.pop('env')


def validate_launch(repo, manifest_path, revision, captured, *, require_current=True, uid_admission=None):
    """Compare data only; never run historical renderers or arbitrary PR code."""
    source = subprocess.run(['git', '-C', str(repo), 'show', f'{revision}:{manifest_path}'],
                            check=True, capture_output=True, text=True).stdout
    documents = [doc for doc in load_unique_yaml_all(source)
                 if isinstance(doc, dict) and doc.get('kind') in
                 {'Deployment', 'LeaderWorkerSet', 'LLMInferenceService'}]
    if len(documents) != 1 or documents[0].get('kind') != captured.get('kind'):
        raise ValueError('tested manifest serving kind is missing or ambiguous')
    expected = documents[0]
    if require_current:
        drift = subprocess.run(['git', '-C', str(repo), 'diff', '--name-only', revision, '--', manifest_path],
                                check=True, capture_output=True, text=True).stdout
        if drift:
            raise ValueError('selected manifest differs from tested revision')
    if expected.get('apiVersion') != captured.get('apiVersion'):
        raise ValueError('captured launch API version differs from tested manifest')
    actual_spec, expected_spec = copy.deepcopy(captured['spec']), copy.deepcopy(expected['spec'])
    run = captured.get('metadata', {}).get('name')
    additions = {'forge.openshift.io/run': run}
    decisions = {}
    if uid_admission is not None:
        from contributor_security import allow_uid_removal, pod_templates
        decisions = {d['role']: d for d in uid_admission}
        if len(decisions) != len(uid_admission) or set(decisions) != set(pod_templates(expected)):
            raise ValueError('missing or duplicate UID admission decisions')
    def uid_policy(role, actual, baseline):
        return True if uid_admission is None else allow_uid_removal(decisions[role], actual, baseline)
    if captured['kind'] == 'Deployment':
        actual_template, expected_template = actual_spec['template'], expected_spec['template']
        _labels(actual_template, expected_template, additions)
        _pod(actual_template['spec'], expected_template['spec'],
             uid_policy('template', actual_template['spec'], expected_template['spec']))
        selector = actual_spec.get('selector', {}).get('matchLabels', {})
        if 'forge.openshift.io/run' not in expected_spec.get('selector', {}).get('matchLabels', {}):
            if 'forge.openshift.io/run' in selector:
                if selector.pop('forge.openshift.io/run') != run:
                    raise ValueError('captured launch has an invalid Forge selector')
    elif captured['kind'] == 'LeaderWorkerSet':
        for role in ('leaderTemplate', 'workerTemplate'):
            actual = actual_spec['leaderWorkerTemplate'][role]
            baseline = expected_spec['leaderWorkerTemplate'][role]
            labels = {**additions, **({'forge.openshift.io/endpoint': 'leader'}
                                     if role == 'leaderTemplate' else {})}
            _labels(actual, baseline, labels)
            _pod(actual['spec'], baseline['spec'], uid_policy(role, actual['spec'], baseline['spec']))
    if actual_spec != expected_spec:
        raise ValueError('captured launch configuration differs from tested manifest')
    return expected
