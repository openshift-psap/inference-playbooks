"""Approved metrics keep their values; arbitrary native text never reaches export."""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from public_metrics import project_native, validate_projection


@pytest.mark.parametrize('harness', ['guidellm', 'aiperf'])
def test_projection_retains_metrics_and_reports_omissions(harness):
    secret = 'restricted.example.org/internal/runtime:private'
    metric = {'request_count': {'avg': 17, 'unit': 'requests', 'diagnostic': secret}}
    if harness == 'guidellm':
        metric = {'benchmarks': [{'metrics': {'requests_per_second': {'successful': {
            'mean': 2.75, 'median': None, 'percentiles': {'p95': 4.0}, 'diagnostic': secret}}},
            'config': {'backend': {'url': secret}, 'strategy': {'streams': 4}}, 'logs': [secret]}]}
    raw = json.dumps({**metric, 'diagnostic': secret}).encode()
    result = project_native(raw, harness)
    validate_projection(result, harness)
    assert secret not in json.dumps(result)
    assert result['_public_evidence']['omitted_fields'] >= 2
    if harness == 'guidellm':
        assert result['benchmarks'][0]['metrics']['requests_per_second']['successful'] == {
            'mean': 2.75, 'median': None, 'percentiles': {'p95': 4.0}}
    else:
        assert result['request_count'] == {'avg': 17, 'unit': 'requests'}
    forge = os.environ.get('FORGE_PRIVATE_COMPAT_REPO')
    if forge:
        path = Path(forge) / 'projects/inference_playbooks/orchestration/public_metrics.py'
        spec = importlib.util.spec_from_file_location('forge_public_metrics', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.project_native(raw, harness) == result


@pytest.mark.parametrize('value', ['secret-tag', True, float('nan'), float('inf')])
def test_numeric_metric_cannot_smuggle_text_or_nonfinite_values(value):
    with pytest.raises(ValueError, match='finite JSON number'):
        project_native(json.dumps({'request_count': {'avg': value, 'unit': 'requests'}}).encode(), 'aiperf')


def test_intake_rejects_unknown_fields_added_to_projected_export():
    result = project_native(b'{"request_count":{"avg":1,"unit":"requests"}}', 'aiperf')
    result['log'] = 'not approved'
    with pytest.raises(ValueError, match='unapproved fields'):
        validate_projection(result, 'aiperf')
