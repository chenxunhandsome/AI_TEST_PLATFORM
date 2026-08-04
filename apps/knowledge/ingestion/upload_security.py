"""Bounded upload receipt and isolated security promotion for WP-201.

This module is an internal application service.  It accepts only caller-owned
binary streams and explicit adapters/registries, keeps storage work outside
database transactions, and persists only reference manifests and safe error
evidence.
"""

from __future__ import annotations

import copy
import hashlib
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone as datetime_timezone
from enum import Enum
from typing import BinaryIO, Protocol

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, router, transaction
from django.utils import timezone

from apps.core.identifiers import UUID7ValidationError, generate_uuid7, parse_uuid7
from apps.knowledge.artifacts import (
    ARTIFACT_HARD_MAX_BYTES,
    ARTIFACT_STREAM_CHUNK_BYTES,
    ArtifactIntegrityError,
    ArtifactManifest,
    ArtifactStorageAdapter,
    ArtifactStorageError,
    ArtifactStorageValidationError,
    ArtifactType,
)
from apps.knowledge.contracts import (
    ArtifactKind,
    ArtifactStatus,
    IngestionCheckpoint,
    IngestionJobStatus,
    IngestionJobType,
    IngestionStage,
    IngestionStats,
    KnowledgeContractValidationError,
    MAX_RAW_CONTENT_BYTES,
    ProcessingProfile,
    RevisionStatus,
    SAFE_VERSION_PATTERN,
    SourceStatus,
    SourceType,
    canonicalize_title,
    compute_ingestion_request_fingerprint,
    compute_revision_identity_hash,
)
from apps.knowledge.ingestion.state_machine import (
    DEFAULT_INGESTION_LEASE_CONFIG,
    IngestionLeaseConfig,
    IngestionLeaseRejectedError,
    IngestionTransitionError,
    IngestionValidationError,
    IngestionVersionConflictError,
    compute_ingestion_error_digest,
    retry_ingestion_job,
)
from apps.knowledge.model_support import sanitize_display_filename
from apps.knowledge.models import (
    ArtifactRevision,
    IngestionJob,
    KnowledgeArtifact,
    KnowledgeSource,
)
from apps.projects.models import Project


_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$", re.ASCII)
_MIME_RE = re.compile(
    r"^[!#$%&'*+.^_`|~0-9a-z-]+/[!#$%&'*+.^_`|~0-9a-z-]+$",
    re.ASCII,
)
_WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$", re.ASCII)
_VERSION_RE = re.compile(SAFE_VERSION_PATTERN, re.ASCII)

_MIME_BY_EXTENSION = {
    "pdf": frozenset(("application/pdf",)),
    "docx": frozenset(
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",)
    ),
    "xlsx": frozenset(
        ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",)
    ),
    "csv": frozenset(("text/csv", "application/csv")),
    "txt": frozenset(("text/plain",)),
    "md": frozenset(("text/markdown", "text/plain")),
    "markdown": frozenset(("text/markdown", "text/plain")),
    "html": frozenset(("text/html",)),
    "htm": frozenset(("text/html",)),
    "json": frozenset(("application/json", "text/json")),
    "yaml": frozenset(("application/yaml", "application/x-yaml", "text/yaml")),
    "yml": frozenset(("application/yaml", "application/x-yaml", "text/yaml")),
    "png": frozenset(("image/png",)),
    "jpg": frozenset(("image/jpeg",)),
    "jpeg": frozenset(("image/jpeg",)),
}
_DANGEROUS_EXTENSIONS = frozenset(
    (
        "app",
        "bat",
        "bin",
        "cmd",
        "com",
        "cpl",
        "dll",
        "docm",
        "exe",
        "hta",
        "jar",
        "js",
        "jse",
        "lnk",
        "msi",
        "msp",
        "pif",
        "ps1",
        "scr",
        "sh",
        "sys",
        "vbe",
        "vbs",
        "xlsm",
        "xltm",
    )
)


class UploadSecurityError(RuntimeError):
    """Base error with a fixed diagnostic safe for an API boundary."""


class UploadValidationError(UploadSecurityError):
    def __init__(self) -> None:
        super().__init__("Upload request is invalid.")


class UploadCompensationError(UploadSecurityError):
    def __init__(self) -> None:
        super().__init__("Upload compensation could not be confirmed.")


class UploadIdempotencyConflictError(UploadSecurityError):
    def __init__(self) -> None:
        super().__init__("Upload idempotency conflict.")


class ContainerVerdict(str, Enum):
    SAFE = "safe"
    UNSAFE = "unsafe"
    UNKNOWN = "unknown"


class MalwareVerdict(str, Enum):
    CLEAN = "clean"
    MALWARE = "malware"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class MimeDetectionResult:
    detected_mime: str
    container_verdict: ContainerVerdict

    def __post_init__(self) -> None:
        if (
            type(self.detected_mime) is not str
            or _MIME_RE.fullmatch(self.detected_mime) is None
            or self.detected_mime != self.detected_mime.lower()
            or type(self.container_verdict) is not ContainerVerdict
        ):
            raise UploadValidationError()


@dataclass(frozen=True, slots=True)
class MalwareScanResult:
    verdict: MalwareVerdict

    def __post_init__(self) -> None:
        if type(self.verdict) is not MalwareVerdict:
            raise UploadValidationError()


class MimeDetector(Protocol):
    def detect(
        self,
        stream: BinaryIO,
        *,
        display_filename: str,
    ) -> MimeDetectionResult: ...


class MalwareScanner(Protocol):
    def scan(
        self,
        stream: BinaryIO,
        *,
        detected_mime: str,
    ) -> MalwareScanResult: ...


@dataclass(frozen=True, slots=True)
class UploadSecurityRegistry:
    mime_policy_version: str
    security_policy_version: str
    detector: MimeDetector | None
    scanner: MalwareScanner | None

    def __post_init__(self) -> None:
        if not _is_safe_version(self.mime_policy_version) or not _is_safe_version(
            self.security_policy_version
        ):
            raise UploadValidationError()


