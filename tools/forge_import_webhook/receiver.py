"""API Gateway HTTP API receiver: verify, bound, and enqueue only."""
import json
import logging

from . import envelope
from .errors import PermanentError, Rejected, TransientError
from .runtime import get_receiver_runtime


logger = logging.getLogger('forge_import_webhook.receiver')


def _request(event):
    context = (event.get('requestContext') or {}).get('http') or {}
    method = context.get('method') or event.get('httpMethod') or ''
    path = event.get('rawPath') or event.get('path') or '/'
    return method.upper(), path


def _response(status, body=None, headers=None):
    response = {
        'statusCode': status,
        'headers': {'cache-control': 'no-store', **(headers or {})},
    }
    if body is not None:
        response['headers']['content-type'] = 'application/json'
        response['body'] = json.dumps(body, separators=(',', ':'))
    return response


def health(runtime):
    return _response(200, {'status': 'ok', 'service': 'forge-import-webhook',
                           'version': runtime.settings.service_version})


def handler(event, context=None):
    runtime = get_receiver_runtime()
    method, path = _request(event)
    if method == 'GET' and path.rstrip('/').endswith('/health'):
        return health(runtime)
    if method != 'POST' or path.rstrip('/') != '/github/webhook':
        return _response(404, {'status': 'not_found'})
    try:
        raw = envelope.request_bytes(event, runtime.settings.max_payload_bytes)
        envelope.verify_signature(raw, envelope.header(event, 'X-Hub-Signature-256'),
                                  runtime.webhook_secret())
        payload = envelope.parse_payload(raw)
        kind = envelope.header(event, 'X-GitHub-Event')
        if kind == 'check_run' and envelope.is_import_click(payload):
            envelope.validate_click(payload, runtime.settings.repository)
            stage = 'dispatch'
        elif kind == 'issue_comment':
            envelope.recovery_request(payload, runtime.settings.repository)
            stage = 'recover'
        else:
            return _response(204)
        delivery = envelope.delivery_id(event)
        message = envelope.message(payload, delivery, runtime.clock())
        runtime.queue.send({**message, 'event': kind, 'stage': stage})
    except Rejected as error:
        if error.status == 204:
            return _response(204)
        runtime.metrics.emit('WebhookRejected', outcome=str(error.status))
        logger.warning('webhook rejected: status=%s reason=%s', error.status, error.reason)
        return _response(error.status, {'status': 'rejected', 'reason': error.reason})
    except (TransientError, PermanentError) as error:
        runtime.metrics.emit('WebhookFailed')
        logger.error('webhook could not be accepted: %s', error)
        return _response(500, {'status': 'unavailable'})
    except Exception:
        runtime.metrics.emit('WebhookFailed')
        logger.exception('unexpected webhook failure')
        return _response(500, {'status': 'unavailable'})
    runtime.metrics.emit('WebhookAccepted')
    logger.info('webhook accepted: delivery=%s stage=%s', delivery, stage)
    return _response(202, {'status': 'accepted'})
