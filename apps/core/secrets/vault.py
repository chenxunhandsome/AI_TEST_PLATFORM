"""Vault provider protocol and the intentionally inert WP-102 default."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .base import SecretProviderUnavailable


@runtime_checkable
class VaultSecretProvider(Protocol):
    """Interface for a future, separately approved Vault implementation."""

    def get_secret(self, *, locator: str, version: str) -> str:
        """Resolve a Vault field using reference metadata only."""


class UnavailableVaultProvider:
    """Fail closed without importing a Vault client or making network calls."""

    def get_secret(self, *, locator: str, version: str) -> str:
        del locator, version
        raise SecretProviderUnavailable()


__all__ = ['UnavailableVaultProvider', 'VaultSecretProvider']
