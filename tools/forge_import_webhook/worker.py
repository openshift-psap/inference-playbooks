"""SQS worker: claim, validate live state, dispatch, and reconcile ambiguity."""
import json
import logging
from datetime import datetime, timezone
from urllib.parse import quote

from . import envelope
from .errors import PermanentError, TransientError
from .runtime import get_worker_runtime


logger = logging.getLogger('forge_import_webhook.worker')


def handler(event, context=None):
    runtime = get_worker_runtime()
    check = runtime.check_module()
    failures = []
    for record in event.get('Records') or []:
        message_id = record.get('messageId') or ''
        try:
            body = record.get('body')
            if not isinstance(body, str):
                raise PermanentError('queue message has no body')
            process(json.loads(body), runtime, check)
        except TransientError as error:
            logger.warning('queue message will be retried: id=%s reason=%s', message_id, error)
            failures.append({'itemIdentifier': message_id})
        except Exception:
            logger.exception('unexpected queue message failure: id=%s', message_id)
            failures.append({'itemIdentifier': message_id})
    return {'batchItemFailures': failures}


def process(message, runtime, check):
    if not isinstance(message, dict) or message.get('v') != 1:
        raise PermanentError('unsupported queue message version')
    delivery = message.get('delivery')
    payload = message.get('payload')
    if not isinstance(delivery, str) or not delivery or not isinstance(payload, dict):
        raise PermanentError('queue message is missing its delivery or payload')
    stage = message.get('stage', 'dispatch')
    attempt = message.get('attempt', 1)
    if stage not in {'dispatch', 'reconcile'} or not isinstance(attempt, int) or attempt < 1:
        raise PermanentError('queue message has an unknown stage')
    key = delivery if stage == 'dispatch' else f'{delivery}:reconcile:{attempt}'
    now = int(runtime.clock())
    if not runtime.store.claim_delivery(key, now):
        runtime.metrics.emit('DeliveryDuplicate', outcome=stage)
        logger.info('duplicate delivery skipped: delivery=%s stage=%s', delivery, stage)
        return
    try:
        if stage == 'dispatch':
            _dispatch(message, runtime, check, key)
        else:
            _reconcile(message, runtime, check, key)
    except TransientError as error:
        runtime.store.set_delivery(key, 'retry', str(error), now)
        raise
    except PermanentError as error:
        runtime.store.set_delivery(key, 'failed', str(error), now)
        runtime.metrics.emit('DeliveryPermanentFailure', outcome=stage)
        logger.error('queue message failed permanently: delivery=%s stage=%s reason=%s',
                     delivery, stage, error)
    except ValueError as error:
        runtime.store.set_delivery(key, 'skipped', str(error), now)
        runtime.metrics.emit('ImportSkipped', outcome=stage)
        logger.info('queued click rejected: delivery=%s stage=%s reason=%s',
                    delivery, stage, error)


def _finish(runtime, delivery_key, status, reason, now):
    runtime.store.set_delivery(delivery_key, status, reason, now)


def _identity(check, payload):
    try:
        return check.event_identity(payload)
    except ValueError as error:
        raise ValueError(f'invalid click: {error}') from None


def _import_key(runtime, identity):
    return runtime.store.import_key(identity['repository'], identity['number'],
                                    identity['head_sha'], identity['check_run_id'])


def _assert_repository(runtime, identity):
    if identity['repository'] != runtime.settings.repository:
        raise PermanentError('click is for an unconfigured repository')


def _dispatch(message, runtime, check, delivery_key):
    payload = message['payload']
    identity = _identity(check, payload)
    repository, number = identity['repository'], identity['number']
    now = int(runtime.clock())
    _assert_repository(runtime, identity)
    snapshot = check.pr_snapshot(repository, number)
    if snapshot is None:
        _finish(runtime, delivery_key, 'skipped', 'the pull request is closed', now)
        runtime.metrics.emit('ImportSkipped', outcome='closed')
        return
    if snapshot['head_sha'] != identity['head_sha']:
        _refresh(runtime, check, repository, number)
        _finish(runtime, delivery_key, 'skipped', 'stale head', now)
        runtime.metrics.emit('ImportSkipped', outcome='stale_head')
        return
    state = check.discover(repository, number)
    if (state['state'] != 'available' or state['run_id'] != identity['run_id'] or
            state['workspace'] != identity['workspace']):
        _refresh(runtime, check, repository, number)
        _finish(runtime, delivery_key, 'skipped', 'stale selection', now)
        runtime.metrics.emit('ImportSkipped', outcome='stale_selection')
        return
    sender = (payload.get('sender') or {}).get('login')
    try:
        permission = check.permission_of(repository, sender)
    except PermanentError:
        permission = None
    if not isinstance(sender, str) or permission not in check.MAINTAINERS:
        _finish(runtime, delivery_key, 'skipped', 'requester lacks repository write permission', now)
        runtime.metrics.emit('ImportSkipped', outcome='forbidden')
        logger.warning('click refused for requester %s on PR %s', sender, number)
        return
    live = check.github('GET', f"repos/{repository}/check-runs/{identity['check_run_id']}")
    if ((live.get('app') or {}).get('slug') != check.app_slug() or
            live.get('external_id') != identity['external_id']):
        _finish(runtime, delivery_key, 'skipped', 'the check no longer matches this selection', now)
        runtime.metrics.emit('ImportSkipped', outcome='stale_check')
        return
    if live.get('status') in {'in_progress', 'queued'}:
        _finish(runtime, delivery_key, 'skipped', 'import already in progress', now)
        runtime.metrics.emit('ImportSkipped', outcome='already_importing')
        return
    import_key = _import_key(runtime, identity)
    secret = runtime.dispatch_secret()
    if not runtime.store.claim_import(import_key, now=now,
                                      lease_seconds=runtime.settings.lease_seconds):
        _finish(runtime, delivery_key, 'skipped', 'duplicate import claim', now)
        runtime.metrics.emit('DeliveryDuplicate', outcome='import')
        return
    _dispatch_claimed(message, runtime, check, delivery_key, identity, state, sender, import_key,
                      secret, next_attempt=1)


