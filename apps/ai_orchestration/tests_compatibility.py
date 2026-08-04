"""WP-103 action 8 compatibility migration, binding, and latch tests."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, connection, transaction
from django.db.migrations import AddConstraint, AddField, AddIndex
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.ai_orchestration.compatibility import (
    BindingReadinessCode,
    GATEWAY_ROLE_BY_CONFIG,
    LegacyBindingError,
    bind_dify_config,
    bind_gateway_config,
    build_route_credential_source,
    dify_binding_readiness,
    gateway_binding_readiness,
)
from apps.ai_orchestration.contracts import (
    ConfigurationScope,
    DataClassification,
    LLMRole,
    LegacyCallerID,
    ModelRouteStatus,
    ProviderName,
)
from apps.ai_orchestration.llm_models import LLMModelRoute
from apps.api_testing.models import AIServiceConfig
from apps.assistant.models import DifyConfig
from apps.core.models import (
    SecretProvider,
    SecretPurpose,
    SecretRef,
    SecretScope,
    SecretStatus,
)
from apps.core.secrets import RedactedSecretValue
from apps.projects.models import Project
from apps.requirement_analysis.models import AIModelConfig
from apps.users.models import User
from backend.feature_flags import (
    LEGACY_CALLER_NAMES,
    ai_workflow_v2_enabled_for,
    load_ai_workflow_callers,
    load_ai_workflow_v2,
    parse_ai_workflow_callers,
    validate_ai_workflow_v2_configuration,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode('utf-8')).hexdigest()


class AIWorkflowV2LatchTests(SimpleTestCase):
    def test_secondary_defaults_off_and_invalid_value_is_discarded(self):
        self.assertIs(load_ai_workflow_v2(lambda name: None), False)
        marker = load_ai_workflow_v2(lambda name: 'opaque-invalid-marker')
        self.assertEqual(marker.setting_name, 'TESTHUB_AI_WORKFLOW_V2_ENABLED')
        self.assertNotIn('opaque-invalid-marker', repr(marker))

    def test_caller_parser_accepts_closed_set_and_empty_allowlist(self):
        self.assertEqual(parse_ai_workflow_callers(None), frozenset())
        self.assertEqual(parse_ai_workflow_callers('  '), frozenset())
        for caller in LegacyCallerID:
            with self.subTest(caller=caller.value):
                self.assertEqual(parse_ai_workflow_callers(caller.value), {caller.value})
        self.assertEqual(LEGACY_CALLER_NAMES, {caller.value for caller in LegacyCallerID})

    def test_caller_parser_rejects_empty_duplicate_unknown_and_non_string(self):
        invalid_values = (
            'requirement_generation,',
            ',requirement_generation',
            'requirement_generation,,api_naming',
            'api_naming,api_naming',
            'unknown_caller',
            ['api_naming'],
        )
        for value in invalid_values:
            with self.subTest(kind=type(value).__name__):
                with self.assertRaises(ImproperlyConfigured) as raised:
                    parse_ai_workflow_callers(value)
                self.assertNotIn(str(value), str(raised.exception))

    def test_loader_discards_invalid_caller_input(self):
        marker = load_ai_workflow_callers(lambda name: 'opaque-unknown-marker')
        self.assertEqual(marker.setting_name, 'TESTHUB_AI_WORKFLOW_V2_CALLERS')
        self.assertNotIn('opaque-unknown-marker', repr(marker))

    def test_dual_latch_combinations_use_stable_error_codes(self):
        cases = (
            (False, False, frozenset(), []),
            (True, False, frozenset(), []),
            (True, True, frozenset(), []),
            (False, True, frozenset(), ['ai_platform.E006']),
            (True, False, {'api_naming'}, ['ai_platform.E007']),
            (True, 'true', frozenset(), ['ai_platform.E005']),
            (True, True, {'unknown'}, ['ai_platform.E007']),
        )
        for root, secondary, callers, expected in cases:
            with self.subTest(root=root, secondary=secondary, callers=callers):
                errors = validate_ai_workflow_v2_configuration(
                    root_flags={'ai_orchestration': root},
                    secondary=secondary,
                    callers=callers,
                )
                self.assertEqual([error_id for error_id, _ in errors], expected)

    def test_runtime_gate_requires_root_secondary_and_caller(self):
        enabled = SimpleNamespace(
            AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset({'api_naming'}),
        )
        self.assertTrue(ai_workflow_v2_enabled_for('api_naming', enabled))
        self.assertFalse(ai_workflow_v2_enabled_for('api_description', enabled))
        with self.assertRaises(KeyError):
            ai_workflow_v2_enabled_for('unknown', enabled)

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': False},
        AI_WORKFLOW_V2=True,
        AI_WORKFLOW_V2_CALLERS=frozenset(),
    )
    def test_registered_check_reports_secondary_without_root(self):
        from backend.feature_flags import check_ai_platform_feature_flags

        errors = check_ai_platform_feature_flags(None)
        self.assertEqual([error.id for error in errors], ['ai_platform.E006'])


class CompatibilityMigrationSourceTests(SimpleTestCase):
    MIGRATIONS = (
        'apps.requirement_analysis.migrations.0003_ai_gateway_compat',
        'apps.api_testing.migrations.0003_ai_gateway_compat',
        'apps.assistant.migrations.0003_dify_secret_ref_compat',
    )

    def test_migrations_are_schema_only_with_exact_operation_families(self):
        expected_operation_types = (
            (AddField, AddField, AddField, AddIndex, AddConstraint),
            (AddField, AddField, AddField, AddIndex, AddConstraint),
            (AddField, AddField, AddIndex, AddConstraint),
        )
        forbidden = (
            'RunPython',
            'RunSQL',
            "name='api_key'",
            "name='base_url'",
            "name='model_name'",
            'os.environ',
            'os.getenv',
            'dotenv',
            'socket',
            'requests',
            'httpx',
            'print(',
        )
        for module_name, expected_types in zip(self.MIGRATIONS, expected_operation_types):
            module = import_module(module_name)
            source = Path(module.__file__).read_text(encoding='utf-8')
            with self.subTest(module=module_name):
                self.assertEqual(
                    tuple(type(operation) for operation in module.Migration.operations),
                    expected_types,
                )
                for fragment in forbidden:
                    self.assertNotIn(fragment, source)

    def test_dependencies_and_ui_migration_boundary_are_exact(self):
        requirement = import_module(self.MIGRATIONS[0]).Migration
        api_testing = import_module(self.MIGRATIONS[1]).Migration
        assistant = import_module(self.MIGRATIONS[2]).Migration
        self.assertEqual(
            requirement.dependencies,
            [('ai_orchestration', '0001_initial'), ('requirement_analysis', '0002_initial')],
        )
        self.assertEqual(
            api_testing.dependencies,
            [('ai_orchestration', '0001_initial'), ('api_testing', '0002_initial')],
        )
        self.assertEqual(
            assistant.dependencies,
            [
                ('assistant', '0002_initial'),
                ('core', '0004_secret_ref'),
                ('projects', '0005_project_uid_constraints'),
            ],
        )
        self.assertFalse(Path('apps/ui_automation/migrations/0027_ai_gateway_compat.py').exists())


class LegacyBindingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='wp103-action8-owner')
        cls.project = Project.objects.create(name='WP-103 Action 8', owner=cls.owner)
        cls.other_project = Project.objects.create(name='WP-103 Other', owner=cls.owner)

    def setUp(self):
        self.sequence = 0

    def next_label(self, prefix: str) -> str:
        self.sequence += 1
        return f'{prefix}_{self.sequence}'

    def create_secret(self, *, purpose=SecretPurpose.LLM, project=None):
        project = project or self.project
        return SecretRef.objects.create(
            scope=SecretScope.PROJECT,
            project=project,
            name='Compatibility reference',
            purpose=purpose,
            provider=SecretProvider.ENVIRONMENT,
            locator=self.next_label('TESTHUB_WP103_COMPAT').upper(),
            version='',
            status=SecretStatus.ACTIVE,
            created_by=self.owner,
        )

    def create_route(self, *, role, secret_ref=None, project=None, status=None):
        project = project or self.project
        secret_ref = secret_ref or self.create_secret(project=project)
        return LLMModelRoute.objects.create(
            scope=ConfigurationScope.PROJECT.value,
            project=project,
            role=role,
            name=self.next_label('compat_route'),
            semantic_version='1.0.0',
            provider=ProviderName.INTERNAL_GPT.value,
            endpoint_alias='internal_gpt',
            model_id='governed-model',
            secret_ref=secret_ref,
            supports_structured_output=True,
            supports_tools=False,
            supports_vision=False,
            supports_provider_idempotency=True,
            supports_result_lookup=False,
            max_context_tokens=32768,
            max_output_tokens=4096,
            default_temperature=Decimal('0.2'),
            default_top_p=Decimal('1'),
            max_data_classification=DataClassification.RESTRICTED.value,
            data_residency_policy='cn_internal',
            capability_version='capability/1.0',
            capability_hash=digest('compat-capability'),
            status=status or ModelRouteStatus.ACTIVE.value,
            activated_at=timezone.now(),
            created_by=self.owner,
        )

    def requirement_config(self):
        return AIModelConfig.objects.create(
            name='Compatibility writer',
            model_type='other',
            role='writer',
            api_key=None,
            base_url='https://legacy.invalid',
            model_name='legacy-model',
            created_by=self.owner,
        )

    def test_gateway_binding_uses_only_reference_uids_and_becomes_ready(self):
        config = self.requirement_config()
        self.assertEqual(
            gateway_binding_readiness(config).code,
            BindingReadinessCode.LEGACY_UNBOUND,
        )
        secret_ref = self.create_secret()
        route = self.create_route(role=LLMRole.TESTCASE_DESIGNER.value, secret_ref=secret_ref)

        bound = bind_gateway_config(
            config,
            project_uid=self.project.uid,
            secret_ref_uid=secret_ref.uid,
            model_route_uid=route.uid,
        )

        self.assertEqual(gateway_binding_readiness(bound).code, BindingReadinessCode.READY)
        self.assertEqual(bound.project_id, self.project.pk)
        self.assertEqual(bound.secret_ref_id, secret_ref.uid)
        self.assertEqual(bound.model_route_id, route.uid)

    def test_gateway_binding_rejects_role_project_and_partial_binding(self):
        config = self.requirement_config()
        secret_ref = self.create_secret()
        wrong_role = self.create_route(role=LLMRole.TESTCASE_REVIEWER.value, secret_ref=secret_ref)
        with self.assertRaises(LegacyBindingError) as raised:
            bind_gateway_config(
                config,
                project_uid=self.project.uid,
                secret_ref_uid=secret_ref.uid,
                model_route_uid=wrong_role.uid,
            )
        self.assertEqual(raised.exception.code, BindingReadinessCode.ROLE_MISMATCH)
        self.assertNotIn(str(secret_ref.uid), repr(raised.exception))

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AIModelConfig.objects.filter(pk=config.pk).update(project=self.project)

    def test_api_role_mapping_is_exact_and_dify_has_no_model_route(self):
        self.assertEqual(len(GATEWAY_ROLE_BY_CONFIG), 7)
        api_config = AIServiceConfig.objects.create(
            name='API naming compatibility',
            service_type='other',
            role='naming',
            api_key='',
            base_url='',
            model_name='',
            created_by=self.owner,
        )
        secret_ref = self.create_secret()
        route = self.create_route(role=LLMRole.API_NAMING.value, secret_ref=secret_ref)
        bound_api = bind_gateway_config(
            api_config,
            project_uid=self.project.uid,
            secret_ref_uid=secret_ref.uid,
            model_route_uid=route.uid,
        )
        self.assertTrue(gateway_binding_readiness(bound_api).ready)

        dify = DifyConfig.objects.create(api_url='https://dify.invalid', api_key='')
        dify_ref = self.create_secret(purpose=SecretPurpose.OTHER)
        bound_dify = bind_dify_config(
            dify,
            project_uid=self.project.uid,
            secret_ref_uid=dify_ref.uid,
        )
        self.assertTrue(dify_binding_readiness(bound_dify).ready)
        self.assertFalse(hasattr(DifyConfig, 'model_route'))

    def test_readiness_rejects_inactive_or_cross_project_reference(self):
        config = self.requirement_config()
        secret_ref = self.create_secret()
        candidate = self.create_route(
            role=LLMRole.TESTCASE_DESIGNER.value,
            secret_ref=secret_ref,
            status=ModelRouteStatus.CANDIDATE.value,
        )
        config.project = self.project
        config.secret_ref = secret_ref
        config.model_route = candidate
        self.assertEqual(
            gateway_binding_readiness(config).code,
            BindingReadinessCode.ROUTE_INACTIVE,
        )

        other_secret = self.create_secret(project=self.other_project)
        candidate.status = ModelRouteStatus.ACTIVE.value
        config.secret_ref = other_secret
        self.assertEqual(
            gateway_binding_readiness(config).code,
            BindingReadinessCode.SECRET_MISMATCH,
        )

    def test_route_credential_source_resolves_per_invocation_without_cache(self):
        secret_ref = self.create_secret()
        route = self.create_route(role=LLMRole.TESTCASE_DESIGNER.value, secret_ref=secret_ref)
        calls = []

        def resolver(reference_uid, *, expected_project_uid, expected_purpose):
            calls.append((reference_uid, expected_project_uid, expected_purpose))
            return RedactedSecretValue('opaque')

        source = build_route_credential_source(route, resolver=resolver)
        self.assertEqual(calls, [])
        self.assertEqual(str(source()), '[REDACTED]')
        self.assertEqual(str(source()), '[REDACTED]')
        self.assertEqual(
            calls,
            [
                (secret_ref.uid, self.project.uid, SecretPurpose.LLM),
                (secret_ref.uid, self.project.uid, SecretPurpose.LLM),
            ],
        )


class CompatibilityMigrationRoundTripTests(TransactionTestCase):
    reset_sequences = True

    @staticmethod
    def migrate(targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor = MigrationExecutor(connection)
        return executor.loader.project_state(targets).apps

    @staticmethod
    def columns(table_name: str) -> set[str]:
        with connection.cursor() as cursor:
            return {
                column.name
                for column in connection.introspection.get_table_description(cursor, table_name)
            }

    def test_three_nullable_migrations_forward_reverse_and_restore_leaf(self):
        executor = MigrationExecutor(connection)
        latest_targets = executor.loader.graph.leaf_nodes()
        previous_targets = [
            ('requirement_analysis', '0002_initial'),
            ('api_testing', '0002_initial'),
            ('assistant', '0002_initial'),
        ]
        expected = {
            'ai_model_config': {'project_id', 'secret_ref_id', 'model_route_id'},
            'api_ai_service_configs': {'project_id', 'secret_ref_id', 'model_route_id'},
            'dify_configs': {'project_id', 'secret_ref_id'},
        }

        try:
            self.migrate(previous_targets)
            for table, fields in expected.items():
                self.assertTrue(fields.isdisjoint(self.columns(table)))

            self.migrate(latest_targets)
            for table, fields in expected.items():
                self.assertTrue(fields.issubset(self.columns(table)))

            self.migrate(previous_targets)
            for table, fields in expected.items():
                self.assertTrue(fields.isdisjoint(self.columns(table)))
        finally:
            self.migrate(latest_targets)

        for table, fields in expected.items():
            self.assertTrue(fields.issubset(self.columns(table)))
