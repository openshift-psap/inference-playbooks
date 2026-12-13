"""Typed failures used to classify retries without leaking payload details."""


class PermanentError(Exception):
    """The request cannot succeed until an operator changes configuration or state."""


class TransientError(Exception):
    """A bounded retry may succeed: timeout, throttling, 5xx, or an ambiguous write."""


class Rejected(Exception):
    """A webhook request is not acceptable; carries the HTTP status to return."""

    def __init__(self, status, reason, headers=None):
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.headers = headers or {}
