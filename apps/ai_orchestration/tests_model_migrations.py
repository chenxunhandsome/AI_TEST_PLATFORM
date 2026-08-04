"""Isolated forward/reverse coverage for ai_orchestration.0001_initial."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase

from apps.ai_orchestration.contracts import canonical_sha256


DIGEST = 'ab' * 32
TABLE_NAMES = {
    'ai_runs',
    'ai_run_stages',
    'ai_run_transitions',
    'ai_retrieval_traces',
    'ai_context_bundles',
    'ai_prompt_versions',
    'ai_llm_model_routes',
    'ai_llm_invocations',
}


class InitialMigrationSourceSafetyTests(SimpleTestCase):
    def test_migration_source_has_no_seed_legacy_environment_or_network_path(self):
        module = import_module('apps.ai_orchestration.migrations.0001_initial')
        source = Path(module.__file__).read_text(encoding='utf-8')
        forbidden_fragments = (
            'RunPython',
            'RunSQL',
            'os.environ',
            'os.getenv',
            'dotenv',
            'socket',
            'httpx',
            'requests',
            'urllib',
            'import apps.requirement_analysis',
            "to='requirement_analysis.",
            'import apps.api_testing',
            "to='api_testing.",
            'import apps.ui_automation',
            "to='ui_automation.",
            'import apps.assistant',
            "to='assistant.",
            'seed',
        )
        for fragment in forbidden_fragments:
            with self.subTest(fragment=fragment):
                self.assertNotIn(fragment, source)


class InitialMigrationRoundTripTests(TransactionTestCase):
    reset_sequences = True

    @staticmethod
    def migrate(targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor = MigrationExecutor(connection)
        return executor.loader.project_state(targets).apps

    def test_no_tables_forward_constraints_reverse_and_restore_leaf(self):
        initial_executor = MigrationExecutor(connection)
        latest_targets = initial_executor.loader.graph.leaf_nodes()

        try:
            initial_executor.migrate([('ai_orchestration', None)])
            self.assertTrue(TABLE_NAMES.isdisjoint(connection.introspection.table_names()))

            migrated_apps = self.migrate([('ai_orchestration', '0001_initial')])
            self.assertTrue(TABLE_NAMES.issubset(connection.introspection.table_names()))
            for model_name in (
                'AIRun',
                'AIRunStage',
                'AIRunTransition',
                'RetrievalTrace',
                'ContextBundle',
                'PromptVersion',
                'LLMModelRoute',
                'LLMInvocation',
            ):
                with self.subTest(model=model_name):
                    self.assertIsNotNone(migrated_apps.get_model('ai_orchestration', model_name))

            UserModel = migrated_apps.get_model('users', 'User')
            ProjectModel = migrated_apps.get_model('projects', 'Project')
            AIRunModel = migrated_apps.get_model('ai_orchestration', 'AIRun')
            AIRunStageModel = migrated_apps.get_model('ai_orchestration', 'AIRunStage')
            owner = UserModel.objects.create(username='wp103-migration-owner')
            project = ProjectModel.objects.create(name='WP-103 Migration Project', owner_id=owner.pk)
            checkpoint_digest = canonical_sha256({})
            run_values = {
                'project_id': project.pk,
                'actor_id': owner.pk,
                'run_type': 'testcase_generation',
                'objective': 'Migration boundary record.',
                'workflow_name': 'testcase_generation',
                'workflow_version': 'testcase_generation/1.0',
                'workflow_hash': DIGEST,
                'status': 'created',
                'input_artifact': {'bounded': True},
                'input_hash': DIGEST,
                'idempotency_key': 'cd' * 32,
                'client_idempotency_key_digest': 'de' * 32,
                'checkpoint': {},
                'checkpoint_hash': checkpoint_digest,
            }
            run = AIRunModel.objects.create(**run_values)
            stage = AIRunStageModel.objects.create(
                run_id=run.pk,
                stage_key='generate',
                ordinal=1,
                definition_hash=DIGEST,
                status='pending',
                input_hash=DIGEST,
                contract_hash=DIGEST,
                idempotency_key='ef' * 32,
                checkpoint={},
                checkpoint_hash=checkpoint_digest,
            )
            self.assertEqual(run.uid.version, 7)
            self.assertEqual(stage.uid.version, 7)

            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    AIRunModel.objects.create(**run_values)
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    AIRunModel.objects.create(
                        **{
                            **run_values,
                            'idempotency_key': 'ef' * 32,
                        }
                    )
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    AIRunStageModel.objects.filter(pk=stage.pk).update(status='unsupported')

            MigrationExecutor(connection).migrate([('ai_orchestration', None)])
            self.assertTrue(TABLE_NAMES.isdisjoint(connection.introspection.table_names()))
        finally:
            self.migrate(latest_targets)

        self.assertTrue(TABLE_NAMES.issubset(connection.introspection.table_names()))