@dataclass(frozen=True, slots=True)
class UploadIngestionConfig:
    max_upload_bytes: int = 50 * 1024 * 1024
    quarantine_alias: str = "knowledge_quarantine"
    permanent_alias: str = "knowledge_raw"

    def __post_init__(self) -> None:
        if (
            type(self.max_upload_bytes) is not int
            or not 1
            <= self.max_upload_bytes
            <= min(MAX_RAW_CONTENT_BYTES, ARTIFACT_HARD_MAX_BYTES)
            or type(self.quarantine_alias) is not str
            or _ALIAS_RE.fullmatch(self.quarantine_alias) is None
            or type(self.permanent_alias) is not str
            or _ALIAS_RE.fullmatch(self.permanent_alias) is None
            or self.quarantine_alias == self.permanent_alias
        ):
            raise UploadValidationError()


@dataclass(frozen=True, slots=True)
class UploadReceipt:
    job_uid: uuid.UUID
    artifact_uid: uuid.UUID
    revision_uid: uuid.UUID
    status: str
    deduplicated: bool
    version: int = 1

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version < 1:
            raise UploadValidationError()


@dataclass(frozen=True, slots=True)
class UploadSecurityResult:
    job_uid: uuid.UUID
    status: str
    stage: str
    version: int
    cleanup_required: bool = False


@dataclass(frozen=True, slots=True)
class _DatabaseReceipt:
    receipt: UploadReceipt
    retained_uploaded_manifest: bool


@dataclass(frozen=True, slots=True)
class _SecuritySnapshot:
    job_uid: uuid.UUID
    revision_uid: uuid.UUID
    project_uid: uuid.UUID
    quarantine_manifest: ArtifactManifest
    display_filename: str
    raw_content_hash: str
    raw_size: int
    processing_profile: dict[str, object]
    detected_mime: str | None
    stage: str
    version: int


class _HashingUploadStream:
    """Hash a caller stream while preserving the adapter's fixed read size."""

    def __init__(self, source: object) -> None:
        reader = getattr(source, "read", None)
        if not callable(reader):
            raise UploadValidationError()
        self._reader = reader
        self._digest = hashlib.sha256()
        self.size_bytes = 0
        self.finished = False

    @property
    def sha256(self) -> str:
        return self._digest.hexdigest()

    def read(self, size: int = -1) -> bytes:
        if size != ARTIFACT_STREAM_CHUNK_BYTES:
            raise UploadValidationError()
        try:
            raw = self._reader(size)
        except Exception:
            raise UploadValidationError() from None
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise UploadValidationError()
        chunk = bytes(raw)
        if len(chunk) > ARTIFACT_STREAM_CHUNK_BYTES:
            raise UploadValidationError()
        if not chunk:
            self.finished = True
            return b""
        self._digest.update(chunk)
        self.size_bytes += len(chunk)
        return chunk


class _ControlledReadStream:
    """Expose only bounded binary reads to security capabilities."""

    def __init__(self, source: object) -> None:
        reader = getattr(source, "read", None)
        if not callable(reader):
            raise ArtifactStorageValidationError("Stored stream is unavailable")
        self._reader = reader

    def read(self, size: int = -1) -> bytes:
        if type(size) is not int or not 1 <= size <= ARTIFACT_STREAM_CHUNK_BYTES:
            raise ArtifactStorageValidationError("Security stream read is not bounded")
        try:
            raw = self._reader(size)
        except Exception as exc:
            raise ArtifactStorageValidationError("Security stream could not be read") from exc
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise ArtifactStorageValidationError("Security stream did not return bytes")
        chunk = bytes(raw)
        if len(chunk) > size:
            raise ArtifactStorageValidationError("Security stream returned too many bytes")
        return chunk


