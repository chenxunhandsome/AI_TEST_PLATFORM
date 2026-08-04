"""Deterministic WP-202 action 7 projection handler tests."""

from __future__ import annotations

import unicodedata
from dataclasses import replace
from unittest import mock

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.knowledge.contracts import ArtifactStatus
from apps.knowledge.embeddings.contracts import (
    DenseEmbeddingConfig,
    DenseErrorCode,
)
from apps.knowledge.embeddings.fake import DeterministicFakeDenseAdapter
from apps.knowledge.ingestion.persistence import finalize_chunk_persistence
from apps.knowledge.models import (
    ArtifactRevision,
    KnowledgeChunk,
    ProjectionOutboxEvent,
)
from apps.knowledge.projections.dispatcher import (
    PermanentProjectionError,
    RetryableProjectionError,
    dispatch_projection_batch,
)
from apps.knowledge.projections.qdrant import (
    ARTIFACT_PROJECTION_EVENT_TYPE,
    DENSE_PROJECTION_SUB_BATCH_SIZE,
    POINT_DELETE_BATCH_SIZE,
    PROJECTION_BATCH_SIZE,
    ArtifactProjectionChangedHandler,
    DeterministicFakeQdrantProjectionPort,
    ExactQdrantPointDeleteHandler,
    QdrantProjectionPoint,
    RevisionChunksReadyProjectionHandler,
    enqueue_artifact_projection_changed,
    enqueue_qdrant_point_delete,
    register_qdrant_projection_handlers,
)
from apps.knowledge.projections.qdrant_reconciliation import (
    QdrantProjectionDriftType,
    QdrantProjectionReconciliationError,
    QdrantProjectionRepairConflictError,
    QdrantProjectionRepairUnsupportedError,
    check_qdrant_revision_projection,
    repair_qdrant_projection_drift,
)
from apps.knowledge.projections.registry import (
    ProjectionEventEnvelope,
    ProjectionHandlerRegistry,
)
from apps.knowledge.retrieval.contracts import (
    ArtifactProjectionReason,
    DenseVectorCompatibility,
    ProjectionErrorCode,
    QdrantCollectionCompatibility,
    QdrantPointPayload,
    QdrantPointPayloadBody,
    SparseVectorCompatibility,
    VectorStorageCompatibility,
    build_qdrant_point_identity,
)
from apps.knowledge.retrieval.lexical import (
    LEXICAL_UNICODE_VERSION,
    LexicalV1Encoder,
)
from apps.knowledge.tests_ingestion_persistence import (
    ChunkPersistenceFixtureMixin,
)
from apps.projects.models import Project
from apps.users.models import User


class SyntheticUnicode15:
    """Synthetic-only Unicode binding; never production capability evidence."""

    version = LEXICAL_UNICODE_VERSION

    def normalize(self, form: str, value: str) -> str:
        return unicodedata.normalize(form, value)

    def casefold(self, value: str) -> str:
        return value.casefold()

    def category(self, value: str) -> str:
        return unicodedata.category(value)


class GuardedFakeQdrant(DeterministicFakeQdrantProjectionPort):
    """Assert every external-port call occurs outside a DB transaction."""

    def _guard(self) -> None:
        if connection.in_atomic_block:
            raise AssertionError("external_call_inside_transaction")

    def retrieve(self, point_ids):
        self._guard()
        return super().retrieve(point_ids)

    def upsert(self, points, *, wait):
        self._guard()
        return super().upsert(points, wait=wait)

    def set_payload(self, points, *, wait):
        self._guard()
        return super().set_payload(points, wait=wait)

    def delete_exact(self, point_ids, *, wait):
        self._guard()
        return super().delete_exact(point_ids, wait=wait)

    def scan_project(self, project_uid):
        self._guard()
        return super().scan_project(project_uid)

    def active_compatibility_hash(self):
        self._guard()
        return super().active_compatibility_hash()


def _envelope(event: ProjectionOutboxEvent, *, attempt: int = 1):
    event.refresh_from_db()
    cursor = event.cursor
    return ProjectionEventEnvelope(
        uid=event.uid,
        project_uid=cursor.project.uid,
        cursor_id=cursor.pk,
        target=cursor.target,
        aggregate_type=cursor.aggregate_type,
        aggregate_uid=cursor.aggregate_uid,
        causation_uid=event.causation_uid,
        event_type=event.event_type,
        schema_version=event.schema_version,
        payload=event.payload,
        payload_hash=event.payload_hash,
        idempotency_key=event.idempotency_key,
        sequence=event.sequence,
        attempt=attempt,
    )


