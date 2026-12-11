"""AWS webhook receiver, import worker, durable store, and App client contract."""
import base64
import copy
import hashlib
import hmac
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from forge_import_webhook import envelope, github_app, receiver, worker
from forge_import_webhook.errors import PermanentError, TransientError
from forge_import_webhook.queue import ImportQueue, Metrics
from forge_import_webhook.secrets import Secrets as SecretCache
from forge_import_webhook.settings import ReceiverSettings, WorkerSettings
from forge_import_webhook.store import DurableStore


REPOSITORY = 'openshift-psap/inference-playbooks'
HEAD = 'a' * 40
RUN = 'd' * 32
WORKSPACE = 'forge-sandbox'
SLUG = 'psap-playbooks-evidence'
CHECK_ID = 900
ATTEMPT = 'a1b2c3d4e5f60718'
OTHER_ATTEMPT = 'b1b2c3d4e5f60718'
DELIVERY = '72d3162e-cc78-11e3-81ab-4c9367dc0958'
WEBHOOK_SECRET = 'webhook-secret-value'
DISPATCH_SECRET = 'dispatch-secret-value'
ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / 'infra' / 'forge-import-webhook'


def click_payload(check_id=CHECK_ID, head=HEAD, sender='maintainer', repository=REPOSITORY,
                 identifier='import_latest', name='Forge evidence', slug=SLUG,
                 external_id=None):
    return {
        'action': 'requested_action',
        'requested_action': {'identifier': identifier},
        'repository': {'full_name': repository},
        'sender': {'login': sender},
        'check_run': {
            'id': check_id, 'name': name, 'status': 'completed',
            'app': {'slug': slug}, 'head_sha': head,
            'external_id': external_id or f'forge-import/v1:{REPOSITORY}:34:{RUN}.{WORKSPACE}:{head}',
            'pull_requests': [{'number': 34, 'base': {'ref': 'main'},
                               'head': {'sha': head, 'repo': {'full_name': REPOSITORY}}}],
        },
    }


def identity(head=HEAD, check_id=CHECK_ID):
    return {'repository': REPOSITORY, 'number': 34, 'head_sha': head,
            'run_id': RUN, 'workspace': WORKSPACE,
            'external_id': f'forge-import/v1:{REPOSITORY}:34:{RUN}.{WORKSPACE}:{head}',
            'check_run_id': check_id}


def request_event(payload=None, body=None, signature=None, base64_body=False,
                  event='check_run', delivery=DELIVERY, path='/github/webhook', method='POST'):
    raw = body if body is not None else json.dumps(payload).encode()
    if base64_body:
        encoded = base64.b64encode(raw).decode()
    else:
        encoded = raw.decode()
    if signature is None:
        signature = 'sha256=' + hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return {
        'requestContext': {'http': {'method': method}},
        'rawPath': path,
        'headers': {'X-Hub-Signature-256': signature, 'X-GitHub-Event': event,
                    'X-GitHub-Delivery': delivery},
        'body': encoded,
        'isBase64Encoded': base64_body,
    }


class Queue:
    def __init__(self, error=None):
        self.sent = []
        self.error = error

    def send(self, message, delay_seconds=0):
        if self.error is not None:
            raise self.error
        self.sent.append((copy.deepcopy(message), delay_seconds))


class MetricsRecorder:
    def __init__(self):
        self.emitted = []

    def emit(self, name, value=1, unit='Count', outcome=None):
        self.emitted.append((name, outcome))

    def names(self):
        return [name for name, _ in self.emitted]


class Secrets:
    def __init__(self, values=None):
        self.values = values or {WEBHOOK_SECRET_ARN: WEBHOOK_SECRET,
                                 DISPATCH_SECRET_ARN: DISPATCH_SECRET}

    def value(self, arn):
        return self.values[arn]

    def json(self, arn):
        return json.loads(self.values[arn])


WEBHOOK_SECRET_ARN = 'arn:aws:secretsmanager:us-east-1:194365112018:secret:webhook'
DISPATCH_SECRET_ARN = 'arn:aws:secretsmanager:us-east-1:194365112018:secret:dispatch'
APP_SECRET_ARN = 'arn:aws:secretsmanager:us-east-1:194365112018:secret:app'
QUEUE_URL = 'https://sqs.us-east-1.amazonaws.com/194365112018/forge-imports'


def receiver_settings(**overrides):
    values = dict(repository=REPOSITORY, webhook_secret_arn=WEBHOOK_SECRET_ARN,
                  queue_url=QUEUE_URL, max_payload_bytes=1_048_576,
                  service_version='test', log_level='INFO')
    values.update(overrides)
    return ReceiverSettings(**values)


def worker_settings(**overrides):
    values = dict(repository=REPOSITORY, app_slug=SLUG,
                  app_client_id='Iv23liEeSW68ef8lG6H8', installation_id=173516576,
                  app_secret_arn=APP_SECRET_ARN, dispatch_secret_arn=DISPATCH_SECRET_ARN,
                  queue_url=QUEUE_URL, table_name='forge-import-webhook-idempotency',
                  workflow_file='benchmark-import-pr.yml', dispatch_ref='main',
                  mlflow_tracking_uri='https://mlflow.example',
                  mlflow_workspace=WORKSPACE, max_payload_bytes=200_000,
                  max_dispatch_attempts=3, reconcile_delay_seconds=120,
                  lease_seconds=300, delivery_ttl_seconds=2_592_000,
                  service_version='test', log_level='INFO')
    values.update(overrides)
    return WorkerSettings(**values)


def receiver_runtime(monkeypatch, queue=None, metrics=None, max_payload_bytes=200_000):
    from forge_import_webhook.runtime import ReceiverRuntime
    runtime = ReceiverRuntime(receiver_settings(max_payload_bytes=max_payload_bytes),
                              secrets=Secrets(), queue=queue or Queue(),
                              metrics=metrics or MetricsRecorder(), clock=lambda: 1_700_000_000)
    monkeypatch.setattr(receiver, 'get_receiver_runtime', lambda: runtime)
    return runtime


def test_receiver_accepts_a_signed_raw_body_and_enqueues_once(monkeypatch):
    queue = Queue()
    runtime = receiver_runtime(monkeypatch, queue=queue)
    response = receiver.handler(request_event(click_payload()))
    assert response['statusCode'] == 202
    message, delay = queue.sent[0]
    assert delay == 0
    assert message['v'] == 1 and message['delivery'] == DELIVERY
    assert message['event'] == 'check_run'
    assert message['received_at'] == 1_700_000_000
    assert message['payload']['check_run']['id'] == CHECK_ID
    assert 'stage' not in message
    assert runtime.metrics.names() == ['WebhookAccepted']


def test_receiver_verifies_signature_over_decoded_base64_bytes(monkeypatch):
    queue = Queue()
    receiver_runtime(monkeypatch, queue=queue)
    event = request_event(click_payload(), base64_body=True)
    assert receiver.handler(event)['statusCode'] == 202
    assert len(queue.sent) == 1
    tampered = dict(event)
    tampered['body'] = base64.b64encode(b'{"action":"requested_action"}').decode()
    assert receiver.handler(tampered)['statusCode'] == 401
    assert len(queue.sent) == 1


def test_receiver_rejects_bad_signature_and_invalid_base64(monkeypatch):
    queue = Queue()
    receiver_runtime(monkeypatch, queue=queue)
    bad = request_event(click_payload(), signature='sha256=' + '0' * 64)
    assert receiver.handler(bad)['statusCode'] == 401
    malformed = request_event(click_payload(), base64_body=True)
    malformed['body'] = 'not base64!'
    assert receiver.handler(malformed)['statusCode'] == 400
    assert queue.sent == []


def test_receiver_ignores_other_events_actions_and_repositories(monkeypatch):
    queue = Queue()
    receiver_runtime(monkeypatch, queue=queue)
    assert receiver.handler(request_event(click_payload(), event='push'))['statusCode'] == 204
    other = click_payload(identifier='something_else')
    assert receiver.handler(request_event(other))['statusCode'] == 204
    foreign = click_payload(repository='someone/else')
    assert receiver.handler(request_event(foreign))['statusCode'] == 204
    assert queue.sent == []


