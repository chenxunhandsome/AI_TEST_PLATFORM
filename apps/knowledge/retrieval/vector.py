"""WP-202 single-query vector retrieval and authoritative reauthorization.

This module is intentionally not an API.  It composes explicitly injected
dense, lexical, filtered-Qdrant and optional reranker ports; all provider calls
complete outside MySQL transactions.  Qdrant supplies candidates only.  The
returned batch contains no query, document text, ACL principal hashes, raw
payload, provider response, endpoint, header or exception text.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import math
import re
import time
from dataclasses import dataclass
from datetime import timezone as datetime_timezone
from typing import Annotated, Callable, ClassVar, Final, Literal, Self

from asgiref.sync import async_to_sync
from django.db import transaction
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.contracts import (
    ACLEffect,
    ACLMode,
    ArtifactStatus,
    ClosedCode,
    RevisionStatus,
    canonical_json_bytes,
)
from apps.knowledge.embeddings.contracts import (
    DenseEmbeddingError,
    DenseEmbeddingRequest,
    DenseErrorCode,
    build_dense_document_input,
    build_dense_query_input,
)
from apps.knowledge.embeddings.service import DenseEmbeddingService
from apps.knowledge.knowledge_models import KnowledgeChunk
from apps.knowledge.model_support import validate_acl_snapshot
from apps.knowledge.retrieval.contracts import (
    MandatoryACLFilter,
    QdrantCollectionCompatibility,
    QdrantPointPayloadBody,
    RetrievalDegradedCode,
    RetrievalStatus,
    derive_qdrant_point_id,
)
from apps.knowledge.retrieval.filtered import (
    MAX_QDRANT_PREFETCH,
    FilteredQdrantCandidate,
    QdrantFilteredReadPort,
    QdrantReadError,
    QdrantReadErrorCode,
    RetrievalScope,
)
from apps.knowledge.retrieval.lexical import (
    LexicalConfigurationError,
    LexicalContractError,
    LexicalIDFSnapshot,
    LexicalV1Encoder,
)
from apps.knowledge.retrieval.reranker import (
    MAX_RERANKER_DOCUMENTS,
    MAX_RERANKER_TOP_N,
    RerankerAdapter,
    RerankerDocument,
    RerankerError,
    RerankerErrorCode,
    RerankerRequest,
    RerankerResponse,
)
from apps.knowledge.retrieval.rrf import (
    MAX_AUTHORIZED_MODALITY_CANDIDATES,
    AuthorizedModalityCandidate,
    RRFCandidate,
    reciprocal_rank_fusion,
)


VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION: Final = "vector-candidate-batch/1.0"
WP303_VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION: Final = (
    "wp303-vector-candidate-batch/1.0"
)
RETRIEVAL_TRACE_SUMMARY_SCHEMA_VERSION: Final = "retrieval-trace-summary/1.0"
MAX_VECTOR_RESULTS: Final = 20
MAX_WP303_VECTOR_RESULTS: Final = MAX_RERANKER_DOCUMENTS
MAX_AUTHORIZATION_CANDIDATES: Final = MAX_QDRANT_PREFETCH * 2
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
_SHA256_RE: Final = re.compile(SHA256_PATTERN, re.ASCII)
_DEGRADED_ORDER: Final = {
    code: index for index, code in enumerate(RetrievalDegradedCode)
}


class RetrievalFailureCode(ClosedCode):
    RETRIEVAL_UNAVAILABLE = "retrieval_unavailable"


class AuthorizationDropReason(ClosedCode):
    CHUNK_MISSING = "chunk_missing"
    PROJECT_MISMATCH = "project_mismatch"
    OWNERSHIP_MISMATCH = "ownership_mismatch"
    SCOPE_MISMATCH = "scope_mismatch"
    ARTIFACT_INACTIVE = "artifact_inactive"
    CURRENT_REVISION_MISMATCH = "current_revision_mismatch"
    REVISION_NOT_READY = "revision_not_ready"
    POINT_IDENTITY_MISMATCH = "point_identity_mismatch"
    PAYLOAD_MISMATCH = "payload_mismatch"
    ACL_DENIED = "acl_denied"
    SEARCH_TEXT_MISMATCH = "search_text_mismatch"


class VectorRetrievalError(RuntimeError):
    """Safe pre-dispatch validation/configuration error."""

    __slots__ = ("code", "digest")

    def __init__(self, code: str) -> None:
        if type(code) is not str or code not in {
            "configuration_invalid",
            "input_invalid",
            "provider_call_inside_transaction",
        }:
            code = "configuration_invalid"
        self.code = code
        self.digest = _stage_digest("vector_retrieval", code)
        super().__init__(code)

    def __repr__(self) -> str:
        return f"VectorRetrievalError(code={self.code!r}, digest={self.digest!r})"


def _stage_digest(stage: str, code: str) -> str:
    return hashlib.sha256(
        canonical_json_bytes(
            {
                "schema_version": "vector-retrieval-safe-error/1.0",
                "stage": stage,
                "code": code,
            }
        )
    ).hexdigest()


def _plain_string(value: object) -> str:
    if type(value) is not str:
        raise ValueError("A plain string is required.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("String is not valid Unicode.") from None
    return value


def _sha256(value: object) -> str:
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    raise ValueError("SHA-256 digest is invalid.")


def _uuid7(value: object) -> str:
    if type(value) is not str:
        raise ValueError("Identifier is invalid.")
    try:
        parsed = str(parse_uuid7(value))
    except (TypeError, UUID7ValidationError, ValueError):
        raise ValueError("Identifier is invalid.") from None
    if parsed != value:
        raise ValueError("Identifier is invalid.")
    return parsed


def _plain_integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("A plain integer is required.")
    return value


def _finite_score(value: object) -> float:
    if type(value) not in {int, float}:
        raise ValueError("Score is invalid.")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("Score is invalid.")
    return converted


StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
    BeforeValidator(_sha256),
]
StrictCount = Annotated[
    int,
    Field(strict=True, ge=0, le=(1 << 63) - 1),
    BeforeValidator(_plain_integer),
]
StrictRank = Annotated[
    int,
    Field(strict=True, ge=1, le=MAX_RERANKER_DOCUMENTS),
    BeforeValidator(_plain_integer),
]
StrictFinalRank = Annotated[
    int,
    Field(strict=True, ge=1, le=MAX_WP303_VECTOR_RESULTS),
    BeforeValidator(_plain_integer),
]
StrictFiniteScore = Annotated[
    float,
    Field(strict=True, allow_inf_nan=False),
    BeforeValidator(_finite_score),
]


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class AuthorizationDropCounts(_FrozenStrictContract):
    chunk_missing: StrictCount = 0
    project_mismatch: StrictCount = 0
    ownership_mismatch: StrictCount = 0
    scope_mismatch: StrictCount = 0
    artifact_inactive: StrictCount = 0
    current_revision_mismatch: StrictCount = 0
    revision_not_ready: StrictCount = 0
    point_identity_mismatch: StrictCount = 0
    payload_mismatch: StrictCount = 0
    acl_denied: StrictCount = 0
    search_text_mismatch: StrictCount = 0

    @property
    def total(self) -> int:
        return sum(
            value
            for key, value in self.model_dump(mode="python").items()
            if key != "total"
        )


class RetrievalTraceSummary(_FrozenStrictContract):
    schema_version: Annotated[
        Literal[RETRIEVAL_TRACE_SUMMARY_SCHEMA_VERSION],
        BeforeValidator(_plain_string),
    ] = RETRIEVAL_TRACE_SUMMARY_SCHEMA_VERSION
    dense_candidate_count: StrictCount
    lexical_candidate_count: StrictCount
    dense_eligible_count: StrictCount
    lexical_eligible_count: StrictCount
    dense_authorized_count: StrictCount
    lexical_authorized_count: StrictCount
    dense_overflow_count: StrictCount
    lexical_overflow_count: StrictCount
    fused_count: StrictCount
    reranker_input_count: StrictCount
    selected_count: StrictCount
    dense_qdrant_called: bool = Field(strict=True)
    lexical_qdrant_called: bool = Field(strict=True)
    reranker_called: bool = Field(strict=True)
    authorization_completed: bool = Field(strict=True)
    dense_latency_ms: StrictCount
    lexical_latency_ms: StrictCount
    reranker_latency_ms: StrictCount
    authorization_drops: AuthorizationDropCounts
    safe_error_digests: tuple[StrictSha256, ...] = ()

    @field_validator("authorization_drops", mode="before")
    @classmethod
    def validate_drop_counts(cls, value: object) -> AuthorizationDropCounts:
        if type(value) is not AuthorizationDropCounts:
            raise ValueError("Authorization drop counts are invalid.")
        return value

    @field_validator("safe_error_digests", mode="before")
    @classmethod
    def validate_error_digests(cls, value: object) -> tuple[str, ...]:
        if type(value) is not tuple or len(value) > 8:
            raise ValueError("Safe error digests are invalid.")
        validated = tuple(_sha256(item) for item in value)
        if validated != tuple(sorted(set(validated))):
            raise ValueError("Safe error digests are invalid.")
        return validated

    @model_validator(mode="after")
    def validate_counts(self) -> Self:
        if (
            self.dense_candidate_count > MAX_QDRANT_PREFETCH
            or self.lexical_candidate_count > MAX_QDRANT_PREFETCH
            or self.dense_eligible_count > self.dense_candidate_count
            or self.lexical_eligible_count > self.lexical_candidate_count
            or self.dense_authorized_count > self.dense_eligible_count
            or self.lexical_authorized_count > self.lexical_eligible_count
            or self.dense_authorized_count > MAX_AUTHORIZED_MODALITY_CANDIDATES
            or self.lexical_authorized_count > MAX_AUTHORIZED_MODALITY_CANDIDATES
            or self.dense_overflow_count
            != self.dense_eligible_count - self.dense_authorized_count
            or self.lexical_overflow_count
            != self.lexical_eligible_count - self.lexical_authorized_count
            or (
                self.authorization_completed
                and self.authorization_drops.total
                != (
                    self.dense_candidate_count
                    + self.lexical_candidate_count
                    - self.dense_eligible_count
                    - self.lexical_eligible_count
                )
            )
            or (
                not self.authorization_completed
                and (
                    self.dense_eligible_count
                    or self.lexical_eligible_count
                    or self.dense_authorized_count
                    or self.lexical_authorized_count
                    or self.authorization_drops.total
                )
            )
            or self.fused_count
            > self.dense_authorized_count + self.lexical_authorized_count
            or self.reranker_input_count > min(self.fused_count, MAX_RERANKER_DOCUMENTS)
            or self.selected_count > min(self.fused_count, MAX_WP303_VECTOR_RESULTS)
            or (self.reranker_called and self.reranker_input_count < 1)
        ):
            raise ValueError("Retrieval trace counts are invalid.")
        return self


class VectorCandidate(_FrozenStrictContract):
    project_uid: str
    source_uid: str
    artifact_uid: str
    revision_uid: str
    chunk_uid: StrictSha256
    search_text_sha256: StrictSha256
    dense_rank: StrictRank | None
    dense_score: StrictFiniteScore | None
    lexical_rank: StrictRank | None
    lexical_score: StrictFiniteScore | None
    rrf_rank: StrictRank
    rrf_score: StrictFiniteScore
    reranker_score: StrictFiniteScore | None
    rank: StrictFinalRank

    @field_validator("project_uid", "source_uid", "artifact_uid", "revision_uid", mode="before")
    @classmethod
    def validate_uuid7_fields(cls, value: object) -> str:
        return _uuid7(value)

    @model_validator(mode="after")
    def validate_modality_pairs(self) -> Self:
        if (
            (self.dense_rank is None) != (self.dense_score is None)
            or (self.lexical_rank is None) != (self.lexical_score is None)
            or (self.dense_rank is None and self.lexical_rank is None)
        ):
            raise ValueError("Vector candidate modality evidence is invalid.")
        return self


class VectorCandidateBatch(_FrozenStrictContract):
    _MAX_CANDIDATES: ClassVar[int] = MAX_VECTOR_RESULTS

    schema_version: Annotated[
        Literal[VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION],
        BeforeValidator(_plain_string),
    ] = VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION
    project_uid: str
    status: RetrievalStatus
    degraded_codes: tuple[RetrievalDegradedCode, ...]
    failure_code: RetrievalFailureCode | None
    compatibility_hash: StrictSha256
    filter_hash: StrictSha256
    query_sha256: StrictSha256
    candidates: tuple[VectorCandidate, ...]
    trace: RetrievalTraceSummary

    @field_validator("project_uid", mode="before")
    @classmethod
    def validate_project_uid(cls, value: object) -> str:
        return _uuid7(value)

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, value: object) -> RetrievalStatus:
        return RetrievalStatus.parse(value)

    @field_validator("failure_code", mode="before")
    @classmethod
    def validate_failure_code(
        cls,
        value: object,
    ) -> RetrievalFailureCode | None:
        return None if value is None else RetrievalFailureCode.parse(value)

    @field_validator("degraded_codes", mode="before")
    @classmethod
    def validate_degraded_codes(
        cls,
        value: object,
    ) -> tuple[RetrievalDegradedCode, ...]:
        if type(value) is not tuple:
            raise ValueError("Retrieval degraded codes are invalid.")
        parsed = tuple(RetrievalDegradedCode.parse(item) for item in value)
        canonical = tuple(sorted(set(parsed), key=_DEGRADED_ORDER.__getitem__))
        if parsed != canonical:
            raise ValueError("Retrieval degraded codes are invalid.")
        return parsed

    @field_validator("candidates", mode="before")
    @classmethod
    def validate_candidates(cls, value: object) -> tuple[VectorCandidate, ...]:
        if (
            type(value) is not tuple
            or len(value) > cls._MAX_CANDIDATES
            or any(type(item) is not VectorCandidate for item in value)
        ):
            raise ValueError("Vector candidates are invalid.")
        return value

    @field_validator("trace", mode="before")
    @classmethod
    def validate_trace(cls, value: object) -> RetrievalTraceSummary:
        if type(value) is not RetrievalTraceSummary:
            raise ValueError("Retrieval trace summary is invalid.")
        return value

    @model_validator(mode="after")
    def validate_batch(self) -> Self:
        failed = self.status is RetrievalStatus.FAILED
        degraded = self.status is RetrievalStatus.DEGRADED
        if (
            (failed != (self.failure_code is not None))
            or (failed and self.candidates)
            or (degraded != bool(self.degraded_codes) and not failed)
            or (self.status is RetrievalStatus.SUCCEEDED and self.degraded_codes)
            or self.trace.selected_count != len(self.candidates)
            or tuple(item.rank for item in self.candidates)
            != tuple(range(1, len(self.candidates) + 1))
            or len({item.chunk_uid for item in self.candidates})
            != len(self.candidates)
            or any(item.project_uid != self.project_uid for item in self.candidates)
        ):
            raise ValueError("Vector candidate batch is invalid.")
        return self


class WP303VectorCandidateBatch(VectorCandidateBatch):
    """Authorized, text-free vector seam for the future WP-303 planner."""

    _MAX_CANDIDATES: ClassVar[int] = MAX_WP303_VECTOR_RESULTS
    schema_version: Annotated[
        Literal[WP303_VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION],
        BeforeValidator(_plain_string),
    ] = WP303_VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class _ModalityOutcome:
    available: bool
    candidates: tuple[FilteredQdrantCandidate, ...]
    degraded_code: RetrievalDegradedCode | None
    safe_error_digest: str | None
    qdrant_called: bool
    latency_ms: int


@dataclass(frozen=True, slots=True)
class _AuthorizedRecord:
    candidate: FilteredQdrantCandidate
    chunk: KnowledgeChunk


@dataclass(frozen=True, slots=True)
class _AuthorizationResult:
    dense: tuple[_AuthorizedRecord, ...]
    lexical: tuple[_AuthorizedRecord, ...]
    dense_eligible_count: int
    lexical_eligible_count: int
    drops: AuthorizationDropCounts


def _canonical_degraded_codes(
    values: tuple[RetrievalDegradedCode, ...],
) -> tuple[RetrievalDegradedCode, ...]:
    return tuple(sorted(set(values), key=_DEGRADED_ORDER.__getitem__))


def _elapsed_ms(clock_ns: Callable[[], int], start: int) -> int:
    try:
        end = clock_ns()
    except Exception:
        return 0
    if type(end) is not int or end < start:
        return 0
    return (end - start) // 1_000_000


def _start_ns(clock_ns: Callable[[], int]) -> int:
    try:
        value = clock_ns()
    except Exception:
        return 0
    return value if type(value) is int and value >= 0 else 0


def _dense_degraded_code(error: DenseEmbeddingError) -> RetrievalDegradedCode:
    mapping = {
        DenseErrorCode.UNAVAILABLE: RetrievalDegradedCode.DENSE_UNAVAILABLE,
        DenseErrorCode.TIMEOUT: RetrievalDegradedCode.DENSE_TIMEOUT,
        DenseErrorCode.RATE_LIMITED: RetrievalDegradedCode.DENSE_RATE_LIMITED,
        DenseErrorCode.RESPONSE_INVALID: RetrievalDegradedCode.DENSE_RESPONSE_INVALID,
        DenseErrorCode.NON_FINITE: RetrievalDegradedCode.DENSE_RESPONSE_INVALID,
        DenseErrorCode.DIMENSION_MISMATCH: RetrievalDegradedCode.DENSE_DIMENSION_MISMATCH,
        DenseErrorCode.MODEL_MISMATCH: RetrievalDegradedCode.DENSE_MODEL_MISMATCH,
    }
    return mapping.get(error.code, RetrievalDegradedCode.DENSE_INTERNAL_ERROR)


def _qdrant_degraded_code(
    *,
    dense: bool,
    error: QdrantReadError,
) -> RetrievalDegradedCode:
    if dense:
        return {
            QdrantReadErrorCode.UNAVAILABLE: RetrievalDegradedCode.QDRANT_DENSE_UNAVAILABLE,
            QdrantReadErrorCode.TIMEOUT: RetrievalDegradedCode.QDRANT_DENSE_TIMEOUT,
        }.get(error.code, RetrievalDegradedCode.QDRANT_DENSE_RESPONSE_INVALID)
    return {
        QdrantReadErrorCode.UNAVAILABLE: RetrievalDegradedCode.QDRANT_LEXICAL_UNAVAILABLE,
        QdrantReadErrorCode.TIMEOUT: RetrievalDegradedCode.QDRANT_LEXICAL_TIMEOUT,
    }.get(error.code, RetrievalDegradedCode.QDRANT_LEXICAL_RESPONSE_INVALID)


def _reranker_degraded_code(error: RerankerError) -> RetrievalDegradedCode:
    return {
        RerankerErrorCode.UNAVAILABLE: RetrievalDegradedCode.RERANKER_UNAVAILABLE,
        RerankerErrorCode.TIMEOUT: RetrievalDegradedCode.RERANKER_TIMEOUT,
        RerankerErrorCode.RATE_LIMITED: RetrievalDegradedCode.RERANKER_RATE_LIMITED,
        RerankerErrorCode.INPUT_TOO_LARGE: RetrievalDegradedCode.RERANKER_INPUT_TOO_LARGE,
        RerankerErrorCode.MODEL_MISMATCH: RetrievalDegradedCode.RERANKER_MODEL_MISMATCH,
        RerankerErrorCode.RESPONSE_INVALID: RetrievalDegradedCode.RERANKER_RESPONSE_INVALID,
        RerankerErrorCode.POLICY_REJECTED: RetrievalDegradedCode.RERANKER_POLICY_REJECTED,
        RerankerErrorCode.INTERNAL_ERROR: RetrievalDegradedCode.RERANKER_INTERNAL_ERROR,
    }[error.code]


def _utc_rfc3339(value) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Remote update time is invalid.")
    return value.astimezone(datetime_timezone.utc).isoformat().replace("+00:00", "Z")


def _authoritative_acl(artifact) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    payload, digest, mode = validate_acl_snapshot(copy.deepcopy(artifact.acl_snapshot))
    allow = tuple(
        sorted(
            item["principal_sha256"]
            for item in payload["entries"]
            if item["effect"] == ACLEffect.ALLOW.value
        )
    )
    deny = tuple(
        sorted(
            item["principal_sha256"]
            for item in payload["entries"]
            if item["effect"] == ACLEffect.DENY.value
        )
    )
    return mode, digest, allow, deny


def _candidate_drop_reason(
    candidate: FilteredQdrantCandidate,
    chunk: KnowledgeChunk | None,
    *,
    mandatory_filter: MandatoryACLFilter,
    scope: RetrievalScope,
    compatibility: QdrantCollectionCompatibility,
) -> AuthorizationDropReason | None:
    if chunk is None:
        return AuthorizationDropReason.CHUNK_MISSING
    payload = candidate.payload
    revision = chunk.revision
    artifact = revision.artifact
    source = artifact.source
    project_uid = mandatory_filter.project_uid
    if (
        str(chunk.project.uid) != project_uid
        or str(revision.project.uid) != project_uid
        or str(artifact.project.uid) != project_uid
        or str(source.project.uid) != project_uid
        or payload.project_uid != project_uid
    ):
        return AuthorizationDropReason.PROJECT_MISMATCH
    if (
        chunk.revision_id != revision.uid
        or revision.artifact_id != artifact.uid
        or artifact.source_id != source.uid
        or chunk.project_id != revision.project_id
        or revision.project_id != artifact.project_id
        or artifact.project_id != source.project_id
    ):
        return AuthorizationDropReason.OWNERSHIP_MISMATCH
    if (
        (scope.source_uids and str(source.uid) not in scope.source_uids)
        or (
            scope.artifact_kinds
            and artifact.artifact_kind
            not in {item.value for item in scope.artifact_kinds}
        )
        or (not scope.include_derived and chunk.derived)
    ):
        return AuthorizationDropReason.SCOPE_MISMATCH
    if artifact.status != ArtifactStatus.ACTIVE.value:
        return AuthorizationDropReason.ARTIFACT_INACTIVE
    if artifact.current_revision_id != revision.uid:
        return AuthorizationDropReason.CURRENT_REVISION_MISMATCH
    if revision.status != RevisionStatus.READY.value:
        return AuthorizationDropReason.REVISION_NOT_READY
    if (
        candidate.point_id != derive_qdrant_point_id(chunk.uid)
        or payload.chunk_uid != chunk.uid
    ):
        return AuthorizationDropReason.POINT_IDENTITY_MISMATCH

    attributes = chunk.attributes
    language = attributes.get("language") if type(attributes) is dict else object()
    if language is not None and type(language) is not str:
        return AuthorizationDropReason.PAYLOAD_MISMATCH
    expected_parent = None if chunk.parent_id is None else str(chunk.parent_id)
    scalar_values_match = (
        payload.collection_compatibility_hash == compatibility.compatibility_hash
        and payload.source_uid == str(source.uid)
        and payload.artifact_uid == str(artifact.uid)
        and payload.revision_uid == str(revision.uid)
        and payload.parent_chunk_uid == expected_parent
        and payload.source_type.value == source.source_type
        and payload.artifact_kind.value == artifact.artifact_kind
        and payload.artifact_status is ArtifactStatus.ACTIVE
        and payload.chunk_kind.value == chunk.chunk_kind
        and payload.revision_number == revision.revision_number
        and payload.ordinal == chunk.ordinal
        and payload.language == language
        and payload.derived is chunk.derived
        and payload.source_text_sha256 == chunk.source_text_hash
        and payload.remote_updated_at == _utc_rfc3339(revision.remote_updated_at)
        and payload.is_current is True
        and payload.projection_state.value == "ready"
        and payload.dense_model_fingerprint
        == compatibility.dense.model_fingerprint
        and payload.idf_snapshot_sha256
        == compatibility.sparse.idf_snapshot_sha256
    )
    if not scalar_values_match:
        return AuthorizationDropReason.PAYLOAD_MISMATCH
    if payload.search_text_sha256 != chunk.search_text_hash:
        return AuthorizationDropReason.SEARCH_TEXT_MISMATCH

    try:
        acl_mode, acl_digest, allow_hashes, deny_hashes = _authoritative_acl(artifact)
    except Exception:
        return AuthorizationDropReason.PAYLOAD_MISMATCH
    if (
        payload.acl_mode.value != acl_mode
        or payload.acl_hash != acl_digest
        or artifact.acl_mode != acl_mode
        or artifact.acl_hash != acl_digest
    ):
        return AuthorizationDropReason.PAYLOAD_MISMATCH
    principals = set(mandatory_filter.request_principal_hashes)
    if acl_mode != ACLMode.PROJECT.value:
        if principals.intersection(deny_hashes) or not principals.intersection(
            allow_hashes
        ):
            return AuthorizationDropReason.ACL_DENIED

    try:
        body = QdrantPointPayloadBody(
            collection_compatibility_hash=compatibility.compatibility_hash,
            project_uid=project_uid,
            source_uid=str(source.uid),
            artifact_uid=str(artifact.uid),
            revision_uid=str(revision.uid),
            chunk_uid=chunk.uid,
            parent_chunk_uid=expected_parent,
            source_type=source.source_type,
            artifact_kind=artifact.artifact_kind,
            artifact_status=artifact.status,
            chunk_kind=chunk.chunk_kind,
            revision_number=revision.revision_number,
            ordinal=chunk.ordinal,
            title=artifact.title,
            structural_path=chunk.structural_path,
            text=chunk.text,
            language=language,
            derived=chunk.derived,
            source_text_sha256=chunk.source_text_hash,
            search_text_sha256=chunk.search_text_hash,
            remote_updated_at=_utc_rfc3339(revision.remote_updated_at),
            is_current=True,
            projection_state="ready",
            acl_mode=acl_mode,
            acl_hash=acl_digest,
            acl_allow_hashes=allow_hashes,
            acl_deny_hashes=deny_hashes,
            dense_model_fingerprint=compatibility.dense.model_fingerprint,
            dense_vector_sha256=payload.dense_vector_sha256,
            idf_snapshot_sha256=compatibility.sparse.idf_snapshot_sha256,
            sparse_vector_sha256=payload.sparse_vector_sha256,
        )
    except Exception:
        return AuthorizationDropReason.PAYLOAD_MISMATCH
    if body.computed_point_projection_sha256 != payload.point_projection_sha256:
        return AuthorizationDropReason.PAYLOAD_MISMATCH
    return None


def authorize_qdrant_candidates(
    *,
    dense_candidates: tuple[FilteredQdrantCandidate, ...],
    lexical_candidates: tuple[FilteredQdrantCandidate, ...],
    mandatory_filter: MandatoryACLFilter,
    scope: RetrievalScope,
    compatibility: QdrantCollectionCompatibility,
    database: str,
) -> _AuthorizationResult:
    """Load all candidate chunks with one bounded select-related query."""

    if (
        type(dense_candidates) is not tuple
        or type(lexical_candidates) is not tuple
        or len(dense_candidates) > MAX_QDRANT_PREFETCH
        or len(lexical_candidates) > MAX_QDRANT_PREFETCH
        or any(
            type(item) is not FilteredQdrantCandidate
            for item in dense_candidates + lexical_candidates
        )
        or type(mandatory_filter) is not MandatoryACLFilter
        or type(scope) is not RetrievalScope
        or type(compatibility) is not QdrantCollectionCompatibility
        or type(database) is not str
        or not database
    ):
        raise VectorRetrievalError("configuration_invalid")
    all_candidates = dense_candidates + lexical_candidates
    chunk_uids = tuple(sorted({item.payload.chunk_uid for item in all_candidates}))
    chunks_by_uid: dict[str, KnowledgeChunk] = {}
    if chunk_uids:
        rows = (
            KnowledgeChunk.objects.using(database)
            .select_related(
                "project",
                "revision__project",
                "revision__artifact__project",
                "revision__artifact__source__project",
            )
            .filter(uid__in=chunk_uids)
        )
        chunks_by_uid = {chunk.uid: chunk for chunk in rows}

    counts = {reason: 0 for reason in AuthorizationDropReason}

    def authorize(
        values: tuple[FilteredQdrantCandidate, ...],
    ) -> tuple[tuple[_AuthorizedRecord, ...], int]:
        eligible: list[_AuthorizedRecord] = []
        for candidate in values:
            chunk = chunks_by_uid.get(candidate.payload.chunk_uid)
            try:
                reason = _candidate_drop_reason(
                    candidate,
                    chunk,
                    mandatory_filter=mandatory_filter,
                    scope=scope,
                    compatibility=compatibility,
                )
            except Exception:
                reason = AuthorizationDropReason.PAYLOAD_MISMATCH
            if reason is not None:
                counts[reason] += 1
                continue
            eligible.append(_AuthorizedRecord(candidate=candidate, chunk=chunk))
        eligible.sort(key=lambda item: (-item.candidate.score, item.chunk.uid))
        return (
            tuple(eligible[:MAX_AUTHORIZED_MODALITY_CANDIDATES]),
            len(eligible),
        )

    dense, dense_eligible = authorize(dense_candidates)
    lexical, lexical_eligible = authorize(lexical_candidates)
    return _AuthorizationResult(
        dense=dense,
        lexical=lexical,
        dense_eligible_count=dense_eligible,
        lexical_eligible_count=lexical_eligible,
        drops=AuthorizationDropCounts(
            **{reason.value: count for reason, count in counts.items()}
        ),
    )


class VectorRetrievalService:
    """Synchronous Django use case with concurrent async provider branches."""

    def __init__(
        self,
        *,
        dense_embedder: DenseEmbeddingService,
        lexical_encoder: LexicalV1Encoder,
        lexical_snapshot: LexicalIDFSnapshot,
        qdrant: QdrantFilteredReadPort,
        compatibility: QdrantCollectionCompatibility,
        reranker: RerankerAdapter | None = None,
        database: str = "default",
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        dense_config = getattr(getattr(dense_embedder, "adapter", None), "config", None)
        if (
            not callable(getattr(dense_embedder, "embed", None))
            or dense_config is None
            or type(lexical_encoder) is not LexicalV1Encoder
            or type(lexical_snapshot) is not LexicalIDFSnapshot
            or not callable(getattr(qdrant, "search_dense", None))
            or not callable(getattr(qdrant, "search_lexical", None))
            or type(compatibility) is not QdrantCollectionCompatibility
            or (reranker is not None and not callable(getattr(reranker, "rerank", None)))
            or type(database) is not str
            or not database
            or not callable(clock_ns)
            or getattr(dense_config, "model_fingerprint", None)
            != compatibility.dense.model_fingerprint
            or getattr(dense_config, "dimensions", None)
            != compatibility.dense.dimensions
            or lexical_snapshot.snapshot_sha256
            != compatibility.sparse.idf_snapshot_sha256
        ):
            raise VectorRetrievalError("configuration_invalid")
        self.dense_embedder = dense_embedder
        self.lexical_encoder = lexical_encoder
        self.lexical_snapshot = lexical_snapshot
        self.qdrant = qdrant
        self.compatibility = compatibility
        self.reranker = reranker
        self.database = database
        self._clock_ns = clock_ns

    async def _dense_branch(
        self,
        dense_input,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
    ) -> _ModalityOutcome:
        start = _start_ns(self._clock_ns)
        try:
            request = DenseEmbeddingRequest.from_config(
                self.dense_embedder.adapter.config,
                inputs=(dense_input,),
            )
            result = await self.dense_embedder.embed(request)
        except DenseEmbeddingError as error:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=_dense_degraded_code(error),
                safe_error_digest=error.digest,
                qdrant_called=False,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        except Exception:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=RetrievalDegradedCode.DENSE_INTERNAL_ERROR,
                safe_error_digest=_stage_digest("dense", "internal_error"),
                qdrant_called=False,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        try:
            candidates = await self.qdrant.search_dense(
                vector=result.vectors[0],
                mandatory_filter=mandatory_filter,
                scope=scope,
                limit=MAX_QDRANT_PREFETCH,
            )
        except QdrantReadError as error:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=_qdrant_degraded_code(dense=True, error=error),
                safe_error_digest=error.digest,
                qdrant_called=True,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        except Exception:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=RetrievalDegradedCode.QDRANT_DENSE_UNAVAILABLE,
                safe_error_digest=_stage_digest("qdrant_dense", "unavailable"),
                qdrant_called=True,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        return _ModalityOutcome(
            available=True,
            candidates=candidates,
            degraded_code=None,
            safe_error_digest=None,
            qdrant_called=True,
            latency_ms=_elapsed_ms(self._clock_ns, start),
        )

    async def _lexical_branch(
        self,
        canonical_query: str,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
    ) -> _ModalityOutcome:
        start = _start_ns(self._clock_ns)
        try:
            query_input = self.lexical_encoder.build_query_input(canonical_query)
            result = self.lexical_encoder.encode_query(
                query_input,
                snapshot=self.lexical_snapshot,
            )
        except LexicalConfigurationError:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=RetrievalDegradedCode.LEXICAL_SNAPSHOT_INVALID,
                safe_error_digest=_stage_digest("lexical", "snapshot_invalid"),
                qdrant_called=False,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        except LexicalContractError:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=RetrievalDegradedCode.LEXICAL_INTERNAL_ERROR,
                safe_error_digest=_stage_digest("lexical", "internal_error"),
                qdrant_called=False,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        except Exception:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=RetrievalDegradedCode.LEXICAL_INTERNAL_ERROR,
                safe_error_digest=_stage_digest("lexical", "internal_error"),
                qdrant_called=False,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        if not result.vector.indices:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=RetrievalDegradedCode.LEXICAL_NO_TERMS,
                safe_error_digest=None,
                qdrant_called=False,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        try:
            candidates = await self.qdrant.search_lexical(
                vector=result.vector,
                mandatory_filter=mandatory_filter,
                scope=scope,
                limit=MAX_QDRANT_PREFETCH,
            )
        except QdrantReadError as error:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=_qdrant_degraded_code(dense=False, error=error),
                safe_error_digest=error.digest,
                qdrant_called=True,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        except Exception:
            return _ModalityOutcome(
                available=False,
                candidates=(),
                degraded_code=RetrievalDegradedCode.QDRANT_LEXICAL_UNAVAILABLE,
                safe_error_digest=_stage_digest("qdrant_lexical", "unavailable"),
                qdrant_called=True,
                latency_ms=_elapsed_ms(self._clock_ns, start),
            )
        return _ModalityOutcome(
            available=True,
            candidates=candidates,
            degraded_code=None,
            safe_error_digest=None,
            qdrant_called=True,
            latency_ms=_elapsed_ms(self._clock_ns, start),
        )

    async def _retrieve_modalities(
        self,
        canonical_query: str,
        dense_input,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
    ) -> tuple[_ModalityOutcome, _ModalityOutcome]:
        dense, lexical = await asyncio.gather(
            self._dense_branch(dense_input, mandatory_filter, scope),
            self._lexical_branch(canonical_query, mandatory_filter, scope),
        )
        return dense, lexical

    def _empty_trace(
        self,
        *,
        dense: _ModalityOutcome,
        lexical: _ModalityOutcome,
        safe_error_digests: tuple[str, ...],
    ) -> RetrievalTraceSummary:
        return RetrievalTraceSummary(
            dense_candidate_count=len(dense.candidates),
            lexical_candidate_count=len(lexical.candidates),
            dense_eligible_count=0,
            lexical_eligible_count=0,
            dense_authorized_count=0,
            lexical_authorized_count=0,
            dense_overflow_count=0,
            lexical_overflow_count=0,
            fused_count=0,
            reranker_input_count=0,
            selected_count=0,
            dense_qdrant_called=dense.qdrant_called,
            lexical_qdrant_called=lexical.qdrant_called,
            reranker_called=False,
            authorization_completed=False,
            dense_latency_ms=dense.latency_ms,
            lexical_latency_ms=lexical.latency_ms,
            reranker_latency_ms=0,
            authorization_drops=AuthorizationDropCounts(),
            safe_error_digests=safe_error_digests,
        )

    def _retrieve(
        self,
        *,
        query: object,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope | None = None,
        top_k: int,
        use_reranker: bool,
        batch_type: type[VectorCandidateBatch],
    ) -> VectorCandidateBatch:
        if transaction.get_connection(using=self.database).in_atomic_block:
            raise VectorRetrievalError("provider_call_inside_transaction")
        resolved_scope = RetrievalScope() if scope is None else scope
        maximum = MAX_VECTOR_RESULTS if use_reranker else MAX_WP303_VECTOR_RESULTS
        if (
            type(mandatory_filter) is not MandatoryACLFilter
            or type(resolved_scope) is not RetrievalScope
            or type(top_k) is not int
            or not 1 <= top_k <= maximum
            or type(use_reranker) is not bool
            or batch_type not in {VectorCandidateBatch, WP303VectorCandidateBatch}
            or (use_reranker and batch_type is not VectorCandidateBatch)
            or (not use_reranker and batch_type is not WP303VectorCandidateBatch)
            or mandatory_filter.collection_compatibility_hash
            != self.compatibility.compatibility_hash
        ):
            raise VectorRetrievalError("configuration_invalid")
        try:
            dense_input = build_dense_query_input(query)
        except Exception:
            raise VectorRetrievalError("input_invalid") from None
        canonical_query = dense_input.canonical_query
        if type(canonical_query) is not str:
            raise VectorRetrievalError("input_invalid")
        query_sha256 = hashlib.sha256(canonical_query.encode("utf-8")).hexdigest()

        dense, lexical = async_to_sync(self._retrieve_modalities)(
            canonical_query,
            dense_input,
            mandatory_filter,
            resolved_scope,
        )
        degraded_codes = _canonical_degraded_codes(
            tuple(
                item.degraded_code
                for item in (dense, lexical)
                if item.degraded_code is not None
            )
        )
        safe_error_digests = tuple(
            sorted(
                {
                    item.safe_error_digest
                    for item in (dense, lexical)
                    if item.safe_error_digest is not None
                }
            )
        )
        if not dense.available and not lexical.available:
            return batch_type(
                project_uid=mandatory_filter.project_uid,
                status=RetrievalStatus.FAILED,
                degraded_codes=degraded_codes,
                failure_code=RetrievalFailureCode.RETRIEVAL_UNAVAILABLE,
                compatibility_hash=self.compatibility.compatibility_hash,
                filter_hash=mandatory_filter.filter_hash,
                query_sha256=query_sha256,
                candidates=(),
                trace=self._empty_trace(
                    dense=dense,
                    lexical=lexical,
                    safe_error_digests=safe_error_digests,
                ),
            )

        try:
            authorized = authorize_qdrant_candidates(
                dense_candidates=dense.candidates,
                lexical_candidates=lexical.candidates,
                mandatory_filter=mandatory_filter,
                scope=resolved_scope,
                compatibility=self.compatibility,
                database=self.database,
            )
        except Exception:
            authorization_digest = _stage_digest(
                "mysql_authorization",
                "unavailable",
            )
            return batch_type(
                project_uid=mandatory_filter.project_uid,
                status=RetrievalStatus.FAILED,
                degraded_codes=degraded_codes,
                failure_code=RetrievalFailureCode.RETRIEVAL_UNAVAILABLE,
                compatibility_hash=self.compatibility.compatibility_hash,
                filter_hash=mandatory_filter.filter_hash,
                query_sha256=query_sha256,
                candidates=(),
                trace=self._empty_trace(
                    dense=dense,
                    lexical=lexical,
                    safe_error_digests=tuple(
                        sorted(set(safe_error_digests + (authorization_digest,)))
                    ),
                ),
            )

        dense_rrf = tuple(
            AuthorizedModalityCandidate(
                chunk_uid=item.chunk.uid,
                score=item.candidate.score,
            )
            for item in authorized.dense
        )
        lexical_rrf = tuple(
            AuthorizedModalityCandidate(
                chunk_uid=item.chunk.uid,
                score=item.candidate.score,
            )
            for item in authorized.lexical
        )
        fused = reciprocal_rank_fusion(
            dense_candidates=dense_rrf,
            lexical_candidates=lexical_rrf,
        )
        rrf_top = fused[:MAX_RERANKER_DOCUMENTS]
        by_uid = {
            item.chunk.uid: item.chunk
            for item in authorized.dense + authorized.lexical
        }
        dense_scores = {item.chunk.uid: item.candidate.score for item in authorized.dense}
        lexical_scores = {
            item.chunk.uid: item.candidate.score for item in authorized.lexical
        }

        reranker_input_count = len(rrf_top) if use_reranker else 0
        reranker_called = False
        reranker_latency_ms = 0
        reranker_scores: dict[str, float] = {}
        ordered: tuple[RRFCandidate, ...]
        if not rrf_top:
            ordered = ()
        elif not use_reranker:
            ordered = rrf_top
        elif self.reranker is None:
            error = RerankerError(
                RerankerErrorCode.UNAVAILABLE,
                count=reranker_input_count,
            )
            degraded_codes = _canonical_degraded_codes(
                degraded_codes + (_reranker_degraded_code(error),)
            )
            safe_error_digests = tuple(
                sorted(set(safe_error_digests + (error.digest,)))
            )
            ordered = rrf_top
        else:
            start = _start_ns(self._clock_ns)
            try:
                documents = tuple(
                    RerankerDocument(
                        chunk_uid=item.chunk_uid,
                        dense_input=build_dense_document_input(
                            title=by_uid[item.chunk_uid].revision.artifact.title,
                            structural_path=by_uid[item.chunk_uid].structural_path,
                            text=by_uid[item.chunk_uid].text,
                        ),
                    )
                    for item in rrf_top
                )
                request = RerankerRequest(
                    canonical_query=canonical_query,
                    documents=documents,
                    top_n=min(MAX_RERANKER_TOP_N, len(documents)),
                )
            except Exception:
                error = RerankerError(
                    RerankerErrorCode.POLICY_REJECTED,
                    count=reranker_input_count,
                )
            else:
                reranker_called = True
                try:
                    response = async_to_sync(self.reranker.rerank)(request)
                    if (
                        type(response) is not RerankerResponse
                        or len(response.items) != request.top_n
                    ):
                        raise ValueError
                    indices = tuple(item.index for item in response.items)
                    if (
                        len(indices) != len(set(indices))
                        or any(index >= len(documents) for index in indices)
                    ):
                        raise ValueError
                    selected = tuple(
                        (
                            rrf_top[item.index],
                            item.relevance_score,
                        )
                        for item in response.items
                    )
                    selected = tuple(
                        sorted(
                            selected,
                            key=lambda value: (
                                -value[1],
                                rrf_top.index(value[0]) + 1,
                                value[0].chunk_uid,
                            ),
                        )
                    )
                    ordered = tuple(item for item, _score in selected)
                    reranker_scores = {
                        item.chunk_uid: score for item, score in selected
                    }
                    error = None
                except RerankerError as failure:
                    error = failure
                except Exception:
                    error = RerankerError(
                        RerankerErrorCode.RESPONSE_INVALID,
                        count=reranker_input_count,
                    )
            reranker_latency_ms = _elapsed_ms(self._clock_ns, start)
            if error is not None:
                degraded_codes = _canonical_degraded_codes(
                    degraded_codes + (_reranker_degraded_code(error),)
                )
                safe_error_digests = tuple(
                    sorted(set(safe_error_digests + (error.digest,)))
                )
                ordered = rrf_top

        selected_rrf = ordered[:top_k]
        candidates: list[VectorCandidate] = []
        rrf_rank_by_uid = {
            item.chunk_uid: rank for rank, item in enumerate(rrf_top, start=1)
        }
        for rank, item in enumerate(selected_rrf, start=1):
            chunk = by_uid[item.chunk_uid]
            revision = chunk.revision
            artifact = revision.artifact
            candidates.append(
                VectorCandidate(
                    project_uid=mandatory_filter.project_uid,
                    source_uid=str(artifact.source.uid),
                    artifact_uid=str(artifact.uid),
                    revision_uid=str(revision.uid),
                    chunk_uid=chunk.uid,
                    search_text_sha256=chunk.search_text_hash,
                    dense_rank=item.dense_rank,
                    dense_score=dense_scores.get(item.chunk_uid),
                    lexical_rank=item.lexical_rank,
                    lexical_score=lexical_scores.get(item.chunk_uid),
                    rrf_rank=rrf_rank_by_uid[item.chunk_uid],
                    rrf_score=item.rrf_score,
                    reranker_score=reranker_scores.get(item.chunk_uid),
                    rank=rank,
                )
            )

        trace = RetrievalTraceSummary(
            dense_candidate_count=len(dense.candidates),
            lexical_candidate_count=len(lexical.candidates),
            dense_eligible_count=authorized.dense_eligible_count,
            lexical_eligible_count=authorized.lexical_eligible_count,
            dense_authorized_count=len(authorized.dense),
            lexical_authorized_count=len(authorized.lexical),
            dense_overflow_count=(
                authorized.dense_eligible_count - len(authorized.dense)
            ),
            lexical_overflow_count=(
                authorized.lexical_eligible_count - len(authorized.lexical)
            ),
            fused_count=len(fused),
            reranker_input_count=reranker_input_count,
            selected_count=len(candidates),
            dense_qdrant_called=dense.qdrant_called,
            lexical_qdrant_called=lexical.qdrant_called,
            reranker_called=reranker_called,
            authorization_completed=True,
            dense_latency_ms=dense.latency_ms,
            lexical_latency_ms=lexical.latency_ms,
            reranker_latency_ms=reranker_latency_ms,
            authorization_drops=authorized.drops,
            safe_error_digests=safe_error_digests,
        )
        status = (
            RetrievalStatus.DEGRADED
            if degraded_codes
            else RetrievalStatus.SUCCEEDED
        )
        return batch_type(
            project_uid=mandatory_filter.project_uid,
            status=status,
            degraded_codes=degraded_codes,
            failure_code=None,
            compatibility_hash=self.compatibility.compatibility_hash,
            filter_hash=mandatory_filter.filter_hash,
            query_sha256=query_sha256,
            candidates=tuple(candidates),
            trace=trace,
        )

    def retrieve(
        self,
        *,
        query: object,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope | None = None,
        top_k: int = MAX_VECTOR_RESULTS,
    ) -> VectorCandidateBatch:
        """Return the public vector-search result, capped at twenty candidates."""

        return self._retrieve(
            query=query,
            mandatory_filter=mandatory_filter,
            scope=scope,
            top_k=top_k,
            use_reranker=True,
            batch_type=VectorCandidateBatch,
        )

    def retrieve_for_wp303(
        self,
        *,
        query: object,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope | None = None,
        limit: int = MAX_WP303_VECTOR_RESULTS,
    ) -> WP303VectorCandidateBatch:
        """Return authorized RRF candidates without text for WP-303 composition."""

        result = self._retrieve(
            query=query,
            mandatory_filter=mandatory_filter,
            scope=scope,
            top_k=limit,
            use_reranker=False,
            batch_type=WP303VectorCandidateBatch,
        )
        if type(result) is not WP303VectorCandidateBatch:
            raise VectorRetrievalError("configuration_invalid")
        return result


__all__ = [
    "AuthorizationDropCounts",
    "AuthorizationDropReason",
    "MAX_AUTHORIZATION_CANDIDATES",
    "MAX_VECTOR_RESULTS",
    "MAX_WP303_VECTOR_RESULTS",
    "RETRIEVAL_TRACE_SUMMARY_SCHEMA_VERSION",
    "RetrievalFailureCode",
    "RetrievalTraceSummary",
    "VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION",
    "VectorCandidate",
    "VectorCandidateBatch",
    "VectorRetrievalError",
    "VectorRetrievalService",
    "WP303_VECTOR_CANDIDATE_BATCH_SCHEMA_VERSION",
    "WP303VectorCandidateBatch",
    "authorize_qdrant_candidates",
]
