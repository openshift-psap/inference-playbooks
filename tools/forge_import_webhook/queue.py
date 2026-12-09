"""SQS producer for the receiver, worker requeue, and reconciliation."""
import json
import time

from .errors import PermanentError, TransientError


MAX_DELAY_SECONDS = 900


class ImportQueue:
    def __init__(self, queue_url, client=None):
        self._queue_url = queue_url
        self._client = client

    def _aws(self):
        if self._client is None:
            import boto3
            self._client = boto3.client('sqs')
        return self._client

    def send(self, message, delay_seconds=0):
        delay = max(0, min(int(delay_seconds), MAX_DELAY_SECONDS))
        try:
            self._aws().send_message(
                QueueUrl=self._queue_url,
                MessageBody=json.dumps(message, separators=(',', ':')),
                DelaySeconds=delay,
            )
        except Exception as error:
            code = getattr(error, 'response', {}).get('Error', {}).get('Code')
            if code in {'InvalidParameterValue', 'InvalidMessageContents'}:
                raise PermanentError('the queue rejected the message') from None
            raise TransientError('the queue is unavailable') from None


class Metrics:
    """CloudWatch Embedded Metric Format without extra dependencies or payloads."""

    NAMESPACE = 'ForgeImportWebhook'

    def __init__(self, stream=None, service_version='dev', clock=time.time):
        self._stream = stream
        self._version = service_version
        self._clock = clock

    def emit(self, name, value=1, unit='Count', outcome=None):
        document = {
            '_aws': {
                'Timestamp': int(self._clock() * 1000),
                'CloudWatchMetrics': [{
                    'Namespace': self.NAMESPACE,
                    'Dimensions': [['Service']],
                    'Metrics': [{'Name': name, 'Unit': unit}],
                }],
            },
            'Service': 'forge-import-webhook',
            'Version': self._version,
            name: value,
        }
        if outcome:
            document['Outcome'] = outcome
        if self._stream is None:
            import sys
            self._stream = sys.stdout
        self._stream.write(json.dumps(document, separators=(',', ':')) + '\n')
        self._stream.flush()
