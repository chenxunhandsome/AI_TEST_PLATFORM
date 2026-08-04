"""Stable public entry points for reference-only secret resolution."""

from .base import (
    REDACTED_SECRET_DISPLAY,
    RedactedSecretValue,
    SecretProviderError,
    SecretProviderUnavailable,
    SecretProviderValueMissing,
    SecretValueProvider,
)
from .environment import EnvironmentSecretProvider
from .resolver import (
    SecretResolutionError,
    SecretResolutionErrorCode,
    SecretResolver,
    resolve_secret,
)
from .vault import UnavailableVaultProvider, VaultSecretProvider


__all__ = [
    'EnvironmentSecretProvider',
    'REDACTED_SECRET_DISPLAY',
    'RedactedSecretValue',
    'SecretProviderError',
    'SecretProviderUnavailable',
    'SecretProviderValueMissing',
    'SecretResolutionError',
    'SecretResolutionErrorCode',
    'SecretResolver',
    'SecretValueProvider',
    'UnavailableVaultProvider',
    'VaultSecretProvider',
    'resolve_secret',
]
