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
                  delivery_ttl_seconds=2_592_000,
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
    assert message['stage'] == 'dispatch'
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


def recovery_payload(check_id=CHECK_ID, comment_id=100):
    sender = {'id': 42, 'login': 'maintainer', 'type': 'User'}
    return {
        'action': 'created', 'repository': {'full_name': REPOSITORY}, 'sender': sender,
        'issue': {'number': 34, 'pull_request': {'url': 'https://api.github.com/example'}},
        'comment': {'body': f'/recover-forge-import {check_id}', 'user': dict(sender),
                    'id': comment_id},
    }


def test_receiver_recovers_only_from_a_signed_new_pr_comment(monkeypatch):
    queue = Queue()
    receiver_runtime(monkeypatch, queue=queue)
    payload = recovery_payload()
    event = request_event(payload, event='issue_comment')
    assert receiver.handler(event)['statusCode'] == 202
    assert queue.sent[0][0]['stage'] == 'recover'
    event['headers']['X-Hub-Signature-256'] = 'sha256=' + '0' * 64
    assert receiver.handler(event)['statusCode'] == 401
    payload['action'] = 'edited'
    assert receiver.handler(request_event(payload, event='issue_comment'))['statusCode'] == 204
    payload['action'] = 'created'
    payload['comment']['user']['id'] = 7
    assert receiver.handler(request_event(payload, event='issue_comment'))['statusCode'] == 400
    assert len(queue.sent) == 1


class ExecutionStore:
    """In-memory compare-and-set, with hooks for deliberate interleavings."""
    execution_key = staticmethod(DurableStore.execution_key)

    def __init__(self):
        self.rows = {}
        self.deliveries = {}
        self.before_update = None

    def claim_delivery(self, delivery, now):
        if self.deliveries.get(delivery) not in {None, 'retry'}:
            return False
        self.deliveries[delivery] = 'processing'
        return True

    def set_delivery(self, delivery, status, reason, now):
        self.deliveries[delivery] = status

    def execution_state(self, key):
        return copy.deepcopy(self.rows.get(key))

    def claim_execution(self, key, identity, attempt_id, delivery, received_at):
        row = self.rows.get(key)
        check_id = identity['check_run_id']
        if row and (row['status'] != 'released' or check_id <= row['check_id']
                    or check_id < row['next_check_id'] or received_at <= row['released_at']):
            return False
        self.rows[key] = {'attempt_id': attempt_id, 'status': 'claiming',
                          'check_id': check_id, 'action_check_id': check_id,
                          'selection': identity['external_id'],
                          'delivery_id': delivery}
        return True

    def advance_execution(self, key, owner, status, **fields):
        if self.before_update:
            self.before_update(status)
        row = self.rows[key]
        if any(row.get(field) != owner.get(field) for field in
               ('attempt_id', 'status', 'check_id', 'admitted_run')):
            return False
        row.update(status=status, **fields)
        return True

    def admit_execution(self, key, check_id, attempt_id, run_id, now):
        row = self.rows.get(key)
        if (not row or row['check_id'] != check_id or row['attempt_id'] != attempt_id
                or row['status'] not in {'sending', 'dispatched', 'uncertain'}
                or row['attestation_deadline'] < now
                or row.get('admitted_run', run_id) != run_id
                or row.get('dispatched_run', run_id) != run_id):
            return False
        row['admitted_run'] = run_id
        return True


