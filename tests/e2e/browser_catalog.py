"""Small browser scenarios. Familiar URL slugs are intentional; no model files are read."""
import json

from comparison import metric_definitions


def source(path):
    return {'path': path, 'url': 'https://example.test/' + path}


def make_entry(model, recipe, stack, version, *, gpu='H200', tp=1, pp=1,
               workload='guidellm-8k1k', engine=None, controller=False):
    identity = [model, recipe, stack, version]
    root = f'models/{model}/recipes/{recipe}'
    parallelism = {'mode': 'tp+pp' if pp > 1 else 'tp', 'tp': tp, 'pp': pp}
    hardware = f'nvidia-{gpu.lower()}-x8'
    # Enough real lines for independent scrolling and copy/download checks.
    args = [{'flag': f'--option-{i}', 'value': str(i), 'why': f'Synthetic option {i}.'}
            for i in range(20 if pp > 1 else 2)]
    body = 'kind: Deployment\nmetadata:\n  name: synthetic\n  annotations:\n' + ''.join(
        f'    example.test/line-{i}: "value"\n' for i in range(60))
    artifact = {'name': 'deployment.yaml', 'body': body, 'kinds': ['Deployment'],
                'source': source(f'{root}/manifests/{stack}-{version}/deployment.yaml'),
                'containers': [], 'volume_bindings': [], 'model_storage': []}
    return {
        'id': json.dumps(identity, separators=(',', ':')), 'identity': identity,
        'model_id': model, 'recipe_id': recipe, 'platform': {'stack': stack, 'version': version},
        'source': source(root + '/recipe.yaml'), 'override_source': source(root + '/platform.yaml'),
        'scope': 'multi-node' if pp > 1 else 'single-node', 'deployment_mode': f'tp{tp}-pp{pp}',
        'workload_profile': workload, 'optimization_intent': 'latency', 'quantization': 'FP8',
        'hardware': {'accelerator_key': hardware, 'revision': 1, 'path': f'hardware-profiles/{hardware}.yaml',
                     'data': {'accelerators': {'vendor': 'nvidia', 'model': gpu, 'count_per_node': 8}}},
        'gpu_allocation': {'parallelism': parallelism, 'declared_gpus_per_replica': tp * pp},
        'serving': {'parallelism': parallelism, 'model': f'example/{model}', 'args': args,
                    'image': None if controller else 'registry.example.test/engine:1'},
        'engine': {'version': engine or version.lstrip('v'), 'state': 'resolved', 'source': 'explicit'},
        'roles': {'leader': args, 'worker': args} if pp > 1 else {'serving': args},
        'artifacts': [artifact], 'commands': [], 'command_note': 'Use the exact deployment artifacts.',
        'notes': None, 'notes_source': None, 'specs': [], 'custom_labels': [], 'blocked': False,
        'maturity': 'day-zero', 'validation': {'state': 'none'}, 'evidence': [],
    }


def measured_run(entry, harness, *, companion=None, eligible=True, run_id=None):
    """Associate each measurement with its tested platform and optional companion."""
    run_id = run_id or f"{entry['recipe_id']}-{harness}"
    platform = entry['platform']
    profile = 'aiperf-agentx-128k' if harness == 'aiperf' else 'guidellm-8k1k'
    run = {'run_id': run_id, 'recipe_id': entry['recipe_id'], 'harness': harness,
           'platform': platform, 'environment': {}, 'workload_profile': profile}
    sources = {kind: source(f'results/{run_id}/{name}') for kind, name in
               [('run', 'run.yaml'), ('result', 'result.json')]}
    points = []
    for index, load in enumerate((1, 8)):
        points.append({
            'id': f'{run_id}:concurrency:{load}', 'load': {'kind': 'concurrency', 'concurrency': load},
            'metrics': {'output_tok_s': load * 100, 'itl_ms_p95': 12 + load, 'ttft_ms_p95': 50},
            'issues': [], 'source': {'pointer': f'/sweep/{index}', 'run_id': run_id,
                                     'result_path': sources['result']['path']},
        })
    result = {'run_id': run_id, 'harness': harness, 'metrics': points[-1]['metrics'],
              'sweep': [{'concurrency': p['load']['concurrency'], **p['metrics']} for p in points]}
    targets = [entry, companion] if companion else [entry]
    for target in targets:
        target['evidence'].append({
            'run': run, 'result': result, 'source': sources['run'], 'result_source': sources['result'],
            'run_body': json.dumps(run), 'result_body': json.dumps(result),
            'attribution': {'tested_platform': platform, 'origin_entry_id': entry['id'],
                            'configuration': {'state': 'unproven'},
                            'origin': 'same-platform' if target is entry else 'other-platform'},
        })
    reasons = [] if eligible else ['missing-approved-key']
    return {
        'id': run_id, 'model_id': entry['model_id'], 'recipe_id': entry['recipe_id'],
        'entry_ids': [e['id'] for e in targets], 'evidence_ref': {'run_id': run_id, 'entry_id': entry['id']},
        'points': points, 'sources': {**sources, 'artifacts': []}, 'completeness': 'full-sweep',
        'eligibility': {'eligible': eligible, 'reasons': reasons},
        'workload': {'key': profile if eligible else None, 'harness': harness, 'issues': reasons},
        'tested': {'platform': platform, 'engine': entry['engine']['version'],
                   'accelerator_key': entry['hardware']['accelerator_key'], 'gpu_allocation': None},
    }