def test_receiver_bounds_payload_and_reports_queue_failures(monkeypatch):
    queue = Queue()
    receiver_runtime(monkeypatch, queue=queue, max_payload_bytes=64)
    big = b'{"padding":"' + b'a' * 100 + b'"}'
    response = receiver.handler(request_event(body=big, signature=(
        'sha256=' + hmac.new(WEBHOOK_SECRET.encode(), big, hashlib.sha256).hexdigest())))
    assert response['statusCode'] == 413
    queue = Queue(error=TransientError('queue down'))
    receiver_runtime(monkeypatch, queue=queue)
    assert receiver.handler(request_event(click_payload()))['statusCode'] == 500


def test_receiver_health_is_unauthenticated(monkeypatch):
    receiver_runtime(monkeypatch)
    response = receiver.handler(request_event(body=b'', signature='', method='GET',
                                              path='/health'))
    assert response['statusCode'] == 200
    assert json.loads(response['body'])['service'] == 'forge-import-webhook'


class Check:
    MAINTAINERS = {'admin', 'maintain', 'write'}
    CHECK_NAME = 'Forge evidence'
    STARTED_AT = '2023-11-14T22:13:20Z'

    def __init__(self, snapshot=None, state=None, permission='write',
                 live_external_id=None, live_status='completed', live_conclusion='action_required',
                 dispatch_error=None, runs=None, check_id=CHECK_ID, on_runs=None,
                 checks=None, live_title=None):
        self.check_id = check_id
        self.identity = identity(check_id=check_id)
        self.snapshot = snapshot if snapshot is not None else {
            'number': 34, 'head_repository': REPOSITORY, 'head_branch': 'contributor/recipe',
            'head_sha': HEAD}
        self.state = state if state is not None else {
            'state': 'available', **self.identity, 'comment_id': 123,
            'report_url': 'https://github.com/openshift-psap/inference-playbooks/pull/34#issuecomment-123'}
        self.permission = permission
        self.current_external_id = live_external_id or self.identity['external_id']
        self.live_status = live_status
        self.live_conclusion = live_conclusion
        self.live_title = live_title
        self.dispatch_error = dispatch_error
        self.runs = runs if runs is not None else []
        self.runs_error = None
        self.on_runs = on_runs
        self.checks = checks if checks is not None else []
        self.get_failures = 0
        self.fail_get_after_patch = False
        self._fail_next_get = False
        self.patch_failures = 0
        self.patch_error = None
        self.restore_error = None
        self.in_progress = False
        self.patches = []
        self.restored = []
        self.refreshed = []
        self.dispatched = []

    @property
    def live_external_id(self):
        return self.current_external_id

    def event_identity(self, payload):
        if payload.get('check_run', {}).get('id') != self.check_id:
            raise ValueError('wrong check')
        return dict(self.identity)

    def pr_snapshot(self, repository, number):
        return copy.deepcopy(self.snapshot)

    def discover(self, repository, number):
        return copy.deepcopy(self.state)

    def permission_of(self, repository, login):
        if self.permission is None:
            return None
        return self.permission

    def app_slug(self):
        return SLUG

    def github(self, method, endpoint, payload=None, paginate=False):
        if '/actions/workflows/' in endpoint:
            if self.runs_error is not None:
                raise self.runs_error
            if self.on_runs is not None:
                self.on_runs()
            runs = copy.deepcopy(self.runs)
            return runs if paginate else {'workflow_runs': runs}
        if '/commits/' in endpoint and '/check-runs' in endpoint:
            checks = copy.deepcopy(self.checks)
            return checks if paginate else {'check_runs': checks}
        if method == 'POST' and endpoint.endswith('/check-runs'):
            check = {'id': self.check_id + 1, 'name': self.CHECK_NAME,
                     'app': {'slug': SLUG}, 'status': 'completed',
                     'conclusion': 'action_required',
                     'external_id': payload.get('external_id'),
                     'output': copy.deepcopy(payload.get('output') or {}),
                     'actions': copy.deepcopy(payload.get('actions') or [])}
            self.checks.append(copy.deepcopy(check))
            return check
        if endpoint.startswith(f'repos/{REPOSITORY}/check-runs/'):
            if method == 'PATCH':
                if self.patch_error is not None:
                    raise self.patch_error
                if self.patch_failures:
                    self.patch_failures -= 1
                    raise TransientError('PATCH failed')
                self.patches.append(copy.deepcopy(payload))
                self.current_external_id = payload.get('external_id', self.current_external_id)
                self.live_status = payload.get('status', 'completed')
                self.in_progress = self.live_status == 'in_progress'
                self._fail_next_get, self.fail_get_after_patch = self.fail_get_after_patch, False
                if payload.get('conclusion'):
                    self.live_conclusion = payload['conclusion']
                if payload.get('output'):
                    self.live_title = payload['output'].get('title')
                return copy.deepcopy(payload)
            if self._fail_next_get:
                self._fail_next_get = False
                raise TransientError('GET failed')
            if self.get_failures:
                self.get_failures -= 1
                raise TransientError('GET failed')
            return {'id': self.check_id, 'name': self.CHECK_NAME, 'app': {'slug': SLUG},
                    'external_id': self.current_external_id,
                    'status': 'in_progress' if self.in_progress else self.live_status,
                    'conclusion': self.live_conclusion,
                    'started_at': self.STARTED_AT,
                    'output': {'title': self.live_title or 'Latest trusted Forge run available'},
                    'actions': [{'label': 'Import latest data'}]}
        raise AssertionError('unexpected GitHub request: ' + endpoint)

    def importing_payload(self, identity, state, attempt_id=None):
        value = identity['external_id']
        if attempt_id:
            value = f'{value}:{attempt_id}'
        return {'name': self.CHECK_NAME, 'status': 'in_progress',
                'external_id': value}

    def dispatch_import(self, repository, identity, requester, comment_id, delivery, secret=None,
                        attempt_id=None):
        if self.dispatch_error is not None:
            raise self.dispatch_error
        self.dispatched.append({'repository': repository, 'identity': dict(identity),
                                'requester': requester, 'comment_id': comment_id,
                                'delivery': delivery, 'secret': secret,
                                'attempt_id': attempt_id})

    def publish_check(self, repository, number):
        self.refreshed.append((repository, number))

    def restore_action(self, identity, title, summary):
        if self.restore_error is not None:
            raise self.restore_error
        self.restored.append((identity['check_run_id'], title, summary))
        self.in_progress = False
        self.live_status = 'completed'
        self.live_conclusion = 'action_required'
        self.live_title = title
        self.current_external_id = identity['external_id']


class Store:
    def __init__(self, delivery_claims=None, import_claims=True):
        self.delivery_claims = delivery_claims
        self.import_claims = import_claims
        self.delivery = []
        self.imports = []
        self.delivery_keys = []
        self.import_keys = []
        self.items = {}

    def claim_delivery(self, key, now=None):
        self.delivery_keys.append(key)
        if isinstance(self.delivery_claims, list):
            value = self.delivery_claims.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        return True if self.delivery_claims is None else self.delivery_claims

    def set_delivery(self, key, status, reason='', now=None):
        self.delivery.append((key, status, reason))

    def claim_import(self, key, attempt_id=None, now=None, lease_seconds=0):
        self.import_keys.append(key)
        if isinstance(self.import_claims, list):
            value = self.import_claims.pop(0)
            if isinstance(value, Exception):
                raise value
            if not value:
                return False
        elif not self.import_claims:
            return False
        current = self.items.get(key)
        if current is not None:
            now = int(now or 0)
            if current['status'] in {'dispatched', 'completed', 'skipped'}:
                return False
            if current['status'] in {'processing', 'unknown', 'restore_ready'} and (
                    current.get('lease_expires_at', 0) > now):
                return False
        self.items[key] = {'status': 'processing', 'attempt_id': attempt_id,
                           'lease_expires_at': int(now or 0) + lease_seconds}
        return True

    def set_import(self, key, status, reason='', run_url='', now=None, lease_seconds=0,
                   attempt_id=None, watch_pending=None, expect=None, restore_safe=None):
        self.imports.append((key, status, reason, run_url))
        current = self.items.get(key)
        if current is not None and attempt_id is not None and (
                current.get('attempt_id') != attempt_id):
            return False
        if current is not None and expect is not None and current.get('status') not in expect:
            return False
        if current is None:
            if expect is not None:
                return False
            current = self.items[key] = {'attempt_id': attempt_id}
        current.update({'status': status, 'reason': reason, 'run_url': run_url,
                        'lease_expires_at': int(now or 0) + lease_seconds})
        if watch_pending is not None:
            current['watch_pending'] = watch_pending
        if restore_safe is not None:
            current['restore_safe'] = restore_safe
        return True

    def import_state(self, key):
        return copy.deepcopy(self.items.get(key))

    @staticmethod
    def import_key(repository, number, head, check_run_id):
        value = f'{repository}|{number}|{head}|{check_run_id}'.encode()
        return 'import#' + hashlib.sha256(value).hexdigest()[:40]


