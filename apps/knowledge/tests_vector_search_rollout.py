"""Offline WP-202 Action 9 flags, search, trace, and rollout coverage."""

from __future__ import annotations

import hashlib
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.core.files.storage import InMemoryStorage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.parsers import JSONParser

from apps.ai_orchestration.context_models import RetrievalTrace
from apps.ai_orchestration.run_models import AIRun, AIRunStage
from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts import ArtifactStorageAdapter
from apps.knowledge.artifacts.manifest import ArtifactManifest
from apps.knowledge.ingestion.persistence import finalize_chunk_persistence
from apps.knowledge.knowledge_models import ArtifactRevision
from apps.knowledge.projections.registry import ProjectionHandlerRegistry
from apps.knowledge.retrieval.contracts import (
    RetrievalStatus,
    build_physical_collection_name,
)
from apps.knowledge.retrieval.rollout import (
    DeterministicFakeVectorRolloutPort,
    VectorRolloutController,
    VectorRolloutError,
    VectorRolloutEvidence,
    VectorRolloutOperation,
    VectorRolloutRequest,
)
from apps.knowledge.retrieval.surface import (
    KnowledgeVectorSearchRequest,
    VectorSearchRuntime,
)
from apps.knowledge.retrieval.vector import (
    AuthorizationDropCounts,
    RetrievalTraceSummary,
    VectorCandidate,
    VectorCandidateBatch,
)
from apps.knowledge.retrieval.wiring import (
    register_qdrant_projection_handlers_if_enabled,
)
from apps.knowledge.tests_ingestion_persistence import ChunkPersistenceFixtureMixin
from apps.projects.models import Project
from apps.users.models import User
from backend.feature_flags import (
    hybrid_retrieval_read_enabled,
    knowledge_vector_search_enabled,
    qdrant_projection_write_enabled,
)


SEARCH_ROOTS = {"knowledge_api": True, "qdrant_retrieval": True}
COMPATIBILITY_HASH = "a" * 64


def _nested_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _nested_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _nested_keys(child)


