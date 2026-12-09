"""Stable serving-input identity, independent of Git history and presentation."""
import copy
import hashlib
import json
from pathlib import Path

from recipe_evidence import load_unique_yaml
from forge_model_identity import tested_model_identity


def deployment_recipe(recipe, platform=None):
    result = copy.deepcopy(recipe)
    for key in ('benchmark_runs', 'authorship', 'maturity', 'notes', 'custom_labels', 'optimization_intent', 'image'):
        result.pop(key, None)
    result.get('deployment', {}).pop('status', None)
    result.get('deployment', {}).get('storage', {}).pop('why', None)
    if platform is not None:
        result['platforms'] = [
            item for item in result['platforms']
            if (item['stack'], item['version']) == (platform['stack'], platform['version'])
        ]
    return result


def configuration_digest(repo, path, platform):
    repo, path = Path(repo).resolve(), Path(path)
    recipe = load_unique_yaml(path.read_text())
    selected = deployment_recipe(recipe, platform)
    if len(selected['platforms']) != 1:
        raise ValueError('tested platform is not uniquely present in recipe')
    target = selected['platforms'][0]
    inputs = [
        repo / recipe['hardware_profile'],
        path.parent / target['overrides'],
        path.parent / 'manifests' / f'{platform["stack"]}-{platform["version"]}',
    ]
    inputs += [path.parent / target[key] for key in ('pinned_manifest', 'config') if target.get(key)]
    inputs += [path.parent / item['path'] for item in recipe.get('deployment', {}).get('manifests', [])]
    if (path.parent / 'config').exists():
        inputs.append(path.parent / 'config')
    files = {}
    for root in inputs:
        if root.is_symlink() or not root.resolve().is_relative_to(repo):
            raise ValueError('serving inputs must be regular repository files')
        if not root.exists():
            raise ValueError(f'missing serving input: {root}')
        for candidate in sorted(root.rglob('*')) if root.is_dir() else [root]:
            if candidate.is_symlink() or not candidate.resolve().is_relative_to(repo):
                raise ValueError('serving inputs must be regular repository files')
            if candidate.is_file():
                files[candidate.relative_to(repo).as_posix()] = hashlib.sha256(candidate.read_bytes()).hexdigest()
    model_path = path.parents[2] / 'model.yaml'
    if model_path.is_symlink() or not model_path.resolve().is_relative_to(repo):
        raise ValueError('serving inputs must be regular repository files')
    model = load_unique_yaml(model_path.read_text())
    identity = tested_model_identity(recipe, model)
    payload = json.dumps({'recipe': selected, 'model_identity': identity, 'files': files},
                         sort_keys=True, separators=(',', ':'))
    return 'sha256:' + hashlib.sha256(payload.encode()).hexdigest()