def _dispatch_claimed(message, runtime, check, delivery_key, identity, state, sender, import_key,
                      secret, next_attempt):
    repository, delivery = identity['repository'], message['delivery']
    now = int(runtime.clock())
    try:
        check.github('PATCH', f"repos/{repository}/check-runs/{identity['check_run_id']}",
                     check.importing_payload(identity, state))
        confirmed = check.github('GET', f"repos/{repository}/check-runs/{identity['check_run_id']}")
        if confirmed.get('status') != 'in_progress':
            runtime.store.set_import(import_key, 'skipped', 'another delivery claimed the import', now)
            _finish(runtime, delivery_key, 'skipped', 'another delivery claimed the import', now)
            return
    except PermanentError as error:
        runtime.store.set_import(import_key, 'failed', str(error), now)
        _finish(runtime, delivery_key, 'failed', f'could not mark the check in progress: {error}', now)
        runtime.metrics.emit('DispatchPermanentFailure', outcome='claim')
        logger.error('could not claim the check run: check=%s reason=%s',
                     identity['check_run_id'], error)
        return
    try:
        check.dispatch_import(repository, identity, sender, state['comment_id'], delivery,
                              secret=secret)
    except ValueError as error:
        _restore(check, identity, 'Import dispatch failed',
                 'The import workflow could not be dispatched because its dispatch secret is '
                 'missing. Restore the secret, then click **Import latest data** again.')
        runtime.store.set_import(import_key, 'failed', str(error), now)
        _finish(runtime, delivery_key, 'failed', 'dispatch secret is unavailable', now)
        runtime.metrics.emit('DispatchPermanentFailure', outcome='configuration')
        logger.error('dispatch configuration error: %s', error)
        return
    except PermanentError as error:
        _restore(check, identity, 'Import dispatch failed',
                 'The App could not dispatch the import workflow. Check the App Actions write '
                 'permission and the `forge-evidence` environment, then click '
                 '**Import latest data** again.')
        runtime.store.set_import(import_key, 'failed', str(error), now)
        _finish(runtime, delivery_key, 'failed', f'dispatch rejected: {error}', now)
        runtime.metrics.emit('DispatchPermanentFailure', outcome='rejected')
        logger.error('dispatch permanently rejected: check=%s reason=%s',
                     identity['check_run_id'], error)
        return
    except TransientError as error:
        _ambiguous(message, runtime, check, identity, import_key, delivery_key, error, now,
                   next_attempt)
        return
    runtime.store.set_import(import_key, 'dispatched', '', now)
    _finish(runtime, delivery_key, 'completed', 'dispatched', now)
    runtime.metrics.emit('ImportDispatched')
    logger.info('import dispatched: pr=%s check_run=%s run=%s requester=%s',
                identity['number'], identity['check_run_id'], identity['run_id'], sender)


def _ambiguous(message, runtime, check, identity, import_key, delivery_key, error, now, next_attempt):
    """A dispatch write may or may not have landed; reconcile instead of retrying blindly."""
    settings = runtime.settings
    if next_attempt > settings.max_dispatch_attempts:
        _restore(check, identity, 'Import dispatch outcome unknown',
                 'The import workflow was dispatched but its start could not be confirmed. Check '
                 'the Actions runs for this PR, then click **Import latest data** again only if no '
                 'import ran.')
        runtime.store.set_import(import_key, 'failed', 'reconciliation limit reached', now)
        _finish(runtime, delivery_key, 'failed', 'reconciliation limit reached', now)
        runtime.metrics.emit('ReconcileExhausted', outcome='dispatch')
        logger.error('dispatch stayed ambiguous past the reconciliation limit: check=%s',
                     identity['check_run_id'])
        return
    try:
        runtime.queue.send(
            envelope.reconcile_message(message['payload'], message['delivery'], next_attempt, now),
            delay_seconds=settings.reconcile_delay_seconds)
    except TransientError:
        runtime.store.set_import(import_key, 'retry', 'dispatch and reconcile enqueue failed', now)
        raise
    runtime.store.set_import(import_key, 'unknown', 'dispatch outcome is ambiguous', now,
                             lease_seconds=settings.lease_seconds)
    _finish(runtime, delivery_key, 'unknown', 'dispatch outcome is ambiguous', now)
    runtime.metrics.emit('DispatchAmbiguous')
    logger.warning('dispatch outcome ambiguous; reconciliation queued: check=%s reason=%s',
                   message['payload']['check_run']['id'], error)


