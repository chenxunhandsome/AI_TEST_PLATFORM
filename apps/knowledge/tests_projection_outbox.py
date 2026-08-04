from __future__ import annotations

import hashlib
import importlib
import json
import socket
import uuid
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, migrations, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import Resolver404, resolve
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.knowledge.models import (
    ProjectionAggregateCursor,
    ProjectionOutboxEvent,
    ProjectionOutboxStatus,
    ProjectionTarget,
)
from apps.knowledge.projections.canonical import (
    MAX_PROJECTION_PAYLOAD_BYTES,
    ProjectionIdentityValidationError,
    ProjectionPayloadValidationError,
    canonical_projection_event_identity,
    canonical_projection_payload,
    compute_projection_idempotency_key,
    compute_projection_payload_hash,
)
from apps.knowledge.projections.outbox import (
    ProjectionEnqueueValidationError,
    ProjectionTransactionRequiredError,
    enqueue_projection_event,
)
from apps.projects.models import Project, ProjectEnvironment
from apps.users.models import User


CANONICAL_PROJECT_UID = uuid.UUID('01890f9e-4c7b-7cc2-98c4-dc0c0c07398f')
CANONICAL_AGGREGATE_UID = uuid.UUID('01890f9e-4c7c-7cc2-98c4-dc0c0c07398f')
CANONICAL_CAUSATION_UID = uuid.UUID('01890f9e-4c7d-7cc2-98c4-dc0c0c07398f')


