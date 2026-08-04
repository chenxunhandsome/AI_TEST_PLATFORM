"""Transactional WP-201 IngestionJob state machine.

The module owns only database CAS, lease, checkpoint, control, and recovery
semantics.  It deliberately performs no upload, storage, scanning, parsing,
chunking, task dispatch, logging, or network work.
"""

from __future__ import annotations

import copy
import hashlib
import math
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as datetime_timezone

from django.contrib.auth import get_user_model
from django.db import router, transaction
from django.utils import timezone

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.contracts import (
    IngestionCheckpoint,
    IngestionJobStatus,
    IngestionStage,
    IngestionStats,
    KnowledgeContractValidationError,
)
from apps.knowledge.model_support import IDENTIFIER_PATTERN
from apps.knowledge.models import ArtifactRevision, IngestionJob, KnowledgeArtifact


_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$", re.ASCII)
_LEASE_STATUSES = frozenset(
    (
        IngestionJobStatus.RUNNING.value,
        IngestionJobStatus.PAUSE_REQUESTED.value,
        IngestionJobStatus.CANCEL_REQUESTED.value,
    )
)
_STAGE_ORDER = tuple(stage.value for stage in IngestionStage)
_LEASE_EXPIRED_CODE = "lease_expired"


class IngestionStateError(RuntimeError):
    """Base state-machine error whose diagnostic never contains caller input."""


class IngestionValidationError(IngestionStateError):
    """Raised when an argument cannot enter the closed state-machine boundary."""


class IngestionTransitionError(IngestionStateError):
    """Raised when a requested status or stage transition is unavailable."""


class IngestionVersionConflictError(IngestionStateError):
    """Raised when optimistic CAS does not match the persisted Job version."""

    def __init__(self) -> None:
        super().__init__("Ingestion job version conflict.")


class IngestionLeaseRejectedError(IngestionStateError):
    """Raised for a stale, expired, mismatched, or inactive worker lease."""

    def __init__(self) -> None:
        super().__init__("Ingestion job lease was rejected.")


@dataclass(frozen=True, slots=True)
class IngestionLeaseConfig:
    """Bounded lease and deterministic retry policy."""

    lease_seconds: int = 60
    retry_base_seconds: int = 5
    retry_max_seconds: int = 300
    watchdog_batch_size: int = 50

    def __post_init__(self) -> None:
        if (
            type(self.lease_seconds) is not int
            or not 1 <= self.lease_seconds <= 3_600
            or type(self.retry_base_seconds) is not int
            or not 1 <= self.retry_base_seconds <= 86_400
            or type(self.retry_max_seconds) is not int
            or not self.retry_base_seconds <= self.retry_max_seconds <= 86_400
            or type(self.watchdog_batch_size) is not int
            or not 1 <= self.watchdog_batch_size <= 500
        ):
            raise IngestionValidationError("Ingestion lease configuration is invalid.")


DEFAULT_INGESTION_LEASE_CONFIG = IngestionLeaseConfig()


@dataclass(frozen=True, slots=True)
class IngestionClaim:
    """Detached lease claim safe to hand to work outside the transaction."""

    job_uid: uuid.UUID
    lease_owner: str
    lease_token: uuid.UUID
    lease_expires_at: datetime
    version: int
    attempt: int
    stage: str


def _database_alias(using: str | None) -> str:
    return using or router.db_for_write(IngestionJob)


def _validated_now(value: datetime | None) -> datetime:
    current = timezone.now() if value is None else value
    if not isinstance(current, datetime) or timezone.is_naive(current):
        raise IngestionValidationError("Ingestion state-machine time is invalid.")
    return current.astimezone(datetime_timezone.utc)


def _validated_job_uid(value: uuid.UUID | str) -> uuid.UUID:
    try:
        return parse_uuid7(value)
    except (TypeError, UUID7ValidationError):
        raise IngestionValidationError(
            "Ingestion job UID must be a canonical UUIDv7."
        ) from None


