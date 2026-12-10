"""Durable, conditional idempotency and leases backed by DynamoDB.

Two item kinds share one table:

``delivery#<id>``
    A webhook delivery may be processed at most once. A transient failure sets
    ``retry`` so the SQS redelivery can reclaim it.

``import#<repo>#<pr>#<head>#<check>``
    At most one dispatch per pinned check execution. Concurrent duplicate
    deliveries lose the conditional claim and stop. Expired leases (including an
    abandoned `recovering` state) and previously failed attempts are reclaimable;
    completed and skipped imports are not. Each claim stores an opaque attempt
    owner so a superseded attempt cannot overwrite the state or check outcome of
    its replacement.
"""
import time
from hashlib import sha256

from .errors import TransientError


DELIVERY_CLAIM = ('attribute_not_exists(pk) OR #status = :retry OR '
                  '(#status = :processing AND delivery_lease_expires_at < :now)')
IMPORT_CLAIM = ('attribute_not_exists(pk) OR #status IN (:retry, :failed) OR '
                '((#status = :processing OR #status = :unknown OR #status = :recovering) '
                'AND lease_expires_at < :now)')
NAMES = {'#status': 'status'}
DELIVERY_LEASE_SECONDS = 300


def _conditional_failure(error):
    return getattr(error, 'response', {}).get('Error', {}).get('Code') == (
        'ConditionalCheckFailedException')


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
        try:
            self._aws().update_item(
                Key={'pk': key},
                UpdateExpression=expression,
                ConditionExpression=condition,
                ExpressionAttributeNames=NAMES,
                ExpressionAttributeValues=values,
            )
            return True
        except Exception as error:
            if _conditional_failure(error):
                return False
            raise TransientError('the idempotency store is unavailable') from None

    @staticmethod
    def delivery_key(delivery):
        return f'delivery#{delivery}'

    @staticmethod
    def import_key(repository, number, head, check_run_id):
        value = f'{repository}|{number}|{head}|{check_run_id}'.encode()
        return 'import#' + sha256(value).hexdigest()[:40]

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

    def claim_import(self, key, attempt_id, now=None, lease_seconds=900):
        now = int(now if now is not None else self._clock())
        return self._update(
            key,
            'SET #status = :processing, attempt_id = :attempt, updated_at = :now, '
            'expires_at = :ttl, lease_expires_at = :lease, '
            'attempt = if_not_exists(attempt, :zero) + :one',
            {':processing': 'processing', ':retry': 'retry', ':failed': 'failed',
             ':unknown': 'unknown', ':recovering': 'recovering', ':attempt': attempt_id,
             ':now': now, ':ttl': now + self._ttl,
             ':lease': now + lease_seconds, ':zero': 0, ':one': 1},
            IMPORT_CLAIM)

    def set_import(self, key, status, reason='', run_url='', now=None, lease_seconds=0,
                   attempt_id=None):
        now = int(now if now is not None else self._clock())
        condition = 'attribute_exists(pk)'
        values = {':status': status, ':reason': reason[:500], ':run_url': run_url[:500],
                  ':lease': now + lease_seconds, ':now': now, ':ttl': now + self._ttl}
        if attempt_id is not None:
            condition += ' AND attempt_id = :attempt'
            values[':attempt'] = attempt_id
        return self._update(
            key,
            'SET #status = :status, reason = :reason, run_url = :run_url, '
            'lease_expires_at = :lease, updated_at = :now, expires_at = :ttl',
            values,
            condition)

    def import_state(self, key):
        return self._get(key)

    def _get(self, key):
        try:
            # Ownership checks must observe the latest conditional write; an
            # eventually consistent read can accept a superseded reconciliation.
            return self._aws().get_item(Key={'pk': key}, ConsistentRead=True).get('Item')
        except Exception:
            raise TransientError('the idempotency store is unavailable') from None
