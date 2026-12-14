"""Own one App import per PR and reconcile it without rewriting its outcome."""
import json
import logging
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import quote

from forge_import_check import (MAX_ATTESTATION_AGE, latest_action_check, parse_external_id,
                                published_checks, same_selection)

from . import envelope
from .errors import PermanentError, Rejected, TransientError
from .runtime import get_worker_runtime

logger = logging.getLogger('forge_import_webhook.worker')
ADMISSION_PATH = '/github/forge-import-admission'


def handler(event, context=None):
    runtime = get_worker_runtime()
    if event.get('rawPath') == ADMISSION_PATH:
        return admit(event, runtime)
    failures = []
    for record in event.get('Records') or []:
        message_id = record.get('messageId') or ''
        try:
            body = record.get('body')
            if not isinstance(body, str):
                raise PermanentError('queue message has no body')
            process(json.loads(body), runtime, runtime.check_module())
        except Exception as error:
            outcome = 'transient' if isinstance(error, TransientError) else 'unexpected'
            runtime.metrics.emit('WorkerRecordFailure', outcome=outcome)
            if outcome == 'transient':
                logger.warning('queue message will be retried: id=%s reason=%s', message_id, error)
            else:
                logger.exception('unexpected queue message failure: id=%s', message_id)
            failures.append({'itemIdentifier': message_id})
    return {'batchItemFailures': failures}


def admit(event, runtime):
    """Grant the trusted workflow one run identity before it can import or report."""
    try:
        raw = envelope.request_bytes(event, 2048)
        envelope.verify_signature(raw, envelope.header(event, 'X-Forge-Admission-Signature'),
                                  runtime.dispatch_secret())
        request = envelope.parse_payload(raw)
        if (set(request) != {'repository', 'pr_number', 'check_id', 'attempt_id', 'run_id'}
                or request['repository'] != runtime.settings.repository
                or not envelope.ATTEMPT.fullmatch(str(request['attempt_id']))
                or not all(envelope.positive_id(request[field])
                           for field in ('pr_number', 'check_id', 'run_id'))):
            raise Rejected(400, 'invalid workflow admission request')
        key = runtime.store.execution_key(request['repository'], request['pr_number'])
        allowed = runtime.store.admit_execution(key, request['check_id'], request['attempt_id'],
                                                request['run_id'], int(runtime.clock()))
        return {'statusCode': 204 if allowed else 409}
    except Rejected as error:
        return {'statusCode': error.status}
    except (PermanentError, TransientError):
        return {'statusCode': 503}


def process(message, runtime, check):
    if not isinstance(message, dict) or message.get('v') not in {1, 2}:
        raise PermanentError('unsupported queue message version')
    delivery, payload = message.get('delivery'), message.get('payload')
    if not isinstance(delivery, str) or not delivery or not isinstance(payload, dict):
        raise PermanentError('queue message is missing its delivery or payload')
    stage = message.get('stage', 'dispatch')
    # Pre-upgrade reconciliation messages do not own a PR execution row.
    if stage == 'reconcile':
        return
    if stage == 'watch':
        iteration, attempt_id = message.get('iteration'), message.get('attempt_id')
        if (message['v'] != 2 or not envelope.positive_id(iteration)
                or not envelope.ATTEMPT.fullmatch(str(attempt_id))):
            raise PermanentError('invalid watch message')
        delivery_key = f'watch:{attempt_id}:{iteration}'
    elif stage == 'recover':
        comment_id = (payload.get('comment') or {}).get('id')
        if not envelope.positive_id(comment_id):
            raise PermanentError('recovery message has no signed comment identity')
        delivery_key = f'recovery:{comment_id}'
    elif stage == 'dispatch':
        delivery_key = delivery
    else:
        raise PermanentError('unknown queue message stage')

    now = int(runtime.clock())
    if not runtime.store.claim_delivery(delivery_key, now):
        runtime.metrics.emit('DeliveryDuplicate', outcome=stage)
        return
    try:
        if stage == 'dispatch':
            reason = _dispatch(message, runtime, check)
        elif stage == 'watch':
            reason = _watch(message, runtime, check)
        else:
            reason = _recover(payload, runtime, check)
    except TransientError as error:
        runtime.store.set_delivery(delivery_key, 'retry', str(error), now)
        raise
    except (ValueError, PermanentError, Rejected) as error:
        runtime.store.set_delivery(delivery_key, 'skipped', str(error), now)
        runtime.metrics.emit('ImportSkipped', outcome=stage)
        logger.warning('request refused: delivery=%s stage=%s reason=%s', delivery, stage, error)
        return
    runtime.store.set_delivery(delivery_key, 'completed', reason, now)
    logger.info('request processed: delivery=%s stage=%s reason=%s', delivery, stage, reason)


