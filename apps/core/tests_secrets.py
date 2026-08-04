from __future__ import annotations

import json
import logging
import os
import pickle
import traceback
import uuid
from unittest.mock import patch

from django.test import TestCase

from apps.core.identifiers import generate_uuid7
from apps.core.models import (
    SecretProvider,
    SecretPurpose,
    SecretRef,
    SecretScope,
    SecretStatus,
)
from apps.core.secrets import (
    REDACTED_SECRET_DISPLAY,
    EnvironmentSecretProvider,
    RedactedSecretValue,
    SecretResolutionError,
    SecretResolutionErrorCode,
    SecretResolver,
    SecretValueProvider,
    UnavailableVaultProvider,
    VaultSecretProvider,
    resolve_secret,
)
from apps.core.serializers import UnifiedNotificationConfigSerializer
from apps.core.urls import router
from apps.projects.models import Project
from apps.users.models import User


class _FakeVaultProvider:
    def __init__(self, payload: str):
        self.payload = payload
        self.calls = []

    def get_secret(self, *, locator: str, version: str) -> str:
        self.calls.append((locator, version))
        return self.payload


class _FailingVaultProvider:
    def get_secret(self, *, locator: str, version: str) -> str:
        del locator, version
        raise RuntimeError('provider-' + 'internal-' + 'diagnostic')


class SecretResolverTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='wp102-resolver-owner')
        cls.project = Project.objects.create(name='WP-102 Resolver Project', owner=cls.owner)
        cls.other_project = Project.objects.create(
            name='WP-102 Resolver Other Project',
            owner=cls.owner,
        )

    def setUp(self):
        self._locator_sequence = 0

    def create_reference(self, **overrides) -> SecretRef:
        self._locator_sequence += 1
        values = {
            'scope': SecretScope.PROJECT,
            'project': self.project,
            'name': 'WP-102 resolver reference',
            'purpose': SecretPurpose.LLM,
            'provider': SecretProvider.ENVIRONMENT,
            'locator': f'TESTHUB_WP102_RESOLVER_{self._locator_sequence}',
            'version': '',
            'status': SecretStatus.ACTIVE,
        }
        values.update(overrides)
        return SecretRef.objects.create(**values)

    def assert_resolution_code(self, code, callback):
        with self.assertRaises(SecretResolutionError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_environment_resolution_is_explicit_redacted_and_not_cached(self):
        reference = self.create_reference()
        first_payload = 'wp102-' + 'first-provider-output'
        second_payload = 'wp102-' + 'second-provider-output'
        resolver = SecretResolver()

        with patch.dict(os.environ, {reference.locator: first_payload}, clear=False):
            first = resolver.resolve(
                reference.uid,
                expected_project_uid=self.project.uid,
                expected_purpose=SecretPurpose.LLM,
            )
            os.environ[reference.locator] = second_payload
            second = resolver.resolve(
                reference.uid,
                expected_project_uid=self.project.uid,
                expected_purpose=SecretPurpose.LLM,
            )

        self.assertIsInstance(first, RedactedSecretValue)
        self.assertIsNot(first, second)
        self.assertEqual(first.consume(), first_payload)
        self.assertEqual(second.consume(), second_payload)
        self.assertEqual(str(first), REDACTED_SECRET_DISPLAY)
        self.assertEqual(repr(first), REDACTED_SECRET_DISPLAY)

    def test_platform_scope_resolves_only_with_explicit_platform_context(self):
        reference = self.create_reference(
            scope=SecretScope.PLATFORM,
            project=None,
            locator='TESTHUB_WP102_PLATFORM_RESOLVER',
        )
        payload = 'wp102-' + 'platform-provider-output'

        with patch.dict(os.environ, {reference.locator: payload}, clear=False):
            resolved = resolve_secret(
                reference.uid,
                expected_project_uid=None,
                expected_purpose=SecretPurpose.LLM,
            )
            self.assertEqual(resolved.consume(), payload)
            self.assert_resolution_code(
                SecretResolutionErrorCode.SCOPE_MISMATCH,
                lambda: resolve_secret(
                    reference.uid,
                    expected_project_uid=self.project.uid,
                    expected_purpose=SecretPurpose.LLM,
                ),
            )

    def test_missing_environment_value_fails_without_echoing_locator(self):
        reference = self.create_reference(locator='TESTHUB_WP102_MISSING_RESOLVER')

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(reference.locator, None)
            error = self.assert_resolution_code(
                SecretResolutionErrorCode.VALUE_MISSING,
                lambda: resolve_secret(
                    reference.uid,
                    expected_project_uid=self.project.uid,
                    expected_purpose=SecretPurpose.LLM,
                ),
            )

        self.assertNotIn(reference.locator, str(error))
        self.assertNotIn(reference.locator, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_missing_or_noncanonical_reference_uses_safe_not_found_error(self):
        for reference_uid in (generate_uuid7(), str(uuid.uuid4()), 'not-a-reference'):
            with self.subTest(reference_type=type(reference_uid).__name__):
                error = self.assert_resolution_code(
                    SecretResolutionErrorCode.REFERENCE_NOT_FOUND,
                    lambda: resolve_secret(
                        reference_uid,
                        expected_project_uid=self.project.uid,
                        expected_purpose=SecretPurpose.LLM,
                    ),
                )
                self.assertNotIn(str(reference_uid), str(error))
                self.assertNotIn(str(reference_uid), repr(error))

    def test_project_scope_rejects_cross_project_and_platform_access(self):
        reference = self.create_reference()

        for expected_project_uid in (self.other_project.uid, None, self.project.pk):
            with self.subTest(expected_scope=type(expected_project_uid).__name__):
                self.assert_resolution_code(
                    SecretResolutionErrorCode.SCOPE_MISMATCH,
                    lambda: resolve_secret(
                        reference.uid,
                        expected_project_uid=expected_project_uid,
                        expected_purpose=SecretPurpose.LLM,
                    ),
                )

    def test_validation_order_is_scope_then_purpose_then_status_then_provider(self):
        reference = self.create_reference(
            purpose=SecretPurpose.SOURCE,
            provider=SecretProvider.VAULT,
            locator='testhub/resolver#value',
            status=SecretStatus.REVOKED,
        )
        resolver = SecretResolver()

        cases = (
            (
                self.other_project.uid,
                SecretPurpose.OTHER,
                SecretResolutionErrorCode.SCOPE_MISMATCH,
            ),
            (
                self.project.uid,
                SecretPurpose.OTHER,
                SecretResolutionErrorCode.PURPOSE_MISMATCH,
            ),
            (
                self.project.uid,
                SecretPurpose.SOURCE,
                SecretResolutionErrorCode.REFERENCE_INACTIVE,
            ),
        )
        for project_uid, purpose, expected_code in cases:
            with self.subTest(expected_code=expected_code.value):
                self.assert_resolution_code(
                    expected_code,
                    lambda: resolver.resolve(
                        reference.uid,
                        expected_project_uid=project_uid,
                        expected_purpose=purpose,
                    ),
                )

    def test_default_vault_provider_is_unavailable_without_network_access(self):
        reference = self.create_reference(
            purpose=SecretPurpose.SOURCE,
            provider=SecretProvider.VAULT,
            locator='testhub/resolver#value',
            version='2',
        )

        with (
            patch('socket.getaddrinfo') as getaddrinfo,
            patch('socket.create_connection') as create_connection,
        ):
            self.assert_resolution_code(
                SecretResolutionErrorCode.PROVIDER_UNAVAILABLE,
                lambda: resolve_secret(
                    reference.uid,
                    expected_project_uid=self.project.uid,
                    expected_purpose=SecretPurpose.SOURCE,
                ),
            )

        getaddrinfo.assert_not_called()
        create_connection.assert_not_called()

    def test_vault_protocol_accepts_an_injected_deterministic_fake(self):
        reference = self.create_reference(
            provider=SecretProvider.VAULT,
            locator='testhub/resolver#value',
            version='3',
        )
        payload = 'wp102-' + 'fake-vault-output'
        provider = _FakeVaultProvider(payload)
        resolver = SecretResolver(vault_provider=provider)

        resolved = resolver.resolve(
            reference.uid,
            expected_project_uid=self.project.uid,
            expected_purpose=SecretPurpose.LLM,
        )

        self.assertEqual(resolved.consume(), payload)
        self.assertEqual(provider.calls, [(reference.locator, reference.version)])
        self.assertIsInstance(provider, VaultSecretProvider)

    def test_unexpected_provider_failure_is_sanitized_and_not_logged(self):
        reference = self.create_reference(
            provider=SecretProvider.VAULT,
            locator='testhub/resolver#value',
        )
        resolver = SecretResolver(vault_provider=_FailingVaultProvider())
        marker = 'provider-' + 'internal-' + 'diagnostic'

        with patch.object(logging.Logger, '_log') as log_call:
            error = self.assert_resolution_code(
                SecretResolutionErrorCode.PROVIDER_FAILED,
                lambda: resolver.resolve(
                    reference.uid,
                    expected_project_uid=self.project.uid,
                    expected_purpose=SecretPurpose.LLM,
                ),
            )

        rendered = ''.join(traceback.format_exception(error))
        self.assertNotIn(marker, str(error))
        self.assertNotIn(marker, repr(error))
        self.assertNotIn(marker, rendered)
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        log_call.assert_not_called()

    def test_redacted_value_cannot_be_implicitly_or_json_serialized(self):
        payload = 'wp102-' + 'redacted-provider-output'
        wrapped = RedactedSecretValue(payload)
        record = logging.LogRecord(
            name='wp102.secret.redaction',
            level=logging.INFO,
            pathname=__file__,
            lineno=0,
            msg='resolved=%s',
            args=(wrapped,),
            exc_info=None,
        )

        self.assertEqual(str(wrapped), REDACTED_SECRET_DISPLAY)
        self.assertEqual(repr(wrapped), REDACTED_SECRET_DISPLAY)
        self.assertEqual(f'{wrapped}', REDACTED_SECRET_DISPLAY)
        self.assertNotIn(payload, record.getMessage())
        self.assertFalse(hasattr(wrapped, '__dict__'))
        self.assertFalse(hasattr(wrapped, 'value'))

        with self.assertRaises(TypeError) as json_error:
            json.dumps({'resolved': wrapped})
        with self.assertRaises(TypeError) as pickle_error:
            pickle.dumps(wrapped)
        self.assertNotIn(payload, str(json_error.exception))
        self.assertNotIn(payload, str(pickle_error.exception))

    def test_provider_protocols_are_structural_and_inert_by_default(self):
        self.assertIsInstance(EnvironmentSecretProvider(), SecretValueProvider)
        self.assertIsInstance(UnavailableVaultProvider(), SecretValueProvider)
        self.assertIsInstance(UnavailableVaultProvider(), VaultSecretProvider)

    def test_core_router_and_serializer_do_not_expose_secretref_crud(self):
        registered_models = {
            viewset.queryset.model
            for _prefix, viewset, _basename in router.registry
            if getattr(viewset, 'queryset', None) is not None
        }

        self.assertNotIn(SecretRef, registered_models)
        self.assertIsNot(UnifiedNotificationConfigSerializer.Meta.model, SecretRef)
        self.assertFalse(any('secret' in prefix.lower() for prefix, *_rest in router.registry))
