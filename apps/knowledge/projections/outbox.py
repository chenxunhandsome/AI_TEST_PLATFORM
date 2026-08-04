"""Transactional enqueue service for the inert Projection Outbox schema."""

from __future__ import annotations

import uuid

from django.db import IntegrityError, router, transaction

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.models import (
    ProjectionAggregateCursor,
    ProjectionOutboxEvent,
)
from apps.knowledge.projections.canonical import (
    compute_projection_idempotency_key,
    compute_projection_payload_hash,
)
from apps.projects.models import Project


class ProjectionEnqueueValidationError(ValueError):
    """Raised when enqueue context is incomplete or inconsistent."""


class ProjectionTransactionRequiredError(RuntimeError):
    """Raised when a producer is not already inside its business transaction."""


def _validated_project(project: Project, database: str) -> Project:
    if not isinstance(project, Project) or project.pk is None:
        raise ProjectionEnqueueValidationError(
            'Projection enqueue requires a saved project.'
        )
    if project._state.db is not None and project._state.db != database:
        raise ProjectionEnqueueValidationError(
            'Projection project belongs to a different database.'
        )
    try:
        project.uid = parse_uuid7(project.uid)
    except (TypeError, UUID7ValidationError):
        raise ProjectionEnqueueValidationError(
            'Projection project UID must be a UUIDv7.'
        ) from None
    persisted_uid = (
        Project.objects.using(database)
        .filter(pk=project.pk)
        .values_list('uid', flat=True)
        .first()
    )
    if persisted_uid is None or persisted_uid != project.uid:
        raise ProjectionEnqueueValidationError(
            'Projection project identity is unavailable or inconsistent.'
        )
    return project


def enqueue_projection_event(
    *,
    project: Project,
    target: str,
    aggregate_type: str,
    aggregate_uid: uuid.UUID | str,
    causation_uid: uuid.UUID | str,
    event_type: str,
    schema_version: str,
    payload: object,
    max_attempts: int = 8,
    using: str | None = None,
) -> ProjectionOutboxEvent:
    """Create or return one idempotent event inside the caller's transaction.

    This function deliberately does not open the outer transaction and never
    defers event creation to ``transaction.on_commit``. A nested savepoint is
    used only so a database uniqueness race can return the winning event
    without consuming a cursor sequence.
    """

    if not isinstance(project, Project):
        raise ProjectionEnqueueValidationError(
            'Projection enqueue requires a saved project.'
        )
    database = (
        using
        or getattr(project._state, 'db', None)
        or router.db_for_write(ProjectionOutboxEvent, instance=project)
    )
    connection = transaction.get_connection(database)
    if not connection.in_atomic_block:
        raise ProjectionTransactionRequiredError(
            'Projection enqueue requires an existing transaction.atomic() block.'
        )
    project = _validated_project(project, database)
    if type(max_attempts) is not int or not 1 <= max_attempts <= 32:
        raise ProjectionEnqueueValidationError(
            'Projection max attempts must be an integer from 1 through 32.'
        )

    payload_hash = compute_projection_payload_hash(payload)
    identity = {
        'project_uid': project.uid,
        'target': target,
        'aggregate_type': aggregate_type,
        'aggregate_uid': aggregate_uid,
        'causation_uid': causation_uid,
        'event_type': event_type,
        'schema_version': schema_version,
        'payload_hash': payload_hash,
    }
    idempotency_key = compute_projection_idempotency_key(**identity)

    events = ProjectionOutboxEvent.objects.using(database)
    existing = events.filter(idempotency_key=idempotency_key).first()
    if existing is not None:
        return existing

    cursor_identity = {
        'project': project,
        'target': target,
        'aggregate_type': aggregate_type,
        'aggregate_uid': parse_uuid7(aggregate_uid),
    }
    canonical_causation_uid = parse_uuid7(causation_uid)

    try:
        with transaction.atomic(using=database, savepoint=True):
            cursor, _created = (
                ProjectionAggregateCursor.objects.using(database)
                .select_for_update()
                .get_or_create(**cursor_identity)
            )

            existing = events.filter(idempotency_key=idempotency_key).first()
            if existing is not None:
                return existing

            sequence = cursor.next_sequence
            cursor.next_sequence = sequence + 1
            cursor.save(
                using=database,
                update_fields=['next_sequence', 'updated_at'],
            )
            return events.create(
                cursor=cursor,
                causation_uid=canonical_causation_uid,
                event_type=event_type,
                schema_version=schema_version,
                payload=payload,
                payload_hash=payload_hash,
                idempotency_key=idempotency_key,
                sequence=sequence,
                max_attempts=max_attempts,
            )
    except IntegrityError:
        existing = events.filter(idempotency_key=idempotency_key).first()
        if existing is None:
            raise
        return existing


__all__ = [
    'ProjectionEnqueueValidationError',
    'ProjectionTransactionRequiredError',
    'enqueue_projection_event',
]
