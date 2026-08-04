"""Transactional WP-201 chunk persistence, final commit, and reconciliation.

The module consumes only already-validated in-memory parser/chunker results and
an immutable parsed ArtifactManifest.  It performs no parsing, storage access,
task dispatch, logging, or network work.
"""

from __future__ import annotations

import copy
import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone as datetime_timezone
from typing import Final

from django.db import router, transaction
from django.utils import timezone

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType
from apps.knowledge.chunking.hierarchical import ChunkDraft, ChunkingResult
from apps.knowledge.contracts import (
    BlockAttributes,
    IngestionCheckpoint,
    IngestionJobStatus,
    IngestionStage,
    IngestionStats,
    MAX_PARSED_BLOCKS,
    MAX_PARSED_TEXT_BYTES,
    ProcessingProfile,
    RevisionStatus,
    canonical_json_bytes,
    compute_chunk_set_hash,
)
from apps.knowledge.ingestion.parser_registry import ParsedArtifactResult
from apps.knowledge.models import (
    ArtifactRevision,
    IngestionJob,
    KnowledgeArtifact,
    KnowledgeChunk,
    ProjectionOutboxEvent,
    ProjectionOutboxStatus,
)
from apps.knowledge.projections.outbox import enqueue_projection_event


MAX_CHUNK_BATCH_SIZE: Final = 500
PROJECTION_TARGET: Final = "qdrant"
PROJECTION_AGGREGATE_TYPE: Final = "knowledge_revision"
PROJECTION_EVENT_TYPE: Final = "knowledge.revision_chunks_ready"
# Projection Outbox v1 requires a namespaced schema token, not a bare "1.0".
PROJECTION_SCHEMA_VERSION: Final = "knowledge-revision-chunks-ready/1.0"
MAX_PARSED_DOCUMENT_BYTES: Final = MAX_PARSED_TEXT_BYTES + (MAX_PARSED_BLOCKS * 1_024)

_WORKER_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$", re.ASCII)
_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$", re.ASCII)


class ChunkPersistenceError(RuntimeError):
    """Base error with a fixed diagnostic that never contains input material."""

    def __init__(self, message: str = "Chunk persistence failed.") -> None:
        super().__init__(message)


class ChunkPersistenceValidationError(ChunkPersistenceError):
    """Raised when a value cannot enter the persistence boundary."""


class ChunkPersistenceConflictError(ChunkPersistenceError):
    """Raised when durable chunk or manifest identity differs from expected."""

    def __init__(self) -> None:
        super().__init__("Chunk persistence conflict.")


class ChunkPersistenceStateError(ChunkPersistenceError):
    """Raised when the revision/job graph is not in the required state."""

    def __init__(self) -> None:
        super().__init__("Chunk persistence state is unavailable.")


class ChunkPersistenceVersionConflictError(ChunkPersistenceError):
    """Raised when the optimistic IngestionJob version does not match."""

    def __init__(self) -> None:
        super().__init__("Chunk persistence version conflict.")


class ChunkPersistenceLeaseRejectedError(ChunkPersistenceError):
    """Raised for an inactive, stale, expired, or mismatched worker lease."""

    def __init__(self) -> None:
        super().__init__("Chunk persistence lease was rejected.")


@dataclass(frozen=True, slots=True)
class ChunkBatchReceipt:
    """Detached result for one committed or exactly replayed chunk batch."""

    job_uid: uuid.UUID
    version: int
    batch_offset: int
    next_offset: int
    created_count: int
    idempotent: bool


@dataclass(frozen=True, slots=True)
class ChunkFinalizationReceipt:
    """Detached identity-only result for the final short transaction."""

    job_uid: uuid.UUID
    revision_uid: uuid.UUID
    outbox_event_uid: uuid.UUID
    version: int
    idempotent: bool


@dataclass(frozen=True, slots=True)
class ChunkReconciliationReport:
    """Safe read-only recovery report; issue values are a fixed closed set."""

    job_uid: uuid.UUID
    revision_uid: uuid.UUID
    expected_count: int
    persisted_count: int
    resume_offset: int
    issue_codes: tuple[str, ...]
    finalizable: bool
    completed: bool


@dataclass(frozen=True, slots=True)
class _ValidatedBundle:
    parsed_result: ParsedArtifactResult
    parsed_manifest: ArtifactManifest
    chunking_result: ChunkingResult
    parsed_manifest_json: dict[str, object]


def _database_alias(using: str | None) -> str:
    return using or router.db_for_write(IngestionJob)


