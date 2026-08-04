"""Forward/reverse and source-safety coverage for knowledge.0002_wp201_core."""

from __future__ import annotations

import ast
from importlib import import_module
from pathlib import Path

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase


CORE_TABLES = {
    "knowledge_sources",
    "knowledge_source_sync_cursors",
    "knowledge_artifacts",
    "artifact_revisions",
    "knowledge_chunks",
    "knowledge_ingestion_jobs",
}
WP102_TABLES = {"projection_aggregate_cursors", "projection_outbox_events"}


class WP201MigrationSourceTests(SimpleTestCase):
    def test_migration_is_schema_only_and_breaks_only_current_revision_cycle(self):
        module = import_module("apps.knowledge.migrations.0002_wp201_core")
        source = Path(module.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        operation_names = [
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "migrations"
        ]
        self.assertEqual(operation_names.count("CreateModel"), 6)
        self.assertEqual(operation_names.count("AddField"), 1)
        self.assertNotIn("RunPython", operation_names)
        self.assertNotIn("RunSQL", operation_names)
        add_field = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "AddField"
        )
        keywords = {
            keyword.arg: ast.literal_eval(keyword.value)
            for keyword in add_field.keywords
            if keyword.arg in {"model_name", "name"}
        }
        self.assertEqual(
            keywords,
            {"model_name": "knowledgeartifact", "name": "current_revision"},
        )
        forbidden = (
            "os.environ",
            "os.getenv",
            "dotenv",
            "socket",
            "httpx",
            "requests",
            "urllib",
            "import celery",
            "import clamd",
            "import docling",
            "apps.knowledge.parsers",
            "apps.knowledge.scanners",
            "apps.knowledge.artifacts.storage",
            "requirement_analysis",
            "ui_automation",
            "seed",
        )
        for fragment in forbidden:
            with self.subTest(fragment=fragment):
                self.assertNotIn(fragment, source.lower())

    def test_dependencies_are_exact(self):
        migration = import_module(
            "apps.knowledge.migrations.0002_wp201_core"
        ).Migration
        dependency_strings = {str(item) for item in migration.dependencies}
        self.assertIn("('knowledge', '0001_initial')", dependency_strings)
        self.assertIn("('projects', '0005_project_uid_constraints')", dependency_strings)
        self.assertIn("('core', '0004_secret_ref')", dependency_strings)
        self.assertEqual(len(migration.dependencies), 4)


class WP201MigrationRoundTripTests(TransactionTestCase):
    reset_sequences = True

    @staticmethod
    def migrate(targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor = MigrationExecutor(connection)
        return executor.loader.project_state(targets).apps

    def test_0001_forward_constraints_reverse_and_restore_leaf(self):
        initial_executor = MigrationExecutor(connection)
        latest_targets = initial_executor.loader.graph.leaf_nodes()
        try:
            apps_0001 = self.migrate([("knowledge", "0001_initial")])
            tables = set(connection.introspection.table_names())
            self.assertTrue(WP102_TABLES.issubset(tables))
            self.assertTrue(CORE_TABLES.isdisjoint(tables))

            apps_0002 = self.migrate([("knowledge", "0002_wp201_core")])
            self.assertTrue(CORE_TABLES.issubset(connection.introspection.table_names()))
            for model_name in (
                "KnowledgeSource",
                "SourceSyncCursor",
                "KnowledgeArtifact",
                "ArtifactRevision",
                "KnowledgeChunk",
                "IngestionJob",
            ):
                self.assertIsNotNone(apps_0002.get_model("knowledge", model_name))

            User = apps_0002.get_model("users", "User")
            Project = apps_0002.get_model("projects", "Project")
            Source = apps_0002.get_model("knowledge", "KnowledgeSource")
            owner = User.objects.create(username="wp201-migration-owner")
            project = Project.objects.create(name="WP-201 Migration", owner_id=owner.pk)
            source = Source.objects.create(
                project_id=project.pk,
                source_type="upload",
                source_key="manual_upload",
                display_name="Manual upload",
                status="active",
                scope_config={},
                sync_policy={},
                config_hash="a" * 64,
                config_version=1,
                created_by_id=owner.pk,
            )
            self.assertEqual(source.uid.version, 7)
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    Source.objects.create(
                        project_id=project.pk,
                        source_type="upload",
                        source_key="not_manual",
                        display_name="Invalid upload",
                        status="active",
                        scope_config={},
                        sync_policy={},
                        config_hash="b" * 64,
                        config_version=1,
                        created_by_id=owner.pk,
                    )

            apps_0001 = self.migrate([("knowledge", "0001_initial")])
            tables = set(connection.introspection.table_names())
            self.assertTrue(CORE_TABLES.isdisjoint(tables))
            self.assertTrue(WP102_TABLES.issubset(tables))
            self.assertIsNotNone(apps_0001.get_model("knowledge", "ProjectionOutboxEvent"))
        finally:
            self.migrate(latest_targets)

        self.assertTrue(CORE_TABLES.issubset(connection.introspection.table_names()))
