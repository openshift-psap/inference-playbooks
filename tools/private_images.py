"""Private serving-image bindings. Public operations never read the environment."""
from __future__ import annotations

import copy
import re

ENV_NAME = re.compile(r'^[A-Z_][A-Z0-9_]*$')
RESERVED_ENV = {'KUBECONFIG', 'ARTIFACT_DIR', 'PATH', 'PYTHONPATH', 'HOME',
                'FORGE_HOME', 'FORGE_ROOT', 'FORGE_FOREIGN_TESTING_REPO_PATH', 'CLUSTERLESS_MODE'}
IMAGE_REF = re.compile(r'^[a-z0-9][a-z0-9.-]*(?::[0-9]+)?/'
                       r'[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*'
                       r'(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?'
                       r'(?:@sha256:[a-f0-9]{64})?$')
SERVERS = {'vllm', 'vllm-leader', 'vllm-worker', 'main'}
QUALIFICATION = 'Results collected using a private pre-release image; image identity is withheld.'


def binding(serving, overrides=None):
    overrides = overrides or {}
    replaces = any(key in overrides for key in ('image', 'image_env', 'image_visibility', 'image_selection'))
    source = overrides if replaces else serving
    if source.get('image_selection') == 'controller':
        if any(key in source for key in ('image', 'image_env', 'image_visibility', 'engine', 'image_usage')):
            raise ValueError('controller image selection prohibits image bindings and engine declarations')
        return {'image_selection': 'controller'}
    visibility = source.get('image_visibility', 'public')
    if visibility == 'private':
        name = source.get('image_env', '')
        if (not isinstance(name, str) or not ENV_NAME.fullmatch(name)
                or name in RESERVED_ENV or 'image' in source):
            raise ValueError('private image requires image_env and prohibits literal image')
        return {'image_visibility': 'private', 'image_env': name}
    if visibility != 'public' or 'image_env' in source or not source.get('image'):
        raise ValueError('public image requires image and prohibits image_env')
    return {'image': source['image']}


def public_image(value):
    if value.get('image_selection') == 'controller':
        return None
    return ('private.invalid/runtime:' + value['image_env']
            if value.get('image_visibility') == 'private' else value['image'])


def merge_image_metadata(serving, overrides):
    selected = binding(serving, overrides)
    inherit = selected == binding(serving)
    result = {key: value for key, value in serving.items()
              if key not in {'image', 'image_env', 'image_visibility', 'image_selection', 'engine', 'image_usage'}}
    result.update(selected)
    for key in ('engine', 'image_usage'):
        if key in overrides:
            result[key] = overrides[key]
        elif inherit and key in serving:
            result[key] = serving[key]
    if selected.get('image_selection') == 'controller' and any(key in result for key in ('engine', 'image_usage')):
        raise ValueError('controller image selection prohibits engine and image_usage metadata')
    return result


def request_binding(request, files):
    from pathlib import PurePosixPath
    from recipe_evidence import load_unique_yaml
    recipe = load_unique_yaml(files['inputs/' + request['recipe_path']].decode())
    platform = next(p for p in recipe['platforms']
                    if all(p[k] == v for k, v in request['platform'].items()))
    path = str(PurePosixPath(request['recipe_path']).parent / platform['overrides'])
    overrides = load_unique_yaml(files['inputs/' + path].decode()) or {}
    return binding(recipe['serving'], overrides)


def resolve_private(value, environment):
    """Execution-only: errors contain neither the value nor fragments of it."""
    image = environment.get(value['image_env'], '')
    if (not isinstance(image, str) or not IMAGE_REF.fullmatch(image)
            or not any(char in image.split('/')[0] for char in '.:')):
        raise ValueError('private image environment variable is missing or invalid')
    if image.startswith('private.invalid/'):
        raise ValueError('private image placeholder cannot be executed')
    return image


def replace_serving_images(document, expected, replacement):
    """Replace only declared serving containers; reject image drift in every role."""
    result = copy.deepcopy(document)
    found = 0
    def visit(value):
        nonlocal found
        if isinstance(value, dict):
            for container in value.get('containers', []):
                if container.get('name') in SERVERS:
                    if container.get('image') != expected:
                        raise ValueError('serving image differs from declared binding')
                    container['image'] = replacement
                    found += 1
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(result)
    if not found:
        raise ValueError('no supported serving containers for private image binding')
    return result


