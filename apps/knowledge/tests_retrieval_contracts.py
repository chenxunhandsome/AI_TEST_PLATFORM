"""Pure unit and exact golden tests for WP-202 action 3."""

from __future__ import annotations

import ast
import hashlib
import json
import math
import struct
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from apps.knowledge.retrieval import contracts as contracts_module
from apps.knowledge.retrieval import lexical as lexical_module
from apps.knowledge.retrieval import rrf as rrf_module
from apps.knowledge.retrieval.contracts import (
    ACTIVE_COLLECTION_ALIAS,
    ArtifactProjectionReason,
    CollectionBuildState,
    DenseInputKind,
    DenseVectorCompatibility,
    KnowledgeRetrievalContractError,
    MandatoryACLFilter,
    PointIdentityCollisionError,
    ProjectionErrorCode,
    ProjectionState,
    QdrantCollectionCompatibility,
    QdrantPointIdentity,
    QdrantPointPayload,
    QdrantPointPayloadBody,
    RetrievalDegradedCode,
    RetrievalStatus,
    SparseVectorCompatibility,
    VectorModality,
    VectorStorageCompatibility,
    build_physical_collection_name,
    build_qdrant_point_identity,
    canonical_acl_identifier,
    compute_acl_principal_sha256,
    derive_qdrant_point_id,
    ensure_point_identity_match,
    parse_physical_collection_name,
)
from apps.knowledge.retrieval.lexical import (
    LEXICAL_HASH_DOMAIN,
    LexicalContractError,
    LexicalIDFSnapshot,
    LexicalTokenWeight,
    SparseVectorPrimitive,
    binary32_little_endian_bytes,
    bm25_document_term_weight,
    bm25_query_term_weight,
    lexical_token_index,
    merge_lexical_token_weights,
    round_binary32,
)
from apps.knowledge.retrieval.rrf import (
    AuthorizedModalityCandidate,
    RRFContractError,
    reciprocal_rank_fusion,
)


FIXTURE_PATH = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "wp202_retrieval_contracts_v1.json"
)
PROJECT_UID = "01890f9e-4c7b-7cc2-98c4-dc0c0c07398f"
OTHER_PROJECT_UID = "01890f9e-4c7c-7cc2-98c4-dc0c0c07398f"


def _fixture() -> dict[str, object]:
    value = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    if type(value) is not dict:
        raise AssertionError("Golden fixture root must be an object.")
    return value


def _snapshot() -> LexicalIDFSnapshot:
    exact = _fixture()["lexical_exact"]
    assert type(exact) is dict
    indices = exact["indices"]
    assert type(indices) is list
    return LexicalIDFSnapshot(
        document_count=1,
        document_length_sum=6,
        index_document_frequency=tuple((index, 1) for index in indices),
    )


def _compatibility() -> QdrantCollectionCompatibility:
    golden = _fixture()["compatibility"]
    lexical = _fixture()["lexical_exact"]
    assert type(golden) is dict and type(lexical) is dict
    return QdrantCollectionCompatibility(
        dense=DenseVectorCompatibility(
            model_fingerprint=golden["model_fingerprint"],
        ),
        sparse=SparseVectorCompatibility(
            idf_snapshot_sha256=lexical["snapshot_sha256"],
        ),
        storage=VectorStorageCompatibility(),
    )


def _point_payload_body() -> QdrantPointPayloadBody:
    point_payload = _fixture()["point_payload"]
    assert type(point_payload) is dict
    raw = point_payload["body"]
    assert type(raw) is dict
    values = dict(raw)
    values["acl_allow_hashes"] = tuple(values["acl_allow_hashes"])
    values["acl_deny_hashes"] = tuple(values["acl_deny_hashes"])
    return QdrantPointPayloadBody(**values)


def _candidate_rows(rows: object) -> tuple[AuthorizedModalityCandidate, ...]:
    assert type(rows) is list
    return tuple(
        AuthorizedModalityCandidate(chunk_uid=row[0], score=row[1])
        for row in rows
    )


