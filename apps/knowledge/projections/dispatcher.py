"""Lease-based Projection Outbox dispatcher primitives.

The module is deliberately inert: it declares no global registry, task, beat
schedule, thread, or external projection client.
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
from django.db import connections, models, router, transaction
from django.utils import timezone

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.models import (
    ProjectionAggregateCursor,
    ProjectionOutboxEvent,
    ProjectionOutboxStatus,
)
from apps.knowledge.projections.canonical import IDENTIFIER_PATTERN
from apps.knowledge.projections.registry import (
    ProjectionEventEnvelope,
    ProjectionHandlerRegistry,
)


_CODE_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_WORKER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$', re.ASCII)
_LEASE_EXPIRED_CODE = 'lease_expired'
_UNEXPECTED_HANDLER_CODE = 'handler_unexpected'


class ProjectionDispatchValidationError(ValueError):
    """Raised with an input-free message for invalid dispatcher input."""


class ProjectionDatabaseCapabilityError(RuntimeError):
    """Raised when a production database cannot provide required locking."""


class ProjectionStateTransitionError(RuntimeError):
    """Raised when an event cannot make the requested state transition."""


class ProjectionLeaseRejectedError(ProjectionStateTransitionError):
    """Raised when a stale, expired, or mismatched worker result is rejected."""


class ProjectionHandlerError(Exception):
    """Base class for explicit handler outcomes with a stable safe code."""

    def __init__(self, code: str, cause: BaseException | None = None):
        self.code = _validated_code(code)
        if cause is not None and not isinstance(cause, BaseException):
            raise ProjectionDispatchValidationError(
                'Projection handler error cause must be an exception.'
            )
        self.cause = cause
        super().__init__('Projection handler failed.')


class RetryableProjectionError(ProjectionHandlerError):
    """Signal a retryable projection failure."""


class PermanentProjectionError(ProjectionHandlerError):
    """Signal a permanent projection failure."""


@dataclass(frozen=True, slots=True)
class ProjectionDispatcherConfig:
    batch_size: int = 50
    lease_seconds: int = 60
    retry_base_seconds: int = 5
    retry_max_seconds: int = 300

    def __post_init__(self) -> None:
        values = (
            self.batch_size,
            self.lease_seconds,
            self.retry_base_seconds,
            self.retry_max_seconds,
        )
        if any(type(value) is not int or value < 1 for value in values):
            raise ProjectionDispatchValidationError(
                'Projection dispatcher parameters must be positive integers.'
            )
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ProjectionDispatchValidationError(
                'Projection retry maximum must not be below its base.'
            )


DEFAULT_DISPATCHER_CONFIG = ProjectionDispatcherConfig()


@dataclass(frozen=True, slots=True)
class ProjectionClaim:
    event: ProjectionEventEnvelope
    lease_owner: str
    lease_token: uuid.UUID
    lease_expires_at: datetime


@dataclass(frozen=True, slots=True)
class ProjectionDispatchResult:
    event_uid: uuid.UUID
    status: str
    error_code: str | None = None


def _validated_code(value: object) -> str:
    if type(value) is not str or _CODE_RE.fullmatch(value) is None:
        raise ProjectionDispatchValidationError(
            'Projection error or reason code is invalid.'
        )
    return value


def _validated_worker_id(value: object) -> str:
    if type(value) is not str or _WORKER_RE.fullmatch(value) is None:
        raise ProjectionDispatchValidationError(
            'Projection worker identifier is invalid.'
        )
    return value


def _validated_positive_limit(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ProjectionDispatchValidationError(
            'Projection batch limit must be a positive integer.'
        )
    return value


def _validated_now(value: datetime | None) -> datetime:
    current = timezone.now() if value is None else value
    if not isinstance(current, datetime) or timezone.is_naive(current):
        raise ProjectionDispatchValidationError(
            'Projection dispatcher time must be timezone-aware.'
        )
    return current.astimezone(datetime_timezone.utc)


def _validated_event_uid(value: uuid.UUID | str) -> uuid.UUID:
    try:
        return parse_uuid7(value)
    except (TypeError, UUID7ValidationError):
        raise ProjectionDispatchValidationError(
            'Projection event UID must be a canonical UUIDv7.'
        ) from None


def _validated_lease_token(value: uuid.UUID | str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError):
            raise ProjectionDispatchValidationError(
                'Projection lease token must be a canonical UUIDv4.'
            ) from None
        if str(parsed) != value:
            raise ProjectionDispatchValidationError(
                'Projection lease token must be a canonical UUIDv4.'
            )
    else:
        raise ProjectionDispatchValidationError(
            'Projection lease token must be a canonical UUIDv4.'
        )
    if parsed.version != 4:
        raise ProjectionDispatchValidationError(
            'Projection lease token must be a canonical UUIDv4.'
        )
    return parsed


def _database_alias(using: str | None) -> str:
    return using or router.db_for_write(ProjectionOutboxEvent)


def _require_owned_transaction_boundary(database: str) -> None:
    if connections[database].in_atomic_block:
        raise ProjectionDispatchValidationError(
            'Projection dispatcher operation must own its transaction boundary.'
        )


def compute_projection_error_digest(error: BaseException) -> str:
    """Hash an in-memory error without persisting or logging its raw text."""

    if not isinstance(error, BaseException):
        raise ProjectionDispatchValidationError(
            'Projection error digest input must be an exception.'
        )
    source = error
    if isinstance(error, ProjectionHandlerError) and error.cause is not None:
        source = error.cause
    elif error.__cause__ is not None:
        source = error.__cause__
    source_type = type(source)
    try:
        source_text = str(source)
    except Exception:
        source_text = ''
    material = (
        f'{source_type.__module__}.{source_type.__qualname__}\x00{source_text}'
    ).encode('utf-8', errors='replace')
    return hashlib.sha256(material).hexdigest()


def projection_retry_delay_seconds(
    *,
    event_uid: uuid.UUID | str,
    attempts: int,
    config: ProjectionDispatcherConfig = DEFAULT_DISPATCHER_CONFIG,
) -> int:
    """Return deterministic capped exponential backoff with 0..20% jitter."""

    canonical_uid = _validated_event_uid(event_uid)
    if type(attempts) is not int or not 1 <= attempts <= 32:
        raise ProjectionDispatchValidationError(
            'Projection retry attempts must be from 1 through 32.'
        )
    if not isinstance(config, ProjectionDispatcherConfig):
        raise ProjectionDispatchValidationError(
            'Projection dispatcher configuration is invalid.'
        )
    jitter_seed = int.from_bytes(
        hashlib.sha256(canonical_uid.bytes).digest()[:8],
        byteorder='big',
    )
    jitter = (jitter_seed / ((1 << 64) - 1)) * 0.20
    uncapped = math.ceil(
        config.retry_base_seconds
        * (2 ** (attempts - 1))
        * (1 + jitter)
    )
    return min(config.retry_max_seconds, uncapped)


def _handler_query(registry: ProjectionHandlerRegistry) -> models.Q:
    query = models.Q(pk__in=[])
    for key in registry.keys:
        query |= models.Q(
            cursor__target=key.target,
            event_type=key.event_type,
            schema_version=key.schema_version,
        )
    return query


def _claim_lock(queryset, database: str):
    connection = connections[database]
    if connection.vendor == 'sqlite':
        return queryset.select_for_update()
    if not connection.features.has_select_for_update:
        raise ProjectionDatabaseCapabilityError(
            'Projection database does not support row locking.'
        )
    if connection.vendor == 'mysql':
        if not connection.features.has_select_for_update_skip_locked:
            raise ProjectionDatabaseCapabilityError(
                'Projection MySQL database does not support skip_locked.'
            )
        return queryset.select_for_update(skip_locked=True)
    if connection.features.has_select_for_update_skip_locked:
        return queryset.select_for_update(skip_locked=True)
    return queryset.select_for_update()


def _event_envelope(event: ProjectionOutboxEvent) -> ProjectionEventEnvelope:
    return ProjectionEventEnvelope(
        uid=event.uid,
        project_uid=event.cursor.project.uid,
        cursor_id=event.cursor_id,
        target=event.cursor.target,
        aggregate_type=event.cursor.aggregate_type,
        aggregate_uid=event.cursor.aggregate_uid,
        causation_uid=event.causation_uid,
        event_type=event.event_type,
        schema_version=event.schema_version,
        payload=copy.deepcopy(event.payload),
        payload_hash=event.payload_hash,
        idempotency_key=event.idempotency_key,
        sequence=event.sequence,
        attempt=event.attempts,
    )


def claim_projection_events(
    *,
    registry: ProjectionHandlerRegistry,
    worker_id: str,
    config: ProjectionDispatcherConfig = DEFAULT_DISPATCHER_CONFIG,
    limit: int | None = None,
    now: datetime | None = None,
    using: str | None = None,
) -> tuple[ProjectionClaim, ...]:
    """Claim eligible aggregate heads in one short, owned transaction."""

    if not isinstance(registry, ProjectionHandlerRegistry):
        raise ProjectionDispatchValidationError(
            'Projection handler registry is invalid.'
        )
    worker_id = _validated_worker_id(worker_id)
    if not isinstance(config, ProjectionDispatcherConfig):
        raise ProjectionDispatchValidationError(
            'Projection dispatcher configuration is invalid.'
        )
    batch_limit = config.batch_size if limit is None else _validated_positive_limit(limit)
    current = _validated_now(now)
    database = _database_alias(using)
    _require_owned_transaction_boundary(database)
    if not registry.keys:
        return ()

    lease_expires_at = current + timedelta(seconds=config.lease_seconds)
    claims: list[ProjectionClaim] = []
    with transaction.atomic(using=database):
        queryset = (
            ProjectionOutboxEvent.objects.using(database)
            .filter(
                _handler_query(registry),
                status__in=(
                    ProjectionOutboxStatus.PENDING,
                    ProjectionOutboxStatus.RETRY,
                ),
                next_retry_at__lte=current,
                sequence=models.F('cursor__last_completed_sequence') + 1,
                attempts__lt=models.F('max_attempts'),
            )
            # Keep the locking join scoped to the aggregate cursor.  Joining
            # the shared project row here makes MySQL lock it as part of the
            # SELECT ... FOR UPDATE, so a second worker using SKIP LOCKED can
            # incorrectly skip every ready aggregate for the same project.
            .select_related('cursor')
            # Independent aggregate heads have no global ordering contract.
            # Clearing the model ordering also prevents MySQL from filesorting
            # and locking every eligible row before applying the batch limit.
            .order_by()
        )
        events = list(_claim_lock(queryset, database)[:batch_limit])
        for event in events:
            event.status = ProjectionOutboxStatus.PROCESSING
            event.attempts += 1
            event.lease_owner = worker_id
            event.lease_token = uuid.uuid4()
            event.lease_expires_at = lease_expires_at
            event.save(
                using=database,
                update_fields=[
                    'status',
                    'attempts',
                    'lease_owner',
                    'lease_token',
                    'lease_expires_at',
                    'updated_at',
                ],
            )
            claims.append(
                ProjectionClaim(
                    event=_event_envelope(event),
                    lease_owner=worker_id,
                    lease_token=event.lease_token,
                    lease_expires_at=lease_expires_at,
                )
            )
    return tuple(claims)


def _lock_event_and_cursor(
    *,
    event_uid: uuid.UUID,
    database: str,
) -> tuple[ProjectionOutboxEvent, ProjectionAggregateCursor]:
    cursor_id = (
        ProjectionOutboxEvent.objects.using(database)
        .filter(pk=event_uid)
        .values_list('cursor_id', flat=True)
        .first()
    )
    if cursor_id is None:
        raise ProjectionStateTransitionError(
            'Projection event is unavailable for transition.'
        )
    cursor = (
        ProjectionAggregateCursor.objects.using(database)
        .select_for_update()
        .select_related('project')
        .get(pk=cursor_id)
    )
    event = (
        ProjectionOutboxEvent.objects.using(database)
        .select_for_update()
        .get(pk=event_uid)
    )
    event.cursor = cursor
    return event, cursor


def _require_active_head_lease(
    *,
    event: ProjectionOutboxEvent,
    cursor: ProjectionAggregateCursor,
    lease_token: uuid.UUID,
    now: datetime,
) -> None:
    if (
        event.status != ProjectionOutboxStatus.PROCESSING
        or event.lease_token != lease_token
        or event.lease_expires_at is None
        or event.lease_expires_at <= now
        or event.sequence != cursor.last_completed_sequence + 1
    ):
        raise ProjectionLeaseRejectedError(
            'Projection worker result was rejected.'
        )


def _clear_lease(event: ProjectionOutboxEvent) -> None:
    event.lease_owner = None
    event.lease_token = None
    event.lease_expires_at = None


def ack_projection_event(
    *,
    event_uid: uuid.UUID | str,
    lease_token: uuid.UUID | str,
    now: datetime | None = None,
    using: str | None = None,
) -> ProjectionOutboxEvent:
    """Acknowledge a current, unexpired aggregate-head lease exactly once."""

    canonical_uid = _validated_event_uid(event_uid)
    canonical_token = _validated_lease_token(lease_token)
    current = _validated_now(now)
    database = _database_alias(using)
    _require_owned_transaction_boundary(database)
    with transaction.atomic(using=database):
        event, cursor = _lock_event_and_cursor(
            event_uid=canonical_uid,
            database=database,
        )
        _require_active_head_lease(
            event=event,
            cursor=cursor,
            lease_token=canonical_token,
            now=current,
        )
        if cursor.last_completed_sequence != event.sequence - 1:
            raise ProjectionStateTransitionError(
                'Projection cursor cannot advance out of order.'
            )

        cursor.last_completed_sequence = event.sequence
        cursor.save(
            using=database,
            update_fields=['last_completed_sequence', 'updated_at'],
        )
        event.status = ProjectionOutboxStatus.SUCCEEDED
        event.completed_at = current
        _clear_lease(event)
        event.save(
            using=database,
            update_fields=[
                'status',
                'completed_at',
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'updated_at',
            ],
        )
    return event


def _failure_digest(error: BaseException) -> str:
    return compute_projection_error_digest(error)


def retry_projection_event(
    *,
    event_uid: uuid.UUID | str,
    lease_token: uuid.UUID | str,
    error_code: str,
    error: BaseException,
    config: ProjectionDispatcherConfig = DEFAULT_DISPATCHER_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> ProjectionOutboxEvent:
    """Record a retryable failure or dead-letter an exhausted event."""

    canonical_uid = _validated_event_uid(event_uid)
    canonical_token = _validated_lease_token(lease_token)
    safe_code = _validated_code(error_code)
    if not isinstance(config, ProjectionDispatcherConfig):
        raise ProjectionDispatchValidationError(
            'Projection dispatcher configuration is invalid.'
        )
    digest = _failure_digest(error)
    current = _validated_now(now)
    database = _database_alias(using)
    _require_owned_transaction_boundary(database)
    with transaction.atomic(using=database):
        event, cursor = _lock_event_and_cursor(
            event_uid=canonical_uid,
            database=database,
        )
        _require_active_head_lease(
            event=event,
            cursor=cursor,
            lease_token=canonical_token,
            now=current,
        )
        event.last_error_code = safe_code
        event.last_error_digest = digest
        _clear_lease(event)
        update_fields = [
            'status',
            'last_error_code',
            'last_error_digest',
            'lease_owner',
            'lease_token',
            'lease_expires_at',
            'updated_at',
        ]
        if event.attempts >= event.max_attempts:
            event.status = ProjectionOutboxStatus.DEAD_LETTER
            event.dead_letter_at = current
            update_fields.append('dead_letter_at')
        else:
            delay = projection_retry_delay_seconds(
                event_uid=event.uid,
                attempts=event.attempts,
                config=config,
            )
            event.status = ProjectionOutboxStatus.RETRY
            event.next_retry_at = current + timedelta(seconds=delay)
            update_fields.append('next_retry_at')
        event.save(using=database, update_fields=update_fields)
    return event


def dead_letter_projection_event(
    *,
    event_uid: uuid.UUID | str,
    lease_token: uuid.UUID | str,
    error_code: str,
    error: BaseException,
    now: datetime | None = None,
    using: str | None = None,
) -> ProjectionOutboxEvent:
    """Record an explicit permanent failure without advancing its cursor."""

    canonical_uid = _validated_event_uid(event_uid)
    canonical_token = _validated_lease_token(lease_token)
    safe_code = _validated_code(error_code)
    digest = _failure_digest(error)
    current = _validated_now(now)
    database = _database_alias(using)
    _require_owned_transaction_boundary(database)
    with transaction.atomic(using=database):
        event, cursor = _lock_event_and_cursor(
            event_uid=canonical_uid,
            database=database,
        )
        _require_active_head_lease(
            event=event,
            cursor=cursor,
            lease_token=canonical_token,
            now=current,
        )
        event.status = ProjectionOutboxStatus.DEAD_LETTER
        event.last_error_code = safe_code
        event.last_error_digest = digest
        event.dead_letter_at = current
        _clear_lease(event)
        event.save(
            using=database,
            update_fields=[
                'status',
                'last_error_code',
                'last_error_digest',
                'dead_letter_at',
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'updated_at',
            ],
        )
    return event


def reap_expired_projection_leases(
    *,
    config: ProjectionDispatcherConfig = DEFAULT_DISPATCHER_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> tuple[uuid.UUID, ...]:
    """Return expired head leases to retry or dead-letter when exhausted."""

    if not isinstance(config, ProjectionDispatcherConfig):
        raise ProjectionDispatchValidationError(
            'Projection dispatcher configuration is invalid.'
        )
    current = _validated_now(now)
    database = _database_alias(using)
    _require_owned_transaction_boundary(database)
    recovered: list[uuid.UUID] = []
    stable_digest = hashlib.sha256(_LEASE_EXPIRED_CODE.encode('ascii')).hexdigest()
    with transaction.atomic(using=database):
        queryset = (
            ProjectionOutboxEvent.objects.using(database)
            .filter(
                status=ProjectionOutboxStatus.PROCESSING,
                lease_expires_at__lte=current,
                sequence=models.F('cursor__last_completed_sequence') + 1,
            )
            .order_by('lease_expires_at', 'uid')
        )
        events = list(_claim_lock(queryset, database)[:config.batch_size])
        for event in events:
            event.last_error_code = _LEASE_EXPIRED_CODE
            event.last_error_digest = stable_digest
            _clear_lease(event)
            update_fields = [
                'status',
                'last_error_code',
                'last_error_digest',
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'updated_at',
            ]
            if event.attempts >= event.max_attempts:
                event.status = ProjectionOutboxStatus.DEAD_LETTER
                event.dead_letter_at = current
                update_fields.append('dead_letter_at')
            else:
                event.status = ProjectionOutboxStatus.RETRY
                event.next_retry_at = current
                update_fields.append('next_retry_at')
            event.save(using=database, update_fields=update_fields)
            recovered.append(event.uid)
    return tuple(recovered)


def _validated_actor(actor, database: str):
    UserModel = get_user_model()
    if not isinstance(actor, UserModel) or actor.pk is None:
        raise ProjectionDispatchValidationError(
            'Projection requeue actor must be a saved user.'
        )
    if actor._state.db is not None and actor._state.db != database:
        raise ProjectionDispatchValidationError(
            'Projection requeue actor belongs to a different database.'
        )
    if not UserModel.objects.using(database).filter(pk=actor.pk).exists():
        raise ProjectionDispatchValidationError(
            'Projection requeue actor is unavailable.'
        )
    return actor


def requeue_dead_letter_event(
    *,
    event_uid: uuid.UUID | str,
    actor,
    reason_code: str,
    now: datetime | None = None,
    using: str | None = None,
) -> ProjectionOutboxEvent:
    """Audit and requeue only the current aggregate-head dead-letter event."""

    canonical_uid = _validated_event_uid(event_uid)
    safe_reason = _validated_code(reason_code)
    current = _validated_now(now)
    database = _database_alias(using)
    _require_owned_transaction_boundary(database)
    actor = _validated_actor(actor, database)
    with transaction.atomic(using=database):
        event, cursor = _lock_event_and_cursor(
            event_uid=canonical_uid,
            database=database,
        )
        if (
            event.status != ProjectionOutboxStatus.DEAD_LETTER
            or event.sequence != cursor.last_completed_sequence + 1
        ):
            raise ProjectionStateTransitionError(
                'Projection dead-letter event is not the current aggregate head.'
            )
        event.status = ProjectionOutboxStatus.RETRY
        event.attempts = 0
        event.next_retry_at = current
        event.requeue_count += 1
        event.last_requeued_at = current
        event.last_requeued_by = actor
        event.last_requeue_reason_code = safe_reason
        event.completed_at = None
        _clear_lease(event)
        event.save(
            using=database,
            update_fields=[
                'status',
                'attempts',
                'next_retry_at',
                'requeue_count',
                'last_requeued_at',
                'last_requeued_by',
                'last_requeue_reason_code',
                'completed_at',
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'updated_at',
            ],
        )
    return event


def dispatch_projection_batch(
    *,
    registry: ProjectionHandlerRegistry,
    worker_id: str,
    config: ProjectionDispatcherConfig = DEFAULT_DISPATCHER_CONFIG,
    now: datetime | None = None,
    using: str | None = None,
) -> tuple[ProjectionDispatchResult, ...]:
    """Claim, run handlers outside claim transactions, and record outcomes."""

    claims = claim_projection_events(
        registry=registry,
        worker_id=worker_id,
        config=config,
        now=now,
        using=using,
    )
    results: list[ProjectionDispatchResult] = []
    for claim in claims:
        handler = registry.require(
            target=claim.event.target,
            event_type=claim.event.event_type,
            schema_version=claim.event.schema_version,
        )
        try:
            handler.handle(claim.event)
        except PermanentProjectionError as error:
            transition = dead_letter_projection_event
            transition_arguments = {
                'error_code': error.code,
                'error': error,
            }
        except RetryableProjectionError as error:
            transition = retry_projection_event
            transition_arguments = {
                'error_code': error.code,
                'error': error,
                'config': config,
            }
        except Exception as error:
            transition = retry_projection_event
            transition_arguments = {
                'error_code': _UNEXPECTED_HANDLER_CODE,
                'error': error,
                'config': config,
            }
        else:
            transition = ack_projection_event
            transition_arguments = {}

        try:
            event = transition(
                event_uid=claim.event.uid,
                lease_token=claim.lease_token,
                now=now,
                using=using,
                **transition_arguments,
            )
        except ProjectionLeaseRejectedError:
            results.append(
                ProjectionDispatchResult(
                    event_uid=claim.event.uid,
                    status='lease_rejected',
                )
            )
        else:
            results.append(
                ProjectionDispatchResult(
                    event_uid=event.uid,
                    status=event.status,
                    error_code=(
                        None
                        if event.status == ProjectionOutboxStatus.SUCCEEDED
                        else event.last_error_code
                    ),
                )
            )
    return tuple(results)


__all__ = [
    'DEFAULT_DISPATCHER_CONFIG',
    'PermanentProjectionError',
    'ProjectionClaim',
    'ProjectionDatabaseCapabilityError',
    'ProjectionDispatchResult',
    'ProjectionDispatchValidationError',
    'ProjectionDispatcherConfig',
    'ProjectionHandlerError',
    'ProjectionLeaseRejectedError',
    'ProjectionStateTransitionError',
    'RetryableProjectionError',
    'ack_projection_event',
    'claim_projection_events',
    'compute_projection_error_digest',
    'dead_letter_projection_event',
    'dispatch_projection_batch',
    'projection_retry_delay_seconds',
    'reap_expired_projection_leases',
    'requeue_dead_letter_event',
]
