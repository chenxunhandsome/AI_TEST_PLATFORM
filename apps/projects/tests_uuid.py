from __future__ import annotations

import uuid
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from apps.core.identifiers import (
    UUID7GenerationError,
    UUID7ValidationError,
    generate_uuid7,
    parse_uuid7,
)
from apps.projects.models import Project
from apps.users.models import User


CANONICAL_UUID7 = '01890f9e-4c7b-7cc2-98c4-dc0c0c07398f'


class UUID7IdentifierTests(SimpleTestCase):
    def test_generate_uuid7_returns_unique_ordered_stdlib_values(self):
        values = [generate_uuid7() for _ in range(1000)]

        self.assertTrue(all(isinstance(value, uuid.UUID) for value in values))
        self.assertTrue(all(value.version == 7 for value in values))
        self.assertEqual(len(values), len(set(values)))
        self.assertEqual(values, sorted(values))
        self.assertTrue(all(str(value) == str(value).lower() for value in values))

    def test_generate_uuid7_fails_closed_for_provider_errors(self):
        with patch('apps.core.identifiers._uuid7', side_effect=RuntimeError('provider failure')):
            with self.assertRaises(UUID7GenerationError):
                generate_uuid7()

    def test_generate_uuid7_rejects_wrong_provider_type_or_version(self):
        invalid_values = (CANONICAL_UUID7, uuid.uuid4())

        for invalid_value in invalid_values:
            with self.subTest(invalid_value=type(invalid_value).__name__):
                with patch('apps.core.identifiers._uuid7', return_value=invalid_value):
                    with self.assertRaises(UUID7GenerationError):
                        generate_uuid7()

    def test_parse_uuid7_accepts_only_stdlib_or_exact_canonical_value(self):
        value = uuid.UUID(CANONICAL_UUID7)

        self.assertEqual(value.version, 7)
        self.assertIs(parse_uuid7(value), value)
        self.assertEqual(parse_uuid7(CANONICAL_UUID7), value)

    def test_parse_uuid7_rejects_noncanonical_or_wrong_version_values(self):
        invalid_values = (
            CANONICAL_UUID7.upper(),
            CANONICAL_UUID7.replace('-', ''),
            f'{{{CANONICAL_UUID7}}}',
            f' {CANONICAL_UUID7}',
            str(uuid.uuid4()),
            uuid.uuid4(),
        )

        for invalid_value in invalid_values:
            with self.subTest(invalid_value=invalid_value):
                with self.assertRaises(UUID7ValidationError):
                    parse_uuid7(invalid_value)

    def test_parse_uuid7_rejects_unsupported_types(self):
        with self.assertRaises(TypeError):
            parse_uuid7(b'not-a-uuid')


class ProjectUIDModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='wp102-project-owner')

    def test_project_keeps_integer_primary_key_and_gets_uuid7(self):
        project = Project.objects.create(name='WP-102 Project', owner=self.owner)
        field = Project._meta.get_field('uid')

        self.assertIsInstance(project.pk, int)
        self.assertIsInstance(project.uid, uuid.UUID)
        self.assertEqual(project.uid.version, 7)
        self.assertFalse(field.primary_key)
        self.assertTrue(field.unique)
        self.assertFalse(field.editable)

    def test_new_projects_receive_distinct_uuid7_values(self):
        projects = [
            Project.objects.create(name=f'WP-102 Project {index}', owner=self.owner)
            for index in range(20)
        ]

        self.assertEqual(len({project.uid for project in projects}), len(projects))
        self.assertTrue(all(project.uid.version == 7 for project in projects))

    def test_normal_project_update_preserves_uid(self):
        project = Project.objects.create(name='Normal Update', owner=self.owner)
        original_uid = project.uid
        project.name = 'Normal Update Complete'

        project.save(update_fields=['name'])

        project.refresh_from_db()
        self.assertEqual(project.uid, original_uid)
        self.assertEqual(project.name, 'Normal Update Complete')

    def test_project_rejects_explicit_non_v7_uid(self):
        project = Project(name='Invalid UID', owner=self.owner, uid=uuid.uuid4())

        with self.assertRaisesMessage(ValidationError, 'Project UID must be a UUIDv7.'):
            project.save()

        self.assertFalse(Project.objects.filter(name='Invalid UID').exists())

    def test_persisted_project_uid_is_immutable_through_model_save(self):
        project = Project.objects.create(name='Immutable UID', owner=self.owner)
        original_uid = project.uid
        project.uid = generate_uuid7()

        with self.assertRaisesMessage(ValidationError, 'Project UID is immutable.'):
            project.save()

        self.assertEqual(Project.objects.get(pk=project.pk).uid, original_uid)


