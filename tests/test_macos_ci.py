"""Regression proof for native CI scope and privileged metadata-only recovery."""
import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import macos_ci_recovery as recovery
import macos_ci_scope as scope


@pytest.mark.parametrize('path', [
    'tools/bootstrap_macos.py', 'tools/prepare_contributor.py',
    'tools/import_contributor.py', 'tools/new_transitive_dependency.py',
    'tests/contributor_fixtures.py', 'tests/contributor_macos_smoke.py',
    'tests/contributor_container_smoke.py', 'tests/test_contributor.py',
    'benchmarks/runner/requirements.lock', 'benchmarks/workloads/new.yaml',
    'schema/recipe.schema.json', 'templates/vllm/deployment.yaml.j2',
    'engine-versions/index.yaml', '.github/workflows/contributor-macos.yml',
    '.github/workflows/macos-recovery.yml', 'docs/contributor-benchmarks.md',
    'pyproject.toml', '.pre-commit-config.yaml',
])
def test_native_inputs_require_coverage(path):
    assert scope.relevant(path)


@pytest.mark.parametrize('path', [
    'docs/gpu-allocation.md', 'README.md', 'site/index.html', 'site/app.js',
    'models/test/recipes/test/recipe.yaml', 'hardware-profiles/h200.yaml',
])
def test_catalog_recipe_and_general_docs_do_not_request_native_runner(path):
    assert not scope.relevant(path)


@pytest.mark.parametrize('event', ['schedule', 'workflow_dispatch'])
def test_full_coverage_without_diff_for_backstops(tmp_path, event):
    assert scope.select(tmp_path, event, {}, '', '')[0] is True


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def commit(repo):
    git(repo, 'add', '.')
    git(repo, '-c', 'commit.gpgsign=false', '-c', 'user.name=Test',
        '-c', 'user.email=test@example.org', 'commit', '-qm', 'fixture')
    return git(repo, 'rev-parse', 'HEAD')


def test_complete_diff_includes_renames_deletions_and_large_changes(tmp_path):
    git(tmp_path, 'init', '-q')
    (tmp_path / 'tools').mkdir()
    (tmp_path / 'tools/input.py').write_text('native input')
    base = commit(tmp_path)
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'tools/input.py').rename(tmp_path / 'docs/moved.md')
    for index in range(350):
        (tmp_path / f'docs/{index}.md').write_text('unrelated')
    head = commit(tmp_path)
    assert scope.select(tmp_path, 'push', {'before': base}, head, 'refs/heads/main')[0]
    (tmp_path / 'docs/new.md').write_text('docs only')
    newer = commit(tmp_path)
    assert not scope.select(tmp_path, 'push', {'before': head}, newer, 'refs/heads/main')[0]


def test_missing_baseline_does_not_silently_skip_coverage(tmp_path):
    git(tmp_path, 'init', '-q')
    (tmp_path / 'README.md').write_text('docs')
    head = commit(tmp_path)
    with pytest.raises(ValueError):
        scope.select(tmp_path, 'push', {}, head, 'refs/heads/main')


class API:
    """Script the REST boundary and record all mutation requests."""
    def __init__(self):
        self.root = 'repos/owner/repo'
        self.run = {
            'id': 10, 'repository': {'full_name': 'owner/repo'},
            'workflow_id': 20, 'path': recovery.WORKFLOW,
            'status': 'completed', 'conclusion': 'failure', 'run_attempt': 1,
            'event': 'pull_request', 'head_sha': 'a' * 40, 'head_branch': 'feature',
            'pull_requests': [{'number': 3}],
        }
        self.event = {'workflow_run': copy.deepcopy(self.run)}
        self.job = {
            'id': 30, 'name': recovery.JOB, 'status': 'completed',
            'conclusion': 'cancelled', 'runner_id': 0, 'runner_name': '',
            'steps': [], 'labels': ['macos-15'],
            'check_run_url': 'https://api.github.com/repos/owner/repo/check-runs/31',
        }
        self.other = {'id': 29, 'name': 'macos-scope', 'conclusion': 'success'}
        self.annotations = [{'message': recovery.ACQUISITION_ERROR},
                            {'message': recovery.CAPACITY_NOTICE}]
        self.pr = {'state': 'open', 'head': {'sha': 'a' * 40},
                   'base': {'repo': {'full_name': 'owner/repo'}}}
        self.mutations = []
        self.run_reads = 0
        self.race = False

    def get(self, path):
        if path == f'{self.root}/actions/runs/10':
            self.run_reads += 1
            if self.race and self.run_reads > 1:
                return {**self.run, 'status': 'queued', 'run_attempt': 2}
            return copy.deepcopy(self.run)
        if path == f'{self.root}/actions/workflows/contributor-macos.yml':
            return {'id': 20}
        if path.startswith(f'{self.root}/actions/runs/10/attempts/'):
            return {'jobs': [self.other, self.job]}
        if path == f'{self.root}/check-runs/31/annotations?per_page=100&page=1':
            return self.annotations
        if path == f'{self.root}/pulls/3':
            return self.pr
        if path == self.root:
            return {'default_branch': 'main'}
        if path == f'{self.root}/git/ref/heads/main':
            return {'object': {'sha': self.pr['head']['sha']}}
        raise AssertionError(f'Unexpected API read: {path}')

    def post(self, path):
        self.mutations.append(path)
        # The rerun endpoint starts a new attempt on the same source run.
        self.run.update(run_attempt=2, status='queued')

    def recover(self):
        return recovery.recover(self.event, 'owner/repo', self.get, self.post)