class ProjectionCanonicalPayloadTests(SimpleTestCase):
    def test_canonical_json_is_sorted_compact_utf8_and_hashes_exact_bytes(self):
        payload = {
            'z_values': [None, True, False, 7, -3, 1.25],
            'message': '投影事件',
        }
        canonical = canonical_projection_payload(payload)
        expected = (
            b'{"message":"\xe6\x8a\x95\xe5\xbd\xb1\xe4\xba\x8b\xe4\xbb\xb6",'
            b'"z_values":[null,true,false,7,-3,1.25]}'
        )

        self.assertEqual(canonical, expected)
        self.assertEqual(
            compute_projection_payload_hash(payload),
            hashlib.sha256(expected).hexdigest(),
        )
        self.assertNotIn(b'\\u', canonical)

    def test_key_order_does_not_change_payload_hash(self):
        first = {'second': 2, 'first': {'z': 3, 'a': 1}}
        second = {'first': {'a': 1, 'z': 3}, 'second': 2}

        self.assertEqual(
            canonical_projection_payload(first),
            canonical_projection_payload(second),
        )
        self.assertEqual(
            compute_projection_payload_hash(first),
            compute_projection_payload_hash(second),
        )

    def test_only_exact_json_native_types_are_accepted(self):
        class DictSubclass(dict):
            pass

        invalid_values = (
            {'value': (1, 2)},
            {'value': {1, 2}},
            {'value': b'bytes'},
            {'value': Decimal('1.0')},
            DictSubclass(value=1),
            {1: 'non-string-key'},
        )

        for value in invalid_values:
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(ProjectionPayloadValidationError):
                    canonical_projection_payload(value)

    def test_non_finite_floats_are_rejected_at_any_depth(self):
        invalid_numbers = (float('nan'), float('inf'), float('-inf'))

        for number in invalid_numbers:
            with self.subTest(number=repr(number)):
                with self.assertRaises(ProjectionPayloadValidationError):
                    canonical_projection_payload({'nested': [number]})

    def test_circular_and_unencodable_values_fail_with_fixed_errors(self):
        circular: list[object] = []
        circular.append(circular)

        for payload in (circular, {'text': '\ud800'}):
            with self.subTest(payload_kind=type(payload).__name__):
                with self.assertRaises(ProjectionPayloadValidationError) as caught:
                    canonical_projection_payload(payload)
                self.assertNotIn('0x', str(caught.exception))

    def test_payload_size_accepts_exact_limit_and_rejects_one_more_byte(self):
        exact = 'x' * (MAX_PROJECTION_PAYLOAD_BYTES - 2)
        oversized = exact + 'x'

        self.assertEqual(
            len(canonical_projection_payload(exact)),
            MAX_PROJECTION_PAYLOAD_BYTES,
        )
        with self.assertRaises(ProjectionPayloadValidationError):
            canonical_projection_payload(oversized)

    def test_all_forbidden_complete_keys_are_rejected_recursively(self):
        forbidden_keys = (
            'authorization',
            'proxy_authorization',
            'cookie',
            'set_cookie',
            'password',
            'passwd',
            'token',
            'access_token',
            'refresh_token',
            'api_key',
            'secret',
            'client_secret',
            'private_key',
            'credential',
            'credentials',
            'storage_state',
        )

        for key in forbidden_keys:
            with self.subTest(key_shape=(len(key), key.count('_'))):
                with self.assertRaises(ProjectionPayloadValidationError):
                    canonical_projection_payload({'nested': [{key: 'reference-marker'}]})

    def test_sensitive_key_normalization_handles_case_nfkc_dash_and_space(self):
        key_variants = (
            'Proxy Authorization',
            'SET-COOKIE',
            'ＡＰＩ＿ＫＥＹ',
            'PRIVATE—KEY',
            '  ACCESS   TOKEN  ',
        )

        for key in key_variants:
            with self.subTest(key_length=len(key)):
                with self.assertRaises(ProjectionPayloadValidationError):
                    canonical_projection_payload({key: 'reference-marker'})

    def test_complete_key_matching_does_not_reject_safe_reference_or_counts(self):
        payload = {
            'token_count': 17,
            'secret_ref_uid': str(CANONICAL_CAUSATION_UID),
            'credential_status': 'available',
            'private_key_algorithm': None,
        }

        self.assertEqual(
            json.loads(canonical_projection_payload(payload).decode('utf-8')),
            payload,
        )

    def test_obvious_authorization_cookie_and_private_key_values_are_rejected(self):
        values = (
            ''.join(('Bear', 'er ', 'x')),
            ''.join(('Tok', 'en ', 'x' * 12)),
            ''.join(('Authori', 'zation: Custom ', 'x' * 12)),
            ''.join(('Proxy-Authori', 'zation: Custom ', 'x' * 12)),
            ''.join(('Dige', 'st username=', 'x' * 12)),
            ''.join(('Cook', 'ie: session=', 'x' * 12)),
            ''.join(('session=', 'x' * 12, '; Path=/')),
            ''.join(('session', 'id=', 'x' * 12)),
            ''.join(('-----BEGIN ', 'PRIVATE KEY-----')),
        )

        for value in values:
            with self.subTest(value_length=len(value)):
                with self.assertRaises(ProjectionPayloadValidationError):
                    canonical_projection_payload({'description': value})

    def test_security_value_detection_avoids_plain_language_false_positives(self):
        payload = {
            'description': 'basic test case for cookie preferences',
            'header_name': 'Authorization behavior is disabled',
            'recipe': 'session cookies are documented here',
        }

        self.assertTrue(canonical_projection_payload(payload))

    def test_validation_errors_never_echo_the_matching_key_or_value(self):
        prohibited_key = ''.join(('Pass', 'Word'))
        prohibited_value = ''.join(('Bear', 'er ', 'wp102-marker-material'))

        for payload, marker in (
            ({prohibited_key: 'reference-marker'}, prohibited_key),
            ({'description': prohibited_value}, prohibited_value),
        ):
            with self.subTest(marker_length=len(marker)):
                with self.assertRaises(ProjectionPayloadValidationError) as caught:
                    canonical_projection_payload(payload)
                self.assertNotIn(marker, str(caught.exception))


