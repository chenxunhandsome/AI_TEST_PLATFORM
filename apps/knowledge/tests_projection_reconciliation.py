from __future__ import annotations

import socket
import uuid
from dataclasses import FrozenInstanceError, fields
from datetime import datetime, timedelta
from unittest import mock

from django.db import transaction
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.knowledge.models import (
    ProjectionAggregateCursor,
    ProjectionOutboxEvent,
    ProjectionOutboxStatus,
    ProjectionTarget,
)
from apps.knowledge.projections.dispatcher import claim_projection_events
from apps.knowledge.projections.outbox import (
    ProjectionTransactionRequiredError,
    enqueue_projection_event,
)
from apps.knowledge.projections.reconciliation import (
    ProjectionCheckContext,
    ProjectionDrift,
    ProjectionDriftType,
    ProjectionReconcilerExecutionError,
    ProjectionReconcilerNotRegisteredError,
    ProjectionReconcilerRegistrationError,
    ProjectionReconcilerRegistry,
    ProjectionReconciliationValidationError,
    ProjectionRepairConflictError,
    ProjectionRepairPlan,
    check_projection_drift,
    repair_projection_drift,
)
from apps.knowledge.projections.registry import ProjectionHandlerRegistry
from apps.projects.models import Project
from apps.users.models import User


CANONICAL_PROJECT_UID = uuid.UUID('01890f9e-4c7b-7cc2-98c4-dc0c0c07398f')
CANONICAL_AGGREGATE_UID = uuid.UUID('01890f9e-4c7c-7cc2-98c4-dc0c0c07398f')


class FakeReconciler:
    def __init__(
        self,
        *,
        drift_type=ProjectionDriftType.MISSING,
        checked_at=None,
    ):
        self.drift_type = drift_type
        self.checked_at = checked_at or timezone.now()
        self.check_failure = None
        self.plan_failure = None
        self.invalid_check_result = None
        self.invalid_plan_result = None
        self.identity_change = {}
        self.plan_variant = 'default'
        self.check_calls: list[ProjectionCheckContext] = []
        self.plan_calls: list[ProjectionDrift] = []

    def check(self, context: ProjectionCheckContext) -> ProjectionDrift:
        self.check_calls.append(context)
        if self.check_failure is not None:
            raise self.check_failure
        if self.invalid_check_result is not None:
            return self.invalid_check_result
        values = {
            'project_uid': context.project_uid,
            'target': context.target,
            'aggregate_type': context.aggregate_type,
            'aggregate_uid': context.aggregate_uid,
            'drift_type': self.drift_type,
            'expected_hash': 'a' * 64,
            'expected_offset': 7,
            'actual_hash': 'b' * 64,
            'actual_offset': 3,
            'checked_at': self.checked_at,
            'repair_event_uid': None,
        }
        values.update(self.identity_change)
        return ProjectionDrift(**values)

    def plan_repair(self, drift: ProjectionDrift) -> ProjectionRepairPlan:
        self.plan_calls.append(drift)
        if self.plan_failure is not None:
            raise self.plan_failure
        if self.invalid_plan_result is not None:
            return self.invalid_plan_result
        return ProjectionRepairPlan(
            event_type='artifact.reconcile',
            schema_version='artifact-reconciliation/1.0',
            payload={
                'aggregate_uid': str(drift.aggregate_uid),
                'drift_type': drift.drift_type,
                'expected_hash': drift.expected_hash,
                'actual_hash': drift.actual_hash,
                'plan_variant': self.plan_variant,
            },
        )