def import_key():
    return Store.import_key(REPOSITORY, 34, HEAD, CHECK_ID)


def seed(store, status='unknown', attempt_id=ATTEMPT, lease_seconds=0):
    key = import_key()
    store.items[key] = {'status': status, 'attempt_id': attempt_id,
                        'lease_expires_at': 1_700_000_000 + lease_seconds}
    return key


def worker_runtime(monkeypatch, check, store=None, queue=None, metrics=None):
    import forge_import_check
    from forge_import_webhook.runtime import WorkerRuntime
    runtime = WorkerRuntime(worker_settings(), secrets=Secrets(), store=store or Store(),
                            queue=queue or Queue(), metrics=metrics or MetricsRecorder(),
                            clock=lambda: 1_700_000_000)
    runtime._check = check
    monkeypatch.setattr(worker, 'get_worker_runtime', lambda: runtime)
    # The production runtime rebinds the checker's REST client to the App API;
    # the tests must exercise those same functions against the fake.
    monkeypatch.setattr(forge_import_check, 'github', check.github)
    monkeypatch.setenv('FORGE_INGEST_APP_SLUG', SLUG)
    return runtime


def message(stage=None, attempt=None, mode=None, attempt_id=ATTEMPT, delivery=DELIVERY,
            payload=None):
    value = {'v': 1, 'delivery': delivery, 'received_at': 1_700_000_000,
             'event': 'check_run', 'payload': payload or click_payload()}
    if stage is not None:
        value['stage'] = stage
        value['attempt'] = 1 if attempt is None else attempt
        value['mode'] = 'dispatch' if mode is None else mode
        value['attempt_id'] = attempt_id
        value['dispatch_after'] = 1_700_000_000
    return value


def last_status(entries):
    return entries[-1][1] if entries else None


def marker(attempt=ATTEMPT):
    return f'Forge import PR #34 (check {CHECK_ID}) attempt {attempt}'


def owned_external(attempt=ATTEMPT):
    return f"{identity()['external_id']}:{attempt}"


def test_worker_reports_a_retry_metric_for_a_transient_record_failure(monkeypatch):
    metrics = MetricsRecorder()
    worker_runtime(monkeypatch, Check(), metrics=metrics)

    def explode(message, runtime, check):
        raise TransientError('the queue is unavailable')

    monkeypatch.setattr(worker, 'process', explode)
    response = worker.handler({'Records': [
        {'messageId': 'message-1', 'body': json.dumps({'v': 1})}]})
    assert response == {'batchItemFailures': [{'itemIdentifier': 'message-1'}]}
    # A returned batch item failure is not a Lambda error, so the alarm needs
    # the explicit metric to see the retry.
    assert ('WorkerRecordFailure', 'transient') in metrics.emitted


def test_worker_dispatches_a_validated_click_with_attested_secret(monkeypatch):
    check = Check()
    store = Store()
    metrics = MetricsRecorder()
    queue = Queue()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.patches and check.patches[0]['status'] == 'in_progress'
    attempt_id = check.patches[0]['external_id'].rsplit(':', 1)[1]
    assert check.dispatched[0]['requester'] == 'maintainer'
    assert check.dispatched[0]['secret'] == DISPATCH_SECRET
    assert check.dispatched[0]['comment_id'] == 123
    assert check.dispatched[0]['attempt_id'] == attempt_id
    assert last_status(store.imports) == 'dispatched'
    assert last_status(store.delivery) == 'completed'
    assert 'ImportDispatched' in metrics.names()
    sent, delay = queue.sent[0]
    assert sent['mode'] == 'watch' and sent['attempt_id'] == attempt_id
    assert delay == 120


def test_worker_skips_a_redelivered_message_without_dispatching(monkeypatch):
    check = Check()
    store = Store(delivery_claims=False)
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.dispatched == []
    assert store.imports == []
    assert 'DeliveryDuplicate' in metrics.names()


def test_worker_rejects_an_unconfigured_repository(monkeypatch):
    check = Check()
    check.identity['repository'] = 'someone/else'
    store = Store()
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message(), runtime, check)
    assert check.dispatched == []
    assert last_status(store.delivery) == 'failed'


def test_worker_refreshes_stale_head_selection_and_permission(monkeypatch):
    for case, check, outcome in (
        ('stale_head', Check(snapshot={'head_sha': 'b' * 40}), 'stale_head'),
        ('stale_selection', Check(state={'state': 'available', **identity(),
                                         'run_id': 'e' * 32, 'comment_id': 123}), 'stale_selection'),
        ('forbidden', Check(permission='read'), 'forbidden'),
    ):
        store = Store()
        metrics = MetricsRecorder()
        runtime = worker_runtime(monkeypatch, check, store=store, metrics=metrics)
        worker.process(message(), runtime, check)
        assert check.dispatched == [], case
        assert last_status(store.delivery) == 'skipped', case
        assert 'ImportSkipped' in metrics.names(), case
        assert store.imports == [], case
        if outcome in {'stale_head', 'stale_selection'}:
            assert check.refreshed == [(REPOSITORY, 34)], case
        else:
            assert check.refreshed == [], case


def test_worker_skips_a_check_that_no_longer_matches_the_selection(monkeypatch):
    check = Check(live_external_id='forge-import/v1:other')
    store = Store()
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message(), runtime, check)
    assert check.dispatched == []
    assert last_status(store.delivery) == 'skipped'


def test_worker_restores_the_action_when_dispatch_is_permanently_rejected(monkeypatch):
    check = Check(dispatch_error=PermanentError('HTTP 403'))
    store = Store()
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message(), runtime, check)
    assert check.restored and 'Import dispatch failed' in check.restored[0][1]
    assert last_status(store.imports) == 'failed'
    assert last_status(store.delivery) == 'failed'


def test_worker_does_not_lock_a_check_that_never_entered_progress(monkeypatch):
    check = Check()
    check.patch_error = PermanentError('HTTP 403')
    store, queue = Store(), Queue()
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.patches == [] and check.restored == [] and check.dispatched == []
    assert last_status(store.imports) == 'failed'
    assert last_status(store.delivery) == 'failed'
    assert queue.sent == []
    # The failed claim does not leave a live lease that blocks the retry click.
    assert store.claim_import(import_key(), OTHER_ATTEMPT, now=1_700_000_000, lease_seconds=300)


def test_worker_queues_reconciliation_when_dispatch_is_ambiguous(monkeypatch):
    check = Check(dispatch_error=TransientError('timed out'))
    store, queue = Store(), Queue()
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.restored == []
    sent, delay = queue.sent[0]
    assert sent['stage'] == 'reconcile' and sent['attempt'] == 1
    assert sent['mode'] == 'dispatch'
    assert sent['attempt_id'] == store.items[import_key()]['attempt_id']
    assert delay == 120
    assert last_status(store.imports) == 'unknown'
    assert last_status(store.delivery) == 'unknown'
    assert 'DispatchAmbiguous' in metrics.names()


def test_worker_keeps_an_ambiguous_dispatch_owned_when_enqueue_fails(monkeypatch):
    check = Check(dispatch_error=TransientError('timed out'))
    queue = Queue(error=TransientError('queue down'))
    store = Store()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    with pytest.raises(TransientError):
        worker.process(message(), runtime, check)
    owner = store.items[import_key()]['attempt_id']
    # Dropping to an unowned state would make the redelivery acknowledge the
    # click without scheduling any reconciliation.
    assert store.items[import_key()]['status'] == 'unknown'

    queue.error = None
    worker.process(message(), runtime, check)
    sent, _ = queue.sent[-1]
    assert sent['mode'] == 'claim' and sent['attempt_id'] == owner