def _validated_now(value: datetime | None) -> datetime:
    current = timezone.now() if value is None else value
    if not isinstance(current, datetime) or timezone.is_naive(current):
        raise ChunkPersistenceValidationError()
    return current.astimezone(datetime_timezone.utc)


def _validated_job_uid(value: uuid.UUID | str) -> uuid.UUID:
    try:
        return parse_uuid7(value)
    except (TypeError, UUID7ValidationError):
        raise ChunkPersistenceValidationError() from None


def _validated_lease_token(value: uuid.UUID | str) -> uuid.UUID:
    if type(value) is uuid.UUID:
        parsed = value
    elif type(value) is str:
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError):
            raise ChunkPersistenceValidationError() from None
        if str(parsed) != value:
            raise ChunkPersistenceValidationError()
    else:
        raise ChunkPersistenceValidationError()
    if parsed.version != 4:
        raise ChunkPersistenceValidationError()
    return parsed


def _validated_version(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ChunkPersistenceValidationError()
    return value


def _validated_worker(value: object) -> str:
    if type(value) is not str or _WORKER_RE.fullmatch(value) is None:
        raise ChunkPersistenceValidationError()
    return value


def _validated_batch_window(
    *,
    batch_offset: object,
    batch_size: object,
    expected_count: int,
) -> tuple[int, int]:
    if (
        type(batch_offset) is not int
        or batch_offset < 0
        or type(batch_size) is not int
        or not 1 <= batch_size <= MAX_CHUNK_BATCH_SIZE
        or batch_offset >= expected_count
    ):
        raise ChunkPersistenceValidationError()
    return batch_offset, min(expected_count, batch_offset + batch_size)


def _validated_final_expectations(
    *,
    expected_chunk_count: object,
    expected_chunk_set_hash: object,
    result: ChunkingResult,
) -> None:
    if (
        type(expected_chunk_count) is not int
        or expected_chunk_count < 1
        or type(expected_chunk_set_hash) is not str
        or _SHA256_RE.fullmatch(expected_chunk_set_hash) is None
    ):
        raise ChunkPersistenceValidationError()
    if (
        expected_chunk_count != len(result.chunks)
        or expected_chunk_set_hash != result.chunk_set_hash
    ):
        raise ChunkPersistenceConflictError()


def _validated_bundle(
    *,
    parsed_result: object,
    parsed_manifest: object,
    chunking_result: object,
) -> _ValidatedBundle:
    if (
        type(parsed_result) is not ParsedArtifactResult
        or type(parsed_manifest) is not ArtifactManifest
        or type(chunking_result) is not ChunkingResult
    ):
        raise ChunkPersistenceValidationError()
    try:
        canonical_manifest = ArtifactManifest.model_validate(
            parsed_manifest.model_dump(mode="python", round_trip=True)
        )
        parsed_bytes = canonical_json_bytes(
            parsed_result.document.model_dump(mode="json"),
            max_bytes=MAX_PARSED_DOCUMENT_BYTES,
        )
    except Exception:
        raise ChunkPersistenceValidationError() from None
    if (
        canonical_manifest.artifact_type is not ArtifactType.SOURCE_PARSED
        or canonical_manifest.content_type != "application/json"
        or canonical_manifest.sha256 != hashlib.sha256(parsed_bytes).hexdigest()
        or canonical_manifest.size_bytes != len(parsed_bytes)
    ):
        raise ChunkPersistenceConflictError()
    return _ValidatedBundle(
        parsed_result=parsed_result,
        parsed_manifest=canonical_manifest,
        chunking_result=chunking_result,
        parsed_manifest_json=canonical_manifest.model_dump(mode="json"),
    )


def _locked_graph(
    *,
    job_uid: uuid.UUID,
    database: str,
) -> tuple[KnowledgeArtifact, ArtifactRevision, IngestionJob]:
    identity = (
        IngestionJob.objects.using(database)
        .filter(pk=job_uid)
        .values("artifact_id", "revision_id")
        .first()
    )
    if identity is None or identity["artifact_id"] is None or identity["revision_id"] is None:
        raise ChunkPersistenceStateError()
    artifact = (
        KnowledgeArtifact.objects.using(database)
        .select_for_update()
        .filter(pk=identity["artifact_id"])
        .first()
    )
    if artifact is None:
        raise ChunkPersistenceStateError()
    revision = (
        ArtifactRevision.objects.using(database)
        .select_for_update()
        .filter(pk=identity["revision_id"])
        .first()
    )
    if revision is None:
        raise ChunkPersistenceStateError()
    job = (
        IngestionJob.objects.using(database)
        .select_for_update()
        .filter(pk=job_uid)
        .first()
    )
    if (
        job is None
        or job.artifact_id != artifact.uid
        or job.revision_id != revision.uid
    ):
        raise ChunkPersistenceStateError()
    return artifact, revision, job


def _assert_version(job: IngestionJob, expected_version: int) -> None:
    if job.version != expected_version:
        raise ChunkPersistenceVersionConflictError()


def _require_active_lease(
    *,
    job: IngestionJob,
    worker_id: str,
    lease_token: uuid.UUID,
    now: datetime,
) -> None:
    if (
        job.status != IngestionJobStatus.RUNNING.value
        or job.lease_owner != worker_id
        or job.lease_token != lease_token
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
    ):
        raise ChunkPersistenceLeaseRejectedError()


def _validated_profile(revision: ArtifactRevision) -> ProcessingProfile:
    try:
        return ProcessingProfile.model_validate(revision.processing_profile)
    except Exception:
        raise ChunkPersistenceStateError() from None


def _require_processing_identity(
    *,
    artifact: KnowledgeArtifact,
    revision: ArtifactRevision,
    job: IngestionJob,
    bundle: _ValidatedBundle,
    allow_completed: bool = False,
) -> ProcessingProfile:
    result = bundle.chunking_result
    profile = _validated_profile(revision)
    if (
        artifact.project_id != revision.project_id
        or artifact.uid != revision.artifact_id
        or job.project_id != revision.project_id
        or job.source_id != artifact.source_id
        or job.artifact_id != artifact.uid
        or job.revision_id != revision.uid
        or bundle.parsed_manifest.project_uid != revision.project.uid
        or result.revision_uid != str(revision.uid)
        or bundle.parsed_result.document.detected_mime != revision.detected_mime
        or result.chunker_version != profile.chunker_version
        or result.tokenizer_name != profile.tokenizer_name
        or result.tokenizer_version != profile.tokenizer_version
        or result.text_policy_version != profile.dlp_policy_version
    ):
        raise ChunkPersistenceConflictError()
    allowed_statuses = {RevisionStatus.PROCESSING.value}
    if allow_completed:
        allowed_statuses.add(RevisionStatus.CHUNKS_READY.value)
    if revision.status not in allowed_statuses:
        raise ChunkPersistenceStateError()
    return profile


def _manifest_reference(manifest: ArtifactManifest) -> tuple[str, str]:
    return str(manifest.artifact_uid), manifest.sha256


def _require_checkpoint_manifest(
    *,
    job: IngestionJob,
    manifest: ArtifactManifest,
    allow_empty: bool,
) -> None:
    expected_uid, expected_hash = _manifest_reference(manifest)
    actual = (job.checkpoint.get("manifest_uid"), job.checkpoint.get("manifest_sha256"))
    if actual == (None, None) and allow_empty:
        return
    if actual != (expected_uid, expected_hash):
        raise ChunkPersistenceConflictError()


def _chunk_attributes(draft: ChunkDraft) -> dict[str, object]:
    try:
        return BlockAttributes(language=draft.language).model_dump(mode="json")
    except Exception:
        raise ChunkPersistenceValidationError() from None


def _expected_chunk_values(
    *,
    draft: ChunkDraft,
    project_id: object,
    revision_id: object,
) -> dict[str, object]:
    return {
        "uid": draft.uid,
        "project_id": project_id,
        "revision_id": revision_id,
        "ordinal": draft.ordinal,
        "parent_id": draft.parent_uid,
        "chunk_kind": draft.chunk_kind,
        "structural_path": draft.structural_path,
        "structural_path_hash": hashlib.sha256(draft.structural_path.encode("utf-8")).hexdigest(),
        "text": draft.text,
        "source_text_hash": draft.source_text_hash,
        "search_text_hash": draft.search_text_hash,
        "token_count": draft.token_count,
        "locator": draft.locator.model_dump(mode="json"),
        "attributes": _chunk_attributes(draft),
        "derived": draft.derived,
    }


_CHUNK_COMPARE_FIELDS: Final = (
    "uid",
    "project_id",
    "revision_id",
    "ordinal",
    "parent_id",
    "chunk_kind",
    "structural_path",
    "structural_path_hash",
    "text",
    "source_text_hash",
    "search_text_hash",
    "token_count",
    "locator",
    "attributes",
    "derived",
)


def _chunk_matches(chunk: KnowledgeChunk, expected: dict[str, object]) -> bool:
    return all(getattr(chunk, field) == expected[field] for field in _CHUNK_COMPARE_FIELDS)


def _persist_one_chunk(
    *,
    draft: ChunkDraft,
    project_id: object,
    revision_id: object,
    database: str,
) -> bool:
    expected = _expected_chunk_values(
        draft=draft,
        project_id=project_id,
        revision_id=revision_id,
    )
    chunks = KnowledgeChunk.objects.using(database)
    by_ordinal = chunks.filter(revision_id=revision_id, ordinal=draft.ordinal).first()
    if by_ordinal is not None:
        if not _chunk_matches(by_ordinal, expected):
            raise ChunkPersistenceConflictError()
        return False
    if chunks.filter(pk=draft.uid).exists():
        raise ChunkPersistenceConflictError()
    if chunks.filter(
        revision_id=revision_id,
        structural_path_hash=expected["structural_path_hash"],
    ).exists():
        raise ChunkPersistenceConflictError()
    if draft.parent_uid is not None and not chunks.filter(
        pk=draft.parent_uid,
        project_id=project_id,
        revision_id=revision_id,
        ordinal__lt=draft.ordinal,
    ).exists():
        raise ChunkPersistenceConflictError()
    KnowledgeChunk.objects.using(database).create(
        project_id=project_id,
        revision_id=revision_id,
        ordinal=draft.ordinal,
        parent_id=draft.parent_uid,
        chunk_kind=draft.chunk_kind,
        structural_path=draft.structural_path,
        text=draft.text,
        source_text_hash=draft.source_text_hash,
        token_count=draft.token_count,
        locator=expected["locator"],
        attributes=expected["attributes"],
        derived=draft.derived,
    )
    persisted = chunks.filter(pk=draft.uid).first()
    if persisted is None or not _chunk_matches(persisted, expected):
        raise ChunkPersistenceConflictError()
    return True


def _next_job_values(
    job: IngestionJob,
    *,
    stage: str,
    manifest: ArtifactManifest,
    batch_offset: int,
    batch_count: int,
    chunks_emitted: int,
    batches_committed: int,
) -> tuple[int, dict[str, object], dict[str, object]]:
    next_version = job.version + 1
    checkpoint = IngestionCheckpoint(
        stage=stage,
        manifest_uid=str(manifest.artifact_uid),
        manifest_sha256=manifest.sha256,
        batch_offset=batch_offset,
        batch_count=batch_count,
        expected_version=next_version,
    ).model_dump(mode="json")
    current_stats = IngestionStats.model_validate(copy.deepcopy(job.stats))
    stats_values = current_stats.model_dump(mode="json")
    stats_values["chunks_emitted"] = chunks_emitted
    stats_values["batches_committed"] = batches_committed
    stats = IngestionStats.model_validate(stats_values).model_dump(mode="json")
    return next_version, checkpoint, stats


def _save_job_stage(
    job: IngestionJob,
    *,
    database: str,
    stage: str,
    manifest: ArtifactManifest,
    terminal: bool = False,
    now: datetime | None = None,
) -> None:
    next_version = job.version + 1
    checkpoint_values = copy.deepcopy(job.checkpoint)
    checkpoint_values["stage"] = stage
    checkpoint_values["expected_version"] = next_version
    checkpoint = IngestionCheckpoint.model_validate(checkpoint_values).model_dump(mode="json")
    job.stage = stage
    job.version = next_version
    job.checkpoint = checkpoint
    fields = ["stage", "version", "checkpoint"]
    if terminal:
        job.status = IngestionJobStatus.SUCCEEDED.value
        job.completed_at = now
        job.lease_owner = None
        job.lease_token = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        fields.extend(
            (
                "status",
                "completed_at",
                "lease_owner",
                "lease_token",
                "lease_expires_at",
                "heartbeat_at",
            )
        )
    job.save(using=database, update_fields=(*fields, "updated_at"))


def persist_chunk_batch(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    parsed_result: ParsedArtifactResult,
    parsed_manifest: ArtifactManifest,
    chunking_result: ChunkingResult,
    batch_offset: int,
    batch_size: int,
    now: datetime | None = None,
    using: str | None = None,
) -> ChunkBatchReceipt:
    """Persist one bounded batch and its reference-only recovery checkpoint."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker(worker_id)
    token = _validated_lease_token(lease_token)
    current = _validated_now(now)
    bundle = _validated_bundle(
        parsed_result=parsed_result,
        parsed_manifest=parsed_manifest,
        chunking_result=chunking_result,
    )
    start, end = _validated_batch_window(
        batch_offset=batch_offset,
        batch_size=batch_size,
        expected_count=len(bundle.chunking_result.chunks),
    )
    database = _database_alias(using)

    with transaction.atomic(using=database):
        artifact, revision, job = _locked_graph(job_uid=canonical_uid, database=database)
        _assert_version(job, version)
        _require_active_lease(job=job, worker_id=worker, lease_token=token, now=current)
        if job.stage != IngestionStage.CHUNKED.value:
            raise ChunkPersistenceStateError()
        _require_processing_identity(
            artifact=artifact,
            revision=revision,
            job=job,
            bundle=bundle,
        )
        _require_checkpoint_manifest(job=job, manifest=bundle.parsed_manifest, allow_empty=True)
        checkpoint_offset = job.checkpoint["batch_offset"]
        if (
            job.stats["chunks_emitted"] != checkpoint_offset
            or job.stats["batches_committed"] != job.checkpoint["batch_count"]
        ):
            raise ChunkPersistenceConflictError()
        if start < checkpoint_offset:
            if end > checkpoint_offset:
                raise ChunkPersistenceConflictError()
            for draft in bundle.chunking_result.chunks[start:end]:
                expected = _expected_chunk_values(
                    draft=draft,
                    project_id=revision.project_id,
                    revision_id=revision.uid,
                )
                existing = KnowledgeChunk.objects.using(database).filter(
                    revision=revision,
                    ordinal=draft.ordinal,
                ).first()
                if existing is None or not _chunk_matches(existing, expected):
                    raise ChunkPersistenceConflictError()
            return ChunkBatchReceipt(
                job_uid=job.uid,
                version=job.version,
                batch_offset=start,
                next_offset=checkpoint_offset,
                created_count=0,
                idempotent=True,
            )
        if start != checkpoint_offset:
            raise ChunkPersistenceConflictError()

        if revision.parsed_manifest is None:
            revision.parsed_manifest = bundle.parsed_manifest_json
            revision.save(
                using=database,
                update_fields=("parsed_manifest", "updated_at"),
            )
        elif revision.parsed_manifest != bundle.parsed_manifest_json:
            raise ChunkPersistenceConflictError()

        created_count = 0
        for draft in bundle.chunking_result.chunks[start:end]:
            created_count += int(
                _persist_one_chunk(
                    draft=draft,
                    project_id=revision.project_id,
                    revision_id=revision.uid,
                    database=database,
                )
            )

        next_version, checkpoint, stats = _next_job_values(
            job,
            stage=IngestionStage.CHUNKED.value,
            manifest=bundle.parsed_manifest,
            batch_offset=end,
            batch_count=job.checkpoint["batch_count"] + 1,
            chunks_emitted=end,
            batches_committed=job.stats["batches_committed"] + 1,
        )
        job.version = next_version
        job.checkpoint = checkpoint
        job.stats = stats
        job.save(
            using=database,
            update_fields=("version", "checkpoint", "stats", "updated_at"),
        )
        return ChunkBatchReceipt(
            job_uid=job.uid,
            version=job.version,
            batch_offset=start,
            next_offset=end,
            created_count=created_count,
            idempotent=False,
        )


def _projection_payload(
    *,
    artifact: KnowledgeArtifact,
    revision: ArtifactRevision,
    parsed_result: ParsedArtifactResult,
    result: ChunkingResult,
    profile: ProcessingProfile,
) -> dict[str, object]:
    return {
        "project_uid": str(revision.project.uid),
        "artifact_uid": str(artifact.uid),
        "revision_uid": str(revision.uid),
        "raw_content_hash": revision.raw_content_hash,
        "processing_profile_hash": revision.processing_profile_hash,
        "chunk_set_hash": result.chunk_set_hash,
        "chunk_count": len(result.chunks),
        "parser_name": parsed_result.parser_name,
        "parser_version": parsed_result.parser_version,
        "normalizer_version": profile.normalizer_version,
        "chunker_version": result.chunker_version,
        "tokenizer_name": result.tokenizer_name,
        "tokenizer_version": result.tokenizer_version,
        "dlp_policy_version": profile.dlp_policy_version,
    }


def _projection_events(
    *,
    job: IngestionJob,
    revision: ArtifactRevision,
    database: str,
) -> list[ProjectionOutboxEvent]:
    return list(
        ProjectionOutboxEvent.objects.using(database)
        .select_related("cursor")
        .filter(
            causation_uid=job.uid,
            cursor__project_id=revision.project_id,
            cursor__target=PROJECTION_TARGET,
            cursor__aggregate_type=PROJECTION_AGGREGATE_TYPE,
            cursor__aggregate_uid=revision.uid,
        )
    )


def _projection_event_matches(
    event: ProjectionOutboxEvent,
    *,
    payload: dict[str, object],
) -> bool:
    return (
        event.event_type == PROJECTION_EVENT_TYPE
        and event.schema_version == PROJECTION_SCHEMA_VERSION
        and event.payload == payload
    )


def _completed_receipt(
    *,
    artifact: KnowledgeArtifact,
    revision: ArtifactRevision,
    job: IngestionJob,
    bundle: _ValidatedBundle,
    profile: ProcessingProfile,
    database: str,
) -> ChunkFinalizationReceipt:
    payload = _projection_payload(
        artifact=artifact,
        revision=revision,
        parsed_result=bundle.parsed_result,
        result=bundle.chunking_result,
        profile=profile,
    )
    events = _projection_events(
        job=job,
        revision=revision,
        database=database,
    )
    if (
        artifact.current_revision_id != revision.uid
        or revision.status != RevisionStatus.CHUNKS_READY.value
        or revision.parsed_manifest != bundle.parsed_manifest_json
        or revision.parser_name != bundle.parsed_result.parser_name
        or revision.parser_version != bundle.parsed_result.parser_version
        or revision.normalizer_version != profile.normalizer_version
        or revision.chunker_version != bundle.chunking_result.chunker_version
        or revision.tokenizer_name != bundle.chunking_result.tokenizer_name
        or revision.tokenizer_version != bundle.chunking_result.tokenizer_version
        or revision.chunk_count != len(bundle.chunking_result.chunks)
        or revision.chunk_set_hash != bundle.chunking_result.chunk_set_hash
        or job.status != IngestionJobStatus.SUCCEEDED.value
        or job.stage != IngestionStage.COMPLETED.value
        or job.completed_at is None
        or any(
            value is not None
            for value in (
                job.lease_owner,
                job.lease_token,
                job.lease_expires_at,
                job.heartbeat_at,
            )
        )
        or len(events) != 1
        or not _projection_event_matches(events[0], payload=payload)
    ):
        raise ChunkPersistenceStateError()
    return ChunkFinalizationReceipt(
        job_uid=job.uid,
        revision_uid=revision.uid,
        outbox_event_uid=events[0].uid,
        version=job.version,
        idempotent=True,
    )


def _require_exact_chunk_set(
    *,
    revision: ArtifactRevision,
    result: ChunkingResult,
    database: str,
) -> None:
    persisted = list(
        KnowledgeChunk.objects.using(database)
        .filter(revision=revision)
        .order_by("ordinal")
    )
    if len(persisted) != len(result.chunks):
        raise ChunkPersistenceConflictError()
    for ordinal, (chunk, draft) in enumerate(zip(persisted, result.chunks)):
        expected = _expected_chunk_values(
            draft=draft,
            project_id=revision.project_id,
            revision_id=revision.uid,
        )
        if chunk.ordinal != ordinal or not _chunk_matches(chunk, expected):
            raise ChunkPersistenceConflictError()
    persisted_hash = compute_chunk_set_hash(
        revision_uid=str(revision.uid),
        chunk_uids=tuple(chunk.uid for chunk in persisted),
    )
    if persisted_hash != result.chunk_set_hash:
        raise ChunkPersistenceConflictError()


def finalize_chunk_persistence(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    parsed_result: ParsedArtifactResult,
    parsed_manifest: ArtifactManifest,
    chunking_result: ChunkingResult,
    expected_chunk_count: int,
    expected_chunk_set_hash: str,
    now: datetime | None = None,
    using: str | None = None,
) -> ChunkFinalizationReceipt:
    """Atomically publish a complete chunk set and mark its Job succeeded."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker(worker_id)
    token = _validated_lease_token(lease_token)
    current = _validated_now(now)
    bundle = _validated_bundle(
        parsed_result=parsed_result,
        parsed_manifest=parsed_manifest,
        chunking_result=chunking_result,
    )
    _validated_final_expectations(
        expected_chunk_count=expected_chunk_count,
        expected_chunk_set_hash=expected_chunk_set_hash,
        result=bundle.chunking_result,
    )
    database = _database_alias(using)

    with transaction.atomic(using=database):
        artifact, revision, job = _locked_graph(job_uid=canonical_uid, database=database)
        _assert_version(job, version)
        profile = _require_processing_identity(
            artifact=artifact,
            revision=revision,
            job=job,
            bundle=bundle,
            allow_completed=True,
        )
        if (
            job.status == IngestionJobStatus.SUCCEEDED.value
            and job.stage == IngestionStage.COMPLETED.value
        ):
            return _completed_receipt(
                artifact=artifact,
                revision=revision,
                job=job,
                bundle=bundle,
                profile=profile,
                database=database,
            )
        _require_active_lease(job=job, worker_id=worker, lease_token=token, now=current)
        if job.stage != IngestionStage.CHUNKED.value or revision.status != RevisionStatus.PROCESSING.value:
            raise ChunkPersistenceStateError()
        _require_checkpoint_manifest(job=job, manifest=bundle.parsed_manifest, allow_empty=False)
        if job.checkpoint["batch_offset"] != len(bundle.chunking_result.chunks):
            raise ChunkPersistenceConflictError()
        if revision.parsed_manifest != bundle.parsed_manifest_json:
            raise ChunkPersistenceConflictError()
        _require_exact_chunk_set(
            revision=revision,
            result=bundle.chunking_result,
            database=database,
        )

        revision.parser_name = bundle.parsed_result.parser_name
        revision.parser_version = bundle.parsed_result.parser_version
        revision.normalizer_version = profile.normalizer_version
        revision.chunker_version = bundle.chunking_result.chunker_version
        revision.tokenizer_name = bundle.chunking_result.tokenizer_name
        revision.tokenizer_version = bundle.chunking_result.tokenizer_version
        revision.chunk_set_hash = bundle.chunking_result.chunk_set_hash
        revision.chunk_count = len(bundle.chunking_result.chunks)
        revision.status = RevisionStatus.CHUNKS_READY.value
        revision.save(
            using=database,
            update_fields=(
                "parser_name",
                "parser_version",
                "normalizer_version",
                "chunker_version",
                "tokenizer_name",
                "tokenizer_version",
                "chunk_set_hash",
                "chunk_count",
                "status",
                "updated_at",
            ),
        )
        artifact.current_revision = revision
        artifact.save(
            using=database,
            update_fields=("current_revision", "updated_at"),
        )
        _save_job_stage(
            job,
            database=database,
            stage=IngestionStage.COMMITTED.value,
            manifest=bundle.parsed_manifest,
        )

        payload = _projection_payload(
            artifact=artifact,
            revision=revision,
            parsed_result=bundle.parsed_result,
            result=bundle.chunking_result,
            profile=profile,
        )
        if _projection_events(job=job, revision=revision, database=database):
            raise ChunkPersistenceConflictError()
        try:
            event = enqueue_projection_event(
                project=revision.project,
                target=PROJECTION_TARGET,
                aggregate_type=PROJECTION_AGGREGATE_TYPE,
                aggregate_uid=revision.uid,
                causation_uid=job.uid,
                event_type=PROJECTION_EVENT_TYPE,
                schema_version=PROJECTION_SCHEMA_VERSION,
                payload=payload,
                using=database,
            )
        except Exception:
            raise ChunkPersistenceError() from None
        if not _projection_event_matches(event, payload=payload):
            raise ChunkPersistenceConflictError()
        _save_job_stage(
            job,
            database=database,
            stage=IngestionStage.PROJECTION_ENQUEUED.value,
            manifest=bundle.parsed_manifest,
        )
        _save_job_stage(
            job,
            database=database,
            stage=IngestionStage.COMPLETED.value,
            manifest=bundle.parsed_manifest,
            terminal=True,
            now=current,
        )
        return ChunkFinalizationReceipt(
            job_uid=job.uid,
            revision_uid=revision.uid,
            outbox_event_uid=event.uid,
            version=job.version,
            idempotent=False,
        )


def _reconciliation_chunks(
    *,
    revision: ArtifactRevision,
    result: ChunkingResult,
    database: str,
) -> tuple[int, int, set[str]]:
    persisted = list(
        KnowledgeChunk.objects.using(database)
        .filter(revision=revision)
        .order_by("ordinal")
    )
    by_ordinal = {chunk.ordinal: chunk for chunk in persisted}
    issues: set[str] = set()
    resume_offset = 0
    prefix_open = True
    for draft in result.chunks:
        chunk = by_ordinal.get(draft.ordinal)
        if chunk is None:
            issues.add("missing_chunks")
            prefix_open = False
            continue
        expected = _expected_chunk_values(
            draft=draft,
            project_id=revision.project_id,
            revision_id=revision.uid,
        )
        if not _chunk_matches(chunk, expected):
            issues.add("chunk_identity_conflict")
            prefix_open = False
            continue
        if prefix_open:
            resume_offset += 1
    expected_ordinals = set(range(len(result.chunks)))
    if set(by_ordinal) - expected_ordinals:
        issues.add("extra_chunks")
    return len(persisted), resume_offset, issues


def reconcile_chunk_persistence(
    *,
    job_uid: uuid.UUID | str,
    parsed_result: ParsedArtifactResult,
    parsed_manifest: ArtifactManifest,
    chunking_result: ChunkingResult,
    using: str | None = None,
) -> ChunkReconciliationReport:
    """Return a deterministic, read-only crash-recovery consistency report."""

    canonical_uid = _validated_job_uid(job_uid)
    bundle = _validated_bundle(
        parsed_result=parsed_result,
        parsed_manifest=parsed_manifest,
        chunking_result=chunking_result,
    )
    database = _database_alias(using)
    with transaction.atomic(using=database):
        artifact, revision, job = _locked_graph(job_uid=canonical_uid, database=database)
        profile = _require_processing_identity(
            artifact=artifact,
            revision=revision,
            job=job,
            bundle=bundle,
            allow_completed=True,
        )
        persisted_count, resume_offset, issues = _reconciliation_chunks(
            revision=revision,
            result=bundle.chunking_result,
            database=database,
        )
        if revision.parsed_manifest != bundle.parsed_manifest_json:
            issues.add("parsed_manifest_drift")
        expected_manifest = _manifest_reference(bundle.parsed_manifest)
        checkpoint_manifest = (
            job.checkpoint.get("manifest_uid"),
            job.checkpoint.get("manifest_sha256"),
        )
        if (
            job.checkpoint.get("batch_offset") != resume_offset
            or checkpoint_manifest not in ((None, None), expected_manifest)
            or (resume_offset > 0 and checkpoint_manifest != expected_manifest)
        ):
            issues.add("checkpoint_drift")

        payload = _projection_payload(
            artifact=artifact,
            revision=revision,
            parsed_result=bundle.parsed_result,
            result=bundle.chunking_result,
            profile=profile,
        )
        events = _projection_events(
            job=job,
            revision=revision,
            database=database,
        )
        all_causation_events = list(
            ProjectionOutboxEvent.objects.using(database).filter(causation_uid=job.uid)
        )
        exact_event = (
            len(events) == 1
            and _projection_event_matches(events[0], payload=payload)
            and events[0].status == ProjectionOutboxStatus.PENDING
            and len(all_causation_events) == 1
        )
        completed = (
            revision.status == RevisionStatus.CHUNKS_READY.value
            and job.status == IngestionJobStatus.SUCCEEDED.value
            and job.stage == IngestionStage.COMPLETED.value
        )
        if completed:
            if (
                artifact.current_revision_id != revision.uid
                or revision.chunk_count != len(bundle.chunking_result.chunks)
                or revision.chunk_set_hash != bundle.chunking_result.chunk_set_hash
            ):
                issues.add("current_revision_drift")
            if not exact_event:
                issues.add("projection_event_drift")
            if any(
                value is not None
                for value in (
                    job.lease_owner,
                    job.lease_token,
                    job.lease_expires_at,
                    job.heartbeat_at,
                )
            ):
                issues.add("job_state_drift")
        else:
            if artifact.current_revision_id == revision.uid:
                issues.add("current_revision_drift")
            if all_causation_events:
                issues.add("projection_event_drift")
            if (
                job.status == IngestionJobStatus.SUCCEEDED.value
                or job.stage == IngestionStage.COMPLETED.value
                or revision.status == RevisionStatus.CHUNKS_READY.value
                or artifact.current_revision_id == revision.uid
                or bool(all_causation_events)
            ):
                issues.add("job_state_drift")

        issue_codes = tuple(sorted(issues))
        return ChunkReconciliationReport(
            job_uid=job.uid,
            revision_uid=revision.uid,
            expected_count=len(bundle.chunking_result.chunks),
            persisted_count=persisted_count,
            resume_offset=resume_offset,
            issue_codes=issue_codes,
            finalizable=not issue_codes and resume_offset == len(bundle.chunking_result.chunks),
            completed=completed and not issue_codes,
        )


__all__ = [
    "MAX_CHUNK_BATCH_SIZE",
    "MAX_PARSED_DOCUMENT_BYTES",
    "PROJECTION_AGGREGATE_TYPE",
    "PROJECTION_EVENT_TYPE",
    "PROJECTION_SCHEMA_VERSION",
    "PROJECTION_TARGET",
    "ChunkBatchReceipt",
    "ChunkFinalizationReceipt",
    "ChunkPersistenceConflictError",
    "ChunkPersistenceError",
    "ChunkPersistenceLeaseRejectedError",
    "ChunkPersistenceStateError",
    "ChunkPersistenceValidationError",
    "ChunkPersistenceVersionConflictError",
    "ChunkReconciliationReport",
    "finalize_chunk_persistence",
    "persist_chunk_batch",
    "reconcile_chunk_persistence",
]
