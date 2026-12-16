"""Forge evidence check publisher, App webhook handler, and outcome reporting."""
import copy
import json
import re
import subprocess
from pathlib import Path

import pytest

from test_forge_evidence import forge_report
from forge_import_webhook.errors import TransientError
import forge_import_check as check


REPOSITORY = 'openshift-psap/inference-playbooks'
HEAD = 'a' * 40
RUN = 'd' * 32
OTHER_RUN = 'e' * 32
WORKSPACE = 'forge-sandbox'
ATTEMPT = 'a1b2c3d4e5f60718'
OTHER_ATTEMPT = 'b1b2c3d4e5f60718'
SLUG = 'psap-forge-evidence'
CHECK_ID = 900
ROOT = Path(__file__).resolve().parents[1]


def report_comment(**kwargs):
    comment = forge_report(**kwargs)
    comment['html_url'] = f'https://github.com/{REPOSITORY}/pull/34#issuecomment-{comment["id"]}'
    comment['issue_url'] = f'https://api.github.com/repos/{REPOSITORY}/issues/34'
    return comment


def pr(head=HEAD, **changes):
    value = {'state': 'open', 'merged_at': None, 'changed_files': 1,
             'base': {'ref': 'main', 'repo': {'full_name': REPOSITORY}},
             'head': {'ref': 'contributor/recipe', 'sha': head,
                      'repo': {'full_name': REPOSITORY}}}
    for key, replacement in changes.items():
        if key == 'head_sha':
            value['head']['sha'] = replacement
        elif key == 'head_repo':
            value['head']['repo'] = replacement
        elif key == 'state':
            value['state'] = replacement
        elif key == 'merged_at':
            value['merged_at'] = replacement
        else:
            value[key] = replacement
    return value


class Api:
    def __init__(self, pr_value=None, comments=None, tree=None, permissions=None, checks=None):
        self.pr = pr_value or pr()
        self.comments = comments if comments is not None else [report_comment()]
        self.tree = tree if tree is not None else {'sha': HEAD, 'truncated': False, 'tree': []}
        self.permissions = permissions if permissions is not None else {'maintainer': 'write'}
        self.login = 'maintainer'
        self.checks = {HEAD: []} if checks is None else checks
        self.by_id = {}
        self.calls = []
        self.dispatches = []
        self.dispatch_error = None
        self.next_id = CHECK_ID + 1
        self.on_checks = None
        self.files = [{'filename': 'models/test/recipes/test/recipe.yaml', 'status': 'modified'}]

    def install(self, monkeypatch):
        monkeypatch.setattr(check, 'github', self)
        return self

    def __call__(self, method, endpoint, payload=None, paginate=False):
        self.calls.append((method, endpoint, copy.deepcopy(payload)))
        if endpoint == 'user':
            return {'login': self.login}
        if endpoint == f'repos/{REPOSITORY}/pulls/34':
            return copy.deepcopy(self.pr)
        if endpoint == f'repos/{REPOSITORY}/pulls/34/files?per_page=100':
            assert method == 'GET' and paginate
            return copy.deepcopy(self.files)
        if endpoint.startswith(f'repos/{REPOSITORY}/issues/34/comments'):
            return copy.deepcopy(self.comments)
        if endpoint.startswith(f'repos/{REPOSITORY}/git/trees/'):
            return copy.deepcopy(self.tree)
        if endpoint.startswith(f'repos/{REPOSITORY}/collaborators/'):
            login = endpoint.split('/')[4]
            if login not in self.permissions:
                raise subprocess.CalledProcessError(1, ['gh', 'api', endpoint])
            return {'permission': self.permissions[login]}
        if endpoint.startswith(f'repos/{REPOSITORY}/commits/') and endpoint.split('?')[0].endswith('check-runs'):
            head = endpoint.split('?')[0].split('/')[4]
            items = []
            for item in self.checks.get(head, []):
                live = self.by_id.setdefault(item['id'], item)
                items.append(self.read_check(live))
            if self.on_checks is not None:
                self.on_checks()
            return items
        if endpoint.endswith('/dispatches'):
            if self.dispatch_error is not None:
                raise self.dispatch_error
            self.dispatches.append(copy.deepcopy(payload))
            return None
        if endpoint == f'repos/{REPOSITORY}/check-runs':
            assert method == 'POST'
            value = {'id': self.next_id, 'check_run_url_repository': REPOSITORY,
                     'app': {'slug': SLUG}, **payload}
            self.next_id += 1
            self.by_id[value['id']] = value
            self.checks.setdefault(payload['head_sha'], []).append(value)
            return copy.deepcopy(value)
        if endpoint.startswith(f'repos/{REPOSITORY}/check-runs/'):
            check_id = int(endpoint.rsplit('/', 1)[1])
            if check_id not in self.by_id:
                for items in self.checks.values():
                    for item in items:
                        if item.get('id') == check_id:
                            self.by_id[check_id] = item
            value = self.by_id[check_id]
            if method == 'GET':
                return self.read_check(value)
            assert method == 'PATCH'
            value.update(copy.deepcopy(payload))
            # GitHub retains a completed conclusion even on status=in_progress.
            assert 'conclusion' not in payload or isinstance(payload['conclusion'], str)
            if value.get('conclusion'):
                value['status'] = 'completed'
            return copy.deepcopy(value)
        pytest.fail('unexpected GitHub request: ' + endpoint)

    @staticmethod
    def read_check(value):
        snapshot = copy.deepcopy(value)
        snapshot.pop('actions', None)
        return snapshot

    def mutations(self):
        return [(method, endpoint) for method, endpoint, _ in self.calls
                if method in {'POST', 'PATCH'}]


@pytest.fixture
def api(monkeypatch):
    for name, value in {'FORGE_INGEST_APP_SLUG': SLUG, 'FORGE_IMPORT_DISPATCH_SECRET': 'dispatch-secret',
                        'MLFLOW_TRACKING_URI': 'https://mlflow.example',
                        'MLFLOW_WORKSPACE': WORKSPACE}.items():
        monkeypatch.setenv(name, value)
    return Api().install(monkeypatch)


def published(api):
    return [payload for method, _, payload in api.calls
            if method == 'POST' and payload and 'head_sha' in payload]


def patched(api):
    return [payload for method, _, payload in api.calls
            if method == 'PATCH' and payload and 'conclusion' in payload]


def existing_check(external_id, status='completed', check_id=CHECK_ID, **extra):
    value = {'id': check_id, 'name': check.CHECK_NAME, 'head_sha': HEAD,
             'app': {'slug': SLUG}, 'external_id': external_id, 'status': status,
             'check_run_url_repository': REPOSITORY, **extra}
    # Keep submitted actions in the fake backing store, but omit them on GET.
    if value.get('conclusion') == 'action_required' and 'actions' not in extra:
        value['actions'] = [{'label': 'Import latest data',
                             'identifier': check.ACTION_IDENTIFIER}]
    return value


def pinned_external_id(tag=None, head=HEAD):
    return check.external_id(REPOSITORY, 34, head, tag or f'{RUN}.{WORKSPACE}')


def attempted_external_id(tag=None, head=HEAD, attempt=ATTEMPT):
    return check.external_id(REPOSITORY, 34, head, tag or f'{RUN}.{WORKSPACE}', attempt)


def payload_for(external_id=None, head=HEAD, check_id=CHECK_ID, sender='maintainer',
                identifier=check.ACTION_IDENTIFIER, name=check.CHECK_NAME, slug=SLUG,
                status='completed', repository=REPOSITORY, pulls=None):
    return {'action': 'requested_action',
            'requested_action': {'identifier': identifier},
            'repository': {'full_name': repository},
            'sender': {'login': sender},
            'check_run': {'id': check_id, 'name': name, 'status': status,
                          'app': {'slug': slug}, 'head_sha': head,
                          'external_id': external_id or pinned_external_id(),
                          'pull_requests': pulls if pulls is not None else [
                              {'number': 34, 'base': {'ref': 'main'},
                               'head': {'sha': head, 'repo': {'full_name': REPOSITORY}}}]}}


