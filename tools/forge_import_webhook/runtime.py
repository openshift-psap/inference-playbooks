"""Compose receiver and worker dependencies, cached per Lambda container."""
import logging
import os
import time

from .github_app import GitHubApi, InstallationTokens, private_key_from
from .queue import ImportQueue, Metrics
from .secrets import Secrets
from .settings import ReceiverSettings, WorkerSettings
from .store import DurableStore


class ReceiverRuntime:
    def __init__(self, settings, secrets=None, queue=None, metrics=None, clock=time.time):
        self.settings = settings
        self.secrets = secrets or Secrets(clock=clock)
        self.queue = queue or ImportQueue(settings.queue_url)
        self.metrics = metrics or Metrics(service_version=settings.service_version, clock=clock)
        self.clock = clock

    def webhook_secret(self):
        return self.secrets.value(self.settings.webhook_secret_arn)


class WorkerRuntime:
    def __init__(self, settings, secrets=None, store=None, queue=None, api=None,
                 metrics=None, clock=time.time):
        self.settings = settings
        logging.getLogger(__package__).setLevel(settings.log_level)
        self.secrets = secrets or Secrets(clock=clock)
        self.store = store or DurableStore(table_name=settings.table_name,
                                           ttl_seconds=settings.delivery_ttl_seconds, clock=clock)
        self.queue = queue or ImportQueue(settings.queue_url)
        self._api = api
        self.metrics = metrics or Metrics(service_version=settings.service_version, clock=clock)
        self.clock = clock
        self._check = None

    @property
    def api(self):
        if self._api is None:
            credentials = self.secrets.json(self.settings.app_secret_arn)
            tokens = InstallationTokens(
                client_id=(credentials.get('client_id') or self.settings.app_client_id),
                private_key=private_key_from(credentials),
                repository=self.settings.repository,
                installation_id=self.settings.installation_id,
                clock=self.clock,
                credential_provider=self._app_credentials,
            )
            self._api = GitHubApi(tokens.token)
        return self._api

    def _app_credentials(self):
        """Read the current App credentials when a replacement token is minted.

        The secrets cache TTL bounds how long a rotated key can be reused; a warm
        container no longer pins the first key for its whole lifetime.
        """
        credentials = self.secrets.json(self.settings.app_secret_arn)
        return (credentials.get('client_id') or self.settings.app_client_id,
                private_key_from(credentials))

    def dispatch_secret(self):
        return self.secrets.value(self.settings.dispatch_secret_arn)

    def check_module(self):
        """Import the trusted checker and bind it to this runtime's API client."""
        if self._check is None:
            import forge_import_check
            os.environ['FORGE_INGEST_APP_SLUG'] = self.settings.app_slug
            os.environ['MLFLOW_TRACKING_URI'] = self.settings.mlflow_tracking_uri
            os.environ['MLFLOW_WORKSPACE'] = self.settings.mlflow_workspace
            forge_import_check.IMPORT_WORKFLOW = self.settings.workflow_file
            forge_import_check.DISPATCH_REF = self.settings.dispatch_ref
            forge_import_check.github = self.api.request
            self._check = forge_import_check
        return self._check


_cache = {}


def _cached(key, factory):
    if key not in _cache:
        _cache[key] = factory()
    return _cache[key]


def get_receiver_runtime():
    return _cached('receiver', lambda: ReceiverRuntime(ReceiverSettings.from_env()))


def get_worker_runtime():
    return _cached('worker', lambda: WorkerRuntime(WorkerSettings.from_env()))


def reset_runtime():
    _cache.clear()