def _validated_lease_token(value: uuid.UUID | str) -> uuid.UUID:
    if type(value) is uuid.UUID:
        parsed = value
    elif type(value) is str:
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError):
            raise IngestionValidationError(
                "Ingestion lease token must be a canonical UUIDv4."
            ) from None
        if str(parsed) != value:
            raise IngestionValidationError(
                "Ingestion lease token must be a canonical UUIDv4."
            )
    else:
        raise IngestionValidationError(
            "Ingestion lease token must be a canonical UUIDv4."
        )
    if parsed.version != 4:
        raise IngestionValidationError(
            "Ingestion lease token must be a canonical UUIDv4."
        )
    return parsed


def _validated_version(value: object) -> int:
    if type(value) is not int or value < 1:
        raise IngestionValidationError("Ingestion expected version is invalid.")
    return value


def _validated_worker_id(value: object) -> str:
    if type(value) is not str or _WORKER_RE.fullmatch(value) is None:
        raise IngestionValidationError("Ingestion worker identifier is invalid.")
    return value


def _validated_identifier(value: object, *, label: str) -> str:
    if type(value) is not str or _IDENTIFIER_RE.fullmatch(value) is None:
        raise IngestionValidationError(f"Ingestion {label} is invalid.")
    return value


def _validated_config(value: object) -> IngestionLeaseConfig:
    if not isinstance(value, IngestionLeaseConfig):
        raise IngestionValidationError("Ingestion lease configuration is invalid.")
    return value


def _validated_stage(value: IngestionStage | str) -> str:
    try:
        return IngestionStage.parse(value).value
    except KnowledgeContractValidationError:
        raise IngestionValidationError("Ingestion checkpoint stage is invalid.") from None


def _validated_checkpoint(value: object) -> dict[str, object]:
    try:
        return IngestionCheckpoint.model_validate(value).model_dump(mode="json")
    except Exception:
        raise IngestionValidationError("Ingestion checkpoint is invalid.") from None


def _validated_stats(value: object) -> dict[str, object]:
    try:
        return IngestionStats.model_validate(value).model_dump(mode="json")
    except Exception:
        raise IngestionValidationError("Ingestion stats are invalid.") from None


def _validated_error(error: object) -> BaseException:
    if not isinstance(error, BaseException):
        raise IngestionValidationError("Ingestion error evidence is invalid.")
    return error


def _validated_actor(actor, *, database: str):
    user_model = get_user_model()
    if not isinstance(actor, user_model) or actor.pk is None:
        raise IngestionValidationError("Ingestion audit actor must be a saved active user.")
    if actor._state.db not in (None, database):
        raise IngestionValidationError("Ingestion audit actor belongs to another database.")
    if not user_model.objects.using(database).filter(pk=actor.pk, is_active=True).exists():
        raise IngestionValidationError("Ingestion audit actor is unavailable.")
    return actor


def _assert_expected_version(job: IngestionJob, expected_version: int) -> None:
    if job.version != expected_version:
        raise IngestionVersionConflictError()


def _locked_ingestion_job(*, job_uid: uuid.UUID, database: str) -> IngestionJob:
    """Lock immutable parents and Job in the SSOT artifact→revision→job order."""

    identity = (
        IngestionJob.objects.using(database)
        .filter(pk=job_uid)
        .values("artifact_id", "revision_id")
        .first()
    )
    if identity is None:
        raise IngestionTransitionError("Ingestion job is unavailable.")
    if identity["artifact_id"] is not None:
        artifact_exists = (
            KnowledgeArtifact.objects.using(database)
            .select_for_update()
            .filter(pk=identity["artifact_id"])
            .exists()
        )
        if not artifact_exists:
            raise IngestionTransitionError("Ingestion job parent is unavailable.")
    if identity["revision_id"] is not None:
        revision_exists = (
            ArtifactRevision.objects.using(database)
            .select_for_update()
            .filter(pk=identity["revision_id"])
            .exists()
        )
        if not revision_exists:
            raise IngestionTransitionError("Ingestion job parent is unavailable.")
    job = (
        IngestionJob.objects.using(database)
        .select_for_update()
        .filter(pk=job_uid)
        .first()
    )
    if job is None:
        raise IngestionTransitionError("Ingestion job is unavailable.")
    return job


