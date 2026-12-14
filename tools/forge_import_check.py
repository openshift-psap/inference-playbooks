#!/usr/bin/env python3
"""Publish and handle the Forge evidence check action for open recipe PRs.

GitHub delivers ``check_run.requested_action`` only to the GitHub App that
created the check run, and Actions deliberately does not run ``check_run``
workflows when the head SHA already has GitHub Actions check suites. The check
publisher therefore runs in Actions with an App token, while the click handler
is invoked by that App's webhook service. See docs/forge-import-check.md.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from urllib.error import URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from forge_report_selection import selected_run


CHECK_NAME = 'Forge evidence'
ACTION_LABEL = 'Import latest data'
ACTION_DESCRIPTION = 'Import the latest successful Forge run'
ACTION_IDENTIFIER = 'import_latest'
IMPORT_WORKFLOW = 'benchmark-import-pr.yml'
DISPATCH_REF = 'main'
MAX_ATTESTATION_AGE = 900
SHA = r'[a-f0-9]{40}'
LOGIN = r'[A-Za-z0-9][A-Za-z0-9-]*'
REPOSITORY = r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9_.-]*'
ATTEMPT_ID = r'[a-f0-9]{16}'
EXTERNAL_ID = re.compile(
    rf'forge-import/v1:(?P<repository>{REPOSITORY}):(?P<number>[1-9][0-9]*):'
    rf'(?P<tag>[a-z0-9.-]+):(?P<head>{SHA})'
    rf'(?::(?:(?P<attempt>{ATTEMPT_ID})|ready-(?P<generation>{ATTEMPT_ID})))?')
RUN_ID = r'[a-f0-9]{32}'
WORKSPACE_ID = r'[a-z0-9][a-z0-9-]*'
RUN = re.compile(rf'(?P<run_id>{RUN_ID})\.(?P<workspace>{WORKSPACE_ID})')
MAINTAINERS = {'admin', 'maintain', 'write'}
TARGET_IDENTITY = frozenset({'repository', 'pr_number', 'check_run_id', 'head_sha', 'run_id',
                             'workspace', 'attempt_id'})
SELECTION_KEYS = ('repository', 'number', 'head', 'run_id', 'workspace')
# Baseline checks left behind by the retired in-place refresh path. An immutable
# publisher never writes an old action, and a click on one must not dispatch.
SUPERSEDED_TITLES = frozenset({'Superseded'})
IMPORTED_ACTION_TITLE = 'Latest Forge run already imported — re-import available'


class InputFile:
    """Read stdin for ``-`` or read a file path."""

    def __init__(self, value):
        self.path = value

    def exists(self):
        return self.path == '-' or os.path.exists(self.path)

    def read(self):
        if self.path == '-':
            return sys.stdin.read()
        with open(self.path, encoding='utf-8') as stream:
            return stream.read()

    def read_bytes(self):
        if self.path == '-':
            return sys.stdin.buffer.read()
        with open(self.path, 'rb') as stream:
            return stream.read()


def utcnow():
    return datetime.now(timezone.utc)


def timestamp():
    return utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')


def app_slug():
    slug = os.environ.get('FORGE_INGEST_APP_SLUG', '')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', slug):
        raise ValueError('FORGE_INGEST_APP_SLUG must name the evidence GitHub App')
    return slug


def tracking_uri():
    uri = os.environ.get('MLFLOW_TRACKING_URI', '')
    if not uri:
        raise ValueError('MLFLOW_TRACKING_URI is required for trusted report selection')
    return uri


def workspace():
    return os.environ.get('MLFLOW_WORKSPACE', 'forge-sandbox')


def repository_name(value):
    if not isinstance(value, str) or not re.fullmatch(REPOSITORY, value):
        raise ValueError('invalid GitHub repository name')
    return value


def github(method, endpoint, payload=None, paginate=False):
    command = ['gh', 'api', '--method', method, endpoint]
    if paginate:
        command.extend(['--paginate', '--slurp'])
    stdin = None
    if payload is not None:
        command.extend(['--input', '-'])
        stdin = json.dumps(payload)
    completed = subprocess.run(command, input=stdin, capture_output=True, text=True, check=True)
    if not completed.stdout.strip():
        return None
    value = json.loads(completed.stdout)
    if paginate:
        items = []
        for page in value:
            items.extend(page.get('check_runs', []) if isinstance(page, dict) else page)
        return items
    return value


def external_id(repository, number, head, tag, attempt=None):
    value = f'forge-import/v1:{repository}:{number}:{tag}:{head}'
    return f'{value}:{attempt}' if attempt else value


def same_selection(left, right):
    """Compare the pinned selection while ignoring the current attempt owner."""
    a, b = parse_external_id(left), parse_external_id(right)
    if a is None or b is None:
        return False
    return all(a[key] == b[key] for key in SELECTION_KEYS)


def parse_external_id(value):
    if not isinstance(value, str):
        return None
    match = EXTERNAL_ID.fullmatch(value)
    if match is None:
        return None
    parsed = {**match.groupdict(), 'number': int(match['number'])}
    if match['tag'] == 'none':
        return {**parsed, 'run_id': None, 'workspace': None}
    run = RUN.fullmatch(match['tag'].removeprefix('imported.'))
    if run is None:
        return None
    return {**parsed, 'run_id': run['run_id'], 'workspace': run['workspace']}


def pr_snapshot(repository, number):
    """Return the live open PR identity, or None when it is no longer open."""
    if not isinstance(number, int) or number < 1:
        raise ValueError('PR number must be a positive integer')
    pr = github('GET', f'repos/{repository}/pulls/{number}')
    if pr.get('state') != 'open' or pr.get('merged_at'):
        return None
    if pr['base']['ref'] != 'main' or pr['base']['repo']['full_name'] != repository:
        raise ValueError('target must be an open PR against main in this repository')
    head = pr['head'].get('repo') or {}
    head_repository = repository_name(head.get('full_name'))
    branch, head_sha = pr['head']['ref'], pr['head']['sha']
    if not isinstance(branch, str) or not branch or not re.fullmatch(SHA, head_sha):
        raise ValueError('invalid PR head identity')
    if head_repository == repository and branch == 'main':
        raise ValueError('the check never targets main')
    return {'number': number, 'head_repository': head_repository,
            'head_branch': branch, 'head_sha': head_sha,
            'changed_files': pr.get('changed_files')}


def no_recipe_target(repository, snapshot):
    """Prove absence of recipe-specific edits from a complete live PR file list.

    Follow the repository's recipe/model/profile selection rules conservatively:
    any model or hardware-profile edit may target a recipe, including raw intake.
    Shared tooling/workflow edits alone do not identify a benchmark target.
    GitHub caps this endpoint at 3000 files; never classify a capped response.
    """
    count = snapshot.get('changed_files')
    if type(count) is not int or not 0 < count < 3000:
        return False
    files = github('GET', f"repos/{repository}/pulls/{snapshot['number']}/files?per_page=100",
                   paginate=True)
    if not isinstance(files, list) or len(files) != count:
        return False
    paths = []
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get('filename'), str):
            return False
        if item.get('status') == 'renamed' and not isinstance(item.get('previous_filename'), str):
            return False
        paths.extend([item['filename']] + ([item['previous_filename']]
                                         if 'previous_filename' in item else []))
    if len({item['filename'] for item in files}) != count:
        return False
    if any(not isinstance(path, str) or not path or
           path.startswith(('models/', 'hardware-profiles/')) for path in paths):
        return False
    # Pagination can race a push. Only the same live head/count proves absence.
    current = pr_snapshot(repository, snapshot['number'])
    return current is not None and current == snapshot


def evidence_present(repository, head_sha, run_id):
    """True when this head already carries normalized results for the execution.

    A bare directory or a stray note is not evidence: the selected run must
    have at least one parser-generated ``result.json`` for a harness. Coverage
    may still be partial; that is a valid import, not a missing one.
    """
    tree = github('GET', f'repos/{repository}/git/trees/{head_sha}?recursive=1')
    if tree.get('truncated'):
        return False
    pattern = re.compile(
        rf'models/[^/]+/recipes/[^/]+/results/forge-{run_id}-(?:guidellm|aiperf)/result\.json$')
    return any(pattern.fullmatch(entry.get('path', '')) for entry in tree.get('tree', []))


def discover(repository, number):
    """Resolve the current check state from live GitHub data only."""
    snapshot = pr_snapshot(repository, number)
    if snapshot is None:
        return {'repository': repository, 'number': number, 'head_sha': None, 'state': 'closed'}
    if snapshot['head_repository'] != repository:
        # A check run can only be created for a commit in this repository.
        return {**snapshot, 'repository': repository, 'state': 'fork'}
    comments = github('GET', f'repos/{repository}/issues/{number}/comments?per_page=100', paginate=True)
    try:
        selected = selected_run(comments, tracking_uri(), workspace())
    except ValueError as error:
        return {**snapshot, 'repository': repository, 'state': 'invalid', 'reason': str(error)}
    if selected is None:
        kind = 'not_applicable' if no_recipe_target(repository, snapshot) else 'unavailable'
        return {**snapshot, 'repository': repository, 'state': kind}
    run_id, comment_id, selected_workspace = selected
    report = next((item for item in comments if item.get('id') == comment_id), None)
    if report is None:
        raise ValueError('selected Forge report is missing from the PR comment list')
    state = {**snapshot, 'repository': repository, 'state': 'available', 'run_id': run_id,
             'comment_id': comment_id, 'workspace': selected_workspace,
             'report_url': (report.get('html_url') or
                            f'https://github.com/{repository}/pull/{number}#issuecomment-{comment_id}')}
    if evidence_present(repository, snapshot['head_sha'], run_id):
        state['state'] = 'imported'
    return state


def check_external_id(state):
    # Only an actionable check carries a parseable selection. Other states use a
    # distinct identity so a refresh never tries to clear a button in place.
    if state['state'] == 'available':
        tag = f"{state['run_id']}.{state['workspace']}"
    elif state['state'] == 'imported':
        tag = f"imported.{state['run_id']}.{state['workspace']}"
    else:
        tag = 'none'
    return external_id(state['repository'], state['number'], state['head_sha'], tag)


def check_payload(state, action_enabled=True):
    """Build the completed check-run payload for a resolved discovery state."""
    head, kind = state['head_sha'], state['state']
    summary = f'PR head: `{head}`\n\n'
    if kind in {'available', 'imported'}:
        title = ('Latest trusted Forge run available' if kind == 'available'
                 else 'Latest Forge run already imported')
        if kind == 'imported':
            summary += (f"This head already contains committed results for Forge run `{state['run_id']}` "
                        f"(workspace `{state['workspace']}`), selected from "
                        f"[issue comment #{state['comment_id']}]({state['report_url']}).\n\n")
        else:
            summary += (f"**Selected Forge run:** `{state['run_id']}`  \n"
                        f"**MLflow workspace:** `{state['workspace']}`  \n"
                        f"**Successful report:** [issue comment #{state['comment_id']}]({state['report_url']})\n\n")
        if action_enabled:
            summary += ('Click **Import latest data** to import exactly this pinned execution. The action '
                        'imports committed evidence for the recipes in this PR. It does not rerun benchmarks, '
                        'deploy anything, or promote maturity.\n\n'
                        'Repository write, maintain, or admin permission is required. If the PR head or the '
                        'latest trusted run changes, this check is refreshed and the action moves to the '
                        'newest check; an outdated check cannot import a different execution. Re-importing '
                        'an execution that is already present revalidates it and makes no commit when the '
                        'evidence matches, so an intentional metadata update is allowed.\n')
            conclusion = 'success' if kind == 'imported' else 'action_required'
            if kind == 'imported':
                title = IMPORTED_ACTION_TITLE
        else:
            summary += ('The import button is not enabled for this installation yet. Use the manual '
                        '`Import Forge evidence into open PR` workflow with this PR number and the report '
                        'comment ID above; it performs the same pinned import.\n')
            conclusion = 'success' if kind == 'imported' else 'neutral'
    elif kind == 'not_applicable':
        title = 'No recipe-specific benchmark target'
        summary += ('The complete PR changed-file list identifies no recipe-specific benchmark '
                    'target. This does not establish that shared changes need no benchmark testing.\n')
        conclusion = 'skipped'
    elif kind == 'unavailable':
        title = 'No trusted successful Forge run yet'
        summary += ('No successful report from the trusted Forge bot exists on this PR. Run `/test forge` '
                    'on the PR, then this check refreshes when the report arrives. Older or untrusted '
                    'reports are never used as a fallback.\n')
        conclusion = 'neutral'
    elif kind == 'invalid':
        title = 'Latest Forge report is not importable'
        summary += (f"The latest successful Forge report failed trusted selection: {state['reason']}. "
                    'No importable data is established by this report. The check does not fall back '
                    'to an older execution. Fix or rerun Forge.\n')
        conclusion = 'neutral'
    else:  # closed, fork
        raise ValueError(f'no check is published for a {kind} PR')
    payload = {'name': CHECK_NAME, 'head_sha': head, 'status': 'completed',
               'conclusion': conclusion, 'completed_at': timestamp(),
               'external_id': check_external_id(state),
               'output': {'title': title, 'summary': summary}}
    if state.get('report_url'):
        payload['details_url'] = state['report_url']
    if kind in {'available', 'imported'} and action_enabled:
        payload['actions'] = [{'label': ACTION_LABEL, 'identifier': ACTION_IDENTIFIER,
                               'description': ACTION_DESCRIPTION}]
    return payload


def published_checks(repository, head_sha):
    endpoint = (f'repos/{repository}/commits/{head_sha}/check-runs'
                f'?check_name={quote(CHECK_NAME)}&filter=all&per_page=100')
    checks = github('GET', endpoint, paginate=True)
    return [check for check in checks
            if (check.get('app') or {}).get('slug') == app_slug() and check.get('name') == CHECK_NAME]


def action_ready(check):
    """Recognize an enabled publication from GET-visible, App-owned metadata.

    Callers must still verify App ownership, live selection and admission fences.
    Execution checks and consumed neutral publications never authorize a click.
    """
    pinned = parse_external_id(check.get('external_id'))
    title = (check.get('output') or {}).get('title')
    return bool(pinned and pinned['run_id'] and pinned['attempt'] is None
                and check.get('status') == 'completed' and title not in SUPERSEDED_TITLES
                and (check.get('conclusion') == 'action_required'
                     or (check.get('conclusion') == 'success'
                         and pinned['tag'].startswith('imported.')
                         and title == IMPORTED_ACTION_TITLE)))


def same_publication(check, payload):
    """True when a completed check already has the exact identity and conclusion.

    GitHub has no conditional check-run update, and a click may PATCH the check
    to an attempt-owned ``in_progress`` state at any moment. The publisher
    therefore never updates an existing check run. It treats an equivalent
    completed check as published and otherwise creates a new, immutable one.
    Enabled actions pin the execution; their human-readable report link can
    become stale. Disabled checks supply the exact comment ID for manual
    dispatch, so their report link must still match. Conclusion plus the dedicated
    imported/re-import title captures readiness; GET omits the actions field.

    A successor's ready suffix distinguishes retries of its creation. An
    ordinary refresh and a click both select by check ID, regardless of that
    suffix: a delayed POST can legitimately receive the newest ID.
    """
    current = parse_external_id(check.get('external_id'))
    desired = parse_external_id(payload['external_id'])
    if current is None or desired is None:
        return False
    manual_import = desired['run_id'] is not None and not action_ready(payload)
    return (current['attempt'] is None and
            all(current[key] == desired[key] for key in (*SELECTION_KEYS, 'tag')) and
            (desired['generation'] is None or current['generation'] == desired['generation']) and
            check.get('status') == payload['status'] and
            check.get('conclusion') == payload['conclusion'] and
            action_ready(check) == action_ready(payload) and
            (not manual_import or check.get('details_url') == payload.get('details_url')))


def latest_selection_check(checks, selection_external_id):
    return max((check for check in checks
                if same_selection(check.get('external_id'), selection_external_id)),
               key=lambda check: check.get('id') or 0, default=None)


def latest_action_check(checks, selection_external_id):
    """Return the newest clickable check for one pinned selection, if any.

    Immutable publication can leave older action-bearing checks behind when the
    selection changes and later moves back, or when a run reports. Only the
    newest check for the current selection can carry an action, regardless of
    which attempt prompted its creation. The durable worker additionally
    enforces the PR's check-ID and reception-time fences.
    """
    current = latest_selection_check(checks, selection_external_id)
    if current and action_ready(current):
        return current
    return None


def publish_check(repository, number, action_enabled=True, predecessor=None, *, minimum_check_id=0):
    """Create the immutable check run for the PR's current head.

    Existing check runs are read but never written. An in-flight import keeps
    ownership of its selection, and an equivalent completed check represents
    the current publication. Any other state is published as a fresh check
    run, which also gives a deliberate reimport a new check-run ID. The
    durable worker can exclude older publications when repairing a button
    that predates the PR's release fence.
    """
    state = discover(repository, number)
    if state['state'] in {'closed', 'fork'}:
        return {'published': False, 'state': state['state']}
    head = state['head_sha']
    content = check_payload(state, action_enabled)
    after_check_id, generation = predecessor or (0, None)
    if generation:
        content['external_id'] += f':ready-{generation}'
        content['output']['summary'] += (
            f'\nThis check supersedes the [previous attempt]'
            f'(https://github.com/{repository}/runs/{after_check_id}), even if it still shows '
            'as in progress.\n')
    checks = published_checks(repository, head)
    # An in-flight import owns the check even though its external ID carries an
    # attempt fence. Match the pinned selection, not the exact attempt string.
    if generation:
        # Reconcile an accepted creation if the worker lost the response.
        # An action already visible before this settlement is not permission
        # to re-use its delivery as a deliberate reimport.
        current = max((check for check in checks if (check.get('id') or 0) > after_check_id
                       and same_publication(check, content)), key=lambda check: check['id'],
                      default=None)
    else:
        current = latest_selection_check(checks, content['external_id'])
        if current and current.get('status') in {'in_progress', 'queued'}:
            return {'published': False, 'state': 'importing', 'check_run_id': current['id']}
    if current and current['id'] >= minimum_check_id and same_publication(current, content):
        return {'published': False, 'state': state['state'],
                'check_run_id': current['id'], 'head_sha': head}
    check = github('POST', f'repos/{repository}/check-runs', content)
    return {'published': True, 'state': state['state'], 'check_run_id': check['id'], 'head_sha': head}


def verify_webhook(body, signature, secret):
    """Verify the GitHub App webhook HMAC over the exact request body."""
    if not secret:
        raise ValueError('FORGE_IMPORT_WEBHOOK_SECRET is not configured')
    if not isinstance(signature, str) or not signature.startswith('sha256='):
        raise ValueError('missing or unsupported X-Hub-Signature-256 header')
    expected = 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError('webhook signature mismatch')


def attest(claims, secret):
    body = base64.urlsafe_b64encode(
        json.dumps(claims, sort_keys=True, separators=(',', ':')).encode()).decode().rstrip('=')
    signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f'{body}.{signature}'


def verify_attestation(token, secret, expected):
    """Verify a dispatch attestation and return its claims."""
    if not isinstance(token, str) or token.count('.') != 1:
        raise ValueError('malformed import attestation')
    body, signature = token.split('.')
    expected_signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        raise ValueError('import attestation signature mismatch')
    try:
        claims = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
    except (ValueError, TypeError):
        raise ValueError('malformed import attestation claims') from None
    required = {'version', 'repository', 'pr_number', 'comment_id', 'run_id', 'workspace',
                'head_sha', 'check_run_id', 'attempt_id', 'requester', 'dispatcher', 'delivery',
                'issued_at', 'expires_at'}
    if not isinstance(claims, dict) or set(claims) != required or claims['version'] != 1:
        raise ValueError('unexpected import attestation claims')
    now = int(utcnow().timestamp())
    try:
        issued_at, expires_at = int(claims['issued_at']), int(claims['expires_at'])
    except (TypeError, ValueError):
        raise ValueError('invalid import attestation lifetime') from None
    if expires_at < now:
        raise ValueError('import attestation has expired; click the button again')
    if issued_at > now + 60 or expires_at - issued_at > MAX_ATTESTATION_AGE:
        raise ValueError('invalid import attestation lifetime')
    if not re.fullmatch(LOGIN, str(claims['requester'])):
        raise ValueError('invalid requester identity')
    # Every exported claim is bounded so a signed value cannot inject additional
    # workflow step outputs or an unintended target.
    if not isinstance(claims['repository'], str) or not re.fullmatch(REPOSITORY, claims['repository']):
        raise ValueError('invalid repository claim')
    for name in ('pr_number', 'comment_id', 'check_run_id'):
        value = claims[name]
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f'invalid {name.replace("_", " ")} claim')
    if not isinstance(claims['head_sha'], str) or not re.fullmatch(SHA, claims['head_sha']):
        raise ValueError('invalid head SHA claim')
    if not isinstance(claims['run_id'], str) or not re.fullmatch(RUN_ID, claims['run_id']):
        raise ValueError('invalid run ID claim')
    if not isinstance(claims['workspace'], str) or not re.fullmatch(WORKSPACE_ID, claims['workspace']):
        raise ValueError('invalid workspace claim')
    if not isinstance(claims['attempt_id'], str) or not re.fullmatch(ATTEMPT_ID, claims['attempt_id']):
        raise ValueError('invalid attempt claim')
    for name, value in expected.items():
        if claims.get(name) != value:
            raise ValueError(f'import attestation does not match the dispatched {name.replace("_", " ")}')
    return claims


def permission_of(repository, login):
    try:
        return github('GET', f'repos/{repository}/collaborators/{login}/permission')['permission']
    except subprocess.CalledProcessError:
        return None


def event_identity(payload):
    """Validate a check_run.requested_action payload and return its pinned identity."""
    if payload.get('action') != 'requested_action':
        raise ValueError('unsupported check_run action')
    requested = payload.get('requested_action') or {}
    if requested.get('identifier') != ACTION_IDENTIFIER:
        raise ValueError('unexpected check action identifier')
    check = payload.get('check_run') or {}
    if check.get('name') != CHECK_NAME or (check.get('app') or {}).get('slug') != app_slug():
        raise ValueError('check run is not the configured Forge evidence check')
    if check.get('status') != 'completed':
        raise ValueError('the import action requires a completed check run')
    if (check.get('output') or {}).get('title') in SUPERSEDED_TITLES:
        raise ValueError('the check was retired by a newer check')
    repository = repository_name((payload.get('repository') or {}).get('full_name'))
    pulls = check.get('pull_requests') or []
    if len(pulls) != 1:
        raise ValueError('check run must reference exactly one pull request')
    pull = pulls[0]
    number, head = pull.get('number'), (pull.get('head') or {}).get('sha')
    if not isinstance(number, int) or number < 1 or not isinstance(head, str) or not re.fullmatch(SHA, head):
        raise ValueError('check run has an invalid pull request identity')
    if (pull.get('base') or {}).get('ref') != 'main':
        raise ValueError('check run does not target main')
    if check.get('head_sha') != head:
        raise ValueError('check run head does not match the pull request head')
    pinned = parse_external_id(check.get('external_id'))
    if pinned is None or pinned['run_id'] is None:
        raise ValueError('check run has no pinned Forge execution')
    if pinned['repository'] != repository or pinned['number'] != number or pinned['head'] != head:
        raise ValueError('check run selection does not match the pull request')
    if not isinstance(check.get('id'), int):
        raise ValueError('check run has no identity')
    return {'repository': repository, 'number': number, 'head_sha': head,
            'run_id': pinned['run_id'], 'workspace': pinned['workspace'],
            'external_id': check['external_id'], 'check_run_id': check['id']}


def importing_payload(identity, state, attempt_id=None):
    return {'name': CHECK_NAME, 'status': 'in_progress', 'started_at': timestamp(),
            'external_id': external_id(identity['repository'], identity['number'],
                                       identity['head_sha'],
                                       f"{state['run_id']}.{state['workspace']}", attempt_id),
            'output': {'title': 'Forge import requested',
                       'summary': (f"Requested Forge run `{state['run_id']}` selected from "
                                   f"[issue comment #{state['comment_id']}]({state['report_url']}). "
                                   'This check is created before dispatch. Look for the matching '
                                   f'[Actions run](https://github.com/{identity["repository"]}/actions/'
                                   f'workflows/{IMPORT_WORKFLOW}) with attempt `{attempt_id}` '
                                   'to confirm the workflow started.')}}


def consume_action(identity):
    """Retire the clicked action without trying to reopen a completed check."""
    github('PATCH', f"repos/{identity['repository']}/check-runs/{identity['check_run_id']}", {
        'status': 'completed', 'conclusion': 'neutral', 'actions': [],
        'output': {'title': 'Forge import action consumed',
                   'summary': 'This action was claimed. Import progress is recorded on a separate '
                              'execution check. For webhook-owned attempts, recovery accepts '
                              'this action check ID.'}})


def create_execution_check(identity, state, attempt_id):
    """Create once; callers must not replay an uncertain POST."""
    return github('POST', f"repos/{identity['repository']}/check-runs", {
        **importing_payload(identity, state, attempt_id), 'head_sha': identity['head_sha']})


def dispatch_import(repository, identity, requester, comment_id, delivery, secret=None,
                    attempt_id=None, issued_at=None, return_run_details=False):
    attempt_id = attempt_id or secrets.token_hex(8)
    issued_at = int(utcnow().timestamp()) if issued_at is None else issued_at
    claims = {'version': 1, 'repository': repository, 'pr_number': identity['number'],
              'comment_id': comment_id, 'run_id': identity['run_id'],
              'workspace': identity['workspace'], 'head_sha': identity['head_sha'],
              'check_run_id': identity['check_run_id'], 'attempt_id': attempt_id,
              'requester': requester,
              'dispatcher': f'{app_slug()}[bot]', 'delivery': delivery or '',
              'issued_at': issued_at,
              'expires_at': issued_at + MAX_ATTESTATION_AGE}
    secret = secret or os.environ.get('FORGE_IMPORT_DISPATCH_SECRET', '')
    if not secret:
        raise ValueError('FORGE_IMPORT_DISPATCH_SECRET is not configured')
    request = {
        'ref': DISPATCH_REF,
        'inputs': {'pr_number': str(identity['number']), 'report_comment_id': str(comment_id),
                   'check_run_id': str(identity['check_run_id']),
                   'attempt_id': attempt_id,
                   'import_attestation': attest(claims, secret)}}
    if return_run_details:
        request['return_run_details'] = True
    result = github('POST', f'repos/{repository}/actions/workflows/{IMPORT_WORKFLOW}/dispatches',
                    request)
    return result if return_run_details else claims


class NoAdmissionRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def admit_dispatch(url, run_id, claims, secret):
    """Sign the run identity only after verifying the dispatch's attestation."""
    endpoint = urlsplit(url)
    if (endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username
            or endpoint.password or endpoint.fragment or endpoint.query
            or endpoint.path != '/github/forge-import-admission' or not run_id or run_id < 1):
        raise ValueError('configure FORGE_IMPORT_ADMISSION_URL and the workflow run ID')
    request = {'repository': claims['repository'], 'pr_number': claims['pr_number'],
               'check_id': claims['check_run_id'], 'attempt_id': claims['attempt_id'],
               'run_id': run_id}
    body = json.dumps(request, separators=(',', ':')).encode()
    signature = 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    request = Request(url, data=body, method='POST', headers={
        'Content-Type': 'application/json', 'X-Forge-Admission-Signature': signature})
    try:
        with build_opener(NoAdmissionRedirect()).open(request, timeout=10) as response:
            if response.status != 204:
                raise ValueError('the webhook did not admit this import run')
    except (URLError, OSError, TimeoutError):
        raise ValueError('the webhook did not admit this import run; see the recovery runbook') from None