def test_available_check_pins_execution_and_offers_the_action(api):
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert result['state'] == 'available'
    body = published(api)[0]
    assert body['name'] == check.CHECK_NAME
    assert body['head_sha'] == HEAD
    assert body['status'] == 'completed'
    assert body['conclusion'] == 'action_required'
    assert body['external_id'] == pinned_external_id()
    assert body['details_url'].endswith('#issuecomment-123')
    assert body['actions'] == [{'label': 'Import latest data', 'identifier': 'import_latest',
                                'description': check.ACTION_DESCRIPTION}]
    assert RUN in body['output']['summary']
    assert 'does not rerun benchmarks' in body['output']['summary']


def test_no_successful_run_publishes_neutral_check_without_action(api):
    api.comments = []
    result = check.publish_check(REPOSITORY, 34)
    assert result['state'] == 'unavailable'
    body = published(api)[0]
    assert body['conclusion'] == 'neutral'
    assert 'actions' not in body
    assert body['external_id'] == check.external_id(REPOSITORY, 34, HEAD, 'none')
    assert 'never used as a fallback' in body['output']['summary']


def test_malformed_latest_report_never_falls_back(api):
    older = report_comment(comment_id=122)
    latest = report_comment(comment_id=123)
    latest['created_at'] = '2026-10-16T00:00:00Z'
    latest['body'] = 'Succeeded [mlflow results](not-a-url)'
    api.comments = [older, latest]
    result = check.publish_check(REPOSITORY, 34)
    assert result['state'] == 'invalid'
    body = published(api)[0]
    assert body['conclusion'] == 'neutral'
    assert 'actions' not in body
    assert 'does not fall back to an older execution' in body['output']['summary']


def test_the_action_is_opt_in_and_defaults_off(api):
    result = check.publish_check(REPOSITORY, 34, action_enabled=False)
    assert result['state'] == 'available'
    body = published(api)[0]
    assert body['conclusion'] == 'neutral'
    assert 'actions' not in body
    assert 'not enabled' in body['output']['summary']
    assert 'Import Forge evidence into open PR' in body['output']['summary']


def test_turning_the_action_on_or_off_publishes_a_distinct_check(api):
    # The opt-in is part of the immutable publication identity. An off check is
    # neutral and button-less; enabling the action must create a new actionable
    # check, not PATCH the old one.
    off = check.publish_check(REPOSITORY, 34, action_enabled=False)
    assert off['published'] is True
    assert 'actions' not in api.by_id[off['check_run_id']]
    again = check.publish_check(REPOSITORY, 34, action_enabled=False)
    assert again['published'] is False and again['check_run_id'] == off['check_run_id']
    assert len(published(api)) == 1

    on = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert on['published'] is True and on['check_run_id'] != off['check_run_id']
    assert api.by_id[on['check_run_id']]['conclusion'] == 'action_required'
    assert api.by_id[on['check_run_id']]['actions'][0]['identifier'] == check.ACTION_IDENTIFIER
    assert api.by_id[off['check_run_id']]['conclusion'] == 'neutral'
    assert 'actions' not in api.by_id[off['check_run_id']]
    # The latest publication must express the current readiness even if an
    # older check with that conclusion still exists.
    disabled = check.publish_check(REPOSITORY, 34, action_enabled=False)
    assert disabled['published'] is True
    assert api.by_id[disabled['check_run_id']]['conclusion'] == 'neutral'
    assert check.latest_action_check(published(api), check.check_external_id({
        'repository': REPOSITORY, 'number': 34, 'head_sha': HEAD, 'state': 'available',
        'run_id': RUN, 'workspace': WORKSPACE,
    })) is None
    assert patched(api) == []
    assert len(published(api)) == 3


@pytest.mark.parametrize('imported', [False, True])
@pytest.mark.parametrize('action_enabled', [False, True])
def test_report_comment_deletion_refreshes_only_manual_import_instructions(
        api, imported, action_enabled):
    surviving = report_comment(comment_id=123)
    deleted = report_comment(comment_id=124)
    deleted['created_at'] = '2026-10-17T00:00:00Z'
    api.comments = [surviving, deleted]
    if imported:
        api.tree['tree'] = [
            {'type': 'blob', 'path': f'models/test/recipes/test/results/forge-{RUN}-aiperf/result.json'}]
    original = check.publish_check(REPOSITORY, 34, action_enabled=action_enabled)
    old_id = original['check_run_id']
    assert api.by_id[old_id]['details_url'] == deleted['html_url']

    api.comments = [surviving]
    refreshed = check.publish_check(REPOSITORY, 34, action_enabled=action_enabled)
    again = check.publish_check(REPOSITORY, 34, action_enabled=action_enabled)
    assert not again['published'] and again['check_run_id'] == refreshed['check_run_id']
    if action_enabled:
        assert not refreshed['published'] and refreshed['check_run_id'] == old_id
    else:
        assert refreshed['published'] and refreshed['check_run_id'] != old_id
        fresh = api.by_id[refreshed['check_run_id']]
        assert fresh['details_url'] == surviving['html_url']
        assert 'issue comment #123' in fresh['output']['summary']
        assert 'issue comment #124' not in fresh['output']['summary']
    assert api.by_id[old_id]['details_url'] == deleted['html_url']
    assert all(method == 'POST' for method, _ in api.mutations())


def test_already_imported_evidence_keeps_the_action_for_a_deliberate_reimport(api):
    api.tree = {'sha': HEAD, 'truncated': False, 'tree': [
        {'type': 'blob', 'path': f'models/test/recipes/test/results/forge-{RUN}-aiperf/result.json'}]}
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert result['state'] == 'imported'
    body = published(api)[0]
    assert body['conclusion'] == 'success'
    assert check.action_ready(Api.read_check(body))
    assert body['actions'][0]['identifier'] == check.ACTION_IDENTIFIER
    assert body['external_id'] == check.external_id(
        REPOSITORY, 34, HEAD, f'imported.{RUN}.{WORKSPACE}')
    assert 'already contains' in body['output']['summary']
    assert 'makes no commit when the evidence matches' in body['output']['summary']


def test_a_bare_result_directory_is_not_treated_as_imported(api):
    api.tree = {'sha': HEAD, 'truncated': False, 'tree': [
        {'type': 'blob', 'path': f'models/test/recipes/test/results/forge-{RUN}-aiperf/notes.txt'},
        {'type': 'blob', 'path': f'models/test/recipes/test/results/forge-{RUN}-aiperf/run.yaml'}]}
    assert check.publish_check(REPOSITORY, 34)['state'] == 'available'


@pytest.mark.parametrize('enabled', [True, False])
def test_imported_success_readiness_and_cli_click(api, enabled):
    api.tree['tree'] = [
        {'path': f'models/test/recipes/test/results/forge-{RUN}-aiperf/result.json'}]
    first = check.publish_check(REPOSITORY, 34, action_enabled=enabled)
    check_id = first['check_run_id']
    live = Api.read_check(api.by_id[check_id])
    assert live['conclusion'] == 'success'
    assert check.action_ready(live) is enabled
    assert not check.publish_check(REPOSITORY, 34, action_enabled=enabled)['published']
    result = check.handle_event(payload_for(external_id=live['external_id'], check_id=check_id))
    assert result['status'] == ('dispatched' if enabled else 'already_importing')
    assert bool(api.dispatches) is enabled


def test_imported_readiness_toggles_create_immutable_green_publications(api):
    api.tree['tree'] = [
        {'path': f'models/test/recipes/test/results/forge-{RUN}-aiperf/result.json'}]
    ids = []
    for enabled in (False, True, False, True):
        result = check.publish_check(REPOSITORY, 34, action_enabled=enabled)
        assert result['published']
        ids.append(result['check_run_id'])
        live = api.by_id[ids[-1]]
        assert live['conclusion'] == 'success'
        assert check.action_ready(Api.read_check(live)) is enabled
        assert (check.latest_action_check(api.checks[HEAD], live['external_id']) is not None) is enabled
    assert len(set(ids)) == 4
    assert not patched(api)


