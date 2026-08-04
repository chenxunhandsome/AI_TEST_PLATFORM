"""Provider-neutral secret resolution primitives.

This module deliberately contains no persistence, logging, or network access.
Resolved values remain ordinary process memory only and must be consumed
explicitly by the immediate caller.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


REDACTED_SECRET_DISPLAY = '[REDACTED]'


class SecretProviderError(RuntimeError):
    """Base class for safe provider failures with input-free messages."""


class SecretProviderValueMissing(SecretProviderError):
    """Raised when the configured provider has no value for a reference."""

    def __init__(self):
        super().__init__('The referenced secret value is unavailable.')


class SecretProviderUnavailable(SecretProviderError):
    """Raised when a provider cannot service a resolution request."""

    def __init__(self):
        super().__init__('The secret provider is unavailable.')


@runtime_checkable
class SecretValueProvider(Protocol):
    """Minimal provider interface used by the resolver."""

    def get_secret(self, *, locator: str, version: str) -> str:
        """Read one value without caching, persistence, or logging."""


class RedactedSecretValue:
    """In-memory value whose implicit representations are always redacted.

    The wrapper intentionally is not a ``str`` subclass, has no public value
    attribute, and rejects pickle-style serialization. JSON encoders therefore
    fail instead of silently persisting either the raw value or a misleading
    masked substitute.
    """

    __slots__ = ('__value',)

    def __init__(self, value: str):
        if not isinstance(value, str):
            raise TypeError('Resolved secret values must be strings.')
        self.__value = value

    def consume(self) -> str:
        """Return the raw value for immediate use in the current call stack."""

        return self.__value

    def __str__(self) -> str:
        return REDACTED_SECRET_DISPLAY

    def __repr__(self) -> str:
        return REDACTED_SECRET_DISPLAY

    def __format__(self, format_spec: str) -> str:
        return format(REDACTED_SECRET_DISPLAY, format_spec)

    def __reduce__(self):
        raise TypeError('Redacted secret values cannot be serialized.')

    def __reduce_ex__(self, protocol):
        del protocol
        raise TypeError('Redacted secret values cannot be serialized.')


__all__ = [
    'REDACTED_SECRET_DISPLAY',
    'RedactedSecretValue',
    'SecretProviderError',
    'SecretProviderUnavailable',
    'SecretProviderValueMissing',
    'SecretValueProvider',
]
