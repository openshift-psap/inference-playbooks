"""SQS worker: claim, validate live state, dispatch, and reconcile stuck imports."""
import json
import logging
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import quote

from forge_import_check import (latest_action_check, parse_external_id, published_checks,
                                same_selection)

from . import envelope
from .errors import PermanentError, TransientError
from .runtime import get_worker_runtime


logger = logging.getLogger('forge_import_webhook.worker')

ATTEMPT_ID = re.compile(r'[a-f0-9]{16}')
MODES = {'dispatch', 'claim', 'watch', 'restore'}
ACTIVE_RUN_STATUSES = {'queued', 'in_progress', 'waiting', 'requested', 'pending'}
TERMINAL_IMPORT = {'completed', 'failed', 'skipped'}
UNRESOLVED_IMPORT = ('processing', 'dispatched', 'unknown', 'retry')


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
            runtime.metrics.emit('WorkerRecordFailure', outcome='transient')
            logger.warning('queue message will be retried: id=%s reason=%s', message_id, error)
            failures.append({'itemIdentifier': message_id})
        except Exception:
            runtime.metrics.emit('WorkerRecordFailure', outcome='unexpected')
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
    mode = message.get('mode', 'dispatch')
    if stage == 'reconcile' and mode not in MODES:
        raise PermanentError('queue message has an unknown reconciliation mode')
    if stage == 'reconcile':
        attempt_id = message.get('attempt_id')
        if not isinstance(attempt_id, str) or not ATTEMPT_ID.fullmatch(attempt_id):
            raise PermanentError('reconcile message has no valid attempt owner')
        key = f'{delivery}:reconcile:{mode}:{attempt}:{attempt_id}'
    else:
        attempt_id = None
        key = delivery
    now = int(runtime.clock())
    if not runtime.store.claim_delivery(key, now):
        runtime.metrics.emit('DeliveryDuplicate', outcome=stage)
        logger.info('duplicate delivery skipped: delivery=%s stage=%s', delivery, stage)
        return
    try:
        if stage == 'dispatch':
            _dispatch(message, runtime, check, key)
        else:
            _reconcile(message, runtime, check, key, mode, attempt_id)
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


def _new_attempt():
    return secrets.token_hex(8)


def _live_check(check, repository, check_run_id):
    return check.github('GET', f'repos/{repository}/check-runs/{check_run_id}')


def _live_check_owned(check, repository, identity, attempt_id=None):
    """Return the live check after proving its App, name, selection, and attempt owner."""
    live = _live_check(check, repository, identity['check_run_id'])
    if (live.get('id') != identity['check_run_id'] or
            live.get('name') != check.CHECK_NAME or
            (live.get('app') or {}).get('slug') != check.app_slug() or
            not same_selection(live.get('external_id'), identity['external_id'])):
        return None
    parsed = parse_external_id(live.get('external_id'))
    if attempt_id is not None and (parsed is None or parsed.get('attempt') != attempt_id):
        return None
    return live


def _reported(live):
    return (live.get('status') == 'completed'
            and live.get('conclusion') not in {None, 'action_required'})


