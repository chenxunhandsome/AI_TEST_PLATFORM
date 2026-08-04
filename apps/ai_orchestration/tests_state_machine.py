"""WP-103 action 5 workflow/CAS/lease/checkpoint deterministic-stage tests."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone as datetime_timezone

from django.db import connections
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone

from apps.ai_orchestration.contracts import RunStatus, RunType, StageStatus
from apps.ai_orchestration.models import AIRun, AIRunStage, AIRunTransition
from apps.ai_orchestration.state_machine import (
    RunVersionConflictError,
    StageLeaseRejectedError,
    StageVersionConflictError,
    WorkflowLeaseConfig,
    WorkflowTransitionError,
    acknowledge_stage_success,
    apply_control_request,
    allowed_run_transitions,
    allowed_stage_transitions,
    claim_stage,
    create_child_run,
    create_workflow_run,
    enqueue_run,
    execute_one_deterministic_stage,
    fail_stage,
    heartbeat_stage,
    make_stage_ready,
    reap_expired_stage_leases,
    request_cancel,
    request_pause,
    requeue_dead_letter_run,
    resume_run,
    wait_for_input,
)
from apps.ai_orchestration.workflows.registry import (
    DeterministicStageRegistry,
    DeterministicStageResult,
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowRegistryError,
    WorkflowStageDefinition,
)
from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType, derive_storage_key
from apps.projects.models import Project
from apps.users.models import User


def digest(label: str) -> str:
    return hashlib.sha256(label.encode('utf-8')).hexdigest()


class WorkflowRegistryTests(SimpleTestCase):
    def test_registry_is_explicit_and_workflow_hash_is_code_derived(self):
        first_stage = WorkflowStageDefinition('validate', 1)
        definition = WorkflowDefinition(
            workflow_name='deterministic_test',
            workflow_version='deterministic_test/1.0',
            run_type=RunType.TESTCASE_GENERATION,
            stages=(first_stage,),
        )
        registry = WorkflowRegistry()
        self.assertEqual(registry.keys, ())
        self.assertIs(registry.register(definition), definition)
        self.assertIs(
            registry.resolve(
                workflow_name='deterministic_test',
                workflow_version='deterministic_test/1.0',
                run_type=RunType.TESTCASE_GENERATION,
            ),
            definition,
        )
        with self.assertRaises(WorkflowRegistryError):
            registry.register(definition)
        with self.assertRaises(WorkflowRegistryError):
            registry.resolve(
                workflow_name='missing',
                workflow_version='missing/1.0',
                run_type=RunType.TESTCASE_GENERATION,
            )
        changed = WorkflowDefinition(
            workflow_name='deterministic_test',
            workflow_version='deterministic_test/1.0',
            run_type=RunType.TESTCASE_GENERATION,
            stages=(WorkflowStageDefinition('validate', 1, required=False),),
        )
        self.assertNotEqual(definition.workflow_hash, changed.workflow_hash)

    def test_closed_run_and_stage_transition_maps_match_the_ssot(self):
        self.assertEqual(
            allowed_run_transitions(RunStatus.CREATED),
            frozenset((RunStatus.QUEUED.value, RunStatus.CANCELLED.value)),
        )
        self.assertEqual(
            allowed_run_transitions(RunStatus.DEAD_LETTER),
            frozenset((RunStatus.QUEUED.value, RunStatus.CANCELLED.value)),
        )
        self.assertEqual(allowed_run_transitions(RunStatus.SUCCEEDED), frozenset())
        self.assertEqual(
            allowed_stage_transitions(StageStatus.PROCESSING),
            frozenset(
                (
                    StageStatus.SUCCEEDED.value,
                    StageStatus.RETRY_WAIT.value,
                    StageStatus.WAITING_INPUT.value,
                    StageStatus.FAILED.value,
                    StageStatus.CANCELLED.value,
                    StageStatus.DEAD_LETTER.value,
                )
            ),
        )
        self.assertEqual(allowed_stage_transitions(StageStatus.CANCELLED), frozenset())


class WorkflowStateMachineTests(TransactionTestCase):
    """Use real transaction boundaries so the handler can prove it runs detached."""

    def setUp(self):
        self.owner = User.objects.create_user(username='wp103-action5-owner')
        self.project = Project.objects.create(name='WP-103 action 5', owner=self.owner)
        self.now = datetime(2026, 7, 21, 4, 0, tzinfo=datetime_timezone.utc)
        self.handler_atomic_states: list[bool] = []
        self.artifact_counter = 0

    def artifact(self, artifact_type: ArtifactType, label: str) -> dict[str, object]:
        self.artifact_counter += 1
        artifact_uid = generate_uuid7()
        content_hash = digest(f'{label}-{self.artifact_counter}')
        return ArtifactManifest(
            artifact_uid=artifact_uid,
            project_uid=self.project.uid,
            artifact_type=artifact_type,
            storage_alias='default',
            storage_key=derive_storage_key(
                project_uid=self.project.uid,
                artifact_type=artifact_type,
                artifact_uid=artifact_uid,
                sha256=content_hash,
            ),
            sha256=content_hash,
            size_bytes=32,
            content_type='application/json',
            created_at=timezone.now(),
        ).model_dump(mode='json')

    def build_registries(
        self,
        stages: tuple[WorkflowStageDefinition, ...] | None = None,
    ) -> tuple[WorkflowRegistry, DeterministicStageRegistry, WorkflowDefinition]:
        definitions = stages or (WorkflowStageDefinition('validate', 1),)
        workflow = WorkflowDefinition(
            workflow_name='deterministic_test',
            workflow_version='deterministic_test/1.0',
            run_type=RunType.TESTCASE_GENERATION,
            stages=definitions,
        )
        workflow_registry = WorkflowRegistry()
        workflow_registry.register(workflow)
        handlers = DeterministicStageRegistry()

        def handler(_request):
            self.handler_atomic_states.append(connections['default'].in_atomic_block)
            return DeterministicStageResult(
                output_schema_version='deterministic/1.0',
                output_artifact=self.artifact(ArtifactType.REPORT, 'deterministic-output'),
            )

        handlers.register('deterministic', handler)
        return workflow_registry, handlers, workflow

    def create_and_enqueue(
        self,
        workflow_registry: WorkflowRegistry,
    ) -> tuple[AIRun, AIRunStage]:
        creation = create_workflow_run(
            registry=workflow_registry,
            project=self.project,
            run_type=RunType.TESTCASE_GENERATION,
            workflow_name='deterministic_test',
            workflow_version='deterministic_test/1.0',
            objective='Validate the deterministic workflow.',
            input_artifact=self.artifact(ArtifactType.CONTEXT_BUNDLE, 'workflow-input'),
            client_idempotency_key='action5-client-key',
        )
        self.assertTrue(creation.created)
        run = enqueue_run(
            registry=workflow_registry,
            run_uid=creation.run.uid,
            expected_run_version=creation.run.version,
            now=self.now,
        )
        return run, AIRunStage.objects.get(run=run, ordinal=1)

    def claim(self, workflow_registry: WorkflowRegistry, run: AIRun, stage: AIRunStage):
        return claim_stage(
            registry=workflow_registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id='worker-action5',
            now=self.now,
        )

    def test_same_client_key_and_identity_reuses_the_durable_run(self):
        workflow_registry, _, _ = self.build_registries()
        client_key = str(generate_uuid7())
        input_artifact = self.artifact(ArtifactType.CONTEXT_BUNDLE, 'idempotency-input')
        request = {
            'registry': workflow_registry,
            'project': self.project,
            'run_type': RunType.TESTCASE_GENERATION,
            'workflow_name': 'deterministic_test',
            'workflow_version': 'deterministic_test/1.0',
            'objective': 'Validate durable client idempotency.',
            'input_artifact': input_artifact,
            'client_idempotency_key': client_key,
        }

        first = create_workflow_run(**request)
        second = create_workflow_run(**request)

        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(first.run.uid, second.run.uid)
        self.assertEqual(first.run.client_idempotency_key_digest, digest(client_key))
        self.assertEqual(AIRun.objects.count(), 1)
        self.assertEqual(AIRunStage.objects.filter(run=first.run).count(), 1)

    def test_same_client_key_with_changed_canonical_identity_is_a_fixed_conflict(self):
        workflow_registry, _, _ = self.build_registries()
        client_key = str(generate_uuid7())
        first = create_workflow_run(
            registry=workflow_registry,
            project=self.project,
            run_type=RunType.TESTCASE_GENERATION,
            workflow_name='deterministic_test',
            workflow_version='deterministic_test/1.0',
            objective='First durable idempotency request.',
            input_artifact=self.artifact(ArtifactType.CONTEXT_BUNDLE, 'first-input'),
            client_idempotency_key=client_key,
        )

        with self.assertRaisesRegex(
            WorkflowTransitionError,
            r'^AIRun idempotency conflict\.$',
        ):
            create_workflow_run(
                registry=workflow_registry,
                project=self.project,
                run_type=RunType.TESTCASE_GENERATION,
                workflow_name='deterministic_test',
                workflow_version='deterministic_test/1.0',
                objective='Changed durable idempotency request.',
                input_artifact=self.artifact(ArtifactType.CONTEXT_BUNDLE, 'changed-input'),
                client_idempotency_key=client_key,
            )

        self.assertTrue(first.created)
        self.assertEqual(AIRun.objects.count(), 1)
        self.assertEqual(AIRunStage.objects.filter(run=first.run).count(), 1)

    def test_deterministic_stage_runs_after_claim_commit_and_completes_workflow(self):
        workflow_registry, handlers, _ = self.build_registries()
        run, stage = self.create_and_enqueue(workflow_registry)
        result = execute_one_deterministic_stage(
            workflow_registry=workflow_registry,
            handler_registry=handlers,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id='worker-action5',
            now=self.now,
        )
        run.refresh_from_db()
        result.refresh_from_db()
        self.assertEqual(run.status, RunStatus.SUCCEEDED.value)
        self.assertEqual(result.status, StageStatus.SUCCEEDED.value)
        self.assertEqual(result.output_schema_version, 'deterministic/1.0')
        self.assertFalse(any(self.handler_atomic_states))
        self.assertEqual(
            list(AIRunTransition.objects.filter(run=run).values_list('sequence', flat=True)),
            [1, 2, 3, 4, 5, 6],
        )
        self.assertEqual(run.next_transition_sequence, 7)
        self.assertEqual(run.version, 7)
        self.assertEqual(run.checkpoint['completed_stage_keys'], ['validate'])
        self.assertIn('validate', run.checkpoint['stage_output_refs'])
        self.assertNotIn('objective', run.checkpoint)

    def test_cas_and_lease_guards_reject_stale_or_wrong_workers_without_mutation(self):
        workflow_registry, _, _ = self.build_registries()
        run, stage = self.create_and_enqueue(workflow_registry)
        with self.assertRaises(RunVersionConflictError):
            claim_stage(
                registry=workflow_registry,
                run_uid=run.uid,
                stage_uid=stage.uid,
                expected_run_version=run.version + 1,
                expected_stage_version=stage.version,
                worker_id='worker-action5',
                now=self.now,
            )
        stage.refresh_from_db()
        self.assertEqual(stage.status, StageStatus.READY.value)
        claim = self.claim(workflow_registry, run, stage)
        with self.assertRaises(StageLeaseRejectedError):
            heartbeat_stage(
                run_uid=claim.run_uid,
                stage_uid=claim.stage_uid,
                expected_run_version=claim.run_version,
                expected_stage_version=claim.stage_version,
                worker_id='wrong-worker',
                lease_token=claim.lease_token,
                now=self.now,
            )
        renewed = heartbeat_stage(
            run_uid=claim.run_uid,
            stage_uid=claim.stage_uid,
            expected_run_version=claim.run_version,
            expected_stage_version=claim.stage_version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            now=self.now,
        )
        run.refresh_from_db()
        with self.assertRaises(StageVersionConflictError):
            heartbeat_stage(
                run_uid=claim.run_uid,
                stage_uid=claim.stage_uid,
                expected_run_version=run.version,
                expected_stage_version=claim.stage_version,
                worker_id=claim.lease_owner,
                lease_token=claim.lease_token,
                now=self.now,
            )
        renewed.refresh_from_db()
        self.assertEqual(renewed.status, StageStatus.PROCESSING.value)
        self.assertEqual(AIRunTransition.objects.filter(run=run).count(), 4)

    def test_watchdog_dead_letters_exhausted_stage_then_actor_requeues_it(self):
        workflow_registry, _, _ = self.build_registries(
            (WorkflowStageDefinition('validate', 1, max_attempts=1),)
        )
        run, stage = self.create_and_enqueue(workflow_registry)
        claim_stage(
            registry=workflow_registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id='worker-action5',
            config=WorkflowLeaseConfig(lease_seconds=1),
            now=self.now,
        )
        recovered = reap_expired_stage_leases(
            registry=workflow_registry,
            config=WorkflowLeaseConfig(lease_seconds=1),
            now=self.now + timedelta(seconds=1),
        )
        self.assertEqual(recovered, (stage.uid,))
        run.refresh_from_db()
        stage.refresh_from_db()
        self.assertEqual(run.status, RunStatus.DEAD_LETTER.value)
        self.assertEqual(stage.status, StageStatus.DEAD_LETTER.value)
        requeued = requeue_dead_letter_run(
            registry=workflow_registry,
            run_uid=run.uid,
            expected_run_version=run.version,
            actor=self.owner,
            now=self.now + timedelta(seconds=2),
        )
        stage.refresh_from_db()
        self.assertEqual(requeued.status, RunStatus.QUEUED.value)
        self.assertEqual(stage.status, StageStatus.READY.value)
        self.assertEqual(stage.attempts, 0)
        self.assertEqual(requeued.requeue_count, 1)
        self.assertEqual(requeued.last_requeue_reason_code, 'operator_requeue')

    def test_watchdog_retry_is_released_before_a_second_claim(self):
        workflow_registry, _, _ = self.build_registries(
            (WorkflowStageDefinition('validate', 1, max_attempts=2),)
        )
        run, stage = self.create_and_enqueue(workflow_registry)
        claim_stage(
            registry=workflow_registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id='worker-action5',
            config=WorkflowLeaseConfig(lease_seconds=1),
            now=self.now,
        )
        recovered = reap_expired_stage_leases(
            registry=workflow_registry,
            config=WorkflowLeaseConfig(lease_seconds=1),
            now=self.now + timedelta(seconds=1),
        )
        self.assertEqual(recovered, (stage.uid,))
        run.refresh_from_db()
        stage.refresh_from_db()
        self.assertEqual(stage.status, StageStatus.RETRY_WAIT.value)
        ready = make_stage_ready(
            registry=workflow_registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            now=self.now + timedelta(seconds=1),
        )
        run.refresh_from_db()
        self.assertEqual(ready.status, StageStatus.READY.value)
        second_claim = self.claim(workflow_registry, run, ready)
        self.assertEqual(second_claim.attempt, 2)

    def test_dead_letter_run_can_be_cancelled_without_reactivating_the_stage(self):
        workflow_registry, _, _ = self.build_registries(
            (WorkflowStageDefinition('validate', 1, max_attempts=1),)
        )
        run, stage = self.create_and_enqueue(workflow_registry)
        claim_stage(
            registry=workflow_registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id='worker-action5',
            config=WorkflowLeaseConfig(lease_seconds=1),
            now=self.now,
        )
        reap_expired_stage_leases(
            registry=workflow_registry,
            config=WorkflowLeaseConfig(lease_seconds=1),
            now=self.now + timedelta(seconds=1),
        )
        run.refresh_from_db()
        requested = request_cancel(
            run_uid=run.uid,
            expected_run_version=run.version,
            now=self.now + timedelta(seconds=2),
        )
        cancelled = apply_control_request(
            registry=workflow_registry,
            run_uid=requested.uid,
            expected_run_version=requested.version,
            now=self.now + timedelta(seconds=2),
        )
        stage.refresh_from_db()
        self.assertEqual(cancelled.status, RunStatus.CANCELLED.value)
        self.assertEqual(stage.status, StageStatus.DEAD_LETTER.value)

    def test_deterministic_handler_exception_persists_only_safe_failure_evidence(self):
        workflow_registry, _, _ = self.build_registries()
        handlers = DeterministicStageRegistry()

        def failing_handler(_request):
            raise RuntimeError('deterministic handler failure')

        handlers.register('deterministic', failing_handler)
        run, stage = self.create_and_enqueue(workflow_registry)
        failed = execute_one_deterministic_stage(
            workflow_registry=workflow_registry,
            handler_registry=handlers,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id='worker-action5',
            now=self.now,
        )
        run.refresh_from_db()
        failed.refresh_from_db()
        self.assertEqual(failed.status, StageStatus.FAILED.value)
        self.assertEqual(failed.last_error_code, 'stage_failed')
        self.assertRegex(failed.last_error_digest, r'^[0-9a-f]{64}$')
        self.assertEqual(run.status, RunStatus.FAILED.value)

    def test_pause_and_cancel_apply_only_at_safe_checkpoint(self):
        workflow_registry, _, _ = self.build_registries()
        run, stage = self.create_and_enqueue(workflow_registry)
        requested = request_pause(
            run_uid=run.uid,
            expected_run_version=run.version,
            now=self.now,
        )
        paused = apply_control_request(
            registry=workflow_registry,
            run_uid=requested.uid,
            expected_run_version=requested.version,
            now=self.now,
        )
        self.assertEqual(paused.status, RunStatus.PAUSED.value)
        resumed = resume_run(
            registry=workflow_registry,
            run_uid=paused.uid,
            expected_run_version=paused.version,
            now=self.now,
        )
        stage.refresh_from_db()
        claim = self.claim(workflow_registry, resumed, stage)
        cancel_requested = request_cancel(
            run_uid=claim.run_uid,
            expected_run_version=claim.run_version,
            now=self.now,
        )
        cancelled_stage = acknowledge_stage_success(
            registry=workflow_registry,
            run_uid=claim.run_uid,
            stage_uid=claim.stage_uid,
            expected_run_version=claim.run_version,
            expected_stage_version=claim.stage_version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            result=DeterministicStageResult(
                output_schema_version='deterministic/1.0',
                output_artifact=self.artifact(ArtifactType.REPORT, 'discarded-output'),
            ),
            now=self.now,
        )
        cancel_requested.refresh_from_db()
        cancelled_stage.refresh_from_db()
        self.assertEqual(cancel_requested.status, RunStatus.CANCELLED.value)
        self.assertEqual(cancelled_stage.status, StageStatus.CANCELLED.value)
        self.assertIsNone(cancelled_stage.output_artifact)

    def test_waiting_parent_creates_idempotent_child_and_supersedes_parent(self):
        workflow_registry, _, _ = self.build_registries()
        run, stage = self.create_and_enqueue(workflow_registry)
        claim = self.claim(workflow_registry, run, stage)
        wait_for_input(
            registry=workflow_registry,
            run_uid=claim.run_uid,
            stage_uid=claim.stage_uid,
            expected_run_version=claim.run_version,
            expected_stage_version=claim.stage_version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            now=self.now,
        )
        run.refresh_from_db()
        child = create_child_run(
            registry=workflow_registry,
            parent_run_uid=run.uid,
            expected_parent_version=run.version,
            workflow_name='deterministic_test',
            workflow_version='deterministic_test/1.0',
            run_type=RunType.TESTCASE_GENERATION,
            objective='Continue after a user answer.',
            input_artifact=self.artifact(ArtifactType.CONTEXT_BUNDLE, 'child-input'),
            client_idempotency_key='child-idempotency-key',
            now=self.now,
        )
        run.refresh_from_db()
        self.assertTrue(child.created)
        self.assertEqual(run.status, RunStatus.SUPERSEDED.value)
        self.assertEqual(child.run.parent_run_id, run.uid)
        duplicate = create_child_run(
            registry=workflow_registry,
            parent_run_uid=run.uid,
            expected_parent_version=run.version,
            workflow_name='deterministic_test',
            workflow_version='deterministic_test/1.0',
            run_type=RunType.TESTCASE_GENERATION,
            objective='Continue after a retry.',
            input_artifact=child.run.input_artifact,
            client_idempotency_key='child-idempotency-key',
            now=self.now,
        )
        self.assertFalse(duplicate.created)
        self.assertEqual(duplicate.run.uid, child.run.uid)

    def test_optional_failure_does_not_block_required_stage_completion(self):
        workflow_registry, _, _ = self.build_registries(
            (
                WorkflowStageDefinition('optional', 1, required=False),
                WorkflowStageDefinition('validate', 2, required=True),
            )
        )
        run, optional_stage = self.create_and_enqueue(workflow_registry)
        first_claim = self.claim(workflow_registry, run, optional_stage)
        failed_stage = fail_stage(
            registry=workflow_registry,
            run_uid=first_claim.run_uid,
            stage_uid=first_claim.stage_uid,
            expected_run_version=first_claim.run_version,
            expected_stage_version=first_claim.stage_version,
            worker_id=first_claim.lease_owner,
            lease_token=first_claim.lease_token,
            now=self.now,
        )
        run.refresh_from_db()
        required_stage = AIRunStage.objects.get(run=run, stage_key='validate')
        self.assertEqual(failed_stage.status, StageStatus.FAILED.value)
        self.assertEqual(required_stage.status, StageStatus.READY.value)
        second_claim = self.claim(workflow_registry, run, required_stage)
        completed = acknowledge_stage_success(
            registry=workflow_registry,
            run_uid=second_claim.run_uid,
            stage_uid=second_claim.stage_uid,
            expected_run_version=second_claim.run_version,
            expected_stage_version=second_claim.stage_version,
            worker_id=second_claim.lease_owner,
            lease_token=second_claim.lease_token,
            result=DeterministicStageResult(
                output_schema_version='deterministic/1.0',
                output_artifact=self.artifact(ArtifactType.REPORT, 'required-output'),
            ),
            now=self.now,
        )
        run.refresh_from_db()
        completed.refresh_from_db()
        self.assertEqual(completed.status, StageStatus.SUCCEEDED.value)
        self.assertEqual(run.status, RunStatus.SUCCEEDED.value)