def private_tokens(image, digests=(), *, public_images=()):
    """Backup checks for image references, registry/repository identity and digests.

    Bare tags are not identifiers in arbitrary text (e.g. apps/v1 or the private
    withholding marker). Diagnostic text is excluded by the export builders.
    """
    repository, _, digest = image.partition('@')
    last = repository.rsplit('/', 1)[-1]
    tag = last.split(':', 1)[1] if ':' in last else ''
    repository = repository.rsplit(':', 1)[0] if tag else repository
    registry = repository.split('/')[0]
    # Only validated public image pins supplied by the caller establish public
    # registry context; runtime diagnostics must never expand this exception.
    public_registries = {value.split('/', 1)[0] for value in public_images
                         if isinstance(value, str) and IMAGE_REF.fullmatch(value)}
    registry_tokens = () if registry in public_registries else (registry, registry.split(':')[0])
    tokens = {v for v in (image, repository, *registry_tokens,
                         repository.split('/', 1)[1], digest, *digests) if v}
    return tokens | {v.removeprefix('sha256:') for v in tokens if v.startswith('sha256:')}


def assert_no_private_tokens(files, tokens):
    for raw in (*files.keys(), *files.values()):
        text = raw.decode('utf-8') if isinstance(raw, bytes) else str(raw)
        if any(token in text for token in tokens):
            raise ValueError('private image identifier remains in public export')


def observed_digest(status, private=False):
    value = status.get('imageID', '')
    if private:
        if value != 'private' or 'image' in status:
            raise ValueError('private runtime image identity must be withheld')
        return None
    match = re.fullmatch(r'(?:\S+@)?(sha256:[a-f0-9]{64})', value)
    if not match:
        raise ValueError('runtime image digest missing')
    return match[1]


def sanitize_runtime(runtime, selected, actual_image, *, public_images=()):
    """Call only after checking actual runtime identity, before public serialization."""
    # These records are constructed by the runner from the committed submission,
    # admission decisions and harness invocation. Never admit arbitrary new runtime
    # fields merely because a producer added them.
    result = {key: copy.deepcopy(runtime[key]) for key in (
        'launch', 'environment', 'uid_admission', 'input_transport',
        'harness_invocation', 'command', 'native_exports') if key in runtime}
    placeholder = public_image(selected)
    digests = set()
    result['launch'] = replace_serving_images(result['launch'], actual_image, placeholder)
    for key in ('pods_before', 'pods_after'):
        result[key] = public_pods(runtime[key])
        result[key] = replace_serving_images(result[key], actual_image, placeholder)
        for pod in result[key]['items']:
            for status in pod['status']['containerStatuses']:
                if status['name'] in SERVERS:
                    digests.add(observed_digest(status))
                    status['imageID'] = 'private'
                    status.pop('image', None)
    result['image_visibility'] = 'private'
    return result, private_tokens(actual_image, digests, public_images=public_images)


def public_pods(pods):
    """Construct runtime evidence; resource metadata and diagnostic text stay private."""
    items = []
    for pod in pods['items']:
        spec = pod['spec']
        containers = [{key: copy.deepcopy(container[key]) for key in (
            'name', 'image', 'command', 'args', 'env', 'resources',
            'volumeMounts', 'securityContext') if key in container}
            for container in spec['containers'] if container.get('name') in SERVERS]
        names = {container['name'] for container in containers}
        items.append({'kind': 'Pod', 'spec': {
            'containers': containers,
            **{key: copy.deepcopy(spec[key]) for key in (
                'volumes', 'securityContext', 'serviceAccountName') if key in spec}},
            'status': {'containerStatuses': [
                {key: copy.deepcopy(status[key]) for key in ('name', 'ready', 'imageID') if key in status}
                for status in pod.get('status', {}).get('containerStatuses', [])
                if status.get('name') in names]}})
    return {'kind': 'List', 'items': items}