def restore_action(identity, title, summary):
    """Put the import action back on a check that could not be dispatched."""
    github('PATCH', f"repos/{identity['repository']}/check-runs/{identity['check_run_id']}", {
        'status': 'completed', 'conclusion': 'action_required', 'completed_at': timestamp(),
        'external_id': identity['external_id'],
        'output': {'title': title, 'summary': summary},
        'actions': [{'label': ACTION_LABEL, 'identifier': ACTION_IDENTIFIER,
                     'description': ACTION_DESCRIPTION}]})


def handle_event(payload, delivery=None):
    """Handle one App webhook delivery; returns a status dict for the HTTP layer."""
    try:
        identity = event_identity(payload)
    except ValueError as error:
        return {'status': 'rejected', 'http_status': 400, 'reason': str(error)}
    repository, number = identity['repository'], identity['number']
    snapshot = pr_snapshot(repository, number)
    if snapshot is None:
        return {'status': 'closed', 'http_status': 404,
                'reason': 'the pull request is no longer open'}
    if snapshot['head_sha'] != identity['head_sha']:
        return {'status': 'stale_head', 'http_status': 409, 'refreshed': publish_check(repository, number),
                'reason': 'the PR head advanced; refresh the check and click the new action'}
    state = discover(repository, number)
    if (state['state'] not in {'available', 'imported'}
            or (state['run_id'], state['workspace']) != (identity['run_id'], identity['workspace'])):
        return {'status': 'stale_selection', 'http_status': 409,
                'refreshed': publish_check(repository, number),
                'reason': 'the pinned execution is no longer the latest importable selection'}
    sender = (payload.get('sender') or {}).get('login')
    if sender == 'ghost' or not isinstance(sender, str) or not re.fullmatch(LOGIN, sender):
        return {'status': 'forbidden', 'http_status': 403, 'reason': 'unknown requesting user'}
    if permission_of(repository, sender) not in MAINTAINERS:
        return {'status': 'forbidden', 'http_status': 403,
                'reason': 'only repository maintainers may import evidence'}
    live = github('GET', f"repos/{repository}/check-runs/{identity['check_run_id']}")
    if (live.get('name') != CHECK_NAME or (live.get('app') or {}).get('slug') != app_slug()
            or not same_selection(live.get('external_id'), identity['external_id'])):
        return {'status': 'stale_check', 'http_status': 409,
                'reason': 'the check run no longer matches this selection'}
    latest = latest_selection_check(published_checks(repository, identity['head_sha']),
                                    identity['external_id'])
    if latest is not None and latest.get('id') != identity['check_run_id']:
        return {'status': 'stale_check', 'http_status': 409,
                'reason': 'a newer check carries this import action'}
    if not action_ready(live):
        return {'status': 'already_importing', 'http_status': 202,
                'reason': 'this import was already requested'}
    attempt_id = secrets.token_hex(8)
    consume_action(identity)
    created = create_execution_check(identity, state, attempt_id)
    identity = {**identity, 'check_run_id': created['id']}
    confirmed = github('GET', f"repos/{repository}/check-runs/{identity['check_run_id']}")
    pinned = parse_external_id(confirmed.get('external_id'))
    if (confirmed.get('id') != identity['check_run_id']
            or confirmed.get('name') != CHECK_NAME
            or (confirmed.get('app') or {}).get('slug') != app_slug()
            or confirmed.get('head_sha') != identity['head_sha']
            or not same_selection(confirmed.get('external_id'), identity['external_id'])
            or pinned['attempt'] != attempt_id or confirmed.get('status') != 'in_progress'):
        return {'status': 'already_importing', 'http_status': 202,
                'reason': 'the execution check could not be confirmed'}
    claims = None
    try:
        claims = dispatch_import(repository, identity, sender, state['comment_id'], delivery,
                                 attempt_id=attempt_id)
    except (subprocess.CalledProcessError, ValueError):
        # Never leave the check in progress when no workflow run will report on it.
        restore_action(identity, 'Import dispatch failed',
                       'The import workflow could not be dispatched. Check the App Actions '
                       'permission and the `forge-evidence` environment, then click '
                       '**Import latest data** again.')
        return {'status': 'dispatch_failed', 'http_status': 502,
                'reason': 'the import workflow could not be dispatched'}
    return {'status': 'dispatched', 'http_status': 202, 'requester': sender,
            'pr_number': number, 'check_run_id': identity['check_run_id'],
            'run_id': claims['run_id'], 'comment_id': claims['comment_id'],
            'workspace': claims['workspace']}


