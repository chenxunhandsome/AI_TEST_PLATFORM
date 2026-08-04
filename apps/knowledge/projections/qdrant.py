"""Deterministic Qdrant projection handlers for WP-202 action 7.

The module defines a provider-neutral write port, an in-memory fake, explicit
Outbox handlers, and transactional producer helpers.  It deliberately creates
no client, registry, task, thread, socket, feature flag, or import-time side
effect.  A future SDK adapter can implement the narrow port after the action 7
fake contract has been accepted.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import re
import struct
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone as datetime_timezone
from enum import Enum
from typing import Final, Iterable, Protocol, runtime_checkable

from django.db import connections, router, transaction
from django.utils import timezone

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.contracts import (
    ACLEffect,
    ArtifactStatus,
    RevisionStatus,
    canonical_json_bytes,
    compute_chunk_set_hash,
)
from apps.knowledge.embeddings.contracts import (
    DENSE_DOCUMENT_INPUT_VERSION,
    DenseEmbeddingConfig,
    DenseEmbeddingError,
    DenseEmbeddingRequest,
    DenseEmbeddingResult,
    DenseErrorCode,
    DenseVector,
    build_dense_document_input,
    ensure_result_matches_request,
)
from apps.knowledge.models import (
    ArtifactRevision,
    KnowledgeArtifact,
    KnowledgeChunk,
    ProjectionOutboxEvent,
    ProjectionTarget,
)
from apps.knowledge.model_support import validate_acl_snapshot
from apps.knowledge.projections.dispatcher import (
    PermanentProjectionError,
    RetryableProjectionError,
)
from apps.knowledge.projections.outbox import enqueue_projection_event
from apps.knowledge.projections.registry import (
    ProjectionEventEnvelope,
    ProjectionHandlerRegistry,
)
from apps.knowledge.retrieval.contracts import (
    ArtifactProjectionReason,
    PointIdentityCollisionError,
    ProjectionErrorCode,
    ProjectionState,
    QdrantCollectionCompatibility,
    QdrantPointIdentity,
    QdrantPointPayload,
    QdrantPointPayloadBody,
    build_qdrant_point_identity,
    ensure_point_identity_match,
)
from apps.knowledge.retrieval.lexical import (
    LexicalContractError,
    LexicalIDFSnapshot,
    LexicalV1Encoder,
    SparseVectorPrimitive,
)
from apps.projects.models import Project


REVISION_PROJECTION_EVENT_TYPE: Final = "knowledge.revision_chunks_ready"
REVISION_PROJECTION_SCHEMA_VERSION: Final = (
    "knowledge-revision-chunks-ready/1.0"
)
REVISION_PROJECTION_AGGREGATE_TYPE: Final = "knowledge_revision"

ARTIFACT_PROJECTION_EVENT_TYPE: Final = "knowledge.artifact_projection_changed"
ARTIFACT_PROJECTION_SCHEMA_VERSION: Final = (
    "knowledge-artifact-projection-changed/1.0"
)
ARTIFACT_PROJECTION_AGGREGATE_TYPE: Final = "knowledge_artifact"

POINT_DELETE_EVENT_TYPE: Final = "knowledge.qdrant_points_delete"
POINT_DELETE_SCHEMA_VERSION: Final = "knowledge-qdrant-points-delete/1.0"
POINT_DELETE_AGGREGATE_TYPE: Final = "knowledge_qdrant_deletion_batch"

PROJECTION_BATCH_SIZE: Final = 64
DENSE_PROJECTION_SUB_BATCH_SIZE: Final = 16
POINT_DELETE_BATCH_SIZE: Final = 256

_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_REVISION_PAYLOAD_KEYS: Final = frozenset(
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
    }
)
_ARTIFACT_PAYLOAD_KEYS: Final = frozenset(
    {
        "project_uid",
        "artifact_uid",
        "current_revision_uid",
        "artifact_status",
        "acl_hash",
        "reason",
    }
)
_DELETE_PAYLOAD_KEYS: Final = frozenset(
    {"project_uid", "deletion_batch_uid", "chunk_uids"}
)
_RETRYABLE_CODES: Final = frozenset(
    {
        ProjectionErrorCode.EMBEDDING_UNAVAILABLE,
        ProjectionErrorCode.EMBEDDING_TIMEOUT,
        ProjectionErrorCode.QDRANT_UNAVAILABLE,
        ProjectionErrorCode.QDRANT_TIMEOUT,
        ProjectionErrorCode.SOURCE_CHANGED,
    }
)


class QdrantProjectionConfigurationError(RuntimeError):
    """Safe construction failure for an incompatible injected component."""

    def __init__(self) -> None:
        super().__init__(ProjectionErrorCode.CONFIGURATION_INVALID.value)


class QdrantProjectionPortError(RuntimeError):
    """Provider-neutral fake/write-port failure carrying one closed code."""

    def __init__(self, code: ProjectionErrorCode | str) -> None:
        parsed = ProjectionErrorCode.parse(code)
        if parsed not in {
            ProjectionErrorCode.CONFIGURATION_INVALID,
            ProjectionErrorCode.QDRANT_UNAVAILABLE,
            ProjectionErrorCode.QDRANT_TIMEOUT,
            ProjectionErrorCode.RESPONSE_INVALID,
            ProjectionErrorCode.VERIFICATION_FAILED,
        }:
            raise ValueError("Qdrant projection port error code is invalid.")
        self.code = parsed
        super().__init__(parsed.value)


class _ProjectionFailure(RuntimeError):
    """Internal closed failure translated to the existing dispatcher types."""

    def __init__(
        self,
        code: ProjectionErrorCode | str,
        *,
        cause: BaseException | None = None,
    ) -> None:
        self.code = ProjectionErrorCode.parse(code)
        self.cause = cause
        super().__init__(self.code.value)


@dataclass(frozen=True, slots=True)
class QdrantProjectionPoint:
    """One fully typed point used by the fake projection boundary."""

    identity: QdrantPointIdentity
    payload: QdrantPointPayload
    dense_vector: DenseVector
    sparse_vector: SparseVectorPrimitive

    def __post_init__(self) -> None:
        if (
            type(self.identity) is not QdrantPointIdentity
            or type(self.payload) is not QdrantPointPayload
            or type(self.dense_vector) is not DenseVector
            or type(self.sparse_vector) is not SparseVectorPrimitive
            or self.identity.chunk_uid != self.payload.chunk_uid
            or self.identity.project_uid != self.payload.project_uid
            or self.dense_vector.vector_sha256
            != self.payload.dense_vector_sha256
            or compute_sparse_vector_sha256(self.sparse_vector)
            != self.payload.sparse_vector_sha256
        ):
            raise ValueError("Qdrant projection point is invalid.")


@runtime_checkable
class QdrantProjectionWritePort(Protocol):
    """Exact-ID-only Qdrant surface required by action 7 handlers."""

    def retrieve(
        self,
        point_ids: tuple[str, ...],
    ) -> tuple[QdrantProjectionPoint | None, ...]:
        ...

    def upsert(
        self,
        points: tuple[QdrantProjectionPoint, ...],
        *,
        wait: bool,
    ) -> None:
        ...

    def set_payload(
        self,
        points: tuple[QdrantProjectionPoint, ...],
        *,
        wait: bool,
    ) -> None:
        ...

    def delete_exact(self, point_ids: tuple[str, ...], *, wait: bool) -> None:
        ...

    def scan_project(self, project_uid: str) -> tuple[QdrantProjectionPoint, ...]:
        ...

    def active_compatibility_hash(self) -> str | None:
        ...


@dataclass(frozen=True, slots=True)
class FakeQdrantCall:
    operation: str
    point_count: int
    wait: bool | None


@dataclass(frozen=True, slots=True)
class _FakeFailure:
    operation: str
    code: ProjectionErrorCode
    after_effect: bool


class DeterministicFakeQdrantProjectionPort:
    """In-memory exact-point fake with deterministic failure injection."""

    def __init__(self, *, compatibility_hash: str | None) -> None:
        if compatibility_hash is not None and (
            type(compatibility_hash) is not str
            or _SHA256_RE.fullmatch(compatibility_hash) is None
        ):
            raise QdrantProjectionConfigurationError()
        self._compatibility_hash = compatibility_hash
        self._points: dict[str, QdrantProjectionPoint] = {}
        self._failures: list[_FakeFailure] = []
        self.calls: list[FakeQdrantCall] = []

    def queue_failure(
        self,
        *,
        operation: str,
        code: ProjectionErrorCode | str,
        after_effect: bool = False,
    ) -> None:
        if type(operation) is not str or operation not in {
            "retrieve",
            "upsert",
            "set_payload",
            "delete_exact",
            "scan_project",
            "active_compatibility_hash",
        }:
            raise ValueError("Fake Qdrant operation is invalid.")
        parsed = ProjectionErrorCode.parse(code)
        QdrantProjectionPortError(parsed)
        if type(after_effect) is not bool:
            raise ValueError("Fake Qdrant failure phase is invalid.")
        self._failures.append(
            _FakeFailure(
                operation=operation,
                code=parsed,
                after_effect=after_effect,
            )
        )

    def _pop_failure(
        self,
        operation: str,
        *,
        after_effect: bool,
    ) -> None:
        if not self._failures:
            return
        failure = self._failures[0]
        if failure.operation == operation and failure.after_effect is after_effect:
            self._failures.pop(0)
            raise QdrantProjectionPortError(failure.code)

    @staticmethod
    def _validated_ids(point_ids: object) -> tuple[str, ...]:
        if type(point_ids) is not tuple or any(
            type(item) is not str for item in point_ids
        ):
            raise QdrantProjectionPortError(ProjectionErrorCode.RESPONSE_INVALID)
        if len(point_ids) != len(set(point_ids)):
            raise QdrantProjectionPortError(ProjectionErrorCode.RESPONSE_INVALID)
        return point_ids

    def retrieve(
        self,
        point_ids: tuple[str, ...],
    ) -> tuple[QdrantProjectionPoint | None, ...]:
        exact = self._validated_ids(point_ids)
        self.calls.append(FakeQdrantCall("retrieve", len(exact), None))
        self._pop_failure("retrieve", after_effect=False)
        result = tuple(self._points.get(point_id) for point_id in exact)
        self._pop_failure("retrieve", after_effect=True)
        return result

    @staticmethod
    def _validated_points(
        points: object,
    ) -> tuple[QdrantProjectionPoint, ...]:
        if (
            type(points) is not tuple
            or not points
            or any(type(item) is not QdrantProjectionPoint for item in points)
        ):
            raise QdrantProjectionPortError(ProjectionErrorCode.RESPONSE_INVALID)
        ids = tuple(item.identity.point_id for item in points)
        if len(ids) != len(set(ids)):
            raise QdrantProjectionPortError(ProjectionErrorCode.RESPONSE_INVALID)
        return points

    @staticmethod
    def _require_wait(wait: object) -> None:
        if type(wait) is not bool or wait is not True:
            raise QdrantProjectionPortError(
                ProjectionErrorCode.CONFIGURATION_INVALID
            )

    def upsert(
        self,
        points: tuple[QdrantProjectionPoint, ...],
        *,
        wait: bool,
    ) -> None:
        exact = self._validated_points(points)
        self._require_wait(wait)
        self.calls.append(FakeQdrantCall("upsert", len(exact), wait))
        self._pop_failure("upsert", after_effect=False)
        for point in exact:
            self._points[point.identity.point_id] = point
        self._pop_failure("upsert", after_effect=True)

    def set_payload(
        self,
        points: tuple[QdrantProjectionPoint, ...],
        *,
        wait: bool,
    ) -> None:
        exact = self._validated_points(points)
        self._require_wait(wait)
        self.calls.append(FakeQdrantCall("set_payload", len(exact), wait))
        self._pop_failure("set_payload", after_effect=False)
        for point in exact:
            previous = self._points.get(point.identity.point_id)
            if (
                previous is None
                or previous.identity != point.identity
                or previous.dense_vector != point.dense_vector
                or previous.sparse_vector != point.sparse_vector
            ):
                raise QdrantProjectionPortError(
                    ProjectionErrorCode.VERIFICATION_FAILED
                )
            self._points[point.identity.point_id] = point
        self._pop_failure("set_payload", after_effect=True)

    def delete_exact(self, point_ids: tuple[str, ...], *, wait: bool) -> None:
        exact = self._validated_ids(point_ids)
        if not exact:
            raise QdrantProjectionPortError(ProjectionErrorCode.RESPONSE_INVALID)
        self._require_wait(wait)
        self.calls.append(FakeQdrantCall("delete_exact", len(exact), wait))
        self._pop_failure("delete_exact", after_effect=False)
        for point_id in exact:
            self._points.pop(point_id, None)
        self._pop_failure("delete_exact", after_effect=True)

    def scan_project(self, project_uid: str) -> tuple[QdrantProjectionPoint, ...]:
        if type(project_uid) is not str:
            raise QdrantProjectionPortError(ProjectionErrorCode.RESPONSE_INVALID)
        self.calls.append(FakeQdrantCall("scan_project", 0, None))
        self._pop_failure("scan_project", after_effect=False)
        points = tuple(
            sorted(
                (
                    point
                    for point in self._points.values()
                    if point.identity.project_uid == project_uid
                ),
                key=lambda item: item.identity.point_id,
            )
        )
        self._pop_failure("scan_project", after_effect=True)
        return points

    def active_compatibility_hash(self) -> str | None:
        self.calls.append(
            FakeQdrantCall("active_compatibility_hash", 0, None)
        )
        self._pop_failure("active_compatibility_hash", after_effect=False)
        result = self._compatibility_hash
        self._pop_failure("active_compatibility_hash", after_effect=True)
        return result

    def seed(self, point: QdrantProjectionPoint) -> None:
        if type(point) is not QdrantProjectionPoint:
            raise ValueError("Fake Qdrant seed point is invalid.")
        self._points[point.identity.point_id] = point

    def set_active_compatibility_hash(self, value: str | None) -> None:
        if value is not None and (
            type(value) is not str or _SHA256_RE.fullmatch(value) is None
        ):
            raise ValueError("Fake Qdrant compatibility hash is invalid.")
        self._compatibility_hash = value

    @property
    def point_count(self) -> int:
        return len(self._points)

    @property
    def points(self) -> tuple[QdrantProjectionPoint, ...]:
        return tuple(self._points[key] for key in sorted(self._points))

    def __repr__(self) -> str:
        return f"DeterministicFakeQdrantProjectionPort(points={len(self._points)})"


@dataclass(frozen=True, slots=True)
class _ACLState:
    mode: str
    digest: str
    allow_hashes: tuple[str, ...]
    deny_hashes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ChunkState:
    uid: str
    ordinal: int
    parent_uid: str | None
    chunk_kind: str
    structural_path: str
    text: str
    source_text_hash: str
    search_text_hash: str
    token_count: int
    language: str | None
    derived: bool


@dataclass(frozen=True, slots=True)
class _RevisionState:
    project_uid: str
    source_uid: str
    source_type: str
    artifact_uid: str
    artifact_kind: str
    artifact_title: str
    artifact_status: str
    current_revision_uid: str | None
    acl: _ACLState
    revision_uid: str
    revision_number: int
    revision_status: str
    raw_content_hash: str
    processing_profile_hash: str
    processing_profile: dict[str, object]
    chunk_set_hash: str
    chunk_count: int
    remote_updated_at: str | None
    parser_name: str
    parser_version: str
    normalizer_version: str
    chunker_version: str
    tokenizer_name: str
    tokenizer_version: str
    chunks: tuple[_ChunkState, ...]


@dataclass(frozen=True, slots=True)
class _ArtifactState:
    project_uid: str
    artifact_uid: str
    artifact_status: str
    current_revision_uid: str | None
    acl: _ACLState
    point_identities: tuple[tuple[str, str, QdrantPointIdentity], ...]


def compute_sparse_vector_sha256(vector: SparseVectorPrimitive) -> str:
    """Hash sparse indices and exact little-endian binary32 weights."""

    if type(vector) is not SparseVectorPrimitive:
        raise ValueError("Sparse vector is invalid.")
    material = bytearray(b"lexical-sparse-vector/1.0\x00")
    material.extend(len(vector.indices).to_bytes(8, "big"))
    for index, value in zip(vector.indices, vector.values, strict=True):
        material.extend(index.to_bytes(4, "big"))
        material.extend(struct.pack("<f", value))
    return hashlib.sha256(bytes(material)).hexdigest()


def _chunks(values: tuple[object, ...], size: int) -> Iterable[tuple[object, ...]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _safe_digest(error: BaseException) -> str:
    existing = getattr(error, "digest", None)
    if type(existing) is str and _SHA256_RE.fullmatch(existing) is not None:
        return existing
    try:
        text = str(error)
    except Exception:
        text = ""
    error_type = type(error)
    material = (
        f"{error_type.__module__}.{error_type.__qualname__}\x00{text}"
    ).encode("utf-8", errors="replace")
    return hashlib.sha256(material).hexdigest()


def _utc_rfc3339(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_STATE_INVALID)
    converted = value.astimezone(datetime_timezone.utc)
    return converted.isoformat().replace("+00:00", "Z")


def _acl_state(artifact: KnowledgeArtifact) -> _ACLState:
    try:
        payload, digest, mode = validate_acl_snapshot(
            copy.deepcopy(artifact.acl_snapshot)
        )
    except Exception as error:
        raise _ProjectionFailure(
            ProjectionErrorCode.SOURCE_STATE_INVALID,
            cause=error,
        ) from error
    if digest != artifact.acl_hash:
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
    allow_hashes = tuple(
        sorted(
            item["principal_sha256"]
            for item in payload["entries"]
            if item["effect"] == ACLEffect.ALLOW.value
        )
    )
    deny_hashes = tuple(
        sorted(
            item["principal_sha256"]
            for item in payload["entries"]
            if item["effect"] == ACLEffect.DENY.value
        )
    )
    return _ACLState(
        mode=mode,
        digest=digest,
        allow_hashes=allow_hashes,
        deny_hashes=deny_hashes,
    )


def _chunk_state(chunk: KnowledgeChunk) -> _ChunkState:
    attributes = chunk.attributes
    if type(attributes) is not dict:
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_STATE_INVALID)
    language = attributes.get("language")
    if language is not None and type(language) is not str:
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_STATE_INVALID)
    return _ChunkState(
        uid=str(chunk.uid),
        ordinal=chunk.ordinal,
        parent_uid=None if chunk.parent_id is None else str(chunk.parent_id),
        chunk_kind=chunk.chunk_kind,
        structural_path=chunk.structural_path,
        text=chunk.text,
        source_text_hash=chunk.source_text_hash,
        search_text_hash=chunk.search_text_hash,
        token_count=chunk.token_count,
        language=language,
        derived=chunk.derived,
    )


def _require_complete_chunks(
    revision: ArtifactRevision,
    chunks: tuple[KnowledgeChunk, ...],
) -> tuple[_ChunkState, ...]:
    if (
        revision.chunk_count is None
        or revision.chunk_set_hash is None
        or revision.chunk_count < 1
        or len(chunks) != revision.chunk_count
    ):
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
    ordered = tuple(sorted(chunks, key=lambda item: (item.ordinal, item.uid)))
    if tuple(item.ordinal for item in ordered) != tuple(range(len(ordered))):
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
    if any(
        item.revision_id != revision.uid
        or item.project_id != revision.project_id
        for item in ordered
    ):
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
    computed = compute_chunk_set_hash(
        revision_uid=str(revision.uid),
        chunk_uids=tuple(str(item.uid) for item in ordered),
    )
    if computed != revision.chunk_set_hash:
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
    return tuple(_chunk_state(item) for item in ordered)


def _revision_state(
    artifact: KnowledgeArtifact,
    revision: ArtifactRevision,
    chunks: tuple[KnowledgeChunk, ...],
) -> _RevisionState:
    required_strings = (
        revision.parser_name,
        revision.parser_version,
        revision.normalizer_version,
        revision.chunker_version,
        revision.tokenizer_name,
        revision.tokenizer_version,
        revision.chunk_set_hash,
    )
    if any(type(item) is not str or not item for item in required_strings):
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_STATE_INVALID)
    if artifact.project_id != revision.project_id:
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_STATE_INVALID)
    source = artifact.source
    if source.project_id != artifact.project_id:
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_STATE_INVALID)
    return _RevisionState(
        project_uid=str(artifact.project.uid),
        source_uid=str(source.uid),
        source_type=source.source_type,
        artifact_uid=str(artifact.uid),
        artifact_kind=artifact.artifact_kind,
        artifact_title=artifact.title,
        artifact_status=artifact.status,
        current_revision_uid=(
            None
            if artifact.current_revision_id is None
            else str(artifact.current_revision_id)
        ),
        acl=_acl_state(artifact),
        revision_uid=str(revision.uid),
        revision_number=revision.revision_number,
        revision_status=revision.status,
        raw_content_hash=revision.raw_content_hash,
        processing_profile_hash=revision.processing_profile_hash,
        processing_profile=copy.deepcopy(revision.processing_profile),
        chunk_set_hash=str(revision.chunk_set_hash),
        chunk_count=int(revision.chunk_count),
        remote_updated_at=_utc_rfc3339(revision.remote_updated_at),
        parser_name=str(revision.parser_name),
        parser_version=str(revision.parser_version),
        normalizer_version=str(revision.normalizer_version),
        chunker_version=str(revision.chunker_version),
        tokenizer_name=str(revision.tokenizer_name),
        tokenizer_version=str(revision.tokenizer_version),
        chunks=_require_complete_chunks(revision, chunks),
    )


def _validate_event_base(
    event: ProjectionEventEnvelope,
    *,
    aggregate_type: str,
    event_type: str,
    schema_version: str,
) -> dict[str, object]:
    if (
        type(event) is not ProjectionEventEnvelope
        or event.target != ProjectionTarget.QDRANT
        or event.aggregate_type != aggregate_type
        or event.event_type != event_type
        or event.schema_version != schema_version
        or type(event.payload) is not dict
    ):
        raise _ProjectionFailure(ProjectionErrorCode.INPUT_INVALID)
    return event.payload


def _validate_revision_event(
    event: ProjectionEventEnvelope,
    state: _RevisionState,
) -> None:
    payload = _validate_event_base(
        event,
        aggregate_type=REVISION_PROJECTION_AGGREGATE_TYPE,
        event_type=REVISION_PROJECTION_EVENT_TYPE,
        schema_version=REVISION_PROJECTION_SCHEMA_VERSION,
    )
    expected = {
        "project_uid": state.project_uid,
        "artifact_uid": state.artifact_uid,
        "revision_uid": state.revision_uid,
        "raw_content_hash": state.raw_content_hash,
        "processing_profile_hash": state.processing_profile_hash,
        "chunk_set_hash": state.chunk_set_hash,
        "chunk_count": state.chunk_count,
        "parser_name": state.parser_name,
        "parser_version": state.parser_version,
        "normalizer_version": state.normalizer_version,
        "chunker_version": state.chunker_version,
        "tokenizer_name": state.tokenizer_name,
        "tokenizer_version": state.tokenizer_version,
        "dlp_policy_version": state.processing_profile.get(
            "dlp_policy_version"
        ),
    }
    if (
        frozenset(payload) != _REVISION_PAYLOAD_KEYS
        or event.project_uid != uuid.UUID(state.project_uid)
        or event.aggregate_uid != uuid.UUID(state.revision_uid)
        or payload != expected
    ):
        raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)


def _allows_degraded_reentry(
    event: ProjectionEventEnvelope,
    *,
    database: str,
) -> bool:
    row = (
        ProjectionOutboxEvent.objects.using(database)
        .filter(uid=event.uid)
        .values("requeue_count", "cursor_id", "sequence")
        .first()
    )
    if row is None or row["cursor_id"] != event.cursor_id:
        return False
    if row["requeue_count"] > 0:
        return True
    return ProjectionOutboxEvent.objects.using(database).filter(
        cursor_id=event.cursor_id,
        sequence__lt=row["sequence"],
        event_type=REVISION_PROJECTION_EVENT_TYPE,
        schema_version=REVISION_PROJECTION_SCHEMA_VERSION,
    ).exists()


def _port_is_valid(port: object) -> bool:
    return all(
        callable(getattr(port, name, None))
        for name in (
            "retrieve",
            "upsert",
            "set_payload",
            "delete_exact",
            "scan_project",
            "active_compatibility_hash",
        )
    )


class _QdrantHandlerBase:
    def __init__(
        self,
        *,
        qdrant: QdrantProjectionWritePort,
        point_id_mapper=None,
        using: str | None = None,
    ) -> None:
        if not _port_is_valid(qdrant):
            raise QdrantProjectionConfigurationError()
        if point_id_mapper is not None and not callable(point_id_mapper):
            raise QdrantProjectionConfigurationError()
        self.qdrant = qdrant
        self.point_id_mapper = point_id_mapper
        self.database = using or router.db_for_write(ArtifactRevision)

    def _outside_transaction(self) -> None:
        if connections[self.database].in_atomic_block:
            raise _ProjectionFailure(
                ProjectionErrorCode.CONFIGURATION_INVALID
            )

    def _identity(self, *, chunk_uid: str, project_uid: str) -> QdrantPointIdentity:
        try:
            return build_qdrant_point_identity(
                chunk_uid=chunk_uid,
                project_uid=project_uid,
                point_id_mapper=self.point_id_mapper,
            )
        except Exception as error:
            raise _ProjectionFailure(
                ProjectionErrorCode.INPUT_INVALID,
                cause=error,
            ) from error

    @staticmethod
    def _port_failure(error: BaseException) -> _ProjectionFailure:
        if isinstance(error, QdrantProjectionPortError):
            return _ProjectionFailure(error.code, cause=error)
        return _ProjectionFailure(
            ProjectionErrorCode.QDRANT_UNAVAILABLE,
            cause=error,
        )

    def _retrieve(
        self,
        identities: tuple[QdrantPointIdentity, ...],
    ) -> tuple[QdrantProjectionPoint | None, ...]:
        self._outside_transaction()
        ids = tuple(item.point_id for item in identities)
        try:
            values = self.qdrant.retrieve(ids)
        except Exception as error:
            raise self._port_failure(error) from error
        if (
            type(values) is not tuple
            or len(values) != len(identities)
            or any(
                value is not None and type(value) is not QdrantProjectionPoint
                for value in values
            )
        ):
            raise _ProjectionFailure(ProjectionErrorCode.RESPONSE_INVALID)
        for expected, observed in zip(identities, values, strict=True):
            if observed is None:
                continue
            try:
                ensure_point_identity_match(
                    expected=expected,
                    observed=observed.identity,
                )
            except PointIdentityCollisionError as error:
                raise _ProjectionFailure(
                    ProjectionErrorCode.POINT_ID_COLLISION,
                    cause=error,
                ) from error
            except Exception as error:
                raise _ProjectionFailure(
                    ProjectionErrorCode.RESPONSE_INVALID,
                    cause=error,
                ) from error
        return values

    @staticmethod
    def _points_equal(
        actual: QdrantProjectionPoint | None,
        expected: QdrantProjectionPoint,
    ) -> bool:
        return actual == expected

    def _verify_exact(self, points: tuple[QdrantProjectionPoint, ...]) -> bool:
        observed = self._retrieve(tuple(item.identity for item in points))
        return all(
            self._points_equal(actual, expected)
            for actual, expected in zip(observed, points, strict=True)
        )

    def _upsert_verified(self, points: tuple[QdrantProjectionPoint, ...]) -> None:
        self._outside_transaction()
        try:
            self.qdrant.upsert(points, wait=True)
        except Exception as error:
            failure = self._port_failure(error)
            if failure.code not in {
                ProjectionErrorCode.QDRANT_TIMEOUT,
                ProjectionErrorCode.QDRANT_UNAVAILABLE,
            } or not self._verify_exact(points):
                raise failure from error
        if not self._verify_exact(points):
            raise _ProjectionFailure(ProjectionErrorCode.VERIFICATION_FAILED)

    def _set_payload_verified(
        self,
        points: tuple[QdrantProjectionPoint, ...],
    ) -> None:
        if not points:
            return
        self._outside_transaction()
        try:
            self.qdrant.set_payload(points, wait=True)
        except Exception as error:
            failure = self._port_failure(error)
            if failure.code not in {
                ProjectionErrorCode.QDRANT_TIMEOUT,
                ProjectionErrorCode.QDRANT_UNAVAILABLE,
            } or not self._verify_exact(points):
                raise failure from error
        if not self._verify_exact(points):
            raise _ProjectionFailure(ProjectionErrorCode.VERIFICATION_FAILED)

    @staticmethod
    def _payload_replacement(
        point: QdrantProjectionPoint,
        **updates: object,
    ) -> QdrantProjectionPoint:
        values = point.payload.model_dump(
            mode="python",
            exclude={"point_projection_sha256"},
        )
        values.update(updates)
        try:
            body = QdrantPointPayloadBody(**values)
            payload = QdrantPointPayload.from_body(body)
        except Exception as error:
            raise _ProjectionFailure(
                ProjectionErrorCode.RESPONSE_INVALID,
                cause=error,
            ) from error
        return replace(point, payload=payload)

    def _raise_dispatcher_error(
        self,
        failure: _ProjectionFailure,
        *,
        event: ProjectionEventEnvelope,
        degrade_revision: bool,
    ) -> None:
        retryable = failure.code in _RETRYABLE_CODES
        terminal = not retryable
        if retryable and degrade_revision:
            maximum = (
                ProjectionOutboxEvent.objects.using(self.database)
                .filter(uid=event.uid)
                .values_list("max_attempts", flat=True)
                .first()
            )
            terminal = type(maximum) is int and event.attempt >= maximum
        if terminal and degrade_revision:
            self._mark_revision_degraded(
                event=event,
                code=failure.code,
                digest=_safe_digest(failure.cause or failure),
            )
        error_type = RetryableProjectionError if retryable else PermanentProjectionError
        raise error_type(
            failure.code.value,
            cause=failure.cause or failure,
        ) from failure

    def _mark_revision_degraded(
        self,
        *,
        event: ProjectionEventEnvelope,
        code: ProjectionErrorCode,
        digest: str,
    ) -> None:
        artifact_uid = (
            ArtifactRevision.objects.using(self.database)
            .filter(uid=event.aggregate_uid)
            .values_list("artifact_id", flat=True)
            .first()
        )
        if artifact_uid is None:
            return
        with transaction.atomic(using=self.database):
            artifact = (
                KnowledgeArtifact.objects.using(self.database)
                .select_for_update()
                .filter(
                    uid=artifact_uid,
                )
                .first()
            )
            if artifact is None or artifact.project.uid != event.project_uid:
                return
            revision = (
                ArtifactRevision.objects.using(self.database)
                .select_for_update()
                .filter(uid=event.aggregate_uid, artifact=artifact)
                .first()
            )
            if revision is None or revision.status not in {
                RevisionStatus.CHUNKS_READY.value,
                RevisionStatus.INDEXING.value,
            }:
                return
            revision.status = RevisionStatus.DEGRADED.value
            update_fields = ["status", "updated_at"]
            if revision.safe_error_code is None:
                revision.safe_error_code = code.value
                revision.safe_error_digest = digest
                update_fields.extend(("safe_error_code", "safe_error_digest"))
            revision.save(using=self.database, update_fields=update_fields)


class RevisionChunksReadyProjectionHandler(_QdrantHandlerBase):
    """Project one immutable Revision through staged, verified, final points."""

    def __init__(
        self,
        *,
        qdrant: QdrantProjectionWritePort,
        dense_embedder,
        lexical_encoder: LexicalV1Encoder,
        lexical_snapshot: LexicalIDFSnapshot,
        compatibility: QdrantCollectionCompatibility,
        point_id_mapper=None,
        using: str | None = None,
    ) -> None:
        super().__init__(
            qdrant=qdrant,
            point_id_mapper=point_id_mapper,
            using=using,
        )
        config = getattr(dense_embedder, "config", None)
        if (
            type(config) is not DenseEmbeddingConfig
            or not callable(getattr(dense_embedder, "embed", None))
            or type(lexical_encoder) is not LexicalV1Encoder
            or type(lexical_snapshot) is not LexicalIDFSnapshot
            or type(compatibility) is not QdrantCollectionCompatibility
            or config.model_fingerprint
            != compatibility.dense.model_fingerprint
            or lexical_snapshot.snapshot_sha256
            != compatibility.sparse.idf_snapshot_sha256
            or lexical_encoder.unicode_version
            != compatibility.sparse.unicode_version
        ):
            raise QdrantProjectionConfigurationError()
        self.dense_embedder = dense_embedder
        self.dense_config = config
        self.lexical_encoder = lexical_encoder
        self.lexical_snapshot = lexical_snapshot
        self.compatibility = compatibility

    def _locked_start(self, event: ProjectionEventEnvelope) -> _RevisionState:
        artifact_uid = (
            ArtifactRevision.objects.using(self.database)
            .filter(uid=event.aggregate_uid)
            .values_list("artifact_id", flat=True)
            .first()
        )
        if artifact_uid is None:
            raise _ProjectionFailure(ProjectionErrorCode.SOURCE_STATE_INVALID)
        with transaction.atomic(using=self.database):
            artifact = (
                KnowledgeArtifact.objects.using(self.database)
                .select_for_update()
                .filter(
                    uid=artifact_uid,
                )
                .first()
            )
            if artifact is None or artifact.project.uid != event.project_uid:
                raise _ProjectionFailure(
                    ProjectionErrorCode.SOURCE_STATE_INVALID
                )
            revision = (
                ArtifactRevision.objects.using(self.database)
                .select_for_update()
                .filter(uid=event.aggregate_uid, artifact=artifact)
                .first()
            )
            if revision is None:
                raise _ProjectionFailure(
                    ProjectionErrorCode.SOURCE_STATE_INVALID
                )
            chunks = tuple(
                KnowledgeChunk.objects.using(self.database)
                .filter(revision=revision)
                .order_by("ordinal", "uid")
            )
            state = _revision_state(artifact, revision, chunks)
            _validate_revision_event(event, state)
            if revision.status == RevisionStatus.DEGRADED.value:
                if not _allows_degraded_reentry(event, database=self.database):
                    raise _ProjectionFailure(
                        ProjectionErrorCode.SOURCE_STATE_INVALID
                    )
                previous = RevisionStatus.DEGRADED.value
            elif revision.status == RevisionStatus.CHUNKS_READY.value:
                previous = RevisionStatus.CHUNKS_READY.value
            elif revision.status in {
                RevisionStatus.INDEXING.value,
                RevisionStatus.READY.value,
            }:
                return state
            else:
                raise _ProjectionFailure(
                    ProjectionErrorCode.SOURCE_STATE_INVALID
                )
            changed = ArtifactRevision.objects.using(self.database).filter(
                uid=revision.uid,
                status=previous,
            ).update(
                status=RevisionStatus.INDEXING.value,
                updated_at=timezone.now(),
            )
            if changed != 1:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
            return replace(
                state,
                revision_status=RevisionStatus.INDEXING.value,
            )

    @staticmethod
    def _reusable(
        point: QdrantProjectionPoint | None,
        *,
        state: _RevisionState,
        chunk: _ChunkState,
        compatibility_hash: str,
        model_fingerprint: str,
        idf_snapshot_sha256: str,
    ) -> bool:
        if point is None:
            return False
        payload = point.payload.model_dump(mode="json")
        expected = {
            "collection_compatibility_hash": compatibility_hash,
            "project_uid": state.project_uid,
            "source_uid": state.source_uid,
            "artifact_uid": state.artifact_uid,
            "revision_uid": state.revision_uid,
            "chunk_uid": chunk.uid,
            "parent_chunk_uid": chunk.parent_uid,
            "source_type": state.source_type,
            "artifact_kind": state.artifact_kind,
            "artifact_status": state.artifact_status,
            "chunk_kind": chunk.chunk_kind,
            "revision_number": state.revision_number,
            "ordinal": chunk.ordinal,
            "title": state.artifact_title,
            "structural_path": chunk.structural_path,
            "text": chunk.text,
            "language": chunk.language,
            "derived": chunk.derived,
            "source_text_sha256": chunk.source_text_hash,
            "search_text_sha256": chunk.search_text_hash,
            "acl_mode": state.acl.mode,
            "acl_hash": state.acl.digest,
            "acl_allow_hashes": list(state.acl.allow_hashes),
            "acl_deny_hashes": list(state.acl.deny_hashes),
            "dense_input_version": DENSE_DOCUMENT_INPUT_VERSION,
            "dense_model_fingerprint": model_fingerprint,
            "sparse_encoder_version": "lexical-v1",
            "idf_snapshot_sha256": idf_snapshot_sha256,
        }
        if any(payload.get(key) != value for key, value in expected.items()):
            return False
        if payload.get("remote_updated_at") != state.remote_updated_at:
            return False
        if payload.get("projection_state") not in {
            ProjectionState.STAGED.value,
            ProjectionState.READY.value,
        }:
            return False
        return (
            point.dense_vector.vector_sha256
            == point.payload.dense_vector_sha256
            and compute_sparse_vector_sha256(point.sparse_vector)
            == point.payload.sparse_vector_sha256
        )

    def _embed(
        self,
        inputs: tuple[object, ...],
    ) -> DenseEmbeddingResult:
        try:
            request = DenseEmbeddingRequest.from_config(
                self.dense_config,
                inputs=inputs,
            )
            self._outside_transaction()
            result = asyncio.run(self.dense_embedder.embed(request))
            ensure_result_matches_request(result, request)
            return result
        except DenseEmbeddingError as error:
            mapping = {
                DenseErrorCode.UNAVAILABLE: ProjectionErrorCode.EMBEDDING_UNAVAILABLE,
                DenseErrorCode.RATE_LIMITED: ProjectionErrorCode.EMBEDDING_UNAVAILABLE,
                DenseErrorCode.INTERNAL_ERROR: ProjectionErrorCode.EMBEDDING_UNAVAILABLE,
                DenseErrorCode.TIMEOUT: ProjectionErrorCode.EMBEDDING_TIMEOUT,
                DenseErrorCode.CONFIGURATION_INVALID: ProjectionErrorCode.CONFIGURATION_INVALID,
                DenseErrorCode.INPUT_INVALID: ProjectionErrorCode.INPUT_INVALID,
                DenseErrorCode.INPUT_TOO_LARGE: ProjectionErrorCode.INPUT_TOO_LARGE,
                DenseErrorCode.MODEL_MISMATCH: ProjectionErrorCode.MODEL_MISMATCH,
                DenseErrorCode.RESPONSE_INVALID: ProjectionErrorCode.RESPONSE_INVALID,
                DenseErrorCode.DIMENSION_MISMATCH: ProjectionErrorCode.RESPONSE_INVALID,
                DenseErrorCode.NON_FINITE: ProjectionErrorCode.RESPONSE_INVALID,
            }
            raise _ProjectionFailure(mapping[error.code], cause=error) from error
        except _ProjectionFailure:
            raise
        except Exception as error:
            raise _ProjectionFailure(
                ProjectionErrorCode.RESPONSE_INVALID,
                cause=error,
            ) from error

    def _build_points(
        self,
        state: _RevisionState,
        chunks: tuple[_ChunkState, ...],
    ) -> tuple[QdrantProjectionPoint, ...]:
        dense_inputs = []
        lexical_inputs = []
        try:
            for chunk in chunks:
                dense_inputs.append(
                    build_dense_document_input(
                        title=state.artifact_title,
                        structural_path=chunk.structural_path,
                        text=chunk.text,
                    )
                )
                lexical_inputs.append(
                    self.lexical_encoder.build_document_input(
                        title=state.artifact_title,
                        structural_path=chunk.structural_path,
                        text=chunk.text,
                    )
                )
        except DenseEmbeddingError as error:
            mapping = {
                DenseErrorCode.INPUT_TOO_LARGE: ProjectionErrorCode.INPUT_TOO_LARGE,
                DenseErrorCode.INPUT_INVALID: ProjectionErrorCode.INPUT_INVALID,
            }
            raise _ProjectionFailure(
                mapping.get(error.code, ProjectionErrorCode.INPUT_INVALID),
                cause=error,
            ) from error
        except LexicalContractError as error:
            raise _ProjectionFailure(
                ProjectionErrorCode.INPUT_INVALID,
                cause=error,
            ) from error

        dense_vectors: list[DenseVector] = []
        sub_batch_size = min(
            DENSE_PROJECTION_SUB_BATCH_SIZE,
            self.dense_config.batch_size,
        )
        for batch in _chunks(tuple(dense_inputs), sub_batch_size):
            dense_vectors.extend(self._embed(batch).vectors)

        output = []
        for chunk, dense_vector, lexical_input in zip(
            chunks,
            dense_vectors,
            lexical_inputs,
            strict=True,
        ):
            try:
                sparse_result = self.lexical_encoder.encode_document(
                    lexical_input,
                    snapshot=self.lexical_snapshot,
                )
                sparse_hash = compute_sparse_vector_sha256(
                    sparse_result.vector
                )
                body = QdrantPointPayloadBody(
                    collection_compatibility_hash=(
                        self.compatibility.compatibility_hash
                    ),
                    project_uid=state.project_uid,
                    source_uid=state.source_uid,
                    artifact_uid=state.artifact_uid,
                    revision_uid=state.revision_uid,
                    chunk_uid=chunk.uid,
                    parent_chunk_uid=chunk.parent_uid,
                    source_type=state.source_type,
                    artifact_kind=state.artifact_kind,
                    artifact_status=state.artifact_status,
                    chunk_kind=chunk.chunk_kind,
                    revision_number=state.revision_number,
                    ordinal=chunk.ordinal,
                    title=state.artifact_title,
                    structural_path=chunk.structural_path,
                    text=chunk.text,
                    language=chunk.language,
                    derived=chunk.derived,
                    source_text_sha256=chunk.source_text_hash,
                    search_text_sha256=chunk.search_text_hash,
                    remote_updated_at=state.remote_updated_at,
                    is_current=False,
                    projection_state=ProjectionState.STAGED,
                    acl_mode=state.acl.mode,
                    acl_hash=state.acl.digest,
                    acl_allow_hashes=state.acl.allow_hashes,
                    acl_deny_hashes=state.acl.deny_hashes,
                    dense_model_fingerprint=(
                        self.dense_config.model_fingerprint
                    ),
                    dense_vector_sha256=dense_vector.vector_sha256,
                    idf_snapshot_sha256=(
                        self.lexical_snapshot.snapshot_sha256
                    ),
                    sparse_vector_sha256=sparse_hash,
                )
                output.append(
                    QdrantProjectionPoint(
                        identity=self._identity(
                            chunk_uid=chunk.uid,
                            project_uid=state.project_uid,
                        ),
                        payload=QdrantPointPayload.from_body(body),
                        dense_vector=dense_vector,
                        sparse_vector=sparse_result.vector,
                    )
                )
            except _ProjectionFailure:
                raise
            except LexicalContractError as error:
                raise _ProjectionFailure(
                    ProjectionErrorCode.LEXICAL_SNAPSHOT_INVALID,
                    cause=error,
                ) from error
            except Exception as error:
                raise _ProjectionFailure(
                    ProjectionErrorCode.RESPONSE_INVALID,
                    cause=error,
                ) from error
        return tuple(output)

    def _project_batches(self, state: _RevisionState) -> None:
        compatibility_hash = self.compatibility.compatibility_hash
        for untyped_batch in _chunks(state.chunks, PROJECTION_BATCH_SIZE):
            batch = tuple(untyped_batch)
            identities = tuple(
                self._identity(
                    chunk_uid=chunk.uid,
                    project_uid=state.project_uid,
                )
                for chunk in batch
            )
            observed = self._retrieve(identities)
            incomplete = tuple(
                chunk
                for chunk, point in zip(batch, observed, strict=True)
                if not self._reusable(
                    point,
                    state=state,
                    chunk=chunk,
                    compatibility_hash=compatibility_hash,
                    model_fingerprint=self.dense_config.model_fingerprint,
                    idf_snapshot_sha256=self.lexical_snapshot.snapshot_sha256,
                )
            )
            if not incomplete:
                continue
            points = self._build_points(state, incomplete)
            self._upsert_verified(points)

    def _latest_artifact_state(
        self,
        revision_uid: str,
    ) -> tuple[
        _RevisionState,
        tuple[tuple[str, str, QdrantPointIdentity], ...],
    ]:
        self._outside_transaction()
        revision = (
            ArtifactRevision.objects.using(self.database)
            .select_related("artifact__project", "artifact__source")
            .filter(uid=revision_uid)
            .first()
        )
        if revision is None:
            raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
        artifact = revision.artifact
        chunks = tuple(
            KnowledgeChunk.objects.using(self.database)
            .filter(revision=revision)
            .order_by("ordinal", "uid")
        )
        state = _revision_state(artifact, revision, chunks)
        all_chunks = tuple(
            KnowledgeChunk.objects.using(self.database)
            .filter(revision__artifact=artifact)
            .order_by("revision_id", "ordinal", "uid")
            .values_list("revision_id", "revision__status", "uid")
        )
        identities = tuple(
            (
                str(other_revision_uid),
                str(other_revision_status),
                self._identity(
                    chunk_uid=str(chunk_uid),
                    project_uid=state.project_uid,
                ),
            )
            for other_revision_uid, other_revision_status, chunk_uid in all_chunks
            if str(other_revision_uid) != revision_uid
        )
        return state, identities

    def _finalize_points(self, state: _RevisionState) -> None:
        identities = tuple(
            self._identity(
                chunk_uid=chunk.uid,
                project_uid=state.project_uid,
            )
            for chunk in state.chunks
        )
        for identity_batch in _chunks(identities, PROJECTION_BATCH_SIZE):
            exact_identities = tuple(identity_batch)
            observed = self._retrieve(exact_identities)
            if any(point is None for point in observed):
                raise _ProjectionFailure(
                    ProjectionErrorCode.VERIFICATION_FAILED
                )
            replacements = tuple(
                self._payload_replacement(
                    point,
                    projection_state=ProjectionState.READY,
                    is_current=(
                        state.artifact_status == ArtifactStatus.ACTIVE.value
                        and state.current_revision_uid == state.revision_uid
                    ),
                    artifact_status=state.artifact_status,
                    acl_mode=state.acl.mode,
                    acl_hash=state.acl.digest,
                    acl_allow_hashes=state.acl.allow_hashes,
                    acl_deny_hashes=state.acl.deny_hashes,
                )
                for point in observed
                if point is not None
            )
            self._set_payload_verified(replacements)

    def _clear_old_current(
        self,
        state: _RevisionState,
        identities: tuple[tuple[str, str, QdrantPointIdentity], ...],
    ) -> None:
        for identity_batch in _chunks(identities, PROJECTION_BATCH_SIZE):
            exact_batch = tuple(identity_batch)
            exact_identities = tuple(item[2] for item in exact_batch)
            observed = self._retrieve(exact_identities)
            replacements = tuple(
                self._payload_replacement(
                    point,
                    is_current=(
                        state.artifact_status == ArtifactStatus.ACTIVE.value
                        and revision_status == RevisionStatus.READY.value
                        and state.current_revision_uid == revision_uid
                        and point.payload.projection_state
                        is ProjectionState.READY
                    ),
                    artifact_status=state.artifact_status,
                    acl_mode=state.acl.mode,
                    acl_hash=state.acl.digest,
                    acl_allow_hashes=state.acl.allow_hashes,
                    acl_deny_hashes=state.acl.deny_hashes,
                )
                for (revision_uid, revision_status, _identity), point in zip(
                    exact_batch,
                    observed,
                    strict=True,
                )
                if point is not None
            )
            self._set_payload_verified(replacements)

    def _locked_finish(
        self,
        event: ProjectionEventEnvelope,
        expected: _RevisionState,
    ) -> None:
        with transaction.atomic(using=self.database):
            artifact = (
                KnowledgeArtifact.objects.using(self.database)
                .select_for_update()
                .filter(
                    uid=expected.artifact_uid,
                )
                .first()
            )
            if artifact is None or artifact.project.uid != event.project_uid:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
            revision = (
                ArtifactRevision.objects.using(self.database)
                .select_for_update()
                .filter(uid=event.aggregate_uid, artifact=artifact)
                .first()
            )
            if revision is None:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
            chunks = tuple(
                KnowledgeChunk.objects.using(self.database)
                .filter(revision=revision)
                .order_by("ordinal", "uid")
            )
            actual = _revision_state(artifact, revision, chunks)
            if actual != expected:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
            if revision.status == RevisionStatus.READY.value:
                return
            if revision.status != RevisionStatus.INDEXING.value:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
            changed = ArtifactRevision.objects.using(self.database).filter(
                uid=revision.uid,
                status=RevisionStatus.INDEXING.value,
            ).update(
                status=RevisionStatus.READY.value,
                updated_at=timezone.now(),
            )
            if changed != 1:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)

    def handle(self, event: ProjectionEventEnvelope) -> None:
        try:
            state = self._locked_start(event)
            self._outside_transaction()
            self._project_batches(state)
            latest, old_identities = self._latest_artifact_state(
                state.revision_uid
            )
            if latest.revision_status not in {
                RevisionStatus.INDEXING.value,
                RevisionStatus.READY.value,
            }:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
            expected_basis = replace(
                state,
                artifact_status=latest.artifact_status,
                current_revision_uid=latest.current_revision_uid,
                acl=latest.acl,
                revision_status=latest.revision_status,
            )
            if expected_basis != latest:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
            self._finalize_points(latest)
            self._clear_old_current(latest, old_identities)
            self._locked_finish(event, latest)
        except _ProjectionFailure as failure:
            self._raise_dispatcher_error(
                failure,
                event=event,
                degrade_revision=True,
            )


class ArtifactProjectionChangedHandler(_QdrantHandlerBase):
    """Propagate authoritative current/status/ACL to all retained points."""

    def _state(self, event: ProjectionEventEnvelope) -> _ArtifactState:
        payload = _validate_event_base(
            event,
            aggregate_type=ARTIFACT_PROJECTION_AGGREGATE_TYPE,
            event_type=ARTIFACT_PROJECTION_EVENT_TYPE,
            schema_version=ARTIFACT_PROJECTION_SCHEMA_VERSION,
        )
        if frozenset(payload) != _ARTIFACT_PAYLOAD_KEYS:
            raise _ProjectionFailure(ProjectionErrorCode.INPUT_INVALID)
        try:
            reason = ArtifactProjectionReason.parse(payload["reason"])
        except Exception as error:
            raise _ProjectionFailure(
                ProjectionErrorCode.INPUT_INVALID,
                cause=error,
            ) from error
        if reason not in {
            ArtifactProjectionReason.ACL_CHANGED,
            ArtifactProjectionReason.CURRENT_CHANGED,
            ArtifactProjectionReason.TOMBSTONED,
            ArtifactProjectionReason.RESTORED,
            ArtifactProjectionReason.RECONCILE,
        }:
            raise _ProjectionFailure(ProjectionErrorCode.INPUT_INVALID)
        try:
            payload_project_uid = str(parse_uuid7(payload["project_uid"]))
            payload_artifact_uid = str(parse_uuid7(payload["artifact_uid"]))
            payload_current_uid = (
                None
                if payload["current_revision_uid"] is None
                else str(parse_uuid7(payload["current_revision_uid"]))
            )
            payload_status = ArtifactStatus.parse(payload["artifact_status"])
        except Exception as error:
            raise _ProjectionFailure(
                ProjectionErrorCode.INPUT_INVALID,
                cause=error,
            ) from error
        if (
            type(payload["acl_hash"]) is not str
            or _SHA256_RE.fullmatch(payload["acl_hash"]) is None
            or payload_status not in {
                ArtifactStatus.ACTIVE,
                ArtifactStatus.TOMBSTONED,
            }
        ):
            raise _ProjectionFailure(ProjectionErrorCode.INPUT_INVALID)
        artifact = (
            KnowledgeArtifact.objects.using(self.database)
            .select_related("project")
            .filter(uid=event.aggregate_uid, project__uid=event.project_uid)
            .first()
        )
        if artifact is None:
            raise _ProjectionFailure(
                ProjectionErrorCode.SOURCE_STATE_INVALID
            )
        if (
            payload_project_uid != str(artifact.project.uid)
            or payload_artifact_uid != str(artifact.uid)
        ):
            raise _ProjectionFailure(ProjectionErrorCode.INPUT_INVALID)
        # These fields are deliberately validated but not trusted: an event may
        # be stale while a newer authoritative Artifact state has already won.
        _ = (payload_current_uid, payload_status, payload["acl_hash"])
        rows = tuple(
            KnowledgeChunk.objects.using(self.database)
            .filter(revision__artifact=artifact)
            .order_by("revision_id", "ordinal", "uid")
            .values_list("revision_id", "revision__status", "uid")
        )
        project_uid = str(artifact.project.uid)
        return _ArtifactState(
            project_uid=project_uid,
            artifact_uid=str(artifact.uid),
            artifact_status=artifact.status,
            current_revision_uid=(
                None
                if artifact.current_revision_id is None
                else str(artifact.current_revision_id)
            ),
            acl=_acl_state(artifact),
            point_identities=tuple(
                (
                    str(revision_uid),
                    str(revision_status),
                    self._identity(
                        chunk_uid=str(chunk_uid),
                        project_uid=project_uid,
                    ),
                )
                for revision_uid, revision_status, chunk_uid in rows
            ),
        )

    def handle(self, event: ProjectionEventEnvelope) -> None:
        try:
            self._outside_transaction()
            state = self._state(event)
            for untyped_batch in _chunks(
                state.point_identities,
                PROJECTION_BATCH_SIZE,
            ):
                batch = tuple(untyped_batch)
                identities = tuple(item[2] for item in batch)
                observed = self._retrieve(identities)
                replacements = []
                for (revision_uid, revision_status, _identity_value), point in zip(
                    batch,
                    observed,
                    strict=True,
                ):
                    if point is None:
                        continue
                    is_current = (
                        state.artifact_status == ArtifactStatus.ACTIVE.value
                        and point.payload.projection_state
                        is ProjectionState.READY
                        and revision_status == RevisionStatus.READY.value
                        and state.current_revision_uid == revision_uid
                    )
                    replacements.append(
                        self._payload_replacement(
                            point,
                            artifact_status=state.artifact_status,
                            is_current=is_current,
                            acl_mode=state.acl.mode,
                            acl_hash=state.acl.digest,
                            acl_allow_hashes=state.acl.allow_hashes,
                            acl_deny_hashes=state.acl.deny_hashes,
                        )
                    )
                self._set_payload_verified(tuple(replacements))
            if self._state(event) != state:
                raise _ProjectionFailure(ProjectionErrorCode.SOURCE_CHANGED)
        except _ProjectionFailure as failure:
            self._raise_dispatcher_error(
                failure,
                event=event,
                degrade_revision=False,
            )


class ExactQdrantPointDeleteHandler(_QdrantHandlerBase):
    """Delete only verified exact point identities, never by a filter."""

    def handle(self, event: ProjectionEventEnvelope) -> None:
        try:
            payload = _validate_event_base(
                event,
                aggregate_type=POINT_DELETE_AGGREGATE_TYPE,
                event_type=POINT_DELETE_EVENT_TYPE,
                schema_version=POINT_DELETE_SCHEMA_VERSION,
            )
            if frozenset(payload) != _DELETE_PAYLOAD_KEYS:
                raise _ProjectionFailure(ProjectionErrorCode.INPUT_INVALID)
            try:
                project_uid = str(parse_uuid7(payload["project_uid"]))
                deletion_batch_uid = parse_uuid7(payload["deletion_batch_uid"])
            except (TypeError, UUID7ValidationError) as error:
                raise _ProjectionFailure(
                    ProjectionErrorCode.INPUT_INVALID,
                    cause=error,
                ) from error
            chunk_uids = payload["chunk_uids"]
            if (
                project_uid != str(event.project_uid)
                or deletion_batch_uid != event.aggregate_uid
                or type(chunk_uids) is not list
                or not 1 <= len(chunk_uids) <= POINT_DELETE_BATCH_SIZE
                or any(
                    type(item) is not str
                    or _SHA256_RE.fullmatch(item) is None
                    for item in chunk_uids
                )
                or chunk_uids != sorted(set(chunk_uids))
            ):
                raise _ProjectionFailure(ProjectionErrorCode.INPUT_INVALID)
            identities = tuple(
                self._identity(chunk_uid=item, project_uid=project_uid)
                for item in chunk_uids
            )
            observed = self._retrieve(identities)
            present_ids = tuple(
                identity.point_id
                for identity, point in zip(identities, observed, strict=True)
                if point is not None
            )
            if present_ids:
                self._outside_transaction()
                try:
                    self.qdrant.delete_exact(present_ids, wait=True)
                except Exception as error:
                    failure = self._port_failure(error)
                    remaining = self._retrieve(identities)
                    if failure.code not in {
                        ProjectionErrorCode.QDRANT_TIMEOUT,
                        ProjectionErrorCode.QDRANT_UNAVAILABLE,
                    } or any(item is not None for item in remaining):
                        raise failure from error
            if any(item is not None for item in self._retrieve(identities)):
                raise _ProjectionFailure(
                    ProjectionErrorCode.VERIFICATION_FAILED
                )
        except _ProjectionFailure as failure:
            self._raise_dispatcher_error(
                failure,
                event=event,
                degrade_revision=False,
            )


def enqueue_artifact_projection_changed(
    *,
    artifact: KnowledgeArtifact,
    causation_uid: uuid.UUID | str,
    reason: ArtifactProjectionReason | str,
    using: str | None = None,
) -> ProjectionOutboxEvent:
    """Enqueue one closed Artifact change event in the caller's transaction."""

    try:
        parsed_reason = ArtifactProjectionReason.parse(reason)
    except Exception as error:
        raise ValueError("Artifact projection reason is invalid.") from error
    if parsed_reason not in {
        ArtifactProjectionReason.ACL_CHANGED,
        ArtifactProjectionReason.CURRENT_CHANGED,
        ArtifactProjectionReason.TOMBSTONED,
        ArtifactProjectionReason.RESTORED,
        ArtifactProjectionReason.RECONCILE,
    }:
        raise ValueError("Artifact projection reason is invalid.")
    if not isinstance(artifact, KnowledgeArtifact) or artifact.pk is None:
        raise ValueError("Artifact projection requires a saved Artifact.")
    database = using or artifact._state.db or router.db_for_write(
        KnowledgeArtifact,
        instance=artifact,
    )
    if not transaction.get_connection(database).in_atomic_block:
        raise RuntimeError(
            "Artifact projection enqueue requires an existing transaction."
        )
    authoritative = (
        KnowledgeArtifact.objects.using(database)
        .select_related("project")
        .filter(uid=artifact.uid)
        .first()
    )
    if authoritative is None:
        raise ValueError("Artifact projection identity is unavailable.")
    payload = {
        "project_uid": str(authoritative.project.uid),
        "artifact_uid": str(authoritative.uid),
        "current_revision_uid": (
            None
            if authoritative.current_revision_id is None
            else str(authoritative.current_revision_id)
        ),
        "artifact_status": authoritative.status,
        "acl_hash": authoritative.acl_hash,
        "reason": parsed_reason.value,
    }
    return enqueue_projection_event(
        project=authoritative.project,
        target=ProjectionTarget.QDRANT,
        aggregate_type=ARTIFACT_PROJECTION_AGGREGATE_TYPE,
        aggregate_uid=authoritative.uid,
        causation_uid=causation_uid,
        event_type=ARTIFACT_PROJECTION_EVENT_TYPE,
        schema_version=ARTIFACT_PROJECTION_SCHEMA_VERSION,
        payload=payload,
        using=database,
    )


