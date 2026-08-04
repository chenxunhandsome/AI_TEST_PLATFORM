"""WP-201 action 6 streaming receipt, quarantine, and security coverage."""

from __future__ import annotations

import ast
import hashlib
import inspect
import io
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock, skipUnless

from django.core.files.storage import Storage
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.knowledge.artifacts import ARTIFACT_STREAM_CHUNK_BYTES, ArtifactStorageAdapter
from apps.knowledge.contracts import ProcessingProfile
from apps.knowledge.ingestion import upload_security
from apps.knowledge.ingestion.state_machine import (
    IngestionLeaseConfig,
    IngestionLeaseRejectedError,
    claim_ingestion_job,
    make_ingestion_retry_ready,
    retry_ingestion_job,
)
from apps.knowledge.ingestion.upload_security import (
    ContainerVerdict,
    MalwareScanResult,
    MalwareVerdict,
    MimeDetectionResult,
    UploadCompensationError,
    UploadIdempotencyConflictError,
    UploadIngestionConfig,
    UploadSecurityRegistry,
    UploadValidationError,
    process_upload_security,
    receive_upload,
)
from apps.knowledge.models import ArtifactRevision, IngestionJob, KnowledgeArtifact, KnowledgeSource
from apps.projects.models import Project
from apps.users.models import User


class GuardedUploadStream:
    def __init__(self, data: bytes, *, fail_after_reads: int | None = None) -> None:
        self.buffer = io.BytesIO(data)
        self.fail_after_reads = fail_after_reads
        self.read_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        if size != ARTIFACT_STREAM_CHUNK_BYTES:
            raise AssertionError("upload receipt must use the fixed artifact chunk size")
        self.read_sizes.append(size)
        if self.fail_after_reads is not None and len(self.read_sizes) > self.fail_after_reads:
            raise OSError("untrusted interrupted stream detail")
        return self.buffer.read(size)


class TrackingFile(io.BytesIO):
    def __init__(self, data: bytes, read_sizes: list[int]) -> None:
        super().__init__(data)
        self.read_sizes = read_sizes

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return super().read(size)


class MemoryStorage(Storage):
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.save_calls: list[str] = []
        self.delete_calls: list[str] = []
        self.open_read_sizes: list[int] = []
        self.path_calls = 0

    def exists(self, name: str) -> bool:
        return name in self.objects

    def open(self, name: str, mode: str = "rb") -> TrackingFile:
        if mode != "rb" or name not in self.objects:
            raise FileNotFoundError(name)
        return TrackingFile(self.objects[name], self.open_read_sizes)

    def save(self, name: str, content: object, max_length: int | None = None) -> str:
        self.save_calls.append(name)
        reader = getattr(content, "read")
        seek = getattr(content, "seek")
        seek(0)
        chunks: list[bytes] = []
        while True:
            chunk = reader(8192)
            if not chunk:
                break
            chunks.append(chunk)
        self.objects[name] = b"".join(chunks)
        return name

    def delete(self, name: str) -> None:
        self.delete_calls.append(name)
        self.objects.pop(name, None)

    def path(self, name: str) -> str:
        self.path_calls += 1
        raise AssertionError("ingestion must never request a storage path")


class WriteThenFailOnceStorage(MemoryStorage):
    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    def save(self, name: str, content: object, max_length: int | None = None) -> str:
        saved = super().save(name, content, max_length=max_length)
        if not self.failed:
            self.failed = True
            raise OSError("untrusted backend detail")
        return saved


class UndeletableStorage(MemoryStorage):
    def delete(self, name: str) -> None:
        self.delete_calls.append(name)


class CallbackStorage(MemoryStorage):
    def __init__(self) -> None:
        super().__init__()
        self.callback = None

    def save(self, name: str, content: object, max_length: int | None = None) -> str:
        saved = super().save(name, content, max_length=max_length)
        if self.callback is not None:
            callback, self.callback = self.callback, None
            callback()
        return saved