@pytest.mark.parametrize('path', [
    '.github/workflows/ci.yml', 'tools/validate.py', 'docs/forge-import-check.md',
])
def test_no_recipe_target_is_skipped_only_with_complete_live_files(api, path):
    api.comments = []
    api.files = [{'filename': path, 'status': 'modified'}]
    result = check.publish_check(REPOSITORY, 34)
    assert result['state'] == 'not_applicable'
    assert published(api)[-1]['conclusion'] == 'skipped'
    assert 'actions' not in published(api)[-1]


@pytest.mark.parametrize('files,count', [
    ([{'filename': 'models/test/recipes/test/raw-manifest/deploy.yaml'}], 1),
    ([{'filename': 'models/test/recipes/test/results/run.json'}], 1),
    ([{'filename': 'models/test/model.yaml'}], 1),
    ([{'filename': 'hardware-profiles/gpu.yaml'}], 1),
    ([{'filename': 'docs/moved.yaml', 'status': 'renamed',
       'previous_filename': 'models/test/recipes/test/recipe.yaml'}], 1),
    ([{'filename': 'docs/moved.yaml', 'status': 'renamed'}], 1),
    ([{'filename': 'docs/a.md'}], 2),
    ([{'filename': 'docs/a.md'}] * 2, 2),
    ([], 0),
    ([], None),
    ([{'filename': 'docs/a.md'}], 3000),
    ([{}], 1),
])
def test_recipe_edits_and_incomplete_files_remain_no_run_yet(api, files, count):
    api.comments, api.files, api.pr['changed_files'] = [], files, count
    assert check.publish_check(REPOSITORY, 34)['state'] == 'unavailable'
    assert published(api)[-1]['conclusion'] == 'neutral'


def test_changed_files_head_race_fails_closed(api, monkeypatch):
    api.comments = []
    api.files = [{'filename': 'docs/a.md'}]
    def racing(method, endpoint, payload=None, paginate=False):
        result = api(method, endpoint, payload, paginate)
        if '/files?' in endpoint:
            api.pr['head']['sha'] = 'b' * 40
        return result
    monkeypatch.setattr(check, 'github', racing)
    assert check.discover(REPOSITORY, 34)['state'] == 'unavailable'


@pytest.mark.parametrize('imported', [True, False])
def test_trusted_report_wins_over_no_recipe_target_classification(api, imported):
    api.files = [{'filename': '.github/workflows/ci.yml'}]
    if imported:
        api.tree['tree'] = [
            {'path': f'models/test/recipes/test/results/forge-{RUN}-aiperf/result.json'}]
    assert check.discover(REPOSITORY, 34)['state'] == ('imported' if imported else 'available')
    assert not any('/files?' in endpoint for _, endpoint, _ in api.calls)


def test_pagination_covers_recipe_edit_beyond_first_page(api):
    api.comments = []
    api.files = [{'filename': f'docs/{i}.md'} for i in range(100)]
    api.files.append({'filename': 'models/test/recipes/test/config/patch.yaml'})
    api.pr['changed_files'] = 101
    assert check.discover(REPOSITORY, 34)['state'] == 'unavailable'


@pytest.mark.parametrize('last_path,max_pages,expected', [
    ('docs/last.md', 2, True),
    ('models/test/recipes/test/raw-manifest/input.yaml', 2, False),
    ('docs/last.md', 1, None),
])
def test_live_file_pagination_transport_fails_closed(api, monkeypatch, last_path, max_pages, expected):
    from forge_import_webhook.github_app import GitHubApi

    api.pr['changed_files'] = 101
    snapshot = check.pr_snapshot(REPOSITORY, 34)
    calls = []
    def transport(method, url, headers, body, timeout):
        calls.append(url)
        assert method == 'GET'
        if '/files?' not in url:
            return 200, {}, json.dumps(api.pr).encode()
        if 'page=2' in url:
            return 200, {}, json.dumps([{'filename': last_path}]).encode()
        files = [{'filename': f'docs/{i}.md'} for i in range(100)]
        return 200, {'Link': f'<{url}&page=2>; rel="next"'}, json.dumps(files).encode()
    client = GitHubApi('fake-token', transport=transport, max_pages=max_pages)
    monkeypatch.setattr(check, 'github', client.request)
    if expected is None:
        with pytest.raises(TransientError, match='too large to page completely'):
            check.no_recipe_target(REPOSITORY, snapshot)
    else:
        assert check.no_recipe_target(REPOSITORY, snapshot) is expected
        assert any('&page=2' in url for url in calls)


@pytest.mark.parametrize('tag,attempt,title,conclusion', [
    (f'imported.{RUN}.{WORKSPACE}', ATTEMPT, check.IMPORTED_ACTION_TITLE, 'success'),
    (f'{RUN}.{WORKSPACE}', None, check.IMPORTED_ACTION_TITLE, 'success'),
    (f'imported.{RUN}.{WORKSPACE}', None, 'Evidence imported', 'success'),
    (f'imported.{RUN}.{WORKSPACE}', None, check.IMPORTED_ACTION_TITLE, 'neutral'),
])
def test_success_outcomes_and_consumed_checks_never_authorize_action(tag, attempt, title, conclusion):
    value = existing_check(check.external_id(REPOSITORY, 34, HEAD, tag, attempt),
                           conclusion=conclusion, output={'title': title})
    assert not check.action_ready(value)
    assert check.latest_action_check([value], value['external_id']) is None


def test_truncated_tree_stays_available(api):
    api.tree = {'sha': HEAD, 'truncated': True, 'tree': []}
    assert check.publish_check(REPOSITORY, 34)['state'] == 'available'


def test_import_transition_publishes_a_fresh_action_check(api):
    old = existing_check(pinned_external_id(), conclusion='action_required')
    api.checks[HEAD] = [old]
    api.tree = {'sha': HEAD, 'truncated': False, 'tree': [
        {'type': 'blob', 'path': f'models/test/recipes/test/results/forge-{RUN}-guidellm/result.json'}]}
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert result['state'] == 'imported'
    assert result['published'] is True and result['check_run_id'] != CHECK_ID
    body = published(api)[0]
    assert body['external_id'] == check.external_id(
        REPOSITORY, 34, HEAD, f'imported.{RUN}.{WORKSPACE}')
    # The published action check is immutable: the old action is not rewritten.
    assert api.mutations() == [('POST', f'repos/{REPOSITORY}/check-runs')]
    assert api.by_id[CHECK_ID]['external_id'] == pinned_external_id()
    assert api.by_id[CHECK_ID]['conclusion'] == 'action_required'


def test_repeat_publish_is_a_no_op(api):
    api.checks[HEAD] = [existing_check(pinned_external_id(), conclusion='action_required')]
    # The REST check-run response does not promise the write-only actions field.
    api.checks[HEAD][0].pop('actions', None)
    result = check.publish_check(REPOSITORY, 34)
    assert result['published'] is False
    assert result['check_run_id'] == CHECK_ID
    assert api.mutations() == []


def test_floor_aware_publication_replaces_only_an_equivalent_check_below_the_floor(api):
    original = existing_check(pinned_external_id(), conclusion='action_required')
    api.checks[HEAD] = [original]
    minimum = CHECK_ID + 1

    repaired = check.publish_check(REPOSITORY, 34, minimum_check_id=minimum)
    assert repaired['published'] is True and repaired['check_run_id'] == minimum
    reused = check.publish_check(REPOSITORY, 34, minimum_check_id=minimum)
    assert reused['published'] is False and reused['check_run_id'] == minimum
    assert api.by_id[CHECK_ID] == original
    assert api.mutations() == [('POST', f'repos/{REPOSITORY}/check-runs')]


