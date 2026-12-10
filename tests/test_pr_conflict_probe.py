"""Mergeability probe: trial merges, commit statuses, and sticky comments."""
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
import pr_conflict_probe as probe

BASE = 'a' * 40
HEAD = 'b' * 40


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


@pytest.fixture
def conflicted(tmp_path):
    """A repository whose main and pr branches touch the same lines."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'config', 'user.email', 'test@example.com')
    git(repo, 'config', 'user.name', 'Test')
    (repo / 'f.txt').write_text('a\nb\nc\n')
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'initial')
    git(repo, 'checkout', '-qb', 'pr')
    (repo / 'f.txt').write_text('a\nX\nc\n')
    git(repo, 'commit', '-qam', 'pr')
    git(repo, 'checkout', '-q', 'main')
    (repo / 'f.txt').write_text('a\nY\nc\n')
    git(repo, 'commit', '-qam', 'main')
    return repo


def test_trial_merge_reports_conflicting_paths(conflicted):
    assert probe.trial_merge(conflicted, 'main', 'pr') == ['f.txt']


def test_trial_merge_reports_clean_merge(conflicted):
    git(conflicted, 'checkout', '-q', 'pr')
    (conflicted / 'f.txt').write_text('a\nb\nc\n')
    (conflicted / 'other.txt').write_text('unrelated\n')
    git(conflicted, 'add', '.')
    git(conflicted, 'commit', '-qm', 'unrelated')
    git(conflicted, 'checkout', '-q', 'main')
    assert probe.trial_merge(conflicted, 'main', 'pr') == []


def pull(number, sha=HEAD, draft=False, login='maintainer', head=True):
    return {'number': number, 'draft': draft,
            'user': {'login': login},
            'head': {'sha': sha} if head else None}


class FakeAPI:
    def __init__(self, pulls=(), comments=(), statuses=()):
        self.pulls = list(pulls)
        self.comments = list(comments)
        self.statuses = list(statuses)
        self.calls = []

    def __call__(self, endpoint, method='GET', fields=None):
        self.calls.append((method, endpoint, fields or {}))
        if endpoint.startswith('repos/x/y/pulls?'):
            return list(self.pulls) if 'page=1' in endpoint else []
        if endpoint.startswith('repos/x/y/commits/') and endpoint.endswith('/status'):
            return {'statuses': [{'context': probe.CONTEXT, 'state': state}
                                 for state in self.statuses]}
        if endpoint.startswith('repos/x/y/issues/') and endpoint.endswith('/comments?per_page=100'):
            return list(self.comments)
        if endpoint.startswith('repos/x/y/issues/comments/'):
            return {'id': 1}
        if endpoint.startswith('repos/x/y/issues/'):
            return {'id': 2}
        return {}

    def posted(self, needle):
        return [call for call in self.calls if call[0] == 'POST' and needle in call[1]]


def test_probe_targets_skips_drafts_and_filters_authors():
    pulls = [pull(1), pull(2, draft=True), pull(3, login='someone'), pull(4, head=False)]
    assert probe.probe_targets(pulls) == [
        {'number': 1, 'head': HEAD}, {'number': 3, 'head': HEAD}]
    assert probe.probe_targets(pulls, ['MAINTAINER']) == [{'number': 1, 'head': HEAD}]


def test_description_stays_within_the_status_limit():
    assert probe.description([], BASE) == f'Merges cleanly with {BASE[:12]}'
    text = probe.description([f'f{i}' for i in range(30)], BASE)
    assert text.startswith('30 conflicting file(s)')
    assert len(text) <= probe.MAX_DESCRIPTION


def test_comment_body_caps_listed_paths_and_keeps_the_marker():
    body = probe.comment_body(BASE, [f'f{i}.yaml' for i in range(probe.MAX_PATHS + 3)])
    assert body.startswith(probe.MARKER)
    assert f'… and 3 more' in body
    assert body.count('- `') == probe.MAX_PATHS


def test_publish_status_skips_an_unchanged_state():
    api = FakeAPI(statuses=['failure'])
    assert probe.publish_status('x/y', HEAD, 'failure', 'conflict', api) == 'unchanged'
    assert not api.posted('/statuses/')
    assert probe.publish_status('x/y', HEAD, 'success', 'clean', api) == 'published'
    assert api.posted('/statuses/')[0][2] == {
        'state': 'success', 'context': probe.CONTEXT, 'description': 'clean'}


def test_publish_status_creates_when_no_context_exists():
    api = FakeAPI()
    assert probe.publish_status('x/y', HEAD, 'success', 'clean', api) == 'published'


def test_sync_comment_creates_updates_and_removes():
    body = probe.comment_body(BASE, ['f.txt'])
    api = FakeAPI()
    assert probe.sync_comment('x/y', 7, body, api) == 'created'
    existing = [{'id': 11, 'body': body, 'user': {'type': 'Bot'}}]
    api = FakeAPI(comments=existing)
    assert probe.sync_comment('x/y', 7, body, api) == 'updated'
    assert api.calls[-1][0] == 'PATCH'
    assert probe.sync_comment('x/y', 7, None, api) == 'removed'
    assert api.calls[-1][0] == 'DELETE'
    assert probe.sync_comment('x/y', 7, None, FakeAPI()) == 'none'


def test_sync_comment_ignores_human_comments_with_the_marker():
    human = [{'id': 12, 'body': probe.MARKER + '\nfake', 'user': {'type': 'User'}}]
    api = FakeAPI(comments=human)
    assert probe.sync_comment('x/y', 7, probe.comment_body(BASE, ['f.txt']), api) == 'created'


def test_dry_run_publishes_nothing():
    api = FakeAPI(statuses=[])
    assert probe.publish_status('x/y', HEAD, 'failure', 'conflict', api, dry_run=True) == 'dry-run'
    assert probe.sync_comment('x/y', 7, 'body', api, dry_run=True) == 'dry-run'
    assert api.calls == []


def test_probe_reports_a_conflict_and_authors_the_comment(conflicted, monkeypatch):
    api = FakeAPI(pulls=[pull(7, sha=git(conflicted, 'rev-parse', 'pr'))])
    monkeypatch.setattr(probe.subprocess, 'run', _passthrough_fetch(conflicted))
    results = probe.probe('x/y', conflicted, base='main', remote='origin', api=api)
    assert results == [{'number': 7, 'head': git(conflicted, 'rev-parse', 'pr'),
                        'conflicts': ['f.txt'], 'status': 'published', 'comment': 'created'}]
    assert api.posted('/statuses/')[0][2]['state'] == 'failure'


def _passthrough_fetch(repo):
    """Keep the probe's real merge-tree while making the fetch a no-op copy."""
    real_run = subprocess.run

    def run(command, **kwargs):
        if 'fetch' in command:
            target = command[-1]
            ref = target.rsplit(':', 1)[1]
            real_run(['git', '-C', str(repo), 'update-ref', ref, 'pr'], check=True)
            return subprocess.CompletedProcess(command, 0, '', '')
        return real_run(command, **kwargs)

    return run


def test_probe_continues_after_a_failed_fetch(conflicted, monkeypatch):
    api = FakeAPI(pulls=[pull(1), pull(7)])
    fetch = _passthrough_fetch(conflicted)

    def run(command, **kwargs):
        if 'fetch' in command and command[-1].startswith('refs/pull/1/head'):
            raise subprocess.CalledProcessError(1, command, '', 'boom')
        return fetch(command, **kwargs)

    monkeypatch.setattr(probe.subprocess, 'run', run)
    results = probe.probe('x/y', conflicted, base='main', remote='origin', api=api)
    assert results[0]['number'] == 1 and 'refs/pull/1/head' in results[0]['error']
    assert results[1]['number'] == 7 and results[1]['conflicts'] == ['f.txt']
