"""Qdrant-specific read-only drift checks and Outbox-only repairs.

The generic Projection reconciliation contract intentionally retains its
original drift vocabulary.  WP-202's nine Qdrant drift types live here so the
existing callers and migration-free persistence contract are not widened.
"""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import dataclass
from enum import Enum
from typing import Final

from django.db import router, transaction

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.contracts import ArtifactStatus, RevisionStatus
from apps.knowledge.models import (
    ArtifactRevision,
    KnowledgeArtifact,
    KnowledgeChunk,
    ProjectionOutboxEvent,
    ProjectionTarget,
)
from apps.knowledge.projections.qdrant import (
    ARTIFACT_PROJECTION_AGGREGATE_TYPE,
    ARTIFACT_PROJECTION_EVENT_TYPE,
    ARTIFACT_PROJECTION_SCHEMA_VERSION,
    POINT_DELETE_AGGREGATE_TYPE,
    POINT_DELETE_EVENT_TYPE,
    POINT_DELETE_SCHEMA_VERSION,
    REVISION_PROJECTION_AGGREGATE_TYPE,
    REVISION_PROJECTION_EVENT_TYPE,
    REVISION_PROJECTION_SCHEMA_VERSION,
    QdrantProjectionPoint,
    RevisionChunksReadyProjectionHandler,
    _ProjectionFailure,
    _revision_state,
    enqueue_artifact_projection_changed,
    enqueue_qdrant_point_delete,
)
from apps.knowledge.projections.outbox import enqueue_projection_event
from apps.knowledge.retrieval.contracts import (
    ArtifactProjectionReason,
    PointIdentityCollisionError,
    ProjectionState,
    QdrantPointPayload,
    QdrantPointPayloadBody,
    build_qdrant_point_identity,
    ensure_point_identity_match,
)
from apps.projects.models import Project


_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$", re.ASCII)


class QdrantProjectionDriftType(str, Enum):
    MISSING_POINT = "missing_point"
    UNEXPECTED_POINT = "unexpected_point"
    PAYLOAD_MISMATCH = "payload_mismatch"
    VECTOR_MISMATCH = "vector_mismatch"
    CURRENT_MISMATCH = "current_mismatch"
    ACL_MISMATCH = "acl_mismatch"
    STAGED_ORPHAN = "staged_orphan"
    ALIAS_MISMATCH = "alias_mismatch"
    POINT_ID_COLLISION = "point_id_collision"


