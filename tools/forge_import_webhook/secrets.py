"""Secrets Manager access with a short in-process cache.

Lambda containers are reused, so caching avoids one Secrets Manager call per
webhook. Values are never logged and never placed in the function environment.
"""
import json
import time

from .errors import TransientError


class Secrets:
    def __init__(self, client=None, clock=time.time, ttl_seconds=300):
        self._client = client
        self._clock = clock
        self._ttl = ttl_seconds
        self._cache = {}

    def _aws(self):
        if self._client is None:
            import boto3
            self._client = boto3.client('secretsmanager')
        return self._client

    def _get(self, arn):
        cached = self._cache.get(arn)
        if cached and cached[0] > self._clock():
            return cached[1]
        try:
            response = self._aws().get_secret_value(SecretId=arn)
        except Exception as error:  # botocore error shape varies; classify without importing it
            code = getattr(error, 'response', {}).get('Error', {}).get('Code')
            if code in {'ResourceNotFoundException', 'InvalidRequestException'}:
                raise TransientError(f'secret {arn} is not available yet') from None
            raise TransientError('secret lookup failed') from None
        value = response.get('SecretString')
        if not isinstance(value, str) or not value:
            raise TransientError(f'secret {arn} has no SecretString')
        self._cache[arn] = (self._clock() + self._ttl, value)
        return value

    def value(self, arn):
        return self._get(arn)

    def json(self, arn):
        try:
            value = json.loads(self._get(arn))
        except ValueError:
            # Evict the rejected string so an operator's corrected secret is
            # read on the next attempt instead of after the cache TTL.
            self._cache.pop(arn, None)
            raise TransientError(f'secret {arn} is not valid JSON') from None
        if not isinstance(value, dict):
            self._cache.pop(arn, None)
            raise TransientError(f'secret {arn} is not a JSON object')
        return value

    def clear(self):
        self._cache.clear()