def test_refresh_creates_a_new_selection_check_without_mutating_the_old_one(api):
    api.checks[HEAD] = [existing_check(check.external_id(
        REPOSITORY, 34, HEAD, f'{OTHER_RUN}.{WORKSPACE}'), conclusion='action_required')]
    result = check.publish_check(REPOSITORY, 34)
    created = published(api)[0]
    assert created['external_id'] == pinned_external_id()
    assert result['check_run_id'] != CHECK_ID
    assert api.mutations() == [('POST', f'repos/{REPOSITORY}/check-runs')]
    assert api.by_id[CHECK_ID]['external_id'] == check.external_id(
        REPOSITORY, 34, HEAD, f'{OTHER_RUN}.{WORKSPACE}')


def test_publisher_never_overwrites_a_claim_made_after_its_snapshot(api):
    old = existing_check(pinned_external_id(), conclusion='action_required')
    api.checks[HEAD] = [old]
    api.by_id[CHECK_ID] = copy.deepcopy(old)

    def claim_after_snapshot():
        api.by_id[CHECK_ID].update({'status': 'in_progress',
                                    'external_id': attempted_external_id()})

    api.on_checks = claim_after_snapshot
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    # The publisher saw an actionable check and wrote nothing. A click that
    # claimed it in between is untouched, so no second dispatch is unlocked.
    assert api.mutations() == []
    assert result['check_run_id'] == CHECK_ID
    assert api.by_id[CHECK_ID]['status'] == 'in_progress'
    assert api.by_id[CHECK_ID]['external_id'] == attempted_external_id()
    api.on_checks = None
    assert check.publish_check(REPOSITORY, 34)['state'] == 'importing'
    assert api.by_id[CHECK_ID]['external_id'] == attempted_external_id()


def test_publisher_does_not_clobber_a_claim_when_the_selection_changes(api):
    new = report_comment(comment_id=124, run_id=OTHER_RUN)
    new['created_at'] = '2026-10-17T00:00:00Z'
    api.comments = [report_comment(), new]
    old = existing_check(check.external_id(REPOSITORY, 34, HEAD, f'{RUN}.{WORKSPACE}'),
                         conclusion='action_required')
    api.checks[HEAD] = [old]
    api.by_id[CHECK_ID] = copy.deepcopy(old)

    def claim_after_snapshot():
        api.by_id[CHECK_ID].update({'status': 'in_progress',
                                    'external_id': attempted_external_id(attempt=OTHER_ATTEMPT)})

    api.on_checks = claim_after_snapshot
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert result['published'] is True and result['check_run_id'] != CHECK_ID
    assert api.by_id[CHECK_ID]['status'] == 'in_progress'
    assert api.by_id[CHECK_ID]['external_id'] == attempted_external_id(attempt=OTHER_ATTEMPT)
    assert api.mutations() == [('POST', f'repos/{REPOSITORY}/check-runs')]


def test_published_outcome_gets_a_fresh_action_check_for_a_reimport(api):
    old = existing_check(pinned_external_id(), conclusion='action_required', check_id=CHECK_ID - 1)
    outcome = existing_check(attempted_external_id(), conclusion='success')
    api.checks[HEAD] = [old, outcome]
    assert check.latest_action_check(api.checks[HEAD], pinned_external_id()) is None
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert result['published'] is True and result['check_run_id'] != CHECK_ID
    fresh = api.by_id[result['check_run_id']]
    assert fresh['conclusion'] == 'action_required'
    assert fresh['external_id'] == pinned_external_id()
    # The old success and its button-less summary are preserved.
    assert api.by_id[CHECK_ID]['conclusion'] == 'success'
    assert api.by_id[CHECK_ID]['external_id'] == attempted_external_id()
    assert api.mutations() == [('POST', f'repos/{REPOSITORY}/check-runs')]


def test_completed_import_gets_a_fresh_imported_action_check(api):
    old = existing_check(attempted_external_id(), conclusion='success',
                         output={'title': 'Evidence imported', 'summary': 'done'})
    api.checks[HEAD] = [old]
    api.tree = {'sha': HEAD, 'truncated': False, 'tree': [
        {'type': 'blob', 'path': f'models/test/recipes/test/results/forge-{RUN}-guidellm/result.json'}]}
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert result['state'] == 'imported'
    assert result['published'] is True and result['check_run_id'] != CHECK_ID
    fresh = api.by_id[result['check_run_id']]
    assert fresh['conclusion'] == 'success'
    assert fresh['external_id'] == check.external_id(
        REPOSITORY, 34, HEAD, f'imported.{RUN}.{WORKSPACE}')
    # The successful import outcome and its click identity are preserved.
    assert api.by_id[CHECK_ID]['conclusion'] == 'success'
    assert api.by_id[CHECK_ID]['external_id'] == attempted_external_id()
    assert patched(api) == []


def test_retryable_failure_outcome_gets_a_fresh_action_check(api):
    old = existing_check(attempted_external_id(), conclusion='failure')
    api.checks[HEAD] = [old]
    result = check.publish_check(REPOSITORY, 34, action_enabled=True)
    assert result['published'] is True and result['check_run_id'] != CHECK_ID
    assert api.by_id[result['check_run_id']]['conclusion'] == 'action_required'
    assert api.by_id[CHECK_ID]['conclusion'] == 'failure'


def test_refresh_does_not_clobber_an_in_progress_import(api):
    api.checks[HEAD] = [existing_check(pinned_external_id(), status='in_progress')]
    result = check.publish_check(REPOSITORY, 34)
    assert result == {'published': False, 'state': 'importing', 'check_run_id': CHECK_ID}
    assert api.mutations() == []


@pytest.mark.parametrize('pr_value,expected', [
    (pr(state='closed'), 'closed'),
    (pr(merged_at='2026-10-30T00:00:00Z'), 'closed'),
    (pr(head_repo={'full_name': 'contributor/inference-playbooks'}), 'fork'),
])
def test_ineligible_prs_never_publish(api, pr_value, expected):
    api.pr = pr_value
    assert check.publish_check(REPOSITORY, 34) == {'published': False, 'state': expected}
    assert api.mutations() == []


def test_dispatch_preserves_the_clicking_maintainer(api, monkeypatch):
    api.by_id[CHECK_ID] = existing_check(pinned_external_id(), conclusion='action_required')
    result = check.handle_event(payload_for(), delivery='delivery-guid')
    assert result['status'] == 'dispatched'
    assert result['requester'] == 'maintainer'
    assert result['comment_id'] == 123
    assert len(api.dispatches) == 1
    inputs = api.dispatches[0]['inputs']
    assert api.dispatches[0]['ref'] == 'main'
    assert inputs['pr_number'] == '34'
    assert inputs['report_comment_id'] == '123'
    assert inputs['check_run_id'] == str(CHECK_ID + 1)
    claims = check.verify_attestation(inputs['import_attestation'], 'dispatch-secret', {
        'repository': REPOSITORY, 'pr_number': 34, 'comment_id': 123,
        'check_run_id': CHECK_ID + 1, 'attempt_id': inputs['attempt_id'],
        'dispatcher': f'{SLUG}[bot]'})
    assert claims['requester'] == 'maintainer'
    assert claims['run_id'] == RUN
    assert claims['delivery'] == 'delivery-guid'
    assert re.fullmatch(check.ATTEMPT_ID, inputs['attempt_id'])
    assert api.by_id[CHECK_ID + 1]['external_id'] == attempted_external_id(
        attempt=inputs['attempt_id'])
    marks = [index for index, (method, endpoint, _) in enumerate(api.calls)
             if method == 'PATCH' and endpoint.endswith(f'/check-runs/{CHECK_ID}')]
    assert marks and marks[0] < len(api.calls) - 1
    assert api.by_id[CHECK_ID + 1]['status'] == 'in_progress'
    assert api.by_id[CHECK_ID]['conclusion'] == 'neutral'
    assert api.by_id[CHECK_ID]['actions'] == []


