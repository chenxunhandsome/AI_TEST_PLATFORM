"""WP-201 action 9 chunk persistence and final commit coverage."""

from __future__ import annotations

import hashlib
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as datetime_timezone
from unittest import mock, skipUnless

from django.db import close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts.manifest import (
    ArtifactManifest,
    ArtifactType,
    derive_storage_key,
)
from apps.knowledge.chunking.hierarchical import ChunkDraft, ChunkingResult
from apps.knowledge.contracts import (
    ACLSnapshot,
    BlockAttributes,
    DocumentAttributes,
    IngestionCheckpoint,
    Locator,
    MAX_PARSED_BLOCKS,
    MAX_PARSED_TEXT_BYTES,
    ParsedBlock,
    ParsedDocument,
    ParserDiagnosticsCounts,
    ProcessingProfile,
    StructuralPathSegment,
    canonical_json_bytes,
    canonical_structural_path,
    compute_chunk_set_hash,
    compute_chunk_uid,
)
from apps.knowledge.ingestion.parser_registry import ParsedArtifactResult
from apps.knowledge.ingestion import persistence as persistence_module
from apps.knowledge.ingestion.persistence import (
    ChunkPersistenceError,
    ChunkFinalizationReceipt,
    ChunkPersistenceConflictError,
    ChunkPersistenceLeaseRejectedError,
    ChunkPersistenceStateError,
    ChunkPersistenceVersionConflictError,
    finalize_chunk_persistence,
    persist_chunk_batch,
    reconcile_chunk_persistence,
)
from apps.knowledge.models import (
    ArtifactRevision,
    IngestionJob,
    KnowledgeArtifact,
    KnowledgeChunk,
    KnowledgeSource,
    ProjectionOutboxEvent,
)
from apps.knowledge.projections.outbox import enqueue_projection_event
from apps.projects.models import Project
from apps.users.models import User


