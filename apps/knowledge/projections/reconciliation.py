"""Read-only drift checks and transactional Projection Outbox repairs."""

from __future__ import annotations

import copy
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone as datetime_timezone
from enum import Enum
from typing import Protocol, runtime_checkable

from django.db import router, transaction
from django.utils import timezone

from apps.core.identifiers import (
    UUID7ValidationError,
    generate_uuid7,
    parse_uuid7,
)
from apps.knowledge.models import ProjectionOutboxEvent, ProjectionTarget
from apps.knowledge.projections.canonical import (
    DIGEST_PATTERN,
    IDENTIFIER_PATTERN,
    SCHEMA_VERSION_PATTERN,
    ProjectionPayloadValidationError,
    canonical_projection_payload,
    compute_projection_idempotency_key,
    compute_projection_payload_hash,
)
from apps.knowledge.projections.outbox import (
    ProjectionTransactionRequiredError,
    enqueue_projection_event,
)
from apps.projects.models import Project


_DIGEST_RE = re.compile(DIGEST_PATTERN, re.ASCII)
_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_SCHEMA_VERSION_RE = re.compile(SCHEMA_VERSION_PATTERN, re.ASCII)


class ProjectionReconciliationValidationError(ValueError):
    """Raised with an input-free message for invalid reconciliation data."""


class ProjectionReconcilerRegistrationError(ValueError):
    """Raised for invalid or duplicate explicit reconciler registrations."""


class ProjectionReconcilerNotRegisteredError(LookupError):
    """Raised when no reconciler exists for an exact registry key."""


class ProjectionReconcilerExecutionError(RuntimeError):
    """Raised without raw provider details when a fake reconciler fails."""


class ProjectionRepairConflictError(RuntimeError):
    """Raised when one repair causation is reused with different content."""


class ProjectionDriftType(str, Enum):
    MISSING = 'missing'
    UNEXPECTED = 'unexpected'
    HASH_MISMATCH = 'hash_mismatch'
    OFFSET_MISMATCH = 'offset_mismatch'
    STALE = 'stale'
    NONE = 'none'


def _validated_uuid7(value: uuid.UUID | str, *, field: str) -> uuid.UUID:
    try:
        return parse_uuid7(value)
    except (TypeError, UUID7ValidationError):
        raise ProjectionReconciliationValidationError(
            f'Projection reconciliation {field} must be a canonical UUIDv7.'
        ) from None


def _validated_target(value: object) -> str:
    if not isinstance(value, str) or value not in ProjectionTarget.values:
        raise ProjectionReconciliationValidationError(
            'Projection reconciliation target is invalid.'
        )
    return str(value)


