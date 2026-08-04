"""WP-201 action 5 IngestionJob CAS, lease, and recovery coverage."""

from __future__ import annotations

import ast
import hashlib
import inspect
import uuid
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.knowledge.contracts import (
    ACLSnapshot,
    IngestionCheckpoint,
    IngestionStage,
    IngestionStats,
    ProcessingProfile,
)
from apps.knowledge.ingestion import state_machine
from apps.knowledge.ingestion.state_machine import (
    IngestionLeaseConfig,
    IngestionLeaseRejectedError,
    IngestionTransitionError,
    IngestionValidationError,
    IngestionVersionConflictError,
    acknowledge_ingestion_checkpoint,
    acknowledge_ingestion_control,
    claim_ingestion_job,
    compute_ingestion_error_digest,
    fail_ingestion_job,
    heartbeat_ingestion_job,
    ingestion_retry_delay_seconds,
    make_ingestion_retry_ready,
    reap_expired_ingestion_leases,
    request_ingestion_cancel,
    request_ingestion_pause,
    requeue_ingestion_job,
    resume_ingestion_job,
    retry_ingestion_job,
)
from apps.knowledge.models import (
    ArtifactRevision,
    IngestionJob,
    KnowledgeArtifact,
    KnowledgeSource,
)
from apps.projects.models import Project
from apps.users.models import User


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class IngestionStateMachineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="wp201-state-owner")
        cls.project = Project.objects.create(name="WP-201 State Project", owner=cls.owner)

    def setUp(self):
        self.sequence = 0
        self.now = timezone.now()
        self.config = IngestionLeaseConfig(
            lease_seconds=30,
            retry_base_seconds=5,
            retry_max_seconds=60,
            watchdog_batch_size=10,
        )

    def label(self, prefix: str) -> str:
        self.sequence += 1
        return f"{prefix}-{self.sequence}"

    def profile(self) -> dict[str, object]:
        return ProcessingProfile(
            security_policy_version="security/1.0",
            mime_policy_version="mime/1.0",
            parser_registry_version="parser-registry/1.0",
            parser_route_policy_version="parser-route/1.0",
            tokenizer_version="tokenizer/1.0",
            dlp_policy_version="dlp/1.0",
        ).model_dump(mode="json")

    def source(self) -> KnowledgeSource:
        existing = KnowledgeSource.objects.filter(
            project=self.project,
            source_type="upload",
            source_key="manual_upload",
        ).first()
        if existing is not None:
            return existing
        return KnowledgeSource.objects.create(
            project=self.project,
            source_type="upload",
            source_key="manual_upload",
            display_name="Manual upload",
            status="active",
            created_by=self.owner,
        )

    def artifact(self, *, source: KnowledgeSource | None = None) -> KnowledgeArtifact:
        source = source or self.source()
        return KnowledgeArtifact.objects.create(
            project=self.project,
            source=source,
            external_id=self.label("artifact"),
            artifact_kind="document",
            title="Governed document",
            acl_mode="project",
            acl_snapshot=ACLSnapshot(mode="project", entries=()).model_dump(mode="json"),
            created_by=self.owner,
        )

    def revision(self, *, artifact: KnowledgeArtifact | None = None) -> ArtifactRevision:
        artifact = artifact or self.artifact()
        return ArtifactRevision.objects.create(
            project=self.project,
            artifact=artifact,
            revision_number=1,
            raw_content_hash=digest(self.label("raw")),
            raw_size=12,
            processing_profile=self.profile(),
            display_filename="spec.txt",
            created_by=self.owner,
        )

    def job(self, **overrides) -> IngestionJob:
        source = overrides.pop("source", None) or self.source()
        stage = overrides.get("stage", IngestionStage.RECEIVED.value)
        version = overrides.get("version", 1)
        overrides.setdefault(
            "checkpoint",
            IngestionCheckpoint(
                stage=IngestionStage.parse(stage),
                expected_version=version,
            ).model_dump(mode="json"),
        )
        values = {
            "project": self.project,
            "source": source,
            "requested_by": self.owner,
            "job_type": "upload",
            "request_fingerprint": digest(self.label("request")),
            "next_retry_at": self.now,
        }
        values.update(overrides)
        return IngestionJob.objects.create(**values)

    def running_job(self, **overrides) -> IngestionJob:
        overrides.setdefault("status", "running")
        overrides.setdefault("attempts", 1)
        overrides.setdefault("lease_owner", "worker-1")
        overrides.setdefault("lease_token", uuid.uuid4())
        overrides.setdefault("lease_expires_at", self.now + timedelta(seconds=30))
        overrides.setdefault("heartbeat_at", self.now)
        overrides.setdefault("started_at", self.now)
        return self.job(**overrides)

    def claim(self, job: IngestionJob, **overrides):
        values = {
            "job_uid": job.uid,
            "expected_version": job.version,
            "worker_id": "worker-1",
            "config": self.config,
            "now": self.now,
        }
        values.update(overrides)
        return claim_ingestion_job(**values)

    def test_claim_and_heartbeat_commit_cas_lease_and_checkpoint(self):
        source = self.source()
        artifact = self.artifact(source=source)
        revision = self.revision(artifact=artifact)
        job = self.job(source=source, artifact=artifact, revision=revision)

        claim = self.claim(job)
        job.refresh_from_db()

        self.assertEqual(claim.job_uid, job.uid)
        self.assertEqual(claim.version, 2)
        self.assertEqual(claim.attempt, 1)
        self.assertEqual(claim.stage, IngestionStage.RECEIVED.value)
        self.assertEqual(claim.lease_token.version, 4)
        self.assertEqual(job.status, "running")
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.version, 2)
        self.assertEqual(job.checkpoint["expected_version"], 2)
        self.assertEqual(job.started_at, self.now)
        self.assertEqual(job.lease_expires_at, self.now + timedelta(seconds=30))

        heartbeat_ingestion_job(
            job_uid=job.uid,
            expected_version=2,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            config=self.config,
            now=self.now + timedelta(seconds=5),
        )
        job.refresh_from_db()
        self.assertEqual(job.version, 3)
        self.assertEqual(job.checkpoint["expected_version"], 3)
        self.assertEqual(job.heartbeat_at, self.now + timedelta(seconds=5))
        self.assertEqual(job.lease_expires_at, self.now + timedelta(seconds=35))

    def test_claim_rejects_invalid_or_unavailable_inputs_without_echoing_them(self):
        future = self.job(
            status="retry_wait",
            next_retry_at=self.now + timedelta(seconds=1),
        )
        exhausted = self.job(attempts=2, max_attempts=2)
        paused = self.job(status="paused")

        cases = (
            (
                IngestionValidationError,
                {"job_uid": "not-a-job-uid", "expected_version": 1, "worker_id": "worker-1"},
                "not-a-job-uid",
            ),
            (
                IngestionValidationError,
                {"job_uid": future.uid, "expected_version": True, "worker_id": "worker-1"},
                "True",
            ),
            (
                IngestionValidationError,
                {"job_uid": future.uid, "expected_version": 1, "worker_id": "bad worker"},
                "bad worker",
            ),
            (
                IngestionTransitionError,
                {"job_uid": future.uid, "expected_version": 1, "worker_id": "worker-1", "now": self.now},
                str(future.uid),
            ),
            (
                IngestionTransitionError,
                {"job_uid": exhausted.uid, "expected_version": 1, "worker_id": "worker-1", "now": self.now},
                str(exhausted.uid),
            ),
            (
                IngestionTransitionError,
                {"job_uid": paused.uid, "expected_version": 1, "worker_id": "worker-1", "now": self.now},
                str(paused.uid),
            ),
        )
        for exception_type, kwargs, private_input in cases:
            with self.subTest(exception=exception_type.__name__, private_input=private_input):
                with self.assertRaises(exception_type) as caught:
                    claim_ingestion_job(config=self.config, **kwargs)
                self.assertNotIn(private_input, str(caught.exception))

    def test_lease_guards_reject_version_owner_token_and_expiry_mismatches(self):
        job = self.job()
        claim = self.claim(job)
        other_token = uuid.uuid4()
        calls = (
            (IngestionVersionConflictError, 1, "worker-1", claim.lease_token, self.now),
            (IngestionLeaseRejectedError, 2, "worker-2", claim.lease_token, self.now),
            (IngestionLeaseRejectedError, 2, "worker-1", other_token, self.now),
            (
                IngestionLeaseRejectedError,
                2,
                "worker-1",
                claim.lease_token,
                claim.lease_expires_at,
            ),
        )
        for exception_type, version, worker, lease_token, current in calls:
            with self.subTest(exception=exception_type.__name__, worker=worker):
                with self.assertRaises(exception_type) as caught:
                    heartbeat_ingestion_job(
                        job_uid=job.uid,
                        expected_version=version,
                        worker_id=worker,
                        lease_token=lease_token,
                        config=self.config,
                        now=current,
                    )
                diagnostic = str(caught.exception)
                self.assertNotIn(str(job.uid), diagnostic)
                self.assertNotIn(str(lease_token), diagnostic)
                self.assertNotIn(worker, diagnostic)

    def test_checkpoint_ack_is_strict_server_hashed_and_stage_monotonic(self):
        job = self.job()
        claim = self.claim(job)
        supplied = IngestionCheckpoint(
            stage=IngestionStage.RECEIVED,
            batch_offset=4,
            batch_count=2,
            expected_version=1,
        ).model_dump(mode="json")
        stats = IngestionStats(bytes_received=12).model_dump(mode="json")

        acknowledge_ingestion_checkpoint(
            job_uid=job.uid,
            expected_version=claim.version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            target_stage=IngestionStage.QUARANTINED,
            checkpoint=supplied,
            stats=stats,
            now=self.now,
        )
        job.refresh_from_db()
        self.assertEqual(job.stage, "quarantined")
        self.assertEqual(job.version, 3)
        self.assertEqual(job.checkpoint["stage"], "quarantined")
        self.assertEqual(job.checkpoint["expected_version"], 3)
        self.assertEqual(job.checkpoint["batch_offset"], 4)
        self.assertEqual(job.stats["bytes_received"], 12)
        self.assertEqual(job.checkpoint_hash, IngestionCheckpoint.model_validate(job.checkpoint).canonical_hash)
        self.assertEqual(job.stats_hash, IngestionStats.model_validate(job.stats).canonical_hash)

        with self.assertRaises(IngestionTransitionError):
            acknowledge_ingestion_checkpoint(
                job_uid=job.uid,
                expected_version=3,
                worker_id=claim.lease_owner,
                lease_token=claim.lease_token,
                target_stage=IngestionStage.RECEIVED,
                now=self.now,
            )
        with self.assertRaises(IngestionTransitionError):
            acknowledge_ingestion_checkpoint(
                job_uid=job.uid,
                expected_version=3,
                worker_id=claim.lease_owner,
                lease_token=claim.lease_token,
                target_stage=IngestionStage.RAW_STORED,
                now=self.now,
            )
        job.refresh_from_db()
        self.assertEqual(job.version, 3)

    def test_checkpoint_ack_rejects_unknown_fields_stats_shape_and_reserved_completion(self):
        job = self.running_job(stage="projection_enqueued")
        base = dict(job.checkpoint)
        base["unapproved"] = 1
        with self.assertRaises(IngestionValidationError):
            acknowledge_ingestion_checkpoint(
                job_uid=job.uid,
                expected_version=1,
                worker_id="worker-1",
                lease_token=job.lease_token,
                target_stage="projection_enqueued",
                checkpoint=base,
                now=self.now,
            )
        invalid_stats = dict(job.stats)
        invalid_stats["warnings"] = "1"
        with self.assertRaises(IngestionValidationError):
            acknowledge_ingestion_checkpoint(
                job_uid=job.uid,
                expected_version=1,
                worker_id="worker-1",
                lease_token=job.lease_token,
                target_stage="projection_enqueued",
                stats=invalid_stats,
                now=self.now,
            )
        with self.assertRaises(IngestionTransitionError):
            acknowledge_ingestion_checkpoint(
                job_uid=job.uid,
                expected_version=1,
                worker_id="worker-1",
                lease_token=job.lease_token,
                target_stage="completed",
                now=self.now,
            )

    def test_pause_cancel_safe_checkpoint_resume_and_terminal_rules(self):
        pause_job = self.job()
        claim = self.claim(pause_job)
        request_ingestion_pause(
            job_uid=pause_job.uid,
            expected_version=claim.version,
            now=self.now,
        )
        pause_job.refresh_from_db()
        self.assertEqual(pause_job.status, "pause_requested")
        self.assertEqual(pause_job.version, 3)
        self.assertEqual(pause_job.lease_token, claim.lease_token)
        self.assertEqual(pause_job.checkpoint["expected_version"], 3)

        heartbeat_ingestion_job(
            job_uid=pause_job.uid,
            expected_version=3,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            config=self.config,
            now=self.now + timedelta(seconds=1),
        )
        acknowledge_ingestion_control(
            job_uid=pause_job.uid,
            expected_version=4,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            now=self.now + timedelta(seconds=1),
        )
        pause_job.refresh_from_db()
        self.assertEqual(pause_job.status, "paused")
        self.assertEqual(pause_job.version, 5)
        self.assertIsNone(pause_job.lease_token)
        resume_ingestion_job(
            job_uid=pause_job.uid,
            expected_version=5,
            now=self.now,
        )
        pause_job.refresh_from_db()
        self.assertEqual(pause_job.status, "queued")
        self.assertEqual(pause_job.version, 6)

        direct_pause = self.job(status="retry_wait")
        request_ingestion_pause(
            job_uid=direct_pause.uid,
            expected_version=1,
            now=self.now,
        )
        direct_pause.refresh_from_db()
        self.assertEqual(direct_pause.status, "paused")

        cancelled = self.job()
        request_ingestion_cancel(
            job_uid=cancelled.uid,
            expected_version=1,
            now=self.now,
        )
        cancelled.refresh_from_db()
        self.assertEqual(cancelled.status, "cancelled")
        self.assertEqual(cancelled.completed_at, self.now)
        with self.assertRaises(IngestionTransitionError):
            resume_ingestion_job(
                job_uid=cancelled.uid,
                expected_version=2,
                now=self.now,
            )

        cancel_job = self.job()
        cancel_claim = self.claim(cancel_job)
        request_ingestion_cancel(
            job_uid=cancel_job.uid,
            expected_version=cancel_claim.version,
            now=self.now,
        )
        acknowledge_ingestion_control(
            job_uid=cancel_job.uid,
            expected_version=3,
            worker_id=cancel_claim.lease_owner,
            lease_token=cancel_claim.lease_token,
            now=self.now,
        )
        cancel_job.refresh_from_db()
        self.assertEqual(cancel_job.status, "cancelled")
        self.assertEqual(cancel_job.completed_at, self.now)

    def test_retry_failure_and_ready_transition_store_only_safe_evidence(self):
        job = self.job()
        claim = self.claim(job)
        error = RuntimeError("untrusted diagnostic detail")
        expected_digest = compute_ingestion_error_digest(error)
        delay = ingestion_retry_delay_seconds(
            job_uid=job.uid,
            attempts=1,
            config=self.config,
        )
        self.assertEqual(
            delay,
            ingestion_retry_delay_seconds(
                job_uid=job.uid,
                attempts=1,
                config=self.config,
            ),
        )

        retry_ingestion_job(
            job_uid=job.uid,
            expected_version=claim.version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            error_code="parser_unavailable",
            error=error,
            config=self.config,
            now=self.now,
        )
        job.refresh_from_db()
        self.assertEqual(job.status, "retry_wait")
        self.assertEqual(job.version, 3)
        self.assertEqual(job.safe_error_code, "parser_unavailable")
        self.assertEqual(job.safe_error_digest, expected_digest)
        self.assertEqual(job.next_retry_at, self.now + timedelta(seconds=delay))
        self.assertIsNone(job.lease_token)
        self.assertNotIn("untrusted diagnostic detail", str(job.__dict__))

        with self.assertRaises(IngestionTransitionError):
            make_ingestion_retry_ready(
                job_uid=job.uid,
                expected_version=3,
                now=job.next_retry_at - timedelta(microseconds=1),
            )
        make_ingestion_retry_ready(
            job_uid=job.uid,
            expected_version=3,
            now=job.next_retry_at,
        )
        job.refresh_from_db()
        self.assertEqual(job.status, "queued")
        self.assertEqual(job.version, 4)

        permanent = self.job()
        permanent_claim = self.claim(permanent)
        fail_ingestion_job(
            job_uid=permanent.uid,
            expected_version=permanent_claim.version,
            worker_id=permanent_claim.lease_owner,
            lease_token=permanent_claim.lease_token,
            error_code="unsupported_format",
            error=ValueError("untrusted permanent detail"),
            now=self.now,
        )
        permanent.refresh_from_db()
        self.assertEqual(permanent.status, "failed")
        self.assertEqual(permanent.completed_at, self.now)
        self.assertIsNone(permanent.lease_token)
        self.assertNotIn("untrusted permanent detail", str(permanent.__dict__))

    def test_watchdog_retries_or_dead_letters_and_rejects_stale_worker(self):
        retry_job = self.job(max_attempts=2)
        retry_claim = self.claim(retry_job)
        dead_job = self.job(max_attempts=1)
        dead_claim = self.claim(dead_job)
        recovered = reap_expired_ingestion_leases(
            config=self.config,
            now=self.now + timedelta(seconds=31),
        )
        self.assertEqual(set(recovered), {retry_job.uid, dead_job.uid})

        retry_job.refresh_from_db()
        dead_job.refresh_from_db()
        self.assertEqual(retry_job.status, "retry_wait")
        self.assertEqual(dead_job.status, "dead_letter")
        self.assertEqual(retry_job.attempts, 1)
        self.assertEqual(dead_job.attempts, 1)
        self.assertEqual(retry_job.safe_error_code, "lease_expired")
        self.assertEqual(dead_job.safe_error_code, "lease_expired")
        self.assertEqual(retry_job.version, 3)
        self.assertEqual(dead_job.version, 3)

        with self.assertRaises(IngestionLeaseRejectedError):
            acknowledge_ingestion_checkpoint(
                job_uid=retry_job.uid,
                expected_version=retry_job.version,
                worker_id=retry_claim.lease_owner,
                lease_token=retry_claim.lease_token,
                target_stage="received",
                now=self.now + timedelta(seconds=31),
            )
        with self.assertRaises(IngestionLeaseRejectedError):
            heartbeat_ingestion_job(
                job_uid=dead_job.uid,
                expected_version=dead_job.version,
                worker_id=dead_claim.lease_owner,
                lease_token=dead_claim.lease_token,
                config=self.config,
                now=self.now + timedelta(seconds=31),
            )

    def test_failed_and_dead_letter_requeue_requires_usable_actor_and_reason(self):
        failed = self.job(
            status="failed",
            completed_at=self.now,
            safe_error_code="unsupported_format",
            safe_error_digest=digest("failed"),
        )
        dead = self.job(
            status="dead_letter",
            attempts=2,
            max_attempts=2,
            completed_at=self.now,
            safe_error_code="lease_expired",
            safe_error_digest=digest("dead"),
        )
        unsaved = User(username="unsaved-operator")
        inactive = User.objects.create_user(username="inactive-operator", is_active=False)

        for actor in (unsaved, inactive):
            with self.subTest(actor=actor.username):
                with self.assertRaises(IngestionValidationError):
                    requeue_ingestion_job(
                        job_uid=failed.uid,
                        expected_version=1,
                        actor=actor,
                        reason_code="operator_requeue",
                        now=self.now,
                    )

        requeue_ingestion_job(
            job_uid=dead.uid,
            expected_version=1,
            actor=self.owner,
            reason_code="operator_requeue",
            now=self.now,
        )
        dead.refresh_from_db()
        self.assertEqual(dead.status, "queued")
        self.assertEqual(dead.attempts, 0)
        self.assertEqual(dead.version, 2)
        self.assertEqual(dead.requeue_actor, self.owner)
        self.assertEqual(dead.requeue_reason, "operator_requeue")
        self.assertEqual(dead.requeue_count, 1)
        self.assertIsNone(dead.completed_at)

        cancelled = self.job(status="cancelled", completed_at=self.now)
        with self.assertRaises(IngestionTransitionError):
            requeue_ingestion_job(
                job_uid=cancelled.uid,
                expected_version=1,
                actor=self.owner,
                reason_code="operator_requeue",
                now=self.now,
            )

    def test_module_has_fixed_lock_order_and_no_external_execution_imports(self):
        source = inspect.getsource(state_machine)
        lock_function = inspect.getsource(state_machine._locked_ingestion_job)
        artifact_lock = lock_function.index("KnowledgeArtifact.objects")
        revision_lock = lock_function.index("ArtifactRevision.objects")
        job_lock = lock_function.index("IngestionJob.objects.using", artifact_lock + 1)
        self.assertLess(artifact_lock, revision_lock)
        self.assertLess(revision_lock, job_lock)

        imported_roots = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])
        self.assertTrue(
            imported_roots.isdisjoint(
                {"celery", "logging", "requests", "socket", "urllib"}
            )
        )
