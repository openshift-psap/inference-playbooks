"""Reviewed recipe origin and automatic, exact-platform benchmark validation.

Forge's committed positive admission receipt is the success authority. Adding a
future trusted source (for example Crucible) requires its own admission verifier,
not merely accepting a caller-supplied source name or success flag.
"""
import subprocess

from forge_admission import admission_key, load_admissions, source
from recipe_evidence import load_unique_yaml
from recipe_inputs import configuration_digest


QUALIFYING_WORKLOADS = {
    'guidellm': {'IP-8k/1k'},
    'aiperf': {'aiperf-agentx-128k', 'aiperf-agentx-1m'},
}
TRUSTED_SOURCES = frozenset({'forge-kpis'})


def owners(repo):
    document = load_unique_yaml((repo / 'OWNERS').read_text())
    return {login.casefold() for role in ('approvers', 'reviewers') for login in document.get(role, [])}


def benchmark_validation(repo, path, entry, evidence):
    empty = {'state': 'none', 'label': None, 'run_id': None,
             'reason': 'No qualifying successful Forge benchmark for this platform/configuration'}
    if entry['blocked']:
        return {**empty, 'reason': 'Platform is blocked'}
    relative = path.relative_to(repo).as_posix()
    try:
        # Recipe metadata may be edited in a preview. Evidence and its receipt
        # must still be committed and unchanged; dirty/new results cannot promote.
        admissions = load_admissions(repo, recipe_paths={relative}, allow_recipe_edits=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        return {**empty, 'reason': f'Committed Forge admission unavailable: {error}'}
    reasons = []
    for item in evidence:
        run, result = item['run'], item['result']
        if run.get('evidence_source') not in TRUSTED_SOURCES:
            continue
        if run.get('platform') != entry['platform']:
            continue
        if result.get('completeness') not in {'partial', 'full-sweep'}:
            continue
        harness = run.get('harness')
        workloads = sorted({
            labels.get('benchmark_key') for labels in run.get('workload', {}).get('tests', [])
            if labels.get('benchmark_tool') == harness
            and labels.get('benchmark_key') in QUALIFYING_WORKLOADS.get(harness, set())
        })
        if not workloads:
            continue
        admission = admissions.get(admission_key(source(run)))
        run_path = item['source']['path']
        if not admission or admission['records'].get(run_path) != run:
            reasons.append('No committed positive admission for the selected run')
            continue
        output = next(output for output in admission['receipt']['outputs'] if output['run_path'] == run_path)
        if not output.get('configuration_sha256'):
            reasons.append('Legacy evidence requires reviewed configuration binding')
            continue
        if output['configuration_sha256'] != configuration_digest(repo, path, entry['platform']):
            reasons.append('Serving inputs changed since testing')
            continue
        revision = run['forge']['tested_revision']
        return {
            'state': 'benchmark-validated', 'label': 'Validated', 'run_id': run['run_id'],
            'reason': None, 'tested_platform': run['platform'], 'tested_revision': revision,
            'source': run['evidence_source'], 'workloads': workloads,
            'completeness': result['completeness'],
        }
    return {**empty, 'reason': '; '.join(dict.fromkeys(reasons)) or empty['reason']}


def apply_maturity(repo, path, recipe, entry, evidence):
    """Authorship is the explicit migration boundary for historical recipes."""
    if 'authorship' not in recipe:
        return
    entry['authorship'] = recipe['authorship']
    contributed = recipe['authorship']['author'].casefold() not in owners(repo)
    entry['validation'] = benchmark_validation(repo, path, entry, evidence)
    validated = entry['validation']['state'] == 'benchmark-validated'
    entry['declared_maturity'] = recipe['maturity']
    entry['maturity'] = ('production' if recipe['maturity'] == 'production' else 'validated') if validated else (
        'contributed' if contributed else 'day-zero')
    entry['maturity_labels'] = (['contributed'] if contributed else []) + (
        [entry['maturity']] if validated or not contributed else [])