class ImportService:
    """Run the production worker, checker and REST client against fake GitHub."""
    def __init__(self, monkeypatch):
        import forge_import_check as check
        from forge_import_webhook.runtime import WorkerRuntime

        self.check = check
        self.now = 1_700_000_000
        self.head = HEAD
        self.open = True
        self.checks = {}
        self.action_ids = {}
        self.click_messages = {}
        self.recovery_messages = {}
        self.runs = {}
        self.posts = []
        self.patches = []
        self.next_check_id = CHECK_ID
        self.permission = 'write'
        self.imported = False
        self.dispatch_error = None
        self.after_dispatch = None
        self.after_patch = None
        self.after_get = None
        self.after_list = None
        self.before_post_check = None
        self.after_post_check = None
        self.list_pages = None
        self.queue = Queue()
        self.store = ExecutionStore()
        self.key = self.store.execution_key(REPOSITORY, 34)
        api = github_app.GitHubApi('fake-installation-token', transport=self.transport)
        self.runtime = WorkerRuntime(worker_settings(action_enabled=True), secrets=Secrets(),
                                     store=self.store, queue=self.queue, api=api,
                                     metrics=MetricsRecorder(), clock=lambda: self.now)
        monkeypatch.setenv('FORGE_INGEST_APP_SLUG', SLUG)
        monkeypatch.setattr(check, 'github', api.request)
        monkeypatch.setattr(check, 'discover', self.discover)
        monkeypatch.setattr(worker, 'get_worker_runtime', lambda: self.runtime)
        monkeypatch.setattr(self.runtime, 'check_module', lambda: check)
        self.publish()

    @property
    def owner(self):
        return self.store.execution_state(self.key)

    def discover(self, repository, number):
        if not self.open:
            return {'repository': repository, 'number': number, 'head_sha': None, 'state': 'closed'}
        return {**identity(head=self.head), 'state': 'imported' if self.imported else 'available',
                'comment_id': 123, 'report_url': 'https://github.com/report'}

    def publish(self):
        return self.check.publish_check(REPOSITORY, 34)['check_run_id']

    def add_check(self, head=HEAD, enabled=True):
        """Simulate duplicate publisher creations or an independent head update."""
        state = {**self.discover(REPOSITORY, 34), 'head_sha': head}
        return self._post_check(self.check.check_payload(state, enabled))['id']

    def _post_check(self, body):
        if self.before_post_check:
            self.before_post_check()
        check_id = self.next_check_id
        self.next_check_id += 1
        # Checks REST reads omit actions even if the creation included them.
        self.checks[check_id] = {**body, 'id': check_id, 'app': {'slug': SLUG}}
        self.checks[check_id].pop('actions', None)
        self.action_ids[check_id] = body['external_id']
        if self.after_post_check:
            self.after_post_check()
        return self.checks[check_id]

    def transport(self, method, url, headers, body, timeout):
        from urllib.parse import parse_qs, urlsplit

        parsed = urlsplit(url)
        endpoint = parsed.path.removeprefix(f'/repos/{REPOSITORY}')
        response_headers = {}
        status = 200
        if endpoint.endswith('/permission'):
            result = {'permission': self.permission}
        elif endpoint.startswith('/commits/') and endpoint.endswith('/check-runs'):
            head = endpoint.split('/')[2]
            result = {'check_runs': [item for item in self.checks.values() if item['head_sha'] == head]}
        elif endpoint == '/check-runs':
            assert method == 'POST'
            result = self._post_check(json.loads(body))
        elif endpoint.startswith('/check-runs/'):
            check_id = int(endpoint.split('/')[-1])
            if method == 'PATCH':
                update = json.loads(body)
                self.patches.append((check_id, update))
                self.checks[check_id].update(update)
                assert 'conclusion' not in update or isinstance(update['conclusion'], str)
                if self.checks[check_id].get('conclusion'):
                    self.checks[check_id]['status'] = 'completed'
                if self.after_patch:
                    self.after_patch()
            result = dict(self.checks[check_id])
            if method == 'GET' and self.after_get:
                self.after_get()
        elif endpoint.endswith('/dispatches'):
            request = json.loads(body)
            assert request['ref'] == 'main' and request['return_run_details'] is True
            self.posts.append(request)
            if self.after_dispatch:
                self.after_dispatch()
            if self.dispatch_error:
                raise self.dispatch_error
            result = {'workflow_run_id': len(self.posts) + 100}
        elif endpoint.startswith('/actions/runs/'):
            result = self.runs.get(int(endpoint.split('/')[-1]))
            if not result:
                status = 404
        elif endpoint.endswith('/runs'):
            values = list(self.runs.values())
            result = {'workflow_runs': values, 'total_count': len(values)}
            if self.list_pages is not None:
                page = int(parse_qs(parsed.query).get('page', ['1'])[0])
                result = self.list_pages[page - 1]
                if page < len(self.list_pages):
                    response_headers['Link'] = f'<{url}&page={page + 1}>; rel="next"'
            if self.after_list:
                self.after_list()
        else:
            raise AssertionError(f'unexpected GitHub call: {method} {url}')
        return status, response_headers, json.dumps(result).encode()

    def new_run(self, status='completed', conclusion='cancelled', run_id=101):
        check_id = self.owner['check_id']
        attempt = self.owner['attempt_id']
        self.runs[run_id] = {
            'id': run_id, 'event': 'workflow_dispatch', 'head_branch': 'main',
            'path': '.github/workflows/benchmark-import-pr.yml', 'status': status,
            'conclusion': conclusion, 'display_title': (
                f'Forge import PR #34 (check {check_id}) attempt {attempt}'),
        }
        return self.runs[run_id]

    def click(self, delivery=DELIVERY, check_id=CHECK_ID, received_at=None):
        if delivery not in self.click_messages:
            click = click_payload(check_id, head=self.checks[check_id]['head_sha'],
                                  external_id=self.action_ids[check_id])
            self.click_messages[delivery] = envelope.message(click, delivery, received_at or self.now)
        worker.process(self.click_messages[delivery], self.runtime, self.check)

    def recover(self, delivery='recover-1', check_id=CHECK_ID):
        if delivery not in self.recovery_messages:
            self.recovery_messages[delivery] = {
                'v': 1, 'stage': 'recover', 'delivery': delivery,
                'payload': recovery_payload(check_id, 100 + len(self.recovery_messages)),
            }
        worker.process(self.recovery_messages[delivery], self.runtime, self.check)

    def watch(self, index=-1):
        worker.process(self.queue.sent[index][0], self.runtime, self.check)

    def admit(self, run_id=101, secret=DISPATCH_SECRET):
        payload = {'repository': REPOSITORY, 'pr_number': 34, 'check_id': self.owner['check_id'],
                   'attempt_id': self.owner['attempt_id'], 'run_id': run_id}
        body = json.dumps(payload)
        signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        return worker.handler({'rawPath': worker.ADMISSION_PATH, 'body': body,
                               'headers': {'X-Forge-Admission-Signature': 'sha256=' + signature}})[
            'statusCode']


@pytest.fixture
def service(monkeypatch):
    return ImportService(monkeypatch)


def test_separate_execution_identity_binds_dispatch_admission_and_outcome(service, monkeypatch):
    from datetime import datetime, timezone

    monkeypatch.setattr(service.check, 'utcnow',
                        lambda: datetime.fromtimestamp(service.now, timezone.utc))
    service.click()
    owner = service.owner
    execution = owner['check_id']
    assert owner['action_check_id'] == CHECK_ID and execution > CHECK_ID
    action = copy.deepcopy(service.checks[CHECK_ID])
    assert action['status'] == 'completed' and action['conclusion'] == 'neutral'
    assert action['actions'] == []
    assert service.checks[execution]['status'] == 'in_progress'
    assert not service.checks[execution].get('conclusion')
    inputs = service.posts[0]['inputs']
    claims = service.check.verify_attestation(inputs['import_attestation'], DISPATCH_SECRET, {
        'check_run_id': execution, 'attempt_id': owner['attempt_id']})
    assert claims['check_run_id'] != CHECK_ID
    assert not service.store.admit_execution(service.key, CHECK_ID, owner['attempt_id'], 101, service.now)
    assert service.admit() == 204
    service.click('duplicate-original-click')
    assert len(service.posts) == 1 and len(service.checks) == 2
    target = {'repository': REPOSITORY, 'pr_number': 34, 'check_run_id': execution,
              'head_sha': HEAD, 'run_id': RUN, 'workspace': WORKSPACE,
              'attempt_id': owner['attempt_id']}
    plan = {**target, 'mode': 'unchanged', 'tested_revision': HEAD}
    service.check.report_outcome(target, plan, '', 'https://github.com/example/actions/runs/101',
                                 'success', 'skipped', 'success')
    result = copy.deepcopy(service.checks[execution])
    service.new_run('completed', 'success')
    service.recover(check_id=execution)
    assert service.owner['status'] == 'released'
    assert service.owner['next_check_id'] > execution
    assert service.checks[execution] == result and service.checks[CHECK_ID] == action
    service.check.report_outcome(target, plan, '', 'https://github.com/example/actions/runs/101',
                                 'failure', 'failure', 'failure')
    assert service.checks[execution] == result