class ProjectionCanonicalIdentityTests(SimpleTestCase):
    def identity(self, **overrides):
        values = {
            'project_uid': CANONICAL_PROJECT_UID,
            'target': 'qdrant',
            'aggregate_type': 'artifact.revision',
            'aggregate_uid': CANONICAL_AGGREGATE_UID,
            'causation_uid': CANONICAL_CAUSATION_UID,
            'event_type': 'artifact.upsert',
            'schema_version': 'artifact-projection/1.0',
            'payload_hash': 'a' * 64,
        }
        values.update(overrides)
        return values

    def test_event_identity_and_idempotency_key_use_exact_canonical_contract(self):
        canonical = canonical_projection_event_identity(**self.identity())
        expected = (
            b'{"aggregate_type":"artifact.revision",'
            b'"aggregate_uid":"01890f9e-4c7c-7cc2-98c4-dc0c0c07398f",'
            b'"causation_uid":"01890f9e-4c7d-7cc2-98c4-dc0c0c07398f",'
            b'"event_type":"artifact.upsert","payload_hash":"'
            + (b'a' * 64)
            + b'","project_uid":"01890f9e-4c7b-7cc2-98c4-dc0c0c07398f",'
            b'"schema_version":"artifact-projection/1.0","target":"qdrant"}'
        )

        self.assertEqual(canonical, expected)
        self.assertEqual(
            compute_projection_idempotency_key(**self.identity()),
            hashlib.sha256(expected).hexdigest(),
        )

    def test_all_identity_dimensions_affect_idempotency(self):
        baseline = compute_projection_idempotency_key(**self.identity())
        alternatives = (
            {'project_uid': generate_uuid7()},
            {'target': 'neo4j'},
            {'aggregate_type': 'test.case'},
            {'aggregate_uid': generate_uuid7()},
            {'causation_uid': generate_uuid7()},
            {'event_type': 'artifact.delete'},
            {'schema_version': 'artifact-projection/1.1'},
            {'payload_hash': 'b' * 64},
        )

        for change in alternatives:
            with self.subTest(dimension=next(iter(change))):
                self.assertNotEqual(
                    compute_projection_idempotency_key(**self.identity(**change)),
                    baseline,
                )

    def test_target_identifier_schema_digest_and_uuid_formats_fail_closed(self):
        invalid_changes = (
            {'target': 'unsupported'},
            {'aggregate_type': 'Uppercase'},
            {'aggregate_type': 'a' * 65},
            {'event_type': 'event/type'},
            {'schema_version': 'artifact-projection/1'},
            {'schema_version': ('a' * 55) + '/1234.5678'},
            {'payload_hash': 'A' * 64},
            {'payload_hash': 'a' * 63},
            {'aggregate_uid': uuid.uuid4()},
            {'causation_uid': str(CANONICAL_CAUSATION_UID).upper()},
        )

        for change in invalid_changes:
            with self.subTest(dimension=next(iter(change))):
                with self.assertRaises(ProjectionIdentityValidationError):
                    canonical_projection_event_identity(**self.identity(**change))


class _ProjectionDataMixin:
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='wp102-outbox-owner')
        cls.actor = User.objects.create_user(username='wp102-outbox-actor')
        cls.project = Project.objects.create(
            name='WP-102 Outbox Project',
            owner=cls.owner,
        )

    def enqueue_values(self, **overrides):
        values = {
            'project': self.project,
            'target': ProjectionTarget.QDRANT,
            'aggregate_type': 'artifact.revision',
            'aggregate_uid': generate_uuid7(),
            'causation_uid': generate_uuid7(),
            'event_type': 'artifact.upsert',
            'schema_version': 'artifact-projection/1.0',
            'payload': {'revision_uid': str(generate_uuid7()), 'token_count': 3},
        }
        values.update(overrides)
        return values

    def enqueue(self, **overrides):
        with transaction.atomic():
            return enqueue_projection_event(**self.enqueue_values(**overrides))