def _reconcile(message, runtime, check, delivery_key):
    payload, delivery = message['payload'], message['delivery']
    attempt = int(message['attempt'])
    identity = _identity(check, payload)
    repository, number = identity['repository'], identity['number']
    now = int(runtime.clock())
    _assert_repository(runtime, identity)
    import_key = _import_key(runtime, identity)
    run = find_dispatch_run(check, repository, runtime.settings.workflow_file,
                            message.get('dispatch_after') or now, identity['check_run_id'])
    if run is not None:
        run_url = run.get('html_url') or ''
        runtime.store.set_import(import_key, 'dispatched', 'reconciled an existing workflow run',
                                 run_url=run_url, now=now)
        _finish(runtime, delivery_key, 'completed', 'reconciled dispatch', now)
        runtime.metrics.emit('ReconcileResolved')
        logger.info('ambiguous dispatch resolved to workflow run: check=%s run=%s',
                    identity['check_run_id'], run.get('id'))
        return
    snapshot = check.pr_snapshot(repository, number)
    if snapshot is None or snapshot['head_sha'] != identity['head_sha']:
        runtime.store.set_import(import_key, 'failed', 'no workflow run and the PR moved', now)
        _finish(runtime, delivery_key, 'failed', 'no workflow run and the PR moved', now)
        runtime.metrics.emit('ReconcileExhausted', outcome='stale')
        return
    if attempt >= runtime.settings.max_dispatch_attempts:
        _restore(check, identity, 'Import dispatch outcome unknown',
                 'The import workflow was dispatched but its start could not be confirmed, and '
                 'the reconciliation limit was reached. Check the Actions runs for this PR, then '
                 'click **Import latest data** again only if no import ran.')
        runtime.store.set_import(import_key, 'failed', 'reconciliation limit reached', now)
        _finish(runtime, delivery_key, 'failed', 'reconciliation limit reached', now)
        runtime.metrics.emit('ReconcileExhausted', outcome='attempts')
        logger.error('reconciliation limit reached: check=%s', identity['check_run_id'])
        return
    state = check.discover(repository, number)
    if (state['state'] != 'available' or state['run_id'] != identity['run_id'] or
            state['workspace'] != identity['workspace']):
        _restore(check, identity, 'Import selection changed',
                 'The check no longer pins an importable execution. Refresh the check and click '
                 'the current action if evidence is still available.')
        runtime.store.set_import(import_key, 'failed', 'selection changed during reconciliation', now)
        _finish(runtime, delivery_key, 'failed', 'selection changed during reconciliation', now)
        runtime.metrics.emit('ReconcileExhausted', outcome='selection')
        return
    secret = runtime.dispatch_secret()
    runtime.store.set_import(import_key, 'retry', 'ready to re-dispatch', now)
    if not runtime.store.claim_import(import_key, now=now,
                                      lease_seconds=runtime.settings.lease_seconds):
        _finish(runtime, delivery_key, 'skipped', 'another delivery owns reconciliation', now)
        runtime.metrics.emit('DeliveryDuplicate', outcome='reconcile')
        return
    _dispatch_claimed(message, runtime, check, delivery_key, identity, state,
                      (payload.get('sender') or {}).get('login'), import_key,
                      secret, next_attempt=attempt + 1)


def find_dispatch_run(check, repository, workflow, dispatched_after, check_run_id):
    since = datetime.fromtimestamp(int(dispatched_after) - 60, timezone.utc)
    endpoint = (f'repos/{repository}/actions/workflows/{workflow}/runs'
                f'?event=workflow_dispatch&created={quote(">=" + since.strftime("%Y-%m-%dT%H:%M:%SZ"))}'
                f'&per_page=50')
    value = check.github('GET', endpoint) or {}
    marker = f'(check {check_run_id})'
    for run in value.get('workflow_runs') or []:
        if marker in (run.get('display_title') or ''):
            return run
    return None


def _refresh(runtime, check, repository, number):
    try:
        check.publish_check(repository, number)
    except (PermanentError, TransientError, ValueError) as error:
        logger.warning('could not refresh the check after a stale click: %s', error)


def _restore(check, identity, title, summary):
    try:
        check.restore_action(identity, title, summary)
    except (PermanentError, TransientError) as error:
        logger.error('could not restore the import action: %s', error)
