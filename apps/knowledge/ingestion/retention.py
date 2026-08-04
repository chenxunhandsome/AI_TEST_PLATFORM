"""Exact-object retention cleanup for WP-201 ingestion artifacts.

The service never lists a storage prefix and never accepts a storage key from
an operator.  It derives one validated manifest from an immutable database
reference, restricts cleanup to terminal jobs that cannot be resumed, and
leaves all database evidence unchanged.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from django.db import router
from django.utils import timezone

from apps.knowledge.artifacts import (
    ArtifactManifest,
    ArtifactStorageAdapter,
    ArtifactType,
    derive_storage_key,
)
from apps.knowledge.contracts import IngestionJobStatus, IngestionStage
from apps.knowledge.ingestion.upload_security import UploadIngestionConfig
from apps.knowledge.models import ArtifactRevision, IngestionJob


class RetentionObjectKind(str, Enum):
    """Closed cleanup targets supported by the WP-201 runbook."""

    QUARANTINE = "quarantine"
    PERMANENT_ORPHAN = "permanent_orphan"


class RetentionValidationError(RuntimeError):
    """Fixed, input-free retention gate failure."""

    def __init__(self) -> None:
        super().__init__("Knowledge retention cleanup is not eligible.")


class RetentionStorageError(RuntimeError):
    """Fixed storage failure that retains no backend exception material."""

    def __init__(self) -> None:
        super().__init__("Knowledge retention storage cleanup failed.")


@dataclass(frozen=True, slots=True)
class RetentionCandidate:
    """Safe dry-run projection; manifests and storage coordinates are omitted."""

    job_uid: uuid.UUID
    job_version: int
    object_kind: RetentionObjectKind
    completed_at: datetime


@dataclass(frozen=True, slots=True)
class RetentionCleanupReceipt:
    """Safe exact-object cleanup result."""

    job_uid: uuid.UUID
    job_version: int
    object_kind: RetentionObjectKind
    result_code: str

    def __post_init__(self) -> None:
        if self.result_code not in {"deleted", "already_absent"}:
            raise RetentionValidationError()


@dataclass(frozen=True, slots=True)
class _RetentionSnapshot:
    candidate: RetentionCandidate
    manifest: ArtifactManifest
    status: str
    stage: str


def _canonical_job_uid(value: uuid.UUID | str) -> uuid.UUID:
    if type(value) is uuid.UUID:
        return value
    if type(value) is not str:
        raise RetentionValidationError()
    try:
        canonical = uuid.UUID(value)
    except (AttributeError, ValueError):
        raise RetentionValidationError() from None
    if value != str(canonical):
        raise RetentionValidationError()
    return canonical


def _canonical_cutoff(value: datetime) -> datetime:
    if type(value) is not datetime or timezone.is_naive(value):
        raise RetentionValidationError()
    return value


def _canonical_kind(value: RetentionObjectKind) -> RetentionObjectKind:
    if type(value) is not RetentionObjectKind:
        raise RetentionValidationError()
    return value


def _database_alias(using: str | None) -> str:
    if using is not None and (type(using) is not str or not using):
        raise RetentionValidationError()
    return using or router.db_for_write(IngestionJob)


def _validate_job_family(job: IngestionJob, config: UploadIngestionConfig) -> ArtifactManifest:
    if (
        job.project_id is None
        or job.artifact_id is None
        or job.revision_id is None
        or job.artifact.project_id != job.project_id
        or job.revision.project_id != job.project_id
        or job.revision.artifact_id != job.artifact_id
        or job.lease_owner is not None
        or job.lease_token is not None
        or job.lease_expires_at is not None
        or job.heartbeat_at is not None
    ):
        raise RetentionValidationError()
    try:
        manifest = ArtifactManifest.model_validate(job.quarantine_manifest)
    except Exception:
        raise RetentionValidationError() from None
    if (
        manifest.project_uid != job.project.uid
        or manifest.artifact_type is not ArtifactType.SOURCE_RAW
        or manifest.storage_alias != config.quarantine_alias
        or manifest.sha256 != job.revision.raw_content_hash
        or manifest.size_bytes != job.revision.raw_size
    ):
        raise RetentionValidationError()
    return manifest


def _permanent_orphan_manifest(
    *,
    job: IngestionJob,
    quarantine_manifest: ArtifactManifest,
    config: UploadIngestionConfig,
    database: str,
) -> ArtifactManifest:
    revision = job.revision
    if (
        job.status != IngestionJobStatus.CANCELLED.value
        or job.stage != IngestionStage.SECURITY_VALIDATED.value
        or revision.raw_manifest is not None
        or type(revision.detected_mime) is not str
        or not revision.detected_mime
    ):
        raise RetentionValidationError()
    storage_key = derive_storage_key(
        project_uid=job.project.uid,
        artifact_type=ArtifactType.SOURCE_RAW,
        artifact_uid=quarantine_manifest.artifact_uid,
        sha256=quarantine_manifest.sha256,
    )
    manifest = ArtifactManifest(
        artifact_uid=quarantine_manifest.artifact_uid,
        project_uid=job.project.uid,
        artifact_type=ArtifactType.SOURCE_RAW,
        storage_alias=config.permanent_alias,
        storage_key=storage_key,
        sha256=quarantine_manifest.sha256,
        size_bytes=quarantine_manifest.size_bytes,
        content_type=revision.detected_mime,
        created_at=quarantine_manifest.created_at,
    )
    referenced = ArtifactRevision.objects.using(database).filter(
        raw_manifest__storage_alias=manifest.storage_alias,
        raw_manifest__storage_key=manifest.storage_key,
    )
    if referenced.exists():
        raise RetentionValidationError()
    return manifest


def _snapshot_candidate(
    *,
    job_uid: uuid.UUID | str,
    object_kind: RetentionObjectKind,
    cutoff: datetime,
    config: UploadIngestionConfig,
    using: str | None,
) -> _RetentionSnapshot:
    canonical_uid = _canonical_job_uid(job_uid)
    canonical_kind = _canonical_kind(object_kind)
    canonical_cutoff = _canonical_cutoff(cutoff)
    if type(config) is not UploadIngestionConfig:
        raise RetentionValidationError()
    database = _database_alias(using)
    try:
        job = (
            IngestionJob.objects.using(database)
            .select_related("project", "artifact", "revision")
            .get(pk=canonical_uid)
        )
    except IngestionJob.DoesNotExist:
        raise RetentionValidationError() from None
    if (
        job.completed_at is None
        or job.completed_at > canonical_cutoff
        or job.status
        not in {
            IngestionJobStatus.CANCELLED.value,
            IngestionJobStatus.SUCCEEDED.value,
        }
    ):
        raise RetentionValidationError()
    quarantine_manifest = _validate_job_family(job, config)
    if canonical_kind is RetentionObjectKind.QUARANTINE:
        manifest = quarantine_manifest
    else:
        manifest = _permanent_orphan_manifest(
            job=job,
            quarantine_manifest=quarantine_manifest,
            config=config,
            database=database,
        )
    return _RetentionSnapshot(
        candidate=RetentionCandidate(
            job_uid=job.uid,
            job_version=job.version,
            object_kind=canonical_kind,
            completed_at=job.completed_at,
        ),
        manifest=manifest,
        status=job.status,
        stage=job.stage,
    )


def plan_retention_cleanup(
    *,
    job_uid: uuid.UUID | str,
    object_kind: RetentionObjectKind,
    cutoff: datetime,
    config: UploadIngestionConfig = UploadIngestionConfig(),
    using: str | None = None,
) -> RetentionCandidate:
    """Validate one candidate without resolving or touching object storage."""

    return _snapshot_candidate(
        job_uid=job_uid,
        object_kind=object_kind,
        cutoff=cutoff,
        config=config,
        using=using,
    ).candidate


def execute_retention_cleanup(
    *,
    job_uid: uuid.UUID | str,
    object_kind: RetentionObjectKind,
    cutoff: datetime,
    expected_job_version: int,
    config: UploadIngestionConfig = UploadIngestionConfig(),
    storage: ArtifactStorageAdapter | None = None,
    using: str | None = None,
) -> RetentionCleanupReceipt:
    """Delete exactly one eligible object after repeating every dry-run gate."""

    if type(expected_job_version) is not int or expected_job_version < 1:
        raise RetentionValidationError()
    snapshot = _snapshot_candidate(
        job_uid=job_uid,
        object_kind=object_kind,
        cutoff=cutoff,
        config=config,
        using=using,
    )
    if snapshot.candidate.job_version != expected_job_version:
        raise RetentionValidationError()
    adapter = storage or ArtifactStorageAdapter()
    if type(adapter) is not ArtifactStorageAdapter:
        raise RetentionValidationError()
    try:
        deleted = adapter.delete(manifest=snapshot.manifest)
    except Exception:
        raise RetentionStorageError() from None

    database = _database_alias(using)
    postflight = (
        IngestionJob.objects.using(database)
        .filter(pk=snapshot.candidate.job_uid)
        .values("version", "status", "stage", "completed_at")
        .first()
    )
    if postflight != {
        "version": snapshot.candidate.job_version,
        "status": snapshot.status,
        "stage": snapshot.stage,
        "completed_at": snapshot.candidate.completed_at,
    }:
        raise RetentionValidationError()
    return RetentionCleanupReceipt(
        job_uid=snapshot.candidate.job_uid,
        job_version=snapshot.candidate.job_version,
        object_kind=snapshot.candidate.object_kind,
        result_code="deleted" if deleted else "already_absent",
    )


__all__ = [
    "RetentionCandidate",
    "RetentionCleanupReceipt",
    "RetentionObjectKind",
    "RetentionStorageError",
    "RetentionValidationError",
    "execute_retention_cleanup",
    "plan_retention_cleanup",
]