class ClosedSetContractTests(TestCase):
    def test_required_closed_sets_are_exact(self):
        expected = {
            DenseInputKind: ("document", "query"),
            ProjectionState: ("staged", "ready"),
            VectorModality: ("dense", "lexical"),
            RetrievalStatus: ("succeeded", "degraded", "failed"),
            ArtifactProjectionReason: (
                "acl_changed",
                "current_changed",
                "tombstoned",
                "restored",
                "retention_delete",
                "reconcile",
            ),
            CollectionBuildState: (
                "candidate",
                "active",
                "rollback_retained",
                "retired",
            ),
        }
        for enum_type, values in expected.items():
            with self.subTest(enum_type=enum_type.__name__):
                self.assertEqual(tuple(item.value for item in enum_type), values)

    def test_projection_error_codes_are_exact(self):
        self.assertEqual(
            tuple(item.value for item in ProjectionErrorCode),
            (
                "embedding_unavailable",
                "embedding_timeout",
                "qdrant_unavailable",
                "qdrant_timeout",
                "source_changed",
                "configuration_invalid",
                "source_state_invalid",
                "input_invalid",
                "input_too_large",
                "model_mismatch",
                "lexical_snapshot_invalid",
                "point_id_collision",
                "response_invalid",
                "verification_failed",
            ),
        )

    def test_retrieval_degraded_codes_are_exact(self):
        self.assertEqual(
            tuple(item.value for item in RetrievalDegradedCode),
            (
                "dense_unavailable",
                "dense_timeout",
                "dense_rate_limited",
                "dense_response_invalid",
                "dense_dimension_mismatch",
                "dense_model_mismatch",
                "dense_internal_error",
                "lexical_no_terms",
                "lexical_snapshot_invalid",
                "lexical_internal_error",
                "qdrant_dense_unavailable",
                "qdrant_dense_timeout",
                "qdrant_dense_response_invalid",
                "qdrant_lexical_unavailable",
                "qdrant_lexical_timeout",
                "qdrant_lexical_response_invalid",
                "reranker_unavailable",
                "reranker_timeout",
                "reranker_rate_limited",
                "reranker_input_too_large",
                "reranker_model_mismatch",
                "reranker_response_invalid",
                "reranker_policy_rejected",
                "reranker_internal_error",
            ),
        )

    def test_unknown_and_string_subclass_fail_closed(self):
        class StringSubclass(str):
            pass

        for enum_type in (
            DenseInputKind,
            ProjectionState,
            VectorModality,
            RetrievalStatus,
            ProjectionErrorCode,
            RetrievalDegradedCode,
        ):
            with self.subTest(enum_type=enum_type.__name__):
                with self.assertRaises(ValueError):
                    enum_type.parse("future")
                with self.assertRaises(ValueError):
                    enum_type.parse(StringSubclass(next(iter(enum_type)).value))


