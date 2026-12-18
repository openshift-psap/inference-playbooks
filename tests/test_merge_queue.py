"""Repository invariants for the merge queue and its supporting checks."""
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]

# The ruleset requires these job names in branch protection. A required check
# must be reported on merge_group runs too, or the queue waits forever.
REQUIRED_CHECKS = {
    'verify': 'commit-signatures-queue.yml',
    'hardware-profiles': 'recipe-evidence.yml',
    'build': 'pages.yml',
}


def events(filename):
    workflow = yaml.safe_load((REPO / '.github/workflows' / filename).read_text())
    return workflow.get('on', workflow.get(True))  # YAML 1.1 treats on as boolean.


def test_required_checks_run_on_merge_group():
    for job, filename in REQUIRED_CHECKS.items():
        assert 'merge_group' in events(filename), f'{job} would never report in the queue'


def test_queue_signature_check_is_isolated_from_pull_request_target():
    """Mixing pull_request_target with merge_group failed to start on a queue entry."""
    queue = yaml.safe_load((REPO / '.github/workflows/commit-signatures-queue.yml').read_text())
    assert list(events('commit-signatures-queue.yml')) == ['merge_group']
    assert 'verify' in queue['jobs']
    pull_request = events('commit-signatures.yml')
    assert 'pull_request_target' in pull_request and 'merge_group' not in pull_request


def test_queue_build_does_not_publish_and_keeps_main_deploy():
    workflow = yaml.safe_load((REPO / '.github/workflows/pages.yml').read_text())
    build = workflow['jobs']['build']
    deploy = workflow['jobs']['deploy']
    assert "github.event_name == 'merge_group'" in build['if']
    assert 'refs/heads/main' in deploy['if'] and 'merge_group' not in deploy['if']


def test_queue_skips_the_expensive_bundle_builds():
    workflow = yaml.safe_load((REPO / '.github/workflows/recipe-evidence.yml').read_text())
    assert workflow['jobs']['contributor-bundles']['if'] == (
        "${{ github.event_name != 'merge_group' && "
        "needs.change-scope.outputs.plans_only != 'true' }}")


def test_mergeability_probe_is_advisory_and_never_checks_out_a_pull_request():
    workflow = yaml.safe_load((REPO / '.github/workflows/mergeability-probe.yml').read_text())
    triggers = events('mergeability-probe.yml')
    assert 'pull_request_target' in triggers
    assert 'push' in triggers and triggers['push']['branches'] == ['main']
    assert 'schedule' in triggers and 'workflow_dispatch' in triggers
    assert workflow['permissions'] == {
        'contents': 'read', 'pull-requests': 'write', 'statuses': 'write'}
    steps = workflow['jobs']['probe']['steps']
    checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout@'))
    assert checkout['with']['ref'] == '${{ github.event.repository.default_branch }}'
    assert checkout['with']['persist-credentials'] is False
    assert not any('github.event.pull_request.head' in str(step) for step in steps)
