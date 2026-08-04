"""WP-103 action 4 static model and pure validation contracts."""

from __future__ import annotations

import uuid
from importlib import import_module

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import migrations, models
from django.test import SimpleTestCase

from apps.ai_orchestration import models as orchestration_models
from apps.ai_orchestration.contracts import canonical_json_bytes
from apps.ai_orchestration.model_support import (
    MAX_CHECKPOINT_BYTES,
    checkpoint_hash,
    validate_checkpoint,
    validate_semver,
    validate_truncation_report,
)
from apps.core.identifiers import generate_uuid7


DIGEST = 'ab' * 32
EXPECTED_MODEL_NAMES = {
    'AIRun',
    'AIRunStage',
    'AIRunTransition',
    'ContextBundle',
    'RetrievalTrace',
    'PromptVersion',
    'LLMModelRoute',
    'LLMInvocation',
}

EXPECTED_FIELDS = {
    'AIRun': {
        'uid', 'project', 'actor', 'run_type', 'objective', 'workflow_name',
        'workflow_version', 'workflow_hash', 'status', 'current_stage_key',
        'input_artifact', 'input_hash', 'idempotency_key',
        'client_idempotency_key_digest', 'parent_run',
        'version', 'next_transition_sequence', 'checkpoint_schema_version',
        'checkpoint', 'checkpoint_hash', 'pause_requested_at',
        'cancel_requested_at', 'heartbeat_at', 'last_error_code',
        'last_error_digest', 'last_error_retryable', 'requeue_count',
        'last_requeued_at', 'last_requeued_by', 'last_requeue_reason_code',
        'created_at', 'started_at', 'completed_at', 'updated_at',
    },
    'AIRunStage': {
        'uid', 'run', 'stage_key', 'ordinal', 'definition_hash', 'status',
        'input_hash', 'contract_hash', 'idempotency_key', 'version',
        'attempts', 'max_attempts', 'next_retry_at', 'lease_owner',
        'lease_token', 'lease_expires_at', 'heartbeat_at',
        'checkpoint_schema_version', 'checkpoint', 'checkpoint_hash',
        'output_schema_version', 'output_artifact', 'output_hash',
        'last_error_code', 'last_error_digest', 'last_error_retryable',
        'created_at', 'started_at', 'completed_at', 'updated_at',
    },
    'AIRunTransition': {
        'uid', 'run', 'sequence', 'target_kind', 'stage', 'from_status',
        'to_status', 'run_version_before', 'run_version_after',
        'stage_version_before', 'stage_version_after', 'reason_code',
        'checkpoint_hash', 'actor', 'created_at',
    },
    'RetrievalTrace': {
        'uid', 'run', 'stage', 'schema_version', 'query_artifact',
        'query_hash', 'filters_hash', 'trace_artifact', 'trace_hash',
        'candidate_count', 'selected_count', 'latency_ms', 'status',
        'degraded_reason_code', 'identity_hash', 'created_at',
    },
    'ContextBundle': {
        'uid', 'run', 'stage', 'retrieval_trace', 'schema_version',
        'bundle_type', 'objective_hash', 'snapshot_hash', 'content_artifact',
        'content_hash', 'token_count', 'truncation_report',
        'data_classification', 'dlp_policy_version', 'dlp_report_hash',
        'identity_hash', 'created_at',
    },
    'PromptVersion': {
        'uid', 'scope', 'project', 'role', 'name', 'semantic_version',
        'template_path', 'template_hash', 'output_schema_version',
        'output_schema_hash', 'tool_policy_version', 'tool_policy_hash',
        'identity_hash', 'status', 'active_slot', 'evaluation_artifact',
        'evaluation_hash', 'created_by', 'activated_by', 'created_at',
        'activated_at', 'retired_at',
    },
    'LLMModelRoute': {
        'uid', 'scope', 'project', 'role', 'name', 'semantic_version',
        'provider', 'endpoint_alias', 'model_id', 'secret_ref',
        'supports_structured_output', 'supports_tools', 'supports_vision',
        'supports_provider_idempotency', 'supports_result_lookup',
        'max_context_tokens', 'max_output_tokens', 'default_temperature',
        'default_top_p', 'max_data_classification', 'data_residency_policy',
        'connect_timeout_seconds', 'write_timeout_seconds',
        'read_timeout_seconds', 'pool_timeout_seconds',
        'input_price_microunits_per_million',
        'output_price_microunits_per_million',
        'cache_price_microunits_per_million',
        'reasoning_price_microunits_per_million', 'currency',
        'capability_version', 'capability_hash', 'fallback_route',
        'route_hash', 'identity_hash', 'status', 'active_slot', 'created_by',
        'activated_by', 'created_at', 'activated_at', 'retired_at',
    },
    'LLMInvocation': {
        'uid', 'run', 'stage', 'request_group_uid', 'invocation_kind',
        'attempt', 'repair_of', 'role', 'prompt_version', 'model_route',
        'context_bundle', 'idempotency_key', 'status', 'request_artifact',
        'request_hash', 'messages_hash', 'output_schema_version',
        'output_schema_hash', 'tool_policy_version', 'tool_policy_hash',
        'parameter_hash', 'response_artifact', 'response_hash',
        'parsed_output_artifact', 'parsed_output_hash',
        'provider_request_id', 'provider_request_id_hash', 'finish_reason',
        'input_tokens', 'output_tokens', 'cache_tokens', 'reasoning_tokens',
        'total_tokens', 'usage_complete', 'cost_microunits', 'currency',
        'cost_complete', 'latency_ms', 'retry_after_ms',
        'dispatch_certainty', 'last_error_code', 'last_error_digest',
        'started_at', 'completed_at', 'created_at', 'updated_at',
    },
}