def _key(runtime, repository, number):
    if repository != runtime.settings.repository:
        raise ValueError('request is for an unconfigured repository')
    return runtime.store.execution_key(repository, number)


def _require_maintainer(check, repository, payload):
    sender = (payload.get('sender') or {}).get('login')
    if not isinstance(sender, str) or not envelope.LOGIN.fullmatch(sender):
        raise ValueError('request has no authenticated sender')
    if check.permission_of(repository, sender) not in check.MAINTAINERS:
        raise ValueError('requester lacks repository write permission')
    return sender


def _owned_check(check, repository, owner):
    live = check.github('GET', f"repos/{repository}/check-runs/{owner['check_id']}")
    pinned = parse_external_id((live or {}).get('external_id'))
    if (not live or live.get('id') != owner['check_id'] or live.get('name') != check.CHECK_NAME
            or (live.get('app') or {}).get('slug') != check.app_slug()
            or not same_selection(live.get('external_id'), owner['selection'])
            or live.get('head_sha') != pinned['head']
            or pinned['attempt'] not in {None, owner['attempt_id']}):
        raise ValueError('the check no longer matches the owned Forge selection')
    return live, pinned


def _confirm_created_check(check, repository, owner):
    # A newly created check can return 404 before it becomes readable.
    for delay in (0.5, 1):
        try:
            return _owned_check(check, repository, owner)
        except PermanentError as error:
            if getattr(error, 'http_status', None) != 404:
                raise
            time.sleep(delay)
    return _owned_check(check, repository, owner)


