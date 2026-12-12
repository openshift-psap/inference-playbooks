"""Boundary validation for GitHub webhook deliveries at API Gateway."""
import base64
import binascii
import hashlib
import hmac
import json
import re
import time

from forge_import_check import ACTION_IDENTIFIER, CHECK_NAME

from .errors import Rejected


DELIVERY = re.compile(r'[A-Za-z0-9-]{8,64}')
SHA = re.compile(r'[a-f0-9]{40}')
LOGIN = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}')
ATTEMPT = re.compile(r'[a-f0-9]{16}')
RECOVERY = re.compile(r'/recover-forge-import ([1-9][0-9]{0,18})')


def positive_id(value):
    return type(value) is int and value > 0


def recovery_request(payload, repository):
    """Recognize a newly created maintainer command on a PR, never an edit."""
    issue = payload.get('issue') or {}
    comment = payload.get('comment') or {}
    sender = payload.get('sender') or {}
    author = comment.get('user') or {}
    command = RECOVERY.fullmatch(str(comment.get('body', '')).strip())
    if (payload.get('action') != 'created' or not command or not issue.get('pull_request')
            or (payload.get('repository') or {}).get('full_name') != repository):
        raise Rejected(204, 'not a Forge import recovery request')
    if (sender.get('type') != 'User' or sender.get('login') != author.get('login')
            or not LOGIN.fullmatch(str(sender.get('login')))
            or not positive_id(sender.get('id')) or sender['id'] != author.get('id')
            or not positive_id(issue.get('number')) or not positive_id(comment.get('id'))):
        raise Rejected(400, 'invalid recovery sender or pull request')
    return repository, issue['number'], int(command[1])


def header(event, name):
    wanted = name.lower()
    for key, value in (event.get('headers') or {}).items():
        if key.lower() == wanted:
            return value
    return None


def request_bytes(event, max_bytes):
    body = event.get('body')
    if body is None:
        raise Rejected(400, 'missing request body')
    if event.get('isBase64Encoded'):
        try:
            raw = base64.b64decode(body, validate=True)
        except (binascii.Error, ValueError):
            raise Rejected(400, 'invalid base64 request body') from None
    elif isinstance(body, str):
        raw = body.encode('utf-8')
    else:
        raise Rejected(400, 'unsupported request body')
    if not raw or len(raw) > max_bytes:
        raise Rejected(413 if raw else 400, 'request body size is not acceptable')
    return raw


def verify_signature(raw, signature, secret):
    if not isinstance(signature, str) or not signature.startswith('sha256='):
        raise Rejected(401, 'missing X-Hub-Signature-256')
    expected = 'sha256=' + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise Rejected(401, 'webhook signature mismatch')


def parse_payload(raw):
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise Rejected(400, 'webhook body is not JSON') from None
    if not isinstance(value, dict):
        raise Rejected(400, 'webhook body is not a JSON object')
    return value


def delivery_id(event):
    value = header(event, 'X-GitHub-Delivery')
    if not isinstance(value, str) or not DELIVERY.fullmatch(value):
        raise Rejected(400, 'missing or invalid X-GitHub-Delivery')
    return value


def is_import_click(payload):
    requested = payload.get('requested_action') or {}
    return (payload.get('action') == 'requested_action' and
            requested.get('identifier') == ACTION_IDENTIFIER)


def validate_click(payload, repository):
    """Cheap checks only; the worker re-reads live GitHub state."""
    if (payload.get('repository') or {}).get('full_name') != repository:
        raise Rejected(204, 'webhook is for another repository')
    check = payload.get('check_run') or {}
    if check.get('name') != CHECK_NAME:
        raise Rejected(204, 'webhook is for another check')
    if not isinstance(check.get('id'), int) or check['id'] < 1:
        raise Rejected(400, 'check run has no identity')
    pulls = check.get('pull_requests') or []
    if len(pulls) != 1 or not isinstance(pulls[0].get('number'), int):
        raise Rejected(400, 'check run must reference exactly one pull request')
    head = (pulls[0].get('head') or {}).get('sha')
    if not isinstance(head, str) or not SHA.fullmatch(head) or check.get('head_sha') != head:
        raise Rejected(400, 'check run head is invalid')
    sender = (payload.get('sender') or {}).get('login')
    if not isinstance(sender, str) or not LOGIN.fullmatch(sender):
        raise Rejected(400, 'webhook has no requesting user')


def message(payload, delivery, received_at=None):
    return {
        'v': 1,
        'delivery': delivery,
        'received_at': int(received_at if received_at is not None else time.time()),
        'event': 'check_run',
        'payload': payload,
    }