def test_targeted_retry_and_duplicate_completion_event():
    api = API()
    assert 'single automatic retry' in api.recover()
    assert api.mutations == ['repos/owner/repo/actions/jobs/30/rerun']
    assert 'No retry' in api.recover()
    assert len(api.mutations) == 1


def test_second_acquisition_failure_reports_exhaustion():
    api = API()
    api.run['run_attempt'] = api.event['workflow_run']['run_attempt'] = 2
    message = api.recover()
    assert 'budget exhausted' in message and 'tests not executed' in message
    assert not api.mutations


@pytest.mark.parametrize('patch', [
    {'conclusion': 'failure'},
    {'conclusion': 'success'},
    {'runner_id': 44},
    {'runner_name': 'acquired'},
    {'steps': [{'name': 'Test', 'conclusion': 'failure'}]},
    {'steps': None},
    {'labels': ['ubuntu-latest']},
    {'check_run_url': 'https://api.github.com/repos/other/repo/check-runs/31'},
    {'status': 'queued'},
])
def test_executed_unknown_or_non_macos_results_are_not_retried(patch):
    api = API()
    api.job.update(patch)
    assert 'No retry' in api.recover()
    assert not api.mutations


@pytest.mark.parametrize('annotations', [
    [], [{'message': 'The operation was canceled.'}],
    [{'message': recovery.CAPACITY_NOTICE}],
    [{'message': recovery.ACQUISITION_ERROR}],
])
def test_manual_cancellation_and_missing_annotation_do_not_retry(annotations):
    api = API()
    api.annotations = annotations
    assert 'No retry' in api.recover()
    assert not api.mutations


@pytest.mark.parametrize('patch', [
    {'workflow_id': 99}, {'path': '.github/workflows/unrelated.yml'},
    {'status': 'in_progress'}, {'conclusion': 'cancelled'},
    {'repository': {'full_name': 'fork/repo'}}, {'run_attempt': 2},
])
def test_wrong_or_stale_source_is_rejected(patch):
    api = API()
    api.run.update(patch)
    assert 'No retry' in api.recover()
    assert not api.mutations


@pytest.mark.parametrize('case', ['closed', 'new-head', 'missing-pr', 'other-failure', 'race'])
def test_no_recovery_for_stale_or_failed_validation(case):
    api = API()
    if case == 'closed':
        api.pr['state'] = 'closed'
    elif case == 'new-head':
        api.pr['head']['sha'] = 'b' * 40
    elif case == 'missing-pr':
        api.run['pull_requests'] = []
    elif case == 'other-failure':
        api.other['conclusion'] = 'failure'
    else:
        api.race = True
    assert 'No retry' in api.recover()
    assert not api.mutations


@pytest.mark.parametrize('event', ['push', 'schedule', 'workflow_dispatch'])
def test_current_default_branch_backstop_can_retry(event):
    api = API()
    api.run.update(event=event, head_branch='main', pull_requests=[])
    assert 'single automatic retry' in api.recover()


def test_old_default_branch_revision_cannot_retry():
    api = API()
    api.run.update(event='push', head_branch='main', pull_requests=[])
    api.pr['head']['sha'] = 'b' * 40
    assert 'No retry' in api.recover()
    assert not api.mutations


def test_annotations_are_paginated():
    def get(path):
        if path.endswith('page=1'):
            return [{'message': 'unrelated'}] * 100
        return [{'message': recovery.ACQUISITION_ERROR}, {'message': recovery.CAPACITY_NOTICE}]
    api = API()
    assert recovery.acquisition_failure(api.job, recovery.pages(get, 'annotations'))


def test_workflow_trust_boundary_and_coverage_wiring():
    native = yaml.safe_load((ROOT / '.github/workflows/contributor-macos.yml').read_text())
    handler = yaml.safe_load((ROOT / '.github/workflows/macos-recovery.yml').read_text())
    # PyYAML's YAML 1.1 loader treats "on" as True.
    assert set(native[True]) == {'pull_request', 'push', 'schedule', 'workflow_dispatch'}
    assert 'paths' not in (native[True]['pull_request'] or {})
    assert native['jobs'][recovery.JOB]['needs'] == 'macos-scope'
    assert native['jobs'][recovery.JOB]['if'] == "needs.macos-scope.outputs.required == 'true'"
    assert native['permissions'] == {'contents': 'read'}
    assert handler[True]['workflow_run'] == {'workflows': ['Native macOS'], 'types': ['completed']}
    assert handler['concurrency']['cancel-in-progress'] is False
    steps = handler['jobs']['recover']['steps']
    assert len(steps) == 2
    assert steps[0]['with'] == {'ref': '${{ github.sha }}', 'persist-credentials': False}
    assert steps[1]['run'] == 'python3 tools/macos_ci_recovery.py'
    assert 'continue-on-error' not in native['jobs'][recovery.JOB]
