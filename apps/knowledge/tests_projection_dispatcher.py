from __future__ import annotations

import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest import mock, skipUnless

from django.db import close_old_connections, connection, transaction
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.knowledge.models import (
    ProjectionOutboxEvent,
    ProjectionOutboxStatus,
    ProjectionTarget,
)
from apps.knowledge.projections.dispatcher import (
    PermanentProjectionError,
    ProjectionDatabaseCapabilityError,
    ProjectionDispatchValidationError,
    ProjectionDispatcherConfig,
    ProjectionLeaseRejectedError,
    ProjectionStateTransitionError,
    RetryableProjectionError,
    ack_projection_event,
    claim_projection_events,
    compute_projection_error_digest,
    dead_letter_projection_event,
    dispatch_projection_batch,
    projection_retry_delay_seconds,
    reap_expired_projection_leases,
    requeue_dead_letter_event,
    retry_projection_event,
    _claim_lock,
)
from apps.knowledge.projections.outbox import enqueue_projection_event
from apps.knowledge.projections.registry import (
    ProjectionEventEnvelope,
    ProjectionHandlerNotRegisteredError,
    ProjectionHandlerRegistrationError,
    ProjectionHandlerRegistry,
)
from apps.projects.models import Project
from apps.users.models import User


class RecordingHandler:
    def __init__(self, failure=None, *, idempotent=False):
        self.failure = failure
        self.idempotent = idempotent
        self.calls: list[ProjectionEventEnvelope] = []
        self.atomic_states: list[bool] = []
        self.effects: set[str] = set()

    def handle(self, event: ProjectionEventEnvelope) -> None:
        self.atomic_states.append(transaction.get_connection().in_atomic_block)
        self.calls.append(event)
        if self.idempotent:
            self.effects.add(event.idempotency_key)
        if self.failure is not None:
            error = self.failure() if callable(self.failure) else self.failure
            raise error


class MutatingHandler(RecordingHandler):
    def handle(self, event: ProjectionEventEnvelope) -> None:
        super().handle(event)
        if isinstance(event.payload, dict):
            event.payload['mutated_by_handler'] = True


class ProjectionHandlerRegistryTests(SimpleTestCase):
    def test_registry_is_explicit_exact_and_has_no_implicit_handlers(self):
        registry = ProjectionHandlerRegistry()
        handler = RecordingHandler()

        self.assertEqual(len(registry), 0)
        key = registry.register(
            target=ProjectionTarget.QDRANT,
            event_type='artifact.upsert',
            schema_version='artifact-projection/1.0',
            handler=handler,
        )

        self.assertEqual(len(registry), 1)
        self.assertEqual(registry.keys, (key,))
        self.assertIs(
            registry.require(
                target=ProjectionTarget.QDRANT,
                event_type='artifact.upsert',
                schema_version='artifact-projection/1.0',
            ),
            handler,
        )
        self.assertIsNone(
            registry.resolve(
                target=ProjectionTarget.NEO4J,
                event_type='artifact.upsert',
                schema_version='artifact-projection/1.0',
            )
        )

    def test_duplicate_invalid_key_and_invalid_handler_fail_closed(self):
        registry = ProjectionHandlerRegistry()
        handler = RecordingHandler()
        registration = {
            'target': ProjectionTarget.QDRANT,
            'event_type': 'artifact.upsert',
            'schema_version': 'artifact-projection/1.0',
            'handler': handler,
        }
        registry.register(**registration)

        with self.assertRaises(ProjectionHandlerRegistrationError):
            registry.register(**registration)

        invalid_values = (
            {'target': 'unsupported'},
            {'event_type': 'Uppercase'},
            {'schema_version': 'artifact-projection/1'},
            {'schema_version': ('a' * 55) + '/1234.5678'},
            {'handler': object()},
        )
        for change in invalid_values:
            values = dict(registration)
            values.update(change)
            values['event_type'] = values.get('event_type', 'artifact.upsert') + '.other'
            with self.subTest(field=next(iter(change))):
                with self.assertRaises(ProjectionHandlerRegistrationError):
                    registry.register(**values)

    def test_missing_handler_error_does_not_echo_lookup_input(self):
        registry = ProjectionHandlerRegistry()
        marker = 'wp102-unregistered-marker'

        with self.assertRaises(ProjectionHandlerNotRegisteredError) as caught:
            registry.require(
                target=ProjectionTarget.QDRANT,
                event_type=marker,
                schema_version='artifact-projection/1.0',
            )

        self.assertNotIn(marker, str(caught.exception))

    def test_dispatcher_config_and_retry_delay_validate_exact_types(self):
        invalid_configs = (
            {'batch_size': 0},
            {'batch_size': True},
            {'lease_seconds': 0},
            {'retry_base_seconds': 0},
            {'retry_base_seconds': 6, 'retry_max_seconds': 5},
        )
        for values in invalid_configs:
            with self.subTest(values=values):
                with self.assertRaises(ProjectionDispatchValidationError):
                    ProjectionDispatcherConfig(**values)

        event_uid = generate_uuid7()
        config = ProjectionDispatcherConfig()
        first = projection_retry_delay_seconds(
            event_uid=event_uid,
            attempts=3,
            config=config,
        )
        second = projection_retry_delay_seconds(
            event_uid=event_uid,
            attempts=3,
            config=config,
        )
        capped = projection_retry_delay_seconds(
            event_uid=event_uid,
            attempts=32,
            config=config,
        )

        self.assertEqual(first, second)
        self.assertGreaterEqual(first, 20)
        self.assertLessEqual(first, 24)
        self.assertEqual(capped, 300)

    def test_error_digest_is_stable_and_contains_no_raw_text(self):
        marker = 'wp102-error-digest-marker'
        error = RuntimeError(marker)
        first = compute_projection_error_digest(error)
        second = compute_projection_error_digest(error)

        self.assertEqual(first, second)
        self.assertRegex(first, r'^[0-9a-f]{64}$')
        self.assertNotIn(marker, first)


class ProjectionDispatcherTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='wp102-dispatch-owner')
        self.actor = User.objects.create_user(username='wp102-dispatch-actor')
        self.project = Project.objects.create(
            name='WP-102 Dispatcher Project',
            owner=self.owner,
        )
        self.now = timezone.now() + timedelta(minutes=5)
        self.config = ProjectionDispatcherConfig(
            batch_size=50,
            lease_seconds=60,
            retry_base_seconds=5,
            retry_max_seconds=300,
        )

    def registry(self, handler=None, **overrides):
        registry = ProjectionHandlerRegistry()
        values = {
            'target': ProjectionTarget.QDRANT,
            'event_type': 'artifact.upsert',
            'schema_version': 'artifact-projection/1.0',
            'handler': handler or RecordingHandler(),
        }
        values.update(overrides)
        registry.register(**values)
        return registry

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

    def claim(self, registry=None, **overrides):
        values = {
            'registry': registry if registry is not None else self.registry(),
            'worker_id': 'wp102-worker-1',
            'config': self.config,
            'now': self.now,
        }
        values.update(overrides)
        return claim_projection_events(**values)

    def test_claim_sets_processing_attempt_and_uuid4_lease_in_short_transaction(self):
        event = self.enqueue()

        claims = self.claim()
        event.refresh_from_db()

        self.assertEqual(len(claims), 1)
        claim = claims[0]
        self.assertEqual(claim.event.uid, event.uid)
        self.assertEqual(claim.event.attempt, 1)
        self.assertEqual(claim.lease_token.version, 4)
        self.assertEqual(
            claim.lease_expires_at,
            self.now + timedelta(seconds=self.config.lease_seconds),
        )
        self.assertEqual(event.status, ProjectionOutboxStatus.PROCESSING)
        self.assertEqual(event.attempts, 1)
        self.assertEqual(event.lease_owner, 'wp102-worker-1')
        self.assertEqual(event.lease_token, claim.lease_token)

    def test_claim_only_registered_ready_heads_and_leaves_others_pending(self):
        ready = self.enqueue()
        unregistered = self.enqueue(event_type='artifact.delete')
        future = self.enqueue()
        ProjectionOutboxEvent.objects.filter(pk=future.pk).update(
            status=ProjectionOutboxStatus.RETRY,
            next_retry_at=self.now + timedelta(seconds=1),
        )

        claims = self.claim()

        self.assertEqual([claim.event.uid for claim in claims], [ready.uid])
        unregistered.refresh_from_db()
        future.refresh_from_db()
        self.assertEqual(unregistered.status, ProjectionOutboxStatus.PENDING)
        self.assertEqual(future.status, ProjectionOutboxStatus.RETRY)
        self.assertEqual(unregistered.attempts, 0)
        self.assertEqual(future.attempts, 0)

    def test_processing_head_blocks_later_sequence_until_success_ack(self):
        aggregate_uid = generate_uuid7()
        first = self.enqueue(aggregate_uid=aggregate_uid)
        second = self.enqueue(aggregate_uid=aggregate_uid)
        registry = self.registry()

        first_claim = self.claim(registry=registry)[0]
        self.assertEqual(first_claim.event.uid, first.uid)
        self.assertEqual(self.claim(registry=registry), ())

        acked = ack_projection_event(
            event_uid=first.uid,
            lease_token=first_claim.lease_token,
            now=self.now + timedelta(seconds=1),
        )
        second_claim = self.claim(
            registry=registry,
            now=self.now + timedelta(seconds=1),
        )[0]
        ack_projection_event(
            event_uid=second.uid,
            lease_token=second_claim.lease_token,
            now=self.now + timedelta(seconds=2),
        )
        first.cursor.refresh_from_db()

        self.assertEqual(acked.status, ProjectionOutboxStatus.SUCCEEDED)
        self.assertEqual(second_claim.event.uid, second.uid)
        self.assertEqual(first.cursor.last_completed_sequence, 2)

    def test_claim_batch_limit_applies_across_independent_cursors(self):
        events = [self.enqueue() for _index in range(3)]

        claims = self.claim(limit=2)

        self.assertEqual(len(claims), 2)
        self.assertEqual(len({claim.event.uid for claim in claims}), 2)
        self.assertTrue(set(claim.event.uid for claim in claims).issubset({e.uid for e in events}))
        self.assertEqual(
            ProjectionOutboxEvent.objects.filter(
                status=ProjectionOutboxStatus.PENDING
            ).count(),
            1,
        )

    def test_empty_registry_claims_nothing_and_does_not_mutate_event(self):
        event = self.enqueue()

        claims = self.claim(registry=ProjectionHandlerRegistry())
        event.refresh_from_db()

        self.assertEqual(claims, ())
        self.assertEqual(event.status, ProjectionOutboxStatus.PENDING)
        self.assertEqual(event.attempts, 0)

    def test_claim_rejects_outer_transaction_invalid_worker_limit_and_time(self):
        event = self.enqueue()
        registry = self.registry()

        with transaction.atomic():
            with self.assertRaises(ProjectionDispatchValidationError):
                self.claim(registry=registry)

        invalid_calls = (
            {'worker_id': ''},
            {'worker_id': '   '},
            {'worker_id': 'line\nbreak'},
            {'worker_id': 'space marker'},
            {'limit': 0},
            {'limit': True},
            {'now': datetime.now()},
        )
        for values in invalid_calls:
            with self.subTest(fields=tuple(values)):
                with self.assertRaises(ProjectionDispatchValidationError):
                    self.claim(registry=registry, **values)

        event.refresh_from_db()
        self.assertEqual(event.status, ProjectionOutboxStatus.PENDING)

    def test_transition_operations_require_owned_transaction_boundaries(self):
        event = self.enqueue()
        claim = self.claim()[0]

        with transaction.atomic():
            with self.assertRaises(ProjectionDispatchValidationError):
                ack_projection_event(
                    event_uid=event.uid,
                    lease_token=claim.lease_token,
                    now=self.now + timedelta(seconds=1),
                )

        event.refresh_from_db()
        self.assertEqual(event.status, ProjectionOutboxStatus.PROCESSING)
        ack_projection_event(
            event_uid=event.uid,
            lease_token=claim.lease_token,
            now=self.now + timedelta(seconds=1),
        )

    def test_transition_rejects_noncanonical_uid_and_lease_token(self):
        event = self.enqueue()
        claim = self.claim()[0]

        invalid_inputs = (
            {
                'event_uid': str(event.uid).upper(),
                'lease_token': claim.lease_token,
            },
            {
                'event_uid': event.uid,
                'lease_token': generate_uuid7(),
            },
            {
                'event_uid': event.uid,
                'lease_token': str(claim.lease_token).upper(),
            },
        )
        for values in invalid_inputs:
            with self.subTest(fields=tuple(values)):
                with self.assertRaises(ProjectionDispatchValidationError):
                    ack_projection_event(
                        **values,
                        now=self.now + timedelta(seconds=1),
                    )

    def test_ack_rejects_wrong_expired_and_reused_lease_without_mutation(self):
        event = self.enqueue()
        claim = self.claim()[0]

        with self.assertRaises(ProjectionLeaseRejectedError):
            ack_projection_event(
                event_uid=event.uid,
                lease_token=uuid.uuid4(),
                now=self.now + timedelta(seconds=1),
            )
        with self.assertRaises(ProjectionLeaseRejectedError):
            ack_projection_event(
                event_uid=event.uid,
                lease_token=claim.lease_token,
                now=claim.lease_expires_at,
            )

        event.refresh_from_db()
        self.assertEqual(event.status, ProjectionOutboxStatus.PROCESSING)
        self.assertEqual(event.cursor.last_completed_sequence, 0)

    def test_success_ack_clears_lease_and_advances_cursor_once(self):
        event = self.enqueue()
        claim = self.claim()[0]
        completed_at = self.now + timedelta(seconds=1)

        acked = ack_projection_event(
            event_uid=event.uid,
            lease_token=claim.lease_token,
            now=completed_at,
        )
        acked.cursor.refresh_from_db()

        self.assertEqual(acked.status, ProjectionOutboxStatus.SUCCEEDED)
        self.assertEqual(acked.completed_at, completed_at)
        self.assertIsNone(acked.lease_owner)
        self.assertIsNone(acked.lease_token)
        self.assertIsNone(acked.lease_expires_at)
        self.assertEqual(acked.cursor.last_completed_sequence, 1)
        with self.assertRaises(ProjectionLeaseRejectedError):
            ack_projection_event(
                event_uid=event.uid,
                lease_token=claim.lease_token,
                now=completed_at,
            )

    def test_retry_records_safe_code_digest_and_deterministic_due_time(self):
        marker = 'wp102-retry-raw-marker'
        event = self.enqueue()
        claim = self.claim()[0]
        failed_at = self.now + timedelta(seconds=1)
        error = RuntimeError(marker)

        with self.assertNoLogs(level='WARNING'):
            retried = retry_projection_event(
                event_uid=event.uid,
                lease_token=claim.lease_token,
                error_code='temporary_failure',
                error=error,
                config=self.config,
                now=failed_at,
            )
        expected_delay = projection_retry_delay_seconds(
            event_uid=event.uid,
            attempts=1,
            config=self.config,
        )

        self.assertEqual(retried.status, ProjectionOutboxStatus.RETRY)
        self.assertEqual(retried.last_error_code, 'temporary_failure')
        self.assertEqual(
            retried.last_error_digest,
            compute_projection_error_digest(error),
        )
        self.assertEqual(
            retried.next_retry_at,
            failed_at + timedelta(seconds=expected_delay),
        )
        self.assertNotIn(marker, str(retried.__dict__))
        self.assertIsNone(retried.lease_token)

    def test_retry_is_not_claimable_before_due_time_and_is_claimable_at_due_time(self):
        event = self.enqueue()
        registry = self.registry()
        claim = self.claim(registry=registry)[0]
        retried = retry_projection_event(
            event_uid=event.uid,
            lease_token=claim.lease_token,
            error_code='temporary_failure',
            error=RuntimeError('wp102-retry-timing-marker'),
            config=self.config,
            now=self.now,
        )

        self.assertEqual(
            self.claim(
                registry=registry,
                now=retried.next_retry_at - timedelta(microseconds=1),
            ),
            (),
        )
        next_claim = self.claim(
            registry=registry,
            now=retried.next_retry_at,
        )[0]
        self.assertEqual(next_claim.event.uid, event.uid)
        self.assertEqual(next_claim.event.attempt, 2)

    def test_max_attempt_failure_dead_letters_without_advancing_cursor(self):
        event = self.enqueue(max_attempts=1)
        claim = self.claim()[0]

        dead = retry_projection_event(
            event_uid=event.uid,
            lease_token=claim.lease_token,
            error_code='attempts_exhausted',
            error=RuntimeError('wp102-max-attempt-marker'),
            now=self.now + timedelta(seconds=1),
        )
        dead.cursor.refresh_from_db()

        self.assertEqual(dead.status, ProjectionOutboxStatus.DEAD_LETTER)
        self.assertEqual(dead.dead_letter_at, self.now + timedelta(seconds=1))
        self.assertEqual(dead.cursor.last_completed_sequence, 0)

    def test_explicit_permanent_failure_dead_letters_before_max_attempts(self):
        event = self.enqueue(max_attempts=8)
        claim = self.claim()[0]

        dead = dead_letter_projection_event(
            event_uid=event.uid,
            lease_token=claim.lease_token,
            error_code='unsupported_projection',
            error=RuntimeError('wp102-permanent-marker'),
            now=self.now + timedelta(seconds=1),
        )

        self.assertEqual(dead.status, ProjectionOutboxStatus.DEAD_LETTER)
        self.assertEqual(dead.attempts, 1)
        self.assertEqual(dead.last_error_code, 'unsupported_projection')
        self.assertIsNone(dead.lease_token)

    def test_dead_letter_head_blocks_later_sequence(self):
        aggregate_uid = generate_uuid7()
        first = self.enqueue(aggregate_uid=aggregate_uid)
        second = self.enqueue(aggregate_uid=aggregate_uid)
        registry = self.registry()
        claim = self.claim(registry=registry)[0]
        dead_letter_projection_event(
            event_uid=first.uid,
            lease_token=claim.lease_token,
            error_code='permanent_failure',
            error=RuntimeError('wp102-head-block-marker'),
            now=self.now + timedelta(seconds=1),
        )

        self.assertEqual(
            self.claim(
                registry=registry,
                now=self.now + timedelta(minutes=2),
            ),
            (),
        )
        second.refresh_from_db()
        self.assertEqual(second.status, ProjectionOutboxStatus.PENDING)
        self.assertEqual(second.attempts, 0)

    def test_reaper_recovers_expired_lease_immediately_and_preserves_attempts(self):
        event = self.enqueue()
        claim = self.claim()[0]

        self.assertEqual(
            reap_expired_projection_leases(
                config=self.config,
                now=claim.lease_expires_at - timedelta(microseconds=1),
            ),
            (),
        )
        recovered = reap_expired_projection_leases(
            config=self.config,
            now=claim.lease_expires_at,
        )
        event.refresh_from_db()

        self.assertEqual(recovered, (event.uid,))
        self.assertEqual(event.status, ProjectionOutboxStatus.RETRY)
        self.assertEqual(event.attempts, 1)
        self.assertEqual(event.next_retry_at, claim.lease_expires_at)
        self.assertEqual(event.last_error_code, 'lease_expired')
        self.assertRegex(event.last_error_digest, r'^[0-9a-f]{64}$')
        self.assertIsNone(event.lease_token)

    def test_reaper_dead_letters_expired_final_attempt(self):
        event = self.enqueue(max_attempts=1)
        claim = self.claim()[0]

        recovered = reap_expired_projection_leases(
            config=self.config,
            now=claim.lease_expires_at,
        )
        event.refresh_from_db()

        self.assertEqual(recovered, (event.uid,))
        self.assertEqual(event.status, ProjectionOutboxStatus.DEAD_LETTER)
        self.assertEqual(event.attempts, 1)
        self.assertEqual(event.dead_letter_at, claim.lease_expires_at)

    def test_stale_worker_cannot_ack_after_reaper_and_new_claim(self):
        event = self.enqueue()
        registry = self.registry()
        first = self.claim(registry=registry)[0]
        reap_expired_projection_leases(
            config=self.config,
            now=first.lease_expires_at,
        )
        second = self.claim(
            registry=registry,
            now=first.lease_expires_at,
            worker_id='wp102-worker-2',
        )[0]

        with self.assertRaises(ProjectionLeaseRejectedError):
            ack_projection_event(
                event_uid=event.uid,
                lease_token=first.lease_token,
                now=first.lease_expires_at + timedelta(seconds=1),
            )
        acked = ack_projection_event(
            event_uid=event.uid,
            lease_token=second.lease_token,
            now=first.lease_expires_at + timedelta(seconds=1),
        )

        self.assertEqual(acked.status, ProjectionOutboxStatus.SUCCEEDED)
        self.assertEqual(acked.attempts, 2)

    def test_requeue_is_head_only_audited_and_preserves_dead_letter_evidence(self):
        aggregate_uid = generate_uuid7()
        first = self.enqueue(aggregate_uid=aggregate_uid)
        second = self.enqueue(aggregate_uid=aggregate_uid)
        registry = self.registry()
        claim = self.claim(registry=registry)[0]
        dead = dead_letter_projection_event(
            event_uid=first.uid,
            lease_token=claim.lease_token,
            error_code='permanent_failure',
            error=RuntimeError('wp102-requeue-marker'),
            now=self.now + timedelta(seconds=1),
        )
        error_digest = dead.last_error_digest
        dead_letter_at = dead.dead_letter_at
        requeued_at = self.now + timedelta(seconds=2)

        requeued = requeue_dead_letter_event(
            event_uid=first.uid,
            actor=self.actor,
            reason_code='operator_reviewed',
            now=requeued_at,
        )

        self.assertEqual(requeued.status, ProjectionOutboxStatus.RETRY)
        self.assertEqual(requeued.attempts, 0)
        self.assertEqual(requeued.next_retry_at, requeued_at)
        self.assertEqual(requeued.requeue_count, 1)
        self.assertEqual(requeued.last_requeued_at, requeued_at)
        self.assertEqual(requeued.last_requeued_by, self.actor)
        self.assertEqual(requeued.last_requeue_reason_code, 'operator_reviewed')
        self.assertEqual(requeued.dead_letter_at, dead_letter_at)
        self.assertEqual(requeued.last_error_digest, error_digest)

        retry_claim = self.claim(registry=registry, now=requeued_at)[0]
        ack_projection_event(
            event_uid=first.uid,
            lease_token=retry_claim.lease_token,
            now=requeued_at + timedelta(seconds=1),
        )
        next_claim = self.claim(
            registry=registry,
            now=requeued_at + timedelta(seconds=1),
        )[0]
        self.assertEqual(next_claim.event.uid, second.uid)

    def test_requeue_rejects_non_dead_non_head_bad_actor_and_bad_reason(self):
        aggregate_uid = generate_uuid7()
        first = self.enqueue(aggregate_uid=aggregate_uid)
        second = self.enqueue(aggregate_uid=aggregate_uid)
        ProjectionOutboxEvent.objects.filter(pk=second.pk).update(
            status=ProjectionOutboxStatus.DEAD_LETTER,
            dead_letter_at=self.now,
        )

        with self.assertRaises(ProjectionStateTransitionError):
            requeue_dead_letter_event(
                event_uid=first.uid,
                actor=self.actor,
                reason_code='operator_reviewed',
                now=self.now,
            )
        with self.assertRaises(ProjectionStateTransitionError):
            requeue_dead_letter_event(
                event_uid=second.uid,
                actor=self.actor,
                reason_code='operator_reviewed',
                now=self.now,
            )
        with self.assertRaises(ProjectionDispatchValidationError):
            requeue_dead_letter_event(
                event_uid=second.uid,
                actor=User(username='unsaved-actor'),
                reason_code='operator_reviewed',
                now=self.now,
            )
        with self.assertRaises(ProjectionDispatchValidationError):
            requeue_dead_letter_event(
                event_uid=second.uid,
                actor=self.actor,
                reason_code='Invalid/reason',
                now=self.now,
            )

    def test_dispatch_success_runs_handler_outside_transaction_with_detached_payload(self):
        handler = MutatingHandler()
        registry = self.registry(handler=handler)
        event = self.enqueue()
        original_payload = dict(event.payload)

        results = dispatch_projection_batch(
            registry=registry,
            worker_id='wp102-worker-1',
            config=self.config,
            now=self.now,
        )
        event.refresh_from_db()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, ProjectionOutboxStatus.SUCCEEDED)
        self.assertEqual(handler.atomic_states, [False])
        self.assertEqual(event.payload, original_payload)
        self.assertEqual(event.status, ProjectionOutboxStatus.SUCCEEDED)

    def test_dispatch_maps_explicit_retryable_and_permanent_errors(self):
        retry_handler = RecordingHandler(
            failure=lambda: RetryableProjectionError(
                'temporary_failure',
                RuntimeError('wp102-explicit-retry-marker'),
            )
        )
        retry_event = self.enqueue()
        retry_result = dispatch_projection_batch(
            registry=self.registry(handler=retry_handler),
            worker_id='wp102-worker-retry',
            config=self.config,
            now=self.now,
        )[0]
        retry_event.refresh_from_db()

        permanent_handler = RecordingHandler(
            failure=lambda: PermanentProjectionError(
                'permanent_failure',
                RuntimeError('wp102-explicit-permanent-marker'),
            )
        )
        permanent_event = self.enqueue()
        permanent_result = dispatch_projection_batch(
            registry=self.registry(handler=permanent_handler),
            worker_id='wp102-worker-permanent',
            config=self.config,
            now=self.now,
        )[0]
        permanent_event.refresh_from_db()

        self.assertEqual(retry_result.status, ProjectionOutboxStatus.RETRY)
        self.assertEqual(retry_event.last_error_code, 'temporary_failure')
        self.assertEqual(permanent_result.status, ProjectionOutboxStatus.DEAD_LETTER)
        self.assertEqual(permanent_event.last_error_code, 'permanent_failure')
        self.assertEqual(retry_handler.atomic_states, [False])
        self.assertEqual(permanent_handler.atomic_states, [False])

    def test_dispatch_maps_unexpected_exception_without_logging_raw_text(self):
        marker = 'wp102-unexpected-handler-marker'
        handler = RecordingHandler(failure=lambda: RuntimeError(marker))
        event = self.enqueue()

        with self.assertNoLogs(level='WARNING'):
            result = dispatch_projection_batch(
                registry=self.registry(handler=handler),
                worker_id='wp102-worker-unexpected',
                config=self.config,
                now=self.now,
            )[0]
        event.refresh_from_db()

        self.assertEqual(result.status, ProjectionOutboxStatus.RETRY)
        self.assertEqual(result.error_code, 'handler_unexpected')
        self.assertEqual(event.last_error_code, 'handler_unexpected')
        self.assertNotIn(marker, str(event.__dict__))

    def test_external_success_before_ack_crash_retries_one_idempotent_effect(self):
        handler = RecordingHandler(idempotent=True)
        registry = self.registry(handler=handler)
        event = self.enqueue()
        first = self.claim(registry=registry)[0]

        handler.handle(first.event)
        reap_expired_projection_leases(
            config=self.config,
            now=first.lease_expires_at,
        )
        second = self.claim(
            registry=registry,
            worker_id='wp102-worker-recovery',
            now=first.lease_expires_at,
        )[0]
        handler.handle(second.event)
        acked = ack_projection_event(
            event_uid=event.uid,
            lease_token=second.lease_token,
            now=first.lease_expires_at + timedelta(seconds=1),
        )
        acked.cursor.refresh_from_db()

        self.assertEqual(len(handler.calls), 2)
        self.assertEqual(len(handler.effects), 1)
        self.assertEqual(acked.status, ProjectionOutboxStatus.SUCCEEDED)
        self.assertEqual(acked.cursor.last_completed_sequence, 1)

    def test_dispatcher_uses_no_socket_on_commit_or_background_schedule(self):
        event = self.enqueue()
        with mock.patch.object(
            socket,
            'socket',
            side_effect=AssertionError('network socket must remain unused'),
        ), mock.patch.object(
            transaction,
            'on_commit',
            side_effect=AssertionError('on_commit must remain unused'),
        ):
            result = dispatch_projection_batch(
                registry=self.registry(),
                worker_id='wp102-worker-inert',
                config=self.config,
                now=self.now,
            )[0]

        event.refresh_from_db()
        self.assertEqual(result.status, ProjectionOutboxStatus.SUCCEEDED)
        self.assertEqual(event.status, ProjectionOutboxStatus.SUCCEEDED)

    def test_transition_validation_errors_do_not_echo_uid_token_or_code(self):
        event = self.enqueue()
        claim = self.claim()[0]
        invalid_code = 'Invalid/code-marker'

        with self.assertRaises(ProjectionDispatchValidationError) as caught:
            retry_projection_event(
                event_uid=event.uid,
                lease_token=claim.lease_token,
                error_code=invalid_code,
                error=RuntimeError('wp102-validation-marker'),
                now=self.now,
            )
        message = str(caught.exception)
        self.assertNotIn(str(event.uid), message)
        self.assertNotIn(str(claim.lease_token), message)
        self.assertNotIn(invalid_code, message)

    def test_sqlite_claim_path_is_serial_fallback_without_skip_locked(self):
        if connection.vendor != 'sqlite':
            self.skipTest('SQLite-only fallback assertion')
        queryset = ProjectionOutboxEvent.objects.all()
        with mock.patch.object(
            queryset,
            'select_for_update',
            wraps=queryset.select_for_update,
        ) as locked:
            _claim_lock(queryset, 'default')

        locked.assert_called_once_with()

    def test_mysql_claim_path_fails_closed_without_skip_locked_capability(self):
        queryset = ProjectionOutboxEvent.objects.all()
        with mock.patch.object(connection, 'vendor', 'mysql'), mock.patch.object(
            connection.features,
            'has_select_for_update',
            True,
        ), mock.patch.object(
            connection.features,
            'has_select_for_update_skip_locked',
            False,
        ):
            with self.assertRaises(ProjectionDatabaseCapabilityError):
                _claim_lock(queryset, 'default')

    def test_mysql_claim_path_requests_skip_locked_when_supported(self):
        queryset = ProjectionOutboxEvent.objects.all()
        with mock.patch.object(connection, 'vendor', 'mysql'), mock.patch.object(
            connection.features,
            'has_select_for_update',
            True,
        ), mock.patch.object(
            connection.features,
            'has_select_for_update_skip_locked',
            True,
        ), mock.patch.object(
            queryset,
            'select_for_update',
            wraps=queryset.select_for_update,
        ) as locked:
            _claim_lock(queryset, 'default')

        locked.assert_called_once_with(skip_locked=True)