@pytest.mark.parametrize('failure', ['timeout', 'crash'])
def test_execution_creation_lost_response_never_replays_or_dispatches(service, failure):
    def lose_response():
        service.after_post_check = None
        if failure == 'timeout':
            raise TransientError('creation accepted, response lost')
        raise RuntimeError('worker terminated after check creation')

    service.after_post_check = lose_response
    if failure == 'crash':
        with pytest.raises(RuntimeError):
            service.click()
    else:
        service.click()
    assert service.owner['status'] == 'claiming'
    assert service.owner['check_id'] == service.owner['action_check_id'] == CHECK_ID
    assert len(service.checks) == 2 and not service.posts
    orphan = copy.deepcopy(service.checks[CHECK_ID + 1])
    service.click('redelivered-original')
    assert len(service.checks) == 2 and not service.posts
    service.recover()
    assert service.owner['status'] == 'released'
    assert service.owner['next_check_id'] > CHECK_ID + 1
    assert service.checks[CHECK_ID + 1] == orphan
    assert not service.posts


def test_recovery_between_execution_creation_and_binding_fences_returned_id(service):
    def recover_before_bind():
        service.after_post_check = None
        service.recover()

    service.after_post_check = recover_before_bind
    service.click()
    assert service.owner['status'] == 'released'
    assert service.owner['check_id'] == CHECK_ID
    assert not service.posts and not service.queue.sent
    assert service.checks[CHECK_ID + 1]['status'] == 'in_progress'
    assert service.owner['next_check_id'] > CHECK_ID + 1
    assert not service.store.admit_execution(service.key, CHECK_ID + 1,
                                             service.owner['attempt_id'], 101, service.now)


def test_late_creation_result_cannot_replace_a_successor_owner(service):
    def replace_before_bind():
        service.after_post_check = None
        service.recover()
        service.now += 1
        service.click('new-owner', service.owner['next_check_id'])

    service.after_post_check = replace_before_bind
    service.click()
    assert service.owner['status'] == 'dispatched'
    assert service.owner['action_check_id'] == CHECK_ID + 2
    assert service.owner['check_id'] == CHECK_ID + 3
    assert len(service.posts) == 1
    assert service.posts[0]['inputs']['check_run_id'] == str(CHECK_ID + 3)
    assert service.checks[CHECK_ID + 1]['status'] == 'in_progress'


def test_lost_binding_acknowledgement_never_dispatches_on_redelivery(service):
    def lose_binding_ack(status):
        if status == 'claiming':
            service.store.before_update = None
            service.store.rows[service.key]['check_id'] = CHECK_ID + 1
            raise TransientError('binding accepted; response lost')

    service.store.before_update = lose_binding_ack
    service.click()
    assert service.owner['check_id'] == CHECK_ID + 1
    service.click('retry-binding')
    assert not service.posts and len(service.checks) == 2
    service.recover()
    assert service.owner['status'] == 'released'
    assert not service.posts


@pytest.mark.parametrize('attempt_written', [False, True])
def test_legacy_claiming_row_recovers_without_reopening_completed_check(service, attempt_written):
    service.store.rows[service.key] = {
        'attempt_id': ATTEMPT, 'status': 'claiming', 'check_id': CHECK_ID,
        'selection': service.action_ids[CHECK_ID], 'delivery_id': DELIVERY}
    if attempt_written:
        service.checks[CHECK_ID]['external_id'] += f':{ATTEMPT}'
    legacy = copy.deepcopy(service.checks[CHECK_ID])
    service.recover()
    assert service.owner['status'] == 'released'
    assert service.checks[CHECK_ID] == legacy
    assert service.checks[service.owner['next_check_id']]['conclusion'] == 'action_required'
    assert not service.posts and not service.patches


@pytest.mark.parametrize('change_head', [False, True])
def test_atomic_pr_claim_prevents_cross_check_dispatch_and_delayed_clicks(service, change_head):
    def concurrent_click():
        service.after_patch = None
        service.head = 'b' * 40 if change_head else HEAD
        newer = service.add_check(head=service.head)
        service.click('other-check', newer)
        assert not service.posts

    service.after_patch = concurrent_click
    service.click()
    assert len(service.posts) == 1
    service.click()  # Same delivery.
    service.click('same-obsolete-button')  # New delivery, same consumed check.
    assert len(service.posts) == 1
    service.new_run()
    service.recover()
    assert service.owner['status'] == 'released'
    previous_click = service.owner['released_at'] - 1
    replacement_id = service.owner['next_check_id']
    service.now += 1
    service.click('old-in-flight-button', replacement_id - 1)
    service.click('before-release', replacement_id, received_at=previous_click)
    assert len(service.posts) == 1
    service.click('intentional-reimport', replacement_id)
    assert len(service.posts) == 2
    assert service.posts[1]['inputs']['check_run_id'] == str(service.owner['check_id'])
    assert service.owner['action_check_id'] == replacement_id


def test_recovery_fences_worker_before_post_and_preserves_old_check(service):
    def recover_during_claim():
        service.after_patch = None
        service.recover()

    service.after_patch = recover_during_claim
    service.click()
    assert not service.posts
    assert service.owner['status'] == 'released'
    assert service.checks[CHECK_ID]['conclusion'] == 'neutral'
    assert len(service.patches) == 1