def digest(value: str | bytes) -> str:
    payload = value if isinstance(value, bytes) else value.encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class ChunkPersistenceFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="wp201-persistence-owner")
        cls.project = Project.objects.create(
            name="WP-201 persistence",
            owner=cls.owner,
        )

    def setUp(self):
        self.now = timezone.now()
        self.sequence = 0

    def label(self, prefix: str) -> str:
        self.sequence += 1
        return f"{prefix}-{self.sequence}"

    def profile(self, **overrides) -> dict[str, object]:
        values = {
            "security_policy_version": "security/1.0",
            "mime_policy_version": "mime/1.0",
            "parser_registry_version": "parser-registry/1.0",
            "parser_route_policy_version": "parser-route/1.0",
            "tokenizer_version": "0.12.0",
            "dlp_policy_version": "dlp/1.0",
        }
        values.update(overrides)
        return ProcessingProfile(**values).model_dump(mode="json")

    def manifest(
        self,
        *,
        artifact_type: ArtifactType,
        sha256: str,
        size_bytes: int,
        content_type: str,
    ) -> ArtifactManifest:
        artifact_uid = generate_uuid7()
        return ArtifactManifest(
            artifact_uid=artifact_uid,
            project_uid=self.project.uid,
            artifact_type=artifact_type,
            storage_alias="knowledge_artifacts",
            storage_key=derive_storage_key(
                project_uid=self.project.uid,
                artifact_type=artifact_type,
                artifact_uid=artifact_uid,
                sha256=sha256,
            ),
            sha256=sha256,
            size_bytes=size_bytes,
            content_type=content_type,
            created_at=datetime.now(datetime_timezone.utc),
        )

    def graph(self, *, chunk_count: int = 4):
        source = KnowledgeSource.objects.filter(
            project=self.project,
            source_type="upload",
            source_key="manual_upload",
        ).first()
        if source is None:
            source = KnowledgeSource.objects.create(
                project=self.project,
                source_type="upload",
                source_key="manual_upload",
                display_name="Manual upload",
                status="active",
                created_by=self.owner,
            )
        artifact = KnowledgeArtifact.objects.create(
            project=self.project,
            source=source,
            external_id=self.label("artifact"),
            artifact_kind="document",
            title="Persistence fixture",
            acl_mode="project",
            acl_snapshot=ACLSnapshot(mode="project", entries=()).model_dump(mode="json"),
            created_by=self.owner,
        )
        raw_hash = digest(self.label("raw"))
        raw_manifest = self.manifest(
            artifact_type=ArtifactType.SOURCE_RAW,
            sha256=raw_hash,
            size_bytes=12,
            content_type="text/plain",
        )
        revision = ArtifactRevision.objects.create(
            project=self.project,
            artifact=artifact,
            revision_number=1,
            raw_content_hash=raw_hash,
            raw_size=12,
            processing_profile=self.profile(),
            display_filename="fixture.txt",
            detected_mime="text/plain",
            raw_manifest=raw_manifest.model_dump(mode="json"),
            status="processing",
            created_by=self.owner,
        )
        lease_token = uuid.uuid4()
        job = IngestionJob.objects.create(
            project=self.project,
            source=source,
            artifact=artifact,
            revision=revision,
            requested_by=self.owner,
            job_type="upload",
            status="running",
            stage="chunked",
            version=1,
            request_fingerprint=digest(self.label("request")),
            attempts=1,
            lease_owner="worker-1",
            lease_token=lease_token,
            lease_expires_at=self.now + timedelta(minutes=2),
            heartbeat_at=self.now,
            started_at=self.now,
            checkpoint=IngestionCheckpoint(
                stage="chunked",
                expected_version=1,
            ).model_dump(mode="json"),
        )
        parsed_document = ParsedDocument(
            detected_mime="text/plain",
            title="Persistence fixture",
            language="en",
            attributes=DocumentAttributes(source_block_count=1),
            diagnostics=ParserDiagnosticsCounts(),
            blocks=(
                ParsedBlock(
                    block_id="fixture-block",
                    block_kind="paragraph",
                    structural_path=canonical_structural_path(
                        (
                            StructuralPathSegment(
                                segment_type="paragraph",
                                source_ordinal=0,
                                value="Fixture",
                            ),
                        )
                    ),
                    text="Deterministic parsed fixture.",
                    locator=Locator(paragraph=0, block="fixture-block"),
                    attributes=BlockAttributes(language="en"),
                    derived=False,
                    child_refs=(),
                ),
            ),
        )
        parsed_result = ParsedArtifactResult(
            document=parsed_document,
            parser_name="fixture_parser",
            parser_version="fixture-parser/1.0",
            fallback_used=False,
        )
        parsed_bytes = canonical_json_bytes(
            parsed_document.model_dump(mode="json"),
            max_bytes=MAX_PARSED_TEXT_BYTES + (MAX_PARSED_BLOCKS * 1_024),
        )
        parsed_manifest = self.manifest(
            artifact_type=ArtifactType.SOURCE_PARSED,
            sha256=digest(parsed_bytes),
            size_bytes=len(parsed_bytes),
            content_type="application/json",
        )
        chunks = []
        for ordinal in range(chunk_count):
            text = f"Deterministic searchable chunk {ordinal}."
            path = canonical_structural_path(
                (
                    StructuralPathSegment(
                        segment_type="paragraph",
                        source_ordinal=ordinal,
                        value=f"Chunk {ordinal}",
                    ),
                )
            )
            search_hash = digest(text)
            chunks.append(
                ChunkDraft(
                    uid=compute_chunk_uid(
                        chunk_kind="leaf",
                        revision_uid=str(revision.uid),
                        search_text_sha256=search_hash,
                        structural_path=path,
                    ),
                    revision_uid=str(revision.uid),
                    ordinal=ordinal,
                    parent_uid=None,
                    chunk_kind="leaf",
                    structural_path=path,
                    text=text,
                    source_text_hash=digest(f"source-{ordinal}"),
                    search_text_hash=search_hash,
                    token_count=5,
                    locator=Locator(paragraph=ordinal, block="fixture-block"),
                    language="en",
                    derived=False,
                    source_block_ids=("fixture-block",),
                )
            )
        chunk_uids = tuple(chunk.uid for chunk in chunks)
        chunking_result = ChunkingResult(
            revision_uid=str(revision.uid),
            chunker_version="hierarchical-chunker/1.0",
            tokenizer_name="cl100k_base",
            tokenizer_version="0.12.0",
            text_policy_version="dlp/1.0",
            normalized_blocks_sha256=digest("normalized"),
            chunk_set_hash=compute_chunk_set_hash(
                revision_uid=str(revision.uid),
                chunk_uids=chunk_uids,
            ),
            chunks=tuple(chunks),
        )
        return {
            "source": source,
            "artifact": artifact,
            "revision": revision,
            "job": job,
            "parsed_result": parsed_result,
            "parsed_manifest": parsed_manifest,
            "chunking_result": chunking_result,
            "lease_token": lease_token,
        }

    def batch_kwargs(self, graph, **overrides):
        values = {
            "job_uid": graph["job"].uid,
            "expected_version": graph["job"].version,
            "worker_id": "worker-1",
            "lease_token": graph["lease_token"],
            "parsed_result": graph["parsed_result"],
            "parsed_manifest": graph["parsed_manifest"],
            "chunking_result": graph["chunking_result"],
            "batch_offset": 0,
            "batch_size": 2,
            "now": self.now,
        }
        values.update(overrides)
        return values

    def persist_all(self, graph, *, batch_size: int = 2):
        offset = 0
        while offset < len(graph["chunking_result"].chunks):
            graph["job"].refresh_from_db()
            receipt = persist_chunk_batch(
                **self.batch_kwargs(
                    graph,
                    expected_version=graph["job"].version,
                    batch_offset=offset,
                    batch_size=batch_size,
                )
            )
            offset = receipt.next_offset
        graph["job"].refresh_from_db()

    def final_kwargs(self, graph, **overrides):
        result = graph["chunking_result"]
        values = {
            "job_uid": graph["job"].uid,
            "expected_version": graph["job"].version,
            "worker_id": "worker-1",
            "lease_token": graph["lease_token"],
            "parsed_result": graph["parsed_result"],
            "parsed_manifest": graph["parsed_manifest"],
            "chunking_result": result,
            "expected_chunk_count": len(result.chunks),
            "expected_chunk_set_hash": result.chunk_set_hash,
            "now": self.now,
        }
        values.update(overrides)
        return values