class PointIdentityContractTests(TestCase):
    def test_uuid8_derivation_matches_exact_golden(self):
        golden = _fixture()["point_identity"]
        assert type(golden) is dict
        self.assertEqual(
            derive_qdrant_point_id(golden["chunk_uid"]),
            golden["point_id"],
        )
        point_bytes = bytes.fromhex(str(golden["point_id"]).replace("-", ""))
        self.assertEqual(point_bytes[6] >> 4, 8)
        self.assertEqual(point_bytes[8] >> 6, 2)

    def test_point_mapper_accepts_only_lowercase_sha256_and_canonical_uuid8(self):
        golden = _fixture()["point_identity"]
        assert type(golden) is dict
        for invalid in (
            str(golden["chunk_uid"]).upper(),
            str(golden["chunk_uid"])[:-1],
            True,
            1,
        ):
            with self.subTest(invalid_type=type(invalid).__name__):
                with self.assertRaises(KnowledgeRetrievalContractError):
                    derive_qdrant_point_id(invalid)

        with self.assertRaises((ValidationError, KnowledgeRetrievalContractError)):
            build_qdrant_point_identity(
                chunk_uid=golden["chunk_uid"],
                project_uid=PROJECT_UID,
                point_id_mapper=lambda _: "00000000-0000-4000-8000-000000000000",
            )

    def test_identity_guard_distinguishes_missing_exact_and_collision(self):
        golden = _fixture()["point_identity"]
        assert type(golden) is dict
        identity = build_qdrant_point_identity(
            chunk_uid=golden["chunk_uid"],
            project_uid=PROJECT_UID,
        )
        self.assertFalse(
            ensure_point_identity_match(expected=identity, observed=None)
        )
        self.assertTrue(
            ensure_point_identity_match(expected=identity, observed=identity)
        )
        mismatch = QdrantPointIdentity(
            point_id=identity.point_id,
            chunk_uid=identity.chunk_uid,
            project_uid=OTHER_PROJECT_UID,
        )
        with self.assertRaises(PointIdentityCollisionError) as raised:
            ensure_point_identity_match(expected=identity, observed=mismatch)
        self.assertEqual(str(raised.exception), "point_id_collision")

    def test_injected_mapper_makes_synthetic_collision_fail_closed(self):
        golden = _fixture()["point_identity"]
        assert type(golden) is dict

        def colliding_mapper(_: str) -> str:
            return str(golden["point_id"])

        existing = build_qdrant_point_identity(
            chunk_uid=golden["chunk_uid"],
            project_uid=PROJECT_UID,
            point_id_mapper=colliding_mapper,
        )
        incoming = build_qdrant_point_identity(
            chunk_uid="f" * 64,
            project_uid=PROJECT_UID,
            point_id_mapper=colliding_mapper,
        )
        self.assertEqual(existing.point_id, incoming.point_id)
        with self.assertRaises(PointIdentityCollisionError):
            ensure_point_identity_match(expected=incoming, observed=existing)


class CollectionCompatibilityContractTests(TestCase):
    def test_compatibility_canonical_hash_and_physical_name_match_golden(self):
        golden = _fixture()["compatibility"]
        assert type(golden) is dict
        compatibility = _compatibility()
        self.assertEqual(
            compatibility.compatibility_hash,
            golden["compatibility_hash"],
        )
        self.assertEqual(
            compatibility.physical_name(build_number=golden["build_number"]),
            golden["physical_name"],
        )
        self.assertEqual(
            parse_physical_collection_name(golden["physical_name"]),
            (golden["compatibility_hash"], golden["build_number"]),
        )
        self.assertEqual(ACTIVE_COLLECTION_ALIAS, "testhub_knowledge_active")

    def test_compatibility_canonical_shape_contains_only_identity_fields(self):
        payload = json.loads(_compatibility().canonical_bytes())
        self.assertEqual(
            tuple(sorted(payload)),
            (
                "dense",
                "payload_schema_version",
                "point_id_version",
                "schema_version",
                "sparse",
                "storage",
            ),
        )
        serialized = json.dumps(payload, sort_keys=True)
        for prohibited in (
            "endpoint",
            "credential",
            "timeout",
            "retry",
            "batch",
            "cache_ttl",
        ):
            self.assertNotIn(prohibited, serialized)

    def test_compatibility_is_strict_frozen_and_extra_forbid(self):
        with self.assertRaises(ValidationError):
            DenseVectorCompatibility(
                model_fingerprint="1" * 64,
                dimensions=True,
            )
        with self.assertRaises(ValidationError):
            VectorStorageCompatibility(on_disk=0)
        with self.assertRaises(ValidationError):
            QdrantCollectionCompatibility(
                dense={"model_fingerprint": "1" * 64},
                sparse=SparseVectorCompatibility(idf_snapshot_sha256="2" * 64),
                storage=VectorStorageCompatibility(),
            )
        compatibility = _compatibility()
        with self.assertRaises(ValidationError):
            QdrantCollectionCompatibility(
                dense=compatibility.dense,
                sparse=compatibility.sparse,
                storage=compatibility.storage,
                endpoint="unused",
            )
        with self.assertRaises(ValidationError):
            compatibility.schema_version = "changed"  # type: ignore[misc]

    def test_physical_name_rejects_noncanonical_hash_and_builds(self):
        digest = "a" * 64
        self.assertEqual(
            build_physical_collection_name(
                compatibility_hash=digest,
                build_number=1,
            ),
            f"testhub_knowledge_{digest}_b000001",
        )
        for build in (0, 1_000_000, True, "1"):
            with self.subTest(build=build):
                with self.assertRaises(KnowledgeRetrievalContractError):
                    build_physical_collection_name(
                        compatibility_hash=digest,
                        build_number=build,
                    )
        for invalid in (
            f"testhub_knowledge_{digest}_b000000",
            f"TESTHUB_KNOWLEDGE_{digest}_b000001",
            f"testhub_knowledge_{digest}/b000001",
        ):
            with self.subTest(invalid=invalid[:18]):
                with self.assertRaises(KnowledgeRetrievalContractError):
                    parse_physical_collection_name(invalid)


