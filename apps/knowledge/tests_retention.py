"""WP-201 exact-object retention service and runbook command coverage."""

from __future__ import annotations

import io
from dataclasses import fields
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.knowledge.artifacts import ArtifactManifest, ArtifactStorageAdapter, ArtifactType
from apps.knowledge.contracts import (
    IngestionCheckpoint,
    IngestionJobStatus,
    IngestionStage,
    ProcessingProfile,
)
from apps.knowledge.ingestion.retention import (
    RetentionCandidate,
    RetentionObjectKind,
    RetentionValidationError,
    execute_retention_cleanup,
    plan_retention_cleanup,
)
from apps.knowledge.ingestion.state_machine import request_ingestion_cancel
from apps.knowledge.ingestion.upload_security import UploadIngestionConfig, receive_upload
from apps.knowledge.models import ArtifactRevision, IngestionJob
from apps.knowledge.tests_ingestion_upload_security import GuardedUploadStream, MemoryStorage, adapter
from apps.projects.models import Project
from apps.users.models import User


class RetentionCleanupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="wp201-retention-owner")
        cls.project = Project.objects.create(name="WP-201 Retention", owner=cls.owner)

    def setUp(self):
        self.now = timezone.now()
        self.cutoff = self.now - timedelta(hours=1)
        self.quarantine = MemoryStorage()
        self.permanent = MemoryStorage()
        self.config = UploadIngestionConfig(max_upload_bytes=64)

    @staticmethod
    def profile() -> dict[str, object]:
        return ProcessingProfile(
            security_policy_version="security/1.0",
            mime_policy_version="mime/1.0",
            parser_registry_version="parser-registry/1.0",
            parser_route_policy_version="parser-route/1.0",
            tokenizer_version="tokenizer/1.0",
            dlp_policy_version="dlp/1.0",
        ).model_dump(mode="json")

    def receipt(self, data: bytes = b"%PDF-retention"):
        return receive_upload(
            stream=GuardedUploadStream(data),
            filename="retention.pdf",
            title="Retention fixture",
            processing_profile=self.profile(),
            project=self.project,
            requested_by=self.owner,
            quarantine_storage=adapter(self.quarantine),
            config=self.config,
        )

    def cancel(self, job_uid):
        job = IngestionJob.objects.get(pk=job_uid)
        return request_ingestion_cancel(
            job_uid=job.uid,
            expected_version=job.version,
            now=self.now - timedelta(hours=2),
        )

    @staticmethod
    def set_security_validated(job_uid, revision_uid):
        revision = ArtifactRevision.objects.get(pk=revision_uid)
        revision.detected_mime = "application/pdf"
        revision.save(update_fields=("detected_mime", "updated_at"))
        job = IngestionJob.objects.get(pk=job_uid)
        checkpoint = IngestionCheckpoint.model_validate(job.checkpoint).model_dump(mode="json")
        checkpoint["stage"] = IngestionStage.SECURITY_VALIDATED.value
        job.stage = IngestionStage.SECURITY_VALIDATED.value
        job.checkpoint = checkpoint
        job.save(update_fields=("stage", "checkpoint", "updated_at"))

    def test_dry_run_is_safe_and_exact_quarantine_cleanup_is_idempotent(self):
        receipt = self.receipt()
        self.cancel(receipt.job_uid)

        candidate = plan_retention_cleanup(
            job_uid=receipt.job_uid,
            object_kind=RetentionObjectKind.QUARANTINE,
            cutoff=self.cutoff,
            config=self.config,
        )

        self.assertEqual(
            {field.name for field in fields(RetentionCandidate)},
            {"job_uid", "job_version", "object_kind", "completed_at"},
        )
        self.assertEqual(len(self.quarantine.objects), 1)
        with self.assertRaises(RetentionValidationError):
            execute_retention_cleanup(
                job_uid=receipt.job_uid,
                object_kind=RetentionObjectKind.QUARANTINE,
                cutoff=self.cutoff,
                expected_job_version=candidate.job_version + 1,
                config=self.config,
                storage=adapter(self.quarantine),
            )
        first = execute_retention_cleanup(
            job_uid=receipt.job_uid,
            object_kind=RetentionObjectKind.QUARANTINE,
            cutoff=self.cutoff,
            expected_job_version=candidate.job_version,
            config=self.config,
            storage=adapter(self.quarantine),
        )
        second = execute_retention_cleanup(
            job_uid=receipt.job_uid,
            object_kind=RetentionObjectKind.QUARANTINE,
            cutoff=self.cutoff,
            expected_job_version=candidate.job_version,
            config=self.config,
            storage=adapter(self.quarantine),
        )
        self.assertEqual((first.result_code, second.result_code), ("deleted", "already_absent"))
        self.assertEqual(IngestionJob.objects.get(pk=receipt.job_uid).version, candidate.job_version)

    def test_active_requeueable_and_fresh_jobs_are_rejected_without_storage_access(self):
        receipt = self.receipt()
        for status, completed_at in (
            (IngestionJobStatus.QUEUED.value, None),
            (IngestionJobStatus.FAILED.value, self.now - timedelta(hours=2)),
            (IngestionJobStatus.DEAD_LETTER.value, self.now - timedelta(hours=2)),
            (IngestionJobStatus.CANCELLED.value, self.now),
        ):
            with self.subTest(status=status, completed_at=completed_at):
                IngestionJob.objects.filter(pk=receipt.job_uid).update(
                    status=status,
                    completed_at=completed_at,
                )
                with self.assertRaises(RetentionValidationError):
                    plan_retention_cleanup(
                        job_uid=receipt.job_uid,
                        object_kind=RetentionObjectKind.QUARANTINE,
                        cutoff=self.cutoff,
                        config=self.config,
                    )
        self.assertEqual(self.quarantine.delete_calls, [])

    def test_cancelled_security_stage_deletes_only_the_derived_permanent_orphan(self):
        data = b"%PDF-permanent-orphan"
        receipt = self.receipt(data)
        job = IngestionJob.objects.get(pk=receipt.job_uid)
        quarantine_manifest = ArtifactManifest.model_validate(job.quarantine_manifest)
        permanent_manifest = ArtifactStorageAdapter(
            storage_resolver=lambda _alias: self.permanent
        ).put(
            stream=io.BytesIO(data),
            project_uid=self.project.uid,
            artifact_type=ArtifactType.SOURCE_RAW,
            artifact_uid=quarantine_manifest.artifact_uid,
            created_at=quarantine_manifest.created_at,
            content_type="application/pdf",
            storage_alias=self.config.permanent_alias,
            max_bytes=self.config.max_upload_bytes,
        )
        self.set_security_validated(receipt.job_uid, receipt.revision_uid)
        self.cancel(receipt.job_uid)

        candidate = plan_retention_cleanup(
            job_uid=receipt.job_uid,
            object_kind=RetentionObjectKind.PERMANENT_ORPHAN,
            cutoff=self.cutoff,
            config=self.config,
        )
        result = execute_retention_cleanup(
            job_uid=receipt.job_uid,
            object_kind=RetentionObjectKind.PERMANENT_ORPHAN,
            cutoff=self.cutoff,
            expected_job_version=candidate.job_version,
            config=self.config,
            storage=adapter(self.permanent),
        )
        self.assertEqual(result.result_code, "deleted")
        self.assertNotIn(permanent_manifest.storage_key, self.permanent.objects)
        self.assertEqual(len(self.quarantine.objects), 1)

    def test_command_defaults_to_storage_free_dry_run_and_omits_manifest_data(self):
        receipt = self.receipt()
        self.cancel(receipt.job_uid)
        output = io.StringIO()

        call_command(
            "knowledge_retention",
            job_uid=str(receipt.job_uid),
            kind=RetentionObjectKind.QUARANTINE.value,
            cutoff=self.cutoff.isoformat(),
            stdout=output,
        )

        rendered = output.getvalue()
        job = IngestionJob.objects.get(pk=receipt.job_uid)
        manifest = ArtifactManifest.model_validate(job.quarantine_manifest)
        self.assertIn("result=eligible", rendered)
        self.assertIn(str(receipt.job_uid), rendered)
        self.assertNotIn(manifest.storage_key, rendered)
        self.assertNotIn(manifest.sha256, rendered)
        self.assertEqual(self.quarantine.delete_calls, [])
