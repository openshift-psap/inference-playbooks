#!/usr/bin/env python3
"""Normalize a staged local-aiperf run; inspect by default, then --apply --reviewed."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import jsonschema
import yaml

from fetch_forge_evidence import append_reference
from import_contributor import atomic_write
from local_aiperf import checksum, local_path, replay_inputs
from validate import load_yaml


def import_run(repo, path, *, apply=False, reviewed=False):
    repo, path = repo.resolve(), path.absolute()
    relative = path.relative_to(repo)
    if (len(relative.parts) != 7 or relative.parts[0] != 'models'
            or relative.parts[2] != 'recipes' or relative.parts[4] != 'results'
            or relative.parts[-1] != 'run.yaml'):
        raise ValueError('stage run.yaml under models/<model>/recipes/<recipe>/results/<run>/')
    local_path(repo, str(relative))
    original = path.read_text()
    run = copy.deepcopy(load_yaml(path))
    if run.get('evidence_source') != 'local-aiperf' or run.get('harness') != 'aiperf':
        raise ValueError('expected local-aiperf evidence with aiperf harness')
    if run.get('environment', {}).get('image_visibility') == 'private':
        raise ValueError('private-image exports require the supported sanitized Forge/contributor workflow')
    recipe_path = path.parent.parent.parent / 'recipe.yaml'
    recipe = load_yaml(recipe_path)
    if (run['recipe_id'] != recipe['recipe_id']
            or run['deployment_scope'] != recipe['deployment']['scope']
            or run['hardware_profile'] != recipe['hardware_profile']):
        raise ValueError('run recipe, deployment scope, or hardware profile mismatch')
    # Workload configuration comes from exports, never a handwritten duplicate.
    if set(run['workload']) - {'profile', 'input_config', 'aiperf_version', 'concurrencies'}:
        raise ValueError('move legacy workload annotations to environment before importing')
    for artifact in run['artifacts']:
        if artifact.get('path'):
            data = local_path(path.parent, artifact['path']).read_bytes()
            artifact.setdefault('checksum', checksum(data))
            artifact.setdefault('size_bytes', len(data))
    result, workload = replay_inputs(repo, path, run)
    for key in ('input_config', 'aiperf_version', 'concurrencies'):
        if key in run['workload'] and run['workload'][key] != workload[key]:
            raise ValueError(f'workload {key} conflicts with raw exports')
    run['workload'] = workload
    for name, document in (('benchmark-run', run), ('benchmark-result', result)):
        jsonschema.Draft202012Validator(load_yaml(repo / 'schema' / f'{name}.schema.json')).validate(document)
    profile = load_yaml(local_path(repo, run['hardware_profile']))
    if run['hardware_profile_revision'] > profile['profile_revision']:
        raise ValueError('hardware profile revision is newer than repository profile')
    result_path = local_path(path.parent, run['result'])
    output = json.dumps(result, indent=2, allow_nan=False) + '\n'
    if result_path.exists() and result_path.read_text() != output:
        raise ValueError('existing result differs; preserve it outside the run before migration')
    recipe_original = recipe_path.read_text()
    updated = append_reference(recipe_original, str(path.relative_to(recipe_path.parent)))
    report = {'run_id': run['run_id'], 'completeness': result['completeness'],
              'result': result, 'workload': workload, 'applied': False, 'maturity_changed': False}
    if not apply:
        return report
    if not reviewed:
        raise ValueError('apply requires --reviewed after privacy/provenance review')
    if not result_path.exists():
        atomic_write(result_path, output.encode())
    run_output = yaml.safe_dump(run, sort_keys=False)
    if run_output != original:
        atomic_write(path, run_output.encode(), original=original)
    if updated != recipe_original:
        atomic_write(recipe_path, updated.encode(), original=recipe_original)
    report['applied'] = True
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--repo', type=Path, default=Path.cwd())
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--reviewed', action='store_true')
    args = parser.parse_args()
    try:
        print(json.dumps(import_run(args.repo, args.run, apply=args.apply, reviewed=args.reviewed), indent=2))
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError, jsonschema.ValidationError) as error:
        parser.exit(1, f'Local AIPerf import rejected: {error}\n')


if __name__ == '__main__':
    main()