EXPECTED_FOREIGN_KEYS = {
    ('AIRun', 'project'): models.PROTECT,
    ('AIRun', 'actor'): models.SET_NULL,
    ('AIRun', 'parent_run'): models.PROTECT,
    ('AIRun', 'last_requeued_by'): models.SET_NULL,
    ('AIRunStage', 'run'): models.PROTECT,
    ('AIRunTransition', 'run'): models.PROTECT,
    ('AIRunTransition', 'stage'): models.PROTECT,
    ('AIRunTransition', 'actor'): models.SET_NULL,
    ('RetrievalTrace', 'run'): models.PROTECT,
    ('RetrievalTrace', 'stage'): models.PROTECT,
    ('ContextBundle', 'run'): models.PROTECT,
    ('ContextBundle', 'stage'): models.PROTECT,
    ('ContextBundle', 'retrieval_trace'): models.PROTECT,
    ('PromptVersion', 'project'): models.PROTECT,
    ('PromptVersion', 'created_by'): models.SET_NULL,
    ('PromptVersion', 'activated_by'): models.SET_NULL,
    ('LLMModelRoute', 'project'): models.PROTECT,
    ('LLMModelRoute', 'secret_ref'): models.PROTECT,
    ('LLMModelRoute', 'fallback_route'): models.PROTECT,
    ('LLMModelRoute', 'created_by'): models.SET_NULL,
    ('LLMModelRoute', 'activated_by'): models.SET_NULL,
    ('LLMInvocation', 'run'): models.PROTECT,
    ('LLMInvocation', 'stage'): models.PROTECT,
    ('LLMInvocation', 'repair_of'): models.PROTECT,
    ('LLMInvocation', 'prompt_version'): models.PROTECT,
    ('LLMInvocation', 'model_route'): models.PROTECT,
    ('LLMInvocation', 'context_bundle'): models.PROTECT,
}