def test_dispatch_failure_restores_a_retryable_check(api):
    api.by_id[CHECK_ID] = existing_check(pinned_external_id(), conclusion='action_required')
    api.dispatch_error = subprocess.CalledProcessError(1, ['gh', 'api'])
    result = check.handle_event(payload_for())
    assert result['status'] == 'dispatch_failed' and result['http_status'] == 502
    body = api.by_id[CHECK_ID + 1]
    assert body['conclusion'] == 'action_required'
    assert body['actions'][0]['identifier'] == check.ACTION_IDENTIFIER
    assert body['external_id'] == pinned_external_id()
    assert 'could not be dispatched' in body['output']['summary']


def test_a_retry_click_dispatches_after_a_failed_dispatch(api):
    api.by_id[CHECK_ID] = existing_check(pinned_external_id(), conclusion='action_required')
    api.dispatch_error = subprocess.CalledProcessError(1, ['gh', 'api'])
    assert check.handle_event(payload_for(), delivery='delivery-failed')['status'] == 'dispatch_failed'
    # The restore PATCH completes the check; GitHub would allow the next click.
    assert api.by_id[CHECK_ID]['status'] == 'completed'
    api.dispatch_error = None
    payload = payload_for()
    payload['check_run']['id'] = CHECK_ID + 1
    result = check.handle_event(payload, delivery='delivery-retry')
    assert result['status'] == 'dispatched'
    assert len(api.dispatches) == 1


def test_a_click_for_the_other_workspace_is_rejected_as_stale(api):
    api.by_id[CHECK_ID] = existing_check(pinned_external_id())
    result = check.handle_event(payload_for(external_id=check.external_id(
        REPOSITORY, 34, HEAD, f'{RUN}.other-workspace')))
    assert result['status'] == 'stale_selection'
    assert api.dispatches == []


def test_refresh_never_supersedes_another_prs_check(api):
    other = check.external_id(REPOSITORY, 35, HEAD, f'{OTHER_RUN}.{WORKSPACE}')
    api.checks[HEAD] = [existing_check(pinned_external_id()),
                        existing_check(other, check_id=CHECK_ID + 5)]
    check.publish_check(REPOSITORY, 34)
    superseded = [payload for method, endpoint, payload in api.calls
                  if method == 'PATCH' and endpoint.endswith(f'/check-runs/{CHECK_ID + 5}')]
    assert superseded == []


@pytest.mark.parametrize('change', ['action', 'identifier', 'name', 'slug', 'status', 'repo',
                                    'pulls', 'head-check', 'head-pull', 'external-repo',
                                    'external-number', 'external-head', 'external-none'])
def test_invalid_events_are_rejected_before_any_side_effect(api, change):
    payload = payload_for()
    if change == 'action':
        payload['action'] = 'completed'
    elif change == 'identifier':
        payload['requested_action']['identifier'] = 'other'
    elif change == 'name':
        payload['check_run']['name'] = 'Other check'
    elif change == 'slug':
        payload['check_run']['app']['slug'] = 'impostor'
    elif change == 'status':
        payload['check_run']['status'] = 'in_progress'
    elif change == 'repo':
        payload['repository']['full_name'] = 'other/repository'
    elif change == 'pulls':
        payload['check_run']['pull_requests'] = []
    elif change == 'head-check':
        payload['check_run']['head_sha'] = 'b' * 40
    elif change == 'head-pull':
        payload['check_run']['pull_requests'][0]['head']['sha'] = 'b' * 40
    elif change == 'external-repo':
        payload['check_run']['external_id'] = check.external_id('other/repository', 34, HEAD, f'{RUN}.{WORKSPACE}')
    elif change == 'external-number':
        payload['check_run']['external_id'] = check.external_id(REPOSITORY, 35, HEAD, f'{RUN}.{WORKSPACE}')
    elif change == 'external-head':
        payload['check_run']['external_id'] = check.external_id(REPOSITORY, 34, 'b' * 40, f'{RUN}.{WORKSPACE}')
    else:
        payload['check_run']['external_id'] = check.external_id(REPOSITORY, 34, HEAD, 'none')
    result = check.handle_event(payload)
    assert result['status'] == 'rejected' and result['http_status'] == 400
    assert api.mutations() == [] and api.dispatches == []


@pytest.mark.parametrize('sender,permission', [('maintainer', 'read'), ('ghost', 'write'),
                                               ('stranger', None)])
def test_authorization_is_checked_server_side(api, sender, permission):
    api.by_id[CHECK_ID] = existing_check(pinned_external_id())
    if permission is None:
        api.permissions.pop('maintainer')
    else:
        api.permissions['maintainer'] = permission
    result = check.handle_event(payload_for(sender=sender))
    assert result['status'] == 'forbidden' and result['http_status'] == 403
    assert api.dispatches == [] and api.mutations() == []


def test_stale_head_refreshes_without_importing(api):
    api.by_id[CHECK_ID] = existing_check(pinned_external_id())
    api.pr = pr(head='b' * 40)
    api.checks['b' * 40] = []
    result = check.handle_event(payload_for())
    assert result['status'] == 'stale_head' and result['http_status'] == 409
    assert result['refreshed']['head_sha'] == 'b' * 40
    assert api.dispatches == []
    assert any(payload and payload.get('head_sha') == 'b' * 40 for payload in published(api))


def test_changed_selection_refreshes_instead_of_switching(api):
    api.by_id[CHECK_ID] = existing_check(check.external_id(REPOSITORY, 34, HEAD, f'{OTHER_RUN}.{WORKSPACE}'))
    result = check.handle_event(payload_for(external_id=(
        check.external_id(REPOSITORY, 34, HEAD, f'{OTHER_RUN}.{WORKSPACE}'))))
    assert result['status'] == 'stale_selection' and result['http_status'] == 409
    assert result['refreshed']['state'] == 'available'
    assert api.dispatches == []
    assert published(api)[0]['external_id'] == pinned_external_id()


def test_duplicate_report_for_the_same_run_is_not_a_new_selection(api):
    duplicate = report_comment(comment_id=124)
    duplicate['created_at'] = '2026-10-17T00:00:00Z'
    api.comments = [report_comment(comment_id=123), duplicate]
    api.by_id[CHECK_ID] = existing_check(pinned_external_id(), conclusion='action_required')
    result = check.handle_event(payload_for())
    assert result['status'] == 'dispatched'
    assert result['comment_id'] == 124
    assert api.dispatches[0]['inputs']['report_comment_id'] == '124'


def test_duplicate_delivery_is_idempotent(api):
    api.by_id[CHECK_ID] = existing_check(pinned_external_id(), status='in_progress')
    result = check.handle_event(payload_for())
    assert result['status'] == 'already_importing' and result['http_status'] == 202
    assert api.dispatches == [] and api.mutations() == []


def test_closed_pr_rejects_the_click(api):
    api.pr = pr(state='closed')
    result = check.handle_event(payload_for())
    assert result['status'] == 'closed' and result['http_status'] == 404
    assert api.dispatches == [] and api.mutations() == []


def test_check_run_from_another_selection_is_refused(api):
    api.by_id[CHECK_ID] = existing_check(check.external_id(REPOSITORY, 34, HEAD, f'{OTHER_RUN}.{WORKSPACE}'))
    result = check.handle_event(payload_for())
    assert result['status'] == 'stale_check' and result['http_status'] == 409
    assert api.dispatches == []


def claims():
    return {'version': 1, 'repository': REPOSITORY, 'pr_number': 34, 'comment_id': 123,
            'run_id': RUN, 'workspace': WORKSPACE, 'head_sha': HEAD,
            'check_run_id': CHECK_ID, 'attempt_id': ATTEMPT, 'requester': 'maintainer',
            'dispatcher': f'{SLUG}[bot]', 'delivery': 'guid',
            'issued_at': int(check.utcnow().timestamp()),
            'expires_at': int(check.utcnow().timestamp()) + 600}