def enqueue_qdrant_point_delete(
    *,
    project: Project,
    causation_uid: uuid.UUID | str,
    deletion_batch_uid: uuid.UUID | str,
    chunk_uids: tuple[str, ...],
    using: str | None = None,
) -> ProjectionOutboxEvent:
    """Enqueue one sorted, bounded exact-point deletion batch."""

    try:
        batch_uid = parse_uuid7(deletion_batch_uid)
    except (TypeError, UUID7ValidationError):
        raise ValueError("Qdrant deletion batch UID is invalid.") from None
    if (
        type(chunk_uids) is not tuple
        or not 1 <= len(chunk_uids) <= POINT_DELETE_BATCH_SIZE
        or any(
            type(item) is not str or _SHA256_RE.fullmatch(item) is None
            for item in chunk_uids
        )
        or chunk_uids != tuple(sorted(set(chunk_uids)))
    ):
        raise ValueError("Qdrant deletion Chunk UID batch is invalid.")
    return enqueue_projection_event(
        project=project,
        target=ProjectionTarget.QDRANT,
        aggregate_type=POINT_DELETE_AGGREGATE_TYPE,
        aggregate_uid=batch_uid,
        causation_uid=causation_uid,
        event_type=POINT_DELETE_EVENT_TYPE,
        schema_version=POINT_DELETE_SCHEMA_VERSION,
        payload={
            "project_uid": str(project.uid),
            "deletion_batch_uid": str(batch_uid),
            "chunk_uids": list(chunk_uids),
        },
        using=using,
    )