class QdrantFlagAndWiringTests(SimpleTestCase):
    def test_effective_write_read_and_public_search_latches_are_independent(self):
        combinations = (
            ({}, True, True, False, False, False),
            ({"qdrant_retrieval": True}, True, False, True, False, False),
            ({"qdrant_retrieval": True}, False, True, False, True, False),
            (SEARCH_ROOTS, False, True, False, True, True),
            (SEARCH_ROOTS, True, False, True, False, False),
        )
        for roots, write, read, expected_write, expected_read, expected_search in combinations:
            with self.subTest(roots=roots, write=write, read=read):
                with override_settings(
                    AI_PLATFORM_FEATURE_FLAGS=roots,
                    QDRANT_PROJECTION_V1_WRITE=write,
                    HYBRID_RETRIEVAL_V2_READ=read,
                ):
                    self.assertIs(qdrant_projection_write_enabled(), expected_write)
                    self.assertIs(hybrid_retrieval_read_enabled(), expected_read)
                    self.assertIs(knowledge_vector_search_enabled(), expected_search)

    def test_health_reports_configuration_only_and_never_opens_a_socket(self):
        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS=SEARCH_ROOTS,
            QDRANT_PROJECTION_V1_WRITE=True,
            HYBRID_RETRIEVAL_V2_READ=True,
        ), mock.patch(
            "socket.create_connection",
            side_effect=AssertionError("network"),
        ) as connector:
            response = self.client.get(reverse("knowledge:health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["secondary_latches"],
            {
                "qdrant_projection_v1_write": "enabled",
                "hybrid_retrieval_v2_read": "enabled",
            },
        )
        connector.assert_not_called()

    def test_projection_handlers_remain_unregistered_until_write_is_enabled(self):
        registry = ProjectionHandlerRegistry()
        handlers = {
            "revision_handler": object(),
            "artifact_handler": object(),
            "delete_handler": object(),
        }
        with mock.patch(
            "apps.knowledge.retrieval.wiring.register_qdrant_projection_handlers"
        ) as register:
            with override_settings(
                AI_PLATFORM_FEATURE_FLAGS={"qdrant_retrieval": True},
                QDRANT_PROJECTION_V1_WRITE=False,
            ):
                self.assertFalse(
                    register_qdrant_projection_handlers_if_enabled(
                        registry=registry,
                        **handlers,
                    )
                )
            register.assert_not_called()

            with override_settings(
                AI_PLATFORM_FEATURE_FLAGS={"qdrant_retrieval": True},
                QDRANT_PROJECTION_V1_WRITE=True,
            ):
                self.assertTrue(
                    register_qdrant_projection_handlers_if_enabled(
                        registry=registry,
                        **handlers,
                    )
                )
            register.assert_called_once()


class KnowledgeVectorSearchRequestTests(SimpleTestCase):
    def test_request_is_closed_strict_and_normalizes_filter_order(self):
        project_uid = str(generate_uuid7())
        source_a = str(generate_uuid7())
        source_b = str(generate_uuid7())
        request = KnowledgeVectorSearchRequest.from_payload(
            {
                "project_uid": project_uid,
                "query": "refund policy",
                "source_uids": [source_b, source_a],
                "artifact_kinds": ["issue", "document"],
                "include_derived": False,
            }
        )
        self.assertEqual(request.top_k, 20)
        self.assertEqual(request.source_uids, tuple(sorted((source_a, source_b))))
        self.assertEqual(
            tuple(item.value for item in request.artifact_kinds),
            ("document", "issue"),
        )

    def test_request_rejects_free_filters_history_graph_and_non_strict_values(self):
        project_uid = str(generate_uuid7())
        base = {"project_uid": project_uid, "query": "safe query"}
        invalid_payloads = [
            {**base, "collection": "candidate"},
            {**base, "filter": {}},
            {**base, "revision_uid": str(generate_uuid7())},
            {**base, "graph": True},
            {**base, "top_k": True},
            {**base, "top_k": 0},
            {**base, "top_k": 21},
            {**base, "include_derived": 1},
            {**base, "artifact_kinds": ["unknown"]},
            {**base, "source_uids": [str(generate_uuid7())] * 2},
            {
                **base,
                "source_uids": [str(generate_uuid7()) for _ in range(33)],
            },
        ]
        for payload in invalid_payloads:
            with self.subTest(keys=tuple(payload)):
                with self.assertRaisesRegex(Exception, "knowledge_search_invalid"):
                    KnowledgeVectorSearchRequest.from_payload(payload)


class _TrackingArtifactStorage(ArtifactStorageAdapter):
    def __init__(self, events):
        self.events = events
        self.backend = InMemoryStorage()
        super().__init__(storage_resolver=lambda _alias: self.backend)

    def put(self, **kwargs):
        self.events.append("artifact_put")
        return super().put(**kwargs)


class _FakeSearchService:
    def __init__(self, *, graph, events, mutate=None, failure=None):
        self.graph = graph
        self.events = events
        self.mutate = mutate
        self.failure = failure
        self.compatibility = SimpleNamespace(
            compatibility_hash=COMPATIBILITY_HASH,
        )
        self.calls = []

    def retrieve(self, *, query, mandatory_filter, scope, top_k):
        self.events.append("retrieve")
        self.calls.append((query, mandatory_filter, scope, top_k))
        if self.failure is not None:
            raise self.failure
        chunk = self.graph["revision"].chunks.order_by("ordinal").first()
        candidate = VectorCandidate(
            project_uid=str(self.graph["artifact"].project.uid),
            source_uid=str(self.graph["source"].uid),
            artifact_uid=str(self.graph["artifact"].uid),
            revision_uid=str(self.graph["revision"].uid),
            chunk_uid=chunk.uid,
            search_text_sha256=chunk.search_text_hash,
            dense_rank=1,
            dense_score=0.9,
            lexical_rank=None,
            lexical_score=None,
            rrf_rank=1,
            rrf_score=1.0 / 61.0,
            reranker_score=None,
            rank=1,
        )
        batch = VectorCandidateBatch(
            project_uid=str(self.graph["artifact"].project.uid),
            status=RetrievalStatus.SUCCEEDED,
            degraded_codes=(),
            failure_code=None,
            compatibility_hash=COMPATIBILITY_HASH,
            filter_hash=mandatory_filter.filter_hash,
            query_sha256=hashlib.sha256(query.encode("utf-8")).hexdigest(),
            candidates=(candidate,),
            trace=RetrievalTraceSummary(
                dense_candidate_count=1,
                lexical_candidate_count=0,
                dense_eligible_count=1,
                lexical_eligible_count=0,
                dense_authorized_count=1,
                lexical_authorized_count=0,
                dense_overflow_count=0,
                lexical_overflow_count=0,
                fused_count=1,
                reranker_input_count=0,
                selected_count=1,
                dense_qdrant_called=True,
                lexical_qdrant_called=False,
                reranker_called=False,
                authorization_completed=True,
                dense_latency_ms=0,
                lexical_latency_ms=0,
                reranker_latency_ms=0,
                authorization_drops=AuthorizationDropCounts(),
            ),
        )
        if self.mutate is not None:
            self.mutate()
        self.events.append("retrieve_return")
        return batch


class KnowledgeVectorSearchAPITests(
    ChunkPersistenceFixtureMixin,
    TransactionTestCase,
):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(
            username=f"wp202-search-{generate_uuid7()}"
        )
        self.other = User.objects.create_user(
            username=f"wp202-other-{generate_uuid7()}"
        )
        self.project = Project.objects.create(
            name="WP-202 search",
            owner=self.owner,
        )
        ChunkPersistenceFixtureMixin.setUp(self)
        self.graph_value = self.graph(chunk_count=1)
        self.persist_all(self.graph_value)
        finalize_chunk_persistence(**self.final_kwargs(self.graph_value))
        ArtifactRevision.objects.filter(pk=self.graph_value["revision"].pk).update(
            status="ready"
        )
        self.graph_value["revision"].refresh_from_db()
        self.graph_value["artifact"].refresh_from_db()
        self.events = []
        self.artifacts = _TrackingArtifactStorage(self.events)

    def runtime(self, *, mutate=None, failure=None):
        service = _FakeSearchService(
            graph=self.graph_value,
            events=self.events,
            mutate=mutate,
            failure=failure,
        )
        return (
            VectorSearchRuntime(
                retrieval_service=service,
                artifact_storage=self.artifacts,
                storage_alias="knowledge_parsed",
            ),
            service,
        )

    def payload(self):
        return {
            "project_uid": str(self.project.uid),
            "query": "refund policy marker",
            "top_k": 1,
            "include_derived": False,
        }

    def test_disabled_gate_and_unauthenticated_request_do_not_parse_body(self):
        url = reverse("knowledge:vector-search")
        with mock.patch.object(
            JSONParser,
            "parse",
            side_effect=AssertionError("disabled body parsed"),
        ) as parser:
            response = self.client.post(
                url,
                data=b'{"query":"not-read"}',
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 404)
        parser.assert_not_called()

        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS=SEARCH_ROOTS,
            HYBRID_RETRIEVAL_V2_READ=True,
        ), mock.patch.object(
            JSONParser,
            "parse",
            side_effect=AssertionError("unauthenticated body parsed"),
        ) as parser:
            response = self.client.post(
                url,
                data=b'{"query":"not-read"}',
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 401)
        parser.assert_not_called()

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=SEARCH_ROOTS,
        HYBRID_RETRIEVAL_V2_READ=True,
    )
    def test_cross_project_access_is_rejected_before_runtime_resolution(self):
        self.client.force_login(self.other)
        with mock.patch(
            "apps.knowledge.api.views.resolve_vector_search_runtime",
            side_effect=AssertionError("runtime resolved before permission"),
        ) as resolver:
            response = self.client.post(
                reverse("knowledge:vector-search"),
                self.payload(),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "knowledge_search_forbidden")
        resolver.assert_not_called()

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=SEARCH_ROOTS,
        HYBRID_RETRIEVAL_V2_READ=True,
    )
    def test_injected_search_persists_query_run_single_stage_and_safe_trace(self):
        runtime, service = self.runtime()
        self.client.force_login(self.owner)
        with mock.patch(
            "apps.knowledge.api.views.resolve_vector_search_runtime",
            return_value=runtime,
        ):
            response = self.client.post(
                reverse("knowledge:vector-search"),
                self.payload(),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload["schema_version"], "knowledge-vector-search-response/1.0")
        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["compatibility_hash"], COMPATIBILITY_HASH)
        self.assertEqual(len(payload["results"]), 1)
        self.assertLessEqual(len(payload["results"][0]["snippet"]), 512)
        self.assertEqual(
            payload["results"][0]["snippet"],
            self.graph_value["revision"].chunks.get().text,
        )
        self.assertEqual(
            self.events,
            ["artifact_put", "retrieve", "retrieve_return", "artifact_put"],
        )
        self.assertEqual(len(service.calls), 1)

        run = AIRun.objects.get(uid=payload["run_uid"])
        stage = AIRunStage.objects.get(run=run)
        trace = RetrievalTrace.objects.get(uid=payload["trace_uid"])
        self.assertEqual(run.run_type, "query_planning")
        self.assertEqual(run.workflow_name, "knowledge-vector-search-v1")
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(stage.stage_key, "vector_search")
        self.assertEqual(stage.status, "succeeded")
        self.assertEqual(AIRunStage.objects.filter(run=run).count(), 1)
        self.assertEqual(trace.run_id, run.uid)
        self.assertEqual(trace.stage_id, stage.uid)
        self.assertEqual(trace.query_hash, run.input_artifact["sha256"])

        query_manifest = ArtifactManifest.model_validate(run.input_artifact)
        trace_manifest = ArtifactManifest.model_validate(trace.trace_artifact)
        with self.artifacts.open(manifest=query_manifest) as query_file:
            query_bytes = query_file.read()
        with self.artifacts.open(manifest=trace_manifest) as trace_file:
            trace_bytes = trace_file.read()
        self.assertIn(b"refund policy marker", query_bytes)
        self.assertNotIn(b"refund policy marker", trace_bytes)
        self.assertNotIn(self.graph_value["revision"].chunks.get().text.encode(), trace_bytes)
        forbidden = {
            "point_id",
            "payload",
            "acl_hash",
            "principal_sha256",
            "model_fingerprint",
            "physical_collection",
            "provider_raw",
            "provider_timing",
        }
        self.assertTrue(forbidden.isdisjoint(_nested_keys(payload)))

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=SEARCH_ROOTS,
        HYBRID_RETRIEVAL_V2_READ=True,
    )
    def test_final_mysql_authorization_race_fails_closed_with_safe_trace(self):
        def revoke():
            artifact = self.graph_value["artifact"]
            artifact.status = "tombstoned"
            artifact.tombstoned_at = timezone.now()
            artifact.save(update_fields=["status", "tombstoned_at"])

        runtime, _service = self.runtime(mutate=revoke)
        self.client.force_login(self.owner)
        with mock.patch(
            "apps.knowledge.api.views.resolve_vector_search_runtime",
            return_value=runtime,
        ):
            response = self.client.post(
                reverse("knowledge:vector-search"),
                self.payload(),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["code"],
            "knowledge_search_authorization_changed",
            (response.content, self.events, RetrievalTrace.objects.count()),
        )
        self.assertIsNotNone(response.json()["trace_id"])
        trace = RetrievalTrace.objects.get(uid=response.json()["trace_id"])
        self.assertEqual(trace.status, "failed")
        run = AIRun.objects.get(uid=trace.run_id)
        self.assertEqual(run.status, "failed")
        self.assertNotIn("refund policy marker", repr(trace.__dict__))

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=SEARCH_ROOTS,
        HYBRID_RETRIEVAL_V2_READ=True,
    )
    def test_runtime_unavailable_and_provider_exception_use_fixed_safe_errors(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("knowledge:vector-search"),
            self.payload(),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "knowledge_search_unavailable")

        marker = "provider-authorization-body-must-never-escape"
        runtime, _service = self.runtime(failure=RuntimeError(marker))
        with mock.patch(
            "apps.knowledge.api.views.resolve_vector_search_runtime",
            return_value=runtime,
        ):
            failed = self.client.post(
                reverse("knowledge:vector-search"),
                self.payload(),
                content_type="application/json",
            )
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed.json()["code"], "knowledge_search_unavailable")
        self.assertIsNotNone(failed.json()["trace_id"])
        self.assertEqual(
            RetrievalTrace.objects.get(uid=failed.json()["trace_id"]).status,
            "failed",
        )
        self.assertNotIn(marker, failed.content.decode())