def _validated_identifier(value: object, *, field: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER_RE.fullmatch(value) is None:
        raise ProjectionReconciliationValidationError(
            f'Projection reconciliation {field} is invalid.'
        )
    return str(value)


def _validated_optional_digest(value: object, *, field: str) -> str | None:
    if value is None:
        return None
    if type(value) is not str or _DIGEST_RE.fullmatch(value) is None:
        raise ProjectionReconciliationValidationError(
            f'Projection reconciliation {field} is invalid.'
        )
    return value


def _validated_optional_offset(value: object, *, field: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ProjectionReconciliationValidationError(
            f'Projection reconciliation {field} is invalid.'
        )
    return value


def _validated_checked_at(value: object) -> datetime:
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ProjectionReconciliationValidationError(
            'Projection reconciliation checked_at must be timezone-aware.'
        )
    return value.astimezone(datetime_timezone.utc)


@dataclass(frozen=True, slots=True)
class ProjectionCheckContext:
    project_uid: uuid.UUID
    target: str
    aggregate_type: str
    aggregate_uid: uuid.UUID

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            'project_uid',
            _validated_uuid7(self.project_uid, field='project UID'),
        )
        object.__setattr__(self, 'target', _validated_target(self.target))
        object.__setattr__(
            self,
            'aggregate_type',
            _validated_identifier(self.aggregate_type, field='aggregate type'),
        )
        object.__setattr__(
            self,
            'aggregate_uid',
            _validated_uuid7(self.aggregate_uid, field='aggregate UID'),
        )


@dataclass(frozen=True, slots=True)
class ProjectionDrift:
    project_uid: uuid.UUID
    target: str
    aggregate_type: str
    aggregate_uid: uuid.UUID
    drift_type: str
    expected_hash: str | None = None
    expected_offset: int | None = None
    actual_hash: str | None = None
    actual_offset: int | None = None
    checked_at: datetime | None = None
    repair_event_uid: uuid.UUID | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            'project_uid',
            _validated_uuid7(self.project_uid, field='project UID'),
        )
        object.__setattr__(self, 'target', _validated_target(self.target))
        object.__setattr__(
            self,
            'aggregate_type',
            _validated_identifier(self.aggregate_type, field='aggregate type'),
        )
        object.__setattr__(
            self,
            'aggregate_uid',
            _validated_uuid7(self.aggregate_uid, field='aggregate UID'),
        )
        drift_value = (
            self.drift_type.value
            if isinstance(self.drift_type, ProjectionDriftType)
            else self.drift_type
        )
        if type(drift_value) is not str or drift_value not in {
            item.value for item in ProjectionDriftType
        }:
            raise ProjectionReconciliationValidationError(
                'Projection reconciliation drift type is invalid.'
            )
        object.__setattr__(self, 'drift_type', drift_value)
        object.__setattr__(
            self,
            'expected_hash',
            _validated_optional_digest(self.expected_hash, field='expected hash'),
        )
        object.__setattr__(
            self,
            'actual_hash',
            _validated_optional_digest(self.actual_hash, field='actual hash'),
        )
        object.__setattr__(
            self,
            'expected_offset',
            _validated_optional_offset(
                self.expected_offset,
                field='expected offset',
            ),
        )
        object.__setattr__(
            self,
            'actual_offset',
            _validated_optional_offset(self.actual_offset, field='actual offset'),
        )
        object.__setattr__(self, 'checked_at', _validated_checked_at(self.checked_at))
        if self.repair_event_uid is not None:
            object.__setattr__(
                self,
                'repair_event_uid',
                _validated_uuid7(self.repair_event_uid, field='repair event UID'),
            )


@dataclass(frozen=True, slots=True)
class ProjectionRepairPlan:
    event_type: str
    schema_version: str
    payload: object
    max_attempts: int = 8

    def __post_init__(self) -> None:
        if (
            type(self.event_type) is not str
            or _IDENTIFIER_RE.fullmatch(self.event_type) is None
        ):
            raise ProjectionReconciliationValidationError(
                'Projection repair event type is invalid.'
            )
        if (
            type(self.schema_version) is not str
            or len(self.schema_version) > 64
            or _SCHEMA_VERSION_RE.fullmatch(self.schema_version) is None
        ):
            raise ProjectionReconciliationValidationError(
                'Projection repair schema version is invalid.'
            )
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 32:
            raise ProjectionReconciliationValidationError(
                'Projection repair max attempts must be from 1 through 32.'
            )
        try:
            canonical = canonical_projection_payload(self.payload)
        except ProjectionPayloadValidationError as exc:
            raise ProjectionReconciliationValidationError(str(exc)) from None
        object.__setattr__(
            self,
            'payload',
            json.loads(canonical.decode('utf-8')),
        )


@dataclass(frozen=True, slots=True, order=True)
class ProjectionReconcilerKey:
    target: str
    aggregate_type: str


@runtime_checkable
class ProjectionReconciler(Protocol):
    def check(self, context: ProjectionCheckContext) -> ProjectionDrift:
        """Return one detached, safe drift report without writing state."""

    def plan_repair(self, drift: ProjectionDrift) -> ProjectionRepairPlan:
        """Return a pure repair event plan without external side effects."""