def register_qdrant_projection_handlers(
    *,
    registry: ProjectionHandlerRegistry,
    revision_handler: RevisionChunksReadyProjectionHandler,
    artifact_handler: ArtifactProjectionChangedHandler,
    delete_handler: ExactQdrantPointDeleteHandler,
) -> None:
    """Register the three handlers explicitly; never at module import time."""

    if not isinstance(registry, ProjectionHandlerRegistry):
        raise ValueError("Projection handler registry is invalid.")
    registry.register(
        target=ProjectionTarget.QDRANT,
        event_type=REVISION_PROJECTION_EVENT_TYPE,
        schema_version=REVISION_PROJECTION_SCHEMA_VERSION,
        handler=revision_handler,
    )
    registry.register(
        target=ProjectionTarget.QDRANT,
        event_type=ARTIFACT_PROJECTION_EVENT_TYPE,
        schema_version=ARTIFACT_PROJECTION_SCHEMA_VERSION,
        handler=artifact_handler,
    )
    registry.register(
        target=ProjectionTarget.QDRANT,
        event_type=POINT_DELETE_EVENT_TYPE,
        schema_version=POINT_DELETE_SCHEMA_VERSION,
        handler=delete_handler,
    )


__all__ = [
    "ARTIFACT_PROJECTION_AGGREGATE_TYPE",
    "ARTIFACT_PROJECTION_EVENT_TYPE",
    "ARTIFACT_PROJECTION_SCHEMA_VERSION",
    "ArtifactProjectionChangedHandler",
    "DENSE_PROJECTION_SUB_BATCH_SIZE",
    "DeterministicFakeQdrantProjectionPort",
    "ExactQdrantPointDeleteHandler",
    "FakeQdrantCall",
    "POINT_DELETE_AGGREGATE_TYPE",
    "POINT_DELETE_BATCH_SIZE",
    "POINT_DELETE_EVENT_TYPE",
    "POINT_DELETE_SCHEMA_VERSION",
    "PROJECTION_BATCH_SIZE",
    "QdrantProjectionConfigurationError",
    "QdrantProjectionPoint",
    "QdrantProjectionPortError",
    "QdrantProjectionWritePort",
    "REVISION_PROJECTION_AGGREGATE_TYPE",
    "REVISION_PROJECTION_EVENT_TYPE",
    "REVISION_PROJECTION_SCHEMA_VERSION",
    "RevisionChunksReadyProjectionHandler",
    "compute_sparse_vector_sha256",
    "enqueue_artifact_projection_changed",
    "enqueue_qdrant_point_delete",
    "register_qdrant_projection_handlers",
]