def outcome_target(expected):
    """Validate the authenticated identity of the check that must receive the outcome."""
    if not isinstance(expected, dict) or set(expected) != TARGET_IDENTITY:
        raise ValueError('a complete authenticated outcome target is required')
    repository = repository_name(expected['repository'])
    for name in ('pr_number', 'check_run_id'):
        value = expected[name]
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f'invalid authenticated {name.replace("_", " ")}')
    if not isinstance(expected['head_sha'], str) or not re.fullmatch(SHA, expected['head_sha']):
        raise ValueError('invalid authenticated head SHA')
    if not isinstance(expected['run_id'], str) or not re.fullmatch(RUN_ID, expected['run_id']):
        raise ValueError('invalid authenticated Forge run')
    if not isinstance(expected['workspace'], str) or not re.fullmatch(WORKSPACE_ID, expected['workspace']):
        raise ValueError('invalid authenticated workspace')
    if not isinstance(expected['attempt_id'], str) or not re.fullmatch(ATTEMPT_ID, expected['attempt_id']):
        raise ValueError('invalid authenticated import attempt')
    return repository


def report_outcome(expected, plan, summary, run_url,
                   prepare_outcome, publish_outcome, signature_outcome,
                   upload_outcome='success'):
    """Report the outcome on the authenticated execution check."""
    repository = outcome_target(expected)
    check_run_id = expected['check_run_id']
    check = github('GET', f'repos/{repository}/check-runs/{check_run_id}')
    if check.get('id') != check_run_id:
        raise ValueError('the requested check run ID does not identify that check')
    if check.get('name') != CHECK_NAME or (check.get('app') or {}).get('slug') != app_slug():
        raise ValueError('refusing to update a check run owned by another app')
    if (check.get('output') or {}).get('title') in SUPERSEDED_TITLES:
        raise ValueError('the originating check was retired by a newer check')
    # The live check must still carry the signed repo, PR, head, run, and
    # workspace selection. This runs even when preparation failed and no plan
    # exists, so a failure is never reported to an arbitrary cross-PR check.
    pinned = parse_external_id(check.get('external_id'))
    if pinned is None or pinned['run_id'] is None:
        raise ValueError('originating check has no pinned Forge execution')
    if (pinned['repository'], pinned['number'], pinned['head'], pinned['run_id'],
            pinned['workspace']) != (repository, expected['pr_number'], expected['head_sha'],
                                     expected['run_id'], expected['workspace']):
        raise ValueError('authenticated import target does not match the originating check')
    if pinned['attempt'] != expected['attempt_id']:
        raise ValueError('originating check is not owned by this import attempt')
    if check.get('head_sha') != expected['head_sha']:
        raise ValueError('refusing to report an outcome on a different PR head')
    if plan:
        if plan.get('head_sha') != expected['head_sha']:
            raise ValueError('refusing to report an outcome on a different PR head')
        if (plan.get('repository'), plan.get('pr_number'), plan.get('run_id'),
                plan.get('workspace')) != (repository, expected['pr_number'],
                                           expected['run_id'], expected['workspace']):
            raise ValueError('prepared plan does not match the authenticated import target')
    if check.get('status') == 'completed' and check.get('conclusion') not in {None, 'action_required'}:
        return {'check_run_id': check_run_id, 'conclusion': check['conclusion'],
                'title': (check.get('output') or {}).get('title')}
    body = f'Workflow run: {run_url}\n\n'
    if plan:
        body += (f"Selected run: `{plan['run_id']}`  \nTested recipe: `{plan['tested_revision']}`  \n"
                 f"Prepared head: `{plan['head_sha']}`  \nDelivery: **{plan['mode']}**\n\n")
    if prepare_outcome != 'success' or plan is None:
        conclusion, title = 'failure', 'Evidence import failed'
        body += 'Preparing the selected evidence failed. See the workflow run for the actionable cause.\n'
    elif plan['mode'] == 'publish' and signature_outcome == 'failure':
        conclusion, title = 'failure', 'Evidence published but signatures failed'
        body += ('The evidence commit was published, but PR signature verification failed. '
                 'Fix the unsigned PR history; do not re-import.\n')
        commit = re.search(r'Published evidence commit: (\S+)', summary or '')
        if commit:
            body += f"\nEvidence commit: {commit[1]}\n"
    elif plan['mode'] == 'unchanged' and signature_outcome == 'failure':
        conclusion, title = 'failure', 'Evidence current but signatures failed'
        body += ('The selected execution already matches the committed evidence, but PR signature '
                 'verification failed. Fix the unsigned PR history; do not re-import.\n')
    elif plan['mode'] == 'publish':
        commit = re.search(r'Published evidence commit: (\S+)', summary or '')
        if publish_outcome == 'success':
            conclusion, title = 'success', 'Evidence imported'
            body += 'Published an evidence-only signed commit on the PR.\n'
        else:
            conclusion, title = 'failure', 'Evidence publication failed'
            body += ('Publication did not complete, usually because the PR head advanced. '
                     'Retry on the refreshed check; no force-push was attempted.\n')
        if commit:
            body += f"\nEvidence commit: {commit[1]}\n"
    elif plan['mode'] == 'unchanged':
        conclusion, title = 'neutral', 'Evidence already current'
        body += 'The selected execution already matches the committed evidence; no commit was made.\n'
    else:
        if upload_outcome == 'success':
            conclusion, title = 'neutral', 'Patch ready'
            body += ('This import needs patch delivery (fork branch or oversized evidence). Download the '
                     f'artifact from the workflow run and apply it to head `{plan["head_sha"]}`.\n')
        else:
            conclusion, title = 'failure', 'Patch delivery failed'
            body += ('This import needs patch delivery, but the workflow could not upload the patch '
                     'artifact. See the workflow run for the actionable cause, then retry the import.\n')
    tail = (summary or '').strip()
    if conclusion == 'failure' and tail:
        body += '\n' + tail[-2000:]
    github('PATCH', f'repos/{repository}/check-runs/{check_run_id}', {
        'status': 'completed', 'conclusion': conclusion, 'completed_at': timestamp(),
        'output': {'title': title, 'summary': body}})
    return {'check_run_id': check_run_id, 'conclusion': conclusion, 'title': title}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    publish = commands.add_parser('publish', help='publish or refresh the PR check')
    publish.add_argument('--repository', required=True)
    publish.add_argument('--pr-number', required=True, type=int)
    publish.add_argument('--enable-action', action='store_true',
                         help='attach the import action (requires the deployed webhook service)')

    handle = commands.add_parser('handle-event', help='handle a check_run.requested_action delivery')
    handle.add_argument('--payload', type=InputFile, required=True, help='webhook payload JSON file or -')
    handle.add_argument('--signature', required=True, help='X-Hub-Signature-256 request header')
    handle.add_argument('--delivery', default='')

    verify = commands.add_parser('verify-dispatch', help='verify a dispatched import attestation')
    verify.add_argument('--attestation', required=True)
    verify.add_argument('--repository', required=True)
    verify.add_argument('--pr-number', required=True, type=int)
    verify.add_argument('--comment-id', required=True, type=int)
    verify.add_argument('--check-run-id', required=True, type=int)
    verify.add_argument('--attempt-id', required=True)
    verify.add_argument('--dispatcher', required=True)
    verify.add_argument('--admission-url')
    verify.add_argument('--workflow-run-id', type=int)
    verify.add_argument('--github-output', help='append the authenticated selection to this step-output file')

    report = commands.add_parser('report', help='report an import outcome on the originating check')
    report.add_argument('--repository', required=True)
    report.add_argument('--pr-number', required=True, type=int)
    report.add_argument('--check-run-id', required=True, type=int)
    report.add_argument('--expected-head-sha', required=True)
    report.add_argument('--expected-run-id', required=True)
    report.add_argument('--expected-workspace', required=True)
    report.add_argument('--expected-attempt-id', required=True)
    report.add_argument('--plan', type=InputFile)
    report.add_argument('--summary', type=InputFile)
    report.add_argument('--run-url', required=True)
    report.add_argument('--prepare-outcome', default='success')
    report.add_argument('--publish-outcome', default='skipped')
    report.add_argument('--upload-outcome', default='skipped')
    report.add_argument('--signature-outcome', default='skipped')

    args = parser.parse_args()
    if args.command == 'publish':
        result = publish_check(repository_name(args.repository), args.pr_number,
                               action_enabled=args.enable_action)
    elif args.command == 'handle-event':
        body = args.payload.read_bytes()
        verify_webhook(body, args.signature, os.environ.get('FORGE_IMPORT_WEBHOOK_SECRET', ''))
        result = handle_event(json.loads(body), args.delivery)
        print(json.dumps(result, sort_keys=True))
        return 0
    elif args.command == 'verify-dispatch':
        secret = os.environ.get('FORGE_IMPORT_DISPATCH_SECRET', '')
        if not secret:
            raise ValueError('FORGE_IMPORT_DISPATCH_SECRET is not configured')
        claims = verify_attestation(args.attestation, secret, {
            'repository': repository_name(args.repository), 'pr_number': args.pr_number,
            'comment_id': args.comment_id, 'check_run_id': args.check_run_id,
            'attempt_id': args.attempt_id, 'dispatcher': args.dispatcher})
        if args.admission_url is not None or args.workflow_run_id is not None:
            admit_dispatch(args.admission_url or '', args.workflow_run_id, claims, secret)
        # The attested selection is the only source of the preparation pins.
        # Raw workflow inputs must never supply the head, run, or workspace.
        if args.github_output:
            with open(args.github_output, 'a', encoding='utf-8') as stream:
                for name, value in (('actor', claims['requester']),
                                    ('repository', claims['repository']),
                                    ('pr_number', str(claims['pr_number'])),
                                    ('check_run_id', str(claims['check_run_id'])),
                                    ('head_sha', claims['head_sha']),
                                    ('run_id', claims['run_id']),
                                    ('workspace', claims['workspace']),
                                    ('attempt_id', claims['attempt_id'])):
                    stream.write(f'{name}={value}\n')
        print(claims['requester'])
        return 0
    else:
        plan = json.loads(args.plan.read()) if args.plan and args.plan.exists() else None
        summary = args.summary.read() if args.summary and args.summary.exists() else ''
        expected = {'repository': repository_name(args.repository), 'pr_number': args.pr_number,
                    'check_run_id': args.check_run_id, 'head_sha': args.expected_head_sha,
                    'run_id': args.expected_run_id, 'workspace': args.expected_workspace,
                    'attempt_id': args.expected_attempt_id}
        result = report_outcome(expected, plan, summary, args.run_url,
                                args.prepare_outcome, args.publish_outcome,
                                args.signature_outcome, args.upload_outcome)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