def test_execution_created_and_bound_confirmation_get_failed_then_recover(service):
    def fail_confirmation():
        service.after_get = None
        raise TransientError('confirmation GET unavailable')

    service.after_patch = lambda: setattr(service, 'after_get', fail_confirmation)
    service.click()
    assert service.owner['status'] == 'claiming'
    assert service.checks[service.owner['check_id']]['status'] == 'in_progress'
    assert service.posts == []
    service.recover()
    assert service.owner['status'] == 'released'
    successor = service.owner['next_check_id']
    assert service.checks[successor]['conclusion'] == 'action_required'
    service.recover('replayed-after-release')
    service.now += 1
    service.after_patch = None
    service.click('new-click', successor)
    service.recover('replayed-after-successor')
    assert service.owner['action_check_id'] == successor and len(service.posts) == 1


@pytest.fixture
def confirmation_reads(service, monkeypatch):
    """Return the configured HTTP statuses only for the bound execution GET."""
    def simulate(statuses):
        reads = []
        execution_id = CHECK_ID + 1

        def transport(method, url, headers, body, timeout):
            if method == 'GET' and url.endswith(f'/check-runs/{execution_id}'):
                assert service.owner['check_id'] == execution_id
                reads.append(execution_id)
                if len(reads) <= len(statuses) and statuses[len(reads) - 1] == 404:
                    return 404, {}, b''
            return service.transport(method, url, headers, body, timeout)

        monkeypatch.setattr(service.runtime.api, '_transport', transport)
        return reads

    return simulate


@pytest.mark.parametrize('statuses, expected_state, dispatches', [
    ([404, 200], 'dispatched', 1),
    ([404, 404, 404], 'claiming', 0),
])
def test_bounded_confirmation_reads(service, monkeypatch, confirmation_reads, statuses,
                                    expected_state, dispatches):
    reads = confirmation_reads(statuses)
    sleeps = []
    monkeypatch.setattr(worker.time, 'sleep', sleeps.append)
    service.click()
    assert len(reads) == len(statuses)
    assert len(sleeps) == len(statuses) - 1
    assert service.owner['status'] == expected_state
    service.click()
    assert len(service.posts) == dispatches
    assert len(service.checks) == 2


def test_recovery_during_confirmation_retry_fences_sending(service, monkeypatch, confirmation_reads):
    reads = confirmation_reads([404])

    def recover_during_sleep(delay):
        assert len(reads) == 1 and service.owner['status'] == 'claiming'
        service.recover()

    monkeypatch.setattr(worker.time, 'sleep', recover_during_sleep)
    service.click()
    assert service.owner['status'] == 'released'
    assert service.owner['next_check_id'] > CHECK_ID + 1
    assert not service.posts and not service.queue.sent


def test_crash_after_reserving_post_never_allows_redelivery_to_dispatch(service):
    def lost_worker():
        raise RuntimeError('worker terminated after the POST')

    service.after_dispatch = lost_worker
    with pytest.raises(RuntimeError):
        service.click()
    assert service.owner['status'] == 'sending'
    assert len(service.posts) == 1
    service.now += 901
    service.new_run('waiting', None)
    service.recover()
    assert service.owner['status'] == 'sending'
    service.click('same-check-new-delivery')
    assert len(service.posts) == 1
    service.runs[101].update(status='completed', conclusion='cancelled')
    service.recover('confirmed-terminal')
    assert service.owner['status'] == 'released'


def test_worker_admission_callback_uses_actual_signed_workflow_run_id(service, monkeypatch):
    class Response:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    class Opener:
        def open(self, request, timeout):
            assert request.get_method() == 'POST' and timeout == 10
            result = worker.handler({'rawPath': worker.ADMISSION_PATH, 'body': request.data.decode(),
                                     'headers': dict(request.header_items())})
            return Response(result['statusCode'])

    monkeypatch.setattr(service.check, 'build_opener', lambda *_: Opener())
    service.click()
    claims = {'repository': REPOSITORY, 'pr_number': 34, 'check_run_id': service.owner['check_id'],
              'attempt_id': service.owner['attempt_id']}
    url = 'https://example.test' + worker.ADMISSION_PATH
    service.check.admit_dispatch(url, 101, claims, DISPATCH_SECRET)
    assert service.owner['admitted_run'] == 101
    with pytest.raises(ValueError, match='did not admit'):
        service.check.admit_dispatch(url, 102, claims, DISPATCH_SECRET)
    with pytest.raises(ValueError, match='configure'):
        service.check.admit_dispatch(url.replace('https:', 'http:'), 101, claims, DISPATCH_SECRET)


def test_terminal_report_accepted_even_if_reporter_failed_and_read_was_stale(service):
    service.click()
    assert service.admit() == 204
    run = service.new_run()
    run['conclusion'] = 'failure'  # The reporter failed after GitHub accepted its PATCH.

    def outcome_after_last_read():
        service.after_get = None
        service.checks[service.owner['check_id']].update(status='completed', conclusion='success')

    service.after_get = outcome_after_last_read
    service.imported = True
    service.recover()
    assert service.checks[service.owner['check_id']]['conclusion'] == 'success'
    assert service.owner['status'] == 'released'
    assert service.checks[service.owner['next_check_id']]['external_id'].split(':')[3].startswith('imported.')
    assert [check_id for check_id, _ in service.patches] == [CHECK_ID]
    service.watch(0)
    assert len(service.checks) == 3


@pytest.mark.parametrize('status', ['waiting', 'pending', 'queued', 'in_progress', 'unknown'])
def test_known_active_or_approval_waiting_run_never_expires_the_pr_owner(service, status):
    service.click()
    service.new_run(status=status, conclusion=None)
    service.now += 2_592_001
    service.recover()
    service.watch()
    assert service.owner['status'] == 'dispatched'
    assert len(service.checks) == 2
    assert service.admit() == 409
    # Even a report that has already landed cannot prove the run is terminal.
    service.checks[service.owner['check_id']].update(status='completed', conclusion='success')
    refreshed = service.publish()
    service.click('click-while-run-is-owned', refreshed)
    assert service.owner['status'] == 'dispatched'
    assert service.owner['check_id'] == CHECK_ID + 1
    assert len(service.posts) == 1