class GovernanceModelSurfaceTests(SimpleTestCase):
    def test_all_eight_governance_models_are_exported(self):
        self.assertEqual(
            {
                name
                for name in EXPECTED_MODEL_NAMES
                if hasattr(orchestration_models, name)
            },
            EXPECTED_MODEL_NAMES,
        )

    def test_models_have_the_exact_governance_fields(self):
        for model_name, expected in EXPECTED_FIELDS.items():
            with self.subTest(model=model_name):
                model = getattr(orchestration_models, model_name)
                actual = {field.name for field in model._meta.local_fields}
                self.assertEqual(actual, expected)

    def test_foreign_keys_have_the_required_delete_semantics(self):
        for (model_name, field_name), expected_on_delete in EXPECTED_FOREIGN_KEYS.items():
            with self.subTest(model=model_name, field=field_name):
                model = getattr(orchestration_models, model_name)
                field = model._meta.get_field(field_name)
                self.assertIsInstance(field, models.ForeignKey)
                self.assertIs(field.remote_field.on_delete, expected_on_delete)

    def test_all_governance_primary_keys_are_uuidv7_factories(self):
        for model_name in EXPECTED_MODEL_NAMES:
            with self.subTest(model=model_name):
                model = getattr(orchestration_models, model_name)
                field = model._meta.pk
                self.assertIsInstance(field, models.UUIDField)
                self.assertIs(field.default, generate_uuid7)
                generated = field.default()
                self.assertIsInstance(generated, uuid.UUID)
                self.assertEqual(generated.version, 7)

    def test_identity_and_active_slot_uniqueness_are_declared(self):
        unique_fields = {
            ('AIRunStage', 'idempotency_key'),
            ('RetrievalTrace', 'identity_hash'),
            ('ContextBundle', 'identity_hash'),
            ('PromptVersion', 'identity_hash'),
            ('PromptVersion', 'active_slot'),
            ('LLMModelRoute', 'identity_hash'),
            ('LLMModelRoute', 'active_slot'),
            ('LLMInvocation', 'idempotency_key'),
        }
        for model_name, field_name in unique_fields:
            with self.subTest(model=model_name, field=field_name):
                model = getattr(orchestration_models, model_name)
                self.assertTrue(model._meta.get_field(field_name).unique)

        run_constraint_fields = {
            tuple(constraint.fields)
            for constraint in orchestration_models.AIRun._meta.constraints
            if isinstance(constraint, models.UniqueConstraint)
        }
        stage_constraint_fields = {
            tuple(constraint.fields)
            for constraint in orchestration_models.AIRunStage._meta.constraints
            if isinstance(constraint, models.UniqueConstraint)
        }
        invocation_constraint_fields = {
            tuple(constraint.fields)
            for constraint in orchestration_models.LLMInvocation._meta.constraints
            if isinstance(constraint, models.UniqueConstraint)
        }
        self.assertIn(('project', 'idempotency_key'), run_constraint_fields)
        self.assertIn(
            ('project', 'client_idempotency_key_digest'),
            run_constraint_fields,
        )
        self.assertEqual(stage_constraint_fields, {('run', 'stage_key'), ('run', 'ordinal')})
        self.assertIn(
            ('stage', 'request_group_uid', 'invocation_kind', 'attempt'),
            invocation_constraint_fields,
        )


