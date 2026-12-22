"""Small rendered repositories for catalog mutations and evidence replay."""
import hashlib
import json
import shutil
from pathlib import Path

import pytest
import yaml

from render import render_recipe

REPO = Path(__file__).resolve().parents[1]
BUILD = {'source_sha': 'a' * 40, 'dirty': False}
RECIPE = Path('models/synthetic/recipes/synthetic/recipe.yaml')


@pytest.fixture
def repo(tmp_path):
    return make_catalog_repo(tmp_path)


def make_catalog_repo(root, model_id='synthetic', recipe_id='synthetic'):
    for name in ('schema', 'templates', 'engine-versions'):
        shutil.copytree(REPO / name, root / name, dirs_exist_ok=True)

    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data))

    model = root / 'models' / model_id / 'model.yaml'
    directory = model.parent / 'recipes' / recipe_id
    path = directory / 'recipe.yaml'
    # Preserve identity and launch inputs when completing a Forge intake stub.
    existing = yaml.safe_load(path.read_text()) if path.exists() else {}
    metadata = yaml.safe_load(model.read_text()) if model.exists() else {}
    write(model, {
        'schema_version': 2, 'model_id': model_id, 'name': 'Synthetic Model',
        'family': 'Synthetic', 'quantizations': [{'name': 'FP8'}],
        'source': 'huggingface', 'huggingface_id': 'example/synthetic',
        'model_type': 'synthetic', 'architectures': ['SyntheticForCausalLM'], **metadata,
    })
    profile = existing.get('hardware_profile', 'hardware-profiles/h200.yaml')
    write(root / profile, {
        'schema_version': 1, 'kind': 'hardware-profile', 'profile_id': Path(profile).stem,
        'profile_revision': 1, 'accelerator_key': 'nvidia-h200-x8',
        'correction_log': [{'revision': 1, 'summary': 'Synthetic profile'}],
        'accelerators': {'vendor': 'nvidia', 'model': 'h200', 'count_per_node': 8},
    })
    write(directory / 'platforms/vllm.yaml', {})
    write(directory / 'guides/notes.yaml', {'schema_version': 1})
    write(path, {
        'schema_version': 4, 'recipe_id': recipe_id, 'model_id': model_id,
        'platforms': [{'stack': 'vllm', 'version': '0.24.0', 'overrides': 'platforms/vllm.yaml'}],
        'hardware_profile': profile, 'workload_profile': 'guidellm-8k1k',
        'deployment_mode': 'tp1', 'optimization_intent': 'latency', 'maturity': 'day-zero',
        'deployment': {'scope': 'single-node'}, 'notes': 'guides/notes.yaml', **existing,
        'serving': {'image': 'docker.io/vllm/vllm-openai:v0.24.0', 'model': 'example/synthetic',
                    'parallelism': {'mode': 'tp', 'tp': 1}, 'args': [], 'port': 8000,
                    **existing.get('serving', {})},
    })
    _, errors = render_recipe(root, path)
    assert not errors, errors
    return root


def attach_synthetic_run(repo):
    path = repo / RECIPE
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