class ACLContractTests(TestCase):
    def test_principal_hash_formula_matches_exact_golden(self):
        golden = _fixture()["acl"]
        assert type(golden) is dict
        self.assertEqual(
            compute_acl_principal_sha256(
                project_uid=golden["project_uid"],
                principal_type="user",
                canonical_identifier=golden["user_identifier"],
            ),
            golden["user_principal_sha256"],
        )
        self.assertEqual(
            compute_acl_principal_sha256(
                project_uid=golden["project_uid"],
                principal_type="everyone",
                canonical_identifier="*",
            ),
            golden["everyone_principal_sha256"],
        )
        self.assertEqual(
            compute_acl_principal_sha256(
                project_uid=golden["project_uid"],
                principal_type="project",
                canonical_identifier=golden["project_uid"],
            ),
            golden["project_principal_sha256"],
        )

    def test_principal_identifier_normalizes_nfc_and_outer_whitespace_only(self):
        decomposed = compute_acl_principal_sha256(
            project_uid=PROJECT_UID,
            principal_type="user",
            canonical_identifier="  corp:Cafe\u0301  ",
        )
        canonical = compute_acl_principal_sha256(
            project_uid=PROJECT_UID,
            principal_type="user",
            canonical_identifier="corp:Café",
        )
        self.assertEqual(decomposed, canonical)
        project, principal_type, identifier = canonical_acl_identifier(
            project_uid=PROJECT_UID,
            principal_type="project",
            canonical_identifier=PROJECT_UID,
        )
        self.assertEqual(
            (project, principal_type.value, identifier),
            (PROJECT_UID, "project", PROJECT_UID),
        )

    def test_principal_identifier_rejects_wrong_fixed_values_controls_and_limits(self):
        invalid = (
            ("project", OTHER_PROJECT_UID),
            ("everyone", "all"),
            ("user", "bad\nprincipal"),
            ("group", "x" * 513),
            ("role", "   "),
            ("future", "x"),
        )
        for principal_type, identifier in invalid:
            with self.subTest(principal_type=principal_type):
                with self.assertRaises(ValueError):
                    compute_acl_principal_sha256(
                        project_uid=PROJECT_UID,
                        principal_type=principal_type,
                        canonical_identifier=identifier,
                    )

    def test_mandatory_acl_filter_matches_exact_provider_neutral_shape(self):
        golden = _fixture()["acl"]
        compatibility = _fixture()["compatibility"]
        assert type(golden) is dict and type(compatibility) is dict
        hashes = tuple(
            sorted(
                (
                    golden["user_principal_sha256"],
                    golden["project_principal_sha256"],
                    golden["everyone_principal_sha256"],
                )
            )
        )
        mandatory = MandatoryACLFilter(
            collection_compatibility_hash=compatibility["compatibility_hash"],
            project_uid=golden["project_uid"],
            request_principal_hashes=hashes,
        )
        payload = mandatory.as_filter_payload()
        self.assertEqual(mandatory.filter_hash, golden["mandatory_filter_sha256"])
        self.assertEqual(len(payload["must"]), 8)
        min_should = payload["must"][-1]["min_should"]
        self.assertEqual(min_should["min_count"], 1)
        restricted = min_should["conditions"][1]
        self.assertEqual(restricted["must"][1]["match"]["any"], list(hashes))
        self.assertEqual(restricted["must_not"][0]["match"]["any"], list(hashes))

    def test_request_principals_are_nonempty_bounded_sorted_and_unique(self):
        compatibility_hash = _compatibility().compatibility_hash
        required = (
            compute_acl_principal_sha256(
                project_uid=PROJECT_UID,
                principal_type="project",
                canonical_identifier=PROJECT_UID,
            ),
            compute_acl_principal_sha256(
                project_uid=PROJECT_UID,
                principal_type="everyone",
                canonical_identifier="*",
            ),
        )
        valid = tuple(sorted((*required, "1" * 64)))
        MandatoryACLFilter(
            collection_compatibility_hash=compatibility_hash,
            project_uid=PROJECT_UID,
            request_principal_hashes=valid,
        )
        invalid_values = (
            (),
            tuple(reversed(valid)),
            tuple(sorted((*required, required[0]))),
            tuple(
                sorted(
                    hashlib.sha256(str(index).encode()).hexdigest()
                    for index in range(257)
                )
            ),
            list(valid),
            ("1" * 64,),
        )
        for value in invalid_values:
            with self.subTest(length=len(value)):
                with self.assertRaises(ValidationError):
                    MandatoryACLFilter(
                        collection_compatibility_hash=compatibility_hash,
                        project_uid=PROJECT_UID,
                        request_principal_hashes=value,
                    )


