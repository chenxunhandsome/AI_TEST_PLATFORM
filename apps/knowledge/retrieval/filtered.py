"""Provider-neutral mandatory-filtered Qdrant read contracts.

The business use case receives only this narrow port.  It cannot select a
collection, submit a free-form filter, request vectors, or request payload
text/ACL arrays.  The deterministic fake is deliberately network-free.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from dataclasses import dataclass
from typing import Annotated, Final, Literal, Protocol, runtime_checkable

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.contracts import (
    ACLMode,
    ArtifactKind,
    ArtifactStatus,
    ChunkKind,
    ClosedCode,
    SourceType,
    canonical_json_bytes,
)
from apps.knowledge.embeddings.contracts import DenseVector
from apps.knowledge.retrieval.contracts import (
    POINT_ID_VERSION,
    POINT_PAYLOAD_SCHEMA_VERSION,
    MandatoryACLFilter,
    ProjectionState,
    QdrantPointPayload,
    VectorModality,
)
from apps.knowledge.retrieval.lexical import SparseVectorPrimitive


MAX_QDRANT_PREFETCH: Final = 240
MAX_RETRIEVAL_SOURCE_FILTERS: Final = 32
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
_SHA256_RE: Final = re.compile(SHA256_PATTERN, re.ASCII)

# This is the complete business-read payload allowlist.  In particular it
# excludes title, structural_path, text and both ACL principal arrays.
QDRANT_AUTHORIZATION_PAYLOAD_FIELDS: Final = (
    "schema_version",
    "record_kind",
    "collection_compatibility_hash",
    "point_id_version",
    "project_uid",
    "source_uid",
    "artifact_uid",
    "revision_uid",
    "chunk_uid",
    "parent_chunk_uid",
    "source_type",
    "artifact_kind",
    "artifact_status",
    "chunk_kind",
    "revision_number",
    "ordinal",
    "language",
    "derived",
    "source_text_sha256",
    "search_text_sha256",
    "remote_updated_at",
    "is_current",
    "projection_state",
    "acl_mode",
    "acl_hash",
    "dense_input_version",
    "dense_model_fingerprint",
    "dense_vector_sha256",
    "sparse_encoder_version",
    "idf_snapshot_sha256",
    "sparse_vector_sha256",
    "point_projection_sha256",
)


class QdrantReadErrorCode(ClosedCode):
    CONFIGURATION_INVALID = "configuration_invalid"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    RESPONSE_INVALID = "response_invalid"


class QdrantReadError(RuntimeError):
    """Input-free read failure with deterministic, safe evidence."""

    __slots__ = ("code", "digest")

    def __init__(self, code: QdrantReadErrorCode | str) -> None:
        self.code = QdrantReadErrorCode.parse(code)
        self.digest = hashlib.sha256(
            canonical_json_bytes(
                {
                    "schema_version": "qdrant-filtered-read-error/1.0",
                    "code": self.code.value,
                }
            )
        ).hexdigest()
        super().__init__(self.code.value)

    def __repr__(self) -> str:
        return f"QdrantReadError(code={self.code.value!r}, digest={self.digest!r})"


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


def _uuid8(value: object) -> str:
    exact = _plain_string(value)
    try:
        parsed = uuid.UUID(exact)
    except (TypeError, ValueError):
        raise ValueError("Point identifier is invalid.") from None
    if (
        str(parsed) != exact
        or parsed.version != 8
        or parsed.variant != uuid.RFC_4122
    ):
        raise ValueError("Point identifier is invalid.")
    return exact


def _plain_integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("A plain integer is required.")
    return value


def _finite_score(value: object) -> float:
    if type(value) not in {int, float}:
        raise ValueError("Candidate score is invalid.")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("Candidate score is invalid.")
    return converted


ExactString = Annotated[str, BeforeValidator(_plain_string)]
StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
    BeforeValidator(_sha256),
]
StrictNonNegativeInt = Annotated[
    int,
    Field(strict=True, ge=0, le=(1 << 63) - 1),
    BeforeValidator(_plain_integer),
]
StrictPositiveInt = Annotated[
    int,
    Field(strict=True, ge=1, le=(1 << 63) - 1),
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


class RetrievalScope(_FrozenStrictContract):
    """Only the reviewed outer-most optional filter conditions."""

    source_uids: tuple[ExactString, ...] = ()
    artifact_kinds: tuple[ArtifactKind, ...] = ()
    include_derived: bool = Field(default=True, strict=True)

    @field_validator("source_uids", mode="before")
    @classmethod
    def validate_source_uids(cls, value: object) -> tuple[str, ...]:
        if type(value) is not tuple or len(value) > MAX_RETRIEVAL_SOURCE_FILTERS:
            raise ValueError("Source filters are invalid.")
        validated = tuple(_uuid7(item) for item in value)
        if validated != tuple(sorted(set(validated))):
            raise ValueError("Source filters are invalid.")
        return validated

    @field_validator("artifact_kinds", mode="before")
    @classmethod
    def validate_artifact_kinds(cls, value: object) -> tuple[ArtifactKind, ...]:
        if type(value) is not tuple:
            raise ValueError("Artifact kind filters are invalid.")
        parsed = tuple(ArtifactKind.parse(item) for item in value)
        if parsed != tuple(sorted(set(parsed), key=lambda item: item.value)):
            raise ValueError("Artifact kind filters are invalid.")
        return parsed

    @property
    def scope_hash(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(self.model_dump(mode="json"))
        ).hexdigest()


class QdrantCandidatePayload(_FrozenStrictContract):
    """Closed secondary-authorization payload; never contains retrievable text."""

    schema_version: Annotated[
        Literal[POINT_PAYLOAD_SCHEMA_VERSION],
        BeforeValidator(_plain_string),
    ] = POINT_PAYLOAD_SCHEMA_VERSION
    record_kind: Annotated[Literal["chunk"], BeforeValidator(_plain_string)] = "chunk"
    collection_compatibility_hash: StrictSha256
    point_id_version: Annotated[
        Literal[POINT_ID_VERSION],
        BeforeValidator(_plain_string),
    ] = POINT_ID_VERSION
    project_uid: ExactString
    source_uid: ExactString
    artifact_uid: ExactString
    revision_uid: ExactString
    chunk_uid: StrictSha256
    parent_chunk_uid: StrictSha256 | None
    source_type: SourceType
    artifact_kind: ArtifactKind
    artifact_status: ArtifactStatus
    chunk_kind: ChunkKind
    revision_number: StrictPositiveInt
    ordinal: StrictNonNegativeInt
    language: ExactString | None
    derived: bool = Field(strict=True)
    source_text_sha256: StrictSha256
    search_text_sha256: StrictSha256
    remote_updated_at: ExactString | None
    is_current: bool = Field(strict=True)
    projection_state: ProjectionState
    acl_mode: ACLMode
    acl_hash: StrictSha256
    dense_input_version: Annotated[
        Literal["dense-document-v1"],
        BeforeValidator(_plain_string),
    ] = "dense-document-v1"
    dense_model_fingerprint: StrictSha256
    dense_vector_sha256: StrictSha256
    sparse_encoder_version: Annotated[
        Literal["lexical-v1"],
        BeforeValidator(_plain_string),
    ] = "lexical-v1"
    idf_snapshot_sha256: StrictSha256
    sparse_vector_sha256: StrictSha256
    point_projection_sha256: StrictSha256

    @field_validator("project_uid", "source_uid", "artifact_uid", "revision_uid", mode="before")
    @classmethod
    def validate_uuid7_fields(cls, value: object) -> str:
        return _uuid7(value)

    @field_validator("source_type", mode="before")
    @classmethod
    def validate_source_type(cls, value: object) -> SourceType:
        return SourceType.parse(value)

    @field_validator("artifact_kind", mode="before")
    @classmethod
    def validate_artifact_kind(cls, value: object) -> ArtifactKind:
        return ArtifactKind.parse(value)

    @field_validator("artifact_status", mode="before")
    @classmethod
    def validate_artifact_status(cls, value: object) -> ArtifactStatus:
        return ArtifactStatus.parse(value)

    @field_validator("chunk_kind", mode="before")
    @classmethod
    def validate_chunk_kind(cls, value: object) -> ChunkKind:
        return ChunkKind.parse(value)

    @field_validator("projection_state", mode="before")
    @classmethod
    def validate_projection_state(cls, value: object) -> ProjectionState:
        return ProjectionState.parse(value)

    @field_validator("acl_mode", mode="before")
    @classmethod
    def validate_acl_mode(cls, value: object) -> ACLMode:
        return ACLMode.parse(value)

    @classmethod
    def from_projection_payload(
        cls,
        payload: QdrantPointPayload,
    ) -> QdrantCandidatePayload:
        if type(payload) is not QdrantPointPayload:
            raise ValueError("Projection payload is invalid.")
        values = payload.model_dump(
            mode="json",
            include=set(QDRANT_AUTHORIZATION_PAYLOAD_FIELDS),
        )
        return cls(**values)


class FilteredQdrantCandidate(_FrozenStrictContract):
    point_id: ExactString
    score: StrictFiniteScore
    payload: QdrantCandidatePayload

    @field_validator("point_id", mode="before")
    @classmethod
    def validate_point_id(cls, value: object) -> str:
        return _uuid8(value)

    @field_validator("payload", mode="before")
    @classmethod
    def validate_payload(cls, value: object) -> QdrantCandidatePayload:
        if type(value) is not QdrantCandidatePayload:
            raise ValueError("Candidate payload is invalid.")
        return value


@runtime_checkable
class QdrantFilteredReadPort(Protocol):
    async def search_dense(
        self,
        *,
        vector: DenseVector,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        ...

    async def search_lexical(
        self,
        *,
        vector: SparseVectorPrimitive,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        ...


@dataclass(frozen=True, slots=True)
class FilteredQdrantCall:
    modality: VectorModality
    filter_hash: str
    scope_hash: str
    limit: int
    with_vectors: bool = False
    payload_fields: tuple[str, ...] = QDRANT_AUTHORIZATION_PAYLOAD_FIELDS


class DeterministicFakeFilteredQdrantReader:
    """Scripted offline reader that records no query or vector material."""

    def __init__(
        self,
        *,
        dense_candidates: tuple[FilteredQdrantCandidate, ...] = (),
        lexical_candidates: tuple[FilteredQdrantCandidate, ...] = (),
        dense_failures: tuple[QdrantReadErrorCode | str, ...] = (),
        lexical_failures: tuple[QdrantReadErrorCode | str, ...] = (),
    ) -> None:
        for values in (dense_candidates, lexical_candidates):
            if type(values) is not tuple or any(
                type(item) is not FilteredQdrantCandidate for item in values
            ):
                raise QdrantReadError(QdrantReadErrorCode.CONFIGURATION_INVALID)
        self._candidates = {
            VectorModality.DENSE: dense_candidates,
            VectorModality.LEXICAL: lexical_candidates,
        }
        self._failures = {
            VectorModality.DENSE: [QdrantReadErrorCode.parse(item) for item in dense_failures],
            VectorModality.LEXICAL: [
                QdrantReadErrorCode.parse(item) for item in lexical_failures
            ],
        }
        self.calls: list[FilteredQdrantCall] = []

    async def _search(
        self,
        *,
        modality: VectorModality,
        vector: object,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        expected_type = DenseVector if modality is VectorModality.DENSE else SparseVectorPrimitive
        if (
            type(vector) is not expected_type
            or type(mandatory_filter) is not MandatoryACLFilter
            or type(scope) is not RetrievalScope
            or type(limit) is not int
            or limit != MAX_QDRANT_PREFETCH
        ):
            raise QdrantReadError(QdrantReadErrorCode.CONFIGURATION_INVALID)
        self.calls.append(
            FilteredQdrantCall(
                modality=modality,
                filter_hash=mandatory_filter.filter_hash,
                scope_hash=scope.scope_hash,
                limit=limit,
            )
        )
        failures = self._failures[modality]
        if failures:
            raise QdrantReadError(failures.pop(0))
        candidates = self._candidates[modality]
        if len(candidates) > limit:
            raise QdrantReadError(QdrantReadErrorCode.RESPONSE_INVALID)
        uids = tuple(item.payload.chunk_uid for item in candidates)
        if len(uids) != len(set(uids)):
            raise QdrantReadError(QdrantReadErrorCode.RESPONSE_INVALID)
        return candidates

    async def search_dense(
        self,
        *,
        vector: DenseVector,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        return await self._search(
            modality=VectorModality.DENSE,
            vector=vector,
            mandatory_filter=mandatory_filter,
            scope=scope,
            limit=limit,
        )

    async def search_lexical(
        self,
        *,
        vector: SparseVectorPrimitive,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        return await self._search(
            modality=VectorModality.LEXICAL,
            vector=vector,
            mandatory_filter=mandatory_filter,
            scope=scope,
            limit=limit,
        )


__all__ = [
    "DeterministicFakeFilteredQdrantReader",
    "FilteredQdrantCall",
    "FilteredQdrantCandidate",
    "MAX_QDRANT_PREFETCH",
    "MAX_RETRIEVAL_SOURCE_FILTERS",
    "QDRANT_AUTHORIZATION_PAYLOAD_FIELDS",
    "QdrantCandidatePayload",
    "QdrantFilteredReadPort",
    "QdrantReadError",
    "QdrantReadErrorCode",
    "RetrievalScope",
]