class ProjectionOutboxModelAndEnqueueTests(_ProjectionDataMixin, TestCase):
    def test_model_schema_contains_only_the_fixed_cursor_and_event_fields(self):
        cursor_fields = {field.name for field in ProjectionAggregateCursor._meta.local_fields}
        event_fields = {field.name for field in ProjectionOutboxEvent._meta.local_fields}

        self.assertEqual(
            cursor_fields,
            {
                'id',
                'project',
                'target',
                'aggregate_type',
                'aggregate_uid',
                'next_sequence',
                'last_completed_sequence',
                'created_at',
                'updated_at',
            },
        )
        self.assertEqual(
            event_fields,
            {
                'uid',
                'cursor',
                'causation_uid',
                'event_type',
                'schema_version',
                'payload',
                'payload_hash',
                'idempotency_key',
                'sequence',
                'status',
                'attempts',
                'max_attempts',
                'next_retry_at',
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'last_error_code',
                'last_error_digest',
                'dead_letter_at',
                'requeue_count',
                'last_requeued_at',
                'last_requeued_by',
                'last_requeue_reason_code',
                'created_at',
                'updated_at',
                'completed_at',
            },
        )
        forbidden = {'raw_error', 'error_message', 'response_body', 'headers', 'metadata'}
        self.assertTrue(event_fields.isdisjoint(forbidden))
        self.assertIsInstance(
            ProjectionOutboxEvent._meta.get_field('payload'),
            models.JSONField,
        )

    def test_choice_sets_and_defaults_are_closed_and_exact(self):
        self.assertEqual(
            set(ProjectionTarget.values),
            {'qdrant', 'neo4j', 'object_storage'},
        )
        self.assertEqual(
            set(ProjectionOutboxStatus.values),
            {'pending', 'processing', 'retry', 'succeeded', 'dead_letter'},
        )
        event = self.enqueue()
        event.cursor.refresh_from_db()

        self.assertEqual(event.status, ProjectionOutboxStatus.PENDING)
        self.assertEqual(event.attempts, 0)
        self.assertEqual(event.max_attempts, 8)
        self.assertEqual(event.requeue_count, 0)
        self.assertEqual(event.sequence, 1)
        self.assertEqual(event.cursor.next_sequence, 2)
        self.assertEqual(event.cursor.last_completed_sequence, 0)
        self.assertTrue(timezone.is_aware(event.next_retry_at))
        self.assertTrue(timezone.is_aware(event.created_at))
        self.assertIsNone(event.lease_owner)
        self.assertIsNone(event.completed_at)

    def test_enqueue_persists_exact_payload_hash_and_idempotency_formula(self):
        values = self.enqueue_values()
        with transaction.atomic():
            event = enqueue_projection_event(**values)

        expected_payload_hash = compute_projection_payload_hash(values['payload'])
        expected_key = compute_projection_idempotency_key(
            project_uid=self.project.uid,
            target=values['target'],
            aggregate_type=values['aggregate_type'],
            aggregate_uid=values['aggregate_uid'],
            causation_uid=values['causation_uid'],
            event_type=values['event_type'],
            schema_version=values['schema_version'],
            payload_hash=expected_payload_hash,
        )

        self.assertEqual(event.payload_hash, expected_payload_hash)
        self.assertEqual(event.idempotency_key, expected_key)
        self.assertEqual(event.uid.version, 7)
        self.assertEqual(event.causation_uid.version, 7)

    def test_duplicate_enqueue_returns_existing_event_without_consuming_sequence(self):
        values = self.enqueue_values()
        with transaction.atomic():
            first = enqueue_projection_event(**values)
            second = enqueue_projection_event(**values)

        first.cursor.refresh_from_db()
        self.assertEqual(second.pk, first.pk)
        self.assertEqual(ProjectionOutboxEvent.objects.count(), 1)
        self.assertEqual(first.cursor.next_sequence, 2)

    def test_new_repair_causation_creates_new_contiguous_sequence(self):
        aggregate_uid = generate_uuid7()
        payload = {'revision_uid': str(generate_uuid7())}
        first = self.enqueue(
            aggregate_uid=aggregate_uid,
            causation_uid=generate_uuid7(),
            payload=payload,
        )
        second = self.enqueue(
            aggregate_uid=aggregate_uid,
            causation_uid=generate_uuid7(),
            payload=payload,
        )

        first.cursor.refresh_from_db()
        self.assertNotEqual(first.pk, second.pk)
        self.assertNotEqual(first.idempotency_key, second.idempotency_key)
        self.assertEqual((first.sequence, second.sequence), (1, 2))
        self.assertEqual(first.cursor.next_sequence, 3)

    def test_different_aggregate_and_target_have_independent_cursors(self):
        shared_aggregate = generate_uuid7()
        first = self.enqueue(aggregate_uid=shared_aggregate)
        second = self.enqueue(aggregate_uid=generate_uuid7())
        third = self.enqueue(
            target=ProjectionTarget.NEO4J,
            aggregate_uid=shared_aggregate,
        )

        self.assertEqual((first.sequence, second.sequence, third.sequence), (1, 1, 1))
        self.assertEqual(ProjectionAggregateCursor.objects.count(), 3)
        self.assertEqual(
            set(ProjectionAggregateCursor.objects.values_list('next_sequence', flat=True)),
            {2},
        )

    def test_model_overwrites_caller_supplied_digests_before_validation(self):
        cursor = self.enqueue().cursor
        event = ProjectionOutboxEvent.objects.create(
            cursor=cursor,
            causation_uid=generate_uuid7(),
            event_type='artifact.delete',
            schema_version='artifact-projection/1.0',
            payload={'revision_uid': str(generate_uuid7())},
            payload_hash='caller-value',
            idempotency_key='caller-value',
            sequence=2,
        )

        self.assertRegex(event.payload_hash, r'^[0-9a-f]{64}$')
        self.assertRegex(event.idempotency_key, r'^[0-9a-f]{64}$')
        self.assertNotEqual(event.payload_hash, 'caller-value')
        self.assertNotEqual(event.idempotency_key, 'caller-value')

    def test_model_rejects_invalid_uuid_versions_and_noncanonical_tokens(self):
        invalid_cursor = ProjectionAggregateCursor(
            project=self.project,
            target=ProjectionTarget.QDRANT,
            aggregate_type='artifact.revision',
            aggregate_uid=uuid.uuid4(),
        )
        with self.assertRaises(ValidationError):
            invalid_cursor.save()

        cursor = self.enqueue().cursor
        base = {
            'cursor': cursor,
            'event_type': 'artifact.delete',
            'schema_version': 'artifact-projection/1.0',
            'payload': {'revision_uid': str(generate_uuid7())},
            'sequence': 2,
        }
        for change in (
            {'uid': uuid.uuid4(), 'causation_uid': generate_uuid7()},
            {'causation_uid': uuid.uuid4()},
            {
                'causation_uid': generate_uuid7(),
                'lease_token': str(uuid.uuid4()).upper(),
            },
            {'causation_uid': generate_uuid7(), 'lease_token': generate_uuid7()},
        ):
            with self.subTest(fields=tuple(sorted(change))):
                with self.assertRaises(ValidationError):
                    ProjectionOutboxEvent(**base, **change).save()

    def test_payload_and_cursor_identity_are_immutable_through_model_save(self):
        event = self.enqueue()
        event.payload = {'revision_uid': str(generate_uuid7())}
        with self.assertRaises(ValidationError):
            event.save()

        cursor = event.cursor
        cursor.target = ProjectionTarget.NEO4J
        with self.assertRaises(ValidationError):
            cursor.save()

        cursor = ProjectionAggregateCursor.objects.get(pk=cursor.pk)
        cursor.id += 10_000
        with self.assertRaises(ValidationError):
            cursor.save()

    def test_enqueue_rejects_unsaved_or_in_memory_mutated_project_identity(self):
        unsaved = Project(name='Unsaved project', owner=self.owner)
        with transaction.atomic():
            with self.assertRaises(ProjectionEnqueueValidationError):
                enqueue_projection_event(**self.enqueue_values(project=unsaved))

        original_uid = self.project.uid
        self.project.uid = generate_uuid7()
        try:
            with transaction.atomic():
                with self.assertRaises(ProjectionEnqueueValidationError):
                    enqueue_projection_event(**self.enqueue_values())
        finally:
            self.project.uid = original_uid

        self.assertFalse(ProjectionAggregateCursor.objects.exists())

    def test_project_delete_is_protected_and_requeue_actor_is_set_null(self):
        event = self.enqueue()
        ProjectionOutboxEvent.objects.filter(pk=event.pk).update(
            last_requeued_by=self.actor,
        )
        actor_pk = self.actor.pk
        User.objects.get(pk=actor_pk).delete()
        event.refresh_from_db()

        self.assertIsNone(event.last_requeued_by)
        with self.assertRaises(ProtectedError):
            self.project.delete()

    def test_enqueue_uses_no_on_commit_callback_or_network_socket(self):
        values = self.enqueue_values()
        with mock.patch.object(
            transaction,
            'on_commit',
            side_effect=AssertionError('on_commit must remain unused'),
        ), mock.patch.object(
            socket,
            'socket',
            side_effect=AssertionError('network socket must remain unused'),
        ):
            with transaction.atomic():
                event = enqueue_projection_event(**values)

        self.assertTrue(ProjectionOutboxEvent.objects.filter(pk=event.pk).exists())

    def test_max_attempts_accepts_only_integer_range_without_sequence_gap(self):
        aggregate_uid = generate_uuid7()
        first = self.enqueue(aggregate_uid=aggregate_uid, max_attempts=1)
        second = self.enqueue(aggregate_uid=aggregate_uid, max_attempts=32)

        for invalid in (0, 33, True, 1.5):
            with self.subTest(max_attempts=invalid):
                with self.assertRaises(ProjectionEnqueueValidationError):
                    self.enqueue(aggregate_uid=aggregate_uid, max_attempts=invalid)

        first.cursor.refresh_from_db()
        self.assertEqual((first.sequence, second.sequence), (1, 2))
        self.assertEqual(first.cursor.next_sequence, 3)