def test_late_approval_expires_without_reauthorization_or_dispatch(service):
    service.click()
    run = service.new_run('waiting', None)
    service.now += 901
    service.recover()
    assert service.owner['status'] == 'dispatched'
    assert service.admit() == 409
    run.update(status='completed', conclusion='failure')
    replay = dict(service.recovery_messages['recover-1'], delivery='different-envelope-id')
    worker.process(replay, service.runtime, service.check)
    assert service.owner['status'] == 'dispatched'
    service.recover('post-expiry-terminal')
    assert service.owner['status'] == 'released'
    assert len(service.posts) == 1


def test_fresh_click_reconciles_a_report_after_the_last_watch(service):
    service.click()
    run = service.new_run('waiting', None)
    for index in range(service.runtime.settings.max_dispatch_attempts):
        service.now += service.queue.sent[index][1]
        service.watch(index)
    assert len(service.queue.sent) == service.runtime.settings.max_dispatch_attempts
    service.now += 60
    assert service.admit() == 204
    run.update(status='completed', conclusion='success')
    target = {'repository': REPOSITORY, 'pr_number': 34, 'check_run_id': service.owner['check_id'],
              'head_sha': HEAD, 'run_id': RUN, 'workspace': WORKSPACE,
              'attempt_id': service.owner['attempt_id']}
    plan = {**target, 'mode': 'unchanged', 'tested_revision': HEAD}
    service.check.report_outcome(target, plan, '', 'https://github.com/example/actions/runs/101',
                                 'success', 'skipped', 'success')
    outcome = copy.deepcopy(service.checks[service.owner['check_id']])
    assert outcome['output']['title'] == 'Evidence already current'

    refreshed = service.publish()
    service.permission = 'read'
    service.click('unauthorized-late-click', refreshed)
    assert service.owner['status'] == 'dispatched'
    service.permission = 'write'
    service.click('settle-late-report', refreshed)
    assert service.owner['status'] == 'released'
    successor = service.owner['next_check_id']
    assert successor > refreshed
    assert service.checks[target['check_run_id']] == outcome
    assert len(service.posts) == 1
    assert [check_id for check_id, _ in service.patches] == [CHECK_ID, target['check_run_id']]

    service.now += 1
    service.click('settle-late-report', refreshed)  # A redelivery cannot dispatch.
    service.click('click-superseded', refreshed)
    assert len(service.posts) == 1
    service.click('click-fresh-successor', successor)
    assert len(service.posts) == 2


def test_terminal_run_without_report_still_needs_explicit_recovery(service):
    service.click()
    service.new_run()
    service.head = 'b' * 40
    refreshed = service.publish()
    service.click('click-without-report', refreshed)
    assert service.owner['status'] == 'dispatched'
    assert len(service.posts) == 1
    service.recover()
    assert service.owner['status'] == 'released'


def test_ambiguous_dispatch_requires_expiry_and_a_fresh_click(service):
    service.dispatch_error = TransientError('lost dispatch response')
    service.click()
    service.watch()
    service.recover()
    assert service.owner['status'] == 'uncertain'
    assert len(service.posts) == 1
    service.now += 901
    service.recover('after-expiry')
    assert service.owner['status'] == 'released'
    assert service.admit() == 409
    assert len(service.posts) == 1
    service.dispatch_error = None
    service.now += 1
    service.click('fresh-authorization', service.owner['next_check_id'])
    assert len(service.posts) == 2


def test_recovery_follows_all_pages_and_rejects_a_truncated_listing(service):
    service.dispatch_error = TransientError('lost dispatch response')
    service.click()
    matching = service.new_run('waiting', None)
    unrelated = {**matching, 'id': 33, 'display_title': matching['display_title'] + 'other'}
    service.now += 901
    service.list_pages = [{'workflow_runs': [unrelated], 'total_count': 2}]
    with pytest.raises(TransientError, match='truncated'):
        service.recover()
    service.list_pages.append({'workflow_runs': [matching], 'total_count': 2})
    service.recover()
    assert service.owner['status'] == 'uncertain'
    matching.update(status='completed', conclusion='cancelled')
    service.recover('now-terminal')
    assert service.owner['status'] == 'released'


def test_pending_workflow_admission_wins_race_against_recovery(service):
    service.dispatch_error = TransientError('lost dispatch response')
    service.click()
    service.new_run('cancelled', 'cancelled', run_id=102)
    service.runs[102]['status'] = 'completed'
    service.after_list = lambda: service.admit(run_id=101)
    service.recover()
    assert service.owner['status'] == 'uncertain'
    assert service.owner['admitted_run'] == 101
    assert len(service.checks) == 2
    assert service.admit(run_id=102) == 409
    assert service.admit(secret='wrong') == 401


def test_lost_watch_handoff_redelivers_without_another_dispatch(service):
    service.queue.error = TransientError('queue unavailable')
    with pytest.raises(TransientError):
        service.click()
    assert service.owner['watch_pending'] is True
    service.queue.error = None
    service.head = 'b' * 40
    service.permission = 'read'
    service.click()
    assert service.owner['watch_pending'] is False
    assert len(service.posts) == len(service.queue.sent) == 1
    service.new_run()
    service.checks[service.owner['check_id']].update(status='completed', conclusion='success')
    service.watch()
    assert service.owner['status'] == 'released'
    assert service.checks[service.owner['next_check_id']]['head_sha'] == service.head