def _require_active_lease(
    *,
    job: IngestionJob,
    worker_id: str,
    lease_token: uuid.UUID,
    now: datetime,
    allowed_statuses: frozenset[str] = frozenset((IngestionJobStatus.RUNNING.value,)),
) -> None:
    if (
        job.status not in allowed_statuses
        or job.lease_owner != worker_id
        or job.lease_token != lease_token
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
    ):
        raise IngestionLeaseRejectedError()


def _clear_lease(job: IngestionJob) -> None:
    job.lease_owner = None
    job.lease_token = None
    job.lease_expires_at = None
    job.heartbeat_at = None


def _next_checkpoint(
    job: IngestionJob,
    *,
    next_version: int,
    stage: str | None = None,
    supplied: object | None = None,
) -> dict[str, object]:
    payload = _validated_checkpoint(
        copy.deepcopy(job.checkpoint) if supplied is None else supplied
    )
    payload["stage"] = job.stage if stage is None else stage
    payload["expected_version"] = next_version
    return _validated_checkpoint(payload)


def _transition(
    job: IngestionJob,
    *,
    database: str,
    fields: tuple[str, ...],
    checkpoint: object | None = None,
    stats: object | None = None,
) -> IngestionJob:
    next_version = job.version + 1
    job.checkpoint = _next_checkpoint(
        job,
        next_version=next_version,
        stage=job.stage,
        supplied=checkpoint,
    )
    if stats is not None:
        job.stats = _validated_stats(stats)
    else:
        job.stats = _validated_stats(copy.deepcopy(job.stats))
    job.version = next_version
    job.save(
        using=database,
        update_fields=tuple(
            dict.fromkeys(
                (
                    *fields,
                    "version",
                    "checkpoint",
                    "stats",
                    "updated_at",
                )
            )
        ),
    )
    return job


def compute_ingestion_error_digest(error: BaseException) -> str:
    """Hash an in-memory exception; never return or persist its original text."""

    source = _validated_error(error)
    try:
        source_text = str(source)
    except Exception:
        source_text = ""
    identity = type(source)
    material = (
        f"{identity.__module__}.{identity.__qualname__}\x00{source_text}"
    ).encode("utf-8", errors="replace")
    return hashlib.sha256(material).hexdigest()


def ingestion_retry_delay_seconds(
    *,
    job_uid: uuid.UUID | str,
    attempts: int,
    config: IngestionLeaseConfig = DEFAULT_INGESTION_LEASE_CONFIG,
) -> int:
    """Return deterministic capped exponential backoff with 0..20% jitter."""

    canonical_uid = _validated_job_uid(job_uid)
    if type(attempts) is not int or not 1 <= attempts <= 32:
        raise IngestionValidationError("Ingestion retry attempts are invalid.")
    policy = _validated_config(config)
    jitter_seed = int.from_bytes(
        hashlib.sha256(canonical_uid.bytes).digest()[:8],
        byteorder="big",
    )
    jitter = (jitter_seed / ((1 << 64) - 1)) * 0.20
    uncapped = math.ceil(
        policy.retry_base_seconds * (2 ** (attempts - 1)) * (1 + jitter)
    )
    return min(policy.retry_max_seconds, uncapped)


