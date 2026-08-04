"""Database schema for inert knowledge-platform infrastructure."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models
from django.utils import timezone

from apps.core.identifiers import UUID7ValidationError, generate_uuid7, parse_uuid7
from apps.knowledge.projections.canonical import (
    DIGEST_PATTERN,
    IDENTIFIER_PATTERN,
    SCHEMA_VERSION_PATTERN,
    ProjectionIdentityValidationError,
    ProjectionPayloadValidationError,
    compute_projection_idempotency_key,
    compute_projection_payload_hash,
)


class ProjectionTarget(models.TextChoices):
    QDRANT = 'qdrant', 'Qdrant'
    NEO4J = 'neo4j', 'Neo4j'
    OBJECT_STORAGE = 'object_storage', 'Object storage'


class ProjectionOutboxStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    PROCESSING = 'processing', 'Processing'
    RETRY = 'retry', 'Retry'
    SUCCEEDED = 'succeeded', 'Succeeded'
    DEAD_LETTER = 'dead_letter', 'Dead letter'


def _parse_uuid4(value: uuid.UUID | str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError):
            raise ValueError('Lease token must be a canonical UUIDv4.') from None
        if str(parsed) != value:
            raise ValueError('Lease token must be a canonical UUIDv4.')
    else:
        raise TypeError('Lease token must be a UUID or string.')
    if parsed.version != 4:
        raise ValueError('Lease token must be a UUIDv4.')
    return parsed


class ProjectionAggregateCursor(models.Model):
    """A private per-project aggregate cursor used to serialize projections."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'project_id',
        'target',
        'aggregate_type',
        'aggregate_uid',
    )

    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.PROTECT,
        related_name='projection_aggregate_cursors',
    )
    target = models.CharField(max_length=32, choices=ProjectionTarget.choices)
    aggregate_type = models.CharField(max_length=64)
    aggregate_uid = models.UUIDField()
    next_sequence = models.PositiveBigIntegerField(default=1)
    last_completed_sequence = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'projection_aggregate_cursors'
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'target', 'aggregate_type', 'aggregate_uid'],
                name='proj_cursor_identity_uq',
            ),
            models.CheckConstraint(
                check=models.Q(target__in=ProjectionTarget.values),
                name='proj_cursor_target_ck',
            ),
            models.CheckConstraint(
                check=models.Q(aggregate_type__regex=IDENTIFIER_PATTERN),
                name='proj_cursor_aggregate_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_completed_sequence__gte=0)
                    & models.Q(next_sequence__gte=1)
                    & models.Q(next_sequence__gt=models.F('last_completed_sequence'))
                ),
                name='proj_cursor_sequence_ck',
            ),
        ]

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        if 'id' in field_names:
            instance._persisted_id = instance.id
        return instance

    def save(self, *args, **kwargs):
        try:
            self.aggregate_uid = parse_uuid7(self.aggregate_uid)
        except (TypeError, UUID7ValidationError):
            raise ValidationError(
                {
                    'aggregate_uid': ValidationError(
                        'Projection aggregate UID must be a UUIDv7.',
                        code='invalid',
                    )
                }
            ) from None

        if not self._state.adding:
            database = kwargs.get('using') or self._state.db
            persisted_id = getattr(self, '_persisted_id', self.id)
            persisted = (
                type(self).objects.using(database)
                .filter(pk=persisted_id)
                .values('id', *self._IMMUTABLE_IDENTITY_FIELDS)
                .first()
            )
            if persisted is not None:
                if self.id != persisted['id']:
                    raise ValidationError(
                        {
                            'id': ValidationError(
                                'Projection cursor ID is immutable.',
                                code='immutable',
                            )
                        }
                    )
                if any(
                    getattr(self, field) != persisted[field]
                    for field in self._IMMUTABLE_IDENTITY_FIELDS
                ):
                    raise ValidationError(
                        {
                            'aggregate_uid': ValidationError(
                                'Projection cursor identity is immutable.',
                                code='immutable',
                            )
                        }
                    )

        self.full_clean(validate_unique=False, validate_constraints=False)
        result = super().save(*args, **kwargs)
        self._persisted_id = self.id
        return result

    def __str__(self):
        return f'ProjectionAggregateCursor {self.pk}'