def test_overlapping_watch_handoffs_produce_one_effective_watch(service, monkeypatch):
    service.queue.error = TransientError('queue unavailable')
    with pytest.raises(TransientError):
        service.click()
    service.queue.error = None
    original_send = service.queue.send

    def overlapping_send(message, delay_seconds):
        assert service.owner['watch_pending']
        monkeypatch.setattr(service.queue, 'send', original_send)
        # The second delivery sees the still-pending flag before either send
        # has been acknowledged by the first delivery.
        service.click('second-handoff')
        original_send(message, delay_seconds)

    monkeypatch.setattr(service.queue, 'send', overlapping_send)
    service.click()
    assert len(service.posts) == 1
    assert len(service.queue.sent) == 2
    first, second = (message for message, _ in service.queue.sent)
    assert first['delivery'] == second['delivery'] == DELIVERY
    # Even an independently constructed queue delivery uses the same logical
    # attempt and ordinal. Only one first watch may schedule a second watch.
    second['delivery'] = 'another-sqs-envelope'
    service.new_run(status='waiting', conclusion=None)
    service.watch(0)
    service.watch(1)
    assert [message['iteration'] for message, _ in service.queue.sent] == [1, 1, 2]


def test_empty_workflow_listing_observations_honor_the_real_queue_budget(service):
    service.dispatch_error = TransientError('lost dispatch response')
    service.click()
    for index in range(service.runtime.settings.max_dispatch_attempts):
        service.watch(index)
    assert [message['iteration'] for message, _ in service.queue.sent] == [1, 2, 3]
    assert service.owner['status'] == 'uncertain'
    assert len(service.posts) == 1
    assert len(service.checks) == 2


def test_known_run_404_is_reobserved_but_never_authorizes_recovery(service):
    service.click()
    service.now += 901
    service.recover()
    assert service.owner['status'] == 'dispatched'
    service.head = 'b' * 40
    refreshed = service.publish()
    service.click('click-while-run-is-not-visible', refreshed)
    assert service.owner['status'] == 'dispatched'
    assert len(service.posts) == 1
    service.watch(0)
    assert [message['iteration'] for message, _ in service.queue.sent] == [1, 2]
    service.new_run()
    service.checks[service.owner['check_id']].update(status='completed', conclusion='success')
    service.watch(1)
    assert service.owner['status'] == 'released'


def test_watch_can_close_before_handoff_acknowledgement_without_regression(service, monkeypatch):
    original_send = service.queue.send

    def consume_before_return(message, delay_seconds):
        original_send(message, delay_seconds)
        service.new_run('completed', 'success')
        service.checks[service.owner['check_id']].update(status='completed', conclusion='success')
        service.watch()

    monkeypatch.setattr(service.queue, 'send', consume_before_return)
    service.click()
    assert service.owner['status'] == 'released'
    assert len(service.posts) == 1 and len(service.checks) == 3


def test_recovery_resumes_after_lost_successor_creation_without_overwriting(service):
    service.click()
    service.new_run()

    def lose_create_response():
        service.after_post_check = None
        raise TransientError('creation accepted; response lost')

    service.after_post_check = lose_create_response
    with pytest.raises(TransientError):
        service.recover()
    assert service.owner['status'] == 'closed'
    service.recover()
    assert service.owner['status'] == 'released'
    assert sorted(service.checks) == [CHECK_ID, CHECK_ID + 1, CHECK_ID + 2]


def test_recovery_resumes_when_successor_creation_precedes_release_ack(service):
    service.click()
    service.new_run()

    def fail_ack(status):
        if status == 'released':
            service.store.before_update = None
            raise TransientError('release acknowledgement unavailable')

    service.store.before_update = fail_ack
    with pytest.raises(TransientError):
        service.recover()
    assert service.owner['status'] == 'closed'
    created = copy.deepcopy(service.checks[CHECK_ID + 2])
    service.recover()
    assert service.owner['status'] == 'released'
    assert service.checks[CHECK_ID + 2] == created
    assert len(service.checks) == 3 and len(service.patches) == 1


def test_a_late_recovery_creation_cannot_overwrite_or_retire_a_new_owner(service):
    service.click()
    service.new_run()

    def second_recovery_wins():
        service.before_post_check = None
        service.recover('concurrent-recovery')
        service.now += 1
        service.click('click-replacement', service.owner['next_check_id'])

    service.before_post_check = second_recovery_wins
    service.recover()
    assert service.owner['status'] == 'dispatched'
    assert service.owner['check_id'] == CHECK_ID + 3
    assert service.checks[CHECK_ID + 3]['status'] == 'in_progress'
    assert [check_id for check_id, _ in service.patches] == [CHECK_ID, CHECK_ID + 2]
    service.click('late-old-generation', CHECK_ID + 4)
    assert len(service.posts) == 2


@pytest.mark.parametrize('imported', [False, True])
def test_delayed_successor_is_clickable_after_a_second_owner_has_settled(service, imported):
    service.click()
    service.imported = imported
    service.new_run()
    first_attempt = service.owner['attempt_id']

    def finish_second_owner_before_first_post():
        service.before_post_check = None
        service.recover('concurrent-first-recovery')
        service.now += 1
        service.click('click-first-replacement', service.owner['next_check_id'])
        service.new_run(run_id=102)
        service.checks[service.owner['check_id']].update(status='completed', conclusion='success')
        service.watch()
        assert service.owner['status'] == 'released'
        assert service.owner['next_check_id'] == CHECK_ID + 4

    # Pause the first recovery inside the check creation request, after all
    # its reads. A second publisher settles A, then B dispatches and settles.
    service.before_post_check = finish_second_owner_before_first_post
    service.recover()
    delayed = CHECK_ID + 5
    assert service.checks[delayed]['external_id'].endswith(f':ready-{first_attempt}')
    assert service.publish() == delayed
    assert len(service.checks) == 6
    assert service.checks[CHECK_ID + 1]['status'] == 'in_progress'
    assert service.checks[CHECK_ID + 3]['conclusion'] == 'success'
    assert [check_id for check_id, _ in service.patches] == [CHECK_ID, CHECK_ID + 2]

    service.now += 1
    service.click('click-obsolete-second-successor', CHECK_ID + 4)
    assert len(service.posts) == 2
    service.click('click-newest-publication', delayed)
    assert len(service.posts) == 3
    assert service.posts[-1]['inputs']['check_run_id'] == str(service.owner['check_id'])
    assert service.owner['action_check_id'] == delayed
    if imported:
        assert service.checks[CHECK_ID + 4]['conclusion'] == 'success'