class QdrantProjectionReconciliationError(RuntimeError):
    """Input-free reconciliation failure carrying a stable safe code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class QdrantProjectionRepairConflictError(RuntimeError):
    """One repair causation was already bound to different content."""


class QdrantProjectionRepairUnsupportedError(RuntimeError):
    """The drift requires operator action rather than an automatic event."""


@dataclass(frozen=True, slots=True)
class QdrantProjectionDrift:
    project_uid: uuid.UUID
    aggregate_type: str
    aggregate_uid: uuid.UUID
    artifact_uid: uuid.UUID
    revision_uid: uuid.UUID | None
    drift_type: QdrantProjectionDriftType
    chunk_uid: str | None = None
    expected_hash: str | None = None
    actual_hash: str | None = None

    def __post_init__(self) -> None:
        try:
            project_uid = parse_uuid7(self.project_uid)
            aggregate_uid = parse_uuid7(self.aggregate_uid)
            artifact_uid = parse_uuid7(self.artifact_uid)
            revision_uid = (
                None
                if self.revision_uid is None
                else parse_uuid7(self.revision_uid)
            )
        except (TypeError, UUID7ValidationError):
            raise ValueError("Qdrant projection drift identity is invalid.") from None
        if (
            type(self.aggregate_type) is not str
            or self.aggregate_type not in {
                REVISION_PROJECTION_AGGREGATE_TYPE,
                ARTIFACT_PROJECTION_AGGREGATE_TYPE,
            }
            or not isinstance(self.drift_type, QdrantProjectionDriftType)
            or (
                self.chunk_uid is not None
                and (
                    type(self.chunk_uid) is not str
                    or _SHA256_RE.fullmatch(self.chunk_uid) is None
                )
            )
            or any(
                value is not None
                and (
                    type(value) is not str
                    or _SHA256_RE.fullmatch(value) is None
                )
                for value in (self.expected_hash, self.actual_hash)
            )
        ):
            raise ValueError("Qdrant projection drift data is invalid.")
        object.__setattr__(self, "project_uid", project_uid)
        object.__setattr__(self, "aggregate_uid", aggregate_uid)
        object.__setattr__(self, "artifact_uid", artifact_uid)
        object.__setattr__(self, "revision_uid", revision_uid)


def _drift(
    *,
    state,
    drift_type: QdrantProjectionDriftType,
    chunk_uid: str | None = None,
    expected_hash: str | None = None,
    actual_hash: str | None = None,
) -> QdrantProjectionDrift:
    return QdrantProjectionDrift(
        project_uid=uuid.UUID(state.project_uid),
        aggregate_type=REVISION_PROJECTION_AGGREGATE_TYPE,
        aggregate_uid=uuid.UUID(state.revision_uid),
        artifact_uid=uuid.UUID(state.artifact_uid),
        revision_uid=uuid.UUID(state.revision_uid),
        drift_type=drift_type,
        chunk_uid=chunk_uid,
        expected_hash=expected_hash,
        actual_hash=actual_hash,
    )


def _expected_points(
    handler: RevisionChunksReadyProjectionHandler,
    state,
) -> tuple[QdrantProjectionPoint, ...]:
    points = handler._build_points(state, state.chunks)
    output = []
    ready = state.revision_status == RevisionStatus.READY.value
    for point in points:
        values = point.payload.model_dump(
            mode="python",
            exclude={"point_projection_sha256"},
        )
        values.update(
            {
                "projection_state": (
                    ProjectionState.READY if ready else ProjectionState.STAGED
                ),
                "is_current": (
                    ready
                    and state.artifact_status == ArtifactStatus.ACTIVE.value
                    and state.current_revision_uid == state.revision_uid
                ),
            }
        )
        payload = QdrantPointPayload.from_body(QdrantPointPayloadBody(**values))
        output.append(
            QdrantProjectionPoint(
                identity=point.identity,
                payload=payload,
                dense_vector=point.dense_vector,
                sparse_vector=point.sparse_vector,
            )
        )
    return tuple(output)


def _read_revision_state(
    *,
    revision_uid: uuid.UUID,
    database: str,
):
    revision = (
        ArtifactRevision.objects.using(database)
        .select_related("artifact__project", "artifact__source")
        .filter(uid=revision_uid)
        .first()
    )
    if revision is None:
        raise QdrantProjectionReconciliationError("source_state_invalid")
    chunks = tuple(
        KnowledgeChunk.objects.using(database)
        .filter(revision=revision)
        .order_by("ordinal", "uid")
    )
    try:
        return _revision_state(revision.artifact, revision, chunks)
    except _ProjectionFailure as error:
        raise QdrantProjectionReconciliationError(error.code.value) from None


def _safe_port_call(callable_):
    try:
        return callable_()
    except Exception:
        raise QdrantProjectionReconciliationError("qdrant_unavailable") from None


def _acl_values(payload: QdrantPointPayload) -> tuple[object, ...]:
    return (
        payload.acl_mode.value,
        payload.acl_hash,
        payload.acl_allow_hashes,
        payload.acl_deny_hashes,
    )


def check_qdrant_revision_projection(
    *,
    handler: RevisionChunksReadyProjectionHandler,
    revision_uid: uuid.UUID | str,
) -> tuple[QdrantProjectionDrift, ...]:
    """Compare one Revision and project scope without writing DB or Qdrant."""

    if type(handler) is not RevisionChunksReadyProjectionHandler:
        raise QdrantProjectionReconciliationError("configuration_invalid")
    try:
        canonical_uid = parse_uuid7(revision_uid)
    except (TypeError, UUID7ValidationError):
        raise QdrantProjectionReconciliationError("input_invalid") from None
    handler._outside_transaction()
    state = _read_revision_state(
        revision_uid=canonical_uid,
        database=handler.database,
    )
    expected = _expected_points(handler, state)
    drifts: list[QdrantProjectionDrift] = []

    alias_hash = _safe_port_call(handler.qdrant.active_compatibility_hash)
    if alias_hash != handler.compatibility.compatibility_hash:
        drifts.append(
            _drift(
                state=state,
                drift_type=QdrantProjectionDriftType.ALIAS_MISMATCH,
                expected_hash=handler.compatibility.compatibility_hash,
                actual_hash=(
                    alias_hash
                    if type(alias_hash) is str
                    and _SHA256_RE.fullmatch(alias_hash) is not None
                    else None
                ),
            )
        )

    ids = tuple(point.identity.point_id for point in expected)
    observed = _safe_port_call(lambda: handler.qdrant.retrieve(ids))
    if type(observed) is not tuple or len(observed) != len(expected):
        raise QdrantProjectionReconciliationError("response_invalid")
    for desired, actual in zip(expected, observed, strict=True):
        chunk_uid = desired.identity.chunk_uid
        if actual is None:
            drifts.append(
                _drift(
                    state=state,
                    drift_type=QdrantProjectionDriftType.MISSING_POINT,
                    chunk_uid=chunk_uid,
                    expected_hash=desired.payload.point_projection_sha256,
                )
            )
            continue
        if type(actual) is not QdrantProjectionPoint:
            raise QdrantProjectionReconciliationError("response_invalid")
        try:
            ensure_point_identity_match(
                expected=desired.identity,
                observed=actual.identity,
            )
        except PointIdentityCollisionError:
            drifts.append(
                _drift(
                    state=state,
                    drift_type=QdrantProjectionDriftType.POINT_ID_COLLISION,
                    chunk_uid=chunk_uid,
                    expected_hash=desired.payload.point_projection_sha256,
                    actual_hash=actual.payload.point_projection_sha256,
                )
            )
            continue
        except Exception:
            raise QdrantProjectionReconciliationError("response_invalid") from None

        if (
            actual.payload.projection_state is ProjectionState.STAGED
            and state.revision_status != RevisionStatus.INDEXING.value
        ):
            drift_type = QdrantProjectionDriftType.STAGED_ORPHAN
        elif _acl_values(actual.payload) != _acl_values(desired.payload):
            drift_type = QdrantProjectionDriftType.ACL_MISMATCH
        elif actual.payload.is_current != desired.payload.is_current:
            drift_type = QdrantProjectionDriftType.CURRENT_MISMATCH
        elif (
            actual.dense_vector != desired.dense_vector
            or actual.sparse_vector != desired.sparse_vector
        ):
            drift_type = QdrantProjectionDriftType.VECTOR_MISMATCH
        elif actual.payload != desired.payload:
            drift_type = QdrantProjectionDriftType.PAYLOAD_MISMATCH
        else:
            continue
        drifts.append(
            _drift(
                state=state,
                drift_type=drift_type,
                chunk_uid=chunk_uid,
                expected_hash=desired.payload.point_projection_sha256,
                actual_hash=actual.payload.point_projection_sha256,
            )
        )

    project_chunk_uids = set(
        KnowledgeChunk.objects.using(handler.database)
        .filter(project__uid=state.project_uid)
        .values_list("uid", flat=True)
    )
    scanned = _safe_port_call(
        lambda: handler.qdrant.scan_project(state.project_uid)
    )
    if type(scanned) is not tuple or any(
        type(point) is not QdrantProjectionPoint for point in scanned
    ):
        raise QdrantProjectionReconciliationError("response_invalid")
    for point in scanned:
        if point.identity.chunk_uid in project_chunk_uids:
            continue
        drifts.append(
            QdrantProjectionDrift(
                project_uid=uuid.UUID(state.project_uid),
                aggregate_type=ARTIFACT_PROJECTION_AGGREGATE_TYPE,
                aggregate_uid=uuid.UUID(state.artifact_uid),
                artifact_uid=uuid.UUID(state.artifact_uid),
                revision_uid=(
                    uuid.UUID(point.payload.revision_uid)
                    if point.payload.artifact_uid == state.artifact_uid
                    else None
                ),
                drift_type=QdrantProjectionDriftType.UNEXPECTED_POINT,
                chunk_uid=point.identity.chunk_uid,
                actual_hash=point.payload.point_projection_sha256,
            )
        )

    return tuple(
        sorted(
            drifts,
            key=lambda item: (
                item.drift_type.value,
                item.chunk_uid or "",
                str(item.aggregate_uid),
            ),
        )
    )


def _revision_event_payload(state) -> dict[str, object]:
    return {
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


def _artifact_event_payload(
    artifact: KnowledgeArtifact,
) -> dict[str, object]:
    return {
        "project_uid": str(artifact.project.uid),
        "artifact_uid": str(artifact.uid),
        "current_revision_uid": (
            None
            if artifact.current_revision_id is None
            else str(artifact.current_revision_id)
        ),
        "artifact_status": artifact.status,
        "acl_hash": artifact.acl_hash,
        "reason": ArtifactProjectionReason.RECONCILE.value,
    }


def _existing_repair(
    *,
    project: Project,
    causation_uid: uuid.UUID,
    aggregate_type: str,
    aggregate_uid: uuid.UUID,
    event_type: str,
    schema_version: str,
    payload: dict[str, object],
    database: str,
) -> uuid.UUID | None:
    existing = list(
        ProjectionOutboxEvent.objects.using(database)
        .select_related("cursor")
        .filter(
            cursor__project=project,
            cursor__target=ProjectionTarget.QDRANT,
            causation_uid=causation_uid,
        )[:2]
    )
    if not existing:
        return None
    matching = next(
        (
            event
            for event in existing
            if event.cursor.aggregate_type == aggregate_type
            and event.cursor.aggregate_uid == aggregate_uid
            and event.event_type == event_type
            and event.schema_version == schema_version
            and event.payload == payload
        ),
        None,
    )
    if matching is None or len(existing) != 1:
        raise QdrantProjectionRepairConflictError(
            "Qdrant projection repair causation conflicts with existing content."
        )
    return matching.uid


def repair_qdrant_projection_drift(
    *,
    drift: QdrantProjectionDrift,
    causation_uid: uuid.UUID | str,
    using: str | None = None,
) -> uuid.UUID:
    """Enqueue a standard event only; never write Qdrant from repair."""

    if type(drift) is not QdrantProjectionDrift:
        raise QdrantProjectionReconciliationError("input_invalid")
    try:
        canonical_causation = parse_uuid7(causation_uid)
    except (TypeError, UUID7ValidationError):
        raise QdrantProjectionReconciliationError("input_invalid") from None
    database = using or router.db_for_write(ProjectionOutboxEvent)
    if not transaction.get_connection(database).in_atomic_block:
        raise QdrantProjectionReconciliationError("transaction_required")
    project = (
        Project.objects.using(database)
        .filter(uid=drift.project_uid)
        .first()
    )
    if project is None:
        raise QdrantProjectionReconciliationError("source_state_invalid")

    if drift.drift_type in {
        QdrantProjectionDriftType.ALIAS_MISMATCH,
        QdrantProjectionDriftType.POINT_ID_COLLISION,
    }:
        raise QdrantProjectionRepairUnsupportedError(
            "Qdrant projection drift requires operator action."
        )

    if drift.drift_type is QdrantProjectionDriftType.UNEXPECTED_POINT:
        if drift.chunk_uid is None:
            raise QdrantProjectionReconciliationError("input_invalid")
        payload = {
            "project_uid": str(project.uid),
            "deletion_batch_uid": str(canonical_causation),
            "chunk_uids": [drift.chunk_uid],
        }
        existing = _existing_repair(
            project=project,
            causation_uid=canonical_causation,
            aggregate_type=POINT_DELETE_AGGREGATE_TYPE,
            aggregate_uid=canonical_causation,
            event_type=POINT_DELETE_EVENT_TYPE,
            schema_version=POINT_DELETE_SCHEMA_VERSION,
            payload=payload,
            database=database,
        )
        if existing is not None:
            return existing
        return enqueue_qdrant_point_delete(
            project=project,
            causation_uid=canonical_causation,
            deletion_batch_uid=canonical_causation,
            chunk_uids=(drift.chunk_uid,),
            using=database,
        ).uid

    if drift.drift_type in {
        QdrantProjectionDriftType.CURRENT_MISMATCH,
        QdrantProjectionDriftType.ACL_MISMATCH,
    }:
        artifact = (
            KnowledgeArtifact.objects.using(database)
            .select_related("project")
            .filter(uid=drift.artifact_uid, project=project)
            .first()
        )
        if artifact is None:
            raise QdrantProjectionReconciliationError("source_state_invalid")
        payload = _artifact_event_payload(artifact)
        existing = _existing_repair(
            project=project,
            causation_uid=canonical_causation,
            aggregate_type=ARTIFACT_PROJECTION_AGGREGATE_TYPE,
            aggregate_uid=artifact.uid,
            event_type=ARTIFACT_PROJECTION_EVENT_TYPE,
            schema_version=ARTIFACT_PROJECTION_SCHEMA_VERSION,
            payload=payload,
            database=database,
        )
        if existing is not None:
            return existing
        return enqueue_artifact_projection_changed(
            artifact=artifact,
            causation_uid=canonical_causation,
            reason=ArtifactProjectionReason.RECONCILE,
            using=database,
        ).uid

    if drift.revision_uid is None:
        raise QdrantProjectionReconciliationError("input_invalid")
    state = _read_revision_state(
        revision_uid=drift.revision_uid,
        database=database,
    )
    if state.project_uid != str(project.uid):
        raise QdrantProjectionReconciliationError("source_state_invalid")
    payload = _revision_event_payload(state)
    existing = _existing_repair(
        project=project,
        causation_uid=canonical_causation,
        aggregate_type=REVISION_PROJECTION_AGGREGATE_TYPE,
        aggregate_uid=drift.revision_uid,
        event_type=REVISION_PROJECTION_EVENT_TYPE,
        schema_version=REVISION_PROJECTION_SCHEMA_VERSION,
        payload=payload,
        database=database,
    )
    if existing is not None:
        return existing
    return enqueue_projection_event(
        project=project,
        target=ProjectionTarget.QDRANT,
        aggregate_type=REVISION_PROJECTION_AGGREGATE_TYPE,
        aggregate_uid=drift.revision_uid,
        causation_uid=canonical_causation,
        event_type=REVISION_PROJECTION_EVENT_TYPE,
        schema_version=REVISION_PROJECTION_SCHEMA_VERSION,
        payload=copy.deepcopy(payload),
        using=database,
    ).uid


__all__ = [
    "QdrantProjectionDrift",
    "QdrantProjectionDriftType",
    "QdrantProjectionReconciliationError",
    "QdrantProjectionRepairConflictError",
    "QdrantProjectionRepairUnsupportedError",
    "check_qdrant_revision_projection",
    "repair_qdrant_projection_drift",
]