class ProjectionReconcilerRegistry:
    """Explicit reconciler registry with no global or import-time entries."""

    def __init__(self) -> None:
        self._reconcilers: dict[ProjectionReconcilerKey, ProjectionReconciler] = {}

    def register(
        self,
        *,
        target: str,
        aggregate_type: str,
        reconciler: ProjectionReconciler,
    ) -> ProjectionReconcilerKey:
        try:
            key = ProjectionReconcilerKey(
                target=_validated_target(target),
                aggregate_type=_validated_identifier(
                    aggregate_type,
                    field='aggregate type',
                ),
            )
        except ProjectionReconciliationValidationError as exc:
            raise ProjectionReconcilerRegistrationError(str(exc)) from None
        if not callable(getattr(reconciler, 'check', None)) or not callable(
            getattr(reconciler, 'plan_repair', None)
        ):
            raise ProjectionReconcilerRegistrationError(
                'Projection reconciler must provide check and plan_repair.'
            )
        if key in self._reconcilers:
            raise ProjectionReconcilerRegistrationError(
                'Projection reconciler key is already registered.'
            )
        self._reconcilers[key] = reconciler
        return key

    def resolve(
        self,
        *,
        target: str,
        aggregate_type: str,
    ) -> ProjectionReconciler | None:
        try:
            key = ProjectionReconcilerKey(
                target=_validated_target(target),
                aggregate_type=_validated_identifier(
                    aggregate_type,
                    field='aggregate type',
                ),
            )
        except ProjectionReconciliationValidationError:
            return None
        return self._reconcilers.get(key)

    def require(
        self,
        *,
        target: str,
        aggregate_type: str,
    ) -> ProjectionReconciler:
        reconciler = self.resolve(target=target, aggregate_type=aggregate_type)
        if reconciler is None:
            raise ProjectionReconcilerNotRegisteredError(
                'Projection reconciler is not registered.'
            )
        return reconciler

    @property
    def keys(self) -> tuple[ProjectionReconcilerKey, ...]:
        return tuple(sorted(self._reconcilers))

    def __len__(self) -> int:
        return len(self._reconcilers)


def _validated_registry(registry: object) -> ProjectionReconcilerRegistry:
    if not isinstance(registry, ProjectionReconcilerRegistry):
        raise ProjectionReconciliationValidationError(
            'Projection reconciler registry is invalid.'
        )
    return registry


def check_projection_drift(
    *,
    registry: ProjectionReconcilerRegistry,
    project_uid: uuid.UUID | str,
    target: str,
    aggregate_type: str,
    aggregate_uid: uuid.UUID | str,
) -> ProjectionDrift:
    """Run one registered, read-only drift check and validate its identity."""

    registry = _validated_registry(registry)
    context = ProjectionCheckContext(
        project_uid=project_uid,
        target=target,
        aggregate_type=aggregate_type,
        aggregate_uid=aggregate_uid,
    )
    reconciler = registry.require(
        target=context.target,
        aggregate_type=context.aggregate_type,
    )
    try:
        drift = reconciler.check(context)
    except Exception:
        raise ProjectionReconcilerExecutionError(
            'Projection reconciler check failed.'
        ) from None
    if not isinstance(drift, ProjectionDrift):
        raise ProjectionReconcilerExecutionError(
            'Projection reconciler returned an invalid drift report.'
        )
    if (
        drift.project_uid != context.project_uid
        or drift.target != context.target
        or drift.aggregate_type != context.aggregate_type
        or drift.aggregate_uid != context.aggregate_uid
        or drift.repair_event_uid is not None
    ):
        raise ProjectionReconcilerExecutionError(
            'Projection reconciler returned an inconsistent drift report.'
        )
    return drift


def _validated_project_for_repair(
    project: object,
    *,
    database: str,
) -> Project:
    if not isinstance(project, Project) or project.pk is None:
        raise ProjectionReconciliationValidationError(
            'Projection repair requires a saved project.'
        )
    if project._state.db is not None and project._state.db != database:
        raise ProjectionReconciliationValidationError(
            'Projection repair project belongs to a different database.'
        )
    project_uid = _validated_uuid7(project.uid, field='project UID')
    persisted_uid = (
        Project.objects.using(database)
        .filter(pk=project.pk)
        .values_list('uid', flat=True)
        .first()
    )
    if persisted_uid is None or persisted_uid != project_uid:
        raise ProjectionReconciliationValidationError(
            'Projection repair project identity is unavailable or inconsistent.'
        )
    return project


def _validated_repair_drift(
    drift: object,
    *,
    project_uid: uuid.UUID,
    target: str,
    aggregate_type: str,
    aggregate_uid: uuid.UUID,
) -> ProjectionDrift:
    if not isinstance(drift, ProjectionDrift):
        raise ProjectionReconciliationValidationError(
            'Projection repair requires a drift report.'
        )
    if (
        drift.project_uid != project_uid
        or drift.target != target
        or drift.aggregate_type != aggregate_type
        or drift.aggregate_uid != aggregate_uid
    ):
        raise ProjectionReconciliationValidationError(
            'Projection repair drift identity is inconsistent.'
        )
    if drift.drift_type == ProjectionDriftType.NONE.value:
        raise ProjectionReconciliationValidationError(
            'Projection repair is not allowed for a no-drift report.'
        )
    if drift.repair_event_uid is not None:
        raise ProjectionReconciliationValidationError(
            'Projection drift already references a repair event.'
        )
    return drift