class ProjectUIDMigrationTests(TransactionTestCase):
    migrate_from = ('projects', '0002_initial')
    migrate_nullable = ('projects', '0003_project_uid_nullable')
    migrate_backfill = ('projects', '0004_backfill_project_uid')
    migrate_to = ('projects', '0005_project_uid_constraints')

    @staticmethod
    def _migrate(targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor = MigrationExecutor(connection)
        return executor.loader.project_state(targets).apps

    def test_staged_project_uid_migrations_forward_and_reverse(self):
        initial_executor = MigrationExecutor(connection)
        latest_targets = initial_executor.loader.graph.leaf_nodes()

        try:
            old_apps = self._migrate([self.migrate_from])
            UserModel = old_apps.get_model('users', 'User')
            ProjectModel = old_apps.get_model('projects', 'Project')
            ProjectMemberModel = old_apps.get_model('projects', 'ProjectMember')

            owner = UserModel.objects.create(username='wp102-migration-owner')
            projects = [
                ProjectModel.objects.create(name=f'Legacy Project {index}', owner_id=owner.pk)
                for index in range(3)
            ]
            ProjectMemberModel.objects.create(
                project_id=projects[0].pk,
                user_id=owner.pk,
                role='owner',
            )
            original_pks = [project.pk for project in projects]

            nullable_apps = self._migrate([self.migrate_nullable])
            NullableProject = nullable_apps.get_model('projects', 'Project')
            self.assertEqual(
                list(NullableProject.objects.order_by('pk').values_list('uid', flat=True)),
                [None, None, None],
            )

            backfilled_apps = self._migrate([self.migrate_backfill])
            BackfilledProject = backfilled_apps.get_model('projects', 'Project')
            BackfilledMember = backfilled_apps.get_model('projects', 'ProjectMember')
            backfilled_rows = list(
                BackfilledProject.objects.order_by('pk').values_list('pk', 'uid')
            )
            backfilled_uids = [row[1] for row in backfilled_rows]

            self.assertEqual([row[0] for row in backfilled_rows], original_pks)
            self.assertEqual(len(backfilled_uids), len(set(backfilled_uids)))
            self.assertTrue(all(isinstance(value, uuid.UUID) for value in backfilled_uids))
            self.assertTrue(all(value.version == 7 for value in backfilled_uids))
            self.assertEqual(
                BackfilledMember.objects.get(project_id=original_pks[0]).project_id,
                original_pks[0],
            )

            final_apps = self._migrate([self.migrate_to])
            FinalProject = final_apps.get_model('projects', 'Project')
            final_field = FinalProject._meta.get_field('uid')
            created_after_migration = FinalProject.objects.create(
                name='Project Created After Migration',
                owner_id=owner.pk,
            )

            self.assertFalse(final_field.null)
            self.assertTrue(final_field.unique)
            self.assertEqual(created_after_migration.uid.version, 7)
            self.assertIsInstance(created_after_migration.pk, int)

            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    FinalProject.objects.create(
                        name='Duplicate UID',
                        owner_id=owner.pk,
                        uid=backfilled_uids[0],
                    )

            reversed_backfill_apps = self._migrate([self.migrate_backfill])
            ReversedBackfillProject = reversed_backfill_apps.get_model('projects', 'Project')
            self.assertTrue(ReversedBackfillProject._meta.get_field('uid').null)
            self.assertTrue(
                all(
                    value is not None
                    for value in ReversedBackfillProject.objects.values_list('uid', flat=True)
                )
            )

            reversed_nullable_apps = self._migrate([self.migrate_nullable])
            ReversedNullableProject = reversed_nullable_apps.get_model('projects', 'Project')
            self.assertTrue(
                all(
                    value is None
                    for value in ReversedNullableProject.objects.values_list('uid', flat=True)
                )
            )

            reversed_initial_apps = self._migrate([self.migrate_from])
            ReversedInitialProject = reversed_initial_apps.get_model('projects', 'Project')
            self.assertNotIn(
                'uid',
                {field.name for field in ReversedInitialProject._meta.local_fields},
            )
        finally:
            self._migrate(latest_targets)