class ProjectionReconciliationContractTests(SimpleTestCase):
    def drift_values(self, **overrides):
        values = {
            'project_uid': CANONICAL_PROJECT_UID,
            'target': ProjectionTarget.QDRANT,
            'aggregate_type': 'artifact.revision',
            'aggregate_uid': CANONICAL_AGGREGATE_UID,
            'drift_type': ProjectionDriftType.MISSING,
            'expected_hash': 'a' * 64,
            'expected_offset': 7,
            'actual_hash': None,
            'actual_offset': None,
            'checked_at': timezone.now(),
            'repair_event_uid': None,
        }
        values.update(overrides)
        return values

    def registry(self, reconciler=None):
        registry = ProjectionReconcilerRegistry()
        registry.register(
            target=ProjectionTarget.QDRANT,
            aggregate_type='artifact.revision',
            reconciler=reconciler or FakeReconciler(),
        )
        return registry

    def test_projection_drift_is_frozen_slotted_and_has_only_safe_fixed_fields(self):
        drift = ProjectionDrift(**self.drift_values())
        actual_fields = {field.name for field in fields(ProjectionDrift)}

        self.assertEqual(
            actual_fields,
            {
                'project_uid',
                'target',
                'aggregate_type',
                'aggregate_uid',
                'drift_type',
                'expected_hash',
                'expected_offset',
                'actual_hash',
                'actual_offset',
                'checked_at',
                'repair_event_uid',
            },
        )
        self.assertFalse(hasattr(drift, '__dict__'))
        self.assertIsNone(drift.repair_event_uid)
        self.assertEqual(drift.drift_type, 'missing')
        self.assertTrue(timezone.is_aware(drift.checked_at))
        with self.assertRaises(FrozenInstanceError):
            drift.drift_type = 'none'

    def test_all_closed_drift_types_are_accepted(self):
        expected = {
            'missing',
            'unexpected',
            'hash_mismatch',
            'offset_mismatch',
            'stale',
            'none',
        }

        self.assertEqual({item.value for item in ProjectionDriftType}, expected)
        for drift_type in ProjectionDriftType:
            with self.subTest(drift_type=drift_type.value):
                drift = ProjectionDrift(
                    **self.drift_values(drift_type=drift_type)
                )
                self.assertEqual(drift.drift_type, drift_type.value)

    def test_drift_rejects_invalid_identity_hash_offset_time_and_repair_uid(self):
        invalid_changes = (
            {'project_uid': uuid.uuid4()},
            {'target': 'unsupported'},
            {'aggregate_type': 'Uppercase'},
            {'aggregate_uid': uuid.uuid4()},
            {'drift_type': 'unsupported'},
            {'expected_hash': 'A' * 64},
            {'actual_hash': 'a' * 63},
            {'expected_offset': -1},
            {'actual_offset': True},
            {'checked_at': datetime.now()},
            {'repair_event_uid': uuid.uuid4()},
        )

        for change in invalid_changes:
            with self.subTest(field=next(iter(change))):
                with self.assertRaises(ProjectionReconciliationValidationError):
                    ProjectionDrift(**self.drift_values(**change))

    def test_validation_errors_do_not_echo_invalid_input(self):
        marker = 'wp102-reconciliation-invalid-marker'

        with self.assertRaises(ProjectionReconciliationValidationError) as caught:
            ProjectionDrift(**self.drift_values(target=marker))

        self.assertNotIn(marker, str(caught.exception))

    def test_repair_plan_is_frozen_detached_and_canonical_payload_validated(self):
        source_payload = {'drift_type': 'missing', 'token_count': 3}
        plan = ProjectionRepairPlan(
            event_type='artifact.reconcile',
            schema_version='artifact-reconciliation/1.0',
            payload=source_payload,
        )
        source_payload['mutated_after_plan'] = True

        self.assertNotIn('mutated_after_plan', plan.payload)
        self.assertEqual(plan.max_attempts, 8)
        with self.assertRaises(FrozenInstanceError):
            plan.event_type = 'artifact.changed'

    def test_repair_plan_rejects_invalid_schema_attempts_and_sensitive_payload(self):
        prohibited_key = ''.join(('Pass', 'Word'))
        obvious_value = ''.join(('Bear', 'er ', 'x'))
        invalid_plans = (
            {'event_type': 'Uppercase'},
            {'schema_version': 'artifact-reconciliation/1'},
            {'max_attempts': 0},
            {'max_attempts': True},
            {'payload': {prohibited_key: 'reference-marker'}},
            {'payload': {'description': obvious_value}},
        )
        baseline = {
            'event_type': 'artifact.reconcile',
            'schema_version': 'artifact-reconciliation/1.0',
            'payload': {'drift_type': 'missing'},
        }

        for change in invalid_plans:
            values = dict(baseline)
            values.update(change)
            with self.subTest(field=next(iter(change))):
                with self.assertRaises(ProjectionReconciliationValidationError) as caught:
                    ProjectionRepairPlan(**values)
                self.assertNotIn(obvious_value, str(caught.exception))
                self.assertNotIn(prohibited_key, str(caught.exception))

    def test_registry_is_explicit_exact_and_rejects_duplicates_or_invalid_entries(self):
        reconciler = FakeReconciler()
        registry = self.registry(reconciler)

        self.assertEqual(len(registry), 1)
        self.assertIs(
            registry.require(
                target=ProjectionTarget.QDRANT,
                aggregate_type='artifact.revision',
            ),
            reconciler,
        )
        self.assertIsNone(
            registry.resolve(
                target=ProjectionTarget.NEO4J,
                aggregate_type='artifact.revision',
            )
        )
        with self.assertRaises(ProjectionReconcilerRegistrationError):
            registry.register(
                target=ProjectionTarget.QDRANT,
                aggregate_type='artifact.revision',
                reconciler=reconciler,
            )

        invalid_entries = (
            {'target': 'unsupported'},
            {'aggregate_type': 'Uppercase'},
            {'reconciler': object()},
        )
        for change in invalid_entries:
            values = {
                'target': ProjectionTarget.QDRANT,
                'aggregate_type': 'artifact.other',
                'reconciler': FakeReconciler(),
            }
            values.update(change)
            with self.subTest(field=next(iter(change))):
                with self.assertRaises(ProjectionReconcilerRegistrationError):
                    registry.register(**values)

    def test_missing_registry_entry_error_does_not_echo_lookup_input(self):
        registry = ProjectionReconcilerRegistry()
        marker = 'wp102-missing-reconciler-marker'

        with self.assertRaises(ProjectionReconcilerNotRegisteredError) as caught:
            registry.require(
                target=ProjectionTarget.QDRANT,
                aggregate_type=marker,
            )

        self.assertNotIn(marker, str(caught.exception))

    def test_check_is_database_free_and_returns_each_fake_drift_type(self):
        for drift_type in ProjectionDriftType:
            reconciler = FakeReconciler(drift_type=drift_type)
            with self.subTest(drift_type=drift_type.value):
                drift = check_projection_drift(
                    registry=self.registry(reconciler),
                    project_uid=CANONICAL_PROJECT_UID,
                    target=ProjectionTarget.QDRANT,
                    aggregate_type='artifact.revision',
                    aggregate_uid=CANONICAL_AGGREGATE_UID,
                )

                self.assertEqual(drift.drift_type, drift_type.value)
                self.assertIsNone(drift.repair_event_uid)
                self.assertEqual(len(reconciler.check_calls), 1)

    def test_check_rejects_mismatched_or_invalid_reconciler_result(self):
        mismatched = FakeReconciler()
        mismatched.identity_change = {'aggregate_uid': generate_uuid7()}
        invalid = FakeReconciler()
        invalid.invalid_check_result = object()

        for reconciler in (mismatched, invalid):
            with self.subTest(result_type=type(reconciler.invalid_check_result).__name__):
                with self.assertRaises(ProjectionReconcilerExecutionError):
                    check_projection_drift(
                        registry=self.registry(reconciler),
                        project_uid=CANONICAL_PROJECT_UID,
                        target=ProjectionTarget.QDRANT,
                        aggregate_type='artifact.revision',
                        aggregate_uid=CANONICAL_AGGREGATE_UID,
                    )

    def test_check_failure_has_fixed_error_and_uses_no_network_or_logging(self):
        marker = 'wp102-check-provider-marker'
        reconciler = FakeReconciler()
        reconciler.check_failure = RuntimeError(marker)

        with mock.patch.object(
            socket,
            'socket',
            side_effect=AssertionError('network socket must remain unused'),
        ), self.assertNoLogs(level='WARNING'):
            with self.assertRaises(ProjectionReconcilerExecutionError) as caught:
                check_projection_drift(
                    registry=self.registry(reconciler),
                    project_uid=CANONICAL_PROJECT_UID,
                    target=ProjectionTarget.QDRANT,
                    aggregate_type='artifact.revision',
                    aggregate_uid=CANONICAL_AGGREGATE_UID,
                )

        self.assertNotIn(marker, str(caught.exception))


class ProjectionReconciliationRepairTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='wp102-reconcile-owner')
        self.project = Project.objects.create(
            name='WP-102 Reconciliation Project',
            owner=self.owner,
        )
        self.aggregate_uid = generate_uuid7()
        self.checked_at = timezone.now()
        self.reconciler = FakeReconciler(checked_at=self.checked_at)
        self.registry = ProjectionReconcilerRegistry()
        self.registry.register(
            target=ProjectionTarget.QDRANT,
            aggregate_type='artifact.revision',
            reconciler=self.reconciler,
        )
        self.drift = check_projection_drift(
            registry=self.registry,
            project_uid=self.project.uid,
            target=ProjectionTarget.QDRANT,
            aggregate_type='artifact.revision',
            aggregate_uid=self.aggregate_uid,
        )

    def repair_values(self, **overrides):
        values = {
            'registry': self.registry,
            'project': self.project,
            'target': ProjectionTarget.QDRANT,
            'aggregate_type': 'artifact.revision',
            'aggregate_uid': self.aggregate_uid,
            'drift': self.drift,
        }
        values.update(overrides)
        return values

    def repair(self, **overrides):
        with transaction.atomic():
            return repair_projection_drift(**self.repair_values(**overrides))

    def test_repair_requires_caller_transaction_and_leaves_no_event(self):
        with self.assertRaises(ProjectionTransactionRequiredError):
            repair_projection_drift(**self.repair_values())

        self.assertFalse(ProjectionAggregateCursor.objects.exists())
        self.assertFalse(ProjectionOutboxEvent.objects.exists())
        self.assertEqual(self.reconciler.plan_calls, [])

    def test_repair_generates_new_causation_and_enqueues_head_ordered_event(self):
        event_uid = self.repair()
        event = ProjectionOutboxEvent.objects.get(pk=event_uid)

        self.assertIsInstance(event_uid, uuid.UUID)
        self.assertEqual(event_uid.version, 7)
        self.assertEqual(event.uid, event_uid)
        self.assertEqual(event.causation_uid.version, 7)
        self.assertEqual(event.cursor.project, self.project)
        self.assertEqual(event.cursor.target, ProjectionTarget.QDRANT)
        self.assertEqual(event.cursor.aggregate_type, 'artifact.revision')
        self.assertEqual(event.cursor.aggregate_uid, self.aggregate_uid)
        self.assertEqual(event.event_type, 'artifact.reconcile')
        self.assertEqual(event.schema_version, 'artifact-reconciliation/1.0')
        self.assertEqual(event.sequence, 1)
        self.assertEqual(event.status, ProjectionOutboxStatus.PENDING)
        self.assertIsNone(self.drift.repair_event_uid)

    def test_same_repair_causation_is_idempotent_without_sequence_consumption(self):
        causation_uid = generate_uuid7()
        first = self.repair(causation_uid=causation_uid)
        second = self.repair(causation_uid=causation_uid)
        cursor = ProjectionAggregateCursor.objects.get(
            project=self.project,
            target=ProjectionTarget.QDRANT,
            aggregate_type='artifact.revision',
            aggregate_uid=self.aggregate_uid,
        )

        self.assertEqual(second, first)
        self.assertEqual(ProjectionOutboxEvent.objects.count(), 1)
        self.assertEqual(cursor.next_sequence, 2)

    def test_separate_repair_requests_get_new_causations_and_contiguous_sequences(self):
        first_uid = self.repair()
        second_uid = self.repair()
        events = list(ProjectionOutboxEvent.objects.order_by('sequence'))

        self.assertNotEqual(events[0].causation_uid, events[1].causation_uid)
        self.assertNotEqual(first_uid, second_uid)
        self.assertEqual([event.sequence for event in events], [1, 2])

    def test_reusing_causation_with_changed_plan_fails_without_new_sequence(self):
        causation_uid = generate_uuid7()
        self.repair(causation_uid=causation_uid)
        self.reconciler.plan_variant = 'changed'

        with self.assertRaises(ProjectionRepairConflictError):
            self.repair(causation_uid=causation_uid)

        cursor = ProjectionAggregateCursor.objects.get(
            project=self.project,
            target=ProjectionTarget.QDRANT,
            aggregate_type='artifact.revision',
            aggregate_uid=self.aggregate_uid,
        )
        self.assertEqual(ProjectionOutboxEvent.objects.count(), 1)
        self.assertEqual(cursor.next_sequence, 2)

    def test_repair_rejects_none_mismatch_repaired_and_invalid_causation(self):
        no_drift = ProjectionDrift(
            **{
                **self.drift_values_from_current(),
                'drift_type': ProjectionDriftType.NONE,
            }
        )
        mismatched = ProjectionDrift(
            **{
                **self.drift_values_from_current(),
                'aggregate_uid': generate_uuid7(),
            }
        )
        already_repaired = ProjectionDrift(
            **{
                **self.drift_values_from_current(),
                'repair_event_uid': generate_uuid7(),
            }
        )

        invalid_calls = (
            {'drift': no_drift},
            {'drift': mismatched},
            {'drift': already_repaired},
            {'causation_uid': uuid.uuid4()},
            {'causation_uid': str(generate_uuid7()).upper()},
        )
        for values in invalid_calls:
            with self.subTest(fields=tuple(values)):
                with self.assertRaises(ProjectionReconciliationValidationError):
                    self.repair(**values)

        self.assertFalse(ProjectionOutboxEvent.objects.exists())

    def drift_values_from_current(self):
        return {
            'project_uid': self.drift.project_uid,
            'target': self.drift.target,
            'aggregate_type': self.drift.aggregate_type,
            'aggregate_uid': self.drift.aggregate_uid,
            'drift_type': self.drift.drift_type,
            'expected_hash': self.drift.expected_hash,
            'expected_offset': self.drift.expected_offset,
            'actual_hash': self.drift.actual_hash,
            'actual_offset': self.drift.actual_offset,
            'checked_at': self.drift.checked_at,
            'repair_event_uid': self.drift.repair_event_uid,
        }

    def test_repair_plan_failure_or_invalid_result_has_fixed_error_and_no_event(self):
        marker = 'wp102-plan-provider-marker'
        failures = (
            RuntimeError(marker),
            None,
        )
        for failure in failures:
            self.reconciler.plan_failure = failure
            self.reconciler.invalid_plan_result = object() if failure is None else None
            with self.subTest(failure_type=type(failure).__name__):
                with self.assertNoLogs(level='WARNING'):
                    with self.assertRaises(ProjectionReconcilerExecutionError) as caught:
                        self.repair()
                self.assertNotIn(marker, str(caught.exception))

        self.assertFalse(ProjectionAggregateCursor.objects.exists())
        self.assertFalse(ProjectionOutboxEvent.objects.exists())

    def test_outer_rollback_removes_repair_cursor_and_event(self):
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                repair_projection_drift(**self.repair_values())
                raise RuntimeError('rollback marker')

        self.assertFalse(ProjectionAggregateCursor.objects.exists())
        self.assertFalse(ProjectionOutboxEvent.objects.exists())

    def test_repair_uses_no_socket_on_commit_or_implicit_handler_registration(self):
        with mock.patch.object(
            socket,
            'socket',
            side_effect=AssertionError('network socket must remain unused'),
        ), mock.patch.object(
            transaction,
            'on_commit',
            side_effect=AssertionError('on_commit must remain unused'),
        ):
            event_uid = self.repair()

        event = ProjectionOutboxEvent.objects.get(pk=event_uid)
        self.assertEqual(event.status, ProjectionOutboxStatus.PENDING)
        self.assertEqual(
            claim_projection_events(
                registry=ProjectionHandlerRegistry(),
                worker_id='wp102-reconcile-worker',
                now=timezone.now() + timedelta(minutes=1),
            ),
            (),
        )
        event.refresh_from_db()
        self.assertEqual(event.status, ProjectionOutboxStatus.PENDING)

    def test_repair_stays_behind_an_existing_uncompleted_aggregate_head(self):
        with transaction.atomic():
            first = enqueue_projection_event(
                project=self.project,
                target=ProjectionTarget.QDRANT,
                aggregate_type='artifact.revision',
                aggregate_uid=self.aggregate_uid,
                causation_uid=generate_uuid7(),
                event_type='artifact.upsert',
                schema_version='artifact-projection/1.0',
                payload={'revision_uid': str(generate_uuid7())},
            )
        event_uid = self.repair()
        repair_event = ProjectionOutboxEvent.objects.get(pk=event_uid)

        self.assertEqual(first.sequence, 1)
        self.assertEqual(repair_event.sequence, 2)
        handler_registry = ProjectionHandlerRegistry()
        self.assertEqual(
            claim_projection_events(
                registry=handler_registry,
                worker_id='wp102-reconcile-worker',
                now=timezone.now() + timedelta(minutes=1),
            ),
            (),
        )
