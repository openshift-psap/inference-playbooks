"""AWS webhook receiver, import worker, durable store, and App client contract."""
import base64
import copy
import hashlib
import hmac
import json
import subprocess
import sys
from pathlib import Path

import pytest

from forge_import_webhook import envelope, github_app, receiver, worker
from forge_import_webhook.errors import PermanentError, TransientError
from forge_import_webhook.queue import ImportQueue, Metrics
from forge_import_webhook.settings import ReceiverSettings, WorkerSettings
from forge_import_webhook.store import DurableStore


REPOSITORY = 'openshift-psap/inference-playbooks'
HEAD = 'a' * 40
RUN = 'd' * 32
WORKSPACE = 'forge-sandbox'
SLUG = 'psap-playbooks-evidence'
CHECK_ID = 900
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


def identity(head=HEAD):
    return {'repository': REPOSITORY, 'number': 34, 'head_sha': head,
            'run_id': RUN, 'workspace': WORKSPACE,
            'external_id': f'forge-import/v1:{REPOSITORY}:34:{RUN}.{WORKSPACE}:{head}',
            'check_run_id': CHECK_ID}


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

    def __init__(self, snapshot=None, state=None, permission='write',
                 live_external_id=None, live_status='completed',
                 dispatch_error=None, runs=None):
        self.identity = identity()
        self.snapshot = snapshot if snapshot is not None else {
            'number': 34, 'head_repository': REPOSITORY, 'head_branch': 'contributor/recipe',
            'head_sha': HEAD}
        self.state = state if state is not None else {
            'state': 'available', **self.identity, 'comment_id': 123,
            'report_url': 'https://github.com/openshift-psap/inference-playbooks/pull/34#issuecomment-123'}
        self.permission = permission
        self.live_external_id = live_external_id or self.identity['external_id']
        self.live_status = live_status
        self.dispatch_error = dispatch_error
        self.runs = runs if runs is not None else []
        self.in_progress = False
        self.patches = []
        self.restored = []
        self.refreshed = []
        self.dispatched = []

    def event_identity(self, payload):
        if payload.get('check_run', {}).get('id') != CHECK_ID:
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
            return {'workflow_runs': copy.deepcopy(self.runs)}
        if endpoint.startswith(f'repos/{REPOSITORY}/check-runs/'):
            if method == 'PATCH':
                self.patches.append(copy.deepcopy(payload))
                self.in_progress = True
                return copy.deepcopy(payload)
            return {'id': CHECK_ID, 'app': {'slug': SLUG},
                    'external_id': self.live_external_id,
                    'status': 'in_progress' if self.in_progress else self.live_status}
        raise AssertionError('unexpected GitHub request: ' + endpoint)

    def importing_payload(self, identity, state):
        return {'name': 'Forge evidence', 'status': 'in_progress',
                'external_id': identity['external_id']}

    def dispatch_import(self, repository, identity, requester, comment_id, delivery, secret=None):
        if self.dispatch_error is not None:
            raise self.dispatch_error
        self.dispatched.append({'repository': repository, 'identity': dict(identity),
                                'requester': requester, 'comment_id': comment_id,
                                'delivery': delivery, 'secret': secret})

    def publish_check(self, repository, number):
        self.refreshed.append((repository, number))

    def restore_action(self, identity, title, summary):
        self.restored.append((identity['check_run_id'], title, summary))


class Store:
    def __init__(self, delivery_claims=None, import_claims=True):
        self.delivery_claims = delivery_claims
        self.import_claims = import_claims
        self.delivery = []
        self.imports = []
        self.delivery_keys = []
        self.import_keys = []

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

    def claim_import(self, key, now=None, lease_seconds=0):
        self.import_keys.append(key)
        return self.import_claims

    def set_import(self, key, status, reason='', run_url='', now=None, lease_seconds=0):
        self.imports.append((key, status, reason, run_url))

    @staticmethod
    def import_key(repository, number, head, check_run_id):
        value = f'{repository}|{number}|{head}|{check_run_id}'.encode()
        return 'import#' + hashlib.sha256(value).hexdigest()[:40]