def _dispatch(message, runtime, check):
    payload, delivery = message['payload'], message['delivery']
    identity = check.event_identity(payload)
    repository, number = identity['repository'], identity['number']
    key = _key(runtime, repository, number)
    current = runtime.store.execution_state(key)
    same_check = (current
                  and current.get('action_check_id', current['check_id']) == identity['check_run_id']
                  and current['selection'] == identity['external_id'])
    if same_check and current.get('watch_pending') and current['delivery_id'] == delivery:
        # A redelivery resumes an already authorized, read-only handoff even
        # when the head, selection or requester's permission has since changed.
        _handoff(runtime, message, key, current)
        return 'resumed pending watch for the original delivery'
    sender = _require_maintainer(check, repository, payload)
    if same_check and current['status'] != 'released':
        if current['status'] == 'closed':
            return _finish_closed(runtime, check, key, current)
        if current.get('watch_pending'):
            _handoff(runtime, message, key, current)
        return 'another click already owns this PR'
    if not runtime.settings.action_enabled:
        return 'the import button is disabled in the webhook deployment'

    state = check.discover(repository, number)
    if (state['state'] not in {'available', 'imported'} or state['head_sha'] != identity['head_sha']
            or state['run_id'] != identity['run_id'] or state['workspace'] != identity['workspace']):
        return 'stale PR head or execution selection'
    live, pinned = _owned_check(check, repository, {
        'check_id': identity['check_run_id'], 'selection': identity['external_id'],
        'attempt_id': None})
    if not check.action_ready(live):
        return 'the check is not an enabled fresh action'
    checks = published_checks(repository, identity['head_sha'])
    newest = latest_action_check(checks, identity['external_id'])
    if newest is None or newest['id'] != live['id']:
        return 'the check is not the latest published action'
    received_at = message.get('received_at')
    if not envelope.positive_id(received_at):
        raise ValueError('click has no trusted reception timestamp')
    if current and current['status'] != 'released':
        if current['status'] == 'closed':
            return _finish_closed(runtime, check, key, current)
        # The last scheduled watch can precede a normal report. A fresh,
        # authorized click may finish that settlement, but never dispatches
        # in the same delivery. Unreported runs still require recovery.
        return (_finish_reported(runtime, check, key, current)
                or 'another click already owns this PR')
    if current:
        if received_at <= current['released_at']:
            return 'this click predates the last release'
        minimum_check_id = max(current['check_id'] + 1, current['next_check_id'])
        if live['id'] < minimum_check_id:
            # A restored head or selection can still show an action older than
            # the PR-wide floor. Publish immutably and require a new click.
            check.publish_check(repository, number, minimum_check_id=minimum_check_id)
            return 'below-fence action refreshed; no workflow dispatched'
    dispatch_secret = runtime.dispatch_secret()
    owner = {'attempt_id': secrets.token_hex(8), 'status': 'claiming',
             'check_id': live['id'], 'selection': identity['external_id']}
    if not runtime.store.claim_execution(key, identity, owner['attempt_id'], delivery, received_at):
        return 'the PR is owned or this action predates the last release'
    logger.info('PR execution claimed: pr=%s check=%s attempt=%s',
                number, owner['check_id'], owner['attempt_id'])
    try:
        check.consume_action(identity)
        created = check.create_execution_check(identity, state, owner['attempt_id'])
        if not envelope.positive_id((created or {}).get('id')) or created['id'] <= owner['check_id']:
            return 'execution check creation unconfirmed; recovery required'
        # Only this reservation may bind the returned ID. A timeout/crash is
        # never retried, and recovery racing this CAS prevents dispatch.
        if not runtime.store.advance_execution(key, owner, 'claiming', check_id=created['id']):
            return 'recovery closed the claim before execution check binding'
        owner['check_id'] = created['id']
        identity = {**identity, 'check_run_id': created['id']}
        logger.info('execution check bound: pr=%s check=%s attempt=%s',
                    number, owner['check_id'], owner['attempt_id'])
        live, pinned = _confirm_created_check(check, repository, owner)
        if live.get('status') != 'in_progress' or pinned['attempt'] != owner['attempt_id']:
            return 'check claim unconfirmed; recovery can replace it'
    except (PermanentError, TransientError) as error:
        # No dispatch reservation was made. An authorized recovery can close
        # this phase even if creation landed and its response/GET was lost.
        logger.warning('check claim unconfirmed: pr=%s check=%s reason=%s',
                       number, owner['check_id'], error)
        return 'check claim unconfirmed; recovery can replace it'

    issued_at = int(runtime.clock())
    deadline = issued_at + MAX_ATTESTATION_AGE
    if not runtime.store.advance_execution(key, owner, 'sending', dispatch_at=issued_at,
                                           attestation_deadline=deadline, watch_pending=True):
        return 'recovery closed the claim before dispatch'
    owner['status'] = 'sending'
    logger.info('dispatch reserved: pr=%s check=%s attempt=%s',
                number, owner['check_id'], owner['attempt_id'])
    run_id = None
    try:
        result = check.dispatch_import(repository, identity, sender, state['comment_id'], delivery,
                                       secret=dispatch_secret, attempt_id=owner['attempt_id'],
                                       issued_at=issued_at, return_run_details=True)
    except (PermanentError, ValueError):
        # GitHub explicitly rejected the request (or no POST was made).
        logger.warning('dispatch rejected: pr=%s check=%s attempt=%s',
                       number, owner['check_id'], owner['attempt_id'])
        return _close(runtime, check, key, owner)
    except TransientError:
        result = None
    status = 'uncertain'
    if isinstance(result, dict) and envelope.positive_id(result.get('workflow_run_id')):
        run_id = result['workflow_run_id']
        status = 'dispatched'
        runtime.metrics.emit('ImportDispatched')
    logger.info('dispatch result: pr=%s check=%s attempt=%s status=%s run=%s',
                number, owner['check_id'], owner['attempt_id'], status, run_id)

    # The workflow can admit before the dispatch response. Merge its admission
    # into our observation; never regress a state already closed by recovery.
    fields = {'dispatched_run': run_id} if run_id is not None else {}
    for _ in range(2):  # At most one distinct admission can race this write.
        current = runtime.store.execution_state(key)
        if current['attempt_id'] != owner['attempt_id'] or current['status'] != 'sending':
            break
        if runtime.store.advance_execution(key, current, status, **fields):
            _handoff(runtime, message, key, {**current, 'status': status, **fields})
            break
    return f'workflow dispatch {status}'