class QdrantProjectionHandlerTests(
    ChunkPersistenceFixtureMixin,
    TransactionTestCase,
):
    def setUp(self):
        self.owner = User.objects.create_user(username="wp202-projection-owner")
        self.project = Project.objects.create(
            name="WP-202 projection",
            owner=self.owner,
        )
        ChunkPersistenceFixtureMixin.setUp(self)

    def _finalized_graph(self, *, chunk_count: int = 4):
        graph = self.graph(chunk_count=chunk_count)
        self.persist_all(graph, batch_size=64)
        graph["job"].refresh_from_db()
        receipt = finalize_chunk_persistence(**self.final_kwargs(graph))
        graph["event"] = ProjectionOutboxEvent.objects.get(
            uid=receipt.outbox_event_uid
        )
        graph["revision"].refresh_from_db()
        graph["artifact"].refresh_from_db()
        return graph

    def _components(self, graph, *, qdrant=None, failures=()):
        encoder = LexicalV1Encoder(unicode_data=SyntheticUnicode15())
        chunks = tuple(
            KnowledgeChunk.objects.filter(revision=graph["revision"])
            .order_by("ordinal", "uid")
        )
        inputs = tuple(
            encoder.build_document_input(
                title=graph["artifact"].title,
                structural_path=chunk.structural_path,
                text=chunk.text,
            )
            for chunk in chunks
        )
        snapshot = encoder.build_snapshot(inputs)
        config = DenseEmbeddingConfig(
            model_fingerprint="1" * 64,
            batch_size=DENSE_PROJECTION_SUB_BATCH_SIZE,
        )
        adapter = DeterministicFakeDenseAdapter(
            config=config,
            failures=failures,
        )
        compatibility = QdrantCollectionCompatibility(
            dense=DenseVectorCompatibility(
                model_fingerprint=config.model_fingerprint
            ),
            sparse=SparseVectorCompatibility(
                idf_snapshot_sha256=snapshot.snapshot_sha256
            ),
            storage=VectorStorageCompatibility(),
        )
        fake = qdrant or GuardedFakeQdrant(
            compatibility_hash=compatibility.compatibility_hash
        )
        revision_handler = RevisionChunksReadyProjectionHandler(
            qdrant=fake,
            dense_embedder=adapter,
            lexical_encoder=encoder,
            lexical_snapshot=snapshot,
            compatibility=compatibility,
        )
        return {
            "adapter": adapter,
            "compatibility": compatibility,
            "fake": fake,
            "revision_handler": revision_handler,
            "artifact_handler": ArtifactProjectionChangedHandler(qdrant=fake),
            "delete_handler": ExactQdrantPointDeleteHandler(qdrant=fake),
        }

    @staticmethod
    def _point_with_payload(point, **updates):
        values = point.payload.model_dump(
            mode="python",
            exclude={"point_projection_sha256"},
        )
        values.update(updates)
        payload = QdrantPointPayload.from_body(QdrantPointPayloadBody(**values))
        return replace(point, payload=payload)

    def test_revision_handler_batches_stages_finalizes_and_dispatcher_acks(self):
        graph = self._finalized_graph(chunk_count=65)
        values = self._components(graph)
        registry = ProjectionHandlerRegistry()
        register_qdrant_projection_handlers(
            registry=registry,
            revision_handler=values["revision_handler"],
            artifact_handler=values["artifact_handler"],
            delete_handler=values["delete_handler"],
        )

        result = dispatch_projection_batch(
            registry=registry,
            worker_id="wp202-action7",
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].status, "succeeded")
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "ready")
        points = values["fake"].points
        self.assertEqual(len(points), 65)
        self.assertTrue(all(point.payload.projection_state.value == "ready" for point in points))
        self.assertTrue(all(point.payload.is_current for point in points))
        self.assertEqual(min(point.payload.ordinal for point in points), 0)
        upsert_counts = [
            item.point_count
            for item in values["fake"].calls
            if item.operation == "upsert"
        ]
        self.assertEqual(upsert_counts, [PROJECTION_BATCH_SIZE, 1])
        self.assertTrue(
            all(
                len(request.inputs) <= DENSE_PROJECTION_SUB_BATCH_SIZE
                for request in values["adapter"].requests
            )
        )

    def test_unknown_upsert_outcome_is_retrieved_verified_and_not_duplicated(self):
        graph = self._finalized_graph(chunk_count=3)
        values = self._components(graph)
        values["fake"].queue_failure(
            operation="upsert",
            code=ProjectionErrorCode.QDRANT_TIMEOUT,
            after_effect=True,
        )

        values["revision_handler"].handle(_envelope(graph["event"]))
        request_count = len(values["adapter"].requests)
        values["revision_handler"].handle(_envelope(graph["event"]))

        self.assertEqual(values["fake"].point_count, 3)
        self.assertEqual(len(values["adapter"].requests), request_count)
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "ready")

    def test_retryable_embedding_failure_keeps_indexing_for_resume(self):
        graph = self._finalized_graph(chunk_count=2)
        values = self._components(
            graph,
            failures=(DenseErrorCode.TIMEOUT,),
        )

        with self.assertRaises(RetryableProjectionError) as raised:
            values["revision_handler"].handle(_envelope(graph["event"]))

        self.assertEqual(raised.exception.code, "embedding_timeout")
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "indexing")
        self.assertIsNone(graph["revision"].safe_error_code)

    def test_final_retry_degrades_and_degraded_requires_explicit_requeue(self):
        graph = self._finalized_graph(chunk_count=2)
        failing = self._components(
            graph,
            failures=(DenseErrorCode.TIMEOUT,),
        )

        with self.assertRaises(RetryableProjectionError):
            failing["revision_handler"].handle(
                _envelope(graph["event"], attempt=8)
            )
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "degraded")
        self.assertEqual(graph["revision"].safe_error_code, "embedding_timeout")

        recovered = self._components(graph, qdrant=failing["fake"])
        with self.assertRaises(PermanentProjectionError) as rejected:
            recovered["revision_handler"].handle(_envelope(graph["event"]))
        self.assertEqual(rejected.exception.code, "source_state_invalid")
        ProjectionOutboxEvent.objects.filter(uid=graph["event"].uid).update(
            requeue_count=1
        )

        recovered["revision_handler"].handle(_envelope(graph["event"]))
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "ready")

    def test_authoritative_source_change_after_write_retries_without_ready_cas(self):
        graph = self._finalized_graph(chunk_count=2)
        values = self._components(graph)
        original_upsert = values["fake"].upsert

        def upsert_and_change_title(points, *, wait):
            original_upsert(points, wait=wait)
            artifact = type(graph["artifact"]).objects.get(
                uid=graph["artifact"].uid
            )
            artifact.title = "Changed authoritative title"
            artifact.save(update_fields=("title", "updated_at"))

        with mock.patch.object(
            values["fake"],
            "upsert",
            side_effect=upsert_and_change_title,
        ):
            with self.assertRaises(RetryableProjectionError) as raised:
                values["revision_handler"].handle(_envelope(graph["event"]))

        self.assertEqual(raised.exception.code, "source_changed")
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "indexing")

    def test_permanent_point_collision_fails_closed_and_marks_degraded(self):
        graph = self._finalized_graph(chunk_count=2)
        values = self._components(graph)
        values["revision_handler"].handle(_envelope(graph["event"]))
        first = values["fake"].points[0]
        other = values["fake"].points[1]
        collision = type(other)(
            identity=type(other.identity)(
                point_id=first.identity.point_id,
                chunk_uid=other.identity.chunk_uid,
                project_uid=other.identity.project_uid,
            ),
            payload=other.payload,
            dense_vector=other.dense_vector,
            sparse_vector=other.sparse_vector,
        )
        values["fake"].seed(collision)
        ArtifactRevision.objects.filter(uid=graph["revision"].uid).update(
            status="indexing",
            updated_at=timezone.now(),
        )

        with self.assertRaises(PermanentProjectionError) as raised:
            values["revision_handler"].handle(_envelope(graph["event"]))

        self.assertEqual(raised.exception.code, "point_id_collision")
        graph["revision"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "degraded")
        self.assertEqual(graph["revision"].safe_error_code, "point_id_collision")
        self.assertRegex(graph["revision"].safe_error_digest, r"^[0-9a-f]{64}$")

    def test_artifact_tombstone_and_explicit_restore_use_authoritative_state(self):
        graph = self._finalized_graph(chunk_count=2)
        values = self._components(graph)
        values["revision_handler"].handle(_envelope(graph["event"]))
        graph["artifact"].status = ArtifactStatus.TOMBSTONED.value
        graph["artifact"].tombstoned_at = timezone.now()
        with transaction.atomic():
            graph["artifact"].save(
                update_fields=("status", "tombstoned_at", "updated_at")
            )
            event = enqueue_artifact_projection_changed(
                artifact=graph["artifact"],
                causation_uid=generate_uuid7(),
                reason=ArtifactProjectionReason.TOMBSTONED,
            )
        self.assertEqual(event.event_type, ARTIFACT_PROJECTION_EVENT_TYPE)
        self.assertNotIn("acl_snapshot", event.payload)
        values["artifact_handler"].handle(_envelope(event))
        self.assertTrue(
            all(
                point.payload.artifact_status.value == "tombstoned"
                and not point.payload.is_current
                for point in values["fake"].points
            )
        )

        graph["artifact"].status = ArtifactStatus.ACTIVE.value
        graph["artifact"].tombstoned_at = None
        with transaction.atomic():
            graph["artifact"].save(
                update_fields=("status", "tombstoned_at", "updated_at")
            )
            restore = enqueue_artifact_projection_changed(
                artifact=graph["artifact"],
                causation_uid=generate_uuid7(),
                reason=ArtifactProjectionReason.RESTORED,
            )
        values["artifact_handler"].handle(_envelope(restore))
        self.assertTrue(
            all(
                point.payload.artifact_status.value == "active"
                and point.payload.is_current
                for point in values["fake"].points
            )
        )

    def test_exact_delete_is_sorted_bounded_verified_wait_true_and_idempotent(self):
        graph = self._finalized_graph(chunk_count=3)
        values = self._components(graph)
        values["revision_handler"].handle(_envelope(graph["event"]))
        chunk_uids = tuple(
            sorted(
                KnowledgeChunk.objects.filter(revision=graph["revision"])
                .values_list("uid", flat=True)
            )
        )
        batch_uid = generate_uuid7()
        with transaction.atomic():
            event = enqueue_qdrant_point_delete(
                project=self.project,
                causation_uid=generate_uuid7(),
                deletion_batch_uid=batch_uid,
                chunk_uids=chunk_uids,
            )
        values["fake"].queue_failure(
            operation="delete_exact",
            code=ProjectionErrorCode.QDRANT_TIMEOUT,
            after_effect=True,
        )

        values["delete_handler"].handle(_envelope(event))
        values["delete_handler"].handle(_envelope(event))

        self.assertEqual(values["fake"].point_count, 0)
        deletes = [
            item for item in values["fake"].calls if item.operation == "delete_exact"
        ]
        self.assertEqual(len(deletes), 1)
        self.assertTrue(deletes[0].wait)
        with self.assertRaises(ValueError):
            with transaction.atomic():
                enqueue_qdrant_point_delete(
                    project=self.project,
                    causation_uid=generate_uuid7(),
                    deletion_batch_uid=generate_uuid7(),
                    chunk_uids=tuple("f" * 64 for _ in range(POINT_DELETE_BATCH_SIZE + 1)),
                )

    def test_handlers_are_inert_until_explicit_registry_injection(self):
        graph = self._finalized_graph(chunk_count=1)
        values = self._components(graph)
        registry = ProjectionHandlerRegistry()
        self.assertEqual(len(registry), 0)
        with mock.patch("socket.socket") as socket_factory:
            register_qdrant_projection_handlers(
                registry=registry,
                revision_handler=values["revision_handler"],
                artifact_handler=values["artifact_handler"],
                delete_handler=values["delete_handler"],
            )
        self.assertEqual(len(registry), 3)
        socket_factory.assert_not_called()

    def test_reconciliation_classifies_all_nine_drifts_with_read_only_checks(self):
        graph = self._finalized_graph(chunk_count=2)
        values = self._components(graph)
        handler = values["revision_handler"]
        fake = values["fake"]
        handler.handle(_envelope(graph["event"]))
        originals = fake.points
        first, second = originals

        self.assertEqual(
            check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            ),
            (),
        )

        observed_types = set()

        fake.delete_exact((first.identity.point_id,), wait=True)
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        fake.seed(first)

        fake.seed(self._point_with_payload(first, title="Changed title"))
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        fake.seed(first)

        vector_values = first.payload.model_dump(
            mode="python",
            exclude={"point_projection_sha256"},
        )
        vector_values["dense_vector_sha256"] = (
            second.dense_vector.vector_sha256
        )
        vector_payload = QdrantPointPayload.from_body(
            QdrantPointPayloadBody(**vector_values)
        )
        fake.seed(
            QdrantProjectionPoint(
                identity=first.identity,
                payload=vector_payload,
                dense_vector=second.dense_vector,
                sparse_vector=first.sparse_vector,
            )
        )
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        fake.seed(first)

        fake.seed(self._point_with_payload(first, is_current=False))
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        fake.seed(first)

        fake.seed(self._point_with_payload(first, acl_hash="e" * 64))
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        fake.seed(first)

        fake.seed(
            self._point_with_payload(
                first,
                projection_state="staged",
                is_current=False,
            )
        )
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        fake.seed(first)

        collision = QdrantProjectionPoint(
            identity=type(second.identity)(
                point_id=first.identity.point_id,
                chunk_uid=second.identity.chunk_uid,
                project_uid=second.identity.project_uid,
            ),
            payload=second.payload,
            dense_vector=second.dense_vector,
            sparse_vector=second.sparse_vector,
        )
        fake.seed(collision)
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        fake.seed(first)

        unexpected_uid = "f" * 64
        unexpected_values = first.payload.model_dump(
            mode="python",
            exclude={"point_projection_sha256"},
        )
        unexpected_values["chunk_uid"] = unexpected_uid
        unexpected_payload = QdrantPointPayload.from_body(
            QdrantPointPayloadBody(**unexpected_values)
        )
        fake.seed(
            QdrantProjectionPoint(
                identity=build_qdrant_point_identity(
                    chunk_uid=unexpected_uid,
                    project_uid=str(self.project.uid),
                ),
                payload=unexpected_payload,
                dense_vector=first.dense_vector,
                sparse_vector=first.sparse_vector,
            )
        )
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )

        fake.set_active_compatibility_hash("d" * 64)
        calls_before = len(fake.calls)
        observed_types.update(
            drift.drift_type
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
        )
        check_calls = fake.calls[calls_before:]
        self.assertFalse(
            any(
                call.operation in {"upsert", "set_payload", "delete_exact"}
                for call in check_calls
            )
        )
        self.assertEqual(observed_types, set(QdrantProjectionDriftType))

    def test_reconciliation_repair_only_enqueues_standard_idempotent_events(self):
        graph = self._finalized_graph(chunk_count=1)
        values = self._components(graph)
        handler = values["revision_handler"]
        handler.handle(_envelope(graph["event"]))
        point = values["fake"].points[0]
        values["fake"].delete_exact((point.identity.point_id,), wait=True)
        missing = next(
            drift
            for drift in check_qdrant_revision_projection(
                handler=handler,
                revision_uid=graph["revision"].uid,
            )
            if drift.drift_type is QdrantProjectionDriftType.MISSING_POINT
        )
        causation_uid = generate_uuid7()

        with self.assertRaises(QdrantProjectionReconciliationError):
            repair_qdrant_projection_drift(
                drift=missing,
                causation_uid=causation_uid,
            )
        with transaction.atomic():
            first_uid = repair_qdrant_projection_drift(
                drift=missing,
                causation_uid=causation_uid,
            )
            second_uid = repair_qdrant_projection_drift(
                drift=missing,
                causation_uid=causation_uid,
            )
        self.assertEqual(first_uid, second_uid)
        repair_event = ProjectionOutboxEvent.objects.get(uid=first_uid)
        self.assertEqual(repair_event.event_type, "knowledge.revision_chunks_ready")
        self.assertNotIn("text", repair_event.payload)

        different_plan = replace(
            missing,
            drift_type=QdrantProjectionDriftType.CURRENT_MISMATCH,
        )
        with self.assertRaises(QdrantProjectionRepairConflictError):
            with transaction.atomic():
                repair_qdrant_projection_drift(
                    drift=different_plan,
                    causation_uid=causation_uid,
                )

        alias = replace(
            missing,
            drift_type=QdrantProjectionDriftType.ALIAS_MISMATCH,
            chunk_uid=None,
        )
        with self.assertRaises(QdrantProjectionRepairUnsupportedError):
            with transaction.atomic():
                repair_qdrant_projection_drift(
                    drift=alias,
                    causation_uid=generate_uuid7(),
                )
