"""Environment-backed settings for the webhook receiver and import worker."""
import os
import re
from dataclasses import dataclass


REPOSITORY = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9_.-]*')
SLUG = re.compile(r'[a-z0-9][a-z0-9-]*')
CLIENT_ID = re.compile(r'[A-Za-z0-9._-]{8,64}')
WORKFLOW = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml')
BRANCH = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,200}')


def _text(name, pattern, default=None, maximum=2048):
    value = os.environ.get(name, default)
    if not isinstance(value, str) or not value or len(value) > maximum or (
            pattern is not None and not pattern.fullmatch(value)):
        raise ValueError(f'{name} is missing or invalid')
    return value


def _integer(name, default, minimum=1, maximum=1_000_000):
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f'{name} must be an integer') from None
    if not minimum <= value <= maximum:
        raise ValueError(f'{name} is out of range')
    return value


def _version():
    return _text('SERVICE_VERSION', re.compile(r'[A-Za-z0-9._-]{1,64}'), 'dev')


def _log_level():
    value = os.environ.get('LOG_LEVEL', 'INFO').upper()
    if value not in {'DEBUG', 'INFO', 'WARNING', 'ERROR'}:
        raise ValueError('LOG_LEVEL is invalid')
    return value


@dataclass(frozen=True)
class ReceiverSettings:
    repository: str
    webhook_secret_arn: str
    queue_url: str
    max_payload_bytes: int
    service_version: str
    log_level: str

    @classmethod
    def from_env(cls):
        queue_url = _text('QUEUE_URL', re.compile(r'https://[^\s]+'), maximum=512)
        return cls(
            repository=_text('GITHUB_REPOSITORY', REPOSITORY),
            webhook_secret_arn=_text('WEBHOOK_SECRET_ARN',
                                     re.compile(r'arn:aws[a-z-]*:secretsmanager:[^\s]+'), maximum=512),
            queue_url=queue_url,
            max_payload_bytes=_integer('MAX_PAYLOAD_BYTES', 200_000, maximum=262_144),
            service_version=_version(),
            log_level=_log_level(),
        )


@dataclass(frozen=True)
class WorkerSettings:
    repository: str
    app_slug: str
    app_client_id: str
    installation_id: int | None
    app_secret_arn: str
    dispatch_secret_arn: str
    queue_url: str
    table_name: str
    workflow_file: str
    dispatch_ref: str
    mlflow_tracking_uri: str
    mlflow_workspace: str
    max_payload_bytes: int
    max_dispatch_attempts: int
    reconcile_delay_seconds: int
    delivery_ttl_seconds: int
    service_version: str
    log_level: str
    action_enabled: bool = False

    @classmethod
    def from_env(cls):
        installation = os.environ.get('GITHUB_INSTALLATION_ID', '').strip()
        if installation and not installation.isdigit():
            raise ValueError('GITHUB_INSTALLATION_ID must be numeric')
        return cls(
            repository=_text('GITHUB_REPOSITORY', REPOSITORY),
            app_slug=_text('FORGE_INGEST_APP_SLUG', SLUG),
            app_client_id=_text('GITHUB_APP_CLIENT_ID', CLIENT_ID),
            installation_id=int(installation) if installation else None,
            app_secret_arn=_text('APP_CREDENTIALS_SECRET_ARN',
                                 re.compile(r'arn:aws[a-z-]*:secretsmanager:[^\s]+'), maximum=512),
            dispatch_secret_arn=_text('DISPATCH_SECRET_ARN',
                                      re.compile(r'arn:aws[a-z-]*:secretsmanager:[^\s]+'), maximum=512),
            queue_url=_text('QUEUE_URL', re.compile(r'https://[^\s]+'), maximum=512),
            table_name=_text('IDEMPOTENCY_TABLE', re.compile(r'[A-Za-z0-9_.-]{3,255}')),
            workflow_file=_text('IMPORT_WORKFLOW', WORKFLOW),
            dispatch_ref=_text('DISPATCH_REF', BRANCH, 'main'),
            mlflow_tracking_uri=_text('MLFLOW_TRACKING_URI', re.compile(r'https://[^\s]+')),
            mlflow_workspace=_text('MLFLOW_WORKSPACE', SLUG, 'forge-sandbox'),
            max_payload_bytes=_integer('MAX_PAYLOAD_BYTES', 200_000, maximum=262_144),
            max_dispatch_attempts=_integer('MAX_DISPATCH_ATTEMPTS', 3, maximum=5),
            reconcile_delay_seconds=_integer('RECONCILE_DELAY_SECONDS', 120, maximum=900),
            # The deployed delivery claim TTL is 30 days (2_592_000 seconds,
            # matching the stack template), which the shared 1_000_000 cap in
            # _integer would reject. Bound the claim TTL at 365 days instead.
            delivery_ttl_seconds=_integer('DELIVERY_TTL_SECONDS', 2_592_000,
                                          minimum=3600, maximum=31_536_000),
            service_version=_version(),
            log_level=_log_level(),
            action_enabled=os.environ.get('IMPORT_BUTTON_ENABLED') == 'true',
        )