def test_worker_retries_the_watch_handoff_without_redispatching(monkeypatch):
    check = Check()
    store, queue = Store(), Queue(error=TransientError('queue down'))
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    with pytest.raises(TransientError):
        worker.process(message(), runtime, check)
    key = import_key()
    assert len(check.dispatched) == 1
    assert len(check.patches) == 1
    assert store.items[key]['status'] == 'dispatched'
    assert store.items[key]['watch_pending'] is True
    assert last_status(store.delivery) == 'retry'
    assert 'RecoveryWatchFailed' in metrics.names()

    queue.error = None
    worker.process(message(), runtime, check)
    # Redelivery resumes only the watch handoff: no second claim, dispatch, or
    # workflow run for the accepted attempt.
    assert len(check.dispatched) == 1
    assert len(check.patches) == 1
    sent, delay = queue.sent[-1]
    assert sent['mode'] == 'watch' and sent['attempt_id'] == store.items[key]['attempt_id']
    assert delay == 120
    assert store.items[key]['watch_pending'] is False
    assert last_status(store.delivery) == 'completed'


def test_a_fresh_click_retries_a_pending_watch_without_redispatching(monkeypatch):
    check = Check()
    store, queue = Store(), Queue(error=TransientError('queue down'))
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    with pytest.raises(TransientError):
        worker.process(message(), runtime, check)
    assert len(check.dispatched) == 1

    queue.error = None
    worker.process(message(delivery='fresh-delivery'), runtime, check)
    assert len(check.dispatched) == 1
    sent, _ = queue.sent[-1]
    assert sent['delivery'] == 'fresh-delivery'
    assert sent['mode'] == 'watch'
    assert last_status(store.delivery) == 'completed'


def test_concurrent_pending_watch_retries_hand_off_only_once(monkeypatch):
    check = Check()
    store, queue = Store(), Queue(error=TransientError('queue down'))
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    with pytest.raises(TransientError):
        worker.process(message(), runtime, check)
    assert len(check.dispatched) == 1

    queue.error = None
    # Two separate clicks can both observe the pending handoff. The first clears
    # watch_pending; the second must not enqueue another watch or dispatch.
    worker.process(message(delivery='delivery-a'), runtime, check)
    worker.process(message(delivery='delivery-b'), runtime, check)
    assert len(check.dispatched) == 1
    assert len(queue.sent) == 1
    sent, _ = queue.sent[0]
    assert sent['mode'] == 'watch'
    assert store.items[import_key()]['watch_pending'] is False


def test_worker_preserves_a_reported_outcome_instead_of_restoring(monkeypatch):
    def report_success():
        check.in_progress = False
        check.live_status = 'completed'
        check.live_conclusion = 'success'
        check.current_external_id = owned_external()

    check = Check(runs=[{'id': 7, 'display_title': marker(), 'status': 'completed',
                         'conclusion': 'success', 'html_url': 'https://github.com/run/7'}],
                  on_runs=report_success)
    store, queue = Store(), Queue()
    key = seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 1, mode='watch'), runtime, check)
    # The run reported after the watch's first status read. The guard re-reads
    # the live check after observing the terminal run and preserves success.
    assert check.restored == []
    assert store.items[key]['status'] == 'completed'
    assert last_status(store.delivery) == 'completed'
    assert queue.sent == []


def test_restore_message_cannot_restore_without_a_safe_marker(monkeypatch):
    # A watch or recovery never sets restore_safe, so a stray/delayed restore
    # message must not touch the attempt-owned check.
    check = Check(live_status='completed', live_conclusion='success',
                  live_external_id=owned_external())
    store = Store()
    key = seed(store, status='recovering', attempt_id=ATTEMPT, lease_seconds=300)
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message('reconcile', 2, mode='restore'), runtime, check)
    assert check.restored == []
    assert check.patches == []
    assert store.items[key]['status'] == 'recovering'
    assert last_status(store.delivery) == 'skipped'


def test_restore_enqueue_failure_stays_retryable_under_the_same_owner(monkeypatch):
    # A permanently rejected dispatch is provably undelivered, so an in-place
    # restore is safe. If the restore PATCH and the follow-up enqueue both fail,
    # the redelivered click must resume the same restoration, not dispatch.
    check = Check(dispatch_error=PermanentError('HTTP 403'))
    check.restore_error = TransientError('PATCH failed')
    store, queue = Store(), Queue(error=TransientError('queue down'))
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    with pytest.raises(TransientError):
        worker.process(message(), runtime, check)
    key = import_key()
    assert store.items[key]['status'] == 'restore_ready'
    assert store.items[key]['attempt_id']
    assert store.items[key]['restore_safe'] is True
    assert last_status(store.delivery) == 'retry'

    queue.error = None
    check.restore_error = None
    worker.process(message(), runtime, check)
    assert check.restored and 'Import dispatch failed' in check.restored[0][1]
    assert store.items[key]['status'] == 'failed'
    assert last_status(store.delivery) == 'failed'
    assert len(check.dispatched) == 0


def test_restore_enqueue_failure_after_the_last_attempt_is_bounded(monkeypatch):
    check = Check(dispatch_error=PermanentError('HTTP 403'))
    check.restore_error = TransientError('PATCH failed')
    store, queue = Store(), Queue(error=TransientError('queue down'))
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    identity_value = identity()
    with pytest.raises(TransientError):
        worker.process(message(), runtime, check)
    key = import_key()
    runtime.queue = queue
    queue.error = None
    monkeypatch.setattr(worker, '_schedule', lambda *args, **kwargs: None)
    worker._restore_no_dispatch(runtime, message(), check, identity_value, key, DELIVERY,
                                store.items[key]['attempt_id'], 'Import dispatch failed',
                                'summary', 1_700_000_000, 3, 'watch')
    assert check.restored == []
    assert store.items[key]['status'] == 'restore_ready'
    assert last_status(store.delivery) == 'unknown'
    assert queue.sent == []


def test_restore_is_not_settled_without_a_confirmed_acknowledgement(monkeypatch):
    # The restore PATCH succeeded, but the conditional `failed` acknowledgement
    # lost because another consumer settled the attempt. The worker must keep the
    # execution owner and leave the message retryable rather than claiming a
    # terminal settlement it did not write.
    check = Check(dispatch_error=PermanentError('HTTP 403'))
    store = Store()

    def set_import(key, status, reason='', run_url='', now=None, lease_seconds=0,
                   attempt_id=None, watch_pending=None, expect=None, restore_safe=None):
        if status == 'failed':
            return False
        return Store.set_import(store, key, status, reason, run_url, now, lease_seconds,
                                attempt_id, watch_pending, expect, restore_safe)

    monkeypatch.setattr(store, 'set_import', set_import)
    runtime = worker_runtime(monkeypatch, check, store=store)
    with pytest.raises(TransientError):
        worker.process(message(), runtime, check)
    key = import_key()
    assert check.restored
    assert store.items[key]['status'] == 'restore_ready'
    assert store.items[key]['restore_safe'] is True


def test_completed_claim_does_not_block_a_fresh_action_check(monkeypatch):
    new_check_id = CHECK_ID + 1
    check = Check(check_id=new_check_id)
    store = Store()
    old_key = Store.import_key(REPOSITORY, 34, HEAD, CHECK_ID)
    store.items[old_key] = {'status': 'completed', 'attempt_id': OTHER_ATTEMPT,
                            'lease_expires_at': 0}
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message(payload=click_payload(check_id=new_check_id)), runtime, check)
    assert len(check.dispatched) == 1
    new_key = Store.import_key(REPOSITORY, 34, HEAD, new_check_id)
    assert store.items[new_key]['status'] == 'dispatched'
    assert store.items[old_key]['status'] == 'completed'

    # The same webhook delivery is not a second user intent.
    worker.process(message(payload=click_payload(check_id=new_check_id)), runtime, check)
    assert len(check.dispatched) == 1


@pytest.mark.parametrize('failure', ['patch', 'get'])
def test_worker_reconciles_an_unconfirmed_claim_before_dispatching(monkeypatch, failure):
    check = Check()
    if failure == 'patch':
        check.patch_failures = 1
    else:
        check.fail_get_after_patch = True
    store, queue = Store(), Queue()
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.dispatched == []
    assert check.restored == []
    sent, delay = queue.sent[0]
    attempt_id = store.items[import_key()]['attempt_id']
    assert sent['mode'] == 'claim' and sent['attempt_id'] == attempt_id
    assert delay == 120
    assert last_status(store.imports) == 'unknown'
    assert last_status(store.delivery) == 'unknown'
    assert 'DispatchAmbiguous' in metrics.names()

    # A complete listing with no run is not proof that the dispatch was lost,
    # and an attempt-owned check must not be rewritten. The reconciliation
    # leaves the same owner unresolved instead of redispatching.
    worker.process(sent, runtime, check)
    assert check.dispatched == []
    assert check.restored == []
    assert store.items[import_key()]['status'] == 'unknown'
    assert last_status(store.delivery) == 'unknown'