def _latest_action(check, repository, identity):
    """Return the newest clickable check for the identity's pinned selection."""
    checks = published_checks(repository, identity['head_sha'])
    return latest_action_check(checks, identity['external_id'])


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
    if (state['state'] not in {'available', 'imported'} or state['run_id'] != identity['run_id'] or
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
    live = _live_check_owned(check, repository, identity)
    if live is None:
        _finish(runtime, delivery_key, 'skipped', 'the check no longer matches this selection', now)
        runtime.metrics.emit('ImportSkipped', outcome='stale_check')
        return
    import_key = _import_key(runtime, identity)
    if live.get('status') in {'in_progress', 'queued'}:
        # A retry can arrive after the claim PATCH but before dispatch. Do not
        # unlock the check on timeout alone; ask reconciliation to confirm that
        # no workflow run exists for this attempt.
        current = runtime.store.import_state(import_key)
        attempt_id = (current or {}).get('attempt_id')
        status = (current or {}).get('status')
        if (status == 'restore_ready' and current.get('restore_safe')
                and isinstance(attempt_id, str) and ATTEMPT_ID.fullmatch(attempt_id)):
            # A provably undelivered dispatch whose restore enqueue failed: the
            # redelivered click resumes the same safe restoration.
            _restore_no_dispatch(runtime, message, check, identity, import_key, delivery_key,
                                 attempt_id, 'Import dispatch failed',
                                 'The import workflow could not be dispatched, and the action '
                                 'could not be restored yet. Click **Import latest data** again '
                                 'once this check is restored.', now, 1, 'redelivery')
            return
        if status in {'processing', 'unknown', 'retry'} and isinstance(
                attempt_id, str) and ATTEMPT_ID.fullmatch(attempt_id):
            _schedule(runtime, message, 'claim', 1, attempt_id, now, now)
        elif (status == 'dispatched' and isinstance(attempt_id, str)
              and ATTEMPT_ID.fullmatch(attempt_id)
              and current.get('watch_pending', True)):
            # The workflow was accepted but the post-dispatch watch handoff did
            # not become durable. Retry only that handoff; never dispatch a
            # second workflow for the same accepted attempt.
            completed = _retry_watch(runtime, message, import_key, attempt_id, now)
            _finish(runtime, delivery_key, 'completed' if completed else 'skipped',
                    'watch handoff retried' if completed else 'watch handoff already settled', now)
            return
        _finish(runtime, delivery_key, 'skipped', 'import already in progress', now)
        runtime.metrics.emit('ImportSkipped', outcome='already_importing')
        return
    if live.get('status') == 'completed' and live.get('conclusion') not in {
            None, 'action_required'}:
        _finish(runtime, delivery_key, 'skipped', 'the check already has an outcome', now)
        runtime.metrics.emit('ImportSkipped', outcome='already_reported')
        return
    newest = _latest_action(check, repository, identity)
    if newest is not None and newest.get('id') != identity['check_run_id']:
        # Immutable publication can leave older action-bearing checks behind.
        # Only the newest non-retired check may dispatch.
        _finish(runtime, delivery_key, 'skipped', 'a newer check carries this action', now)
        runtime.metrics.emit('ImportSkipped', outcome='stale_action')
        return
    attempt_id = _new_attempt()
    secret = runtime.dispatch_secret()
    if not runtime.store.claim_import(import_key, attempt_id, now=now,
                                      lease_seconds=runtime.settings.lease_seconds):
        _finish(runtime, delivery_key, 'skipped', 'duplicate import claim', now)
        runtime.metrics.emit('DeliveryDuplicate', outcome='import')
        return
    _dispatch_claimed(message, runtime, check, delivery_key, identity, state, sender, import_key,
                      secret, attempt_id, next_attempt=1)


def _retry_watch(runtime, message, import_key, attempt_id, now):
    """Retry only the pending watch handoff for an accepted dispatch."""
    _schedule(runtime, message, 'watch', 1, attempt_id, now, now)
    if not runtime.store.set_import(import_key, 'dispatched', 'watch handed off', now=now,
                                    attempt_id=attempt_id, watch_pending=False,
                                    expect=('dispatched',)):
        runtime.metrics.emit('ReconcileFenced', outcome='watch')
        return False
    runtime.metrics.emit('RecoveryWatchRetried')
    return True


def _dispatch_claimed(message, runtime, check, delivery_key, identity, state, sender, import_key,
                      secret, attempt_id, next_attempt):
    repository, delivery = identity['repository'], message['delivery']
    now = int(runtime.clock())
    claimed = False
    try:
        check.github('PATCH', f"repos/{repository}/check-runs/{identity['check_run_id']}",
                     check.importing_payload(identity, state, attempt_id))
        claimed = True
        confirmed = _live_check_owned(check, repository, identity, attempt_id)
        if confirmed is None or confirmed.get('status') != 'in_progress':
            runtime.store.set_import(import_key, 'skipped', 'another attempt owns the import',
                                     now=now, attempt_id=attempt_id, expect=('processing',))
            _finish(runtime, delivery_key, 'skipped', 'another attempt owns the import', now)
            runtime.metrics.emit('DeliveryDuplicate', outcome='claim')
            return
    except PermanentError as error:
        runtime.metrics.emit('DispatchPermanentFailure', outcome='claim')
        logger.error('could not claim the check run: check=%s reason=%s',
                     identity['check_run_id'], error)
        if not claimed:
            # The check never entered in_progress, so there is nothing to
            # restore and a retry click must not be locked out by a claim lease.
            runtime.store.set_import(import_key, 'failed',
                                     f'the check could not be marked in progress: {error}',
                                     now=now, attempt_id=attempt_id, expect=('processing',))
            _finish(runtime, delivery_key, 'failed', 'the check could not be marked in progress',
                    now)
            return
        _restore_no_dispatch(runtime, message, check, identity, import_key, delivery_key,
                             attempt_id, 'Import dispatch failed',
                             f'The import could not mark the check in progress: {error}. Check '
                             'the App Checks write permission, then click **Import latest data** '
                             'again.', now, next_attempt, 'claim')
        return
    except TransientError as error:
        _claim_ambiguous(message, runtime, check, identity, import_key, delivery_key, attempt_id,
                         error, now)
        return
    try:
        check.dispatch_import(repository, identity, sender, state['comment_id'], delivery,
                              secret=secret, attempt_id=attempt_id)
    except ValueError as error:
        runtime.metrics.emit('DispatchPermanentFailure', outcome='configuration')
        logger.error('dispatch configuration error: %s', error)
        _restore_no_dispatch(runtime, message, check, identity, import_key, delivery_key,
                             attempt_id, 'Import dispatch failed',
                             'The import workflow could not be dispatched because its dispatch '
                             'secret is missing. Restore the secret, then click **Import latest '
                             'data** again.', now, next_attempt, 'configuration')
        return
    except PermanentError as error:
        runtime.metrics.emit('DispatchPermanentFailure', outcome='rejected')
        logger.error('dispatch permanently rejected: check=%s reason=%s',
                     identity['check_run_id'], error)
        _restore_no_dispatch(runtime, message, check, identity, import_key, delivery_key,
                             attempt_id, 'Import dispatch failed',
                             'The App could not dispatch the import workflow. Check the App Actions '
                             'write permission and the `forge-evidence` environment, then click '
                             '**Import latest data** again.', now, next_attempt, 'rejected')
        return
    except TransientError as error:
        _ambiguous(message, runtime, check, identity, import_key, delivery_key, attempt_id,
                   error, now, next_attempt)
        return
    if not runtime.store.set_import(import_key, 'dispatched', '', now=now,
                                    attempt_id=attempt_id, watch_pending=True,
                                    expect=('processing', 'unknown')):
        # A newer attempt already replaced this one. Its check and outcome win.
        _finish(runtime, delivery_key, 'skipped', 'a newer import attempt replaced this one', now)
        runtime.metrics.emit('DispatchFenced')
        return
    runtime.metrics.emit('ImportDispatched')
    logger.info('import dispatched: pr=%s check_run=%s attempt=%s run=%s requester=%s',
                identity['number'], identity['check_run_id'], attempt_id, identity['run_id'], sender)
    try:
        _schedule(runtime, message, 'watch', 1, attempt_id, now, now)
    except TransientError as error:
        # Keep the accepted dispatch and the pending watch as separate durable
        # state. Raising leaves the delivery retryable; redelivery schedules
        # the watch for this owner without dispatching the workflow again.
        runtime.metrics.emit('RecoveryWatchFailed')
        logger.error('could not schedule the post-dispatch watch: check=%s reason=%s',
                     identity['check_run_id'], error)
        raise
    if not runtime.store.set_import(import_key, 'dispatched', 'watch handed off', now=now,
                                    attempt_id=attempt_id, watch_pending=False,
                                    expect=('dispatched',)):
        _finish(runtime, delivery_key, 'skipped', 'a newer import attempt replaced this one', now)
        runtime.metrics.emit('DispatchFenced')
        return
    _finish(runtime, delivery_key, 'completed', 'dispatched', now)


def _claim_ambiguous(message, runtime, check, identity, import_key, delivery_key, attempt_id,
                     error, now):
    """The claim PATCH may or may not have landed; reconcile before retrying."""
    try:
        _schedule(runtime, message, 'claim', 1, attempt_id, now, now)
    except TransientError:
        runtime.store.set_import(import_key, 'unknown', 'claim reconciliation enqueue failed',
                                 now=now, lease_seconds=runtime.settings.lease_seconds,
                                 attempt_id=attempt_id, expect=('processing', 'unknown'))
        raise
    runtime.store.set_import(import_key, 'unknown', 'check claim outcome is ambiguous', now=now,
                             lease_seconds=runtime.settings.reconcile_delay_seconds,
                             attempt_id=attempt_id, expect=('processing', 'unknown'))
    _finish(runtime, delivery_key, 'unknown', 'check claim outcome is ambiguous', now)
    runtime.metrics.emit('DispatchAmbiguous', outcome='claim')
    logger.warning('check claim outcome ambiguous; reconciliation queued: check=%s reason=%s',
                   identity['check_run_id'], error)


def _ambiguous(message, runtime, check, identity, import_key, delivery_key, attempt_id, error, now,
               next_attempt):
    """A dispatch write may or may not have landed.

    Absence of a visible run is not proof that no request was accepted, and a
    later PATCH of the attempt-owned check could overwrite an outcome that has
    not become visible yet. Once the bounded retries are exhausted, keep the
    attempt unresolved and leave the check untouched.
    """
    if next_attempt > runtime.settings.max_dispatch_attempts:
        _fail_closed(runtime, identity, import_key, delivery_key, attempt_id,
                     'the import dispatch outcome is unknown', now)
        return
    try:
        _schedule(runtime, message, 'dispatch', next_attempt, attempt_id, now, now)
    except TransientError:
        # Keep the ambiguous owner instead of dropping to `retry`: a redelivery
        # must enqueue reconciliation for this same attempt rather than being
        # acknowledged as a duplicate with no recovery scheduled.
        runtime.store.set_import(import_key, 'unknown', 'dispatch and reconcile enqueue failed',
                                 now=now, lease_seconds=runtime.settings.lease_seconds,
                                 attempt_id=attempt_id, expect=('processing', 'unknown'))
        raise
    runtime.store.set_import(import_key, 'unknown', 'dispatch outcome is ambiguous', now=now,
                             lease_seconds=runtime.settings.lease_seconds,
                             attempt_id=attempt_id, expect=('processing', 'unknown'))
    _finish(runtime, delivery_key, 'unknown', 'dispatch outcome is ambiguous', now)
    runtime.metrics.emit('DispatchAmbiguous')
    logger.warning('dispatch outcome ambiguous; reconciliation queued: check=%s reason=%s',
                   identity['check_run_id'], error)


def _schedule(runtime, message, mode, attempt, attempt_id, now, dispatch_after):
    delay = runtime.settings.reconcile_delay_seconds * attempt
    if attempt >= runtime.settings.max_dispatch_attempts:
        # The final check is deliberately late enough to cover the attestation
        # lifetime. Later cancellation still requires manual inspection.
        delay = max(delay, timeout_seconds())
    runtime.queue.send(
        envelope.reconcile_message(message['payload'], message['delivery'], attempt,
                                   dispatch_after, mode=mode, attempt_id=attempt_id),
        delay_seconds=min(delay, 900))


def timeout_seconds():
    return 900


def _fail_closed(runtime, identity, import_key, delivery_key, attempt_id, reason, now):
    """Record an unresolved attempt without touching the action-bearing check.

    A terminal run that did not report, an empty run listing, or an exhausted
    dispatch window is not proof that the check has no outcome. The action stays
    owned and the durable item stays unresolved; an operator must inspect the
    PR's Actions runs. No recovery workflow is provided by this subset.
    """
    written = runtime.store.set_import(
        import_key, 'unknown', reason, now=now, lease_seconds=runtime.settings.lease_seconds,
        attempt_id=attempt_id, expect=UNRESOLVED_IMPORT)
    if not written:
        _finish(runtime, delivery_key, 'skipped', 'a concurrent consumer settled the import', now)
        runtime.metrics.emit('ReconcileFenced')
        return
    _finish(runtime, delivery_key, 'unknown', reason, now)
    runtime.metrics.emit('RecoveryUnknown', outcome='failed_closed')
    logger.warning('import left unresolved without rewriting the check: check=%s reason=%s',
                   identity['check_run_id'], reason)


def _reconcile(message, runtime, check, delivery_key, mode, attempt_id):
    payload, delivery = message['payload'], message['delivery']
    attempt = int(message['attempt'])
    identity = _identity(check, payload)
    repository, number = identity['repository'], identity['number']
    now = int(runtime.clock())
    _assert_repository(runtime, identity)
    import_key = _import_key(runtime, identity)
    current = runtime.store.import_state(import_key)
    if not current or current.get('attempt_id') != attempt_id:
        _finish(runtime, delivery_key, 'skipped', 'superseded import attempt', now)
        runtime.metrics.emit('ReconcileFenced', outcome=mode)
        logger.info('superseded reconciliation skipped: check=%s attempt=%s',
                    identity['check_run_id'], attempt_id)
        return
    status = current.get('status')
    if status in TERMINAL_IMPORT:
        # A delayed watch or restore must never reopen a terminal state that
        # this attempt already reached.
        _finish(runtime, delivery_key, 'skipped', 'the import attempt is already settled', now)
        runtime.metrics.emit('ReconcileFenced', outcome=mode)
        return
    if status == 'restore_ready' and mode != 'restore':
        # Only the durable safe-restoration path may move this attempt.
        _finish(runtime, delivery_key, 'skipped', 'an action restore is pending', now)
        runtime.metrics.emit('ReconcileFenced', outcome=mode)
        return
    if mode == 'restore':
        if not current.get('restore_safe'):
            _finish(runtime, delivery_key, 'skipped', 'this attempt cannot be restored in place',
                    now)
            runtime.metrics.emit('ReconcileFenced', outcome=mode)
            return
        _restore_no_dispatch(runtime, message, check, identity, import_key, delivery_key,
                             attempt_id, 'Import dispatch failed',
                             'The import workflow could not be dispatched. Click **Import latest '
                             'data** again once this check is restored.',
                             now, attempt, 'restore')
        return
    live = _live_check_owned(check, repository, identity)
    if live is None:
        _finish(runtime, delivery_key, 'skipped', 'the check is no longer this selection', now)
        runtime.metrics.emit('ReconcileFenced', outcome=mode)
        return
    parsed = parse_external_id(live.get('external_id'))
    if parsed is not None and parsed.get('attempt') not in {None, attempt_id}:
        _finish(runtime, delivery_key, 'skipped', 'a newer attempt owns the check', now)
        runtime.metrics.emit('ReconcileFenced', outcome=mode)
        return
    if _reported(live):
        _settle_completed(runtime, import_key, delivery_key, attempt_id,
                          'the check already has an outcome', now)
        runtime.metrics.emit('ReconcileSettled', outcome=mode)
        return
    run = find_dispatch_run(check, repository, runtime.settings.workflow_file,
                            message.get('dispatch_after') or now, identity['check_run_id'],
                            attempt_id)
    # A report can land between the first live read and the run lookup. Observe
    # it before deciding anything; this read never authorises a write to the
    # attempt-owned check.
    observed = _live_check_owned(check, repository, identity)
    if observed is not None and _reported(observed):
        _settle_completed(runtime, import_key, delivery_key, attempt_id,
                          'the check already has an outcome', now)
        runtime.metrics.emit('ReconcileSettled', outcome=mode)
        return
    if run is not None:
        run_status = run.get('status')
        run_url = run.get('html_url') or ''
        if run_status in ACTIVE_RUN_STATUSES:
            if not runtime.store.set_import(import_key, 'dispatched',
                                            f'workflow run is {run_status}', run_url=run_url,
                                            now=now, attempt_id=attempt_id,
                                            expect=UNRESOLVED_IMPORT):
                _finish(runtime, delivery_key, 'skipped',
                        'a concurrent consumer settled the import', now)
                runtime.metrics.emit('ReconcileFenced', outcome=mode)
                return
            if attempt < runtime.settings.max_dispatch_attempts:
                _schedule(runtime, message, 'watch', attempt + 1, attempt_id, now,
                          message.get('dispatch_after') or now)
                _finish(runtime, delivery_key, 'completed', f'workflow run is {run_status}', now)
            else:
                _fail_closed(runtime, identity, import_key, delivery_key, attempt_id,
                             f'reconciliation stopped while the workflow was {run_status}', now)
            runtime.metrics.emit('ReconcileActive', outcome=run_status)
            logger.info('workflow still active: check=%s attempt=%s status=%s',
                        identity['check_run_id'], attempt_id, run_status)
            return
        # A terminal run that did not report may still have written the check
        # without GitHub recording the step. Never restore or rewrite it here.
        _fail_closed(runtime, identity, import_key, delivery_key, attempt_id,
                     'the workflow run is terminal without a visible reported outcome', now)
        return
    # No visible run cannot distinguish a lost dispatch response from a run
    # GitHub has not exposed yet. Fail closed and leave the check untouched.
    _fail_closed(runtime, identity, import_key, delivery_key, attempt_id,
                 'no workflow run is visible for this attempt', now)


def _settle_completed(runtime, import_key, delivery_key, attempt_id, reason, now):
    if not runtime.store.set_import(import_key, 'completed', reason, now=now,
                                    attempt_id=attempt_id,
                                    expect=UNRESOLVED_IMPORT + ('restore_ready',)):
        _finish(runtime, delivery_key, 'skipped', 'a concurrent consumer settled the import', now)
        runtime.metrics.emit('ReconcileFenced')
        return False
    _finish(runtime, delivery_key, 'completed', reason, now)
    return True


def _restore_no_dispatch(runtime, message, check, identity, import_key, delivery_key, attempt_id,
                         title, summary, now, attempt, mode):
    """Restore in place only when no dispatch request can have been accepted.

    The claim PATCH or the dispatch call failed before any workflow existed, so
    no reporter can write this check. The durable ``restore_safe`` marker makes
    a later retry (including a redelivered click) resume this same restoration;
    a watch or a reconciliation never sets it.
    """
    repository = identity['repository']
    live = _live_check(check, repository, identity['check_run_id'])
    if not _check_matches(check, live, identity, attempt_id):
        _finish(runtime, delivery_key, 'skipped', 'the check is no longer this selection', now)
        runtime.metrics.emit('ReconcileFenced', outcome=mode)
        return False
    if _reported(live):
        _settle_completed(runtime, import_key, delivery_key, attempt_id,
                          'the check already has an outcome', now)
        runtime.metrics.emit('ReconcileSettled', outcome=mode)
        return False
    if not runtime.store.set_import(import_key, 'restore_ready', 'restoring a failed dispatch',
                                    now=now, lease_seconds=runtime.settings.lease_seconds,
                                    attempt_id=attempt_id, restore_safe=True,
                                    expect=('processing', 'unknown', 'restore_ready')):
        _finish(runtime, delivery_key, 'skipped', 'superseded import attempt', now)
        runtime.metrics.emit('ReconcileFenced', outcome=mode)
        return False
    try:
        check.restore_action(identity, title, summary)
    except (PermanentError, TransientError) as error:
        runtime.store.set_import(import_key, 'restore_ready',
                                 f'could not restore the check action: {error}', now=now,
                                 lease_seconds=runtime.settings.lease_seconds,
                                 attempt_id=attempt_id, restore_safe=True,
                                 expect=('restore_ready',))
        runtime.metrics.emit('RecoveryRestoreFailed', outcome=mode)
        logger.error('could not restore the check action: check=%s attempt=%s reason=%s',
                     identity['check_run_id'], attempt_id, error)
        if attempt < runtime.settings.max_dispatch_attempts:
            try:
                _schedule(runtime, message, 'restore', attempt + 1, attempt_id, now, now)
            except TransientError:
                # Keep the current delivery retryable under the same owner;
                # acknowledging it would end restoration with attempts left.
                logger.error('could not schedule action restoration: check=%s',
                             identity['check_run_id'])
                raise
            _finish(runtime, delivery_key, 'unknown', 'restore retry scheduled', now)
        else:
            _finish(runtime, delivery_key, 'unknown', 'could not restore the check action', now)
        return False
    if not runtime.store.set_import(import_key, 'failed', 'check action restored for a retry',
                                    now=now, attempt_id=attempt_id, expect=('restore_ready',)):
        # The restore itself is idempotent, but an unconfirmed terminal write
        # must not be reported as success. Keep the message retryable.
        raise TransientError('could not acknowledge the restored import attempt')
    _finish(runtime, delivery_key, 'failed', 'check action restored for a retry', now)
    runtime.metrics.emit('RecoveryRestored', outcome=mode)
    logger.warning('restored the import action after a provably undelivered dispatch: '
                   'check=%s attempt=%s', identity['check_run_id'], attempt_id)
    return True


def _check_matches(check, live, identity, attempt_id):
    if live is None:
        return False
    if (live.get('id') != identity['check_run_id'] or
            live.get('name') != check.CHECK_NAME or
            (live.get('app') or {}).get('slug') != check.app_slug() or
            not same_selection(live.get('external_id'), identity['external_id'])):
        return False
    parsed = parse_external_id(live.get('external_id'))
    return parsed is not None and parsed.get('attempt') == attempt_id


def find_dispatch_run(check, repository, workflow, dispatched_after, check_run_id, attempt_id=None):
    # The attempt owner is unique, so a modest skew allowance is enough to find
    # the run belonging to this dispatch without matching an older attempt.
    since = datetime.fromtimestamp(int(dispatched_after) - 600, timezone.utc)
    endpoint = (f'repos/{repository}/actions/workflows/{workflow}/runs'
                f'?event=workflow_dispatch&created={quote(">=" + since.strftime("%Y-%m-%dT%H:%M:%SZ"))}'
                f'&per_page=50')
    value = check.github('GET', endpoint) or {}
    marker = f'(check {check_run_id})' + (f' attempt {attempt_id}' if attempt_id else '')
    for run in value.get('workflow_runs') or []:
        if marker in (run.get('display_title') or ''):
            return run
    return None


def _refresh(runtime, check, repository, number):
    try:
        check.publish_check(repository, number)
    except (PermanentError, TransientError, ValueError) as error:
        logger.warning('could not refresh the check after a stale click: %s', error)
