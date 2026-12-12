"""Regression proof for plans-only CI selection and required-check wiring."""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import plans_ci_scope as scope

WORKFLOW = ROOT / '.github/workflows'


def plans_workflow(name):
    # PyYAML's YAML 1.1 loader treats the top-level "on" key as True.
    return yaml.safe_load((WORKFLOW / name).read_text())[True]


@pytest.mark.parametrize('paths', [
    ['plans/README.md'],
    ['plans/README.md', 'plans/_template.md'],
    ['plans/topic/nested.md'],
])
def test_every_path_under_plans_selects_lightweight_gate(paths):
    assert scope.plans_only(paths)


@pytest.mark.parametrize('paths', [
    [],
    ['plans/README.md', 'docs/extra.md'],
    ['tools/plans_ci_scope.py'],
    ['.github/workflows/recipe-evidence.yml'],
    ['plans-archive/old.md'],
    ['plans'],
])
def test_any_non_plans_path_keeps_full_validation(paths):
    assert not scope.plans_only(paths)


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def commit(repo, message='fixture'):
    git(repo, 'add', '-A')
    git(repo, '-c', 'commit.gpgsign=false', '-c', 'user.name=Test',
        '-c', 'user.email=test@example.org', 'commit', '-qm', message)
    return git(repo, 'rev-parse', 'HEAD')


def write(repo, path, text):
    target = Path(repo) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def pull_request_repo(tmp_path, base_files, pr_changes):
    """Build a two-parent synthetic PR merge like the CI checkout."""
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.name', 'Test')
    git(tmp_path, 'config', 'user.email', 'test@example.org')
    for path, text in base_files.items():
        write(tmp_path, path, text)
    commit(tmp_path, 'base')
    git(tmp_path, 'checkout', '-qb', 'pr')
    for path, text in pr_changes.items():
        if text is None:
            git(tmp_path, 'rm', '-q', path)
        else:
            write(tmp_path, path, text)
    pr_head = commit(tmp_path, 'proposal')
    git(tmp_path, 'checkout', '-q', 'main')
    git(tmp_path, 'merge', '--no-ff', '-qm', 'synthetic PR merge', 'pr')
    merge = git(tmp_path, 'rev-parse', 'HEAD')
    event = {'number': 7, 'pull_request': {'head': {'sha': pr_head}}}
    return tmp_path, event, merge


def select_pr(repo, event, merge):
    return scope.select(repo, 'pull_request', event, merge, 'refs/pull/7/merge')


def test_plans_only_pull_request_selects_lightweight_gate(tmp_path):
    repo, event, merge = pull_request_repo(
        tmp_path, {'plans/topic.md': 'old'}, {'plans/topic.md': 'new', 'plans/other.md': 'new'})
    assert select_pr(repo, event, merge)[0] is True


def test_mixed_pull_request_keeps_full_validation(tmp_path):
    repo, event, merge = pull_request_repo(
        tmp_path, {'README.md': 'base'}, {'plans/topic.md': 'new', 'docs/extra.md': 'new'})
    assert select_pr(repo, event, merge)[0] is False


def test_rename_out_of_plans_keeps_full_validation(tmp_path):
    repo, event, merge = pull_request_repo(
        tmp_path, {'plans/moved.md': 'base'}, {'plans/moved.md': None, 'docs/moved.md': 'base'})
    paths = scope.changed_paths(repo, git(repo, 'rev-parse', 'HEAD^1'), merge)
    assert 'plans/moved.md' in paths and 'docs/moved.md' in paths
    assert select_pr(repo, event, merge)[0] is False


def test_deletion_outside_plans_keeps_full_validation(tmp_path):
    repo, event, merge = pull_request_repo(
        tmp_path, {'docs/gone.md': 'base'}, {'plans/topic.md': 'new', 'docs/gone.md': None})
    assert select_pr(repo, event, merge)[0] is False


@pytest.mark.parametrize('event', [
    'push', 'schedule', 'workflow_dispatch', 'workflow_run', 'merge_group',
])
def test_non_pull_request_events_always_take_full_path(tmp_path, event):
    assert scope.select(tmp_path, event, {}, '', '') == (
        False, 'Full CI: plans-only selection applies to pull-request diffs only.')


def test_merge_queue_triggers_are_preserved():
    for name in ('recipe-evidence.yml', 'pages.yml'):
        assert 'merge_group' in plans_workflow(name)


def test_pr_workflows_do_not_use_path_filters():
    for name in ('recipe-evidence.yml', 'pages.yml', 'commit-signatures.yml'):
        trigger = plans_workflow(name)
        pull_request = trigger.get('pull_request') or trigger.get('pull_request_target')
        assert pull_request is None or not {'paths', 'paths-ignore'} & set(pull_request)


def test_required_contexts_are_not_gated_at_job_level():
    evidence = yaml.safe_load((WORKFLOW / 'recipe-evidence.yml').read_text())
    pages = yaml.safe_load((WORKFLOW / 'pages.yml').read_text())
    hardware = evidence['jobs']['hardware-profiles']
    # The required check must not depend on another job: a failed classifier
    # there would skip it and leave the queue without a result.
    assert 'if' not in hardware and 'needs' not in hardware
    assert 'plans_only' not in pages['jobs']['build']['if']
    assert evidence['jobs']['change-scope']['outputs']['plans_only'] == (
        '${{ steps.scope.outputs.plans_only }}')


def test_expensive_steps_are_gated_only_after_classification():
    evidence = yaml.safe_load((WORKFLOW / 'recipe-evidence.yml').read_text())
    pages = yaml.safe_load((WORKFLOW / 'pages.yml').read_text())
    gate = "steps.scope.outputs.plans_only != 'true'"
    hardware = {step.get('name'): step for step in evidence['jobs']['hardware-profiles']['steps']}
    assert hardware['Validate profiles, recipes, and raw-manifest conversion']['if'] == gate
    assert hardware['Test native AIPerf normalization and offline replay']['if'] == gate
    assert 'always()' in hardware['Recipe schema changes']['if']
    build = {step.get('name'): step for step in pages['jobs']['build']['steps']}
    assert build['Build exact checkout bundle']['if'] == gate
    assert build['Contract, source, security, and browser tests']['if'] == gate
    assert evidence['jobs']['contributor-bundles']['if'] == (
        "${{ github.event_name != 'merge_group' && "
        "needs.change-scope.outputs.plans_only != 'true' }}")


def test_secret_scan_always_runs_with_a_pinned_scanner():
    evidence = yaml.safe_load((WORKFLOW / 'recipe-evidence.yml').read_text())
    scan = evidence['jobs']['secret-scan']
    assert 'if' not in scan
    steps = scan['steps']
    install = next(step for step in steps if step.get('name') == 'Install pinned gitleaks')
    assert install['env'] == {
        'GITLEAKS_VERSION': '8.30.1',
        'GITLEAKS_SHA256': '551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb',
    }
    run = '\n'.join(step.get('run', '') for step in steps)
    assert 'gitleaks' in run
    assert 'sha256sum --check' in run
    assert '--redact' in run