def test_worker_queues_recovery_for_a_fresh_click_after_an_unconfirmed_claim(monkeypatch):
    check = Check()
    check.fail_get_after_patch = True
    store, queue = Store(), Queue()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message(), runtime, check)
    assert check.dispatched == []
    attempt_id = store.items[import_key()]['attempt_id']
    queued = len(queue.sent)

    # A fresh click arrives under a new delivery ID. GitHub reuses the original
    # ID on redelivery, which takes the delivery deduplication path instead.
    worker.process(message(delivery='fresh-delivery'), runtime, check)
    assert check.dispatched == []
    assert last_status(store.delivery) == 'skipped'
    assert len(queue.sent) == queued + 1
    sent, _ = queue.sent[-1]
    assert sent['delivery'] == 'fresh-delivery'
    assert sent['mode'] == 'claim' and sent['attempt_id'] == attempt_id


def test_worker_skips_a_duplicate_import_claim(monkeypatch):
    check = Check()
    store = Store(import_claims=False)
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.dispatched == [] and check.patches == []
    assert last_status(store.delivery) == 'skipped'
    assert 'DeliveryDuplicate' in metrics.names()


def test_store_reclaims_an_expired_restore_ready_import():
    table = Table()
    store = DurableStore(table=table, ttl_seconds=100, clock=lambda: 500)
    assert store.claim_import('import#x', 'b' * 16, 500, 300) is True
    condition = table.calls[0]['ConditionExpression']
    assert ':restore_ready' in condition
    assert table.calls[0]['ExpressionAttributeValues'][':restore_ready'] == 'restore_ready'


def test_worker_fails_closed_on_an_expired_predispatch_claim(monkeypatch):
    check = Check()
    store, queue = Store(), Queue()
    seed(store, status='processing', attempt_id=ATTEMPT, lease_seconds=-10)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 1, mode='claim'), runtime, check)
    # An expired claim with no visible run may still have an accepted dispatch.
    # The subset fails closed instead of redispatching or rewriting the check.
    assert check.dispatched == []
    assert check.restored == []
    assert store.items[import_key()]['status'] == 'unknown'
    assert last_status(store.delivery) == 'unknown'


def test_worker_reconciles_an_existing_workflow_run(monkeypatch):
    check = Check(runs=[{'id': 7, 'display_title': marker(), 'status': 'in_progress',
                         'html_url': 'https://github.com/run/7'}])
    store, queue = Store(), Queue()
    seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 1), runtime, check)
    assert check.dispatched == []
    assert last_status(store.imports) == 'dispatched'
    assert store.imports[-1][3] == 'https://github.com/run/7'
    assert last_status(store.delivery) == 'completed'
    sent, delay = queue.sent[0]
    assert sent['mode'] == 'watch' and sent['attempt'] == 2 and delay == 240


def test_worker_correlates_the_exact_attempt_not_just_the_check(monkeypatch):
    check = Check(runs=[
        {'id': 6, 'display_title': marker(OTHER_ATTEMPT), 'status': 'completed',
         'conclusion': 'cancelled', 'html_url': 'https://github.com/run/6'},
        {'id': 7, 'display_title': marker(), 'status': 'waiting',
         'html_url': 'https://github.com/run/7'}])
    store, queue = Store(), Queue()
    seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 1, mode='watch'), runtime, check)
    assert check.restored == []
    assert last_status(store.imports) == 'dispatched'
    assert store.imports[-1][3] == 'https://github.com/run/7'
    assert queue.sent[0][0]['attempt'] == 2


@pytest.mark.parametrize('status', ['queued', 'in_progress', 'waiting'])
def test_worker_keeps_a_running_or_approval_waiting_workflow(monkeypatch, status):
    check = Check(runs=[{'id': 7, 'display_title': marker(), 'status': status,
                         'html_url': 'https://github.com/run/7'}])
    store, queue = Store(), Queue()
    seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 1, mode='watch'), runtime, check)
    assert check.restored == []
    assert last_status(store.imports) == 'dispatched'
    assert last_status(store.delivery) == 'completed'
    assert queue.sent[0][0]['mode'] == 'watch'


class FencedStore(Store):
    """Refuse one conditional transition without changing the stored item."""

    def __init__(self, when, **kwargs):
        super().__init__(**kwargs)
        self.when = when
        self.fenced = 0

    def set_import(self, key, status, reason='', run_url='', now=None, lease_seconds=0,
                   attempt_id=None, watch_pending=None, expect=None, restore_safe=None):
        if self.when(status, reason):
            self.fenced += 1
            return False
        return super().set_import(
            key, status, reason, run_url, now=now, lease_seconds=lease_seconds,
            attempt_id=attempt_id, watch_pending=watch_pending, expect=expect,
            restore_safe=restore_safe)


def test_worker_does_not_schedule_after_losing_the_active_write(monkeypatch):
    # Another consumer may settle the attempt between the run lookup and the
    # conditional write. The watch must not enqueue or acknowledge as open.
    check = Check(runs=[{'id': 7, 'display_title': marker(), 'status': 'waiting',
                         'html_url': 'https://github.com/run/7'}])
    store = FencedStore(lambda status, reason: reason.startswith('workflow run is'))
    queue, metrics = Queue(), MetricsRecorder()
    seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    worker.process(message('reconcile', 1, mode='watch'), runtime, check)
    assert store.fenced == 1
    assert queue.sent == []
    assert last_status(store.delivery) == 'skipped'
    assert 'ReconcileFenced' in metrics.names()


def test_worker_stops_the_watch_without_unlocking_an_active_workflow(monkeypatch):
    check = Check(runs=[{'id': 7, 'display_title': marker(), 'status': 'waiting',
                         'html_url': 'https://github.com/run/7'}])
    store, queue = Store(), Queue()
    seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 3, mode='watch'), runtime, check)
    assert check.restored == []
    assert queue.sent == []
    assert last_status(store.delivery) == 'unknown'


def test_worker_fails_closed_at_the_attempt_limit_without_a_visible_run(monkeypatch):
    check = Check()
    store, queue = Store(), Queue()
    key = seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 3, mode='dispatch'), runtime, check)
    assert check.dispatched == []
    # An accepted dispatch whose response was lost can still appear, so absence
    # is not proof; the action stays owned and no check is written.
    assert check.restored == []
    assert store.items[key]['status'] == 'unknown'
    assert last_status(store.delivery) == 'unknown'
    assert queue.sent == []


def test_worker_never_reopens_a_completed_attempt(monkeypatch):
    # A sender may have finalised the import after the watch was enqueued. A
    # delayed watch must not rewrite the terminal item or the check.
    check = Check()
    store = Store()
    key = seed(store, status='completed')
    check.in_progress = True
    check.current_external_id = owned_external()
    queue, metrics = Queue(), MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    worker.process(message('reconcile', 1, mode='watch'), runtime, check)
    assert store.items[key]['status'] == 'completed'
    assert check.patches == [] and check.restored == []
    assert queue.sent == []
    assert last_status(store.delivery) == 'skipped'
    assert 'ReconcileFenced' in metrics.names()


def test_worker_fails_closed_when_no_run_is_visible(monkeypatch):
    check = Check(runs=[])
    store = Store()
    key = seed(store)
    check.in_progress = True
    check.current_external_id = owned_external()
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message('reconcile', 1, mode='watch'), runtime, check)
    assert check.restored == []
    assert check.patches == []
    assert store.items[key]['status'] == 'unknown'
    assert last_status(store.delivery) == 'unknown'


def test_worker_fences_a_superseded_reconciliation(monkeypatch):
    check = Check()
    store = Store()
    seed(store, attempt_id=OTHER_ATTEMPT)
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, metrics=metrics)
    worker.process(message('reconcile', 1, mode='watch', attempt_id=ATTEMPT), runtime, check)
    assert check.patches == [] and check.restored == [] and check.dispatched == []
    assert last_status(store.delivery) == 'skipped'
    assert 'ReconcileFenced' in metrics.names()