def browser_catalog():
    agent = 'aiperf-agentx-128k'
    paired = 'glm-5.3-dep8-mtp3-hisparse'
    standalone = make_entry('glm-5.3', paired, 'vllm', 'v0.31.0', workload=agent, tp=8)
    tested = make_entry('glm-5.3', paired, 'rhoai', '3.6', engine='0.31.0', workload=agent, tp=8, controller=True)
    kimi = make_entry('kimi-k3', 'kimi-pipeline', 'vllm', 'v0.29.0', tp=8, pp=2)
    gateway = make_entry('kimi-k3', 'kimi-pipeline', 'rhoai', '3.6', tp=8, pp=2, engine='0.31.0')
    gemma = make_entry('gemma-4', 'gemma-b200', 'vllm', 'v0.31.0', gpu='B200')
    flash = make_entry('glm-5.3-flash', 'flash', 'rhoai', '3.6', engine='0.31.0')
    flash.update(notes={'quickstart': [{'step': 'Deploy', 'detail': 'Apply the example manifest.'}]},
                 notes_source=source('guides/notes.yaml'))
    entries = [
        flash, gemma, make_entry('gemma-4', 'gemma-h200', 'vllm', 'v0.24.0'),
        make_entry('gemma-4', 'gemma-mtp', 'vllm', 'v0.24.0'),
        make_entry('glm-5.2', 'pipeline', 'rhoai', '3.5', tp=8, pp=2, workload=agent),
        make_entry('glm-5.2', 'pipeline', 'vllm', 'v0.23.0', tp=8, pp=2, workload=agent),
        make_entry('glm-5.2', 'aggregate', 'rhoai', '3.5', tp=8, workload=agent),
        standalone, tested, kimi, gateway,
        make_entry('qwen3-235b-a22b', 'qwen-pipeline', 'rhoai', '3.5', tp=8, pp=2, workload=agent),
    ]
    runs = [measured_run(tested, 'aiperf', companion=standalone),
            measured_run(gateway, 'aiperf', companion=kimi), measured_run(flash, 'aiperf'),
            measured_run(gemma, 'aiperf', eligible=False),
            measured_run(tested, 'guidellm', companion=standalone), measured_run(flash, 'guidellm')]
    models = []
    for key, name in [('glm-5.3-flash', 'GLM-5.3-Flash'), ('gemma-4', 'Gemma 4 26B A4B Instruct'),
                      ('glm-5.2', 'GLM-5.2'), ('glm-5.3', 'GLM-5.3'), ('kimi-k3', 'Kimi K3'),
                      ('qwen3-235b-a22b', 'Qwen3 235B A22B Instruct')]:
        models.append({'id': key, 'name': name, 'source': source(f'models/{key}/model.yaml'),
                       'metadata': {'model_id': key, 'name': name, 'huggingface_id': f'example/{key}'},
                       'entry_ids': [e['id'] for e in entries if e['model_id'] == key]})
    return {'schema_version': 2, 'build': {'dirty': False, 'source_sha': 'a' * 40},
            'models': models, 'entries': entries,
            'featured': {'model_id': 'glm-5.3', 'recipe_id': paired, **tested['platform']},
            'comparison': {'version': 1, 'metrics': metric_definitions(), 'runs': runs}}