def _rollout_values():
    compatibility = "c" * 64
    old = build_physical_collection_name(
        compatibility_hash=compatibility,
        build_number=1,
    )
    candidate = build_physical_collection_name(
        compatibility_hash=compatibility,
        build_number=2,
    )
    return compatibility, old, candidate


def _evidence(**updates):
    compatibility, old, candidate = _rollout_values()
    values = {
        "compatibility_hash": compatibility,
        "target_collection": candidate,
        "observed_alias_target": old,
        "idf_snapshot_verified": True,
        "high_water_sha256": "d" * 64,
        "eligible_count": 100,
        "written_count": 100,
        "missing_count": 0,
        "mismatch_count": 0,
        "staged_count": 0,
        "in_flight_count": 0,
        "golden_passed": True,
        "shadow_passed": True,
    }
    values.update(updates)
    return VectorRolloutEvidence(**values)


class VectorRolloutTests(SimpleTestCase):
    def request(self, operation, *, apply=False, target=None, actor=None, reason=None):
        compatibility, old, candidate = _rollout_values()
        return VectorRolloutRequest(
            operation=operation,
            target_collection=candidate if target is None else target,
            expected_compatibility_hash=compatibility,
            expected_alias_target=old,
            apply=apply,
            actor=actor,
            reason=reason,
        )

    def test_dry_run_performs_zero_port_calls_and_commands_are_dry_by_default(self):
        port = DeterministicFakeVectorRolloutPort(_evidence())
        result = VectorRolloutController().execute(
            self.request(VectorRolloutOperation.BACKFILL),
            port=port,
        )
        self.assertFalse(result.applied)
        self.assertEqual(result.alias_mutations, 0)
        self.assertEqual(port.calls, [])

        compatibility, old, candidate = _rollout_values()
        output = StringIO()
        call_command(
            "backfill_knowledge_vectors",
            "--target-collection",
            candidate,
            "--expected-compatibility-hash",
            compatibility,
            "--expected-alias-target",
            old,
            stdout=output,
        )
        self.assertIn("result=dry_run", output.getvalue())
        self.assertIn("alias_mutations=0", output.getvalue())

        rollout_output = StringIO()
        call_command(
            "manage_knowledge_vector_rollout",
            "shadow",
            "--target-collection",
            candidate,
            "--expected-compatibility-hash",
            compatibility,
            "--expected-alias-target",
            old,
            stdout=rollout_output,
        )
        self.assertIn("operation=shadow", rollout_output.getvalue())
        self.assertIn("alias_mutations=0", rollout_output.getvalue())

    def test_apply_requires_safe_audit_values_and_an_explicit_runtime(self):
        with self.assertRaisesRegex(
            VectorRolloutError,
            "apply_requires_safe_actor_and_reason",
        ):
            self.request(VectorRolloutOperation.BACKFILL, apply=True)

        request = self.request(
            VectorRolloutOperation.BACKFILL,
            apply=True,
            actor="operator",
            reason="approved_backfill",
        )
        with self.assertRaisesRegex(VectorRolloutError, "rollout_runtime_unavailable"):
            VectorRolloutController().execute(request)

        compatibility, old, candidate = _rollout_values()
        with self.assertRaisesRegex(CommandError, "rollout_runtime_unavailable"):
            call_command(
                "backfill_knowledge_vectors",
                "--target-collection",
                candidate,
                "--expected-compatibility-hash",
                compatibility,
                "--expected-alias-target",
                old,
                "--apply",
                "--actor",
                "operator",
                "--reason",
                "approved_backfill",
            )

    def test_cutover_and_rollback_require_closed_latches_drain_and_zero_drift(self):
        request = self.request(
            VectorRolloutOperation.CUTOVER,
            apply=True,
            actor="operator",
            reason="approved_cutover",
        )
        cases = (
            (
                VectorRolloutController(latch_reader=lambda: (True, False)),
                _evidence(),
                "projection_latches_must_be_disabled",
            ),
            (
                VectorRolloutController(latch_reader=lambda: (False, False)),
                _evidence(in_flight_count=1),
                "projection_handlers_in_flight",
            ),
            (
                VectorRolloutController(latch_reader=lambda: (False, False)),
                _evidence(missing_count=1),
                "projection_drift_present",
            ),
            (
                VectorRolloutController(latch_reader=lambda: (False, False)),
                _evidence(golden_passed=False),
                "golden_or_shadow_gate_failed",
            ),
        )
        for controller, evidence, code in cases:
            with self.subTest(code=code):
                port = DeterministicFakeVectorRolloutPort(evidence)
                with self.assertRaisesRegex(VectorRolloutError, code):
                    controller.execute(request, port=port)
                self.assertFalse(any(call[0] == "switch_alias" for call in port.calls))

    def test_alias_compare_and_swap_is_invoked_exactly_once(self):
        request = self.request(
            VectorRolloutOperation.ROLLBACK,
            apply=True,
            actor="operator",
            reason="approved_rollback",
        )
        port = DeterministicFakeVectorRolloutPort(_evidence())
        result = VectorRolloutController(
            latch_reader=lambda: (False, False)
        ).execute(request, port=port)
        switches = [call for call in port.calls if call[0] == "switch_alias"]
        self.assertTrue(result.applied)
        self.assertEqual(result.alias_mutations, 1)
        self.assertEqual(len(switches), 1)

        changed = DeterministicFakeVectorRolloutPort(
            _evidence(observed_alias_target=request.target_collection)
        )
        with self.assertRaisesRegex(VectorRolloutError, "alias_target_changed"):
            VectorRolloutController(latch_reader=lambda: (False, False)).execute(
                request,
                port=changed,
            )

    def test_retire_requires_seven_days_rehearsal_and_non_alias_target(self):
        compatibility, old, candidate = _rollout_values()
        request = VectorRolloutRequest(
            operation=VectorRolloutOperation.RETIRE,
            target_collection=candidate,
            expected_compatibility_hash=compatibility,
            expected_alias_target=old,
            apply=True,
            actor="operator",
            reason="approved_retire",
        )
        for evidence, code in (
            (_evidence(retained_days=6, rehearsal_count=1), "retention_window_not_elapsed"),
            (_evidence(retained_days=7, rehearsal_count=0), "rollback_rehearsal_required"),
            (
                _evidence(
                    retained_days=7,
                    rehearsal_count=1,
                    alias_targets=(candidate,),
                ),
                "collection_is_alias_target",
            ),
        ):
            with self.subTest(code=code):
                with self.assertRaisesRegex(VectorRolloutError, code):
                    VectorRolloutController().execute(
                        request,
                        port=DeterministicFakeVectorRolloutPort(evidence),
                    )

        port = DeterministicFakeVectorRolloutPort(
            _evidence(retained_days=7, rehearsal_count=1)
        )
        result = VectorRolloutController().execute(request, port=port)
        self.assertTrue(result.applied)
        self.assertEqual([call[0] for call in port.calls], ["inspect", "retire"])