def test_worker_refuses_an_older_action_check_when_a_newer_one_exists(monkeypatch):
    pinned = identity()['external_id']
    older = {'id': CHECK_ID, 'name': 'Forge evidence', 'app': {'slug': SLUG},
             'status': 'completed', 'conclusion': 'action_required',
             'external_id': pinned}
    newer = {'id': CHECK_ID + 1, 'name': 'Forge evidence', 'app': {'slug': SLUG},
             'status': 'completed', 'conclusion': 'action_required',
             'external_id': pinned}
    check = Check(checks=[older, newer])
    store = Store()
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message(), runtime, check)
    assert check.dispatched == [] and check.patches == []
    assert last_status(store.delivery) == 'skipped'
    assert 'ImportSkipped' in runtime.metrics.names()


def test_worker_reports_only_transient_batch_items_for_retry(monkeypatch):
    check = Check()
    store = Store(delivery_claims=[TransientError('store down'), False])
    runtime = worker_runtime(monkeypatch, check, store=store)
    event = {'Records': [{'messageId': 'first', 'body': json.dumps(message())},
                         {'messageId': 'second', 'body': json.dumps(message())}]}
    result = worker.handler(event)
    assert result == {'batchItemFailures': [{'itemIdentifier': 'first'}]}


class Conditional(Exception):
    def __init__(self):
        self.response = {'Error': {'Code': 'ConditionalCheckFailedException'}}