class ChunkBatchPersistenceTests(ChunkPersistenceFixtureMixin, TestCase):
    def test_batch_persists_manifest_chunks_checkpoint_stats_and_resumes(self):
        graph = self.graph(chunk_count=5)
        first = persist_chunk_batch(**self.batch_kwargs(graph))

        self.assertEqual((first.batch_offset, first.next_offset), (0, 2))
        self.assertEqual(first.created_count, 2)
        self.assertFalse(first.idempotent)
        graph["job"].refresh_from_db()
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["job"].version, 2)
        self.assertEqual(graph["job"].checkpoint["batch_offset"], 2)
        self.assertEqual(graph["job"].checkpoint["batch_count"], 1)
        self.assertEqual(graph["job"].checkpoint["manifest_uid"], str(graph["parsed_manifest"].artifact_uid))
        self.assertEqual(graph["job"].checkpoint["manifest_sha256"], graph["parsed_manifest"].sha256)
        self.assertEqual(graph["job"].stats["chunks_emitted"], 2)
        self.assertEqual(graph["job"].stats["batches_committed"], 1)
        self.assertEqual(graph["revision"].parsed_manifest, graph["parsed_manifest"].model_dump(mode="json"))

        second = persist_chunk_batch(
            **self.batch_kwargs(
                graph,
                expected_version=2,
                batch_offset=2,
                batch_size=3,
            )
        )
        self.assertEqual(second.next_offset, 5)
        self.assertEqual(
            list(KnowledgeChunk.objects.filter(revision=graph["revision"]).values_list("ordinal", flat=True)),
            [0, 1, 2, 3, 4],
        )

    def test_exact_duplicate_batch_is_idempotent_without_version_increment(self):
        graph = self.graph()
        persist_chunk_batch(**self.batch_kwargs(graph))
        graph["job"].refresh_from_db()

        retry = persist_chunk_batch(
            **self.batch_kwargs(
                graph,
                expected_version=graph["job"].version,
            )
        )
        graph["job"].refresh_from_db()
        self.assertTrue(retry.idempotent)
        self.assertEqual(retry.created_count, 0)
        self.assertEqual(graph["job"].version, 2)
        self.assertEqual(KnowledgeChunk.objects.filter(revision=graph["revision"]).count(), 2)

    def test_conflicting_ordinal_or_manifest_is_rejected_without_partial_writes(self):
        graph = self.graph()
        expected = graph["chunking_result"].chunks[0]
        KnowledgeChunk.objects.create(
            project=self.project,
            revision=graph["revision"],
            ordinal=0,
            chunk_kind="leaf",
            structural_path=expected.structural_path,
            text="Conflicting deterministic text.",
            source_text_hash=digest("conflicting-source"),
            token_count=4,
            locator=expected.locator.model_dump(mode="json"),
            attributes=BlockAttributes(language="en").model_dump(mode="json"),
            derived=False,
        )
        with self.assertRaises(ChunkPersistenceConflictError):
            persist_chunk_batch(**self.batch_kwargs(graph))
        self.assertEqual(KnowledgeChunk.objects.filter(revision=graph["revision"]).count(), 1)
        graph["job"].refresh_from_db()
        self.assertEqual(graph["job"].version, 1)

        other_manifest = self.manifest(
            artifact_type=ArtifactType.SOURCE_PARSED,
            sha256=graph["parsed_manifest"].sha256,
            size_bytes=graph["parsed_manifest"].size_bytes,
            content_type="application/json",
        )
        with self.assertRaises(ChunkPersistenceConflictError):
            persist_chunk_batch(
                **self.batch_kwargs(graph, parsed_manifest=other_manifest)
            )

    def test_batch_rejects_gap_stale_version_owner_token_and_expiry(self):
        cases = (
            (ChunkPersistenceConflictError, {"batch_offset": 2}),
            (ChunkPersistenceVersionConflictError, {"expected_version": 2}),
            (ChunkPersistenceLeaseRejectedError, {"worker_id": "worker-2"}),
            (ChunkPersistenceLeaseRejectedError, {"lease_token": uuid.uuid4()}),
            (
                ChunkPersistenceLeaseRejectedError,
                {"now": self.now + timedelta(minutes=2)},
            ),
        )
        for exception_type, overrides in cases:
            graph = self.graph()
            with self.subTest(exception=exception_type.__name__):
                with self.assertRaises(exception_type):
                    persist_chunk_batch(**self.batch_kwargs(graph, **overrides))
                self.assertFalse(KnowledgeChunk.objects.filter(revision=graph["revision"]).exists())

    def test_manifest_is_write_once_and_processing_identity_is_revision_bound(self):
        graph = self.graph()
        persist_chunk_batch(**self.batch_kwargs(graph))
        graph["job"].refresh_from_db()
        other_manifest = self.manifest(
            artifact_type=ArtifactType.SOURCE_PARSED,
            sha256=graph["parsed_manifest"].sha256,
            size_bytes=graph["parsed_manifest"].size_bytes,
            content_type="application/json",
        )
        with self.assertRaises(ChunkPersistenceConflictError):
            persist_chunk_batch(
                **self.batch_kwargs(
                    graph,
                    expected_version=graph["job"].version,
                    parsed_manifest=other_manifest,
                    batch_offset=2,
                )
            )
        graph["revision"].refresh_from_db()
        self.assertEqual(
            graph["revision"].parsed_manifest,
            graph["parsed_manifest"].model_dump(mode="json"),
        )

        other_graph = self.graph()
        with self.assertRaises(ChunkPersistenceConflictError):
            persist_chunk_batch(
                **self.batch_kwargs(
                    graph,
                    expected_version=graph["job"].version,
                    chunking_result=other_graph["chunking_result"],
                    batch_offset=2,
                )
            )

    def test_parent_child_batch_persists_preorder_relationship_exactly(self):
        graph = self.graph(chunk_count=2)
        revision_uid = str(graph["revision"].uid)
        parent_text = "Deterministic parent summary."
        parent_path = canonical_structural_path(
            (
                StructuralPathSegment(
                    segment_type="section",
                    source_ordinal=0,
                    value="Parent",
                ),
            )
        )
        parent_hash = digest(parent_text)
        parent_uid = compute_chunk_uid(
            chunk_kind="parent_summary",
            revision_uid=revision_uid,
            search_text_sha256=parent_hash,
            structural_path=parent_path,
        )
        parent = ChunkDraft(
            uid=parent_uid,
            revision_uid=revision_uid,
            ordinal=0,
            parent_uid=None,
            chunk_kind="parent_summary",
            structural_path=parent_path,
            text=parent_text,
            source_text_hash=digest("parent-source"),
            search_text_hash=parent_hash,
            token_count=4,
            locator=Locator(section=parent_path, block="fixture-block"),
            language="en",
            derived=True,
            source_block_ids=("fixture-block",),
        )
        child_text = "Deterministic child evidence."
        child_path = canonical_structural_path(
            (
                StructuralPathSegment(
                    segment_type="section",
                    source_ordinal=0,
                    value="Parent",
                ),
                StructuralPathSegment(
                    segment_type="paragraph",
                    source_ordinal=0,
                    value="Child",
                ),
            )
        )
        child_hash = digest(child_text)
        child = ChunkDraft(
            uid=compute_chunk_uid(
                chunk_kind="leaf",
                revision_uid=revision_uid,
                search_text_sha256=child_hash,
                structural_path=child_path,
            ),
            revision_uid=revision_uid,
            ordinal=1,
            parent_uid=parent_uid,
            chunk_kind="leaf",
            structural_path=child_path,
            text=child_text,
            source_text_hash=digest("child-source"),
            search_text_hash=child_hash,
            token_count=4,
            locator=Locator(paragraph=0, block="fixture-block"),
            language="en",
            derived=False,
            source_block_ids=("fixture-block",),
        )
        chunks = (parent, child)
        graph["chunking_result"] = ChunkingResult(
            revision_uid=revision_uid,
            chunker_version="hierarchical-chunker/1.0",
            tokenizer_name="cl100k_base",
            tokenizer_version="0.12.0",
            text_policy_version="dlp/1.0",
            normalized_blocks_sha256=digest("parent-child-normalized"),
            chunk_set_hash=compute_chunk_set_hash(
                revision_uid=revision_uid,
                chunk_uids=tuple(chunk.uid for chunk in chunks),
            ),
            chunks=chunks,
        )

        persist_chunk_batch(**self.batch_kwargs(graph))
        persisted_child = KnowledgeChunk.objects.get(pk=child.uid)
        self.assertEqual(persisted_child.parent_id, parent.uid)
        self.assertLess(persisted_child.parent.ordinal, persisted_child.ordinal)

    def test_checkpoint_stats_drift_is_rejected_without_writes(self):
        graph = self.graph()
        graph["job"].stats = {
            **graph["job"].stats,
            "chunks_emitted": 1,
        }
        graph["job"].save(update_fields=("stats", "updated_at"))
        with self.assertRaises(ChunkPersistenceConflictError):
            persist_chunk_batch(**self.batch_kwargs(graph))
        self.assertFalse(KnowledgeChunk.objects.filter(revision=graph["revision"]).exists())