def worker_runtime(monkeypatch, check, store=None, queue=None, metrics=None):
    from forge_import_webhook.runtime import WorkerRuntime
    runtime = WorkerRuntime(worker_settings(), secrets=Secrets(), store=store or Store(),
                            queue=queue or Queue(), metrics=metrics or MetricsRecorder(),
                            clock=lambda: 1_700_000_000)
    runtime._check = check
    monkeypatch.setattr(worker, 'get_worker_runtime', lambda: runtime)
    return runtime


def message(stage=None, attempt=None):
    value = {'v': 1, 'delivery': DELIVERY, 'received_at': 1_700_000_000,
             'event': 'check_run', 'payload': click_payload()}
    if stage is not None:
        value['stage'] = stage
    if attempt is not None:
        value['attempt'] = attempt
    return value


def last_status(entries):
    return entries[-1][1] if entries else None


def test_worker_dispatches_a_validated_click_with_attested_secret(monkeypatch):
    check = Check()
    store = Store()
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.patches and check.patches[0]['status'] == 'in_progress'
    assert check.dispatched[0]['requester'] == 'maintainer'
    assert check.dispatched[0]['secret'] == DISPATCH_SECRET
    assert check.dispatched[0]['comment_id'] == 123
    assert last_status(store.imports) == 'dispatched'
    assert last_status(store.delivery) == 'completed'
    assert 'ImportDispatched' in metrics.names()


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


def test_worker_queues_reconciliation_when_dispatch_is_ambiguous(monkeypatch):
    check = Check(dispatch_error=TransientError('timed out'))
    store, queue = Store(), Queue()
    metrics = MetricsRecorder()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue, metrics=metrics)
    worker.process(message(), runtime, check)
    assert check.restored == []
    sent, delay = queue.sent[0]
    assert sent['stage'] == 'reconcile' and sent['attempt'] == 1
    assert delay == 120
    assert last_status(store.imports) == 'unknown'
    assert last_status(store.delivery) == 'unknown'
    assert 'DispatchAmbiguous' in metrics.names()


def test_worker_reconciles_an_existing_workflow_run(monkeypatch):
    check = Check(runs=[{'id': 7, 'display_title': 'Forge import PR #34 (check 900)',
                         'html_url': 'https://github.com/run/7'}])
    store = Store()
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message('reconcile', 1), runtime, check)
    assert check.dispatched == []
    assert last_status(store.imports) == 'dispatched'
    assert store.imports[-1][3] == 'https://github.com/run/7'
    assert last_status(store.delivery) == 'completed'


def test_worker_stops_reconciliation_at_the_attempt_limit(monkeypatch):
    check = Check()
    store = Store()
    runtime = worker_runtime(monkeypatch, check, store=store)
    worker.process(message('reconcile', 3), runtime, check)
    assert check.dispatched == []
    assert check.restored and 'outcome unknown' in check.restored[0][1]
    assert last_status(store.delivery) == 'failed'


def test_worker_redispatches_after_an_ambiguous_first_attempt(monkeypatch):
    check = Check()
    store, queue = Store(), Queue()
    runtime = worker_runtime(monkeypatch, check, store=store, queue=queue)
    worker.process(message('reconcile', 1), runtime, check)
    assert check.dispatched and check.dispatched[0]['delivery'] == DELIVERY
    assert last_status(store.delivery) == 'completed'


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


def test_store_import_key_is_deterministic_and_scoped():
    first = DurableStore.import_key(REPOSITORY, 34, HEAD, CHECK_ID)
    assert first == DurableStore.import_key(REPOSITORY, 34, HEAD, CHECK_ID)
    assert first.startswith('import#')
    assert first != DurableStore.import_key(REPOSITORY, 35, HEAD, CHECK_ID)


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
    assert '(check ${{ inputs.check_run_id }})' in workflow['run-name']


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
    monkeypatch.delenv('QUEUE_URL')
    with pytest.raises(ValueError):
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
        return [statement['Action'] for statement in
                role['Properties']['Policies'][0]['PolicyDocument']['Statement']]
    receiver_actions = actions(resources['ReceiverRole'])
    assert 'sqs:SendMessage' in receiver_actions
    assert 'secretsmanager:GetSecretValue' in receiver_actions
    worker_actions = actions(resources['WorkerRole'])
    assert 'dynamodb:PutItem' not in worker_actions
    assert 'iam:*' not in worker_actions
    assert not any('*' in action for action in worker_actions if isinstance(action, str))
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