def test_webhook_signature_is_verified_over_the_raw_body():
    import hashlib
    import hmac

    body = json.dumps(payload_for()).encode()
    signature = 'sha256=' + hmac.new(b'webhook-secret', body, hashlib.sha256).hexdigest()
    check.verify_webhook(body, signature, 'webhook-secret')
    for candidate, secret in [(signature, ''), ('', 'webhook-secret'),
                              ('sha1=abc', 'webhook-secret'), (signature, 'other')]:
        with pytest.raises(ValueError):
            check.verify_webhook(body, candidate, secret)
    with pytest.raises(ValueError):
        check.verify_webhook(body + b' ', signature, 'webhook-secret')


def test_verify_dispatch_exports_the_authenticated_selection(tmp_path, monkeypatch):
    output = tmp_path / 'github-output'
    monkeypatch.setenv('FORGE_IMPORT_DISPATCH_SECRET', 'secret')
    monkeypatch.setattr(check.sys, 'argv', [
        'forge_import_check.py', 'verify-dispatch',
        '--attestation', check.attest(claims(), 'secret'),
        '--repository', REPOSITORY, '--pr-number', '34', '--comment-id', '123',
        '--check-run-id', str(CHECK_ID), '--attempt-id', ATTEMPT,
        '--dispatcher', f'{SLUG}[bot]',
        '--github-output', str(output)])
    assert check.main() == 0
    assert output.read_text().splitlines() == [
        'actor=maintainer', f'repository={REPOSITORY}', 'pr_number=34',
        f'check_run_id={CHECK_ID}', f'head_sha={HEAD}', f'run_id={RUN}',
        f'workspace={WORKSPACE}', f'attempt_id={ATTEMPT}']


def test_verify_dispatch_never_exports_an_unbounded_claim(tmp_path, monkeypatch):
    output = tmp_path / 'github-output'
    value = claims()
    value['workspace'] = 'forge-sandbox\nactor=attacker'
    monkeypatch.setenv('FORGE_IMPORT_DISPATCH_SECRET', 'secret')
    monkeypatch.setattr(check.sys, 'argv', [
        'forge_import_check.py', 'verify-dispatch',
        '--attestation', check.attest(value, 'secret'),
        '--repository', REPOSITORY, '--pr-number', '34', '--comment-id', '123',
        '--check-run-id', str(CHECK_ID), '--attempt-id', ATTEMPT,
        '--dispatcher', f'{SLUG}[bot]',
        '--github-output', str(output)])
    with pytest.raises(ValueError, match='workspace claim'):
        check.main()
    assert not output.exists()


def test_attestation_roundtrip_and_binding():
    token = check.attest(claims(), 'secret')
    expected = {'repository': REPOSITORY, 'pr_number': 34, 'comment_id': 123,
                'check_run_id': CHECK_ID, 'dispatcher': f'{SLUG}[bot]'}
    assert check.verify_attestation(token, 'secret', expected)['requester'] == 'maintainer'


@pytest.mark.parametrize('change', ['secret', 'tamper', 'expired', 'future', 'long',
                                    'dispatcher', 'check', 'repository', 'extra', 'head',
                                    'run', 'workspace', 'attempt', 'number'])
def test_attestation_rejects_invalid_claims(change):
    value = claims()
    secret = 'secret'
    if change == 'secret':
        secret = 'other'
    elif change == 'expired':
        value['expires_at'] = int(check.utcnow().timestamp()) - 1
    elif change == 'future':
        value['issued_at'] = int(check.utcnow().timestamp()) + 3600
        value['expires_at'] = value['issued_at'] + 600
    elif change == 'long':
        value['expires_at'] = value['issued_at'] + 2 * check.MAX_ATTESTATION_AGE
    elif change == 'dispatcher':
        value['dispatcher'] = 'someone[bot]'
    elif change == 'check':
        value['check_run_id'] = CHECK_ID + 1
    elif change == 'repository':
        value['repository'] = 'other/repository'
    elif change == 'extra':
        value['unexpected'] = True
    elif change == 'head':
        value['head_sha'] = 'not-a-sha'
    elif change == 'run':
        value['run_id'] = 'z' * 32
    elif change == 'workspace':
        value['workspace'] = 'forge-sandbox\nactor=attacker'
    elif change == 'attempt':
        value['attempt_id'] = 'not-an-attempt'
    elif change == 'number':
        value['pr_number'] = 0
    token = check.attest(value, 'secret')
    if change == 'tamper':
        body, signature = token.split('.')
        token = body[:-2] + ('AA' if body[-2:] != 'AA' else 'BB') + '.' + signature
    with pytest.raises(ValueError):
        check.verify_attestation(token, secret, {
            'repository': REPOSITORY, 'pr_number': 34, 'comment_id': 123,
            'check_run_id': CHECK_ID, 'dispatcher': f'{SLUG}[bot]'})


def plan(mode='publish', head=HEAD, run=RUN):
    return {'version': 1, 'mode': mode, 'repository': REPOSITORY, 'pr_number': 34,
            'run_id': run, 'tested_revision': 'c' * 40,
            'head_sha': head, 'workspace': WORKSPACE}


def target(**changes):
    return {'repository': REPOSITORY, 'pr_number': 34, 'check_run_id': CHECK_ID,
            'head_sha': HEAD, 'run_id': RUN, 'workspace': WORKSPACE,
            'attempt_id': ATTEMPT, **changes}


@pytest.fixture
def reporting(api):
    api.by_id[CHECK_ID] = existing_check(attempted_external_id())
    return api


def test_successful_publication_reports_commit_and_workflow(reporting):
    summary = '## Forge evidence\n\nPublished evidence commit: https://github.com/example/commit/abc\n'
    result = check.report_outcome(target(), plan(), summary,
                                  'https://github.com/example/actions/runs/1', 'success', 'success', 'success')
    assert result['conclusion'] == 'success'
    body = reporting.by_id[CHECK_ID]
    assert body['conclusion'] == 'success'
    assert 'actions' not in body
    assert 'https://github.com/example/commit/abc' in body['output']['summary']
    assert 'actions/runs/1' in body['output']['summary']
    assert 'c' * 40 in body['output']['summary']


@pytest.mark.parametrize('mode,publish,signature,expected', [
    ('unchanged', 'skipped', 'success', 'neutral'),
    ('unchanged', 'skipped', 'failure', 'failure'),
    ('patch', 'skipped', 'skipped', 'neutral'),
    ('publish', 'failure', 'skipped', 'failure'),
    ('publish', 'success', 'failure', 'failure'),
])
def test_outcome_mapping(reporting, mode, publish, signature, expected):
    result = check.report_outcome(target(), plan(mode), 'summary',
                                  'https://github.com/example/actions/runs/1', 'success', publish, signature)
    assert result['conclusion'] == expected


def test_prepare_failure_reports_failure_with_diagnostics(reporting):
    result = check.report_outcome(target(), None,
                                  'Evidence prepare failed: ValueError: tested recipe SHA is not in this PR head history',
                                  'https://github.com/example/actions/runs/1', 'failure', 'skipped', 'skipped')
    assert result['conclusion'] == 'failure'
    body = reporting.by_id[CHECK_ID]
    assert 'not in this PR head history' in body['output']['summary']
    assert 'actionable cause' in body['output']['summary']


def test_report_uses_the_original_check_not_the_live_pr_head(reporting):
    reporting.pr['head']['sha'] = 'e' * 40
    result = check.report_outcome(target(), None, 'Evidence prepare failed: denied',
                                  'url', 'failure', 'skipped', 'skipped')
    assert result['conclusion'] == 'failure'
    assert not any(endpoint.endswith('/pulls/34') for _, endpoint, _ in reporting.calls)


def test_report_refuses_a_check_on_another_head(reporting):
    with pytest.raises(ValueError, match='different PR head'):
        check.report_outcome(target(), plan(head='b' * 40), '', 'url',
                             'success', 'publish', 'success')


def test_report_refuses_another_apps_check(reporting):
    reporting.by_id[CHECK_ID]['app'] = {'slug': 'impostor'}
    with pytest.raises(ValueError, match='another app'):
        check.report_outcome(target(), plan(), '', 'url', 'success', 'publish', 'success')