@pytest.mark.parametrize('enabled', [False, True])
def test_imported_success_worker_click_requires_enabled_publication(service, enabled):
    service.imported = True
    publication = service.add_check(enabled=enabled)
    assert service.checks[publication]['conclusion'] == 'success'
    # Simulate an action event even for a disabled green check.
    service.click('imported-click', publication)
    assert len(service.posts) == int(enabled)
    if enabled:
        assert service.owner['action_check_id'] == publication
        assert service.checks[publication]['conclusion'] == 'neutral'
        assert service.checks[service.owner['check_id']]['status'] == 'in_progress'
    else:
        assert service.owner is None


def test_execution_success_with_reimport_title_cannot_be_clicked(service):
    service.imported = True
    publication = service.publish()
    service.click('imported-click', publication)
    execution = service.owner['check_id']
    service.checks[execution].update(status='completed', conclusion='success',
                                    output={'title': service.check.IMPORTED_ACTION_TITLE})
    service.new_run()
    service.recover(check_id=publication)
    successor = service.owner['next_check_id']
    assert service.checks[successor]['conclusion'] == 'success'
    assert service.check.action_ready(service.checks[successor])
    service.now += 1
    service.click('forged-outcome-click', execution)
    assert len(service.posts) == 1
    service.click('intentional-reimport', successor)
    assert len(service.posts) == 2


@pytest.mark.parametrize('enabled', [False, True])
def test_recovery_publishes_green_imported_successor_with_readiness(service, enabled):
    service.click()
    service.new_run()
    service.imported = True
    service.runtime.settings = worker_settings(action_enabled=enabled)
    service.recover()
    assert service.owner['status'] == 'released'
    successor = service.owner['next_check_id']
    assert service.checks[successor]['conclusion'] == 'success'
    assert service.check.action_ready(service.checks[successor]) is enabled


@pytest.mark.parametrize('restore_head', [False, True])
def test_released_owner_reprompts_only_when_action_is_below_the_pr_floor(service, restore_head):
    service.click()
    service.new_run('completed', 'success')
    service.checks[service.owner['check_id']].update(status='completed', conclusion='neutral')
    old_action = service.publish()
    service.head = 'b' * 40
    service.click('settle-on-b', service.publish())
    released = service.owner
    assert released['status'] == 'released'
    floor = released['next_check_id']
    assert old_action < floor
    service.now += 1

    if not restore_head:
        assert service.publish() == floor
        count = len(service.checks)
        service.click('exact-floor', floor)
        assert len(service.posts) == 2
        assert len(service.checks) == count + 1  # Only the execution check is created.
        return

    service.head = HEAD
    assert service.publish() == old_action
    count = len(service.checks)
    service.click('queued-before-release', old_action, received_at=released['released_at'])
    service.permission = 'read'
    service.click('unauthorized-repair', old_action)
    assert service.owner == released and len(service.checks) == count

    service.permission = 'write'
    service.click('repair-restored-head', old_action)
    successor = service.publish()
    assert successor > floor
    assert len(service.checks) == count + 1
    assert service.owner == released and len(service.posts) == 1
    assert [check_id for check_id, _ in service.patches] == [CHECK_ID]
    service.click('repair-restored-head', old_action)
    service.click('superseded-restored-head', old_action)
    assert len(service.checks) == count + 1 and len(service.posts) == 1
    service.click('fresh-restored-head', successor)
    assert len(service.posts) == 2
    assert service.posts[-1]['inputs']['check_run_id'] == str(service.owner['check_id'])
    assert service.owner['action_check_id'] == successor


def test_recovery_waits_for_reopened_pr_to_publish_successor(service):
    service.click()
    service.new_run()
    service.open = False
    service.recover()
    assert service.owner['status'] == 'closed'
    assert len(service.checks) == 2
    assert service.admit() == 409

    service.open = True
    assert service.publish() == CHECK_ID + 1  # Reopen preserves the execution check.
    service.recover('recovery-after-reopen')
    assert service.owner['status'] == 'released'
    assert service.owner['next_check_id'] == CHECK_ID + 2
    assert service.checks[CHECK_ID + 1]['status'] == 'in_progress'
    assert [check_id for check_id, _ in service.patches] == [CHECK_ID]
    service.now += 1
    service.click('click-after-reopen', service.owner['next_check_id'])
    assert len(service.posts) == 2


@pytest.mark.parametrize('state', ['invalid', 'unavailable'])
def test_enabled_recovery_waits_for_an_actionable_successor(service, monkeypatch, state):
    service.click()
    service.new_run()
    service.open = False
    service.recover()
    assert service.owner['status'] == 'closed'
    service.open = True
    original = service.discover
    eligible = {**original(REPOSITORY, 34), 'run_id': 'e' * 32}
    monkeypatch.setattr(service.check, 'discover', lambda *_: eligible)
    current_action = service.publish()
    snapshots = iter([eligible, {**eligible, 'state': state, 'reason': 'report changed'}])
    monkeypatch.setattr(service.check, 'discover', lambda *_: next(snapshots))
    service.click('settle-while-report-changes', current_action)
    neutral = service.checks[current_action + 1]
    assert neutral['conclusion'] == 'neutral'
    assert service.owner['status'] == 'closed'
    assert service.admit() == 409
    assert len(service.posts) == 1

    monkeypatch.setattr(service.check, 'discover', original)
    assert service.publish() == CHECK_ID + 1
    service.recover('report-valid-again')
    assert service.owner['status'] == 'released'
    successor = service.owner['next_check_id']
    assert service.checks[successor]['conclusion'] == 'action_required'
    assert service.checks[CHECK_ID + 1]['status'] == 'in_progress'
    assert [check_id for check_id, _ in service.patches] == [CHECK_ID]
    service.now += 1
    service.click('fresh-after-recovery', successor)
    assert len(service.posts) == 2


