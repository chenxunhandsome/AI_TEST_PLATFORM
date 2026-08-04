from __future__ import annotations

import hashlib
import importlib
import uuid

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, migrations, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.core.models import (
    SecretProvider,
    SecretPurpose,
    SecretRef,
    SecretScope,
    SecretStatus,
    canonical_secret_ref_identity,
    compute_secret_ref_identity_hash,
)
from apps.projects.models import Project
from apps.users.models import User


CANONICAL_PROJECT_UID = uuid.UUID('01890f9e-4c7b-7cc2-98c4-dc0c0c07398f')
SECOND_PROJECT_UID = uuid.UUID('01890f9e-4c7c-7cc2-98c4-dc0c0c07398f')


class SecretRefCanonicalIdentityTests(SimpleTestCase):
    def test_canonical_identity_uses_exact_json_contract(self):
        canonical = canonical_secret_ref_identity(
            scope=SecretScope.PROJECT,
            project_uid=CANONICAL_PROJECT_UID,
            purpose=SecretPurpose.LLM,
            provider=SecretProvider.ENVIRONMENT,
            locator='TESTHUB_WP102_REFERENCE',
            version='',
        )
        expected = (
            b'{"locator":"TESTHUB_WP102_REFERENCE",'
            b'"project_uid":"01890f9e-4c7b-7cc2-98c4-dc0c0c07398f",'
            b'"provider":"environment","purpose":"llm",'
            b'"scope":"project","version":""}'
        )

        self.assertEqual(canonical, expected)
        self.assertEqual(
            compute_secret_ref_identity_hash(
                scope=SecretScope.PROJECT,
                project_uid=CANONICAL_PROJECT_UID,
                purpose=SecretPurpose.LLM,
                provider=SecretProvider.ENVIRONMENT,
                locator='TESTHUB_WP102_REFERENCE',
                version='',
            ),
            hashlib.sha256(expected).hexdigest(),
        )

    def test_platform_identity_serializes_project_uid_as_null(self):
        canonical = canonical_secret_ref_identity(
            scope=SecretScope.PLATFORM,
            project_uid=None,
            purpose=SecretPurpose.OTHER,
            provider=SecretProvider.ENVIRONMENT,
            locator='TESTHUB_WP102_PLATFORM_REFERENCE',
        )

        self.assertIn(b'"project_uid":null', canonical)
        self.assertNotIn(b' ', canonical)

    def test_each_identity_component_changes_the_hash(self):
        base = {
            'scope': SecretScope.PROJECT,
            'project_uid': CANONICAL_PROJECT_UID,
            'purpose': SecretPurpose.LLM,
            'provider': SecretProvider.ENVIRONMENT,
            'locator': 'TESTHUB_WP102_REFERENCE',
            'version': '',
        }
        baseline = compute_secret_ref_identity_hash(**base)
        variants = [
            {**base, 'project_uid': SECOND_PROJECT_UID},
            {**base, 'purpose': SecretPurpose.SOURCE},
            {**base, 'locator': 'TESTHUB_WP102_SECOND_REFERENCE'},
            {
                **base,
                'scope': SecretScope.PLATFORM,
                'project_uid': None,
            },
            {
                **base,
                'provider': SecretProvider.VAULT,
                'locator': 'testhub/service#reference',
            },
        ]

        self.assertTrue(
            all(compute_secret_ref_identity_hash(**variant) != baseline for variant in variants)
        )
        self.assertNotEqual(
            compute_secret_ref_identity_hash(
                scope=SecretScope.PROJECT,
                project_uid=CANONICAL_PROJECT_UID,
                purpose=SecretPurpose.LLM,
                provider=SecretProvider.VAULT,
                locator='testhub/service#reference',
                version='',
            ),
            compute_secret_ref_identity_hash(
                scope=SecretScope.PROJECT,
                project_uid=CANONICAL_PROJECT_UID,
                purpose=SecretPurpose.LLM,
                provider=SecretProvider.VAULT,
                locator='testhub/service#reference',
                version='1',
            ),
        )


class SecretRefModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='wp102-secret-owner')
        cls.creator = User.objects.create_user(username='wp102-secret-creator')
        cls.project = Project.objects.create(name='WP-102 Secret Project', owner=cls.owner)
        cls.other_project = Project.objects.create(
            name='WP-102 Other Secret Project',
            owner=cls.owner,
        )

    def setUp(self):
        self._locator_sequence = 0

    def build_ref(self, **overrides):
        self._locator_sequence += 1
        values = {
            'scope': SecretScope.PROJECT,
            'project': self.project,
            'name': 'WP-102 reference',
            'purpose': SecretPurpose.LLM,
            'provider': SecretProvider.ENVIRONMENT,
            'locator': f'TESTHUB_WP102_REFERENCE_{self._locator_sequence}',
            'version': '',
            'status': SecretStatus.ACTIVE,
            'created_by': self.creator,
        }
        values.update(overrides)
        return SecretRef(**values)

    def create_ref(self, **overrides):
        reference = self.build_ref(**overrides)
        reference.save()
        return reference

    def test_schema_is_reference_only_and_uses_uuid7_primary_key(self):
        reference = self.create_ref()
        expected_fields = {
            'uid',
            'project',
            'scope',
            'name',
            'purpose',
            'provider',
            'locator',
            'version',
            'status',
            'identity_hash',
            'last_rotated_at',
            'created_by',
            'created_at',
            'updated_at',
        }
        actual_fields = {field.name for field in SecretRef._meta.local_fields}
        forbidden_fields = {
            'raw_value',
            'secret_value',
            'encrypted_value',
            'ciphertext',
            'metadata',
        }

        self.assertEqual(actual_fields, expected_fields)
        self.assertTrue(actual_fields.isdisjoint(forbidden_fields))
        self.assertFalse(
            any(isinstance(field, models.JSONField) for field in SecretRef._meta.local_fields)
        )
        self.assertIsInstance(reference.uid, uuid.UUID)
        self.assertEqual(reference.uid.version, 7)
        self.assertTrue(SecretRef._meta.get_field('uid').primary_key)
        self.assertFalse(SecretRef._meta.get_field('identity_hash').editable)
        self.assertRegex(reference.identity_hash, r'^[0-9a-f]{64}$')
        self.assertTrue(timezone.is_aware(reference.created_at))
        self.assertTrue(timezone.is_aware(reference.updated_at))

    def test_choice_sets_are_closed_and_exact(self):
        expected = {
            'scope': {'platform', 'project'},
            'purpose': {
                'llm',
                'source',
                'object_storage',
                'browser',
                'mcp',
                'webhook',
                'other',
            },
            'provider': {'environment', 'vault'},
            'status': {'active', 'revoked'},
        }

        for field_name, values in expected.items():
            with self.subTest(field=field_name):
                field = SecretRef._meta.get_field(field_name)
                self.assertEqual({value for value, _label in field.choices}, values)

    def test_scope_and_project_rules_accept_both_valid_forms(self):
        project_reference = self.create_ref()
        platform_reference = self.create_ref(
            scope=SecretScope.PLATFORM,
            project=None,
            locator='TESTHUB_WP102_PLATFORM_REFERENCE',
        )

        self.assertEqual(project_reference.project, self.project)
        self.assertIsNone(platform_reference.project)

    def test_scope_and_project_rules_reject_both_invalid_forms(self):
        invalid_references = (
            self.build_ref(scope=SecretScope.PROJECT, project=None),
            self.build_ref(scope=SecretScope.PLATFORM, project=self.project),
        )

        for reference in invalid_references:
            with self.subTest(scope=reference.scope, has_project=reference.project_id is not None):
                with self.assertRaises(ValidationError):
                    reference.save()

    def test_project_delete_is_protected(self):
        self.create_ref()

        with self.assertRaises(ProtectedError):
            self.project.delete()

    def test_created_by_is_set_null(self):
        reference = self.create_ref()
        creator_pk = self.creator.pk

        User.objects.get(pk=creator_pk).delete()

        reference.refresh_from_db()
        self.assertIsNone(reference.created_by)

    def test_environment_locator_accepts_minimum_and_maximum_lengths(self):
        minimum = self.create_ref(locator='A')
        maximum = self.create_ref(locator='A' + ('_' * 127))

        self.assertEqual(minimum.locator, 'A')
        self.assertEqual(len(maximum.locator), 128)

    def test_environment_locator_rejects_invalid_forms(self):
        invalid_locators = (
            '',
            'lowercase',
            '1STARTS_WITH_NUMBER',
            'HAS SPACE',
            'HAS.DOT',
            'HAS/SLASH',
            'A' + ('_' * 128),
        )

        for locator in invalid_locators:
            with self.subTest(locator_shape=(len(locator), locator[:1])):
                with self.assertRaises(ValidationError):
                    self.build_ref(locator=locator).save()

    def test_environment_version_must_be_empty(self):
        reference = self.build_ref(version='1')

        with self.assertRaisesMessage(
            ValidationError,
            'Environment SecretRef version must be empty.',
        ):
            reference.save()

    def test_vault_locator_and_decimal_versions_are_accepted(self):
        versions = ('', '0', '17')

        for index, version in enumerate(versions):
            with self.subTest(version=version):
                reference = self.create_ref(
                    provider=SecretProvider.VAULT,
                    locator=f'testhub/service-{index}#reference',
                    version=version,
                )
                self.assertEqual(reference.version, version)

    def test_vault_locator_rejects_ambiguous_or_unsafe_forms(self):
        invalid_locators = (
            'vault://example.test/path#field',
            '//authority/path#field',
            'mount/path?query#field',
            'mount//path#field',
            'mount/./path#field',
            'mount/../path#field',
            'mount\\path#field',
            'mount/path#',
            'mount/path',
            'mount#field',
            'mount/path#field#extra',
            'mount/path#field\n',
        )

        for locator in invalid_locators:
            with self.subTest(locator_shape=(len(locator), locator.count('/'))):
                with self.assertRaises(ValidationError):
                    self.build_ref(
                        provider=SecretProvider.VAULT,
                        locator=locator,
                    ).save()

    def test_vault_version_rejects_non_ascii_decimal_forms(self):
        invalid_versions = ('-1', '1.0', 'latest', '１２')

        for version in invalid_versions:
            with self.subTest(version_shape=(len(version), version.isascii())):
                with self.assertRaises(ValidationError):
                    self.build_ref(
                        provider=SecretProvider.VAULT,
                        locator='testhub/service#reference',
                        version=version,
                    ).save()

    def test_caller_supplied_identity_hash_is_never_trusted(self):
        supplied_values = ('0' * 64, 'not-a-digest', 'X' * 129)

        for index, supplied in enumerate(supplied_values):
            with self.subTest(supplied_length=len(supplied)):
                reference = self.create_ref(
                    identity_hash=supplied,
                    locator=f'TESTHUB_WP102_CALLER_HASH_{index}',
                )
                self.assertNotEqual(reference.identity_hash, supplied)
                self.assertEqual(
                    reference.identity_hash,
                    compute_secret_ref_identity_hash(
                        scope=reference.scope,
                        project_uid=reference.project.uid,
                        purpose=reference.purpose,
                        provider=reference.provider,
                        locator=reference.locator,
                        version=reference.version,
                    ),
                )

    def test_non_identity_fields_do_not_change_identity_hash(self):
        first = self.create_ref()
        second = self.build_ref(
            name='Renamed reference',
            status=SecretStatus.REVOKED,
            last_rotated_at=timezone.now(),
            locator=first.locator,
        )

        second.full_clean(validate_unique=False)

        self.assertEqual(second.identity_hash, first.identity_hash)

    def test_duplicate_identity_is_rejected_by_database_uniqueness(self):
        first = self.create_ref()
        duplicate = self.build_ref(
            name='Same identity, another display name',
            locator=first.locator,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                duplicate.save()

    def test_uid_rejects_wrong_version_and_is_immutable(self):
        invalid = self.build_ref(uid=uuid.uuid4())
        with self.assertRaisesMessage(ValidationError, 'SecretRef UID must be a UUIDv7.'):
            invalid.save()

        reference = self.create_ref()
        original_uid = reference.uid
        replacement_uid = generate_uuid7()
        reference.uid = replacement_uid

        with self.assertRaisesMessage(ValidationError, 'SecretRef UID is immutable.'):
            reference.save()

        self.assertTrue(SecretRef.objects.filter(pk=original_uid).exists())
        self.assertFalse(SecretRef.objects.filter(pk=replacement_uid).exists())

    def test_identity_fields_are_immutable_after_creation(self):
        changes = (
            {'project': self.other_project},
            {'scope': SecretScope.PLATFORM, 'project': None},
            {'purpose': SecretPurpose.SOURCE},
            {
                'provider': SecretProvider.VAULT,
                'locator': 'testhub/service#reference',
            },
            {'locator': 'TESTHUB_WP102_CHANGED_REFERENCE'},
            {
                'provider': SecretProvider.VAULT,
                'locator': 'testhub/service#reference',
                'version': '2',
            },
        )

        for index, change in enumerate(changes):
            with self.subTest(identity_change=tuple(sorted(change))):
                reference = self.create_ref(
                    locator=f'TESTHUB_WP102_IMMUTABLE_{index}',
                )
                for field, value in change.items():
                    setattr(reference, field, value)
                with self.assertRaisesMessage(
                    ValidationError,
                    'SecretRef identity is immutable.',
                ):
                    reference.save()

    def test_display_and_lifecycle_fields_can_change(self):
        reference = self.create_ref()
        original_hash = reference.identity_hash
        rotated_at = timezone.now()
        reference.name = 'Updated display name'
        reference.status = SecretStatus.REVOKED
        reference.last_rotated_at = rotated_at

        reference.save()
        reference.refresh_from_db()

        self.assertEqual(reference.name, 'Updated display name')
        self.assertEqual(reference.status, SecretStatus.REVOKED)
        self.assertEqual(reference.last_rotated_at, rotated_at)
        self.assertEqual(reference.identity_hash, original_hash)

    def test_string_representations_and_errors_do_not_echo_locator(self):
        marker = 'TESTHUB_WP102_REPR_REFERENCE'
        reference = self.create_ref(locator=marker, name='WP-102 display marker')

        self.assertNotIn(marker, str(reference))
        self.assertNotIn(marker, repr(reference))
        self.assertNotIn(reference.name, str(reference))
        self.assertNotIn(reference.name, repr(reference))

        invalid_locator = 'mount//path#field'
        invalid = self.build_ref(
            provider=SecretProvider.VAULT,
            locator=invalid_locator,
        )
        with self.assertRaises(ValidationError) as caught:
            invalid.save()
        self.assertNotIn(invalid_locator, str(caught.exception))


class SecretRefDatabaseConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='wp102-db-owner')
        cls.project = Project.objects.create(name='WP-102 DB Project', owner=cls.owner)

    def create_reference(self, **overrides):
        values = {
            'scope': SecretScope.PROJECT,
            'project': self.project,
            'name': 'WP-102 DB reference',
            'purpose': SecretPurpose.LLM,
            'provider': SecretProvider.ENVIRONMENT,
            'locator': 'TESTHUB_WP102_DB_REFERENCE',
            'version': '',
            'status': SecretStatus.ACTIVE,
        }
        values.update(overrides)
        return SecretRef.objects.create(**values)

    def assert_update_rejected(self, reference, **updates):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SecretRef.objects.filter(pk=reference.pk).update(**updates)

    def test_database_enforces_scope_project_pairs(self):
        project_reference = self.create_reference()
        platform_reference = self.create_reference(
            scope=SecretScope.PLATFORM,
            project=None,
            locator='TESTHUB_WP102_DB_PLATFORM_REFERENCE',
        )

        self.assert_update_rejected(project_reference, project_id=None)
        self.assert_update_rejected(project_reference, scope=SecretScope.PLATFORM)
        self.assert_update_rejected(platform_reference, scope=SecretScope.PROJECT)
        self.assert_update_rejected(platform_reference, project_id=self.project.pk)

    def test_database_enforces_closed_choices_and_nonempty_name(self):
        reference = self.create_reference()

        self.assert_update_rejected(reference, purpose='unsupported')
        self.assert_update_rejected(reference, status='unsupported')
        self.assert_update_rejected(reference, provider='unsupported')
        self.assert_update_rejected(reference, name='')

    def test_database_enforces_environment_and_vault_versions(self):
        environment_reference = self.create_reference()
        vault_reference = self.create_reference(
            provider=SecretProvider.VAULT,
            locator='testhub/service#reference',
            version='1',
        )

        self.assert_update_rejected(environment_reference, locator='lowercase')
        self.assert_update_rejected(environment_reference, version='1')
        self.assert_update_rejected(vault_reference, version='latest')

    def test_database_enforces_identity_hash_format(self):
        reference = self.create_reference()

        self.assert_update_rejected(reference, identity_hash='A' * 64)
        self.assert_update_rejected(reference, identity_hash='0' * 63)