def test_report_refuses_a_retired_check(reporting):
    reporting.by_id[CHECK_ID]['output'] = {'title': 'Superseded',
                                           'summary': 'use the newer check'}
    with pytest.raises(ValueError, match='retired'):
        check.report_outcome(target(), plan(), '', 'url', 'success', 'publish', 'success')
    assert reporting.mutations() == []


@pytest.mark.parametrize('value', [None, {}, {'repository': REPOSITORY}])
def test_report_requires_a_complete_authenticated_target(reporting, value):
    with pytest.raises(ValueError, match='authenticated outcome target'):
        check.report_outcome(value, None, '', 'url', 'failure', 'skipped', 'skipped')
    assert reporting.mutations() == []


@pytest.mark.parametrize('change', ['repository', 'number', 'head', 'run', 'workspace',
                                    'attempt', 'external'])
def test_report_refuses_a_target_that_does_not_match_the_live_check(reporting, change):
    live = reporting.by_id[CHECK_ID]
    if change == 'external':
        live['external_id'] = None
    elif change == 'repository':
        live['external_id'] = check.external_id('other/repository', 34, HEAD, f'{RUN}.{WORKSPACE}')
    elif change == 'number':
        live['external_id'] = check.external_id(REPOSITORY, 35, HEAD, f'{RUN}.{WORKSPACE}')
    elif change == 'head':
        live['external_id'] = pinned_external_id(head='b' * 40)
    elif change == 'run':
        live['external_id'] = pinned_external_id(tag=f'{OTHER_RUN}.{WORKSPACE}')
    elif change == 'workspace':
        live['external_id'] = pinned_external_id(tag=f'{RUN}.forge-inference-playbooks')
    elif change == 'attempt':
        live['external_id'] = attempted_external_id(attempt='b' * 16)
    with pytest.raises(ValueError):
        check.report_outcome(target(), None, '', 'url', 'failure', 'skipped', 'skipped')
    assert reporting.mutations() == []


def test_report_refuses_a_plan_for_another_selection(reporting):
    with pytest.raises(ValueError, match='authenticated import target'):
        check.report_outcome(target(), plan(run=OTHER_RUN), '', 'url',
                             'success', 'success', 'success')
    assert reporting.mutations() == []


def test_paginated_check_run_listing_flattens_pages(monkeypatch):
    monkeypatch.setenv('FORGE_INGEST_APP_SLUG', SLUG)
    calls = []

    def run(command, input=None, capture_output=True, text=True, **kwargs):
        calls.append(command)
        payload = [
            {'total_count': 2, 'check_runs': [
                {'id': 1, 'name': check.CHECK_NAME, 'app': {'slug': SLUG}},
                {'id': 2, 'name': 'other check', 'app': {'slug': SLUG}}]},
            {'total_count': 1, 'check_runs': [
                {'id': 3, 'name': check.CHECK_NAME, 'app': {'slug': SLUG}}]},
        ]
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), '')

    monkeypatch.setattr(check.subprocess, 'run', run)
    checks = check.published_checks(REPOSITORY, HEAD)
    assert [item['id'] for item in checks] == [1, 3]
    assert '--paginate' in calls[0] and '--slurp' in calls[0]
    assert any('check_name=Forge%20evidence' in part for part in calls[0])


def test_external_id_roundtrip_and_rejection():
    value = check.external_id(REPOSITORY, 34, HEAD, f'{RUN}.{WORKSPACE}')
    parsed = check.parse_external_id(value)
    assert parsed['run_id'] == RUN and parsed['workspace'] == WORKSPACE
    assert parsed['attempt'] is None
    owned = check.external_id(REPOSITORY, 34, HEAD, f'{RUN}.{WORKSPACE}', ATTEMPT)
    assert check.parse_external_id(owned)['attempt'] == ATTEMPT
    assert check.same_selection(value, owned)
    assert check.parse_external_id(check.external_id(REPOSITORY, 34, HEAD, 'none'))['run_id'] is None
    for invalid in ('', 'forge-import/v2:x/y:34:none:' + HEAD,
                    check.external_id(REPOSITORY, 34, HEAD, 'none') + 'x',
                    check.external_id(REPOSITORY, 34, HEAD, 'none') + ':not-an-attempt',
                    check.external_id(REPOSITORY, 0, HEAD, 'none')):
        assert check.parse_external_id(invalid) is None


@pytest.mark.parametrize('action_enabled', [False, True])
def test_publish_treats_an_attempt_owned_check_as_the_same_selection(api, action_enabled):
    api.checks[HEAD] = [existing_check(attempted_external_id(), status='in_progress')]
    result = check.publish_check(REPOSITORY, 34, action_enabled=action_enabled)
    assert result == {'published': False, 'state': 'importing', 'check_run_id': CHECK_ID}
    assert api.mutations() == []


def test_publish_preserves_a_completed_attempt_owned_check(api):
    api.checks[HEAD] = [existing_check(attempted_external_id(), status='completed',
                                       conclusion='success')]
    result = check.publish_check(REPOSITORY, 34)
    assert result['published'] is True
    assert result['check_run_id'] != CHECK_ID
    assert patched(api) == []
    assert api.by_id[CHECK_ID]['conclusion'] == 'success'
    assert api.by_id[CHECK_ID]['external_id'] == attempted_external_id()


def test_import_workflow_preserves_trust_and_reports_to_the_check():
    import yaml
    document = yaml.safe_load((ROOT / '.github/workflows/benchmark-import-pr.yml').read_text())
    events = document.get('on', document.get(True))
    assert set(events['workflow_dispatch']['inputs']) == {
        'pr_number', 'report_comment_id', 'check_run_id', 'attempt_id', 'import_attestation'}
    job = document['jobs']['import']
    assert job['if'] == "${{ github.ref == 'refs/heads/main' }}"
    assert job['environment'] == 'forge-evidence'
    steps = job['steps']
    requester = next(step for step in steps if step.get('id') == 'requester')
    prepare = next(step for step in steps if step.get('id') == 'prepare')
    authorize = next(step for step in steps if step.get('id') == 'authorize')
    assert "inputs.import_attestation != ''" in requester['if']
    assert 'inputs.check_run_id != 0' in requester['if']
    assert steps.index(requester) < steps.index(authorize) < steps.index(prepare)
    assert '--github-output "$GITHUB_OUTPUT"' in requester['run']
    assert '--admission-url "$ADMISSION_URL" --workflow-run-id "$RUN_ID"' in requester['run']
    assert requester['env']['ADMISSION_URL'] == '${{ vars.FORGE_IMPORT_ADMISSION_URL }}'
    assert requester['env']['RUN_ATTEMPT'] == '${{ github.run_attempt }}'
    assert '"$RUN_ATTEMPT" != "1"' in requester['run']
    assert 'collaborators/$ACTOR/permission' in authorize['run']
    assert prepare['env']['ACTOR'] == '${{ steps.requester.outputs.actor || github.triggering_actor }}'
    for name in ('head_sha', 'run_id', 'workspace'):
        assert prepare['env']['EXPECTED_' + name.upper()] == f'${{{{ steps.requester.outputs.{name} }}}}'
    for name in ('head-sha', 'run-id', 'workspace'):
        assert f'--expected-{name} "$EXPECTED_' in prepare['run']
    publish = next(step for step in steps if step.get('id') == 'publish')
    assert 'open_pr_evidence.py publish' in publish['run']
    assert 'MLFLOW_PASSWORD' not in publish['env'] and 'GH_TOKEN' in publish['env']
    signatures = next(step for step in steps if step.get('id') == 'signatures')
    report = next(step for step in steps if step.get('name', '').startswith('Report the outcome'))
    assert steps.index(report) > steps.index(signatures)
    assert report['if'] == ("${{ always() && steps.requester.outcome == 'success' "
                            "&& steps.check-token.outcome == 'success' }}")
    check_token = next(step for step in steps if step.get('id') == 'check-token')
    assert check_token['if'] == "${{ always() && steps.requester.outcome == 'success' }}"
    assert check_token['with']['permission-checks'] == 'write'
    assert 'forge_import_check.py report' in report['run']
    assert report['env']['REPOSITORY'] == '${{ steps.requester.outputs.repository }}'
    assert report['env']['PR_NUMBER'] == '${{ steps.requester.outputs.pr_number }}'
    assert report['env']['CHECK_RUN_ID'] == '${{ steps.requester.outputs.check_run_id }}'
    for name in ('head_sha', 'run_id', 'workspace', 'attempt_id'):
        assert report['env']['EXPECTED_' + name.upper()] == f'${{{{ steps.requester.outputs.{name} }}}}'
    for name in ('head-sha', 'run-id', 'workspace', 'attempt-id'):
        assert f'--expected-{name} "$EXPECTED_' in report['run']
    assert 'inputs.check_run_id' not in check_token['if'] + report['if']
    assert all('inputs.check_run_id' not in value for value in report['env'].values())
    summary = next(step for step in steps if step.get('name') == 'Report import outcome')
    assert summary['if'] == '${{ always() }}'
    upload = next(step for step in steps if 'upload-artifact@' in step.get('uses', ''))
    assert steps.index(upload) < steps.index(publish)
    assert 'checkout' not in upload['with']['path']
    assert document['concurrency']['cancel-in-progress'] is False