class ProjectionOutboxDatabaseConstraintTests(_ProjectionDataMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        with transaction.atomic():
            cls.event = enqueue_projection_event(
                project=cls.project,
                target=ProjectionTarget.QDRANT,
                aggregate_type='artifact.revision',
                aggregate_uid=generate_uuid7(),
                causation_uid=generate_uuid7(),
                event_type='artifact.upsert',
                schema_version='artifact-projection/1.0',
                payload={'revision_uid': str(generate_uuid7())},
            )

    def assert_update_rejected(self, model, pk, **updates):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                model.objects.filter(pk=pk).update(**updates)

    def test_cursor_database_constraints_cover_target_identifier_and_sequence(self):
        cursor = self.event.cursor
        self.assert_update_rejected(
            ProjectionAggregateCursor,
            cursor.pk,
            target='unsupported',
        )
        self.assert_update_rejected(
            ProjectionAggregateCursor,
            cursor.pk,
            aggregate_type='Uppercase',
        )
        self.assert_update_rejected(
            ProjectionAggregateCursor,
            cursor.pk,
            next_sequence=0,
        )
        self.assert_update_rejected(
            ProjectionAggregateCursor,
            cursor.pk,
            last_completed_sequence=cursor.next_sequence,
        )

    def test_cursor_database_enforces_unique_aggregate_identity(self):
        cursor = self.event.cursor
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ProjectionAggregateCursor.objects.create(
                    project=cursor.project,
                    target=cursor.target,
                    aggregate_type=cursor.aggregate_type,
                    aggregate_uid=cursor.aggregate_uid,
                )

    def test_event_database_constraints_cover_identifiers_schema_and_status(self):
        for updates in (
            {'event_type': 'Uppercase'},
            {'schema_version': 'artifact-projection/1'},
            {'status': 'unsupported'},
            {'last_error_code': ''},
            {'last_error_code': 'UPPERCASE'},
            {'last_requeue_reason_code': 'invalid/code'},
        ):
            with self.subTest(field=next(iter(updates))):
                self.assert_update_rejected(
                    ProjectionOutboxEvent,
                    self.event.pk,
                    **updates,
                )

    def test_event_database_constraints_cover_digests_attempts_and_sequence(self):
        for updates in (
            {'payload_hash': 'A' * 64},
            {'idempotency_key': 'a' * 63},
            {'last_error_digest': 'b' * 63},
            {'sequence': 0},
            {'max_attempts': 0},
            {'max_attempts': 33},
            {'attempts': self.event.max_attempts + 1},
        ):
            with self.subTest(field=next(iter(updates))):
                self.assert_update_rejected(
                    ProjectionOutboxEvent,
                    self.event.pk,
                    **updates,
                )

    def test_event_database_enforces_unique_sequence_and_idempotency_key(self):
        second = self.enqueue(
            aggregate_uid=self.event.cursor.aggregate_uid,
            causation_uid=generate_uuid7(),
        )

        self.assert_update_rejected(
            ProjectionOutboxEvent,
            second.pk,
            sequence=self.event.sequence,
        )
        self.assert_update_rejected(
            ProjectionOutboxEvent,
            second.pk,
            idempotency_key=self.event.idempotency_key,
        )


class ProjectionOutboxTransactionTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='wp102-outbox-tx-owner')
        self.project = Project.objects.create(
            name='WP-102 Outbox Transaction Project',
            owner=self.owner,
        )

    def values(self):
        return {
            'project': self.project,
            'target': ProjectionTarget.OBJECT_STORAGE,
            'aggregate_type': 'artifact.revision',
            'aggregate_uid': generate_uuid7(),
            'causation_uid': generate_uuid7(),
            'event_type': 'artifact.sidecar',
            'schema_version': 'artifact-sidecar/1.0',
            'payload': {'artifact_uid': str(generate_uuid7())},
        }

    def test_enqueue_requires_a_caller_owned_outer_atomic_block(self):
        with self.assertRaises(ProjectionTransactionRequiredError):
            enqueue_projection_event(**self.values())

        self.assertFalse(ProjectionAggregateCursor.objects.exists())
        self.assertFalse(ProjectionOutboxEvent.objects.exists())

    def test_outer_rollback_removes_business_write_cursor_event_and_increment(self):
        values = self.values()

        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                ProjectEnvironment.objects.create(
                    project=self.project,
                    name='WP-102 rollback marker',
                    base_url='https://example.invalid',
                    variables={},
                )
                enqueue_projection_event(**values)
                raise RuntimeError('rollback marker')

        self.assertFalse(
            ProjectEnvironment.objects.filter(name='WP-102 rollback marker').exists()
        )
        self.assertFalse(ProjectionAggregateCursor.objects.exists())
        self.assertFalse(ProjectionOutboxEvent.objects.exists())


