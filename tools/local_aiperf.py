#!/usr/bin/env python3
"""Deterministic native AIPerf 1.4 export normalization and offline replay."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path

from normalize_kpis import number
from validate import load_yaml


LATENCIES = {'time_to_first_token': 'ttft_ms', 'inter_token_latency': 'itl_ms',
             'time_per_output_token': 'tpot_ms', 'request_latency': 'request_latency_ms'}
SCALARS = {'output_token_throughput': ('output_tok_s', 'tokens/sec'),
           'total_token_throughput': ('total_tok_s', 'tokens/sec'),
           'request_throughput': ('rps', 'requests/sec'),
           'request_count': ('total_requests', 'requests'),
           'benchmark_duration': ('duration_seconds', 'sec')}


def json_load(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f'duplicate JSON key: {key}')
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f'non-finite JSON constant: {value}')

    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError(f'non-finite JSON number: {value}')
        return result

    return json.loads(data, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite_float)


def checksum(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def positive_integer(value):
    if type(value) is not int or value < 1:
        raise ValueError('concurrency must be a positive integer')
    return value


def local_path(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError('expected a relative local artifact path')
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()) or any(
            p.is_symlink() for p in (path, *path.parents) if p != root.parent):
        raise ValueError('local artifact escapes run directory or uses a symlink')
    return path


def configuration(document):
    if not isinstance(document, dict):
        raise ValueError('native export must be an object')
    if document.get('schema_version') != '1.4':
        raise ValueError('supported native AIPerf export schema is 1.4')
    version = document.get('aiperf_version')
    if not isinstance(version, str) or not version.strip():
        raise ValueError('AIPerf version missing')
    config = copy.deepcopy(document['input_config'])
    if not isinstance(config, dict):
        raise ValueError('input_config must be an object')
    phases = config['phases']
    if (not isinstance(phases, list) or len(phases) != 1 or not isinstance(phases[0], dict)
            or phases[0].get('kind') != 'profiling'
            or phases[0].get('type') != 'concurrency'):
        raise ValueError('expected exactly one concurrency profiling phase')
    concurrency = positive_integer(phases[0].pop('concurrency'))
    # Output location is not a workload setting. Preserve every other config key.
    if not isinstance(config.get('artifacts', {}), dict):
        raise ValueError('input_config.artifacts must be an object')
    config.get('artifacts', {}).pop('dir', None)
    models = config.get('models')
    items = models.get('items') if isinstance(models, dict) else None
    if (not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict)
            or not isinstance(items[0].get('name'), str) or not items[0]['name'].strip()):
        raise ValueError('expected exactly one named served model')
    datasets = config.get('datasets', [])
    if not isinstance(datasets, list) or not all(isinstance(d, dict) for d in datasets):
        raise ValueError('input_config.datasets must be a list of objects')
    return concurrency, version, config


def metrics(document):
    result = {}
    for source, target in LATENCIES.items():
        if source not in document:
            continue
        metric = document[source]
        if not isinstance(metric, dict):
            raise ValueError(f'{source}: expected a metric object')
        scale = {'ms': 1, 'sec': 1000, 's': 1000, 'us': 0.001}.get(metric.get('unit'))
        if scale is None:
            raise ValueError(f'{source}: unsupported latency unit')
        for stat in ('avg', 'p50', 'p90', 'p95', 'p99'):
            value = metric.get(stat)
            result[f'{target}_{stat}'] = None if value is None else number(number(value) * scale)
    for source, (target, unit) in SCALARS.items():
        if source not in document:
            continue
        metric = document[source]
        if not isinstance(metric, dict):
            raise ValueError(f'{source}: expected a metric object')
        if metric.get('unit') != unit:
            raise ValueError(f'{source}: expected unit {unit}')
        value = metric.get('avg')
        if value is None:
            # duration_seconds currently has a non-nullable result schema.
            if target != 'duration_seconds':
                result[target] = None
            continue
        value = number(value)
        if target == 'total_requests':
            if not float(value).is_integer():
                raise ValueError('request count must be integral')
            value = int(value)
        result[target] = value
    if not any(value is not None for value in result.values()):
        raise ValueError('export has no recognized measurements')
    if result.get('itl_ms_avg') is not None:
        result['itl_ms'] = result['itl_ms_avg']
    return result


def normalize(documents, run, accelerator_key):
    contract = run['local_aiperf']
    if contract['normalizer_version'] != 1:
        raise ValueError('unsupported local AIPerf normalizer version')
    expected = contract.get('expected_concurrencies')
    if expected is not None:
        if not expected or len(set(expected)) != len(expected):
            raise ValueError('expected concurrencies must be nonempty and unique')
        expected = sorted(positive_integer(c) for c in expected)
    points, identity = {}, None
    for document in documents:
        concurrency, version, config = configuration(document)
        current = {'aiperf_version': version, 'input_config': config}
        if identity is not None and identity != current:
            raise ValueError('mixed AIPerf versions, model identities, or workload configurations')
        identity = current
        if concurrency in points:
            raise ValueError('duplicate concurrency export')
        if document.get('was_cancelled') is not False:
            raise ValueError('cancelled or unknown execution outcome')
        metadata = document.get('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('metadata must be an object')
        if metadata.get('submission_valid') is False:
            raise ValueError('AIPerf marks submission invalid')
        points[concurrency] = {'concurrency': concurrency, **metrics(document)}
    if not points:
        raise ValueError('no local raw AIPerf exports')
    profile = run['workload']['profile']
    if 'unlimited-context' in profile and any(
            dataset.get('max_context_length') is not None for dataset in identity['input_config'].get('datasets', [])):
        raise ValueError('unlimited-context profile conflicts with recorded context cap')
    workload = {'profile': profile, **identity, 'concurrencies': sorted(points)}
    sweep = [points[c] for c in sorted(points)]
    result = {'schema_version': 2, 'run_id': run['run_id'],
              'deployment_scope': run['deployment_scope'], 'accelerator_key': accelerator_key,
              'harness': 'aiperf', 'completeness': 'full-sweep' if expected == sorted(points) else 'partial',
              'reference_concurrency': sweep[-1]['concurrency'],
              'metrics': {k: v for k, v in sweep[-1].items() if k != 'concurrency'}, 'sweep': sweep,
              'model_identity': {'served_model': identity['input_config']['models']['items'][0]['name']}}
    return result, workload


def replay_inputs(repo, path, run):
    """Verify every local artifact; raw-output artifacts are native JSON exports."""
    if run.get('environment', {}).get('image_visibility') == 'private':
        raise ValueError('private-image exports require the supported sanitized Forge/contributor workflow')
    documents, seen = [], set()
    for artifact in run['artifacts']:
        name = artifact.get('path')
        if name is None:
            if artifact['type'] == 'raw-output':
                raise ValueError('local AIPerf replay requires committed raw exports')
            continue
        target = local_path(path.parent, name)
        if target.resolve() in seen:
            raise ValueError('duplicate artifact path')
        seen.add(target.resolve())
        data = target.read_bytes()
        if checksum(data) != artifact.get('checksum'):
            raise ValueError(f'artifact checksum mismatch: {name}')
        if 'size_bytes' in artifact and artifact['size_bytes'] != len(data):
            raise ValueError(f'artifact size mismatch: {name}')
        if artifact['type'] == 'raw-output':
            documents.append(json_load(data))
    profile = load_yaml(local_path(repo, run['hardware_profile']))
    return normalize(documents, run, profile['accelerator_key'])


def replay_run(repo, path, run):
    result, workload = replay_inputs(repo, path, run)
    if workload != run['workload']:
        raise ValueError('recorded workload differs from native export configuration')
    if result != json_load(local_path(path.parent, run['result']).read_bytes()):
        raise ValueError('normalized result differs from native AIPerf replay')
    return result
