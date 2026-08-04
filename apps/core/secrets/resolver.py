"""Fail-closed SecretRef resolver with explicit scope and purpose checks."""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Final

from django.core.exceptions import ObjectDoesNotExist

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.core.models import (
    SecretProvider,
    SecretRef,
    SecretScope,
    SecretStatus,
)

from .base import (
    RedactedSecretValue,
    SecretProviderUnavailable,
    SecretProviderValueMissing,
    SecretValueProvider,
)
from .environment import EnvironmentSecretProvider
from .vault import UnavailableVaultProvider, VaultSecretProvider


class SecretResolutionErrorCode(str, Enum):
    REFERENCE_NOT_FOUND = 'secret_reference_not_found'
    REFERENCE_UNAVAILABLE = 'secret_reference_unavailable'
    SCOPE_MISMATCH = 'secret_scope_mismatch'
    PURPOSE_MISMATCH = 'secret_purpose_mismatch'
    REFERENCE_INACTIVE = 'secret_reference_inactive'
    PROVIDER_UNSUPPORTED = 'secret_provider_unsupported'
    PROVIDER_UNAVAILABLE = 'secret_provider_unavailable'
    VALUE_MISSING = 'secret_value_missing'
    PROVIDER_FAILED = 'secret_provider_failed'


_ERROR_MESSAGES: Final = {
    SecretResolutionErrorCode.REFERENCE_NOT_FOUND: 'Secret reference was not found.',
    SecretResolutionErrorCode.REFERENCE_UNAVAILABLE: 'Secret reference is unavailable.',
    SecretResolutionErrorCode.SCOPE_MISMATCH: 'Secret reference scope does not match.',
    SecretResolutionErrorCode.PURPOSE_MISMATCH: 'Secret reference purpose does not match.',
    SecretResolutionErrorCode.REFERENCE_INACTIVE: 'Secret reference is not active.',
    SecretResolutionErrorCode.PROVIDER_UNSUPPORTED: 'Secret provider is unsupported.',
    SecretResolutionErrorCode.PROVIDER_UNAVAILABLE: 'Secret provider is unavailable.',
    SecretResolutionErrorCode.VALUE_MISSING: 'Secret value is unavailable.',
    SecretResolutionErrorCode.PROVIDER_FAILED: 'Secret provider failed.',
}


class SecretResolutionError(RuntimeError):
    """Safe resolution failure carrying only a stable, non-secret code."""

    def __init__(self, code: SecretResolutionErrorCode):
        self.code = code
        super().__init__(_ERROR_MESSAGES[code])

    def __repr__(self) -> str:
        return f'<SecretResolutionError code={self.code.value}>'


class SecretResolver:
    """Load and resolve SecretRef values without retaining resolved data."""

    __slots__ = ('_environment_provider', '_vault_provider')

    def __init__(
        self,
        *,
        environment_provider: SecretValueProvider | None = None,
        vault_provider: VaultSecretProvider | None = None,
    ):
        self._environment_provider = (
            environment_provider
            if environment_provider is not None
            else EnvironmentSecretProvider()
        )
        self._vault_provider = (
            vault_provider if vault_provider is not None else UnavailableVaultProvider()
        )

    def resolve(
        self,
        secret_ref_uid: uuid.UUID | str,
        *,
        expected_project_uid: uuid.UUID | str | None,
        expected_purpose: str,
    ) -> RedactedSecretValue:
        """Resolve one reference after scope, purpose, status, and provider checks.

        ``expected_project_uid=None`` explicitly represents platform scope.
        Project-scoped callers must pass the authorized Project UUIDv7 rather
        than a client-provided integer ID.
        """

        reference, load_error = self._load_reference(secret_ref_uid)
        if load_error is not None:
            raise SecretResolutionError(load_error)
        if reference is None:
            raise SecretResolutionError(
                SecretResolutionErrorCode.REFERENCE_UNAVAILABLE
            )

        if not self._scope_matches(reference, expected_project_uid):
            raise SecretResolutionError(SecretResolutionErrorCode.SCOPE_MISMATCH)
        if reference.purpose != expected_purpose:
            raise SecretResolutionError(SecretResolutionErrorCode.PURPOSE_MISMATCH)
        if reference.status != SecretStatus.ACTIVE:
            raise SecretResolutionError(SecretResolutionErrorCode.REFERENCE_INACTIVE)

        provider = self._provider_for(reference.provider)
        if provider is None:
            raise SecretResolutionError(SecretResolutionErrorCode.PROVIDER_UNSUPPORTED)

        raw_value, provider_error = self._read_provider(
            provider,
            locator=reference.locator,
            version=reference.version,
        )
        if provider_error is not None:
            raise SecretResolutionError(provider_error)
        if raw_value is None:
            raise SecretResolutionError(SecretResolutionErrorCode.PROVIDER_FAILED)
        return RedactedSecretValue(raw_value)

    @staticmethod
    def _load_reference(
        secret_ref_uid: uuid.UUID | str,
    ) -> tuple[SecretRef | None, SecretResolutionErrorCode | None]:
        try:
            canonical_uid = parse_uuid7(secret_ref_uid)
        except (TypeError, UUID7ValidationError):
            return None, SecretResolutionErrorCode.REFERENCE_NOT_FOUND

        try:
            reference = SecretRef.objects.select_related('project').get(uid=canonical_uid)
        except SecretRef.DoesNotExist:
            return None, SecretResolutionErrorCode.REFERENCE_NOT_FOUND
        except Exception:
            return None, SecretResolutionErrorCode.REFERENCE_UNAVAILABLE
        return reference, None

    @staticmethod
    def _scope_matches(
        reference: SecretRef,
        expected_project_uid: uuid.UUID | str | None,
    ) -> bool:
        if expected_project_uid is None:
            return reference.scope == SecretScope.PLATFORM and reference.project_id is None

        try:
            canonical_project_uid = parse_uuid7(expected_project_uid)
        except (TypeError, UUID7ValidationError):
            return False
        if reference.scope != SecretScope.PROJECT or reference.project_id is None:
            return False
        try:
            return reference.project.uid == canonical_project_uid
        except ObjectDoesNotExist:
            return False

    def _provider_for(self, provider_name: str) -> SecretValueProvider | None:
        if provider_name == SecretProvider.ENVIRONMENT:
            return self._environment_provider
        if provider_name == SecretProvider.VAULT:
            return self._vault_provider
        return None

    @staticmethod
    def _read_provider(
        provider: SecretValueProvider,
        *,
        locator: str,
        version: str,
    ) -> tuple[str | None, SecretResolutionErrorCode | None]:
        try:
            value = provider.get_secret(locator=locator, version=version)
        except SecretProviderValueMissing:
            return None, SecretResolutionErrorCode.VALUE_MISSING
        except SecretProviderUnavailable:
            return None, SecretResolutionErrorCode.PROVIDER_UNAVAILABLE
        except Exception:
            return None, SecretResolutionErrorCode.PROVIDER_FAILED
        if not isinstance(value, str):
            return None, SecretResolutionErrorCode.PROVIDER_FAILED
        return value, None


def resolve_secret(
    secret_ref_uid: uuid.UUID | str,
    *,
    expected_project_uid: uuid.UUID | str | None,
    expected_purpose: str,
) -> RedactedSecretValue:
    """Resolve through the inert default providers without cross-call caching."""

    return SecretResolver().resolve(
        secret_ref_uid,
        expected_project_uid=expected_project_uid,
        expected_purpose=expected_purpose,
    )


__all__ = [
    'SecretResolutionError',
    'SecretResolutionErrorCode',
    'SecretResolver',
    'resolve_secret',
]
