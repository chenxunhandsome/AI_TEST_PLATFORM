"""Offline WP-202 action 8 filtered retrieval and reauthorization tests."""

from __future__ import annotations

import hashlib
import unicodedata
import uuid
from datetime import datetime, timezone as datetime_timezone
from unittest import mock

from asgiref.sync import async_to_sync
from django.db import transaction
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.models import QueryResponse as HttpQueryResponse
from qdrant_client.http.models import ScoredPoint

from apps.core.identifiers import generate_uuid7
from apps.knowledge.contracts import ACLPrincipalType, ArtifactKind
from apps.knowledge.embeddings.contracts import (
    DenseEmbeddingConfig,
    DenseErrorCode,
    DenseVector,
)
from apps.knowledge.embeddings.fake import (
    DeterministicFakeDenseAdapter,
    InMemoryDenseEmbeddingCache,
)
from apps.knowledge.embeddings.service import DenseEmbeddingService
from apps.knowledge.ingestion.persistence import finalize_chunk_persistence
from apps.knowledge.models import ProjectionOutboxEvent
from apps.knowledge.projections.qdrant import (
    DENSE_PROJECTION_SUB_BATCH_SIZE,
    DeterministicFakeQdrantProjectionPort,
    RevisionChunksReadyProjectionHandler,
)
from apps.knowledge.projections.registry import ProjectionEventEnvelope
from apps.knowledge.retrieval.contracts import (
    DenseVectorCompatibility,
    MandatoryACLFilter,
    QdrantCollectionCompatibility,
    QdrantPointPayload,
    QdrantPointPayloadBody,
    SparseVectorCompatibility,
    VectorStorageCompatibility,
    compute_acl_principal_sha256,
    derive_qdrant_point_id,
)
from apps.knowledge.retrieval.filtered import (
    QDRANT_AUTHORIZATION_PAYLOAD_FIELDS,
    DeterministicFakeFilteredQdrantReader,
    FilteredQdrantCandidate,
    QdrantCandidatePayload,
    QdrantReadErrorCode,
    RetrievalScope,
)
from apps.knowledge.retrieval.lexical import (
    LEXICAL_UNICODE_VERSION,
    LexicalV1Encoder,
)
from apps.knowledge.retrieval.qdrant import (
    SDKQdrantFilteredReader,
    serialized_filter_payload,
    serialized_filtered_retrieval_filter,
)
from apps.knowledge.retrieval.reranker import (
    DeterministicFakeReranker,
    RerankerErrorCode,
    RerankerResponse,
    RerankerScore,
)
from apps.knowledge.retrieval.vector import (
    MAX_WP303_VECTOR_RESULTS,
    RetrievalFailureCode,
    VectorRetrievalError,
    VectorRetrievalService,
    WP303VectorCandidateBatch,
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


def _mandatory_filter(project_uid, compatibility_hash) -> MandatoryACLFilter:
    project = str(project_uid)
    hashes = tuple(
        sorted(
            (
                compute_acl_principal_sha256(
                    project_uid=project,
                    principal_type=ACLPrincipalType.PROJECT,
                    canonical_identifier=project,
                ),
                compute_acl_principal_sha256(
                    project_uid=project,
                    principal_type=ACLPrincipalType.EVERYONE,
                    canonical_identifier="*",
                ),
            )
        )
    )
    return MandatoryACLFilter(
        project_uid=project,
        collection_compatibility_hash=compatibility_hash,
        request_principal_hashes=hashes,
    )


class FilterCompilationTests(SimpleTestCase):
    def test_scope_only_appends_to_the_complete_mandatory_filter(self):
        project_uid = generate_uuid7()
        mandatory = _mandatory_filter(project_uid, "1" * 64)
        scope = RetrievalScope(
            source_uids=(str(generate_uuid7()),),
            artifact_kinds=(ArtifactKind.DOCUMENT,),
            include_derived=False,
        )

        base = serialized_filter_payload(mandatory)
        compiled = serialized_filtered_retrieval_filter(mandatory, scope)

        self.assertEqual(compiled["must"][: len(base["must"])], base["must"])
        self.assertEqual(
            [item["key"] for item in compiled["must"][len(base["must"]) :]],
            ["source_uid", "artifact_kind", "derived"],
        )
        self.assertNotIn("text", QDRANT_AUTHORIZATION_PAYLOAD_FIELDS)
        self.assertNotIn("title", QDRANT_AUTHORIZATION_PAYLOAD_FIELDS)
        self.assertNotIn("structural_path", QDRANT_AUTHORIZATION_PAYLOAD_FIELDS)
        self.assertNotIn("acl_allow_hashes", QDRANT_AUTHORIZATION_PAYLOAD_FIELDS)
        self.assertNotIn("acl_deny_hashes", QDRANT_AUTHORIZATION_PAYLOAD_FIELDS)


class FilteredVectorRetrievalTests(
    ChunkPersistenceFixtureMixin,
    TransactionTestCase,
):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(username=f"wp202-read-{generate_uuid7()}")
        self.project = Project.objects.create(
            name="WP-202 filtered retrieval",
            owner=self.owner,
        )
        ChunkPersistenceFixtureMixin.setUp(self)

    @staticmethod
    def _envelope(event: ProjectionOutboxEvent) -> ProjectionEventEnvelope:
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
            attempt=1,
        )

    def _ready_projection(self, *, chunk_count: int = 4):
        graph = self.graph(chunk_count=chunk_count)
        self.persist_all(graph, batch_size=64)
        graph["job"].refresh_from_db()
        receipt = finalize_chunk_persistence(**self.final_kwargs(graph))
        event = ProjectionOutboxEvent.objects.get(uid=receipt.outbox_event_uid)

        encoder = LexicalV1Encoder(unicode_data=SyntheticUnicode15())
        chunks = tuple(graph["revision"].chunks.order_by("ordinal", "uid"))
        snapshot = encoder.build_snapshot(
            tuple(
                encoder.build_document_input(
                    title=graph["artifact"].title,
                    structural_path=chunk.structural_path,
                    text=chunk.text,
                )
                for chunk in chunks
            )
        )
        config = DenseEmbeddingConfig(
            model_fingerprint="1" * 64,
            batch_size=DENSE_PROJECTION_SUB_BATCH_SIZE,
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
        projection_qdrant = DeterministicFakeQdrantProjectionPort(
            compatibility_hash=compatibility.compatibility_hash
        )
        projection = RevisionChunksReadyProjectionHandler(
            qdrant=projection_qdrant,
            dense_embedder=DeterministicFakeDenseAdapter(config=config),
            lexical_encoder=encoder,
            lexical_snapshot=snapshot,
            compatibility=compatibility,
        )
        projection.handle(self._envelope(event))
        graph["revision"].refresh_from_db()
        graph["artifact"].refresh_from_db()
        self.assertEqual(graph["revision"].status, "ready")
        return {
            "graph": graph,
            "encoder": encoder,
            "snapshot": snapshot,
            "config": config,
            "compatibility": compatibility,
            "points": projection_qdrant.points,
        }

    @staticmethod
    def _candidate(point, *, score: float, point_id=None, **payload_updates):
        payload = QdrantCandidatePayload.from_projection_payload(point.payload)
        values = payload.model_dump(mode="python")
        values.update(payload_updates)
        return FilteredQdrantCandidate(
            point_id=point.identity.point_id if point_id is None else point_id,
            score=score,
            payload=QdrantCandidatePayload(**values),
        )

    def _service(
        self,
        prepared,
        *,
        dense_candidates=(),
        lexical_candidates=(),
        dense_failures=(),
        lexical_failures=(),
        dense_embedding_failures=(),
        reranker=None,
    ):
        adapter = DeterministicFakeDenseAdapter(
            config=prepared["config"],
            failures=dense_embedding_failures,
        )
        dense = DenseEmbeddingService(
            adapter=adapter,
            cache=InMemoryDenseEmbeddingCache(),
            clock=lambda: datetime.now(datetime_timezone.utc),
        )
        reader = DeterministicFakeFilteredQdrantReader(
            dense_candidates=dense_candidates,
            lexical_candidates=lexical_candidates,
            dense_failures=dense_failures,
            lexical_failures=lexical_failures,
        )
        service = VectorRetrievalService(
            dense_embedder=dense,
            lexical_encoder=prepared["encoder"],
            lexical_snapshot=prepared["snapshot"],
            qdrant=reader,
            compatibility=prepared["compatibility"],
            reranker=reranker,
        )
        return service, adapter, reader

    def test_authorized_dense_sparse_rrf_and_reranker_return_safe_mysql_identity(self):
        prepared = self._ready_projection(chunk_count=4)
        points = sorted(prepared["points"], key=lambda item: item.payload.ordinal)
        dense_candidates = tuple(
            self._candidate(point, score=1.0 - index / 10.0)
            for index, point in enumerate(points)
        )
        lexical_candidates = tuple(
            self._candidate(point, score=0.5 + index / 10.0)
            for index, point in enumerate(reversed(points))
        )
        reranker = DeterministicFakeReranker()
        service, _adapter, reader = self._service(
            prepared,
            dense_candidates=dense_candidates,
            lexical_candidates=lexical_candidates,
            reranker=reranker,
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        with mock.patch(
            "socket.create_connection",
            side_effect=AssertionError("network"),
        ), mock.patch(
            "asyncio.open_connection",
            side_effect=AssertionError("network"),
        ):
            with self.assertNumQueries(1):
                batch = service.retrieve(
                    query="退款 PAY-123",
                    mandatory_filter=mandatory,
                )

        self.assertEqual(batch.status.value, "succeeded")
        self.assertEqual(len(batch.candidates), 4)
        self.assertEqual(batch.trace.dense_authorized_count, 4)
        self.assertEqual(batch.trace.lexical_authorized_count, 4)
        self.assertTrue(batch.trace.reranker_called)
        self.assertEqual(len(reader.calls), 2)
        self.assertEqual({item.filter_hash for item in reader.calls}, {mandatory.filter_hash})
        self.assertTrue(all(item.with_vectors is False for item in reader.calls))
        self.assertEqual(len(reranker.calls), 1)
        safe_shape = batch.model_dump(mode="json")
        serialized = repr(safe_shape)
        self.assertNotIn("退款 PAY-123", serialized)
        self.assertNotIn(prepared["graph"]["artifact"].title, serialized)
        self.assertNotIn("text", safe_shape["candidates"][0])
        self.assertNotIn("structural_path", safe_shape["candidates"][0])

    def test_sdk_reader_uses_alias_named_vector_whitelist_and_no_vectors(self):
        prepared = self._ready_projection(chunk_count=1)
        point = prepared["points"][0]
        payload = QdrantCandidatePayload.from_projection_payload(point.payload)
        response = HttpQueryResponse(
            points=[
                ScoredPoint(
                    id=uuid.UUID(point.identity.point_id),
                    version=1,
                    score=0.75,
                    payload=payload.model_dump(mode="json"),
                    vector=None,
                )
            ]
        )
        client = AsyncQdrantClient(
            url="http://127.0.0.1:6333",
            check_compatibility=False,
            cloud_inference=False,
        )
        reader = SDKQdrantFilteredReader(client)
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )
        query_points = mock.AsyncMock(return_value=response)

        try:
            with mock.patch.object(client, "query_points", query_points):
                result = async_to_sync(reader.search_dense)(
                    vector=DenseVector.from_values([1.0] + [0.0] * 1_023),
                    mandatory_filter=mandatory,
                    scope=RetrievalScope(),
                    limit=240,
                )
        finally:
            async_to_sync(client.close)()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].payload.chunk_uid, point.payload.chunk_uid)
        call = query_points.await_args.kwargs
        self.assertEqual(call["collection_name"], "testhub_knowledge_active")
        self.assertEqual(call["using"], "dense")
        self.assertEqual(call["limit"], 240)
        self.assertIs(call["with_vectors"], False)
        self.assertEqual(
            tuple(call["with_payload"].include),
            QDRANT_AUTHORIZATION_PAYLOAD_FIELDS,
        )
        self.assertEqual(
            call["query_filter"].model_dump(mode="json", exclude_none=True),
            serialized_filtered_retrieval_filter(mandatory, RetrievalScope()),
        )

    def test_mysql_reauthorization_drops_spoofed_identity_hash_and_missing_rows(self):
        prepared = self._ready_projection(chunk_count=6)
        points = sorted(prepared["points"], key=lambda item: item.payload.ordinal)
        other = Project.objects.create(
            name="Other project",
            owner=self.owner,
        )
        missing_uid = hashlib.sha256(b"missing-chunk").hexdigest()
        candidates = (
            self._candidate(points[0], score=1.0),
            self._candidate(
                points[1],
                score=9.0,
                project_uid=str(other.uid),
            ),
            self._candidate(
                points[2],
                score=8.0,
                point_id=derive_qdrant_point_id(hashlib.sha256(b"wrong-point").hexdigest()),
            ),
            self._candidate(
                points[3],
                score=7.0,
                search_text_sha256="f" * 64,
            ),
            self._candidate(
                points[4],
                score=6.0,
                point_projection_sha256="e" * 64,
            ),
            self._candidate(
                points[5],
                score=10.0,
                point_id=derive_qdrant_point_id(missing_uid),
                chunk_uid=missing_uid,
            ),
        )
        service, _adapter, _reader = self._service(
            prepared,
            dense_candidates=candidates,
            lexical_candidates=(),
            reranker=DeterministicFakeReranker(),
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        with self.assertNumQueries(1):
            batch = service.retrieve(
                query="退款 PAY-123",
                mandatory_filter=mandatory,
            )

        self.assertEqual(
            [item.chunk_uid for item in batch.candidates],
            [points[0].payload.chunk_uid],
        )
        drops = batch.trace.authorization_drops
        self.assertEqual(drops.project_mismatch, 1)
        self.assertEqual(drops.point_identity_mismatch, 1)
        self.assertEqual(drops.search_text_mismatch, 1)
        self.assertEqual(drops.payload_mismatch, 1)
        self.assertEqual(drops.chunk_missing, 1)
        self.assertEqual(drops.total, 5)

    def test_unauthorized_high_scores_do_not_change_authorized_rank(self):
        prepared = self._ready_projection(chunk_count=3)
        points = sorted(prepared["points"], key=lambda item: item.payload.ordinal)
        missing_uid = hashlib.sha256(b"unauthorized-rank").hexdigest()
        dense = (
            self._candidate(
                points[2],
                score=100.0,
                point_id=derive_qdrant_point_id(missing_uid),
                chunk_uid=missing_uid,
            ),
            self._candidate(points[1], score=0.5),
            self._candidate(points[0], score=0.5),
        )
        service, _adapter, _reader = self._service(
            prepared,
            dense_candidates=dense,
            reranker=DeterministicFakeReranker(),
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        batch = service.retrieve(query="退款", mandatory_filter=mandatory)

        expected = sorted((points[0].payload.chunk_uid, points[1].payload.chunk_uid))
        self.assertEqual([item.chunk_uid for item in batch.candidates], expected)
        self.assertEqual([item.dense_rank for item in batch.candidates], [1, 2])

    def test_authoritative_artifact_current_and_revision_status_each_fail_closed(self):
        prepared = self._ready_projection(chunk_count=1)
        point = prepared["points"][0]
        candidate = self._candidate(point, score=1.0)
        service, _adapter, _reader = self._service(
            prepared,
            dense_candidates=(candidate,),
            reranker=DeterministicFakeReranker(),
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )
        artifact = prepared["graph"]["artifact"]
        revision = prepared["graph"]["revision"]

        artifact.status = "tombstoned"
        artifact.tombstoned_at = timezone.now()
        artifact.save(update_fields=["status", "tombstoned_at"])
        tombstoned = service.retrieve(query="退款", mandatory_filter=mandatory)
        self.assertEqual(tombstoned.trace.authorization_drops.artifact_inactive, 1)

        artifact.status = "active"
        artifact.tombstoned_at = None
        artifact.save(update_fields=["status", "tombstoned_at"])
        artifact.current_revision = None
        artifact.save(update_fields=["current_revision"])
        stale = service.retrieve(query="退款", mandatory_filter=mandatory)
        self.assertEqual(
            stale.trace.authorization_drops.current_revision_mismatch,
            1,
        )

        artifact.current_revision = revision
        artifact.save(update_fields=["current_revision"])
        revision.status = "degraded"
        revision.save(update_fields=["status"])
        degraded = service.retrieve(query="退款", mandatory_filter=mandatory)
        self.assertEqual(degraded.trace.authorization_drops.revision_not_ready, 1)
        self.assertEqual(degraded.candidates, ())

    def test_authoritative_deny_precedence_revokes_a_stale_qdrant_candidate(self):
        prepared = self._ready_projection(chunk_count=1)
        point = prepared["points"][0]
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )
        project_hash, everyone_hash = (
            compute_acl_principal_sha256(
                project_uid=str(self.project.uid),
                principal_type=kind,
                canonical_identifier=(
                    str(self.project.uid)
                    if kind is ACLPrincipalType.PROJECT
                    else "*"
                ),
            )
            for kind in (ACLPrincipalType.PROJECT, ACLPrincipalType.EVERYONE)
        )
        artifact = prepared["graph"]["artifact"]
        artifact.acl_mode = "restricted"
        artifact.acl_snapshot = {
            "schema_version": "knowledge-acl-snapshot/1.0",
            "mode": "restricted",
            "entries": [
                {
                    "principal_type": "everyone",
                    "principal_sha256": everyone_hash,
                    "effect": "allow",
                },
                {
                    "principal_type": "project",
                    "principal_sha256": project_hash,
                    "effect": "deny",
                },
            ],
        }
        artifact.save(update_fields=["acl_mode", "acl_snapshot"])
        artifact.refresh_from_db()

        values = point.payload.model_dump(
            mode="python",
            exclude={"point_projection_sha256"},
        )
        values.update(
            acl_mode="restricted",
            acl_hash=artifact.acl_hash,
            acl_allow_hashes=(everyone_hash,),
            acl_deny_hashes=(project_hash,),
        )
        updated_payload = QdrantPointPayload.from_body(
            QdrantPointPayloadBody(**values)
        )
        candidate = FilteredQdrantCandidate(
            point_id=point.identity.point_id,
            score=1.0,
            payload=QdrantCandidatePayload.from_projection_payload(updated_payload),
        )
        service, _adapter, _reader = self._service(
            prepared,
            dense_candidates=(candidate,),
            reranker=DeterministicFakeReranker(),
        )

        batch = service.retrieve(query="退款", mandatory_filter=mandatory)

        self.assertEqual(batch.candidates, ())
        self.assertEqual(batch.trace.authorization_drops.acl_denied, 1)

    def test_single_modality_lexical_no_terms_and_double_failure_are_explicit(self):
        prepared = self._ready_projection(chunk_count=1)
        candidate = self._candidate(prepared["points"][0], score=1.0)
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        service, _adapter, reader = self._service(
            prepared,
            dense_candidates=(candidate,),
            reranker=DeterministicFakeReranker(),
        )
        lexical_empty = service.retrieve(query="...", mandatory_filter=mandatory)
        self.assertEqual(lexical_empty.status.value, "degraded")
        self.assertEqual(
            tuple(item.value for item in lexical_empty.degraded_codes),
            ("lexical_no_terms",),
        )
        self.assertEqual([item.modality.value for item in reader.calls], ["dense"])

        service, _adapter, reader = self._service(
            prepared,
            dense_failures=(QdrantReadErrorCode.TIMEOUT,),
            lexical_failures=(QdrantReadErrorCode.UNAVAILABLE,),
        )
        failed = service.retrieve(query="退款", mandatory_filter=mandatory)
        self.assertEqual(failed.status.value, "failed")
        self.assertIs(failed.failure_code, RetrievalFailureCode.RETRIEVAL_UNAVAILABLE)
        self.assertEqual(len(failed.candidates), 0)
        self.assertEqual(
            tuple(item.value for item in failed.degraded_codes),
            ("qdrant_dense_timeout", "qdrant_lexical_unavailable"),
        )
        self.assertEqual(len(reader.calls), 2)

    def test_reranker_timeout_and_invalid_indices_fall_back_to_exact_rrf(self):
        prepared = self._ready_projection(chunk_count=3)
        points = sorted(prepared["points"], key=lambda item: item.payload.ordinal)
        candidates = tuple(
            self._candidate(point, score=1.0 - index / 10.0)
            for index, point in enumerate(points)
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )
        expected = [item.payload.chunk_uid for item in candidates]

        for reranker, code in (
            (
                DeterministicFakeReranker(
                    failures=(RerankerErrorCode.TIMEOUT,)
                ),
                "reranker_timeout",
            ),
            (
                DeterministicFakeReranker(
                    responses=(
                        RerankerResponse(
                            items=(
                                RerankerScore(index=0, relevance_score=0.9),
                                RerankerScore(index=0, relevance_score=0.8),
                                RerankerScore(index=1, relevance_score=0.7),
                            )
                        ),
                    )
                ),
                "reranker_response_invalid",
            ),
        ):
            with self.subTest(code=code):
                service, _adapter, _reader = self._service(
                    prepared,
                    dense_candidates=candidates,
                    reranker=reranker,
                )
                batch = service.retrieve(query="退款", mandatory_filter=mandatory)
                self.assertEqual([item.chunk_uid for item in batch.candidates], expected)
                self.assertIn(code, tuple(item.value for item in batch.degraded_codes))
                self.assertTrue(all(item.reranker_score is None for item in batch.candidates))

    def test_transaction_guard_prevents_every_provider_call(self):
        prepared = self._ready_projection(chunk_count=1)
        reranker = DeterministicFakeReranker()
        service, adapter, reader = self._service(
            prepared,
            reranker=reranker,
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        with transaction.atomic():
            with self.assertRaises(VectorRetrievalError) as context:
                service.retrieve(query="退款", mandatory_filter=mandatory)

        self.assertEqual(context.exception.code, "provider_call_inside_transaction")
        self.assertEqual(adapter.requests, [])
        self.assertEqual(reader.calls, [])
        self.assertEqual(reranker.calls, [])

    def test_wp303_seam_can_return_more_than_public_twenty_without_reranker_or_text(self):
        prepared = self._ready_projection(chunk_count=21)
        points = sorted(prepared["points"], key=lambda item: item.payload.ordinal)
        candidates = tuple(
            self._candidate(point, score=1.0 - index / 100.0)
            for index, point in enumerate(points)
        )
        reranker = DeterministicFakeReranker()
        service, _adapter, _reader = self._service(
            prepared,
            dense_candidates=candidates,
            reranker=reranker,
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        public = service.retrieve(
            query="authorized candidates",
            mandatory_filter=mandatory,
        )
        reranker_calls_after_public = len(reranker.calls)
        internal = service.retrieve_for_wp303(
            query="authorized candidates",
            mandatory_filter=mandatory,
            limit=21,
        )

        self.assertEqual(len(public.candidates), 20)
        self.assertEqual(reranker_calls_after_public, 1)
        self.assertIs(type(internal), WP303VectorCandidateBatch)
        self.assertEqual(len(internal.candidates), 21)
        self.assertEqual(len(reranker.calls), reranker_calls_after_public)
        self.assertEqual(MAX_WP303_VECTOR_RESULTS, 80)
        self.assertNotIn("text", internal.model_dump(mode="json")["candidates"][0])
        with self.assertRaises(VectorRetrievalError):
            service.retrieve_for_wp303(
                query="authorized candidates",
                mandatory_filter=mandatory,
                limit=81,
            )

    def test_prefetch_240_authorized_60_rrf_80_and_reranker_20_bounds(self):
        prepared = self._ready_projection(chunk_count=120)
        points = sorted(prepared["points"], key=lambda item: item.payload.ordinal)

        def missing_candidates(prefix: str):
            values = []
            for index in range(120):
                uid = hashlib.sha256(f"{prefix}-{index}".encode("ascii")).hexdigest()
                values.append(
                    self._candidate(
                        points[index],
                        score=1_000.0 - index,
                        point_id=derive_qdrant_point_id(uid),
                        chunk_uid=uid,
                    )
                )
            return tuple(values)

        dense_real = tuple(
            self._candidate(point, score=120.0 - point.payload.ordinal)
            for point in points
        )
        lexical_real = tuple(
            self._candidate(point, score=float(point.payload.ordinal + 1))
            for point in points
        )
        dense = missing_candidates("dense-missing") + dense_real
        lexical = missing_candidates("lexical-missing") + lexical_real
        reranker = DeterministicFakeReranker()
        service, _adapter, reader = self._service(
            prepared,
            dense_candidates=dense,
            lexical_candidates=lexical,
            reranker=reranker,
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        batch = service.retrieve(query="退款 PAY-123", mandatory_filter=mandatory)

        self.assertEqual([item.limit for item in reader.calls], [240, 240])
        self.assertEqual(batch.trace.dense_candidate_count, 240)
        self.assertEqual(batch.trace.lexical_candidate_count, 240)
        self.assertEqual(batch.trace.dense_eligible_count, 120)
        self.assertEqual(batch.trace.lexical_eligible_count, 120)
        self.assertEqual(batch.trace.dense_authorized_count, 60)
        self.assertEqual(batch.trace.lexical_authorized_count, 60)
        self.assertEqual(batch.trace.fused_count, 120)
        self.assertEqual(batch.trace.reranker_input_count, 80)
        self.assertEqual(reranker.calls[0].top_n, 20)
        self.assertEqual(len(reranker.calls[0].chunk_uids), 80)
        self.assertEqual(len(batch.candidates), 20)

    def test_dense_failure_uses_lexical_and_unregistered_reranker_is_visible(self):
        prepared = self._ready_projection(chunk_count=1)
        candidate = self._candidate(prepared["points"][0], score=1.0)
        service, _adapter, _reader = self._service(
            prepared,
            lexical_candidates=(candidate,),
            dense_embedding_failures=(DenseErrorCode.TIMEOUT,),
            reranker=None,
        )
        mandatory = _mandatory_filter(
            self.project.uid,
            prepared["compatibility"].compatibility_hash,
        )

        batch = service.retrieve(query="退款", mandatory_filter=mandatory)

        self.assertEqual(batch.status.value, "degraded")
        self.assertEqual(
            tuple(item.value for item in batch.degraded_codes),
            ("dense_timeout", "reranker_unavailable"),
        )
        self.assertEqual(len(batch.candidates), 1)
