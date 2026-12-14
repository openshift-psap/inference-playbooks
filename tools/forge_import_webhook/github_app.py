"""GitHub App authentication and a small urllib-based REST client.

The import worker runs in Lambda without ``gh``, so this module provides the
same request shape used by ``forge_import_check.github`` while minting a
short-lived installation token from the App private key in Secrets Manager.
"""
import base64
import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .errors import PermanentError, TransientError


logger = logging.getLogger(__name__)
BASE_URL = 'https://api.github.com'
INSTALLATION_PERMISSIONS = {
    'actions': 'write',
    'checks': 'write',
    'contents': 'read',
    'issues': 'read',
    'pull_requests': 'read',
}
LINK = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
# A hard safety cap, not a truncation point: reaching it means the response is
# incomplete and must be retried rather than accepted as a full listing.
MAX_PAGES = 100


def b64url(value):
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def app_jwt(client_id, private_key, now=None):
    """Build a 9-minute RS256 App JWT without a third-party JWT package."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    issued = int(now if now is not None else time.time())
    header = b64url(json.dumps({'alg': 'RS256', 'typ': 'JWT'}, separators=(',', ':')).encode())
    claims = b64url(json.dumps({'iat': issued - 60, 'exp': issued + 540, 'iss': client_id},
                               separators=(',', ':')).encode())
    signing_input = f'{header}.{claims}'.encode()
    try:
        key = serialization.load_pem_private_key(private_key.encode(), password=None)
    except (ValueError, TypeError):
        raise PermanentError('the App private key is not a readable PEM key') from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise PermanentError('the App private key is not an RSA key')
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return signing_input.decode() + '.' + b64url(signature)


def urllib_transport(method, url, headers, body, timeout=10):
    """Return ``(status, headers, body)`` and raise TransientError on transport faults."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        raise TransientError('GitHub API transport failed') from None


def _next_link(headers):
    for name, value in headers.items():
        if name.lower() == 'link':
            match = LINK.search(value or '')
            return match[1] if match else None
    return None


def _classify(status, headers):
    lowered = {name.lower(): value for name, value in headers.items()}
    if status == 429 or status == 408 or status >= 500:
        return TransientError
    if status == 403 and (lowered.get('x-ratelimit-remaining') == '0' or lowered.get('retry-after')):
        return TransientError
    return PermanentError


class GitHubApi:
    """REST client with the ``gh api``-compatible surface used by the checker."""

    def __init__(self, token_provider, transport=None, base_url=BASE_URL, timeout=10,
                 max_pages=MAX_PAGES):
        self._token = token_provider if callable(token_provider) else lambda: token_provider
        self._transport = transport or urllib_transport
        self._base_url = base_url.rstrip('/')
        self._timeout = timeout
        self._max_pages = max_pages

    def _send(self, method, url, payload):
        headers = {
            'Accept': 'application/vnd.github+json',
            'Authorization': f'Bearer {self._token()}',
            'User-Agent': 'forge-import-webhook',
            'X-GitHub-Api-Version': '2022-11-28',
        }
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(',', ':')).encode()
            headers['Content-Type'] = 'application/json'
        status, response_headers, response_body = self._transport(
            method, url, headers, body, self._timeout)
        if re.fullmatch(r'/repos/[^/]+/[^/]+/check-runs(?:/\d+)?', url[len(self._base_url):]):
            request_id = next((value for name, value in response_headers.items()
                               if name.lower() == 'x-github-request-id'), None)
            logger.info('GitHub check request: method=%s url=%s status=%s request_id=%s',
                        method, url, status, request_id)
        if 200 <= status < 300:
            return status, response_headers, response_body
        error = _classify(status, response_headers)(f'GitHub API returned HTTP {status}')
        error.http_status = status
        raise error

    def request(self, method, endpoint, payload=None, paginate=False):
        url = f'{self._base_url}/{endpoint.lstrip("/")}'
        if not paginate:
            _, _, body = self._send(method, url, payload)
            return self._decode(body)
        pages, seen = [], 0
        workflow_runs = '/actions/workflows/' in endpoint and '/runs?' in endpoint
        while url and seen < self._max_pages:
            _, headers, body = self._send(method, url, payload if seen == 0 else None)
            page = self._decode(body)
            if workflow_runs and (not isinstance(page, dict)
                                  or not isinstance(page.get('workflow_runs'), list)
                                  or not isinstance(page.get('total_count'), int)):
                raise TransientError('GitHub returned an incomplete workflow run page')
            pages.append(page)
            url, seen = _next_link(headers), seen + 1
        if url:
            # Never return a truncated listing as if it were complete: the
            # worker would treat a missing comment as an absent selection.
            raise TransientError('GitHub API response is too large to page completely')
        items = []
        for page in pages:
            if isinstance(page, dict):
                items.extend(page.get('check_runs', []))
                items.extend(page.get('workflow_runs', []))
            elif isinstance(page, list):
                items.extend(page)
        if workflow_runs and (len(items) >= 1000
                              or any(page['total_count'] > len(items) for page in pages)):
            raise TransientError('GitHub returned a truncated workflow run listing')
        return items

    @staticmethod
    def _decode(body):
        if not body:
            return None
        try:
            return json.loads(body)
        except ValueError:
            raise TransientError('GitHub API returned an unreadable body') from None