class _SafeFailureEvidence(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _is_safe_version(value: object) -> bool:
    return type(value) is str and _VERSION_RE.fullmatch(value) is not None


def _database_alias(using: str | None) -> str:
    return using or router.db_for_write(IngestionJob)


def _utc_now(value: datetime | None) -> datetime:
    current = timezone.now() if value is None else value
    if not isinstance(current, datetime) or timezone.is_naive(current):
        raise UploadValidationError()
    return current.astimezone(datetime_timezone.utc)


def _validated_idempotency_digest(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise UploadValidationError()
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise UploadValidationError() from None
    if (
        not encoded
        or len(encoded) > 512
        or any(unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in value)
    ):
        raise UploadValidationError()
    return hashlib.sha256(encoded).hexdigest()


def _validated_profile(value: object) -> ProcessingProfile:
    try:
        return ProcessingProfile.model_validate(value)
    except Exception:
        raise UploadValidationError() from None


def _validated_artifact_kind(value: object) -> str:
    try:
        return ArtifactKind.parse(value).value
    except KnowledgeContractValidationError:
        raise UploadValidationError() from None


def _validated_display_and_title(filename: object, title: object) -> tuple[str, str]:
    try:
        display_filename = sanitize_display_filename(filename)
        if title is None:
            derived = display_filename.rsplit(".", 1)[0] or display_filename
            canonical_title = canonicalize_title(derived)
        else:
            canonical_title = canonicalize_title(title)
    except (KnowledgeContractValidationError, ValidationError, TypeError, ValueError):
        raise UploadValidationError() from None
    return display_filename, canonical_title


def _validated_project_and_user(
    *,
    project: object,
    requested_by: object,
    database: str,
) -> tuple[Project, object]:
    user_model = get_user_model()
    if (
        not isinstance(project, Project)
        or project.pk is None
        or project._state.db not in (None, database)
        or not isinstance(requested_by, user_model)
        or requested_by.pk is None
        or requested_by._state.db not in (None, database)
    ):
        raise UploadValidationError()
    persisted_project = (
        Project.objects.using(database).filter(pk=project.pk, uid=project.uid).first()
    )
    persisted_user = (
        user_model.objects.using(database).filter(pk=requested_by.pk, is_active=True).first()
    )
    if persisted_project is None or persisted_user is None:
        raise UploadValidationError()
    try:
        parse_uuid7(persisted_project.uid)
    except (TypeError, UUID7ValidationError):
        raise UploadValidationError() from None
    return persisted_project, persisted_user


def _validated_explicit_artifact_uid(
    *,
    artifact_uid: object,
    project: Project,
    database: str,
) -> uuid.UUID | None:
    if artifact_uid is None:
        return None
    try:
        canonical_uid = parse_uuid7(artifact_uid)
    except (TypeError, UUID7ValidationError):
        raise UploadValidationError() from None
    artifact = (
        KnowledgeArtifact.objects.using(database)
        .select_related("source")
        .filter(pk=canonical_uid, project=project)
        .first()
    )
    if (
        artifact is None
        or artifact.status != ArtifactStatus.ACTIVE.value
        or artifact.source.source_type != SourceType.UPLOAD.value
        or artifact.source.source_key != "manual_upload"
        or artifact.source.status != SourceStatus.ACTIVE.value
    ):
        raise UploadValidationError()
    return canonical_uid


def _candidate_manifest(
    *,
    stream: _HashingUploadStream,
    project_uid: uuid.UUID,
    artifact_uid: uuid.UUID,
    created_at: datetime,
    storage_alias: str,
) -> ArtifactManifest | None:
    if not stream.finished:
        return None
    try:
        return ArtifactManifest(
            artifact_uid=artifact_uid,
            project_uid=project_uid,
            artifact_type=ArtifactType.SOURCE_RAW,
            storage_alias=storage_alias,
            storage_key=(
                f"projects/{project_uid}/artifacts/{ArtifactType.SOURCE_RAW.value}/"
                f"{artifact_uid}/{stream.sha256}"
            ),
            sha256=stream.sha256,
            size_bytes=stream.size_bytes,
            content_type="application/octet-stream",
            created_at=created_at,
        )
    except Exception:
        return None


def _compensate_exact(
    *,
    storage: ArtifactStorageAdapter,
    manifest: ArtifactManifest,
) -> None:
    try:
        storage.delete(manifest=manifest)
    except Exception:
        raise UploadCompensationError() from None


def receive_upload(
    *,
    stream: BinaryIO,
    filename: str,
    title: str | None,
    processing_profile: object,
    project: Project,
    requested_by: object,
    quarantine_storage: ArtifactStorageAdapter,
    config: UploadIngestionConfig,
    declared_length: int | None = None,
    idempotency_key: str | None = None,
    artifact_uid: uuid.UUID | str | None = None,
    artifact_kind: ArtifactKind | str = ArtifactKind.DOCUMENT,
    now: datetime | None = None,
    using: str | None = None,
) -> UploadReceipt:
    """Stream one request into quarantine, then create a short DB receipt."""

    if not isinstance(config, UploadIngestionConfig) or not isinstance(
        quarantine_storage, ArtifactStorageAdapter
    ):
        raise UploadValidationError()
    if declared_length is not None and (
        type(declared_length) is not int
        or declared_length < 0
        or declared_length > config.max_upload_bytes
    ):
        raise UploadValidationError()

    database = _database_alias(using)
    persisted_project, persisted_user = _validated_project_and_user(
        project=project,
        requested_by=requested_by,
        database=database,
    )
    display_filename, canonical_title = _validated_display_and_title(filename, title)
    profile = _validated_profile(processing_profile)
    canonical_kind = _validated_artifact_kind(artifact_kind)
    idempotency_digest = _validated_idempotency_digest(idempotency_key)
    explicit_artifact_uid = _validated_explicit_artifact_uid(
        artifact_uid=artifact_uid,
        project=persisted_project,
        database=database,
    )
    current = _utc_now(now)
    quarantine_artifact_uid = generate_uuid7()
    guarded_stream = _HashingUploadStream(stream)

    try:
        manifest = quarantine_storage.put(
            stream=guarded_stream,
            project_uid=persisted_project.uid,
            artifact_type=ArtifactType.SOURCE_RAW,
            artifact_uid=quarantine_artifact_uid,
            created_at=current,
            content_type="application/octet-stream",
            storage_alias=config.quarantine_alias,
            max_bytes=config.max_upload_bytes,
        )
    except Exception:
        candidate = _candidate_manifest(
            stream=guarded_stream,
            project_uid=persisted_project.uid,
            artifact_uid=quarantine_artifact_uid,
            created_at=current,
            storage_alias=config.quarantine_alias,
        )
        if candidate is not None:
            _compensate_exact(storage=quarantine_storage, manifest=candidate)
        raise UploadValidationError() from None

    if manifest.size_bytes == 0:
        _compensate_exact(storage=quarantine_storage, manifest=manifest)
        raise UploadValidationError()

    try:
        database_result = _create_or_reuse_upload_receipt(
            manifest=manifest,
            display_filename=display_filename,
            title=canonical_title,
            profile=profile,
            project=persisted_project,
            requested_by=persisted_user,
            artifact_uid=explicit_artifact_uid,
            artifact_kind=canonical_kind,
            idempotency_digest=idempotency_digest,
            now=current,
            using=database,
        )
    except UploadIdempotencyConflictError:
        _compensate_exact(storage=quarantine_storage, manifest=manifest)
        raise
    except Exception:
        _compensate_exact(storage=quarantine_storage, manifest=manifest)
        raise UploadValidationError() from None

    if not database_result.retained_uploaded_manifest:
        _compensate_exact(storage=quarantine_storage, manifest=manifest)
    return database_result.receipt


def _manual_source(
    *,
    project: Project,
    requested_by: object,
    database: str,
) -> KnowledgeSource:
    source, _ = KnowledgeSource.objects.using(database).get_or_create(
        project=project,
        source_type=SourceType.UPLOAD.value,
        source_key="manual_upload",
        defaults={
            "display_name": "Manual upload",
            "status": SourceStatus.ACTIVE.value,
            "created_by": requested_by,
        },
    )
    if (
        source.project_id != project.pk
        or source.source_type != SourceType.UPLOAD.value
        or source.source_key != "manual_upload"
        or source.status != SourceStatus.ACTIVE.value
        or source.base_url is not None
        or source.auth_ref_id is not None
        or source.tombstoned_at is not None
    ):
        raise UploadValidationError()
    return source


def _implicit_artifact(
    *,
    project: Project,
    source: KnowledgeSource,
    external_id: str,
    artifact_kind: str,
    title: str,
    requested_by: object,
    database: str,
) -> KnowledgeArtifact:
    external_id_hash = hashlib.sha256(external_id.encode("utf-8")).hexdigest()
    artifact = (
        KnowledgeArtifact.objects.using(database)
        .filter(source=source, external_id_hash=external_id_hash)
        .first()
    )
    if artifact is None:
        try:
            with transaction.atomic(using=database):
                artifact = KnowledgeArtifact.objects.using(database).create(
                    project=project,
                    source=source,
                    external_id=external_id,
                    artifact_kind=artifact_kind,
                    title=title,
                    status=ArtifactStatus.ACTIVE.value,
                    created_by=requested_by,
                )
        except IntegrityError:
            artifact = (
                KnowledgeArtifact.objects.using(database)
                .filter(source=source, external_id_hash=external_id_hash)
                .first()
            )
    if (
        artifact is None
        or artifact.project_id != project.pk
        or artifact.source_id != source.uid
        or artifact.external_id != external_id
        or artifact.status != ArtifactStatus.ACTIVE.value
    ):
        raise UploadValidationError()
    return artifact


def _locked_explicit_artifact(
    *,
    artifact_uid: uuid.UUID,
    project: Project,
    source: KnowledgeSource,
    database: str,
) -> KnowledgeArtifact:
    artifact = (
        KnowledgeArtifact.objects.using(database)
        .select_for_update()
        .filter(pk=artifact_uid, project=project, source=source)
        .first()
    )
    if artifact is None or artifact.status != ArtifactStatus.ACTIVE.value:
        raise UploadValidationError()
    return artifact


def _create_or_reuse_upload_receipt(
    *,
    manifest: ArtifactManifest,
    display_filename: str,
    title: str,
    profile: ProcessingProfile,
    project: Project,
    requested_by: object,
    artifact_uid: uuid.UUID | None,
    artifact_kind: str,
    idempotency_digest: str | None,
    now: datetime,
    using: str,
) -> _DatabaseReceipt:
    """Create or reuse Source/Artifact/Revision/Job in one short transaction."""

    database = using
    profile_payload = profile.model_dump(mode="json")
    profile_hash = profile.canonical_hash
    identity_hash = compute_revision_identity_hash(
        raw_content_sha256=manifest.sha256,
        processing_profile_sha256=profile_hash,
    )
    with transaction.atomic(using=database):
        source = _manual_source(
            project=project,
            requested_by=requested_by,
            database=database,
        )
        fingerprint = compute_ingestion_request_fingerprint(
            project_uid=str(project.uid),
            source_uid=str(source.uid),
            artifact_uid_or_null=(None if artifact_uid is None else str(artifact_uid)),
            raw_content_sha256=manifest.sha256,
            raw_size_bytes=manifest.size_bytes,
            processing_profile_sha256=profile_hash,
            title=title,
        )

        if idempotency_digest is not None:
            existing = (
                IngestionJob.objects.using(database)
                .filter(project=project, idempotency_key_digest=idempotency_digest)
                .first()
            )
            if existing is not None:
                if existing.request_fingerprint != fingerprint:
                    raise UploadIdempotencyConflictError()
                if existing.artifact_id is None or existing.revision_id is None:
                    raise UploadValidationError()
                return _DatabaseReceipt(
                    receipt=_receipt_from_job(existing, deduplicated=True),
                    retained_uploaded_manifest=(
                        existing.quarantine_manifest == manifest.model_dump(mode="json")
                    ),
                )

        if artifact_uid is None:
            artifact = _implicit_artifact(
                project=project,
                source=source,
                external_id=f"sha256:{manifest.sha256}",
                artifact_kind=artifact_kind,
                title=title,
                requested_by=requested_by,
                database=database,
            )
            artifact = (
                KnowledgeArtifact.objects.using(database)
                .select_for_update()
                .get(pk=artifact.uid)
            )
        else:
            artifact = _locked_explicit_artifact(
                artifact_uid=artifact_uid,
                project=project,
                source=source,
                database=database,
            )

        revision = (
            ArtifactRevision.objects.using(database)
            .filter(artifact=artifact, identity_hash=identity_hash)
            .first()
        )
        if revision is None:
            revision = ArtifactRevision.objects.using(database).create(
                project=project,
                artifact=artifact,
                revision_number=artifact.next_revision_number,
                raw_content_hash=manifest.sha256,
                raw_size=manifest.size_bytes,
                processing_profile=profile_payload,
                display_filename=display_filename,
                status=RevisionStatus.PENDING_SECURITY.value,
                created_by=requested_by,
            )
            artifact.next_revision_number += 1
            artifact.save(using=database, update_fields=("next_revision_number", "updated_at"))
        else:
            revision = (
                ArtifactRevision.objects.using(database)
                .select_for_update()
                .get(pk=revision.uid)
            )

        if idempotency_digest is not None:
            existing = (
                IngestionJob.objects.using(database)
                .filter(project=project, idempotency_key_digest=idempotency_digest)
                .first()
            )
            if existing is not None:
                if existing.request_fingerprint != fingerprint:
                    raise UploadIdempotencyConflictError()
                return _DatabaseReceipt(
                    receipt=_receipt_from_job(existing, deduplicated=True),
                    retained_uploaded_manifest=(
                        existing.quarantine_manifest == manifest.model_dump(mode="json")
                    ),
                )

        existing_job = None
        if idempotency_digest is None:
            existing_job = (
                IngestionJob.objects.using(database)
                .filter(
                    project=project,
                    source=source,
                    artifact=artifact,
                    revision=revision,
                    job_type=IngestionJobType.UPLOAD.value,
                    request_fingerprint=fingerprint,
                )
                .order_by("created_at", "uid")
                .first()
            )
        if existing_job is not None:
            return _DatabaseReceipt(
                receipt=_receipt_from_job(existing_job, deduplicated=True),
                retained_uploaded_manifest=(
                    existing_job.quarantine_manifest == manifest.model_dump(mode="json")
                ),
            )

        checkpoint = IngestionCheckpoint(
            stage=IngestionStage.QUARANTINED,
            manifest_uid=str(manifest.artifact_uid),
            manifest_sha256=manifest.sha256,
            expected_version=1,
        ).model_dump(mode="json")
        stats = IngestionStats(bytes_received=manifest.size_bytes).model_dump(mode="json")
        try:
            with transaction.atomic(using=database):
                job = IngestionJob.objects.using(database).create(
                    project=project,
                    source=source,
                    artifact=artifact,
                    revision=revision,
                    requested_by=requested_by,
                    job_type=IngestionJobType.UPLOAD.value,
                    status=IngestionJobStatus.QUEUED.value,
                    stage=IngestionStage.QUARANTINED.value,
                    version=1,
                    request_fingerprint=fingerprint,
                    idempotency_key_digest=idempotency_digest,
                    next_retry_at=now,
                    checkpoint=checkpoint,
                    stats=stats,
                    quarantine_manifest=manifest.model_dump(mode="json"),
                )
        except IntegrityError:
            if idempotency_digest is None:
                raise
            existing = (
                IngestionJob.objects.using(database)
                .filter(project=project, idempotency_key_digest=idempotency_digest)
                .first()
            )
            if existing is None:
                raise
            if existing.request_fingerprint != fingerprint:
                raise UploadIdempotencyConflictError() from None
            return _DatabaseReceipt(
                receipt=_receipt_from_job(existing, deduplicated=True),
                retained_uploaded_manifest=(
                    existing.quarantine_manifest == manifest.model_dump(mode="json")
                ),
            )
        return _DatabaseReceipt(
            receipt=_receipt_from_job(job, deduplicated=False),
            retained_uploaded_manifest=True,
        )


def _receipt_from_job(job: IngestionJob, *, deduplicated: bool) -> UploadReceipt:
    if job.artifact_id is None or job.revision_id is None:
        raise UploadValidationError()
    return UploadReceipt(
        job_uid=job.uid,
        artifact_uid=job.artifact_id,
        revision_uid=job.revision_id,
        status=job.status,
        deduplicated=deduplicated,
        version=job.version,
    )


def _validated_process_boundary(
    *,
    job_uid: object,
    expected_version: object,
    worker_id: object,
    lease_token: object,
    registry: object,
    quarantine_storage: object,
    permanent_storage: object,
    config: object,
    lease_config: object,
) -> tuple[uuid.UUID, int, str, uuid.UUID]:
    try:
        canonical_job_uid = parse_uuid7(job_uid)
    except (TypeError, UUID7ValidationError):
        raise IngestionValidationError("Ingestion job UID must be a canonical UUIDv7.") from None
    if type(expected_version) is not int or expected_version < 1:
        raise IngestionValidationError("Ingestion expected version is invalid.")
    if type(worker_id) is not str or _WORKER_RE.fullmatch(worker_id) is None:
        raise IngestionValidationError("Ingestion worker identifier is invalid.")
    if type(lease_token) is uuid.UUID:
        canonical_token = lease_token
    elif type(lease_token) is str:
        try:
            canonical_token = uuid.UUID(lease_token)
        except ValueError:
            raise IngestionValidationError("Ingestion lease token is invalid.") from None
        if str(canonical_token) != lease_token:
            raise IngestionValidationError("Ingestion lease token is invalid.")
    else:
        raise IngestionValidationError("Ingestion lease token is invalid.")
    if canonical_token.version != 4:
        raise IngestionValidationError("Ingestion lease token is invalid.")
    if (
        not isinstance(registry, UploadSecurityRegistry)
        or not isinstance(quarantine_storage, ArtifactStorageAdapter)
        or not isinstance(permanent_storage, ArtifactStorageAdapter)
        or not isinstance(config, UploadIngestionConfig)
        or not isinstance(lease_config, IngestionLeaseConfig)
    ):
        raise UploadValidationError()
    return canonical_job_uid, expected_version, worker_id, canonical_token


def _locked_job_family(*, job_uid: uuid.UUID, database: str):
    identity = (
        IngestionJob.objects.using(database)
        .filter(pk=job_uid)
        .values("artifact_id", "revision_id")
        .first()
    )
    if identity is None or identity["artifact_id"] is None or identity["revision_id"] is None:
        raise IngestionTransitionError("Ingestion job is unavailable.")
    artifact = (
        KnowledgeArtifact.objects.using(database)
        .select_for_update()
        .filter(pk=identity["artifact_id"])
        .first()
    )
    revision = (
        ArtifactRevision.objects.using(database)
        .select_for_update()
        .filter(pk=identity["revision_id"])
        .first()
    )
    job = (
        IngestionJob.objects.using(database)
        .select_for_update()
        .filter(pk=job_uid)
        .first()
    )
    if artifact is None or revision is None or job is None:
        raise IngestionTransitionError("Ingestion job parent is unavailable.")
    if revision.artifact_id != artifact.uid or job.revision_id != revision.uid:
        raise IngestionTransitionError("Ingestion job parent is unavailable.")
    return artifact, revision, job


def _require_lease(
    *,
    job: IngestionJob,
    expected_version: int,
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
        raise IngestionLeaseRejectedError()
    if job.version != expected_version:
        raise IngestionVersionConflictError()


def _snapshot_security_job(
    *,
    job_uid: uuid.UUID,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID,
    config: UploadIngestionConfig,
    now: datetime | None,
    database: str,
) -> _SecuritySnapshot:
    current = _utc_now(now)
    with transaction.atomic(using=database):
        artifact, revision, job = _locked_job_family(job_uid=job_uid, database=database)
        _require_lease(
            job=job,
            expected_version=expected_version,
            worker_id=worker_id,
            lease_token=lease_token,
            now=current,
        )
        if job.stage not in {
            IngestionStage.QUARANTINED.value,
            IngestionStage.SECURITY_VALIDATED.value,
            IngestionStage.RAW_STORED.value,
        }:
            raise IngestionTransitionError("Ingestion security stage is unavailable.")
        try:
            manifest = ArtifactManifest.model_validate(job.quarantine_manifest)
        except Exception:
            raise IngestionTransitionError("Ingestion quarantine reference is invalid.") from None
        if (
            manifest.project_uid != artifact.project.uid
            or manifest.storage_alias != config.quarantine_alias
            or manifest.artifact_type is not ArtifactType.SOURCE_RAW
            or manifest.sha256 != revision.raw_content_hash
            or manifest.size_bytes != revision.raw_size
        ):
            raise IngestionTransitionError("Ingestion quarantine reference is invalid.")
        return _SecuritySnapshot(
            job_uid=job.uid,
            revision_uid=revision.uid,
            project_uid=artifact.project.uid,
            quarantine_manifest=manifest,
            display_filename=revision.display_filename,
            raw_content_hash=revision.raw_content_hash,
            raw_size=revision.raw_size,
            processing_profile=copy.deepcopy(revision.processing_profile),
            detected_mime=revision.detected_mime,
            stage=job.stage,
            version=job.version,
        )


def _next_checkpoint(
    *,
    job: IngestionJob,
    stage: str,
    version: int,
    manifest: ArtifactManifest | None = None,
) -> dict[str, object]:
    current = IngestionCheckpoint.model_validate(copy.deepcopy(job.checkpoint))
    payload = current.model_dump(mode="json")
    payload["stage"] = stage
    payload["expected_version"] = version
    if manifest is not None:
        payload["manifest_uid"] = str(manifest.artifact_uid)
        payload["manifest_sha256"] = manifest.sha256
    return IngestionCheckpoint.model_validate(payload).model_dump(mode="json")


def _mark_security_validated(
    *,
    job_uid: uuid.UUID,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID,
    detected_mime: str,
    now: datetime | None,
    database: str,
) -> int:
    current = _utc_now(now)
    with transaction.atomic(using=database):
        _, revision, job = _locked_job_family(job_uid=job_uid, database=database)
        _require_lease(
            job=job,
            expected_version=expected_version,
            worker_id=worker_id,
            lease_token=lease_token,
            now=current,
        )
        if job.stage != IngestionStage.QUARANTINED.value:
            raise IngestionTransitionError("Ingestion security checkpoint is unavailable.")
        if revision.detected_mime is not None and revision.detected_mime != detected_mime:
            raise IngestionTransitionError("Ingestion MIME evidence conflicts.")
        revision.detected_mime = detected_mime
        revision.save(using=database, update_fields=("detected_mime", "updated_at"))
        next_version = job.version + 1
        job.stage = IngestionStage.SECURITY_VALIDATED.value
        job.version = next_version
        job.checkpoint = _next_checkpoint(
            job=job,
            stage=job.stage,
            version=next_version,
        )
        job.save(
            using=database,
            update_fields=("stage", "version", "checkpoint", "updated_at"),
        )
        return next_version


def _fail_security_job(
    *,
    job_uid: uuid.UUID,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID,
    error_code: str,
    revision_status: str,
    now: datetime | None,
    database: str,
) -> UploadSecurityResult:
    current = _utc_now(now)
    evidence = _SafeFailureEvidence(error_code)
    digest = compute_ingestion_error_digest(evidence)
    with transaction.atomic(using=database):
        _, revision, job = _locked_job_family(job_uid=job_uid, database=database)
        _require_lease(
            job=job,
            expected_version=expected_version,
            worker_id=worker_id,
            lease_token=lease_token,
            now=current,
        )
        if revision.safe_error_code is None:
            revision.status = revision_status
            revision.safe_error_code = error_code
            revision.safe_error_digest = digest
            revision.save(
                using=database,
                update_fields=(
                    "status",
                    "safe_error_code",
                    "safe_error_digest",
                    "updated_at",
                ),
            )
        next_version = job.version + 1
        job.status = IngestionJobStatus.FAILED.value
        job.safe_error_code = error_code
        job.safe_error_digest = digest
        job.completed_at = current
        job.lease_owner = None
        job.lease_token = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        job.version = next_version
        job.checkpoint = _next_checkpoint(
            job=job,
            stage=job.stage,
            version=next_version,
        )
        job.save(
            using=database,
            update_fields=(
                "status",
                "safe_error_code",
                "safe_error_digest",
                "completed_at",
                "lease_owner",
                "lease_token",
                "lease_expires_at",
                "heartbeat_at",
                "version",
                "checkpoint",
                "updated_at",
            ),
        )
        return UploadSecurityResult(
            job_uid=job.uid,
            status=job.status,
            stage=job.stage,
            version=job.version,
        )


def _retry_security_job(
    *,
    job_uid: uuid.UUID,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID,
    error_code: str,
    error: BaseException,
    lease_config: IngestionLeaseConfig,
    now: datetime | None,
    database: str,
) -> UploadSecurityResult:
    job = retry_ingestion_job(
        job_uid=job_uid,
        expected_version=expected_version,
        worker_id=worker_id,
        lease_token=lease_token,
        error_code=error_code,
        error=error,
        config=lease_config,
        now=now,
        using=database,
    )
    return UploadSecurityResult(
        job_uid=job.uid,
        status=job.status,
        stage=job.stage,
        version=job.version,
    )


def _open_controlled(
    *,
    storage: ArtifactStorageAdapter,
    manifest: ArtifactManifest,
) -> tuple[object, _ControlledReadStream]:
    stored = storage.open(manifest=manifest)
    return stored, _ControlledReadStream(stored)


def _detect_mime(
    *,
    registry: UploadSecurityRegistry,
    storage: ArtifactStorageAdapter,
    manifest: ArtifactManifest,
    display_filename: str,
) -> MimeDetectionResult:
    if registry.detector is None or not callable(getattr(registry.detector, "detect", None)):
        raise _SafeFailureEvidence("mime_detector_unavailable")
    stored = None
    try:
        stored, controlled = _open_controlled(storage=storage, manifest=manifest)
        result = registry.detector.detect(
            controlled,
            display_filename=display_filename,
        )
    finally:
        if stored is not None:
            try:
                stored.close()
            except Exception:
                pass
    if not isinstance(result, MimeDetectionResult):
        raise _SafeFailureEvidence("mime_detector_unknown")
    return result


def _scan_malware(
    *,
    registry: UploadSecurityRegistry,
    storage: ArtifactStorageAdapter,
    manifest: ArtifactManifest,
    detected_mime: str,
) -> MalwareScanResult:
    if registry.scanner is None or not callable(getattr(registry.scanner, "scan", None)):
        raise _SafeFailureEvidence("malware_scanner_unavailable")
    stored = None
    try:
        stored, controlled = _open_controlled(storage=storage, manifest=manifest)
        result = registry.scanner.scan(controlled, detected_mime=detected_mime)
    finally:
        if stored is not None:
            try:
                stored.close()
            except Exception:
                pass
    if not isinstance(result, MalwareScanResult):
        raise _SafeFailureEvidence("malware_scanner_unknown")
    return result


def _extension_policy(display_filename: str) -> frozenset[str]:
    parts = display_filename.lower().split(".")
    if len(parts) < 2 or not parts[-1]:
        raise _SafeFailureEvidence("unsupported_format")
    extensions = tuple(part for part in parts[1:] if part)
    if any(item in _DANGEROUS_EXTENSIONS for item in extensions):
        raise _SafeFailureEvidence("dangerous_filename")
    allowed = _MIME_BY_EXTENSION.get(parts[-1])
    if allowed is None:
        raise _SafeFailureEvidence("unsupported_format")
    return allowed


def _mark_raw_stored(
    *,
    job_uid: uuid.UUID,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID,
    permanent_manifest: ArtifactManifest,
    now: datetime | None,
    database: str,
) -> UploadSecurityResult:
    current = _utc_now(now)
    with transaction.atomic(using=database):
        _, revision, job = _locked_job_family(job_uid=job_uid, database=database)
        _require_lease(
            job=job,
            expected_version=expected_version,
            worker_id=worker_id,
            lease_token=lease_token,
            now=current,
        )
        if job.stage != IngestionStage.SECURITY_VALIDATED.value:
            raise IngestionTransitionError("Ingestion raw checkpoint is unavailable.")
        if (
            permanent_manifest.project_uid != revision.project.uid
            or permanent_manifest.artifact_type is not ArtifactType.SOURCE_RAW
            or permanent_manifest.sha256 != revision.raw_content_hash
            or permanent_manifest.size_bytes != revision.raw_size
            or permanent_manifest.content_type != revision.detected_mime
        ):
            raise ArtifactIntegrityError("Permanent artifact evidence does not match revision")
        manifest_payload = permanent_manifest.model_dump(mode="json")
        if revision.raw_manifest not in (None, manifest_payload):
            raise IngestionTransitionError("Revision raw evidence conflicts.")
        revision.raw_manifest = manifest_payload
        revision.status = RevisionStatus.PROCESSING.value
        revision.save(
            using=database,
            update_fields=("raw_manifest", "status", "updated_at"),
        )
        next_version = job.version + 1
        job.stage = IngestionStage.RAW_STORED.value
        stats_payload = copy.deepcopy(job.stats)
        stats_payload["bytes_stored"] = permanent_manifest.size_bytes
        job.stats = IngestionStats.model_validate(stats_payload).model_dump(mode="json")
        job.version = next_version
        job.checkpoint = _next_checkpoint(
            job=job,
            stage=job.stage,
            version=next_version,
            manifest=permanent_manifest,
        )
        job.save(
            using=database,
            update_fields=("stage", "stats", "version", "checkpoint", "updated_at"),
        )
        return UploadSecurityResult(
            job_uid=job.uid,
            status=job.status,
            stage=job.stage,
            version=job.version,
        )


def _cleanup_after_commit(
    *,
    result: UploadSecurityResult,
    quarantine_storage: ArtifactStorageAdapter,
    manifest: ArtifactManifest,
) -> UploadSecurityResult:
    try:
        quarantine_storage.delete(manifest=manifest)
        cleanup_required = False
    except Exception:
        cleanup_required = True
    return UploadSecurityResult(
        job_uid=result.job_uid,
        status=result.status,
        stage=result.stage,
        version=result.version,
        cleanup_required=cleanup_required,
    )


def process_upload_security(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    registry: UploadSecurityRegistry,
    quarantine_storage: ArtifactStorageAdapter,
    permanent_storage: ArtifactStorageAdapter,
    config: UploadIngestionConfig,
    lease_config: IngestionLeaseConfig = DEFAULT_INGESTION_LEASE_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> UploadSecurityResult:
    """Validate one quarantined upload and promote verified bytes permanently."""

    canonical_job_uid, version, worker, token = _validated_process_boundary(
        job_uid=job_uid,
        expected_version=expected_version,
        worker_id=worker_id,
        lease_token=lease_token,
        registry=registry,
        quarantine_storage=quarantine_storage,
        permanent_storage=permanent_storage,
        config=config,
        lease_config=lease_config,
    )
    database = _database_alias(using)
    snapshot = _snapshot_security_job(
        job_uid=canonical_job_uid,
        expected_version=version,
        worker_id=worker,
        lease_token=token,
        config=config,
        now=now,
        database=database,
    )

    if snapshot.stage == IngestionStage.RAW_STORED.value:
        result = UploadSecurityResult(
            job_uid=snapshot.job_uid,
            status=IngestionJobStatus.RUNNING.value,
            stage=snapshot.stage,
            version=snapshot.version,
        )
        return _cleanup_after_commit(
            result=result,
            quarantine_storage=quarantine_storage,
            manifest=snapshot.quarantine_manifest,
        )

    if snapshot.stage == IngestionStage.QUARANTINED.value:
        try:
            profile = ProcessingProfile.model_validate(snapshot.processing_profile)
        except Exception as exc:
            return _retry_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code="security_profile_unavailable",
                error=exc,
                lease_config=lease_config,
                now=now,
                database=database,
            )
        if (
            registry.mime_policy_version != profile.mime_policy_version
            or registry.security_policy_version != profile.security_policy_version
        ):
            evidence = _SafeFailureEvidence("security_policy_unavailable")
            return _retry_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code=evidence.code,
                error=evidence,
                lease_config=lease_config,
                now=now,
                database=database,
            )

        try:
            allowed_mimes = _extension_policy(snapshot.display_filename)
        except _SafeFailureEvidence as failure:
            return _fail_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code=failure.code,
                revision_status=RevisionStatus.FAILED.value,
                now=now,
                database=database,
            )

        try:
            quarantine_storage.verify(manifest=snapshot.quarantine_manifest)
        except (ArtifactIntegrityError, ArtifactStorageValidationError):
            return _fail_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code="quarantine_integrity_failed",
                revision_status=RevisionStatus.QUARANTINED.value,
                now=now,
                database=database,
            )
        except Exception as exc:
            return _retry_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code="quarantine_storage_unavailable",
                error=exc,
                lease_config=lease_config,
                now=now,
                database=database,
            )

        try:
            mime_result = _detect_mime(
                registry=registry,
                storage=quarantine_storage,
                manifest=snapshot.quarantine_manifest,
                display_filename=snapshot.display_filename,
            )
        except Exception as exc:
            code = exc.code if isinstance(exc, _SafeFailureEvidence) else "mime_detector_unavailable"
            return _retry_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code=code,
                error=exc,
                lease_config=lease_config,
                now=now,
                database=database,
            )

        if mime_result.container_verdict is ContainerVerdict.UNKNOWN:
            evidence = _SafeFailureEvidence("mime_container_unknown")
            return _retry_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code=evidence.code,
                error=evidence,
                lease_config=lease_config,
                now=now,
                database=database,
            )
        if mime_result.container_verdict is ContainerVerdict.UNSAFE:
            return _fail_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code="unsafe_container",
                revision_status=RevisionStatus.QUARANTINED.value,
                now=now,
                database=database,
            )
        if mime_result.detected_mime not in allowed_mimes:
            return _fail_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code="mime_mismatch",
                revision_status=RevisionStatus.FAILED.value,
                now=now,
                database=database,
            )

        try:
            scan_result = _scan_malware(
                registry=registry,
                storage=quarantine_storage,
                manifest=snapshot.quarantine_manifest,
                detected_mime=mime_result.detected_mime,
            )
        except Exception as exc:
            code = (
                exc.code
                if isinstance(exc, _SafeFailureEvidence)
                else "malware_scanner_unavailable"
            )
            return _retry_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code=code,
                error=exc,
                lease_config=lease_config,
                now=now,
                database=database,
            )
        if scan_result.verdict is MalwareVerdict.UNKNOWN:
            evidence = _SafeFailureEvidence("malware_scan_unknown")
            return _retry_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code=evidence.code,
                error=evidence,
                lease_config=lease_config,
                now=now,
                database=database,
            )
        if scan_result.verdict is MalwareVerdict.MALWARE:
            return _fail_security_job(
                job_uid=canonical_job_uid,
                expected_version=version,
                worker_id=worker,
                lease_token=token,
                error_code="malware_detected",
                revision_status=RevisionStatus.QUARANTINED.value,
                now=now,
                database=database,
            )

        version = _mark_security_validated(
            job_uid=canonical_job_uid,
            expected_version=version,
            worker_id=worker,
            lease_token=token,
            detected_mime=mime_result.detected_mime,
            now=now,
            database=database,
        )
        detected_mime = mime_result.detected_mime
    else:
        detected_mime = snapshot.detected_mime
        if detected_mime is None:
            raise IngestionTransitionError("Ingestion MIME evidence is unavailable.")

    stored = None
    try:
        quarantine_storage.verify(manifest=snapshot.quarantine_manifest)
        stored = quarantine_storage.open(manifest=snapshot.quarantine_manifest)
        permanent_manifest = permanent_storage.put(
            stream=_ControlledReadStream(stored),
            project_uid=snapshot.project_uid,
            artifact_type=ArtifactType.SOURCE_RAW,
            artifact_uid=snapshot.quarantine_manifest.artifact_uid,
            created_at=snapshot.quarantine_manifest.created_at,
            content_type=detected_mime,
            storage_alias=config.permanent_alias,
            max_bytes=config.max_upload_bytes,
        )
        permanent_storage.verify(manifest=permanent_manifest)
    except Exception as exc:
        if stored is not None:
            try:
                stored.close()
            except Exception:
                pass
        return _retry_security_job(
            job_uid=canonical_job_uid,
            expected_version=version,
            worker_id=worker,
            lease_token=token,
            error_code="permanent_storage_unavailable",
            error=exc,
            lease_config=lease_config,
            now=now,
            database=database,
        )
    finally:
        if stored is not None:
            try:
                stored.close()
            except Exception:
                pass

    result = _mark_raw_stored(
        job_uid=canonical_job_uid,
        expected_version=version,
        worker_id=worker,
        lease_token=token,
        permanent_manifest=permanent_manifest,
        now=now,
        database=database,
    )
    return _cleanup_after_commit(
        result=result,
        quarantine_storage=quarantine_storage,
        manifest=snapshot.quarantine_manifest,
    )


__all__ = [
    "ContainerVerdict",
    "MalwareScanResult",
    "MalwareVerdict",
    "MimeDetectionResult",
    "UploadCompensationError",
    "UploadIdempotencyConflictError",
    "UploadIngestionConfig",
    "UploadReceipt",
    "UploadSecurityError",
    "UploadSecurityRegistry",
    "UploadSecurityResult",
    "UploadValidationError",
    "process_upload_security",
    "receive_upload",
]