def test_recovery_rechecks_live_permission_and_does_not_enable_readiness(service):
    from dataclasses import replace

    service.click()
    service.new_run()
    service.permission = 'read'
    service.recover()
    assert service.owner['status'] == 'dispatched'
    service.permission = 'maintain'
    service.runtime.settings = replace(service.runtime.settings, action_enabled=False)
    service.recover('authorized')
    assert service.checks[service.owner['next_check_id']]['conclusion'] == 'neutral'
    assert service.owner['status'] == 'released'
    service.now += 1
    service.click('forged-click-on-neutral', service.owner['next_check_id'])
    assert len(service.posts) == 1


def test_neutral_readiness_publication_vetoes_an_older_visible_action(service):
    neutral = service.add_check(enabled=False)
    service.click('obsolete-enabled-check')
    service.click('forged-click-on-neutral', neutral)
    assert not service.posts and not service.owner


@pytest.mark.parametrize(('status', 'conclusion'), [('in_progress', None), ('completed', 'success')])
def test_newest_claim_or_outcome_never_exposes_an_older_action(service, status, conclusion):
    newest = service.add_check()
    service.checks[newest].update(status=status, conclusion=conclusion,
                                  external_id=f'{service.action_ids[newest]}:{ATTEMPT}')
    service.click('older-visible-action')
    assert not service.posts and not service.owner


def test_legacy_watch_cannot_touch_successor_and_bad_queue_records_are_retried(service):
    service.click()
    service.new_run()
    service.recover()
    service.now += 1
    service.click('fresh', service.owner['next_check_id'])
    worker.process({'v': 1, 'stage': 'reconcile', 'payload': click_payload(),
                    'delivery': 'legacy-restore'}, service.runtime, service.check)
    assert service.owner['check_id'] == CHECK_ID + 3
    assert len(service.patches) == 2
    response = worker.handler({'Records': [{'messageId': 'bad', 'body': 'not JSON'}]})
    assert response == {'batchItemFailures': [{'itemIdentifier': 'bad'}]}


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
    key = store.execution_key(REPOSITORY, 34)
    assert key != store.execution_key(REPOSITORY, 35)
    assert key != store.execution_key('other/repo', 34)
    assert store.claim_execution(key, identity(), ATTEMPT, DELIVERY, 42)
    assert store.advance_execution(key, {'attempt_id': ATTEMPT, 'status': 'claiming', 'check_id': CHECK_ID},
                                   'sending', watch_pending=True, attestation_deadline=942)
    assert store.admit_execution(key, CHECK_ID, ATTEMPT, 11, 42)
    owner = {'attempt_id': ATTEMPT, 'status': 'sending', 'admitted_run': 11, 'check_id': CHECK_ID}
    assert store.advance_execution(key, owner, 'closed', watch_pending=False)
    owner['status'] = 'closed'
    assert store.advance_execution(key, owner, 'released', released_at=44, next_check_id=901)
    assert len(table.calls) == 7
    for call in table.calls:
        _assert_dynamodb_update_contract(call)
    for call in table.calls[2:]:
        assert call['Key'] == {'pk': key}
        assert 'expires_at' not in call['UpdateExpression']
        assert not any('lease_expires_at' in expression for expression in
                       (call['UpdateExpression'], call['ConditionExpression']))
    claim = table.calls[2]['ConditionExpression']
    assert '#status = :released' in claim and 'check_id < :check' in claim
    assert 'next_check_id <= :check' in claim and 'released_at < :clicked' in claim
    assert 'attribute_not_exists(admitted_run)' in table.calls[3]['ConditionExpression']
    assert 'admitted_run = :admitted' in table.calls[5]['ConditionExpression']
    assert store.execution_state(key)['status'] == 'dispatched'
    assert table.calls[-1]['ConsistentRead'] is True
    table.error = Conditional()
    assert not store.advance_execution(key, owner, 'released', released_at=44)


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


def test_execution_binding_cas_compares_the_previous_check_identity():
    table = Table()
    store = DurableStore(table=table)
    owner = {'attempt_id': ATTEMPT, 'status': 'claiming', 'check_id': CHECK_ID}
    assert store.advance_execution('key', owner, 'claiming', check_id=CHECK_ID + 1)
    call = table.calls[-1]
    _assert_dynamodb_update_contract(call)
    assert 'check_id = :check' in call['ConditionExpression']
    assert call['ExpressionAttributeValues'][':check'] == CHECK_ID
    assert call['ExpressionAttributeValues'][':new_check_id'] == CHECK_ID + 1
    assert 'attribute_not_exists(admitted_run)' in call['ConditionExpression']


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


@pytest.mark.parametrize('method, suffix, status', [
    ('GET', '/900', 200), ('GET', '/900', 404),
    ('POST', '', 201), ('POST', '', 404),
])
def test_github_api_logs_check_request_id(caplog, method, suffix, status):
    request_id = 'ABCD:1234:FEED'
    logger = 'forge_import_webhook.github_app'
    caplog.set_level('INFO', logger=logger)

    def transport(method, url, headers, body, timeout):
        return status, {'X-GitHub-Request-Id': request_id}, b'{}'

    api = github_app.GitHubApi('installation-token', transport=transport)
    endpoint = f'repos/{REPOSITORY}/check-runs{suffix}'
    payload = {'name': 'private-check-name'} if method == 'POST' else None
    if status == 404:
        with pytest.raises(PermanentError) as error:
            api.request(method, endpoint, payload)
        assert error.value.http_status == status
    else:
        assert api.request(method, endpoint, payload) == {}
    assert any(record.name == logger and request_id in record.getMessage()
               for record in caplog.records)
    assert 'installation-token' not in caplog.text and 'private-check-name' not in caplog.text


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
    assert routes == {'POST /github/webhook', 'GET /health', 'POST /github/forge-import-admission'}
    assert resources['AdmissionIntegration']['Properties']['IntegrationUri'] == 'WorkerFunction.Arn'
    permission = resources['AdmissionInvokePermission']['Properties']
    assert permission['FunctionName'] == 'WorkerFunction'
    assert permission['SourceArn'].endswith('/$default/POST/github/forge-import-admission')
    assert template['Parameters']['ImportButtonEnabled']['Default'] in {'true', 'false'}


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