def _expiry(value):
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return 0


class InstallationTokens:
    """Mint and cache a downscoped installation token for one repository."""

    def __init__(self, client_id, private_key, repository, installation_id=None,
                 transport=None, base_url=BASE_URL, clock=time.time, timeout=10,
                 credential_provider=None):
        self._client_id = client_id
        self._private_key = private_key
        self._repository = repository
        self._installation_id = installation_id
        self._transport = transport or urllib_transport
        self._base_url = base_url.rstrip('/')
        self._clock = clock
        self._timeout = timeout
        self._cached = None
        # Called whenever a fresh token must be minted, so a rotated App key is
        # read from Secrets Manager instead of being pinned in a warm container.
        self._credential_provider = credential_provider

    def _call(self, method, endpoint, payload, jwt):
        headers = {
            'Accept': 'application/vnd.github+json',
            'Authorization': f'Bearer {jwt}',
            'User-Agent': 'forge-import-webhook',
            'X-GitHub-Api-Version': '2022-11-28',
        }
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(',', ':')).encode()
            headers['Content-Type'] = 'application/json'
        status, response_headers, response_body = self._transport(
            method, f'{self._base_url}/{endpoint.lstrip("/")}', headers, body, self._timeout)
        if not 200 <= status < 300:
            raise _classify(status, response_headers)(f'GitHub App API returned HTTP {status}')
        return GitHubApi._decode(response_body)

    def _installation(self, jwt):
        if self._installation_id is None:
            value = self._call('GET', f'repos/{self._repository}/installation', None, jwt)
            installation_id = (value or {}).get('id')
            if not isinstance(installation_id, int) or installation_id < 1:
                raise PermanentError('the App is not installed on the repository')
            self._installation_id = installation_id
        return self._installation_id

    def token(self):
        now = self._clock()
        if self._cached and self._cached[1] - now > 300:
            return self._cached[0]
        client_id, private_key = self._client_id, self._private_key
        if self._credential_provider is not None:
            client_id, private_key = self._credential_provider()
        jwt = app_jwt(client_id, private_key, now)
        installation_id = self._installation(jwt)
        value = self._call('POST', f'app/installations/{installation_id}/access_tokens', {
            'repositories': [self._repository.split('/', 1)[1]],
            'permissions': INSTALLATION_PERMISSIONS,
        }, jwt)
        if not isinstance(value, dict):
            raise TransientError('GitHub returned an unreadable installation token response')
        token = value.get('token')
        if not isinstance(token, str) or not token:
            raise PermanentError('GitHub did not return an installation token')
        self._cached = (token, _expiry(value.get('expires_at')))
        return token


def private_key_from(secret):
    key = secret.get('private_key')
    if not isinstance(key, str) or 'PRIVATE KEY' not in key:
        raise PermanentError('the App credentials secret needs a private_key PEM')
    return key.replace('\\n', '\n').strip() + '\n'
