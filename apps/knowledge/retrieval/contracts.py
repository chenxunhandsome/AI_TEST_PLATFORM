"""Pure WP-202 vector retrieval contracts and deterministic identities.

The module deliberately has no Django model, Qdrant SDK, provider SDK,
settings, logging, filesystem, or network dependency.  It owns only closed
values and provider-neutral immutable data that can be imported safely while
all product flags are disabled.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from datetime import datetime
from enum import Enum
from typing import Annotated, Callable, Final, Literal, Self, TypeAlias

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
    ACLMode,
    ACLPrincipalType,
    ArtifactKind,
    ArtifactStatus,
    ChunkKind,
    ClosedCode,
    MAX_ACL_ENTRIES,
    MAX_PARSED_BLOCK_TEXT_BYTES,
    SourceType,
    canonical_json_bytes,
    canonical_sha256,
    canonicalize_title,
    validate_structural_path,
)


ACTIVE_COLLECTION_ALIAS: Final = "testhub_knowledge_active"
POINT_ID_VERSION: Final = "chunk-sha256-uuid8-v1"
POINT_PAYLOAD_SCHEMA_VERSION: Final = "knowledge-qdrant-point/1.0"
COLLECTION_COMPATIBILITY_SCHEMA_VERSION: Final = (
    "qdrant-knowledge-compatibility/1.0"
)
MAX_POINT_PAYLOAD_BYTES: Final = 512 * 1_024
MAX_REQUEST_PRINCIPAL_HASHES: Final = 256
MAX_SAFE_COUNTER: Final = (1 << 63) - 1
PHYSICAL_COLLECTION_PATTERN: Final = (
    r"^testhub_knowledge_([0-9a-f]{64})_b([0-9]{6})$"
)
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
LANGUAGE_PATTERN: Final = r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$"

_SHA256_RE: Final = re.compile(SHA256_PATTERN, re.ASCII)
_LANGUAGE_RE: Final = re.compile(LANGUAGE_PATTERN, re.ASCII)
_PHYSICAL_COLLECTION_RE: Final = re.compile(PHYSICAL_COLLECTION_PATTERN, re.ASCII)
_UTC_RFC3339_RE: Final = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?Z$",
    re.ASCII,
)


class KnowledgeRetrievalContractError(ValueError):
    """Input-free public failure for a retrieval contract."""


class PointIdentityCollisionError(KnowledgeRetrievalContractError):
    """Permanent fail-closed outcome for a reused UUIDv8 point identity."""

    code: Final = "point_id_collision"

    def __init__(self) -> None:
        super().__init__(self.code)


def _require_exact_string(value: object) -> str:
    if type(value) is not str:
        raise KnowledgeRetrievalContractError("A plain string is required.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise KnowledgeRetrievalContractError("String is not valid Unicode.") from None
    return value


def _require_exact_integer(value: object) -> int:
    if type(value) is not int:
        raise KnowledgeRetrievalContractError("A plain integer is required.")
    return value


def _require_exact_false(value: object) -> bool:
    if type(value) is not bool or value is not False:
        raise KnowledgeRetrievalContractError("A literal false value is required.")
    return value


def _validated_sha256(value: object) -> str:
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    raise KnowledgeRetrievalContractError("SHA-256 digest is invalid.")


def _validated_uuid7(value: object) -> str:
    if type(value) is not str:
        raise KnowledgeRetrievalContractError(
            "Identifier must be a canonical UUIDv7."
        )
    try:
        parsed = str(parse_uuid7(value))
    except (TypeError, UUID7ValidationError, ValueError):
        raise KnowledgeRetrievalContractError(
            "Identifier must be a canonical UUIDv7."
        ) from None
    if parsed != value:
        raise KnowledgeRetrievalContractError(
            "Identifier must be a canonical UUIDv7."
        )
    return parsed


def _validated_uuid8(value: object) -> str:
    exact = _require_exact_string(value)
    try:
        parsed = uuid.UUID(exact)
    except (AttributeError, TypeError, ValueError):
        raise KnowledgeRetrievalContractError(
            "Point identifier must be a canonical UUIDv8."
        ) from None
    if (
        str(parsed) != exact
        or parsed.version != 8
        or parsed.variant != uuid.RFC_4122
    ):
        raise KnowledgeRetrievalContractError(
            "Point identifier must be a canonical UUIDv8."
        )
    return exact


def _validated_language(value: object) -> str:
    exact = _require_exact_string(value)
    if _LANGUAGE_RE.fullmatch(exact) is None:
        raise KnowledgeRetrievalContractError("Language tag is invalid.")
    return exact


def _validated_remote_updated_at(value: object) -> str:
    exact = _require_exact_string(value)
    if _UTC_RFC3339_RE.fullmatch(exact) is None:
        raise KnowledgeRetrievalContractError(
            "Remote update time must be canonical UTC RFC 3339."
        )
    try:
        parsed = datetime.fromisoformat(exact[:-1] + "+00:00")
    except ValueError:
        raise KnowledgeRetrievalContractError(
            "Remote update time must be canonical UTC RFC 3339."
        ) from None
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        raise KnowledgeRetrievalContractError(
            "Remote update time must be canonical UTC RFC 3339."
        )
    return exact


ExactString = Annotated[str, BeforeValidator(_require_exact_string)]
StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
    BeforeValidator(_validated_sha256),
]
StrictPositiveInt = Annotated[
    int,
    Field(strict=True, ge=1, le=MAX_SAFE_COUNTER),
    BeforeValidator(_require_exact_integer),
]
StrictNonNegativeInt = Annotated[
    int,
    Field(strict=True, ge=0, le=MAX_SAFE_COUNTER),
    BeforeValidator(_require_exact_integer),
]
StrictBool = Annotated[bool, Field(strict=True)]


class DenseInputKind(ClosedCode):
    DOCUMENT = "document"
    QUERY = "query"


class ProjectionState(ClosedCode):
    STAGED = "staged"
    READY = "ready"


class VectorModality(ClosedCode):
    DENSE = "dense"
    LEXICAL = "lexical"


class RetrievalStatus(ClosedCode):
    SUCCEEDED = "succeeded"
    DEGRADED = "degraded"
    FAILED = "failed"


class ArtifactProjectionReason(ClosedCode):
    ACL_CHANGED = "acl_changed"
    CURRENT_CHANGED = "current_changed"
    TOMBSTONED = "tombstoned"
    RESTORED = "restored"
    RETENTION_DELETE = "retention_delete"
    RECONCILE = "reconcile"


class CollectionBuildState(ClosedCode):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    ROLLBACK_RETAINED = "rollback_retained"
    RETIRED = "retired"


class ProjectionErrorCode(ClosedCode):
    EMBEDDING_UNAVAILABLE = "embedding_unavailable"
    EMBEDDING_TIMEOUT = "embedding_timeout"
    QDRANT_UNAVAILABLE = "qdrant_unavailable"
    QDRANT_TIMEOUT = "qdrant_timeout"
    SOURCE_CHANGED = "source_changed"
    CONFIGURATION_INVALID = "configuration_invalid"
    SOURCE_STATE_INVALID = "source_state_invalid"
    INPUT_INVALID = "input_invalid"
    INPUT_TOO_LARGE = "input_too_large"
    MODEL_MISMATCH = "model_mismatch"
    LEXICAL_SNAPSHOT_INVALID = "lexical_snapshot_invalid"
    POINT_ID_COLLISION = "point_id_collision"
    RESPONSE_INVALID = "response_invalid"
    VERIFICATION_FAILED = "verification_failed"


class RetrievalDegradedCode(ClosedCode):
    DENSE_UNAVAILABLE = "dense_unavailable"
    DENSE_TIMEOUT = "dense_timeout"
    DENSE_RATE_LIMITED = "dense_rate_limited"
    DENSE_RESPONSE_INVALID = "dense_response_invalid"
    DENSE_DIMENSION_MISMATCH = "dense_dimension_mismatch"
    DENSE_MODEL_MISMATCH = "dense_model_mismatch"
    DENSE_INTERNAL_ERROR = "dense_internal_error"
    LEXICAL_NO_TERMS = "lexical_no_terms"
    LEXICAL_SNAPSHOT_INVALID = "lexical_snapshot_invalid"
    LEXICAL_INTERNAL_ERROR = "lexical_internal_error"
    QDRANT_DENSE_UNAVAILABLE = "qdrant_dense_unavailable"
    QDRANT_DENSE_TIMEOUT = "qdrant_dense_timeout"
    QDRANT_DENSE_RESPONSE_INVALID = "qdrant_dense_response_invalid"
    QDRANT_LEXICAL_UNAVAILABLE = "qdrant_lexical_unavailable"
    QDRANT_LEXICAL_TIMEOUT = "qdrant_lexical_timeout"
    QDRANT_LEXICAL_RESPONSE_INVALID = "qdrant_lexical_response_invalid"
    RERANKER_UNAVAILABLE = "reranker_unavailable"
    RERANKER_TIMEOUT = "reranker_timeout"
    RERANKER_RATE_LIMITED = "reranker_rate_limited"
    RERANKER_INPUT_TOO_LARGE = "reranker_input_too_large"
    RERANKER_MODEL_MISMATCH = "reranker_model_mismatch"
    RERANKER_RESPONSE_INVALID = "reranker_response_invalid"
    RERANKER_POLICY_REJECTED = "reranker_policy_rejected"
    RERANKER_INTERNAL_ERROR = "reranker_internal_error"


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class DenseVectorCompatibility(_FrozenStrictContract):
    dimensions: Annotated[
        Literal[1024],
        BeforeValidator(_require_exact_integer),
    ] = 1024
    distance: Annotated[
        Literal["Cosine"],
        BeforeValidator(_require_exact_string),
    ] = "Cosine"
    document_input_version: Annotated[
        Literal["dense-document-v1"],
        BeforeValidator(_require_exact_string),
    ] = "dense-document-v1"
    float_encoding: Annotated[
        Literal["ieee754-binary32-le"],
        BeforeValidator(_require_exact_string),
    ] = "ieee754-binary32-le"
    model_alias: Annotated[
        Literal["qwen3-embedding:0.6b"],
        BeforeValidator(_require_exact_string),
    ] = "qwen3-embedding:0.6b"
    model_fingerprint: StrictSha256
    provider: Annotated[
        Literal["ollama"],
        BeforeValidator(_require_exact_string),
    ] = "ollama"
    query_input_version: Annotated[
        Literal["dense-query-v1"],
        BeforeValidator(_require_exact_string),
    ] = "dense-query-v1"
    vector_name: Annotated[
        Literal["dense"],
        BeforeValidator(_require_exact_string),
    ] = "dense"


class SparseVectorCompatibility(_FrozenStrictContract):
    encoder_version: Annotated[
        Literal["lexical-v1"],
        BeforeValidator(_require_exact_string),
    ] = "lexical-v1"
    hash_version: Annotated[
        Literal["sha256-prefix-u32be-v1"],
        BeforeValidator(_require_exact_string),
    ] = "sha256-prefix-u32be-v1"
    idf_snapshot_sha256: StrictSha256
    unicode_version: Annotated[
        Literal["15.0.0"],
        BeforeValidator(_require_exact_string),
    ] = "15.0.0"
    vector_name: Annotated[
        Literal["lexical"],
        BeforeValidator(_require_exact_string),
    ] = "lexical"
    weighting_version: Annotated[
        Literal["bm25-tf-query-idf-v1"],
        BeforeValidator(_require_exact_string),
    ] = "bm25-tf-query-idf-v1"


class VectorStorageCompatibility(_FrozenStrictContract):
    on_disk: Annotated[
        Literal[False],
        BeforeValidator(_require_exact_false),
    ] = False
    quantization: Annotated[
        Literal["none"],
        BeforeValidator(_require_exact_string),
    ] = "none"
    replication_factor: Annotated[
        Literal[1],
        BeforeValidator(_require_exact_integer),
    ] = 1
    shard_number: Annotated[
        Literal[1],
        BeforeValidator(_require_exact_integer),
    ] = 1


class QdrantCollectionCompatibility(_FrozenStrictContract):
    dense: DenseVectorCompatibility
    payload_schema_version: Annotated[
        Literal[POINT_PAYLOAD_SCHEMA_VERSION],
        BeforeValidator(_require_exact_string),
    ] = POINT_PAYLOAD_SCHEMA_VERSION
    point_id_version: Annotated[
        Literal[POINT_ID_VERSION],
        BeforeValidator(_require_exact_string),
    ] = POINT_ID_VERSION
    schema_version: Annotated[
        Literal[COLLECTION_COMPATIBILITY_SCHEMA_VERSION],
        BeforeValidator(_require_exact_string),
    ] = COLLECTION_COMPATIBILITY_SCHEMA_VERSION
    sparse: SparseVectorCompatibility
    storage: VectorStorageCompatibility

    @field_validator("dense", mode="before")
    @classmethod
    def validate_dense_contract(cls, value: object) -> DenseVectorCompatibility:
        if type(value) is not DenseVectorCompatibility:
            raise KnowledgeRetrievalContractError(
                "Dense compatibility contract is invalid."
            )
        return value

    @field_validator("sparse", mode="before")
    @classmethod
    def validate_sparse_contract(cls, value: object) -> SparseVectorCompatibility:
        if type(value) is not SparseVectorCompatibility:
            raise KnowledgeRetrievalContractError(
                "Sparse compatibility contract is invalid."
            )
        return value

    @field_validator("storage", mode="before")
    @classmethod
    def validate_storage_contract(cls, value: object) -> VectorStorageCompatibility:
        if type(value) is not VectorStorageCompatibility:
            raise KnowledgeRetrievalContractError(
                "Storage compatibility contract is invalid."
            )
        return value

    def canonical_payload(self) -> dict[str, object]:
        payload = self.model_dump(mode="json")
        if type(payload) is not dict:
            raise KnowledgeRetrievalContractError(
                "Collection compatibility payload is invalid."
            )
        return payload

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.canonical_payload())

    @property
    def compatibility_hash(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()

    def physical_name(self, *, build_number: object) -> str:
        return build_physical_collection_name(
            compatibility_hash=self.compatibility_hash,
            build_number=build_number,
        )


def build_physical_collection_name(
    *,
    compatibility_hash: object,
    build_number: object,
) -> str:
    digest = _validated_sha256(compatibility_hash)
    number = _require_exact_integer(build_number)
    if not 1 <= number <= 999_999:
        raise KnowledgeRetrievalContractError("Collection build number is invalid.")
    return f"testhub_knowledge_{digest}_b{number:06d}"


def parse_physical_collection_name(value: object) -> tuple[str, int]:
    exact = _require_exact_string(value)
    match = _PHYSICAL_COLLECTION_RE.fullmatch(exact)
    if match is None:
        raise KnowledgeRetrievalContractError("Physical collection name is invalid.")
    build_number = int(match.group(2))
    if build_number < 1:
        raise KnowledgeRetrievalContractError("Physical collection name is invalid.")
    return match.group(1), build_number


def derive_qdrant_point_id(chunk_uid: object) -> str:
    """Map a full Chunk SHA-256 UID to the fixed network-order UUIDv8."""

    digest = _validated_sha256(chunk_uid)
    raw = bytes.fromhex(digest)
    point = bytearray(raw[:16])
    point[6] = (point[6] & 0x0F) | 0x80
    point[8] = (point[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(point)))


PointIdMapper: TypeAlias = Callable[[str], str]


class QdrantPointIdentity(_FrozenStrictContract):
    point_id: ExactString
    chunk_uid: StrictSha256
    project_uid: ExactString

    @field_validator("point_id", mode="before")
    @classmethod
    def validate_point_id(cls, value: object) -> str:
        return _validated_uuid8(value)

    @field_validator("project_uid", mode="before")
    @classmethod
    def validate_project_uid(cls, value: object) -> str:
        return _validated_uuid7(value)


def build_qdrant_point_identity(
    *,
    chunk_uid: object,
    project_uid: object,
    point_id_mapper: PointIdMapper | None = None,
) -> QdrantPointIdentity:
    validated_chunk_uid = _validated_sha256(chunk_uid)
    validated_project_uid = _validated_uuid7(project_uid)
    mapper = derive_qdrant_point_id if point_id_mapper is None else point_id_mapper
    if not callable(mapper):
        raise KnowledgeRetrievalContractError("Point ID mapper is invalid.")
    try:
        mapped = mapper(validated_chunk_uid)
    except Exception:
        raise KnowledgeRetrievalContractError("Point ID mapper failed.") from None
    return QdrantPointIdentity(
        point_id=_validated_uuid8(mapped),
        chunk_uid=validated_chunk_uid,
        project_uid=validated_project_uid,
    )


def ensure_point_identity_match(
    *,
    expected: QdrantPointIdentity,
    observed: QdrantPointIdentity | None,
) -> bool:
    """Return false for missing; raise permanent collision for any mismatch."""

    if type(expected) is not QdrantPointIdentity:
        raise KnowledgeRetrievalContractError("Expected point identity is invalid.")
    if observed is None:
        return False
    if type(observed) is not QdrantPointIdentity:
        raise KnowledgeRetrievalContractError("Observed point identity is invalid.")
    if (
        observed.point_id != expected.point_id
        or observed.chunk_uid != expected.chunk_uid
        or observed.project_uid != expected.project_uid
    ):
        raise PointIdentityCollisionError()
    return True


def canonical_acl_identifier(
    *,
    project_uid: object,
    principal_type: object,
    canonical_identifier: object,
) -> tuple[str, ACLPrincipalType, str]:
    project = _validated_uuid7(project_uid)
    parsed_type = ACLPrincipalType.parse(principal_type)
    exact = _require_exact_string(canonical_identifier)

    if parsed_type is ACLPrincipalType.PROJECT:
        if exact != project:
            raise KnowledgeRetrievalContractError(
                "Project principal identifier is invalid."
            )
        return project, parsed_type, project
    if parsed_type is ACLPrincipalType.EVERYONE:
        if exact != "*":
            raise KnowledgeRetrievalContractError(
                "Everyone principal identifier is invalid."
            )
        return project, parsed_type, exact

    if any(unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in exact):
        raise KnowledgeRetrievalContractError("ACL principal identifier is invalid.")
    normalized = unicodedata.normalize("NFC", exact.strip())
    if (
        not normalized
        or len(normalized.encode("utf-8")) > 512
        or any(
            unicodedata.category(character) in {"Cc", "Cf", "Cs"}
            for character in normalized
        )
    ):
        raise KnowledgeRetrievalContractError("ACL principal identifier is invalid.")
    return project, parsed_type, normalized


def compute_acl_principal_sha256(
    *,
    project_uid: object,
    principal_type: object,
    canonical_identifier: object,
) -> str:
    project, parsed_type, identifier = canonical_acl_identifier(
        project_uid=project_uid,
        principal_type=principal_type,
        canonical_identifier=canonical_identifier,
    )
    material = (
        "testhub-acl-principal/1.0\n"
        + project
        + "\n"
        + parsed_type.value
        + "\n"
        + identifier
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _validated_hash_tuple(
    value: object,
    *,
    maximum: int,
    allow_empty: bool,
    message: str,
) -> tuple[str, ...]:
    if type(value) is not tuple or len(value) > maximum:
        raise KnowledgeRetrievalContractError(message)
    if not allow_empty and not value:
        raise KnowledgeRetrievalContractError(message)
    validated = tuple(_validated_sha256(item) for item in value)
    if validated != tuple(sorted(set(validated))):
        raise KnowledgeRetrievalContractError(message)
    return validated


class MandatoryACLFilter(_FrozenStrictContract):
    collection_compatibility_hash: StrictSha256
    project_uid: ExactString
    request_principal_hashes: tuple[StrictSha256, ...]

    @field_validator("project_uid", mode="before")
    @classmethod
    def validate_project_uid(cls, value: object) -> str:
        return _validated_uuid7(value)

    @field_validator("request_principal_hashes", mode="before")
    @classmethod
    def validate_request_principal_hashes(cls, value: object) -> tuple[str, ...]:
        return _validated_hash_tuple(
            value,
            maximum=MAX_REQUEST_PRINCIPAL_HASHES,
            allow_empty=False,
            message="Request principal hashes are invalid.",
        )

    @model_validator(mode="after")
    def validate_required_project_principals(self) -> Self:
        required = {
            compute_acl_principal_sha256(
                project_uid=self.project_uid,
                principal_type=ACLPrincipalType.PROJECT,
                canonical_identifier=self.project_uid,
            ),
            compute_acl_principal_sha256(
                project_uid=self.project_uid,
                principal_type=ACLPrincipalType.EVERYONE,
                canonical_identifier="*",
            ),
        }
        if not required.issubset(self.request_principal_hashes):
            raise KnowledgeRetrievalContractError(
                "Request principal hashes omit a mandatory principal."
            )
        return self

    def as_filter_payload(self) -> dict[str, object]:
        allow_hashes = list(self.request_principal_hashes)
        deny_hashes = list(self.request_principal_hashes)
        return {
            "must": [
                {"key": "record_kind", "match": {"value": "chunk"}},
                {
                    "key": "schema_version",
                    "match": {"value": POINT_PAYLOAD_SCHEMA_VERSION},
                },
                {
                    "key": "collection_compatibility_hash",
                    "match": {"value": self.collection_compatibility_hash},
                },
                {"key": "project_uid", "match": {"value": self.project_uid}},
                {"key": "artifact_status", "match": {"value": "active"}},
                {"key": "projection_state", "match": {"value": "ready"}},
                {"key": "is_current", "match": {"value": True}},
                {
                    "min_should": {
                        "conditions": [
                            {
                                "key": "acl_mode",
                                "match": {"value": "project"},
                            },
                            {
                                "must": [
                                    {
                                        "key": "acl_mode",
                                        "match": {
                                            "any": ["source_acl", "restricted"]
                                        },
                                    },
                                    {
                                        "key": "acl_allow_hashes",
                                        "match": {"any": allow_hashes},
                                    },
                                ],
                                "must_not": [
                                    {
                                        "key": "acl_deny_hashes",
                                        "match": {"any": deny_hashes},
                                    }
                                ],
                            },
                        ],
                        "min_count": 1,
                    }
                },
            ]
        }

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.as_filter_payload())

    @property
    def filter_hash(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


class QdrantPointPayloadBody(_FrozenStrictContract):
    """Exact final point payload excluding its self-authenticating digest."""

    schema_version: Annotated[
        Literal[POINT_PAYLOAD_SCHEMA_VERSION],
        BeforeValidator(_require_exact_string),
    ] = POINT_PAYLOAD_SCHEMA_VERSION
    record_kind: Annotated[
        Literal["chunk"],
        BeforeValidator(_require_exact_string),
    ] = "chunk"
    collection_compatibility_hash: StrictSha256
    point_id_version: Annotated[
        Literal[POINT_ID_VERSION],
        BeforeValidator(_require_exact_string),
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
    title: ExactString
    structural_path: ExactString
    text: ExactString
    language: ExactString | None
    derived: StrictBool
    source_text_sha256: StrictSha256
    search_text_sha256: StrictSha256
    remote_updated_at: ExactString | None
    is_current: StrictBool
    projection_state: ProjectionState
    acl_mode: ACLMode
    acl_hash: StrictSha256
    acl_allow_hashes: tuple[StrictSha256, ...]
    acl_deny_hashes: tuple[StrictSha256, ...]
    dense_input_version: Annotated[
        Literal["dense-document-v1"],
        BeforeValidator(_require_exact_string),
    ] = "dense-document-v1"
    dense_model_fingerprint: StrictSha256
    dense_vector_sha256: StrictSha256
    sparse_encoder_version: Annotated[
        Literal["lexical-v1"],
        BeforeValidator(_require_exact_string),
    ] = "lexical-v1"
    idf_snapshot_sha256: StrictSha256
    sparse_vector_sha256: StrictSha256

    @field_validator("project_uid", "source_uid", "artifact_uid", "revision_uid", mode="before")
    @classmethod
    def validate_uuid7_fields(cls, value: object) -> str:
        return _validated_uuid7(value)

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

    @field_validator("title", mode="before")
    @classmethod
    def validate_title(cls, value: object) -> str:
        exact = _require_exact_string(value)
        try:
            canonical = canonicalize_title(exact)
        except ValueError:
            raise KnowledgeRetrievalContractError("Point title is invalid.") from None
        if canonical != exact:
            raise KnowledgeRetrievalContractError("Point title is not canonical.")
        return exact

    @field_validator("structural_path", mode="before")
    @classmethod
    def validate_path(cls, value: object) -> str:
        try:
            return validate_structural_path(value)
        except ValueError:
            raise KnowledgeRetrievalContractError(
                "Point structural path is invalid."
            ) from None

    @field_validator("text", mode="before")
    @classmethod
    def validate_text(cls, value: object) -> str:
        exact = _require_exact_string(value)
        if (
            not exact
            or "\x00" in exact
            or len(exact.encode("utf-8")) > MAX_PARSED_BLOCK_TEXT_BYTES
        ):
            raise KnowledgeRetrievalContractError("Point text is invalid.")
        return exact

    @field_validator("language", mode="before")
    @classmethod
    def validate_language(cls, value: object) -> str | None:
        return None if value is None else _validated_language(value)

    @field_validator("remote_updated_at", mode="before")
    @classmethod
    def validate_remote_updated_at(cls, value: object) -> str | None:
        return None if value is None else _validated_remote_updated_at(value)

    @field_validator("acl_allow_hashes", "acl_deny_hashes", mode="before")
    @classmethod
    def validate_acl_hashes(cls, value: object) -> tuple[str, ...]:
        return _validated_hash_tuple(
            value,
            maximum=MAX_ACL_ENTRIES,
            allow_empty=True,
            message="Point ACL hashes are invalid.",
        )

    @model_validator(mode="after")
    def validate_payload_semantics(self) -> Self:
        if self.parent_chunk_uid == self.chunk_uid:
            raise KnowledgeRetrievalContractError(
                "Point parent Chunk UID cannot reference itself."
            )
        if self.acl_mode is ACLMode.PROJECT:
            if self.acl_allow_hashes or self.acl_deny_hashes:
                raise KnowledgeRetrievalContractError(
                    "Project ACL point cannot contain principal hashes."
                )
        elif not self.acl_allow_hashes:
            raise KnowledgeRetrievalContractError(
                "Restricted point ACL requires an allow hash."
            )
        if set(self.acl_allow_hashes).intersection(self.acl_deny_hashes):
            raise KnowledgeRetrievalContractError(
                "Point ACL allow and deny hashes must be disjoint."
            )
        canonical_json_bytes(
            self.model_dump(mode="json"),
            max_bytes=MAX_POINT_PAYLOAD_BYTES,
        )
        return self

    def projection_descriptor(self) -> dict[str, object]:
        descriptor = self.model_dump(
            mode="json",
            exclude={"point_projection_sha256"},
        )
        if type(descriptor) is not dict:
            raise KnowledgeRetrievalContractError(
                "Point projection descriptor is invalid."
            )
        return descriptor

    def projection_descriptor_bytes(self) -> bytes:
        return canonical_json_bytes(
            self.projection_descriptor(),
            max_bytes=MAX_POINT_PAYLOAD_BYTES,
        )

    @property
    def computed_point_projection_sha256(self) -> str:
        return canonical_sha256(
            self.projection_descriptor(),
            max_bytes=MAX_POINT_PAYLOAD_BYTES,
        )


class QdrantPointPayload(QdrantPointPayloadBody):
    point_projection_sha256: StrictSha256

    @model_validator(mode="after")
    def validate_projection_hash(self) -> Self:
        descriptor = self.model_dump(
            mode="json",
            exclude={"point_projection_sha256"},
        )
        if self.point_projection_sha256 != canonical_sha256(
            descriptor,
            max_bytes=MAX_POINT_PAYLOAD_BYTES,
        ):
            raise KnowledgeRetrievalContractError(
                "Point projection digest does not match."
            )
        return self

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(
            self.model_dump(mode="json"),
            max_bytes=MAX_POINT_PAYLOAD_BYTES,
        )

    @classmethod
    def from_body(cls, body: QdrantPointPayloadBody) -> QdrantPointPayload:
        if type(body) is not QdrantPointPayloadBody:
            raise KnowledgeRetrievalContractError("Point payload body is invalid.")
        values = body.model_dump(mode="python")
        return cls(
            **values,
            point_projection_sha256=body.computed_point_projection_sha256,
        )


__all__ = [
    "ACTIVE_COLLECTION_ALIAS",
    "ArtifactProjectionReason",
    "COLLECTION_COMPATIBILITY_SCHEMA_VERSION",
    "CollectionBuildState",
    "DenseInputKind",
    "DenseVectorCompatibility",
    "KnowledgeRetrievalContractError",
    "MAX_POINT_PAYLOAD_BYTES",
    "MAX_REQUEST_PRINCIPAL_HASHES",
    "MandatoryACLFilter",
    "PHYSICAL_COLLECTION_PATTERN",
    "POINT_ID_VERSION",
    "POINT_PAYLOAD_SCHEMA_VERSION",
    "PointIdMapper",
    "PointIdentityCollisionError",
    "ProjectionErrorCode",
    "ProjectionState",
    "QdrantCollectionCompatibility",
    "QdrantPointIdentity",
    "QdrantPointPayload",
    "QdrantPointPayloadBody",
    "RetrievalDegradedCode",
    "RetrievalStatus",
    "SHA256_PATTERN",
    "SparseVectorCompatibility",
    "VectorModality",
    "VectorStorageCompatibility",
    "build_physical_collection_name",
    "build_qdrant_point_identity",
    "canonical_acl_identifier",
    "compute_acl_principal_sha256",
    "derive_qdrant_point_id",
    "ensure_point_identity_match",
    "parse_physical_collection_name",
]