def repair_projection_drift(
    *,
    registry: ProjectionReconcilerRegistry,
    project: Project,
    target: str,
    aggregate_type: str,
    aggregate_uid: uuid.UUID | str,
    drift: ProjectionDrift,
    causation_uid: uuid.UUID | str | None = None,
    using: str | None = None,
) -> uuid.UUID:
    """Create one head-ordered repair event through normal transactional enqueue."""

    registry = _validated_registry(registry)
    database = (
        using
        or getattr(getattr(project, '_state', None), 'db', None)
        or router.db_for_write(ProjectionOutboxEvent, instance=project)
    )
    if not transaction.get_connection(database).in_atomic_block:
        raise ProjectionTransactionRequiredError(
            'Projection repair requires an existing transaction.atomic() block.'
        )
    project = _validated_project_for_repair(project, database=database)
    canonical_target = _validated_target(target)
    canonical_aggregate_type = _validated_identifier(
        aggregate_type,
        field='aggregate type',
    )
    canonical_aggregate_uid = _validated_uuid7(
        aggregate_uid,
        field='aggregate UID',
    )
    drift = _validated_repair_drift(
        drift,
        project_uid=project.uid,
        target=canonical_target,
        aggregate_type=canonical_aggregate_type,
        aggregate_uid=canonical_aggregate_uid,
    )
    reconciler = registry.require(
        target=canonical_target,
        aggregate_type=canonical_aggregate_type,
    )
    try:
        plan = reconciler.plan_repair(drift)
    except Exception:
        raise ProjectionReconcilerExecutionError(
            'Projection reconciler repair planning failed.'
        ) from None
    if not isinstance(plan, ProjectionRepairPlan):
        raise ProjectionReconcilerExecutionError(
            'Projection reconciler returned an invalid repair plan.'
        )

    canonical_causation_uid = (
        generate_uuid7()
        if causation_uid is None
        else _validated_uuid7(causation_uid, field='repair causation UID')
    )
    payload = copy.deepcopy(plan.payload)
    payload_hash = compute_projection_payload_hash(payload)
    idempotency_key = compute_projection_idempotency_key(
        project_uid=project.uid,
        target=canonical_target,
        aggregate_type=canonical_aggregate_type,
        aggregate_uid=canonical_aggregate_uid,
        causation_uid=canonical_causation_uid,
        event_type=plan.event_type,
        schema_version=plan.schema_version,
        payload_hash=payload_hash,
    )
    existing_for_causation = list(
        ProjectionOutboxEvent.objects.using(database)
        .filter(
            cursor__project=project,
            cursor__target=canonical_target,
            cursor__aggregate_type=canonical_aggregate_type,
            cursor__aggregate_uid=canonical_aggregate_uid,
            causation_uid=canonical_causation_uid,
        )
        .only('uid', 'causation_uid', 'idempotency_key')[:2]
    )
    if existing_for_causation:
        matching = next(
            (
                event
                for event in existing_for_causation
                if event.idempotency_key == idempotency_key
            ),
            None,
        )
        if matching is None:
            raise ProjectionRepairConflictError(
                'Projection repair causation conflicts with existing content.'
            )
        return matching.uid

    event = enqueue_projection_event(
        project=project,
        target=canonical_target,
        aggregate_type=canonical_aggregate_type,
        aggregate_uid=canonical_aggregate_uid,
        causation_uid=canonical_causation_uid,
        event_type=plan.event_type,
        schema_version=plan.schema_version,
        payload=payload,
        max_attempts=plan.max_attempts,
        using=database,
    )
    return event.uid


__all__ = [
    'ProjectionCheckContext',
    'ProjectionDrift',
    'ProjectionDriftType',
    'ProjectionReconciler',
    'ProjectionReconcilerExecutionError',
    'ProjectionReconcilerKey',
    'ProjectionReconcilerNotRegisteredError',
    'ProjectionReconcilerRegistrationError',
    'ProjectionReconcilerRegistry',
    'ProjectionReconciliationValidationError',
    'ProjectionRepairConflictError',
    'ProjectionRepairPlan',
    'check_projection_drift',
    'repair_projection_drift',
]