class PointPayloadContractTests(TestCase):
    def test_closed_payload_and_projection_digest_match_golden(self):
        golden = _fixture()["point_payload"]
        assert type(golden) is dict
        body = _point_payload_body()
        self.assertEqual(
            body.computed_point_projection_sha256,
            golden["point_projection_sha256"],
        )
        payload = QdrantPointPayload.from_body(body)
        self.assertEqual(
            payload.point_projection_sha256,
            golden["point_projection_sha256"],
        )
        self.assertEqual(payload.computed_point_projection_sha256, payload.point_projection_sha256)
        self.assertEqual(
            set(payload.projection_descriptor()),
            set(QdrantPointPayloadBody.model_fields),
        )
        self.assertEqual(
            json.loads(payload.canonical_bytes()),
            payload.model_dump(mode="json"),
        )

    def test_payload_has_exact_allowlist_and_no_prohibited_field(self):
        payload = QdrantPointPayload.from_body(_point_payload_body())
        keys = set(payload.model_dump(mode="json"))
        self.assertEqual(len(keys), 37)
        prohibited = {
            "id",
            "project_id",
            "filename",
            "canonical_url",
            "external_id",
            "locator",
            "attributes",
            "manifest",
            "storage_key",
            "checkpoint",
            "credential",
            "secret_ref",
            "provider_output",
            "scanner_output",
            "parser_output",
            "path",
        }
        self.assertTrue(keys.isdisjoint(prohibited))
        values = _point_payload_body().model_dump(mode="python")
        values["filename"] = "not-allowed"
        with self.assertRaises(ValidationError):
            QdrantPointPayloadBody(**values)

    def test_projection_digest_mismatch_and_mutation_fail(self):
        payload = QdrantPointPayload.from_body(_point_payload_body())
        values = payload.model_dump(mode="python")
        values["point_projection_sha256"] = "0" * 64
        with self.assertRaises(ValidationError):
            QdrantPointPayload(**values)
        with self.assertRaises(ValidationError):
            payload.text = "changed"  # type: ignore[misc]

    def test_payload_rejects_noncanonical_types_text_path_time_and_hashes(self):
        base = _point_payload_body().model_dump(mode="python")
        mutations = (
            ("ordinal", True),
            ("chunk_uid", str(base["chunk_uid"]).upper()),
            ("title", " Synthetic refund rule "),
            ("structural_path", "/document:00:root"),
            ("text", "bad\x00text"),
            ("remote_updated_at", "2026-08-03T14:00:00+08:00"),
            ("language", "not_a_language"),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                values = dict(base)
                values[field] = value
                with self.assertRaises(ValidationError):
                    QdrantPointPayloadBody(**values)

    def test_payload_canonical_boundary_allows_valid_text_above_default_json_limit(self):
        values = _point_payload_body().model_dump(mode="python")
        values["text"] = "x" * 70_000
        body = QdrantPointPayloadBody(**values)
        payload = QdrantPointPayload.from_body(body)
        self.assertEqual(
            payload.point_projection_sha256,
            body.computed_point_projection_sha256,
        )

    def test_acl_modes_require_exact_sorted_disjoint_hashes(self):
        base = _point_payload_body().model_dump(mode="python")
        allow = "7" * 64
        deny = "8" * 64

        values = dict(base)
        values.update(acl_mode="restricted", acl_allow_hashes=(allow,), acl_deny_hashes=(deny,))
        QdrantPointPayloadBody(**values)

        invalid = (
            {"acl_mode": "project", "acl_allow_hashes": (allow,)},
            {"acl_mode": "restricted", "acl_allow_hashes": ()},
            {
                "acl_mode": "source_acl",
                "acl_allow_hashes": (allow,),
                "acl_deny_hashes": (allow,),
            },
            {
                "acl_mode": "restricted",
                "acl_allow_hashes": ("8" * 64, "7" * 64),
            },
        )
        for update in invalid:
            with self.subTest(fields=tuple(sorted(update))):
                values = dict(base)
                values.update(update)
                with self.assertRaises(ValidationError):
                    QdrantPointPayloadBody(**values)


class LexicalPrimitiveTests(TestCase):
    def test_exact_hash_snapshot_and_bm25_golden(self):
        golden = _fixture()["lexical_exact"]
        assert type(golden) is dict
        indices = tuple(sorted(lexical_token_index(token) for token in golden["tokens"]))
        self.assertEqual(indices, tuple(golden["indices"]))

        snapshot = _snapshot()
        self.assertEqual(
            snapshot.canonical_bytes(),
            golden["snapshot_canonical_utf8"].encode("utf-8"),
        )
        self.assertEqual(snapshot.snapshot_sha256, golden["snapshot_sha256"])
        for index in indices:
            document_weight = bm25_document_term_weight(
                term_frequency=1,
                document_length=6,
                snapshot=snapshot,
            )
            query_weight = bm25_query_term_weight(
                index=index,
                query_term_frequency=1,
                snapshot=snapshot,
            )
            self.assertEqual(round_binary32(document_weight), golden["document_weight"])
            self.assertEqual(round_binary32(query_weight), golden["query_weight"])
            self.assertEqual(
                binary32_little_endian_bytes(query_weight).hex(),
                golden["query_weight_binary32_le"],
            )

    def test_snapshot_missing_index_uses_zero_document_frequency(self):
        snapshot = _snapshot()
        missing = 1
        self.assertEqual(snapshot.document_frequency(missing), 0)
        expected = math.log(1.0 + (snapshot.document_count + 0.5) / 0.5)
        self.assertEqual(
            bm25_query_term_weight(
                index=missing,
                query_term_frequency=1,
                snapshot=snapshot,
            ),
            expected,
        )

    def test_injected_collision_uses_token_order_fsum_and_one_binary32_round(self):
        golden = _fixture()["lexical_collision"]
        assert type(golden) is dict
        injected_index = golden["injected_index"]

        def colliding_digest(material: bytes) -> bytes:
            self.assertTrue(material.startswith(LEXICAL_HASH_DOMAIN))
            return int(injected_index).to_bytes(4, "big") + bytes(28)

        contributions = tuple(
            LexicalTokenWeight(
                token=token,
                index=lexical_token_index(
                    token,
                    digest_function=colliding_digest,
                ),
                weight=weight,
            )
            for token, weight in reversed(
                tuple(zip(golden["tokens"], golden["weights"]))
            )
        )
        original_fsum = math.fsum
        with patch.object(lexical_module.math, "fsum", wraps=original_fsum) as fsum:
            vector = merge_lexical_token_weights(contributions)
        self.assertEqual(fsum.call_count, 1)
        self.assertEqual(vector.indices, (injected_index,))
        self.assertEqual(vector.values, (golden["merged_binary32"],))
        self.assertEqual(vector.collision_count, golden["collision_count"])
        self.assertEqual(
            vector.value_bytes_le[0].hex(),
            golden["merged_binary32_le"],
        )
        per_token_rounding = round_binary32(
            math.fsum(round_binary32(value) for value in golden["weights"])
        )
        self.assertNotEqual(vector.values[0], per_token_rounding)
        self.assertEqual(math.fsum(golden["weights"]), golden["binary64_fsum"])

    def test_empty_stream_is_an_exact_empty_sparse_vector(self):
        self.assertEqual(
            merge_lexical_token_weights(()),
            SparseVectorPrimitive(indices=(), values=(), collision_count=0),
        )

    def test_snapshot_rejects_empty_unsorted_duplicate_out_of_range_and_bool(self):
        invalid = (
            (),
            ((2, 1), (1, 1)),
            ((1, 1), (1, 1)),
            ((1, 2),),
            ((1 << 32, 1),),
            ((1, True),),
            ((1, 1), (2, 1)),
        )
        for frequencies in invalid:
            with self.subTest(frequencies=frequencies[:2]):
                with self.assertRaises(ValidationError):
                    LexicalIDFSnapshot(
                        document_count=1,
                        document_length_sum=1,
                        index_document_frequency=frequencies,
                    )
        with self.assertRaises(ValidationError):
            LexicalIDFSnapshot(
                document_count=True,
                document_length_sum=1,
                index_document_frequency=((1, 1),),
            )

    def test_snapshot_canonical_boundary_allows_valid_report_above_default_limit(self):
        entry_count = 10_000
        snapshot = LexicalIDFSnapshot(
            document_count=1,
            document_length_sum=entry_count,
            index_document_frequency=tuple(
                (index, 1) for index in range(entry_count)
            ),
        )
        self.assertGreater(len(snapshot.canonical_bytes()), 65_536)

    def test_hash_weight_and_merge_primitives_reject_invalid_inputs(self):
        with self.assertRaises(LexicalContractError):
            lexical_token_index("x", digest_function=lambda _: b"short")
        with self.assertRaises(LexicalContractError):
            lexical_token_index("x" * 1_025)
        with self.assertRaises(LexicalContractError):
            bm25_document_term_weight(
                term_frequency=2,
                document_length=1,
                snapshot=_snapshot(),
            )
        for weight in (float("nan"), float("inf"), -1.0, True):
            with self.subTest(weight=weight):
                with self.assertRaises((ValidationError, LexicalContractError)):
                    LexicalTokenWeight(token="w:x", index=1, weight=weight)
        duplicate = LexicalTokenWeight(token="w:x", index=1, weight=1.0)
        with self.assertRaises(LexicalContractError):
            merge_lexical_token_weights((duplicate, duplicate))


class RRFPrimitiveTests(TestCase):
    def test_rrf_exact_golden_and_tie_break(self):
        golden = _fixture()["rrf"]
        assert type(golden) is dict
        result = reciprocal_rank_fusion(
            dense_candidates=_candidate_rows(golden["dense"]),
            lexical_candidates=_candidate_rows(golden["lexical"]),
        )
        actual = tuple(
            (
                item.chunk_uid,
                item.dense_rank,
                item.lexical_rank,
                item.rrf_score,
                item.best_modality_rank,
            )
            for item in result
        )
        self.assertEqual(actual, tuple(tuple(item) for item in golden["expected"]))

    def test_only_authorized_candidates_form_new_modality_ranks(self):
        authorized = (
            AuthorizedModalityCandidate(chunk_uid="a" * 64, score=0.9),
            AuthorizedModalityCandidate(chunk_uid="b" * 64, score=0.8),
        )
        result = reciprocal_rank_fusion(
            dense_candidates=authorized,
            lexical_candidates=(),
        )
        self.assertEqual(
            tuple((item.chunk_uid, item.dense_rank) for item in result),
            (("a" * 64, 1), ("b" * 64, 2)),
        )

    def test_single_modality_and_empty_inputs_are_deterministic(self):
        candidate = AuthorizedModalityCandidate(chunk_uid="a" * 64, score=0.5)
        single = reciprocal_rank_fusion(
            dense_candidates=(),
            lexical_candidates=(candidate,),
        )
        self.assertEqual(single[0].rrf_score, 1.0 / 61.0)
        self.assertEqual(single[0].best_modality_rank, 1)
        self.assertEqual(
            reciprocal_rank_fusion(dense_candidates=(), lexical_candidates=()),
            (),
        )

    def test_rrf_rejects_noncanonical_scores_duplicates_limits_and_containers(self):
        high = AuthorizedModalityCandidate(chunk_uid="a" * 64, score=0.9)
        low = AuthorizedModalityCandidate(chunk_uid="b" * 64, score=0.8)
        invalid = (
            (low, high),
            (high, high),
            tuple(
                AuthorizedModalityCandidate(
                    chunk_uid=f"{index:064x}",
                    score=float(100 - index),
                )
                for index in range(61)
            ),
            [high],
        )
        for candidates in invalid:
            with self.subTest(length=len(candidates)):
                with self.assertRaises(RRFContractError):
                    reciprocal_rank_fusion(
                        dense_candidates=candidates,
                        lexical_candidates=(),
                    )
        for score in (True, float("nan"), float("inf")):
            with self.subTest(score=score):
                with self.assertRaises((ValidationError, RRFContractError)):
                    AuthorizedModalityCandidate(chunk_uid="a" * 64, score=score)


class PureRetrievalModuleBoundaryTests(TestCase):
    def test_modules_import_no_framework_sdk_network_settings_or_logging_code(self):
        prohibited = {
            "anthropic",
            "django",
            "httpx",
            "logging",
            "openai",
            "qdrant_client",
            "requests",
            "socket",
            "urllib",
        }
        for module in (contracts_module, lexical_module, rrf_module):
            source_path = Path(module.__file__).resolve()
            tree = ast.parse(source_path.read_text(encoding="utf-8"))
            imported_roots: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported_roots.update(
                        alias.name.split(".", 1)[0] for alias in node.names
                    )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported_roots.add(node.module.split(".", 1)[0])
            with self.subTest(module=module.__name__):
                self.assertTrue(imported_roots.isdisjoint(prohibited), imported_roots)

    def test_contract_values_are_not_django_models(self):
        for contract in (
            QdrantCollectionCompatibility,
            QdrantPointIdentity,
            QdrantPointPayload,
            MandatoryACLFilter,
            LexicalIDFSnapshot,
            LexicalTokenWeight,
            SparseVectorPrimitive,
            AuthorizedModalityCandidate,
        ):
            with self.subTest(contract=contract.__name__):
                self.assertFalse(
                    any(base.__module__.startswith("django.db") for base in contract.__mro__)
                )


if __name__ == "__main__":
    import unittest

    unittest.main()