def test_a_retired_check_action_cannot_be_clicked(api):
    payload = payload_for()
    payload['check_run']['output'] = {'title': 'Superseded',
                                      'summary': 'use the newer check'}
    result = check.handle_event(payload)
    assert result['status'] == 'rejected' and result['http_status'] == 400
    assert 'retired' in result['reason']
    assert api.mutations() == []


def test_manual_import_cannot_target_a_check_from_a_raw_input():
    import yaml
    document = yaml.safe_load((ROOT / '.github/workflows/benchmark-import-pr.yml').read_text())
    steps = document['jobs']['import']['steps']
    requester = next(step for step in steps if step.get('id') == 'requester')
    check_token = next(step for step in steps if step.get('id') == 'check-token')
    report = next(step for step in steps if step.get('name', '').startswith('Report the outcome'))
    assert "inputs.import_attestation != ''" in requester['if']
    assert 'inputs.check_run_id != 0' in requester['if']
    assert '"$ATTESTATION"' in requester['run']
    assert steps.index(requester) < steps.index(check_token) < steps.index(report)
    for step in (check_token, report):
        assert "steps.requester.outcome == 'success'" in step['if']
        assert 'inputs.check_run_id' not in step['if']


def test_check_publisher_workflow_uses_default_branch_tooling_only():
    import yaml
    document = yaml.safe_load((ROOT / '.github/workflows/forge-import-check.yml').read_text())
    events = document.get('on', document.get(True))
    assert set(events) == {'pull_request_target', 'issue_comment', 'workflow_dispatch'}
    assert set(events['pull_request_target']['types']) == {
        'opened', 'reopened', 'synchronize', 'ready_for_review', 'edited'}
    job = document['jobs']['publish']
    assert 'psap-forge-bot[bot]' in job['if']
    assert job['environment'] == 'forge-evidence'
    steps = job['steps']
    checkout = steps[0]
    assert checkout['with']['ref'] == '${{ github.event.repository.default_branch }}'
    assert checkout['with']['persist-credentials'] is False
    token = next(step for step in steps if step.get('id') == 'app-token')
    assert token['with']['permission-checks'] == 'write'
    assert token['with']['permission-contents'] == 'read'
    run = steps[-1]
    assert 'forge_import_check.py publish' in run['run']
    assert run['env']['GH_TOKEN'] == '${{ steps.app-token.outputs.token }}'
    # The action is opt-in and defaults off until the webhook service is ready.
    assert run['env']['IMPORT_BUTTON_ENABLED'] == '${{ vars.FORGE_IMPORT_BUTTON_ENABLED }}'
    assert '--enable-action' in run['run']
    assert '"$IMPORT_BUTTON_ENABLED" == "true"' in run['run']
    assert "github.event.action != 'edited'" in job['if']


def publisher_expression(expression, context):
    """Evaluate this workflow's boolean/path/format subset against event fixtures.

    Read expressions from YAML, not a copy of the eligibility predicate. This
    is not an Actions scheduler or a general-purpose expression interpreter.
    """
    import re

    def lookup(match):
        value = context
        for key in match.group().split('.'):
            value = value.get(key) if isinstance(value, dict) else None
        return repr(value)

    expression = expression.removeprefix('${{').removesuffix('}}').strip()
    expression = re.sub(r'\bnull\b', 'None', expression)
    expression = re.sub(r'\b(?:github|inputs)(?:\.\w+)+', lookup, expression)
    expression = expression.replace('&&', ' and ').replace('||', ' or ')
    return eval(' '.join(expression.split()), {'__builtins__': {}},
                {'format': lambda template, *args: template.format(*args)})


@pytest.mark.parametrize('event_name,event,inputs,eligible', [
    ('pull_request_target', {'action': action, 'pull_request': {'number': 276}}, {}, True)
    for action in ('opened', 'reopened', 'synchronize', 'ready_for_review')
] + [
    ('pull_request_target', {'action': 'edited', 'pull_request': {'number': 276},
                             'changes': {'base': {'ref': {'from': 'release'}}}}, {}, True),
    ('pull_request_target', {'action': 'edited', 'pull_request': {'number': 276},
                             'changes': {'body': {'from': 'old description'}}}, {}, False),
    ('pull_request_target', {'action': 'edited', 'pull_request': {'number': 276},
                             'changes': {'title': {'from': 'old title'}}}, {}, False),
    ('workflow_dispatch', {}, {'pr_number': 276}, True),
] + [
    ('issue_comment', {'action': action,
                       'issue': {'number': 276, 'pull_request': {'url': 'https://api.github.com/pr/276'}},
                       'comment': {'user': {'login': login}}}, {}, eligible)
    for action in ('created', 'edited', 'deleted')
    for login, eligible in (
        ('psap-forge-bot[bot]', True),
        ('contributor', False),
        ('github-actions[bot]', False),
        (f'{SLUG}[bot]', False),
    )
] + [
    ('issue_comment', {'action': 'created', 'issue': {'number': 276},
                       'comment': {'user': {'login': 'psap-forge-bot[bot]'}}}, {}, False),
])
def test_publisher_concurrency_admits_only_refresh_events(event_name, event, inputs, eligible):
    import re
    import yaml

    document = yaml.safe_load((ROOT / '.github/workflows/forge-import-check.yml').read_text())
    job = document['jobs']['publish']
    context = {'github': {'event_name': event_name, 'event': event, 'run_id': 100},
               'inputs': inputs}
    admitted = bool(publisher_expression(job['if'], context))
    assert admitted is eligible
    concurrency = document['concurrency']
    assert concurrency['cancel-in-progress'] is True

    def group():
        return re.sub(r'\$\{\{.*?\}\}',
                      lambda match: str(publisher_expression(match.group(), context)),
                      concurrency['group'], flags=re.DOTALL)

    # Evaluate workflow membership even for skipped jobs (the original bug).
    # All eligible sources share one PR lock; ignored events use unique groups,
    # including feedback comments emitted by Actions/the importer.
    assert group() == ('forge-import-check-276' if eligible else 'forge-import-check-ignored-100')
    context['github']['run_id'] = 101
    assert group() == ('forge-import-check-276' if eligible else 'forge-import-check-ignored-101')
    if admitted:
        context['github']['event'] = {
            **event,
            **({'pull_request': {'number': 277}} if event_name == 'pull_request_target' else {}),
            **({'issue': {**event['issue'], 'number': 277}} if event_name == 'issue_comment' else {}),
        }
        context['inputs'] = {'pr_number': 277}
        assert group() == 'forge-import-check-277'
