"""Durable delivery deduplication and repository/PR execution ownership."""
import re
import time

from .errors import TransientError


DELIVERY_CLAIM = ('attribute_not_exists(pk) OR #status = :retry OR '
                  '(#status = :processing AND delivery_lease_expires_at < :now)')
NAMES = {'#status': 'status'}
DELIVERY_LEASE_SECONDS = 300
PLACEHOLDER = re.compile(r'[:#][A-Za-z0-9_]+')


def _conditional_failure(error):
    return getattr(error, 'response', {}).get('Error', {}).get('Code') == (
        'ConditionalCheckFailedException')


def _expression_contract(expression, condition, values):
    """Return the names used, rejecting a malformed DynamoDB update request.

    DynamoDB rejects a request that references a missing value/name or that
    supplies an unused value/name. Those are programming errors, not transient
    service failures, so fail before the call and never retry them as such.
    """
    text = f'{expression} {condition}'
    tokens = set(PLACEHOLDER.findall(text))
    value_tokens = {token for token in tokens if token.startswith(':')}
    name_tokens = {token for token in tokens if token.startswith('#')}
    missing = sorted(value_tokens - set(values))
    unused = sorted(set(values) - value_tokens)
    unknown = sorted(name_tokens - set(NAMES))
    if missing:
        raise ValueError(f'update expression references undefined values: {missing}')
    if unused:
        raise ValueError(f'update expression supplies unused values: {unused}')
    if unknown:
        raise ValueError(f'update expression references undefined names: {unknown}')
    return {name: NAMES[name] for name in name_tokens}


class DurableStore:
    def __init__(self, table=None, table_name=None, ttl_seconds=2_592_000, clock=time.time):
        self._table = table
        self._table_name = table_name
        self._ttl = ttl_seconds
        self._clock = clock

    def _aws(self):
        if self._table is None:
            import boto3
            self._table = boto3.resource('dynamodb').Table(self._table_name)
        return self._table

    def _update(self, key, expression, values, condition):
        names = _expression_contract(expression, condition, values)
        request = {
            'Key': {'pk': key},
            'UpdateExpression': expression,
            'ConditionExpression': condition,
            'ExpressionAttributeValues': values,
        }
        if names:
            request['ExpressionAttributeNames'] = names
        try:
            self._aws().update_item(**request)
            return True
        except Exception as error:
            if _conditional_failure(error):
                return False
            raise TransientError('the idempotency store is unavailable') from None

    @staticmethod
    def delivery_key(delivery):
        return f'delivery#{delivery}'

    @staticmethod
    def execution_key(repository, number):
        return f'execution#{repository}#{number}'

    def claim_delivery(self, delivery, now=None, lease_seconds=DELIVERY_LEASE_SECONDS):
        now = int(now if now is not None else self._clock())
        return self._update(
            self.delivery_key(delivery),
            'SET #status = :processing, updated_at = :now, expires_at = :ttl, '
            'delivery_lease_expires_at = :lease, '
            'attempt = if_not_exists(attempt, :zero) + :one',
            {':processing': 'processing', ':retry': 'retry', ':now': now,
             ':ttl': now + self._ttl, ':lease': now + lease_seconds,
             ':zero': 0, ':one': 1},
            DELIVERY_CLAIM)

    def set_delivery(self, delivery, status, reason='', now=None):
        now = int(now if now is not None else self._clock())
        self._update(
            self.delivery_key(delivery),
            'SET #status = :status, reason = :reason, updated_at = :now, expires_at = :ttl',
            {':status': status, ':reason': reason[:500], ':now': now, ':ttl': now + self._ttl},
            'attribute_exists(pk)')

    def delivery_state(self, delivery):
        value = self._get(self.delivery_key(delivery))
        return value.get('status') if value else None

    def claim_execution(self, key, identity, attempt_id, delivery, received_at):
        # One atomic write consumes this check and owns the whole PR. Keep the
        # check high-water mark and release time indefinitely, including when
        # idle. DynamoDB TTL applies only to independent delivery rows.
        return self._update(
            key,
            'SET #status = :claiming, attempt_id = :attempt, check_id = :check, '
            'action_check_id = :check, selection = :selection, '
            'delivery_id = :delivery, clicked_at = :clicked '
            'REMOVE admitted_run, dispatched_run, attestation_deadline, dispatch_at, watch_pending',
            {':claiming': 'claiming', ':released': 'released', ':attempt': attempt_id,
             ':check': identity['check_run_id'], ':selection': identity['external_id'],
             ':delivery': delivery, ':clicked': received_at},
            'attribute_not_exists(pk) OR (#status = :released AND '
            'check_id < :check AND next_check_id <= :check AND released_at < :clicked)')

    def execution_state(self, key):
        return self._get(key)

    def advance_execution(self, key, owner, status, **fields):
        """Compare owner, bound check, phase and admission before crossing a fence."""
        values = {':attempt': owner['attempt_id'], ':previous': owner['status'],
                  ':check': owner['check_id'], ':status': status}
        condition = 'attempt_id = :attempt AND #status = :previous AND check_id = :check'
        if owner.get('admitted_run') is None:
            condition += ' AND attribute_not_exists(admitted_run)'
        else:
            condition += ' AND admitted_run = :admitted'
            values[':admitted'] = owner['admitted_run']
        setters = ['#status = :status']
        for name, value in fields.items():
            setters.append(f'{name} = :new_{name}')
            values[f':new_{name}'] = value
        return self._update(key, 'SET ' + ', '.join(setters), values, condition)

    def admit_execution(self, key, check_id, attempt_id, run_id, now):
        return self._update(
            key, 'SET admitted_run = :run',
            {':check': check_id, ':attempt': attempt_id, ':run': run_id, ':now': now,
             ':sending': 'sending', ':dispatched': 'dispatched', ':uncertain': 'uncertain'},
            'check_id = :check AND attempt_id = :attempt '
            'AND #status IN (:sending, :dispatched, :uncertain) '
            'AND attestation_deadline >= :now '
            'AND (attribute_not_exists(dispatched_run) OR dispatched_run = :run) '
            'AND (attribute_not_exists(admitted_run) OR admitted_run = :run)')

    def _get(self, key):
        try:
            # Ownership checks must observe the latest conditional write; an
            # eventually consistent read can accept a superseded reconciliation.
            return self._aws().get_item(Key={'pk': key}, ConsistentRead=True).get('Item')
        except Exception:
            raise TransientError('the idempotency store is unavailable') from None