class ProjectionOutboxSurfaceTests(SimpleTestCase):
    def test_outbox_has_no_business_api_serializer_or_admin_registration(self):
        from django.contrib import admin

        self.assertNotIn(ProjectionAggregateCursor, admin.site._registry)
        self.assertNotIn(ProjectionOutboxEvent, admin.site._registry)
        with self.assertRaises(Resolver404):
            resolve('/api/knowledge/outbox/')
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module('apps.knowledge.serializers')


class ProjectionOutboxMigrationDefinitionTests(SimpleTestCase):
    def test_initial_migration_only_creates_cursor_and_event_schema(self):
        module = importlib.import_module('apps.knowledge.migrations.0001_initial')
        migration = module.Migration('0001_initial', 'knowledge')
        create_operations = [
            operation
            for operation in migration.operations
            if isinstance(operation, migrations.CreateModel)
        ]

        self.assertTrue(migration.initial)
        self.assertEqual(
            set(migration.dependencies),
            {
                ('projects', '0005_project_uid_constraints'),
                migrations.swappable_dependency(settings.AUTH_USER_MODEL),
            },
        )
        self.assertEqual(
            {operation.name for operation in create_operations},
            {'ProjectionAggregateCursor', 'ProjectionOutboxEvent'},
        )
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


class ProjectionOutboxMigrationTests(TransactionTestCase):
    migrate_from = [
        ('knowledge', None),
        ('projects', '0005_project_uid_constraints'),
    ]
    migrate_to = [
        ('knowledge', '0001_initial'),
        ('projects', '0005_project_uid_constraints'),
    ]

    @staticmethod
    def _migrate(targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor = MigrationExecutor(connection)
        state_targets = [target for target in targets if target[1] is not None]
        return executor.loader.project_state(state_targets).apps

    def test_forward_constraints_and_reverse_drop_both_tables(self):
        initial_executor = MigrationExecutor(connection)
        latest_targets = initial_executor.loader.graph.leaf_nodes()

        try:
            old_apps = self._migrate(self.migrate_from)
            with self.assertRaises(LookupError):
                old_apps.get_model('knowledge', 'ProjectionAggregateCursor')
            self.assertNotIn(
                'projection_aggregate_cursors',
                connection.introspection.table_names(),
            )

            migrated_apps = self._migrate(self.migrate_to)
            UserModel = migrated_apps.get_model('users', 'User')
            ProjectModel = migrated_apps.get_model('projects', 'Project')
            CursorModel = migrated_apps.get_model(
                'knowledge',
                'ProjectionAggregateCursor',
            )
            EventModel = migrated_apps.get_model('knowledge', 'ProjectionOutboxEvent')

            owner = UserModel.objects.create(username='wp102-outbox-migration-owner')
            project = ProjectModel.objects.create(
                name='WP-102 Outbox Migration Project',
                owner_id=owner.pk,
            )
            cursor = CursorModel.objects.create(
                project_id=project.pk,
                target='qdrant',
                aggregate_type='artifact.revision',
                aggregate_uid=generate_uuid7(),
            )
            event = EventModel.objects.create(
                cursor_id=cursor.pk,
                causation_uid=generate_uuid7(),
                event_type='artifact.upsert',
                schema_version='artifact-projection/1.0',
                payload={'revision_uid': str(generate_uuid7())},
                payload_hash='a' * 64,
                idempotency_key='b' * 64,
                sequence=1,
            )

            self.assertEqual(event.uid.version, 7)
            self.assertEqual(event.status, 'pending')
            self.assertEqual(cursor.next_sequence, 1)
            self.assertIn(
                'projection_aggregate_cursors',
                connection.introspection.table_names(),
            )
            self.assertIn(
                'projection_outbox_events',
                connection.introspection.table_names(),
            )

            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    EventModel.objects.filter(pk=event.pk).update(payload_hash='A' * 64)
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    CursorModel.objects.filter(pk=cursor.pk).update(next_sequence=0)

            reversed_apps = self._migrate(self.migrate_from)
            with self.assertRaises(LookupError):
                reversed_apps.get_model('knowledge', 'ProjectionOutboxEvent')
            self.assertNotIn(
                'projection_aggregate_cursors',
                connection.introspection.table_names(),
            )
            self.assertNotIn(
                'projection_outbox_events',
                connection.introspection.table_names(),
            )
        finally:
            self._migrate(latest_targets)