class FinalChunkCommitTests(ChunkPersistenceFixtureMixin, TestCase):
    def test_final_transaction_switches_current_enqueues_one_safe_event_and_succeeds(self):
        graph = self.graph()
        self.persist_all(graph)

        receipt = finalize_chunk_persistence(**self.final_kwargs(graph))

        graph["artifact"].refresh_from_db()
        graph["revision"].refresh_from_db()
        graph["job"].refresh_from_db()
        self.assertEqual(graph["artifact"].current_revision_id, graph["revision"].uid)
        self.assertEqual(graph["revision"].status, "chunks_ready")
        self.assertEqual(graph["revision"].chunk_count, 4)
        self.assertEqual(graph["revision"].chunk_set_hash, graph["chunking_result"].chunk_set_hash)
        self.assertEqual(graph["revision"].parser_name, "fixture_parser")
        self.assertEqual(graph["revision"].normalizer_version, "knowledge-normalizer/1.0")
        self.assertEqual(graph["job"].status, "succeeded")
        self.assertEqual(graph["job"].stage, "completed")
        self.assertEqual(graph["job"].version, receipt.version)
        self.assertIsNone(graph["job"].lease_token)
        self.assertIsNotNone(graph["job"].completed_at)

        event = ProjectionOutboxEvent.objects.get(uid=receipt.outbox_event_uid)
        self.assertEqual(event.cursor.target, "qdrant")
        self.assertEqual(event.cursor.aggregate_type, "knowledge_revision")
        self.assertEqual(event.cursor.aggregate_uid, graph["revision"].uid)
        self.assertEqual(event.causation_uid, graph["job"].uid)
        self.assertEqual(event.event_type, "knowledge.revision_chunks_ready")
        self.assertEqual(
            event.schema_version,
            "knowledge-revision-chunks-ready/1.0",
        )
        self.assertEqual(event.status, "pending")
        self.assertEqual(
            set(event.payload),
            {
                "project_uid",
                "artifact_uid",
                "revision_uid",
                "raw_content_hash",
                "processing_profile_hash",
                "chunk_set_hash",
                "chunk_count",
                "parser_name",
                "parser_version",
                "normalizer_version",
                "chunker_version",
                "tokenizer_name",
                "tokenizer_version",
                "dlp_policy_version",
            },
        )
        forbidden = ("text", "filename", "title", "url", "acl", "manifest", "storage", "checkpoint")
        self.assertFalse(any(marker in key for key in event.payload for marker in forbidden))
        self.assertEqual(ProjectionOutboxEvent.objects.filter(cursor__target="qdrant").count(), 1)
        self.assertEqual(ProjectionOutboxEvent.objects.filter(cursor__target="neo4j").count(), 0)

    def test_missing_chunk_count_or_set_hash_mismatch_rolls_back_everything(self):
        for changes in (
            {"expected_chunk_count": 3},
            {"expected_chunk_set_hash": "f" * 64},
        ):
            graph = self.graph()
            self.persist_all(graph)
            with self.subTest(changes=tuple(changes)):
                with self.assertRaises(ChunkPersistenceConflictError):
                    finalize_chunk_persistence(**self.final_kwargs(graph, **changes))
                graph["artifact"].refresh_from_db()
                graph["revision"].refresh_from_db()
                graph["job"].refresh_from_db()
                self.assertIsNone(graph["artifact"].current_revision_id)
                self.assertEqual(graph["revision"].status, "processing")
                self.assertIsNone(graph["revision"].chunk_set_hash)
                self.assertEqual(graph["job"].status, "running")
                self.assertEqual(graph["job"].stage, "chunked")
                self.assertFalse(ProjectionOutboxEvent.objects.filter(causation_uid=graph["job"].uid).exists())

    def test_enqueue_failure_rolls_back_revision_current_outbox_and_job(self):
        graph = self.graph()
        self.persist_all(graph)
        starting_version = graph["job"].version
        with mock.patch(
            "apps.knowledge.ingestion.persistence.enqueue_projection_event",
            side_effect=RuntimeError("synthetic failure detail"),
        ):
            with self.assertRaises(ChunkPersistenceError) as caught:
                finalize_chunk_persistence(**self.final_kwargs(graph))
        self.assertNotIn("synthetic failure detail", str(caught.exception))

        graph["artifact"].refresh_from_db()
        graph["revision"].refresh_from_db()
        graph["job"].refresh_from_db()
        self.assertIsNone(graph["artifact"].current_revision_id)
        self.assertEqual(graph["revision"].status, "processing")
        self.assertIsNone(graph["revision"].chunk_set_hash)
        self.assertEqual(graph["job"].version, starting_version)
        self.assertEqual(graph["job"].status, "running")
        self.assertFalse(ProjectionOutboxEvent.objects.filter(causation_uid=graph["job"].uid).exists())

    def test_failure_after_outbox_insert_still_rolls_back_all_final_state(self):
        graph = self.graph()
        self.persist_all(graph)
        starting_version = graph["job"].version
        original = persistence_module._save_job_stage

        def fail_after_outbox(job, *, database, stage, manifest, terminal=False, now=None):
            if stage == "projection_enqueued":
                raise RuntimeError("post-outbox synthetic detail")
            return original(
                job,
                database=database,
                stage=stage,
                manifest=manifest,
                terminal=terminal,
                now=now,
            )

        with mock.patch.object(
            persistence_module,
            "_save_job_stage",
            side_effect=fail_after_outbox,
        ):
            with self.assertRaises(RuntimeError):
                finalize_chunk_persistence(**self.final_kwargs(graph))

        graph["artifact"].refresh_from_db()
        graph["revision"].refresh_from_db()
        graph["job"].refresh_from_db()
        self.assertIsNone(graph["artifact"].current_revision_id)
        self.assertEqual(graph["revision"].status, "processing")
        self.assertIsNone(graph["revision"].chunk_set_hash)
        self.assertEqual(graph["job"].version, starting_version)
        self.assertEqual(graph["job"].stage, "chunked")
        self.assertFalse(
            ProjectionOutboxEvent.objects.filter(causation_uid=graph["job"].uid).exists()
        )

    def test_current_switch_preserves_the_previous_revision_unchanged(self):
        graph = self.graph()
        old_raw_hash = digest("old-raw")
        old_raw_manifest = self.manifest(
            artifact_type=ArtifactType.SOURCE_RAW,
            sha256=old_raw_hash,
            size_bytes=7,
            content_type="text/plain",
        )
        old_parsed_manifest = self.manifest(
            artifact_type=ArtifactType.SOURCE_PARSED,
            sha256=digest("old-parsed"),
            size_bytes=10,
            content_type="application/json",
        )
        old_revision = ArtifactRevision.objects.create(
            project=self.project,
            artifact=graph["artifact"],
            revision_number=2,
            raw_content_hash=old_raw_hash,
            raw_size=7,
            processing_profile=self.profile(),
            display_filename="old.txt",
            detected_mime="text/plain",
            raw_manifest=old_raw_manifest.model_dump(mode="json"),
            parsed_manifest=old_parsed_manifest.model_dump(mode="json"),
            parser_name="fixture_parser",
            parser_version="fixture-parser/1.0",
            normalizer_version="knowledge-normalizer/1.0",
            chunker_version="hierarchical-chunker/1.0",
            tokenizer_name="cl100k_base",
            tokenizer_version="0.12.0",
            chunk_set_hash=digest("old-chunk-set"),
            chunk_count=1,
            status="chunks_ready",
            created_by=self.owner,
        )
        graph["artifact"].current_revision = old_revision
        graph["artifact"].save(update_fields=("current_revision", "updated_at"))
        old_snapshot = (
            old_revision.status,
            old_revision.chunk_set_hash,
            old_revision.chunk_count,
            old_revision.updated_at,
        )
        self.persist_all(graph)

        finalize_chunk_persistence(**self.final_kwargs(graph))

        graph["artifact"].refresh_from_db()
        old_revision.refresh_from_db()
        self.assertEqual(graph["artifact"].current_revision_id, graph["revision"].uid)
        self.assertEqual(
            (
                old_revision.status,
                old_revision.chunk_set_hash,
                old_revision.chunk_count,
                old_revision.updated_at,
            ),
            old_snapshot,
        )

    def test_duplicate_final_ack_is_idempotent_but_stale_version_is_rejected(self):
        graph = self.graph()
        self.persist_all(graph)
        first = finalize_chunk_persistence(**self.final_kwargs(graph))
        graph["job"].refresh_from_db()

        duplicate = finalize_chunk_persistence(
            **self.final_kwargs(
                graph,
                expected_version=graph["job"].version,
            )
        )
        self.assertTrue(duplicate.idempotent)
        self.assertEqual(duplicate.outbox_event_uid, first.outbox_event_uid)
        self.assertEqual(ProjectionOutboxEvent.objects.filter(causation_uid=graph["job"].uid).count(), 1)

        with self.assertRaises(ChunkPersistenceVersionConflictError):
            finalize_chunk_persistence(
                **self.final_kwargs(
                    graph,
                    expected_version=graph["job"].version - 1,
                )
            )