@skipUnless(connection.vendor == 'mysql', 'MySQL concurrency is not available')
class ProjectionDispatcherMySQLConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='wp102-mysql-owner')
        self.project = Project.objects.create(
            name='WP-102 MySQL Dispatcher Project',
            owner=self.owner,
        )
        self.registry = ProjectionHandlerRegistry()
        self.registry.register(
            target=ProjectionTarget.QDRANT,
            event_type='artifact.upsert',
            schema_version='artifact-projection/1.0',
            handler=RecordingHandler(),
        )
        for _index in range(2):
            with transaction.atomic():
                enqueue_projection_event(
                    project=self.project,
                    target=ProjectionTarget.QDRANT,
                    aggregate_type='artifact.revision',
                    aggregate_uid=generate_uuid7(),
                    causation_uid=generate_uuid7(),
                    event_type='artifact.upsert',
                    schema_version='artifact-projection/1.0',
                    payload={'revision_uid': str(generate_uuid7())},
                )

    def test_two_workers_skip_locked_and_claim_distinct_events(self):
        if not connection.features.has_select_for_update_skip_locked:
            self.fail('MySQL test database lacks required skip_locked support')
        barrier = threading.Barrier(2)
        now = timezone.now() + timedelta(seconds=1)
        config = ProjectionDispatcherConfig(batch_size=1)

        def worker(worker_id):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                claims = claim_projection_events(
                    registry=self.registry,
                    worker_id=worker_id,
                    config=config,
                    now=now,
                )
                return claims[0].event.uid if claims else None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            claimed = list(
                executor.map(worker, ('wp102-mysql-worker-1', 'wp102-mysql-worker-2'))
            )

        self.assertNotIn(None, claimed)
        self.assertEqual(len(set(claimed)), 2)
        self.assertEqual(
            ProjectionOutboxEvent.objects.filter(
                status=ProjectionOutboxStatus.PROCESSING
            ).count(),
            2,
        )