class ProjectionOutboxEvent(models.Model):
    """A transactionally enqueued projection event; no dispatcher is implied."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'cursor_id',
        'causation_uid',
        'event_type',
        'schema_version',
        'payload',
        'payload_hash',
        'idempotency_key',
        'sequence',
    )

    uid = models.UUIDField(
        primary_key=True,
        default=generate_uuid7,
        editable=False,
    )
    cursor = models.ForeignKey(
        ProjectionAggregateCursor,
        on_delete=models.PROTECT,
        related_name='events',
    )
    causation_uid = models.UUIDField()
    event_type = models.CharField(max_length=64)
    schema_version = models.CharField(max_length=64)
    payload = models.JSONField()
    payload_hash = models.CharField(max_length=64, editable=False, blank=True)
    idempotency_key = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        blank=True,
    )
    sequence = models.PositiveBigIntegerField()
    status = models.CharField(
        max_length=16,
        choices=ProjectionOutboxStatus.choices,
        default=ProjectionOutboxStatus.PENDING,
    )
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=8)
    next_retry_at = models.DateTimeField(default=timezone.now)
    lease_owner = models.CharField(max_length=128, null=True, blank=True)
    lease_token = models.UUIDField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=64, null=True, blank=True)
    last_error_digest = models.CharField(max_length=64, null=True, blank=True)
    dead_letter_at = models.DateTimeField(null=True, blank=True)
    requeue_count = models.PositiveIntegerField(default=0)
    last_requeued_at = models.DateTimeField(null=True, blank=True)
    last_requeued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='requeued_projection_outbox_events',
        null=True,
        blank=True,
    )
    last_requeue_reason_code = models.CharField(
        max_length=64,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'projection_outbox_events'
        ordering = ['created_at', 'uid']
        indexes = [
            models.Index(
                fields=['status', 'next_retry_at', 'created_at'],
                name='proj_event_ready_idx',
            ),
            models.Index(
                fields=['cursor', 'status', 'sequence'],
                name='proj_event_cursor_idx',
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['cursor', 'sequence'],
                name='proj_event_cursor_seq_uq',
            ),
            models.CheckConstraint(
                check=models.Q(event_type__regex=IDENTIFIER_PATTERN),
                name='proj_event_type_ck',
            ),
            models.CheckConstraint(
                check=models.Q(schema_version__regex=SCHEMA_VERSION_PATTERN),
                name='proj_event_schema_ck',
            ),
            models.CheckConstraint(
                check=models.Q(payload_hash__regex=DIGEST_PATTERN),
                name='proj_event_payload_hash_ck',
            ),
            models.CheckConstraint(
                check=models.Q(idempotency_key__regex=DIGEST_PATTERN),
                name='proj_event_idem_hash_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=ProjectionOutboxStatus.values),
                name='proj_event_status_ck',
            ),
            models.CheckConstraint(
                check=models.Q(sequence__gte=1),
                name='proj_event_sequence_ck',
            ),
            models.CheckConstraint(
                check=models.Q(max_attempts__gte=1, max_attempts__lte=32),
                name='proj_event_max_attempts_ck',
            ),
            models.CheckConstraint(
                check=models.Q(attempts__lte=models.F('max_attempts')),
                name='proj_event_attempts_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_code__isnull=True)
                    | models.Q(last_error_code__regex=IDENTIFIER_PATTERN)
                ),
                name='proj_event_error_code_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_digest__isnull=True)
                    | models.Q(last_error_digest__regex=DIGEST_PATTERN)
                ),
                name='proj_event_error_digest_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_requeue_reason_code__isnull=True)
                    | models.Q(last_requeue_reason_code__regex=IDENTIFIER_PATTERN)
                ),
                name='proj_event_requeue_code_ck',
            ),
        ]

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        if 'uid' in field_names:
            instance._persisted_uid = instance.uid
        return instance

    def _set_canonical_hashes(self) -> None:
        try:
            payload_hash = compute_projection_payload_hash(self.payload)
        except ProjectionPayloadValidationError as exc:
            raise ValidationError(
                {'payload': ValidationError(str(exc), code='invalid')}
            ) from None

        try:
            cursor = self.cursor
            project_uid = cursor.project.uid
        except ObjectDoesNotExist:
            raise ValidationError(
                {
                    'cursor': ValidationError(
                        'Projection cursor is unavailable.',
                        code='invalid',
                    )
                }
            ) from None

        try:
            idempotency_key = compute_projection_idempotency_key(
                project_uid=project_uid,
                target=cursor.target,
                aggregate_type=cursor.aggregate_type,
                aggregate_uid=cursor.aggregate_uid,
                causation_uid=self.causation_uid,
                event_type=self.event_type,
                schema_version=self.schema_version,
                payload_hash=payload_hash,
            )
        except ProjectionIdentityValidationError as exc:
            model_field = exc.field if exc.field in {
                'causation_uid',
                'event_type',
                'schema_version',
                'payload_hash',
            } else 'cursor'
            raise ValidationError(
                {model_field: ValidationError(str(exc), code='invalid')}
            ) from None

        self.payload_hash = payload_hash
        self.idempotency_key = idempotency_key

    def clean(self):
        super().clean()
        self._set_canonical_hashes()

    def save(self, *args, **kwargs):
        try:
            self.uid = parse_uuid7(self.uid)
        except (TypeError, UUID7ValidationError):
            raise ValidationError(
                {
                    'uid': ValidationError(
                        'Projection event UID must be a UUIDv7.',
                        code='invalid',
                    )
                }
            ) from None
        try:
            self.causation_uid = parse_uuid7(self.causation_uid)
        except (TypeError, UUID7ValidationError):
            raise ValidationError(
                {
                    'causation_uid': ValidationError(
                        'Projection causation UID must be a UUIDv7.',
                        code='invalid',
                    )
                }
            ) from None
        if self.lease_token is not None:
            try:
                self.lease_token = _parse_uuid4(self.lease_token)
            except (TypeError, ValueError):
                raise ValidationError(
                    {
                        'lease_token': ValidationError(
                            'Projection lease token must be a UUIDv4.',
                            code='invalid',
                        )
                    }
                ) from None
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 32:
            raise ValidationError(
                {
                    'max_attempts': ValidationError(
                        'Projection max attempts must be from 1 through 32.',
                        code='invalid',
                    )
                }
            )
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValidationError(
                {
                    'sequence': ValidationError(
                        'Projection sequence must be a positive integer.',
                        code='invalid',
                    )
                }
            )

        self._set_canonical_hashes()
        if not self._state.adding:
            database = kwargs.get('using') or self._state.db
            persisted_uid = getattr(self, '_persisted_uid', self.uid)
            persisted = (
                type(self).objects.using(database)
                .filter(pk=persisted_uid)
                .values('uid', *self._IMMUTABLE_IDENTITY_FIELDS)
                .first()
            )
            if persisted is not None:
                if self.uid != persisted['uid']:
                    raise ValidationError(
                        {
                            'uid': ValidationError(
                                'Projection event UID is immutable.',
                                code='immutable',
                            )
                        }
                    )
                if any(
                    getattr(self, field) != persisted[field]
                    for field in self._IMMUTABLE_IDENTITY_FIELDS
                ):
                    raise ValidationError(
                        {
                            'idempotency_key': ValidationError(
                                'Projection event identity is immutable.',
                                code='immutable',
                            )
                        }
                    )

        self.full_clean(validate_unique=False, validate_constraints=False)
        result = super().save(*args, **kwargs)
        self._persisted_uid = self.uid
        return result

    def __str__(self):
        return f'ProjectionOutboxEvent {self.uid}'


# WP-201 core models live in a focused module so the existing, already-shipped
# Projection Outbox implementation remains reviewable and unchanged.
from apps.knowledge.knowledge_models import (  # noqa: E402,F401
    ArtifactRevision,
    IngestionJob,
    KnowledgeArtifact,
    KnowledgeChunk,
    KnowledgeSource,
    SourceSyncCursor,
)


__all__ = [
    'ArtifactRevision',
    'IngestionJob',
    'KnowledgeArtifact',
    'KnowledgeChunk',
    'KnowledgeSource',
    'ProjectionAggregateCursor',
    'ProjectionOutboxEvent',
    'SourceSyncCursor',
]