class ChunkPersistenceReconciliationTests(ChunkPersistenceFixtureMixin, TestCase):
    def test_reconciliation_reports_missing_extra_identity_and_state_drift(self):
        graph = self.graph()
        first = graph["chunking_result"].chunks[0]
        KnowledgeChunk.objects.create(
            project=self.project,
            revision=graph["revision"],
            ordinal=0,
            chunk_kind=first.chunk_kind,
            structural_path=first.structural_path,
            text="Conflicting persisted chunk.",
            source_text_hash=first.source_text_hash,
            token_count=first.token_count,
            locator=first.locator.model_dump(mode="json"),
            attributes=BlockAttributes(language=first.language).model_dump(mode="json"),
            derived=first.derived,
        )
        extra_path = canonical_structural_path(
            (
                StructuralPathSegment(
                    segment_type="paragraph",
                    source_ordinal=99,
                    value="Extra",
                ),
            )
        )
        KnowledgeChunk.objects.create(
            project=self.project,
            revision=graph["revision"],
            ordinal=99,
            chunk_kind="leaf",
            structural_path=extra_path,
            text="Extra persisted chunk.",
            source_text_hash=digest("extra-source"),
            token_count=4,
            locator=Locator(paragraph=99).model_dump(mode="json"),
            attributes=BlockAttributes().model_dump(mode="json"),
            derived=False,
        )
        graph["artifact"].current_revision = graph["revision"]
        with self.assertRaises(Exception):
            graph["artifact"].save(update_fields=("current_revision", "updated_at"))

        report = reconcile_chunk_persistence(
            job_uid=graph["job"].uid,
            parsed_result=graph["parsed_result"],
            parsed_manifest=graph["parsed_manifest"],
            chunking_result=graph["chunking_result"],
        )
        self.assertEqual(report.resume_offset, 0)
        self.assertFalse(report.finalizable)
        self.assertTrue(
            {
                "chunk_identity_conflict",
                "missing_chunks",
                "extra_chunks",
                "parsed_manifest_drift",
            }.issubset(report.issue_codes)
        )

    def test_reconciliation_is_clean_after_final_commit(self):
        graph = self.graph()
        self.persist_all(graph)
        finalize_chunk_persistence(**self.final_kwargs(graph))
        report = reconcile_chunk_persistence(
            job_uid=graph["job"].uid,
            parsed_result=graph["parsed_result"],
            parsed_manifest=graph["parsed_manifest"],
            chunking_result=graph["chunking_result"],
        )
        self.assertEqual(report.issue_codes, ())
        self.assertEqual(report.resume_offset, 4)
        self.assertTrue(report.completed)

    def test_reconciliation_is_finalizable_after_crash_between_last_batch_and_final(self):
        graph = self.graph()
        self.persist_all(graph)
        report = reconcile_chunk_persistence(
            job_uid=graph["job"].uid,
            parsed_result=graph["parsed_result"],
            parsed_manifest=graph["parsed_manifest"],
            chunking_result=graph["chunking_result"],
        )
        self.assertEqual(report.issue_codes, ())
        self.assertEqual(report.resume_offset, 4)
        self.assertTrue(report.finalizable)
        self.assertFalse(report.completed)

    def test_preexisting_projection_event_blocks_final_and_is_reported_as_drift(self):
        graph = self.graph()
        self.persist_all(graph)
        with transaction.atomic():
            enqueue_projection_event(
                project=self.project,
                target="qdrant",
                aggregate_type="knowledge_revision",
                aggregate_uid=graph["revision"].uid,
                causation_uid=graph["job"].uid,
                event_type="knowledge.revision_chunks_ready",
                schema_version="knowledge-revision-chunks-ready/1.0",
                payload={"revision_uid": str(graph["revision"].uid)},
            )
        starting_version = graph["job"].version

        with self.assertRaises(ChunkPersistenceConflictError):
            finalize_chunk_persistence(**self.final_kwargs(graph))
        graph["artifact"].refresh_from_db()
        graph["revision"].refresh_from_db()
        graph["job"].refresh_from_db()
        self.assertIsNone(graph["artifact"].current_revision_id)
        self.assertEqual(graph["revision"].status, "processing")
        self.assertEqual(graph["job"].version, starting_version)

        report = reconcile_chunk_persistence(
            job_uid=graph["job"].uid,
            parsed_result=graph["parsed_result"],
            parsed_manifest=graph["parsed_manifest"],
            chunking_result=graph["chunking_result"],
        )
        self.assertIn("projection_event_drift", report.issue_codes)
        self.assertIn("job_state_drift", report.issue_codes)