def claim_ingestion_job(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    config: IngestionLeaseConfig = DEFAULT_INGESTION_LEASE_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionClaim:
    """Claim one due queued/retry Job in a short transaction."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker_id(worker_id)
    policy = _validated_config(config)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        if job.status not in (
            IngestionJobStatus.QUEUED.value,
            IngestionJobStatus.RETRY_WAIT.value,
        ):
            raise IngestionTransitionError("Ingestion job is unavailable for claim.")
        if job.next_retry_at > current:
            raise IngestionTransitionError("Ingestion retry time has not arrived.")
        if job.attempts >= job.max_attempts:
            raise IngestionTransitionError("Ingestion attempt budget is exhausted.")
        if job.stage == IngestionStage.COMPLETED.value:
            raise IngestionTransitionError("Ingestion completed stage cannot be claimed.")
        job.status = IngestionJobStatus.RUNNING.value
        job.attempts += 1
        job.lease_owner = worker
        job.lease_token = uuid.uuid4()
        job.lease_expires_at = current + timedelta(seconds=policy.lease_seconds)
        job.heartbeat_at = current
        job.started_at = job.started_at or current
        _transition(
            job,
            database=database,
            fields=(
                "status",
                "attempts",
                "lease_owner",
                "lease_token",
                "lease_expires_at",
                "heartbeat_at",
                "started_at",
            ),
        )
        return IngestionClaim(
            job_uid=job.uid,
            lease_owner=worker,
            lease_token=job.lease_token,
            lease_expires_at=job.lease_expires_at,
            version=job.version,
            attempt=job.attempts,
            stage=job.stage,
        )


def heartbeat_ingestion_job(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    config: IngestionLeaseConfig = DEFAULT_INGESTION_LEASE_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Renew a matching unexpired running lease under CAS."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker_id(worker_id)
    token = _validated_lease_token(lease_token)
    policy = _validated_config(config)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        _require_active_lease(
            job=job,
            worker_id=worker,
            lease_token=token,
            now=current,
            allowed_statuses=_LEASE_STATUSES,
        )
        job.lease_expires_at = current + timedelta(seconds=policy.lease_seconds)
        job.heartbeat_at = current
        return _transition(
            job,
            database=database,
            fields=("lease_expires_at", "heartbeat_at"),
        )


def acknowledge_ingestion_checkpoint(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    target_stage: IngestionStage | str,
    checkpoint: object | None = None,
    stats: object | None = None,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Persist one same/next-stage reference checkpoint for an active worker."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker_id(worker_id)
    token = _validated_lease_token(lease_token)
    target = _validated_stage(target_stage)
    if checkpoint is not None:
        _validated_checkpoint(checkpoint)
    if stats is not None:
        _validated_stats(stats)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        _require_active_lease(
            job=job,
            worker_id=worker,
            lease_token=token,
            now=current,
        )
        current_index = _STAGE_ORDER.index(job.stage)
        target_index = _STAGE_ORDER.index(target)
        if target == IngestionStage.COMPLETED.value:
            raise IngestionTransitionError(
                "Ingestion completion requires the final commit transaction."
            )
        if target_index not in (current_index, current_index + 1):
            raise IngestionTransitionError("Ingestion checkpoint stage transition is invalid.")
        job.stage = target
        return _transition(
            job,
            database=database,
            fields=("stage",),
            checkpoint=checkpoint,
            stats=stats,
        )


def request_ingestion_pause(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Pause an idle Job directly or ask an active worker to pause safely."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        if job.status in (
            IngestionJobStatus.QUEUED.value,
            IngestionJobStatus.RETRY_WAIT.value,
        ):
            job.status = IngestionJobStatus.PAUSED.value
        elif job.status == IngestionJobStatus.RUNNING.value:
            job.status = IngestionJobStatus.PAUSE_REQUESTED.value
        else:
            raise IngestionTransitionError("Ingestion job is unavailable for pause.")
        return _transition(job, database=database, fields=("status",))


def request_ingestion_cancel(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Cancel an idle Job or ask an active worker to cancel at a checkpoint."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        fields = ["status"]
        if job.status in (
            IngestionJobStatus.QUEUED.value,
            IngestionJobStatus.RETRY_WAIT.value,
        ):
            job.status = IngestionJobStatus.CANCELLED.value
            job.completed_at = current
            fields.append("completed_at")
        elif job.status == IngestionJobStatus.RUNNING.value:
            job.status = IngestionJobStatus.CANCEL_REQUESTED.value
        else:
            raise IngestionTransitionError("Ingestion job is unavailable for cancellation.")
        return _transition(job, database=database, fields=tuple(fields))


def acknowledge_ingestion_control(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    checkpoint: object | None = None,
    stats: object | None = None,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Apply pause/cancel only when the leased worker reaches a safe checkpoint."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker_id(worker_id)
    token = _validated_lease_token(lease_token)
    if checkpoint is not None:
        _validated_checkpoint(checkpoint)
    if stats is not None:
        _validated_stats(stats)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        _require_active_lease(
            job=job,
            worker_id=worker,
            lease_token=token,
            now=current,
            allowed_statuses=frozenset(
                (
                    IngestionJobStatus.PAUSE_REQUESTED.value,
                    IngestionJobStatus.CANCEL_REQUESTED.value,
                )
            ),
        )
        fields = [
            "status",
            "lease_owner",
            "lease_token",
            "lease_expires_at",
            "heartbeat_at",
        ]
        if job.status == IngestionJobStatus.PAUSE_REQUESTED.value:
            job.status = IngestionJobStatus.PAUSED.value
        else:
            job.status = IngestionJobStatus.CANCELLED.value
            job.completed_at = current
            fields.append("completed_at")
        _clear_lease(job)
        return _transition(
            job,
            database=database,
            fields=tuple(fields),
            checkpoint=checkpoint,
            stats=stats,
        )


def resume_ingestion_job(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Return a paused Job to queued for an explicit later claim."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        if job.status != IngestionJobStatus.PAUSED.value:
            raise IngestionTransitionError("Ingestion job is unavailable for resume.")
        job.status = IngestionJobStatus.QUEUED.value
        job.next_retry_at = current
        return _transition(
            job,
            database=database,
            fields=("status", "next_retry_at"),
        )


def make_ingestion_retry_ready(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Move one due retry_wait Job back to queued under CAS."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        if (
            job.status != IngestionJobStatus.RETRY_WAIT.value
            or job.next_retry_at > current
        ):
            raise IngestionTransitionError("Ingestion retry is not ready.")
        job.status = IngestionJobStatus.QUEUED.value
        return _transition(job, database=database, fields=("status",))


def retry_ingestion_job(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    error_code: str,
    error: BaseException,
    config: IngestionLeaseConfig = DEFAULT_INGESTION_LEASE_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Record a retryable worker failure or dead-letter an exhausted Job."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker_id(worker_id)
    token = _validated_lease_token(lease_token)
    safe_code = _validated_identifier(error_code, label="error code")
    safe_digest = compute_ingestion_error_digest(_validated_error(error))
    policy = _validated_config(config)
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        _require_active_lease(
            job=job,
            worker_id=worker,
            lease_token=token,
            now=current,
        )
        job.safe_error_code = safe_code
        job.safe_error_digest = safe_digest
        fields = [
            "status",
            "safe_error_code",
            "safe_error_digest",
            "lease_owner",
            "lease_token",
            "lease_expires_at",
            "heartbeat_at",
        ]
        _clear_lease(job)
        if job.attempts >= job.max_attempts:
            job.status = IngestionJobStatus.DEAD_LETTER.value
            job.completed_at = current
            fields.append("completed_at")
        else:
            delay = ingestion_retry_delay_seconds(
                job_uid=job.uid,
                attempts=job.attempts,
                config=policy,
            )
            job.status = IngestionJobStatus.RETRY_WAIT.value
            job.next_retry_at = current + timedelta(seconds=delay)
            fields.append("next_retry_at")
        return _transition(job, database=database, fields=tuple(fields))


def fail_ingestion_job(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    error_code: str,
    error: BaseException,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Record a permanent running-worker failure with safe evidence only."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    worker = _validated_worker_id(worker_id)
    token = _validated_lease_token(lease_token)
    safe_code = _validated_identifier(error_code, label="error code")
    safe_digest = compute_ingestion_error_digest(_validated_error(error))
    current = _validated_now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        _require_active_lease(
            job=job,
            worker_id=worker,
            lease_token=token,
            now=current,
        )
        job.status = IngestionJobStatus.FAILED.value
        job.safe_error_code = safe_code
        job.safe_error_digest = safe_digest
        job.completed_at = current
        _clear_lease(job)
        return _transition(
            job,
            database=database,
            fields=(
                "status",
                "safe_error_code",
                "safe_error_digest",
                "completed_at",
                "lease_owner",
                "lease_token",
                "lease_expires_at",
                "heartbeat_at",
            ),
        )


def reap_expired_ingestion_leases(
    *,
    config: IngestionLeaseConfig = DEFAULT_INGESTION_LEASE_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> tuple[uuid.UUID, ...]:
    """Recover only expired leases, preserving attempts and rejecting stale acks."""

    policy = _validated_config(config)
    current = _validated_now(now)
    database = _database_alias(using)
    candidate_uids = tuple(
        IngestionJob.objects.using(database)
        .filter(status__in=_LEASE_STATUSES, lease_expires_at__lte=current)
        .order_by("lease_expires_at", "uid")
        .values_list("uid", flat=True)[: policy.watchdog_batch_size]
    )
    recovered: list[uuid.UUID] = []
    stable_digest = hashlib.sha256(_LEASE_EXPIRED_CODE.encode("ascii")).hexdigest()
    for job_uid in candidate_uids:
        with transaction.atomic(using=database):
            job = _locked_ingestion_job(job_uid=job_uid, database=database)
            if (
                job.status not in _LEASE_STATUSES
                or job.lease_expires_at is None
                or job.lease_expires_at > current
            ):
                continue
            job.safe_error_code = _LEASE_EXPIRED_CODE
            job.safe_error_digest = stable_digest
            fields = [
                "status",
                "safe_error_code",
                "safe_error_digest",
                "lease_owner",
                "lease_token",
                "lease_expires_at",
                "heartbeat_at",
            ]
            _clear_lease(job)
            if job.attempts >= job.max_attempts:
                job.status = IngestionJobStatus.DEAD_LETTER.value
                job.completed_at = current
                fields.append("completed_at")
            else:
                delay = ingestion_retry_delay_seconds(
                    job_uid=job.uid,
                    attempts=job.attempts,
                    config=policy,
                )
                job.status = IngestionJobStatus.RETRY_WAIT.value
                job.next_retry_at = current + timedelta(seconds=delay)
                fields.append("next_retry_at")
            _transition(job, database=database, fields=tuple(fields))
            recovered.append(job.uid)
    return tuple(recovered)


def requeue_ingestion_job(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    actor,
    reason_code: str,
    now: datetime | None = None,
    using: str | None = None,
) -> IngestionJob:
    """Audit and explicitly requeue only failed/dead-letter Jobs."""

    canonical_uid = _validated_job_uid(job_uid)
    version = _validated_version(expected_version)
    reason = _validated_identifier(reason_code, label="requeue reason")
    current = _validated_now(now)
    database = _database_alias(using)
    audit_actor = _validated_actor(actor, database=database)
    with transaction.atomic(using=database):
        job = _locked_ingestion_job(job_uid=canonical_uid, database=database)
        _assert_expected_version(job, version)
        if job.status not in (
            IngestionJobStatus.FAILED.value,
            IngestionJobStatus.DEAD_LETTER.value,
        ):
            raise IngestionTransitionError("Ingestion job is unavailable for requeue.")
        job.status = IngestionJobStatus.QUEUED.value
        job.attempts = 0
        job.next_retry_at = current
        job.requeue_actor = audit_actor
        job.requeue_reason = reason
        job.requeue_count += 1
        job.completed_at = None
        _clear_lease(job)
        return _transition(
            job,
            database=database,
            fields=(
                "status",
                "attempts",
                "next_retry_at",
                "requeue_actor",
                "requeue_reason",
                "requeue_count",
                "completed_at",
                "lease_owner",
                "lease_token",
                "lease_expires_at",
                "heartbeat_at",
            ),
        )


__all__ = [
    "DEFAULT_INGESTION_LEASE_CONFIG",
    "IngestionClaim",
    "IngestionLeaseConfig",
    "IngestionLeaseRejectedError",
    "IngestionStateError",
    "IngestionTransitionError",
    "IngestionValidationError",
    "IngestionVersionConflictError",
    "acknowledge_ingestion_checkpoint",
    "acknowledge_ingestion_control",
    "claim_ingestion_job",
    "compute_ingestion_error_digest",
    "fail_ingestion_job",
    "heartbeat_ingestion_job",
    "ingestion_retry_delay_seconds",
    "make_ingestion_retry_ready",
    "reap_expired_ingestion_leases",
    "request_ingestion_cancel",
    "request_ingestion_pause",
    "requeue_ingestion_job",
    "resume_ingestion_job",
    "retry_ingestion_job",
]