def _handoff(runtime, message, key, owner):
    _schedule(runtime, message, owner, 1)
    if not runtime.store.advance_execution(key, owner, owner['status'], watch_pending=False):
        logger.info('watch handoff acknowledgement fenced: attempt=%s', owner['attempt_id'])


def _schedule(runtime, message, owner, iteration):
    wait = runtime.settings.reconcile_delay_seconds * iteration
    runtime.queue.send({
        'v': 2, 'stage': 'watch', 'delivery': owner['delivery_id'], 'payload': message['payload'],
        'attempt_id': owner['attempt_id'], 'iteration': iteration,
    }, delay_seconds=min(wait, 900))


def _watch(message, runtime, check):
    identity = check.event_identity(message['payload'])
    repository, number = identity['repository'], identity['number']
    key = _key(runtime, repository, number)
    owner = runtime.store.execution_state(key)
    if not owner or owner['attempt_id'] != message['attempt_id'] or owner['status'] == 'released':
        return 'superseded watch'
    if owner['status'] == 'closed':
        return _finish_closed(runtime, check, key, owner)
    settled = _finish_reported(runtime, check, key, owner)
    if settled:
        return settled
    iteration = message['iteration']
    if iteration < runtime.settings.max_dispatch_attempts:
        current = runtime.store.execution_state(key)
        if (current['attempt_id'] == owner['attempt_id']
                and current['status'] in {'sending', 'dispatched', 'uncertain'}):
            _schedule(runtime, message, current, iteration + 1)
    return 'execution remains owned'


def _finish_reported(runtime, check, key, owner):
    if owner['status'] not in {'sending', 'dispatched', 'uncertain'}:
        return None
    selection = parse_external_id(owner['selection'])
    repository, number = selection['repository'], selection['number']
    runs = _dispatch_runs(check, runtime, repository, number, owner)
    if runs and _all_terminal(runs):
        live, pinned = _owned_check(check, repository, owner)
        if (pinned['attempt'] == owner['attempt_id'] and live.get('status') == 'completed'
                and live.get('conclusion') not in {None, 'action_required'}):
            return _close(runtime, check, key, owner)
    return None


def _recover(payload, runtime, check):
    request = envelope.recovery_request(payload, runtime.settings.repository)
    repository, number, check_id = request
    _require_maintainer(check, repository, payload)
    key = _key(runtime, repository, number)
    owner = runtime.store.execution_state(key)
    if (not owner or check_id not in {owner['check_id'], owner.get('action_check_id')}
            or owner['status'] == 'released'):
        return 'this check is no longer the PR execution owner'
    _owned_check(check, repository, owner)
    if owner['status'] == 'closed':
        return _finish_closed(runtime, check, key, owner)
    if owner['status'] != 'claiming':
        runs = _dispatch_runs(check, runtime, repository, number, owner)
        if runs and not _all_terminal(runs):
            return 'a matching workflow run is active, awaiting approval, or of unknown status'
        if not runs:
            # An empty listing is not evidence of non-delivery. Wait for the
            # original signed authorization to expire, then atomically revoke
            # admission. If a run already admitted, the CAS cannot close it.
            if (owner['status'] == 'dispatched' or owner.get('admitted_run') is not None
                    or int(runtime.clock()) <= owner['attestation_deadline']):
                return 'dispatch may still be live; execution remains owned'
    return _close(runtime, check, key, owner)