@skipUnless(connection.vendor == "mysql", "Real MySQL concurrency is not available.")
class ChunkPersistenceMySQLConcurrencyTests(ChunkPersistenceFixtureMixin, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(username="wp201-persistence-mysql-owner")
        self.project = Project.objects.create(
            name="WP-201 persistence MySQL",
            owner=self.owner,
        )
        ChunkPersistenceFixtureMixin.setUp(self)

    def test_final_switch_duplicate_workers_requires_real_mysql(self):
        self.assertTrue(connection.features.has_select_for_update)
        graph = self.graph()
        self.persist_all(graph)
        call = self.final_kwargs(graph)
        barrier = threading.Barrier(2)

        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return finalize_chunk_persistence(**call)
            except Exception as exc:
                return exc
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = tuple(executor.map(lambda _index: worker(), range(2)))

        self.assertEqual(
            sum(isinstance(result, ChunkFinalizationReceipt) for result in results),
            1,
        )
        self.assertEqual(
            sum(isinstance(result, ChunkPersistenceVersionConflictError) for result in results),
            1,
        )
        graph["artifact"].refresh_from_db()
        graph["job"].refresh_from_db()
        self.assertEqual(graph["artifact"].current_revision_id, graph["revision"].uid)
        self.assertEqual(graph["job"].status, "succeeded")
        self.assertEqual(
            ProjectionOutboxEvent.objects.filter(causation_uid=graph["job"].uid).count(),
            1,
        )