class Table:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def update_item(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error

    def get_item(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {'Item': {'pk': kwargs['Key']['pk'], 'status': 'dispatched'}}


def test_store_claims_are_conditional_and_classified():
    table = Table()
    store = DurableStore(table=table, ttl_seconds=100, clock=lambda: 42)
    assert store.claim_delivery('abc', 42) is True
    call = table.calls[0]
    assert call['Key'] == {'pk': 'delivery#abc'}
    assert 'attribute_not_exists(pk)' in call['ConditionExpression']
    assert 'delivery_lease_expires_at' in call['UpdateExpression']
    assert call['ExpressionAttributeValues'][':ttl'] == 142
    assert call['ExpressionAttributeValues'][':lease'] == 342
    table.error = Conditional()
    assert store.claim_delivery('abc', 42) is False
    table.error = RuntimeError('unavailable')
    with pytest.raises(TransientError):
        store.claim_delivery('abc', 42)


def test_store_import_claim_records_and_fences_the_attempt():
    table = Table()
    store = DurableStore(table=table, ttl_seconds=100, clock=lambda: 42)
    assert store.claim_import('import#x', 'a' * 16, 42, 300) is True
    call = table.calls[0]
    assert call['ExpressionAttributeValues'][':attempt'] == 'a' * 16
    assert call['ExpressionAttributeValues'][':lease'] == 342
    assert 'attempt_id = :attempt' not in call['ConditionExpression']
    assert store.set_import('import#x', 'dispatched', attempt_id='b' * 16, now=42) is True
    call = table.calls[1]
    assert 'attempt_id = :attempt' in call['ConditionExpression']
    assert call['ExpressionAttributeValues'][':attempt'] == 'b' * 16
    table.error = Conditional()
    assert store.set_import('import#x', 'dispatched', attempt_id='b' * 16, now=42) is False


def test_store_import_key_is_deterministic_and_scoped():
    first = DurableStore.import_key(REPOSITORY, 34, HEAD, CHECK_ID)
    assert first == DurableStore.import_key(REPOSITORY, 34, HEAD, CHECK_ID)
    assert first.startswith('import#')
    assert first != DurableStore.import_key(REPOSITORY, 35, HEAD, CHECK_ID)
    # A deliberate reimport publishes a fresh check-run ID, which must open a
    # distinct durable import instead of reusing the previous attempt.
    assert first != DurableStore.import_key(REPOSITORY, 34, HEAD, CHECK_ID + 1)


def test_store_reads_the_strongly_consistent_item():
    table = Table()
    store = DurableStore(table=table)
    assert store.import_state('import#x')['status'] == 'dispatched'
    # An eventually consistent read can return a superseded claim and let an
    # old reconciliation overwrite the current attempt.
    assert table.calls[0]['ConsistentRead'] is True


def test_store_set_import_bounds_the_status_it_may_replace():
    table = Table()
    store = DurableStore(table=table, ttl_seconds=100, clock=lambda: 42)
    assert store.set_import('import#x', 'completed', attempt_id='a' * 16, now=42,
                            expect=('dispatched', 'unknown')) is True
    call = table.calls[0]
    # A delayed watch or sender finalise may not reopen a terminal state that
    # another consumer already wrote for the same attempt.
    assert '#status IN (:expect0, :expect1)' in call['ConditionExpression']
    assert call['ExpressionAttributeValues'][':expect0'] == 'dispatched'
    assert call['ExpressionAttributeValues'][':expect1'] == 'unknown'
    assert 'attempt_id = :attempt' in call['ConditionExpression']


def test_store_terminal_overwrite_is_a_conditional_no_op():
    table = Table()
    store = DurableStore(table=table, ttl_seconds=100, clock=lambda: 42)
    # A sender's finalise already wrote completed for this attempt. A delayed
    # watch or restore for the same owner names only unresolved statuses, so its
    # condition can never match the terminal item; DynamoDB then rejects it.
    assert store.set_import('import#x', 'dispatched', attempt_id='a' * 16, now=42,
                            expect=('processing', 'dispatched', 'unknown')) is True
    call = table.calls[0]
    assert 'attempt_id = :attempt' in call['ConditionExpression']
    for terminal in ('completed', 'failed', 'skipped'):
        assert terminal not in call['ExpressionAttributeValues'].values()
    table.error = Conditional()
    assert store.set_import('import#x', 'dispatched', attempt_id='a' * 16, now=42,
                            expect=('processing', 'dispatched', 'unknown')) is False
    table.error = RuntimeError('unavailable')
    with pytest.raises(TransientError):
        store.set_import('import#x', 'dispatched', attempt_id='a' * 16, now=42,
                         expect=('processing',))


def _assert_dynamodb_update_contract(call):
    text = f"{call.get('UpdateExpression', '')} {call.get('ConditionExpression', '')}"
    value_tokens = set(re.findall(r':[A-Za-z0-9_]+', text))
    name_tokens = set(re.findall(r'#[A-Za-z0-9_]+', text))
    values = set(call.get('ExpressionAttributeValues') or {})
    names = set(call.get('ExpressionAttributeNames') or {})
    names_map = call.get('ExpressionAttributeNames') or {}
    assert value_tokens == values, (
        f"{call['Key']}: referenced values {sorted(value_tokens)} != "
        f"supplied {sorted(values)}")
    assert name_tokens == names, (
        f"{call['Key']}: referenced names {sorted(name_tokens)} != "
        f"supplied {sorted(names)}")
    assert all(token.startswith('#') for token in names)
    assert all(isinstance(value, str) and value for value in names_map.values())


def test_store_update_request_contract_covers_every_durable_method():
    # DynamoDB rejects both a referenced-but-missing placeholder and a
    # supplied-but-unused one. Exercise every update path and check the real
    # request contract instead of only asserting a condition substring.
    table = Table()
    store = DurableStore(table=table, ttl_seconds=100, clock=lambda: 42)
    store.claim_delivery('abc', 42)
    store.set_delivery('abc', 'completed', now=42)
    store.claim_import('import#x', 'a' * 16, now=42)
    store.set_import('import#x', 'dispatched', now=42, attempt_id='a' * 16)
    store.set_import('import#x', 'dispatched', now=42, attempt_id='a' * 16,
                     watch_pending=True, restore_safe=True,
                     expect=('processing', 'dispatched'))
    assert len(table.calls) == 5
    for call in table.calls:
        _assert_dynamodb_update_contract(call)


def test_store_rejects_a_malformed_update_request_before_dynamodb():
    table = Table()
    store = DurableStore(table=table, ttl_seconds=100, clock=lambda: 42)
    with pytest.raises(ValueError, match='undefined values'):
        store._update('k', 'SET x = :value', {}, 'attribute_exists(pk)')
    with pytest.raises(ValueError, match='unused values'):
        store._update('k', 'SET x = :value', {':value': 1, ':extra': 2},
                      'attribute_exists(pk)')
    with pytest.raises(ValueError, match='undefined names'):
        store._update('k', 'SET #missing = :value', {':value': 1},
                      'attribute_exists(pk)')
    with pytest.raises(ValueError, match='undefined values'):
        store._update('k', 'SET x = :value', {':value': 1},
                      'attribute_exists(pk) AND attempt_id = :attempt')
    assert table.calls == []


def test_queue_sends_json_and_clamps_delay():
    class Client:
        def __init__(self):
            self.calls = []

        def send_message(self, **kwargs):
            self.calls.append(kwargs)

    client = Client()
    ImportQueue(QUEUE_URL, client=client).send({'v': 1}, delay_seconds=5000)
    assert client.calls[0]['DelaySeconds'] == 900
    assert json.loads(client.calls[0]['MessageBody']) == {'v': 1}


def test_metrics_emit_embedded_metric_format():
    class Stream:
        def __init__(self):
            self.value = ''

        def write(self, value):
            self.value += value

        def flush(self):
            pass

    stream = Stream()
    Metrics(stream=stream, service_version='abc', clock=lambda: 1).emit('Accepted', outcome='ok')
    document = json.loads(stream.value)
    assert document['Service'] == 'forge-import-webhook'
    assert document['Accepted'] == 1
    assert document['Outcome'] == 'ok'
    assert document['_aws']['CloudWatchMetrics'][0]['Metrics'] == [
        {'Name': 'Accepted', 'Unit': 'Count'}]


def test_real_click_payload_matches_the_shared_identity_contract(monkeypatch):
    import forge_import_check as check
    monkeypatch.setenv('FORGE_INGEST_APP_SLUG', SLUG)
    parsed = check.event_identity(click_payload())
    assert parsed == identity()
    for key, value in (('action', 'edited'), ('requested_action', {'identifier': 'x'})):
        broken = click_payload()
        broken[key] = value
        with pytest.raises(ValueError):
            check.event_identity(broken)


def test_workflow_run_name_carries_the_reconciliation_marker():
    import yaml
    workflow = yaml.safe_load(
        (ROOT / '.github' / 'workflows' / 'benchmark-import-pr.yml').read_text())
    assert '(check ${{ inputs.check_run_id }}) attempt ${{ inputs.attempt_id }}' in (
        workflow['run-name'])


def test_app_jwt_is_a_verifiable_rs256_token():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    token = github_app.app_jwt('Iv23liEeSW68ef8lG6H8', pem, now=1_700_000_000)
    header, claims, signature = token.split('.')
    signing_input = f'{header}.{claims}'.encode()
    key.public_key().verify(base64.urlsafe_b64decode(signature + '=='), signing_input,
                            padding.PKCS1v15(), hashes.SHA256())
    decoded = json.loads(base64.urlsafe_b64decode(claims + '=='))
    assert decoded['iss'] == 'Iv23liEeSW68ef8lG6H8'
    assert decoded['exp'] - decoded['iat'] == 600
    assert json.loads(base64.urlsafe_b64decode(header + '==')) == {'alg': 'RS256', 'typ': 'JWT'}


def test_installation_token_is_downscoped_and_cached():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    calls = []

    def transport(method, url, headers, body, timeout=10):
        calls.append((method, url, json.loads(body) if body else None))
        if url.endswith(f'repos/{REPOSITORY}/installation'):
            return 200, {}, json.dumps({'id': 173516576}).encode()
        return 200, {}, json.dumps({'token': 'ghs_token',
                                    'expires_at': '2026-12-09T01:00:00Z'}).encode()

    tokens = github_app.InstallationTokens('client', pem, REPOSITORY, transport=transport,
                                           clock=lambda: 1_700_000_000)
    assert tokens.token() == 'ghs_token'
    assert tokens.token() == 'ghs_token'
    assert len(calls) == 2
    assert calls[1][2]['permissions'] == github_app.INSTALLATION_PERMISSIONS
    assert calls[1][2]['repositories'] == ['inference-playbooks']


def test_github_api_paginates_and_classifies_errors():
    pages = [{'check_runs': [1]}, {'check_runs': [2]}]

    def transport(method, url, headers, body, timeout=10):
        if headers['Authorization'] == 'Bearer down':
            return 503, {}, b''
        if url.endswith('page=2'):
            return 200, {}, json.dumps(pages[1]).encode()
        return 200, {'Link': '<https://api.github.com/next?page=2>; rel="next"'}, \
            json.dumps(pages[0]).encode()

    api = github_app.GitHubApi('token', transport=transport,
                               base_url='https://api.github.com')
    assert api.request('GET', 'repos/x/y/check-runs', paginate=True) == [1, 2]
    rate_limited = github_app.GitHubApi('down', transport=transport)
    with pytest.raises(TransientError):
        rate_limited.request('GET', 'anything')
    with pytest.raises(PermanentError):
        github_app.GitHubApi(
            'token', transport=lambda *a, **k: (403, {}, b'')).request('GET', 'x')
    with pytest.raises(TransientError):
        github_app.GitHubApi(
            'token', transport=lambda *a, **k: (403, {'x-ratelimit-remaining': '0'}, b'')
        ).request('GET', 'x')


def test_github_api_flattens_paginated_comment_lists():
    calls = []

    def transport(method, url, headers, body, timeout=10):
        calls.append(url)
        if url.endswith('page=2'):
            return 200, {}, json.dumps([{'id': 2}]).encode()
        return 200, {'Link': '<https://api.github.com/comments?page=2>; rel="next"'}, \
            json.dumps([{'id': 1}]).encode()

    api = github_app.GitHubApi('token', transport=transport)
    assert api.request('GET', 'repos/x/y/issues/1/comments?per_page=100',
                       paginate=True) == [{'id': 1}, {'id': 2}]
    assert len(calls) == 2


def test_github_api_flattens_paginated_workflow_runs():
    def transport(method, url, headers, body, timeout=10):
        return 200, {}, json.dumps({'total_count': 1,
                                    'workflow_runs': [{'id': 7}]}).encode()

    api = github_app.GitHubApi('token', transport=transport)
    assert api.request('GET', 'repos/x/y/actions/workflows/a.yml/runs',
                       paginate=True) == [{'id': 7}]


def test_github_api_fails_instead_of_truncating_a_long_listing():
    def transport(method, url, headers, body, timeout=10):
        return 200, {'Link': '<https://api.github.com/comments?page=2>; rel="next"'}, b'[]'

    # An incomplete listing is indistinguishable from a missing comment, so the
    # request must fail rather than be treated as a full result.
    api = github_app.GitHubApi('token', transport=transport, max_pages=3)
    with pytest.raises(TransientError):
        api.request('GET', 'repos/x/y/issues/1/comments', paginate=True)


def test_installation_token_rereads_rotated_app_credentials():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    clock = [1_700_000_000]
    provider_calls = []

    def transport(method, url, headers, body, timeout=10):
        if url.endswith(f'repos/{REPOSITORY}/installation'):
            return 200, {}, json.dumps({'id': 173516576}).encode()
        return 200, {}, json.dumps({'token': 'ghs_token',
                                    'expires_at': '2026-12-09T01:00:00Z'}).encode()

    def provider():
        provider_calls.append(True)
        return 'client', pem

    tokens = github_app.InstallationTokens('client', pem, REPOSITORY, transport=transport,
                                           clock=lambda: clock[0], credential_provider=provider)
    assert tokens.token() == 'ghs_token'
    assert len(provider_calls) == 1
    clock[0] += 200_000_000  # comfortably past the cached token expiry
    assert tokens.token() == 'ghs_token'
    # A replacement token uses the freshly read key, not the warm-container copy.
    assert len(provider_calls) == 2


def test_unreadable_installation_token_response_is_retried():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()

    def transport(method, url, headers, body, timeout=10):
        if url.endswith(f'repos/{REPOSITORY}/installation'):
            return 200, {}, json.dumps({'id': 173516576}).encode()
        return 200, {}, b'not-json'

    tokens = github_app.InstallationTokens('client', pem, REPOSITORY, transport=transport,
                                           clock=lambda: 1_700_000_000)
    with pytest.raises(TransientError):
        tokens.token()


def test_invalid_json_secret_is_evicted_so_a_correction_is_observed():
    class Client:
        def __init__(self):
            self.values = {'arn': '{not json'}

        def get_secret_value(self, SecretId):
            return {'SecretString': self.values[SecretId]}

    client = Client()
    secrets = SecretCache(client=client, clock=lambda: 0)
    with pytest.raises(TransientError):
        secrets.json('arn')
    client.values['arn'] = '{"client_id": "fixed"}'
    # The rejected value is not cached for the whole TTL after an operator fix.
    assert secrets.json('arn') == {'client_id': 'fixed'}


def test_private_key_secret_accepts_escaped_newlines():
    pem = '-----BEGIN PRIVATE KEY-----\\nabc\\n-----END PRIVATE KEY-----'
    assert github_app.private_key_from({'private_key': pem}) == (
        '-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n')
    with pytest.raises(PermanentError):
        github_app.private_key_from({'private_key': 'not a key'})


def test_settings_reject_missing_or_malformed_values(monkeypatch):
    for name, value in {'GITHUB_REPOSITORY': REPOSITORY, 'WEBHOOK_SECRET_ARN': WEBHOOK_SECRET_ARN,
                        'QUEUE_URL': QUEUE_URL}.items():
        monkeypatch.setenv(name, value)
    assert ReceiverSettings.from_env().repository == REPOSITORY
    monkeypatch.setenv('GITHUB_REPOSITORY', 'not a repository')
    with pytest.raises(ValueError):
        ReceiverSettings.from_env()
    # Keep the repository valid so this case fails only on the queue URL.
    monkeypatch.setenv('GITHUB_REPOSITORY', REPOSITORY)
    monkeypatch.delenv('QUEUE_URL')
    with pytest.raises(ValueError, match='QUEUE_URL'):
        ReceiverSettings.from_env()


def load_template():
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def intrinsic(loader, node):
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node, deep=True)
        return loader.construct_scalar(node)

    for tag in ('!Ref', '!Sub', '!GetAtt', '!If', '!Equals', '!Not', '!Select',
                '!Join', '!FindInMap', '!Base64', '!GetAZs', '!ImportValue'):
        Loader.add_constructor(tag, intrinsic)
    return yaml.load((INFRA / 'template.yaml').read_text(), Loader=Loader)


def test_template_avoids_vpc_nat_kms_and_provisioned_concurrency():
    template = load_template()
    text = (INFRA / 'template.yaml').read_text()
    assert 'VpcConfig' not in text
    assert 'AWS::EC2::NatGateway' not in text
    assert 'AWS::KMS::Key' not in text
    assert 'ProvisionedConcurrencyConfig' not in text
    resources = template['Resources']
    for name, resource in resources.items():
        if resource['Type'] == 'AWS::Lambda::Function':
            assert resource['Properties']['Runtime'] == 'python3.12', name
    assert (resources['ReceiverFunction']['Properties']
            ['ReservedConcurrentExecutions'] == 'ReceiverReservedConcurrency')
    assert 'ReservedConcurrentExecutions' not in resources['WorkerFunction']['Properties']
    assert template['Parameters']['ReceiverReservedConcurrency']['Default'] == 4


def test_template_applies_bounded_durable_resources():
    template = load_template()
    resources = template['Resources']
    table = resources['IdempotencyTable']['Properties']
    assert table['BillingMode'] == 'PAY_PER_REQUEST'
    assert table['TimeToLiveSpecification'] == {'AttributeName': 'expires_at', 'Enabled': True}
    assert resources['IdempotencyTable']['DeletionPolicy'] == 'Retain'
    queue = resources['ImportQueue']['Properties']
    assert queue['RedrivePolicy']['maxReceiveCount'] == 5
    assert queue['SqsManagedSseEnabled'] is True
    assert resources['ImportQueue']['Properties']['VisibilityTimeout'] == 360
    assert resources['WorkerEventSource']['Properties']['FunctionResponseTypes'] == [
        'ReportBatchItemFailures']
    assert (resources['WorkerEventSource']['Properties']['ScalingConfig']
            ['MaximumConcurrency'] == 'ImportQueueMaximumConcurrency')
    scaling = template['Parameters']['ImportQueueMaximumConcurrency']
    assert scaling['Default'] == 5
    assert scaling['MinValue'] == 2, 'SQS event-source MaximumConcurrency minimum'
    assert scaling['MaxValue'] >= scaling['MinValue']
    assert 'WorkerReservedConcurrency' not in template['Parameters']
    for name in ('ReceiverLogGroup', 'WorkerLogGroup'):
        assert resources[name]['Properties']['RetentionInDays'] == 'LogRetentionDays'
    assert template['Parameters']['LogRetentionDays']['Default'] == 14
    for name in ('WebhookSecret', 'DispatchSecret'):
        assert resources[name]['DeletionPolicy'] == 'Retain'
    routes = {resource['Properties']['RouteKey'] for name, resource in resources.items()
              if resource['Type'] == 'AWS::ApiGatewayV2::Route'}
    assert routes == {'POST /github/webhook', 'GET /health'}


def test_template_iam_stays_least_privilege():
    resources = load_template()['Resources']

    def actions(role):
        values = []
        for statement in role['Properties']['Policies'][0]['PolicyDocument']['Statement']:
            action = statement['Action']
            values.extend(action if isinstance(action, list) else [action])
        return values

    receiver_actions = actions(resources['ReceiverRole'])
    assert 'sqs:SendMessage' in receiver_actions
    assert 'secretsmanager:GetSecretValue' in receiver_actions
    worker_actions = actions(resources['WorkerRole'])
    assert 'dynamodb:PutItem' not in worker_actions
    assert 'iam:*' not in worker_actions
    for action in receiver_actions + worker_actions:
        assert '*' not in action, action
    alarms = [name for name, resource in resources.items()
              if resource['Type'] == 'AWS::CloudWatch::Alarm']
    assert len(alarms) >= 4


def test_package_build_is_deterministic_and_installs_sources(tmp_path):
    digests = []
    for name in ('first', 'second'):
        out = tmp_path / name
        completed = subprocess.run([sys.executable, str(INFRA / 'build.py'), '--sources-only',
                                    '--out', str(out)], check=True, capture_output=True, text=True)
        digests.append(json.loads(completed.stdout)['sha256'])
        with __import__('zipfile').ZipFile(out / 'forge-import-webhook.zip') as archive:
            names = set(archive.namelist())
            assert 'forge_import_webhook/receiver.py' in names
            assert 'forge_import_check.py' in names
            assert 'forge_report_selection.py' in names
            assert not any('__pycache__' in item for item in names)
    assert digests[0] == digests[1]


def test_packaged_handlers_import_from_the_flat_archive(tmp_path):
    import os
    import zipfile
    out = tmp_path / 'build'
    subprocess.run([sys.executable, str(INFRA / 'build.py'), '--sources-only',
                    '--out', str(out)], check=True, capture_output=True, text=True)
    extracted = tmp_path / 'lambda'
    with zipfile.ZipFile(out / 'forge-import-webhook.zip') as archive:
        archive.extractall(extracted)
    # The archive root is the Lambda task root. Drop any PYTHONPATH so a module
    # that only exists in the repository's tools/ directory cannot resolve.
    env = {key: value for key, value in os.environ.items()
           if key not in {'PYTHONPATH', 'PYTHONHOME'}}
    completed = subprocess.run(
        [sys.executable, '-c',
         'import forge_import_webhook.receiver as receiver;'
         'import forge_import_webhook.worker as worker;'
         'assert callable(receiver.handler) and callable(worker.handler)'],
        cwd=extracted, env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_receiver_does_not_repeat_the_payload_in_logs(monkeypatch, caplog):
    queue = Queue()
    receiver_runtime(monkeypatch, queue=queue)
    with caplog.at_level('INFO'):
        receiver.handler(request_event(click_payload()))
    assert 'pull_requests' not in caplog.text
    assert 'requested_action' not in caplog.text
    assert DELIVERY in caplog.text


def test_dispatch_attestation_is_bound_to_the_click_and_verifiable(monkeypatch):
    import forge_import_check as check
    monkeypatch.setenv('FORGE_INGEST_APP_SLUG', SLUG)
    captured = {}

    def fake_github(method, endpoint, payload=None, paginate=False):
        captured.update(method=method, endpoint=endpoint, payload=payload)

    monkeypatch.setattr(check, 'github', fake_github)
    check.dispatch_import(REPOSITORY, identity(), 'maintainer', 123, DELIVERY,
                          secret=DISPATCH_SECRET)
    assert captured['endpoint'] == (
        f'repos/{REPOSITORY}/actions/workflows/benchmark-import-pr.yml/dispatches')
    assert captured['payload']['ref'] == 'main'
    token = captured['payload']['inputs']['import_attestation']
    claims = check.verify_attestation(token, DISPATCH_SECRET, {
        'repository': REPOSITORY, 'pr_number': 34, 'comment_id': 123,
        'check_run_id': CHECK_ID, 'dispatcher': f'{SLUG}[bot]'})
    assert claims['requester'] == 'maintainer'
    assert claims['delivery'] == DELIVERY
    assert claims['run_id'] == RUN and claims['head_sha'] == HEAD