def _close(runtime, check, key, owner):
    if not runtime.store.advance_execution(key, owner, 'closed', watch_pending=False):
        return 'execution changed during reconciliation; no action was replaced'
    return _finish_closed(runtime, check, key, {**owner, 'status': 'closed'})


def _finish_closed(runtime, check, key, owner):
    selection = parse_external_id(owner['selection'])
    repository, number = selection['repository'], selection['number']
    current = runtime.store.execution_state(key)
    if current['attempt_id'] != owner['attempt_id'] or current['status'] != 'closed':
        return 'replacement already settled'
    # Recovery never PATCHes any check. A reporter (including an accepted
    # PATCH with a lost response) can only affect its bound execution check.
    published = check.publish_check(repository, number, action_enabled=runtime.settings.action_enabled,
                                    predecessor=(owner['check_id'], owner['attempt_id']))
    next_check_id = published.get('check_run_id')
    if next_check_id is None:
        return 'no successor can be published yet; execution remains closed'
    if runtime.settings.action_enabled and published['state'] not in {'available', 'imported'}:
        return 'no actionable successor yet; execution remains closed'
    if not runtime.store.advance_execution(key, owner, 'released', released_at=int(runtime.clock()),
                                            next_check_id=next_check_id):
        return 'replacement already settled'
    logger.info('execution released: pr=%s check=%s attempt=%s successor=%s',
                number, owner['check_id'], owner['attempt_id'], next_check_id)
    return 'execution released; original check left intact'


def _all_terminal(runs):
    return all(run.get('status') == 'completed' and run.get('conclusion') for run in runs)


def _dispatch_runs(check, runtime, repository, number, owner):
    workflow = runtime.settings.workflow_file
    branch = runtime.settings.dispatch_ref
    title = f"Forge import PR #{number} (check {owner['check_id']}) attempt {owner['attempt_id']}"

    def matches(run):
        if (not isinstance(run, dict)
                or not all(isinstance(run.get(field), str) for field in
                           ('display_title', 'event', 'head_branch', 'path'))):
            raise TransientError('GitHub returned an incomplete workflow run identity')
        return (run.get('display_title') == title and run.get('event') == 'workflow_dispatch'
                and run.get('head_branch') == branch
                and run['path'].split('@', 1)[0] == f'.github/workflows/{workflow}')

    run_ids = {owner.get('admitted_run'), owner.get('dispatched_run')} - {None}
    if run_ids:
        if len(run_ids) != 1:
            raise TransientError('the dispatched and admitted workflow IDs disagree')
        run_id = run_ids.pop()
        try:
            run = check.github('GET', f'repos/{repository}/actions/runs/{run_id}')
        except PermanentError as error:
            if getattr(error, 'http_status', None) != 404:
                raise
            # A newly accepted run may not be visible yet. Keep observing it,
            # but recovery still requires positive evidence for a known run.
            return []
        if not matches(run) or run.get('id') != run_id:
            raise TransientError('cannot confirm the known workflow run identity')
        return [run]
    since = datetime.fromtimestamp(int(owner['dispatch_at']) - 600, timezone.utc)
    endpoint = (f'repos/{repository}/actions/workflows/{workflow}/runs'
                f'?event=workflow_dispatch&created={quote(">=" + since.strftime("%Y-%m-%dT%H:%M:%SZ"))}'
                '&per_page=100')
    runs = check.github('GET', endpoint, paginate=True)
    if not isinstance(runs, list):
        raise TransientError('cannot read the complete workflow run listing')
    return [run for run in runs if matches(run)]