class SecretRefMigrationDefinitionTests(SimpleTestCase):
    def test_migration_only_creates_secret_ref_schema(self):
        module = importlib.import_module('apps.core.migrations.0004_secret_ref')
        migration = module.Migration('0004_secret_ref', 'core')
        create_operations = [
            operation
            for operation in migration.operations
            if isinstance(operation, migrations.CreateModel)
        ]

        self.assertIn(
            (
                'core',
                '0003_rename_unified_not_config__idx_unified_not_config__ff7bfc_idx_and_more',
            ),
            migration.dependencies,
        )
        self.assertIn(('projects', '0005_project_uid_constraints'), migration.dependencies)
        self.assertEqual(len(create_operations), 1)
        self.assertEqual(create_operations[0].name, 'SecretRef')
        self.assertTrue(
            all(
                isinstance(
                    operation,
                    (migrations.CreateModel, migrations.AddIndex, migrations.AddConstraint),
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


class SecretRefMigrationTests(TransactionTestCase):
    migrate_from = [
        (
            'core',
            '0003_rename_unified_not_config__idx_unified_not_config__ff7bfc_idx_and_more',
        ),
        ('projects', '0005_project_uid_constraints'),
    ]
    migrate_to = [
        ('core', '0004_secret_ref'),
        ('projects', '0005_project_uid_constraints'),
    ]

    @staticmethod
    def _migrate(targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor = MigrationExecutor(connection)
        return executor.loader.project_state(targets).apps

    def test_forward_constraints_and_reverse_drop(self):
        initial_executor = MigrationExecutor(connection)
        latest_targets = initial_executor.loader.graph.leaf_nodes()

        try:
            old_apps = self._migrate(self.migrate_from)
            with self.assertRaises(LookupError):
                old_apps.get_model('core', 'SecretRef')
            self.assertNotIn('secret_refs', connection.introspection.table_names())

            migrated_apps = self._migrate(self.migrate_to)
            UserModel = migrated_apps.get_model('users', 'User')
            ProjectModel = migrated_apps.get_model('projects', 'Project')
            SecretRefModel = migrated_apps.get_model('core', 'SecretRef')

            owner = UserModel.objects.create(username='wp102-secret-migration-owner')
            project = ProjectModel.objects.create(
                name='WP-102 Secret Migration Project',
                owner_id=owner.pk,
            )
            platform_hash = compute_secret_ref_identity_hash(
                scope=SecretScope.PLATFORM,
                project_uid=None,
                purpose=SecretPurpose.OTHER,
                provider=SecretProvider.ENVIRONMENT,
                locator='TESTHUB_WP102_MIGRATION_PLATFORM',
                version='',
            )
            project_hash = compute_secret_ref_identity_hash(
                scope=SecretScope.PROJECT,
                project_uid=project.uid,
                purpose=SecretPurpose.SOURCE,
                provider=SecretProvider.VAULT,
                locator='testhub/migration#reference',
                version='2',
            )
            platform_reference = SecretRefModel.objects.create(
                scope='platform',
                project_id=None,
                name='Migration platform reference',
                purpose='other',
                provider='environment',
                locator='TESTHUB_WP102_MIGRATION_PLATFORM',
                version='',
                identity_hash=platform_hash,
                created_by_id=owner.pk,
            )
            project_reference = SecretRefModel.objects.create(
                scope='project',
                project_id=project.pk,
                name='Migration project reference',
                purpose='source',
                provider='vault',
                locator='testhub/migration#reference',
                version='2',
                identity_hash=project_hash,
                created_by_id=owner.pk,
            )

            self.assertIn('secret_refs', connection.introspection.table_names())
            self.assertEqual(platform_reference.uid.version, 7)
            self.assertEqual(project_reference.uid.version, 7)

            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    SecretRefModel.objects.filter(pk=platform_reference.pk).update(
                        scope='project',
                    )
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    SecretRefModel.objects.create(
                        scope='platform',
                        project_id=None,
                        name='Duplicate migration identity',
                        purpose='other',
                        provider='environment',
                        locator='TESTHUB_WP102_MIGRATION_PLATFORM',
                        version='',
                        identity_hash=platform_hash,
                    )
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    SecretRefModel.objects.filter(pk=project_reference.pk).update(
                        version='latest',
                    )

            reversed_apps = self._migrate(self.migrate_from)
            with self.assertRaises(LookupError):
                reversed_apps.get_model('core', 'SecretRef')
            self.assertNotIn('secret_refs', connection.introspection.table_names())
        finally:
            self._migrate(latest_targets)