class ModelSupportValidationTests(SimpleTestCase):
    def test_strict_semver_accepts_canonical_values_and_rejects_numeric_leading_zero(self):
        for value in ('0.0.0', '1.2.3', '1.2.3-alpha.1', '1.2.3+build.7'):
            with self.subTest(valid=value):
                self.assertEqual(validate_semver(value), value)
        for value in (
            '1.2', '01.2.3', '1.02.3', '1.2.03', '1.2.3-01',
            '1.2.3-alpha..1', '1.2.3+', 'v1.2.3', True,
        ):
            with self.subTest(invalid=value):
                with self.assertRaises(ValidationError):
                    validate_semver(value)

    def test_checkpoint_is_reference_only_and_hashes_canonical_bytes(self):
        run_uid = str(generate_uuid7())
        artifact_uid = str(generate_uuid7())
        checkpoint = {
            'run_uid': run_uid,
            'workflow_hash': DIGEST,
            'current_stage_key': 'generate',
            'completed_stage_keys': ['retrieve'],
            'stage_input_hashes': {'generate': DIGEST},
            'stage_output_refs': {
                'retrieve': {
                    'artifact_uid': artifact_uid,
                    'schema_version': 'report/1.0',
                    'sha256': DIGEST,
                },
            },
            'context_bundle_uids': [str(generate_uuid7())],
            'retrieval_trace_uids': [str(generate_uuid7())],
            'prompt_version_uids': [str(generate_uuid7())],
            'invocation_uids': [str(generate_uuid7())],
            'safe_decision_codes': ['context_ready'],
            'open_question_refs': [
                {'uid': str(generate_uuid7()), 'version': 'question/1.0', 'hash': DIGEST},
            ],
            'updated_at': '2026-07-21T02:30:00Z',
        }
        self.assertIs(validate_checkpoint(checkpoint), checkpoint)
        self.assertEqual(checkpoint_hash(checkpoint), checkpoint_hash(dict(reversed(checkpoint.items()))))

        invalid_checkpoints = [
            {'extra': 'value'},
            {'run_uid': str(uuid.uuid4())},
            {'workflow_hash': DIGEST.upper()},
            {'completed_stage_keys': ['not valid']},
            {'stage_input_hashes': {'stage': 'x' * 64}},
            {'open_question_refs': ['unbounded body text']},
            {'safe_decision_codes': ['raw'], 'raw': 'body'},
            {'stage_output_refs': {'stage': {'uid': run_uid, 'version': 'bad', 'hash': DIGEST}}},
            {'updated_at': '2026-07-21T10:30:00+08:00'},
        ]
        for value in invalid_checkpoints:
            with self.subTest(fields=tuple(value)):
                with self.assertRaises(ValidationError):
                    validate_checkpoint(value)

    def test_checkpoint_size_limit_includes_canonical_json_bytes(self):
        safe_code = 'a' * 64
        below_limit = {'safe_decision_codes': [safe_code] * 960}
        above_limit = {'safe_decision_codes': [safe_code] * 980}

        self.assertLessEqual(
            len(canonical_json_bytes(below_limit)),
            MAX_CHECKPOINT_BYTES,
        )
        self.assertIs(validate_checkpoint(below_limit), below_limit)
        with self.assertRaises(ValidationError):
            validate_checkpoint(above_limit)

    def test_truncation_report_has_exact_safe_shape(self):
        valid = {
            'schema_version': 'context-truncation/1.0',
            'omitted_refs': ['chunk:0190a11c'],
            'omitted_count': 1,
            'reason_codes': ['token_budget'],
            'budget': 2048,
        }
        self.assertIs(validate_truncation_report(valid), valid)
        for change in (
            {'extra': True},
            {'omitted_refs': ['omitted body with spaces']},
            {'omitted_count': 0},
            {'reason_codes': ['NotCanonical']},
            {'budget': True},
        ):
            candidate = {**valid, **change}
            with self.subTest(change=tuple(change)):
                with self.assertRaises(ValidationError):
                    validate_truncation_report(candidate)


class InitialMigrationDefinitionTests(SimpleTestCase):
    def test_initial_migration_is_schema_only_for_eight_models(self):
        module = import_module('apps.ai_orchestration.migrations.0001_initial')
        migration = module.Migration('0001_initial', 'ai_orchestration')
        create_models = {
            operation.name
            for operation in migration.operations
            if isinstance(operation, migrations.CreateModel)
        }

        self.assertTrue(migration.initial)
        self.assertEqual(create_models, EXPECTED_MODEL_NAMES)
        self.assertIn(('core', '0004_secret_ref'), migration.dependencies)
        self.assertIn(('projects', '0005_project_uid_constraints'), migration.dependencies)
        self.assertIn(migrations.swappable_dependency(settings.AUTH_USER_MODEL), migration.dependencies)
        self.assertTrue(
            all(
                isinstance(
                    operation,
                    (
                        migrations.CreateModel,
                        migrations.AddField,
                        migrations.AddIndex,
                        migrations.AddConstraint,
                    ),
                )
                for operation in migration.operations
            )
        )
        self.assertFalse(
            any(
                isinstance(operation, (migrations.RunPython, migrations.RunSQL))
                for operation in migration.operations
            )
        )
        added_fields = {
            (operation.model_name, operation.name)
            for operation in migration.operations
            if isinstance(operation, migrations.AddField)
        }
        self.assertEqual(
            added_fields,
            {
                ('contextbundle', 'retrieval_trace'),
                ('contextbundle', 'run'),
                ('contextbundle', 'stage'),
            },
        )

    def test_historical_models_do_not_inherit_runtime_validation_mixins(self):
        module = import_module('apps.ai_orchestration.migrations.0001_initial')
        migration = module.Migration('0001_initial', 'ai_orchestration')
        for operation in migration.operations:
            if isinstance(operation, migrations.CreateModel):
                with self.subTest(model=operation.name):
                    self.assertEqual(operation.bases, (models.Model,))