class FakeMimeDetector:
    def __init__(self, result: object, *, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0
        self.filenames: list[str] = []
        self.read_sizes: list[int] = []

    def detect(self, stream, *, display_filename: str):
        self.calls += 1
        self.filenames.append(display_filename)
        if self.error is not None:
            raise self.error
        while True:
            chunk = stream.read(ARTIFACT_STREAM_CHUNK_BYTES)
            self.read_sizes.append(ARTIFACT_STREAM_CHUNK_BYTES)
            if not chunk:
                break
        return self.result


class FakeMalwareScanner:
    def __init__(self, result: object, *, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0
        self.detected_mimes: list[str] = []
        self.read_sizes: list[int] = []

    def scan(self, stream, *, detected_mime: str):
        self.calls += 1
        self.detected_mimes.append(detected_mime)
        if self.error is not None:
            raise self.error
        while True:
            chunk = stream.read(ARTIFACT_STREAM_CHUNK_BYTES)
            self.read_sizes.append(ARTIFACT_STREAM_CHUNK_BYTES)
            if not chunk:
                break
        return self.result


def adapter(storage: Storage) -> ArtifactStorageAdapter:
    return ArtifactStorageAdapter(storage_resolver=lambda alias: storage)


class UploadSecurityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="wp201-upload-owner")
        cls.project = Project.objects.create(name="WP-201 Upload Project", owner=cls.owner)
        cls.other_project = Project.objects.create(name="WP-201 Other Upload", owner=cls.owner)

    def setUp(self):
        self.now = timezone.now()
        self.quarantine = MemoryStorage()
        self.permanent = MemoryStorage()
        self.config = UploadIngestionConfig(
            max_upload_bytes=64,
            quarantine_alias="knowledge_quarantine",
            permanent_alias="knowledge_raw",
        )
        self.lease_config = IngestionLeaseConfig(
            lease_seconds=30,
            retry_base_seconds=1,
            retry_max_seconds=4,
            watchdog_batch_size=10,
        )

    def test_default_upload_limit_matches_the_fifty_mib_contract(self):
        self.assertEqual(UploadIngestionConfig().max_upload_bytes, 50 * 1024 * 1024)

    def profile(self, **overrides) -> dict[str, object]:
        values = {
            "security_policy_version": "security/1.0",
            "mime_policy_version": "mime/1.0",
            "parser_registry_version": "parser-registry/1.0",
            "parser_route_policy_version": "parser-route/1.0",
            "tokenizer_version": "tokenizer/1.0",
            "dlp_policy_version": "dlp/1.0",
        }
        values.update(overrides)
        return ProcessingProfile(**values).model_dump(mode="json")

    def receipt(self, data: bytes = b"%PDF-safe", **overrides):
        values = {
            "stream": GuardedUploadStream(data),
            "filename": "../reports/spec.pdf",
            "title": "  Governed   specification  ",
            "processing_profile": self.profile(),
            "project": self.project,
            "requested_by": self.owner,
            "quarantine_storage": adapter(self.quarantine),
            "config": self.config,
            "declared_length": 1,
            "idempotency_key": None,
            "artifact_uid": None,
            "artifact_kind": "document",
            "now": self.now,
        }
        values.update(overrides)
        return receive_upload(**values)

    def claim(self, receipt, *, now=None):
        return claim_ingestion_job(
            job_uid=receipt.job_uid,
            expected_version=1,
            worker_id="worker-1",
            config=self.lease_config,
            now=now or self.now,
        )

    def registry(self, *, mime_result=None, scan_result=None, mime_error=None, scan_error=None):
        detector = FakeMimeDetector(
            mime_result
            or MimeDetectionResult(
                detected_mime="application/pdf",
                container_verdict=ContainerVerdict.SAFE,
            ),
            error=mime_error,
        )
        scanner = FakeMalwareScanner(
            scan_result or MalwareScanResult(verdict=MalwareVerdict.CLEAN),
            error=scan_error,
        )
        registry = UploadSecurityRegistry(
            mime_policy_version="mime/1.0",
            security_policy_version="security/1.0",
            detector=detector,
            scanner=scanner,
        )
        return registry, detector, scanner

    def process(self, receipt, claim, registry, **overrides):
        values = {
            "job_uid": receipt.job_uid,
            "expected_version": claim.version,
            "worker_id": claim.lease_owner,
            "lease_token": claim.lease_token,
            "registry": registry,
            "quarantine_storage": adapter(self.quarantine),
            "permanent_storage": adapter(self.permanent),
            "config": self.config,
            "lease_config": self.lease_config,
            "now": self.now,
        }
        values.update(overrides)
        return process_upload_security(**values)

    def test_receipt_streams_to_quarantine_and_creates_reference_only_records(self):
        stream = GuardedUploadStream(b"%PDF-safe")
        receipt = self.receipt(stream=stream, declared_length=None)
        job = IngestionJob.objects.get(pk=receipt.job_uid)
        revision = ArtifactRevision.objects.get(pk=receipt.revision_uid)
        artifact = KnowledgeArtifact.objects.get(pk=receipt.artifact_uid)
        source = KnowledgeSource.objects.get(pk=job.source_id)

        self.assertFalse(receipt.deduplicated)
        self.assertEqual(receipt.status, "queued")
        self.assertEqual(source.source_key, "manual_upload")
        self.assertEqual(artifact.external_id, f"sha256:{revision.raw_content_hash}")
        self.assertEqual(artifact.title, "Governed specification")
        self.assertEqual(revision.display_filename, "spec.pdf")
        self.assertEqual(revision.status, "pending_security")
        self.assertEqual(job.stage, "quarantined")
        self.assertEqual(job.checkpoint["stage"], "quarantined")
        self.assertEqual(job.checkpoint["manifest_uid"], job.quarantine_manifest["artifact_uid"])
        self.assertEqual(job.stats["bytes_received"], len(b"%PDF-safe"))
        self.assertEqual(len(self.quarantine.objects), 1)
        key = next(iter(self.quarantine.objects))
        self.assertNotIn("spec", key)
        self.assertNotIn("Governed", key)
        self.assertTrue(all(size == ARTIFACT_STREAM_CHUNK_BYTES for size in stream.read_sizes))

    def test_declared_and_actual_size_empty_and_interrupted_streams_fail_safely(self):
        preflight = GuardedUploadStream(b"x")
        with self.assertRaises(UploadValidationError):
            self.receipt(stream=preflight, declared_length=65)
        self.assertEqual(preflight.read_sizes, [])

        with self.assertRaises(UploadValidationError):
            self.receipt(data=b"")
        self.assertEqual(self.quarantine.objects, {})

        self.receipt(data=b"x" * 64)
        with self.assertRaises(UploadValidationError):
            self.receipt(data=b"x" * 65)

        interrupted_storage = MemoryStorage()
        interrupted = GuardedUploadStream(b"content", fail_after_reads=0)
        with self.assertRaises(UploadValidationError) as caught:
            self.receipt(
                stream=interrupted,
                quarantine_storage=adapter(interrupted_storage),
            )
        self.assertNotIn("untrusted interrupted stream detail", str(caught.exception))
        self.assertEqual(interrupted_storage.objects, {})

    def test_partial_backend_write_and_database_failure_are_compensated(self):
        partial = WriteThenFailOnceStorage()
        with self.assertRaises(UploadValidationError):
            self.receipt(quarantine_storage=adapter(partial))
        self.assertEqual(partial.objects, {})

        with mock.patch.object(
            upload_security,
            "_create_or_reuse_upload_receipt",
            side_effect=RuntimeError("untrusted database detail"),
        ):
            with self.assertRaises(UploadValidationError) as caught:
                self.receipt()
        self.assertNotIn("untrusted database detail", str(caught.exception))
        self.assertEqual(self.quarantine.objects, {})

        undeletable = UndeletableStorage()
        with mock.patch.object(
            upload_security,
            "_create_or_reuse_upload_receipt",
            side_effect=RuntimeError("untrusted database detail"),
        ):
            with self.assertRaises(UploadCompensationError):
                self.receipt(quarantine_storage=adapter(undeletable))
        self.assertEqual(len(undeletable.objects), 1)

    def test_idempotency_and_revision_identity_reuse_without_persisting_raw_key(self):
        first = self.receipt(idempotency_key="client-retry-identity")
        second = self.receipt(idempotency_key="client-retry-identity")
        self.assertEqual(first.job_uid, second.job_uid)
        self.assertTrue(second.deduplicated)
        self.assertEqual(IngestionJob.objects.count(), 1)
        self.assertEqual(ArtifactRevision.objects.count(), 1)
        self.assertEqual(len(self.quarantine.objects), 1)
        job = IngestionJob.objects.get(pk=first.job_uid)
        self.assertNotEqual(job.idempotency_key_digest, "client-retry-identity")
        self.assertNotIn("client-retry-identity", str(job.__dict__))

        with self.assertRaises(UploadIdempotencyConflictError) as caught:
            self.receipt(
                data=b"different-content",
                idempotency_key="client-retry-identity",
            )
        self.assertNotIn("client-retry-identity", str(caught.exception))
        self.assertNotIn("different-content", str(caught.exception))
        self.assertEqual(IngestionJob.objects.count(), 1)
        self.assertEqual(len(self.quarantine.objects), 1)

        no_key = self.receipt(filename="renamed.pdf")
        self.assertEqual(no_key.job_uid, first.job_uid)
        self.assertTrue(no_key.deduplicated)

    def test_content_and_profile_identity_choose_artifact_and_revision(self):
        first = self.receipt(data=b"same-raw", title="Same title")
        profile_change = self.receipt(
            data=b"same-raw",
            title="Same title",
            processing_profile=self.profile(dlp_policy_version="dlp/2.0"),
        )
        other_content = self.receipt(data=b"other-raw", title="Same title")

        self.assertEqual(first.artifact_uid, profile_change.artifact_uid)
        self.assertNotEqual(first.revision_uid, profile_change.revision_uid)
        self.assertNotEqual(first.artifact_uid, other_content.artifact_uid)
        self.assertEqual(KnowledgeArtifact.objects.count(), 2)
        self.assertEqual(ArtifactRevision.objects.count(), 3)

    def test_explicit_artifact_is_project_and_upload_source_scoped(self):
        remote = KnowledgeSource.objects.create(
            project=self.project,
            source_type="jira",
            source_key="remote",
            display_name="Remote",
            status="active",
            created_by=self.owner,
        )
        remote_artifact = KnowledgeArtifact.objects.create(
            project=self.project,
            source=remote,
            external_id="remote-1",
            artifact_kind="document",
            title="Remote artifact",
            created_by=self.owner,
        )
        with self.assertRaises(UploadValidationError):
            self.receipt(artifact_uid=remote_artifact.uid)
        self.assertEqual(self.quarantine.objects, {})

        other_source = KnowledgeSource.objects.create(
            project=self.other_project,
            source_type="upload",
            source_key="manual_upload",
            display_name="Other manual upload",
            status="active",
            created_by=self.owner,
        )
        other_artifact = KnowledgeArtifact.objects.create(
            project=self.other_project,
            source=other_source,
            external_id="sha256:" + ("0" * 64),
            artifact_kind="document",
            title="Other project artifact",
            created_by=self.owner,
        )
        with self.assertRaises(UploadValidationError):
            self.receipt(artifact_uid=other_artifact.uid)
        self.assertEqual(self.quarantine.objects, {})

    def test_clean_security_flow_promotes_verified_bytes_and_deletes_quarantine(self):
        receipt = self.receipt()
        claim = self.claim(receipt)
        registry, detector, scanner = self.registry()

        result = self.process(receipt, claim, registry)
        job = IngestionJob.objects.get(pk=receipt.job_uid)
        revision = ArtifactRevision.objects.get(pk=receipt.revision_uid)

        self.assertEqual(result.status, "running")
        self.assertEqual(result.stage, "raw_stored")
        self.assertEqual(result.version, 4)
        self.assertFalse(result.cleanup_required)
        self.assertEqual(job.stage, "raw_stored")
        self.assertEqual(job.stats["bytes_stored"], revision.raw_size)
        self.assertEqual(revision.status, "processing")
        self.assertEqual(revision.detected_mime, "application/pdf")
        self.assertEqual(revision.raw_manifest["storage_alias"], "knowledge_raw")
        self.assertEqual(len(self.quarantine.objects), 0)
        self.assertEqual(len(self.permanent.objects), 1)
        self.assertEqual(detector.calls, 1)
        self.assertEqual(scanner.calls, 1)
        self.assertEqual(self.quarantine.path_calls, 0)
        self.assertEqual(self.permanent.path_calls, 0)

    def test_mime_container_and_malware_fail_closed_without_permanent_copy(self):
        cases = (
            (
                "mismatch.pdf",
                MimeDetectionResult(
                    detected_mime="image/png",
                    container_verdict=ContainerVerdict.SAFE,
                ),
                MalwareScanResult(verdict=MalwareVerdict.CLEAN),
                0,
            ),
            (
                "unsafe.pdf",
                MimeDetectionResult(
                    detected_mime="application/pdf",
                    container_verdict=ContainerVerdict.UNSAFE,
                ),
                MalwareScanResult(verdict=MalwareVerdict.CLEAN),
                0,
            ),
            (
                "infected.pdf",
                MimeDetectionResult(
                    detected_mime="application/pdf",
                    container_verdict=ContainerVerdict.SAFE,
                ),
                MalwareScanResult(verdict=MalwareVerdict.MALWARE),
                1,
            ),
        )
        for filename, mime_result, scan_result, expected_scan_calls in cases:
            with self.subTest(filename=filename):
                quarantine = MemoryStorage()
                permanent = MemoryStorage()
                receipt = self.receipt(
                    data=("%PDF-" + filename).encode("ascii"),
                    filename=filename,
                    quarantine_storage=adapter(quarantine),
                )
                claim = self.claim(receipt)
                registry, _, scanner = self.registry(
                    mime_result=mime_result,
                    scan_result=scan_result,
                )
                result = self.process(
                    receipt,
                    claim,
                    registry,
                    quarantine_storage=adapter(quarantine),
                    permanent_storage=adapter(permanent),
                )
                job = IngestionJob.objects.get(pk=receipt.job_uid)
                revision = ArtifactRevision.objects.get(pk=receipt.revision_uid)
                self.assertEqual(result.status, "failed")
                self.assertIn(revision.status, ("quarantined", "failed"))
                self.assertIsNone(revision.raw_manifest)
                self.assertEqual(permanent.objects, {})
                self.assertEqual(scanner.calls, expected_scan_calls)
                self.assertIsNotNone(job.safe_error_code)
                self.assertNotIn("image/png", str(job.__dict__))

        dangerous = self.receipt(
            data=b"%PDF-dangerous-name",
            filename="report.exe.pdf",
        )
        dangerous_claim = self.claim(dangerous)
        registry, detector, scanner = self.registry()
        result = self.process(dangerous, dangerous_claim, registry)
        self.assertEqual(result.status, "failed")
        self.assertEqual(detector.calls, 0)
        self.assertEqual(scanner.calls, 0)

    def test_unavailable_or_unknown_security_schedules_retry_without_raw_detail(self):
        cases = (
            (RuntimeError("untrusted detector detail"), None, None, None),
            (
                None,
                MimeDetectionResult(
                    detected_mime="application/pdf",
                    container_verdict=ContainerVerdict.UNKNOWN,
                ),
                None,
                None,
            ),
            (None, None, MalwareScanResult(verdict=MalwareVerdict.UNKNOWN), None),
            (None, None, None, RuntimeError("untrusted scanner detail")),
        )
        for case_index, (mime_error, mime_result, scan_result, scan_error) in enumerate(
            cases
        ):
            with self.subTest(case=(mime_error is not None, mime_result, scan_result)):
                quarantine = MemoryStorage()
                receipt = self.receipt(
                    data=f"%PDF-retry-{case_index}".encode("ascii"),
                    quarantine_storage=adapter(quarantine),
                )
                claim = self.claim(receipt)
                registry, _, _ = self.registry(
                    mime_error=mime_error,
                    mime_result=mime_result,
                    scan_result=scan_result,
                    scan_error=scan_error,
                )
                result = self.process(
                    receipt,
                    claim,
                    registry,
                    quarantine_storage=adapter(quarantine),
                )
                job = IngestionJob.objects.get(pk=receipt.job_uid)
                revision = ArtifactRevision.objects.get(pk=receipt.revision_uid)
                self.assertEqual(result.status, "retry_wait")
                self.assertEqual(job.stage, "quarantined")
                self.assertIsNone(revision.raw_manifest)
                self.assertNotIn("untrusted detector detail", str(job.__dict__))
                self.assertNotIn("untrusted scanner detail", str(job.__dict__))

        quarantine = MemoryStorage()
        receipt = self.receipt(
            data=b"%PDF-policy-mismatch",
            quarantine_storage=adapter(quarantine),
        )
        claim = self.claim(receipt)
        registry, detector, scanner = self.registry()
        mismatched = UploadSecurityRegistry(
            mime_policy_version="mime/2.0",
            security_policy_version=registry.security_policy_version,
            detector=detector,
            scanner=scanner,
        )
        result = self.process(
            receipt,
            claim,
            mismatched,
            quarantine_storage=adapter(quarantine),
        )
        self.assertEqual(result.status, "retry_wait")
        self.assertEqual(detector.calls, 0)
        self.assertEqual(scanner.calls, 0)

    def test_retry_after_permanent_copy_crash_resumes_without_rescanning(self):
        receipt = self.receipt()
        claim = self.claim(receipt)
        registry, detector, scanner = self.registry()
        flaky = WriteThenFailOnceStorage()

        first = self.process(
            receipt,
            claim,
            registry,
            permanent_storage=adapter(flaky),
        )
        self.assertEqual(first.status, "retry_wait")
        job = IngestionJob.objects.get(pk=receipt.job_uid)
        self.assertEqual(job.stage, "security_validated")
        self.assertEqual(detector.calls, 1)
        self.assertEqual(scanner.calls, 1)
        self.assertEqual(len(flaky.objects), 1)

        make_ingestion_retry_ready(
            job_uid=job.uid,
            expected_version=job.version,
            now=job.next_retry_at,
        )
        job.refresh_from_db()
        second_claim = claim_ingestion_job(
            job_uid=job.uid,
            expected_version=job.version,
            worker_id="worker-2",
            config=self.lease_config,
            now=job.next_retry_at,
        )
        second = self.process(
            receipt,
            second_claim,
            registry,
            permanent_storage=adapter(flaky),
            now=job.next_retry_at,
        )
        self.assertEqual(second.stage, "raw_stored")
        self.assertEqual(detector.calls, 1)
        self.assertEqual(scanner.calls, 1)

    def test_cleanup_failure_is_reported_and_stale_final_ack_cannot_mutate_revision(self):
        undeletable = UndeletableStorage()
        receipt = self.receipt(quarantine_storage=adapter(undeletable))
        claim = self.claim(receipt)
        registry, _, _ = self.registry()
        result = self.process(
            receipt,
            claim,
            registry,
            quarantine_storage=adapter(undeletable),
        )
        self.assertEqual(result.stage, "raw_stored")
        self.assertTrue(result.cleanup_required)
        self.assertEqual(len(undeletable.objects), 1)

        quarantine = MemoryStorage()
        receipt = self.receipt(
            data=b"%PDF-stale-worker-race",
            quarantine_storage=adapter(quarantine),
        )
        claim = self.claim(receipt)
        registry, _, _ = self.registry()
        racing = CallbackStorage()

        def expire_worker():
            retry_ingestion_job(
                job_uid=receipt.job_uid,
                expected_version=3,
                worker_id=claim.lease_owner,
                lease_token=claim.lease_token,
                error_code="worker_superseded",
                error=RuntimeError("untrusted race detail"),
                config=self.lease_config,
                now=self.now,
            )

        racing.callback = expire_worker
        with self.assertRaises(IngestionLeaseRejectedError):
            self.process(
                receipt,
                claim,
                registry,
                quarantine_storage=adapter(quarantine),
                permanent_storage=adapter(racing),
            )
        revision = ArtifactRevision.objects.get(pk=receipt.revision_uid)
        job = IngestionJob.objects.get(pk=receipt.job_uid)
        self.assertIsNone(revision.raw_manifest)
        self.assertEqual(job.status, "retry_wait")
        self.assertEqual(job.stage, "security_validated")
        self.assertEqual(len(racing.objects), 1)

    def test_registry_and_module_are_explicit_immutable_and_offline(self):
        registry, _, _ = self.registry()
        with self.assertRaises((AttributeError, TypeError)):
            registry.mime_policy_version = "changed/1.0"

        source = inspect.getsource(upload_security)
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
        self.assertNotIn("UploadedFile", source)
        self.assertNotIn(".path(", source)


@skipUnless(connection.vendor == "mysql", "Real MySQL concurrency is not available.")
class UploadReceiptMySQLConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(username="wp201-upload-mysql-owner")
        self.project = Project.objects.create(
            name="WP-201 upload MySQL",
            owner=self.owner,
        )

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

    def test_duplicate_workers_share_source_artifact_revision_and_job(self):
        self.assertTrue(connection.features.has_select_for_update)
        barrier = threading.Barrier(2)

        def worker():
            close_old_connections()
            try:
                project = Project.objects.get(pk=self.project.pk)
                owner = User.objects.get(pk=self.owner.pk)
                storage = MemoryStorage()
                barrier.wait(timeout=10)
                return receive_upload(
                    stream=GuardedUploadStream(b"same concurrent upload"),
                    filename="same.txt",
                    title="Same upload",
                    processing_profile=self.profile(),
                    project=project,
                    requested_by=owner,
                    quarantine_storage=ArtifactStorageAdapter(
                        storage_resolver=lambda _alias: storage
                    ),
                    config=UploadIngestionConfig(max_upload_bytes=64),
                    idempotency_key="same-concurrent-request",
                )
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            receipts = tuple(executor.map(lambda _index: worker(), range(2)))

        self.assertEqual({item.job_uid for item in receipts}, {receipts[0].job_uid})
        self.assertEqual(
            {item.artifact_uid for item in receipts},
            {receipts[0].artifact_uid},
        )
        self.assertEqual(
            {item.revision_uid for item in receipts},
            {receipts[0].revision_uid},
        )
        self.assertEqual(sum(item.deduplicated for item in receipts), 1)
        self.assertEqual(KnowledgeSource.objects.count(), 1)
        self.assertEqual(KnowledgeArtifact.objects.count(), 1)
        self.assertEqual(ArtifactRevision.objects.count(), 1)
        self.assertEqual(IngestionJob.objects.count(), 1)
