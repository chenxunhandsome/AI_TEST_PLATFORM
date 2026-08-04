"""Transactional AIRun workflow state machine for WP-103 action 5.

This module deliberately owns no provider transport, task runner, socket, or
global workflow instance.  It persists only reference-only checkpoints and
executes deterministic handlers after their lease claim has committed.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as datetime_timezone
from typing import Iterable

from django.contrib.auth import get_user_model
from django.db import IntegrityError, router, transaction
from django.utils import timezone

from apps.ai_orchestration.contracts import (
    AIErrorCode,
    IDENTIFIER_PATTERN,
    RunStatus,
    RunType,
    StageStatus,
    compute_run_idempotency_key,
)
from apps.ai_orchestration.model_support import artifact_sha256, validate_artifact
from apps.ai_orchestration.run_models import (
    AIRun,
    AIRunStage,
    AIRunTransition,
    TransitionTargetKind,
)
from apps.ai_orchestration.workflows.registry import (
    DeterministicStageRegistry,
    DeterministicStageRequest,
    DeterministicStageResult,
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowRegistryError,
)
from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.artifacts.manifest import ArtifactType


_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_WORKER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$', re.ASCII)
_RUN_TRANSITIONS = {
    RunStatus.CREATED.value: frozenset((RunStatus.QUEUED.value, RunStatus.CANCELLED.value)),
    RunStatus.QUEUED.value: frozenset(
        (RunStatus.RUNNING.value, RunStatus.PAUSED.value, RunStatus.CANCELLED.value)
    ),
    RunStatus.RUNNING.value: frozenset(
        (
            RunStatus.WAITING_FOR_USER.value,
            RunStatus.WAITING_FOR_PROVIDER.value,
            RunStatus.PAUSED.value,
            RunStatus.SUCCEEDED.value,
            RunStatus.FAILED.value,
            RunStatus.CANCELLED.value,
            RunStatus.BUDGET_EXCEEDED.value,
            RunStatus.DEAD_LETTER.value,
        )
    ),
    RunStatus.WAITING_FOR_USER.value: frozenset(
        (RunStatus.CANCELLED.value, RunStatus.SUPERSEDED.value)
    ),
    RunStatus.WAITING_FOR_PROVIDER.value: frozenset(
        (
            RunStatus.QUEUED.value,
            RunStatus.FAILED.value,
            RunStatus.CANCELLED.value,
            RunStatus.SUPERSEDED.value,
        )
    ),
    RunStatus.PAUSED.value: frozenset(
        (RunStatus.QUEUED.value, RunStatus.CANCELLED.value, RunStatus.SUPERSEDED.value)
    ),
    RunStatus.DEAD_LETTER.value: frozenset((RunStatus.QUEUED.value, RunStatus.CANCELLED.value)),
}
_STAGE_TRANSITIONS = {
    StageStatus.PENDING.value: frozenset((StageStatus.READY.value, StageStatus.CANCELLED.value)),
    StageStatus.READY.value: frozenset((StageStatus.PROCESSING.value, StageStatus.CANCELLED.value)),
    StageStatus.PROCESSING.value: frozenset(
        (
            StageStatus.SUCCEEDED.value,
            StageStatus.RETRY_WAIT.value,
            StageStatus.WAITING_INPUT.value,
            StageStatus.FAILED.value,
            StageStatus.CANCELLED.value,
            StageStatus.DEAD_LETTER.value,
        )
    ),
    StageStatus.RETRY_WAIT.value: frozenset(
        (StageStatus.READY.value, StageStatus.CANCELLED.value, StageStatus.DEAD_LETTER.value)
    ),
    StageStatus.WAITING_INPUT.value: frozenset((StageStatus.CANCELLED.value,)),
    StageStatus.DEAD_LETTER.value: frozenset((StageStatus.READY.value, StageStatus.CANCELLED.value)),
}
_TERMINAL_RUN_STATUSES = frozenset(
    (
        RunStatus.SUCCEEDED.value,
        RunStatus.FAILED.value,
        RunStatus.CANCELLED.value,
        RunStatus.BUDGET_EXCEEDED.value,
        RunStatus.SUPERSEDED.value,
        RunStatus.DEAD_LETTER.value,
    )
)
_TERMINAL_STAGE_STATUSES = frozenset(
    (
        StageStatus.SUCCEEDED.value,
        StageStatus.FAILED.value,
        StageStatus.CANCELLED.value,
        StageStatus.DEAD_LETTER.value,
    )
)
_REASON_CODES = frozenset(
    (
        'enqueued',
        'stage_ready',
        'stage_claimed',
        'stage_succeeded',
        'stage_retry',
        'stage_failed',
        'stage_dead_letter',
        'lease_expired',
        'waiting_for_input',
        'pause_requested',
        'cancel_requested',
        'paused_at_checkpoint',
        'cancelled_at_checkpoint',
        'resumed',
        'operator_requeue',
        'child_created',
        'workflow_completed',
    )
)


class WorkflowStateError(RuntimeError):
    """Base state-machine error with an input-free diagnostic."""


class WorkflowValidationError(WorkflowStateError):
    """Raised when a state-machine argument cannot enter the closed boundary."""


class WorkflowTransitionError(WorkflowStateError):
    """Raised when a requested state transition is not legal."""


class RunVersionConflictError(WorkflowStateError):
    code = AIErrorCode.RUN_VERSION_CONFLICT.value

    def __init__(self) -> None:
        super().__init__('AIRun version conflict.')


class StageVersionConflictError(WorkflowStateError):
    code = AIErrorCode.STAGE_VERSION_CONFLICT.value

    def __init__(self) -> None:
        super().__init__('AIRun stage version conflict.')


class StageLeaseRejectedError(WorkflowStateError):
    """Raised for stale, expired, or mismatched stage lease operations."""


@dataclass(frozen=True, slots=True)
class WorkflowLeaseConfig:
    """Bounded lease values for deterministic action-5 workers."""

    lease_seconds: int = 60
    watchdog_batch_size: int = 50

    def __post_init__(self) -> None:
        if type(self.lease_seconds) is not int or not 1 <= self.lease_seconds <= 3600:
            raise WorkflowValidationError('Workflow lease duration is invalid.')
        if type(self.watchdog_batch_size) is not int or not 1 <= self.watchdog_batch_size <= 500:
            raise WorkflowValidationError('Workflow watchdog batch size is invalid.')


@dataclass(frozen=True, slots=True)
class WorkflowRunCreation:
    """An idempotent create result without returning protected input material."""

    run: AIRun
    created: bool


@dataclass(frozen=True, slots=True)
class StageClaim:
    """A detached lease claim that is safe to execute outside the DB transaction."""

    run_uid: uuid.UUID
    stage_uid: uuid.UUID
    stage_key: str
    lease_owner: str
    lease_token: uuid.UUID
    lease_expires_at: datetime
    run_version: int
    stage_version: int
    attempt: int


def _database_alias(using: str | None) -> str:
    return using or router.db_for_write(AIRun)


def _now(value: datetime | None) -> datetime:
    current = timezone.now() if value is None else value
    if not isinstance(current, datetime) or timezone.is_naive(current):
        raise WorkflowValidationError('Workflow time must be timezone-aware.')
    return current.astimezone(datetime_timezone.utc)


def _checkpoint_time(value: datetime) -> str:
    return value.astimezone(datetime_timezone.utc).isoformat(timespec='microseconds').replace(
        '+00:00',
        'Z',
    )


def _uuid7(value: uuid.UUID | str, *, label: str) -> uuid.UUID:
    try:
        return parse_uuid7(value)
    except (TypeError, UUID7ValidationError):
        raise WorkflowValidationError(f'{label} must be a canonical UUIDv7.') from None


def _uuid4(value: uuid.UUID | str, *, label: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError):
            raise WorkflowValidationError(f'{label} must be a canonical UUIDv4.') from None
        if str(parsed) != value:
            raise WorkflowValidationError(f'{label} must be a canonical UUIDv4.')
    else:
        raise WorkflowValidationError(f'{label} must be a canonical UUIDv4.')
    if parsed.version != 4:
        raise WorkflowValidationError(f'{label} must be a canonical UUIDv4.')
    return parsed


def _positive_version(value: object, *, label: str) -> int:
    if type(value) is not int or value < 1:
        raise WorkflowValidationError(f'{label} is invalid.')
    return value


def _worker_id(value: object) -> str:
    if type(value) is not str or _WORKER_RE.fullmatch(value) is None:
        raise WorkflowValidationError('Workflow worker identifier is invalid.')
    return value


def _reason_code(value: object) -> str:
    if type(value) is not str or _IDENTIFIER_RE.fullmatch(value) is None or value not in _REASON_CODES:
        raise WorkflowValidationError('Workflow reason code is invalid.')
    return value


def _client_idempotency_digest(value: object) -> str:
    if type(value) is not str or not 1 <= len(value) <= 512:
        raise WorkflowValidationError('Client idempotency key is invalid.')
    try:
        encoded = value.encode('utf-8')
    except UnicodeEncodeError:
        raise WorkflowValidationError('Client idempotency key is invalid.') from None
    return hashlib.sha256(encoded).hexdigest()


def _error_digest(error: BaseException) -> str:
    """Hash an in-memory exception without putting its original text in a record."""

    try:
        text = str(error)
    except Exception:
        text = ''
    identity = type(error)
    material = f'{identity.__module__}.{identity.__qualname__}\x00{text}'.encode(
        'utf-8',
        errors='replace',
    )
    return hashlib.sha256(material).hexdigest()


def _validated_project(project, *, database: str):
    if project is None or getattr(project, 'pk', None) is None:
        raise WorkflowValidationError('AIRun project is unavailable.')
    if getattr(project, '_state', None) is not None and project._state.db not in (None, database):
        raise WorkflowValidationError('AIRun project belongs to a different database.')
    try:
        project_uid = parse_uuid7(project.uid)
    except (AttributeError, TypeError, UUID7ValidationError):
        raise WorkflowValidationError('AIRun project is unavailable.') from None
    if not type(project).objects.using(database).filter(pk=project.pk, uid=project_uid).exists():
        raise WorkflowValidationError('AIRun project is unavailable.')
    return project, project_uid


def _validated_run_actor(actor) -> None:
    """Fail closed until users gain the SSOT-required canonical UUIDv7 identity."""

    if actor is not None:
        raise WorkflowValidationError('AIRun actor requires a canonical UUIDv7 identity.')


def _validated_audit_actor(actor, *, database: str):
    user_model = get_user_model()
    if not isinstance(actor, user_model) or actor.pk is None:
        raise WorkflowValidationError('Workflow audit actor must be a saved user.')
    if actor._state.db not in (None, database):
        raise WorkflowValidationError('Workflow audit actor belongs to a different database.')
    if not user_model.objects.using(database).filter(pk=actor.pk).exists():
        raise WorkflowValidationError('Workflow audit actor is unavailable.')
    return actor


def _clear_lease(stage: AIRunStage) -> None:
    stage.lease_owner = None
    stage.lease_token = None
    stage.lease_expires_at = None


def _run_is_terminal(run: AIRun) -> bool:
    return run.status in _TERMINAL_RUN_STATUSES


def _stage_is_terminal(stage: AIRunStage) -> bool:
    return stage.status in _TERMINAL_STAGE_STATUSES


def _assert_run_transition(source: str, target: str) -> None:
    if target not in _RUN_TRANSITIONS.get(source, frozenset()):
        raise WorkflowTransitionError('AIRun state transition is invalid.')


def _assert_stage_transition(source: str, target: str) -> None:
    if target not in _STAGE_TRANSITIONS.get(source, frozenset()):
        raise WorkflowTransitionError('AIRun stage transition is invalid.')


def allowed_run_transitions(status: RunStatus | str) -> frozenset[str]:
    """Return the closed set of legal next Run statuses without mutating data."""

    try:
        parsed = RunStatus.parse(status)
    except ValueError:
        raise WorkflowValidationError('AIRun status is invalid.') from None
    return _RUN_TRANSITIONS.get(parsed.value, frozenset())


def allowed_stage_transitions(status: StageStatus | str) -> frozenset[str]:
    """Return the closed set of legal next Stage statuses without mutating data."""

    try:
        parsed = StageStatus.parse(status)
    except ValueError:
        raise WorkflowValidationError('AIRun stage status is invalid.') from None
    return _STAGE_TRANSITIONS.get(parsed.value, frozenset())


def _assert_expected_run_version(run: AIRun, expected_run_version: object) -> None:
    expected = _positive_version(expected_run_version, label='Expected AIRun version')
    if run.version != expected:
        raise RunVersionConflictError()


def _assert_safe_checkpoint_run_version(run: AIRun, expected_run_version: object) -> None:
    """Allow only a pending pause/cancel request to advance a worker's Run view.

    A request itself is a CAS-protected write.  The leased worker may then
    reach its next safe checkpoint even though its pre-request Run version is
    one (or, if pause then cancel were both requested, two) versions behind.
    Other concurrent writes remain a hard conflict.
    """

    expected = _positive_version(expected_run_version, label='Expected AIRun version')
    if run.version == expected:
        return
    control_writes = int(run.pause_requested_at is not None) + int(run.cancel_requested_at is not None)
    if control_writes and run.version == expected + control_writes:
        return
    raise RunVersionConflictError()


def _assert_expected_stage_version(stage: AIRunStage, expected_stage_version: object) -> None:
    expected = _positive_version(expected_stage_version, label='Expected AIRun stage version')
    if stage.version != expected:
        raise StageVersionConflictError()


def _locked_run_and_stages(
    *,
    run_uid: uuid.UUID,
    database: str,
) -> tuple[AIRun, list[AIRunStage]]:
    try:
        run = (
            AIRun.objects.using(database)
            .select_for_update()
            .select_related('project')
            .get(pk=run_uid)
        )
    except AIRun.DoesNotExist:
        raise WorkflowTransitionError('AIRun is unavailable.') from None
    stages = list(
        AIRunStage.objects.using(database)
        .select_for_update()
        .filter(run=run)
        .order_by('ordinal', 'uid')
    )
    for stage in stages:
        stage.run = run
    return run, stages


def _locked_stage(stages: Iterable[AIRunStage], stage_uid: uuid.UUID) -> AIRunStage:
    for stage in stages:
        if stage.uid == stage_uid:
            return stage
    raise WorkflowTransitionError('AIRun stage is unavailable.')


def _workflow_for_run(
    registry: WorkflowRegistry,
    run: AIRun,
    stages: list[AIRunStage],
) -> WorkflowDefinition:
    if not isinstance(registry, WorkflowRegistry):
        raise WorkflowValidationError('Workflow registry is invalid.')
    try:
        definition = registry.resolve(
            workflow_name=run.workflow_name,
            workflow_version=run.workflow_version,
            run_type=run.run_type,
        )
    except WorkflowRegistryError:
        raise WorkflowTransitionError('Workflow definition is unavailable.') from None
    if definition.workflow_hash != run.workflow_hash:
        raise WorkflowTransitionError('AIRun workflow identity is invalid.')
    if len(stages) != len(definition.stages):
        raise WorkflowTransitionError('AIRun stage definitions are invalid.')
    for stage, stage_definition in zip(stages, definition.stages, strict=True):
        if (
            stage.stage_key != stage_definition.stage_key
            or stage.ordinal != stage_definition.ordinal
            or stage.definition_hash != stage_definition.definition_hash
            or stage.contract_hash != stage_definition.contract_hash
            or stage.max_attempts != stage_definition.max_attempts
            or stage.input_hash != run.input_hash
        ):
            raise WorkflowTransitionError('AIRun stage definitions are invalid.')
    return definition


def _stage_output_reference(stage: AIRunStage) -> dict[str, str]:
    if (
        stage.output_artifact is None
        or stage.output_schema_version is None
        or stage.output_hash is None
    ):
        raise WorkflowTransitionError('Successful AIRun stage output is unavailable.')
    return {
        'artifact_uid': str(stage.output_artifact['artifact_uid']),
        'schema_version': stage.output_schema_version,
        'sha256': stage.output_hash,
    }


def _checkpoint_payload(
    *,
    run: AIRun,
    stages: Iterable[AIRunStage],
    current_stage_key: str | None,
    now: datetime,
) -> dict[str, object]:
    ordered_stages = tuple(stages)
    completed = [stage.stage_key for stage in ordered_stages if stage.status == StageStatus.SUCCEEDED.value]
    stage_input_hashes = {stage.stage_key: stage.input_hash for stage in ordered_stages}
    stage_output_refs = {
        stage.stage_key: _stage_output_reference(stage)
        for stage in ordered_stages
        if stage.status == StageStatus.SUCCEEDED.value
    }
    return {
        'run_uid': str(run.uid),
        'workflow_hash': run.workflow_hash,
        'current_stage_key': current_stage_key,
        'completed_stage_keys': completed,
        'stage_input_hashes': stage_input_hashes,
        'stage_output_refs': stage_output_refs,
        'updated_at': _checkpoint_time(now),
    }


def _refresh_checkpoints(
    *,
    run: AIRun,
    stages: list[AIRunStage],
    stage: AIRunStage | None,
    now: datetime,
) -> None:
    run.checkpoint = _checkpoint_payload(
        run=run,
        stages=stages,
        current_stage_key=run.current_stage_key,
        now=now,
    )
    if stage is not None:
        stage.checkpoint = _checkpoint_payload(
            run=run,
            stages=stages,
            current_stage_key=stage.stage_key,
            now=now,
        )


def _save_run(run: AIRun, *, database: str, fields: Iterable[str]) -> None:
    update_fields = tuple(dict.fromkeys([*fields, 'updated_at']))
    run.save(using=database, update_fields=update_fields)


def _save_stage(stage: AIRunStage, *, database: str, fields: Iterable[str]) -> None:
    update_fields = tuple(dict.fromkeys([*fields, 'updated_at']))
    stage.save(using=database, update_fields=update_fields)


def _append_transition(
    *,
    run: AIRun,
    sequence: int,
    target_kind: str,
    stage: AIRunStage | None,
    from_status: str,
    to_status: str,
    run_version_before: int,
    stage_version_before: int | None,
    reason_code: str,
    actor,
    database: str,
) -> AIRunTransition:
    return AIRunTransition.objects.using(database).create(
        run=run,
        sequence=sequence,
        target_kind=target_kind,
        stage=stage,
        from_status=from_status,
        to_status=to_status,
        run_version_before=run_version_before,
        run_version_after=run.version,
        stage_version_before=stage_version_before,
        stage_version_after=None if stage is None else stage.version,
        reason_code=reason_code,
        checkpoint_hash=run.checkpoint_hash,
        actor=actor,
    )


def _commit_run_transition(
    *,
    run: AIRun,
    stages: list[AIRunStage],
    target_status: str,
    reason_code: str,
    actor,
    now: datetime,
    database: str,
    changed_fields: Iterable[str] = (),
) -> AIRunTransition:
    source_status = run.status
    _assert_run_transition(source_status, target_status)
    reason = _reason_code(reason_code)
    sequence = run.next_transition_sequence
    run_version_before = run.version
    run.status = target_status
    run.version += 1
    run.next_transition_sequence += 1
    _refresh_checkpoints(run=run, stages=stages, stage=None, now=now)
    _save_run(
        run,
        database=database,
        fields=(
            'status',
            'version',
            'next_transition_sequence',
            'checkpoint',
            *changed_fields,
        ),
    )
    return _append_transition(
        run=run,
        sequence=sequence,
        target_kind=TransitionTargetKind.RUN,
        stage=None,
        from_status=source_status,
        to_status=target_status,
        run_version_before=run_version_before,
        stage_version_before=None,
        reason_code=reason,
        actor=actor,
        database=database,
    )


def _commit_stage_transition(
    *,
    run: AIRun,
    stages: list[AIRunStage],
    stage: AIRunStage,
    target_status: str,
    reason_code: str,
    actor,
    now: datetime,
    database: str,
    stage_changed_fields: Iterable[str] = (),
    run_changed_fields: Iterable[str] = (),
) -> AIRunTransition:
    source_status = stage.status
    _assert_stage_transition(source_status, target_status)
    reason = _reason_code(reason_code)
    sequence = run.next_transition_sequence
    run_version_before = run.version
    stage_version_before = stage.version
    stage.status = target_status
    stage.version += 1
    run.version += 1
    run.next_transition_sequence += 1
    _refresh_checkpoints(run=run, stages=stages, stage=stage, now=now)
    _save_stage(
        stage,
        database=database,
        fields=('status', 'version', 'checkpoint', *stage_changed_fields),
    )
    _save_run(
        run,
        database=database,
        fields=(
            'version',
            'next_transition_sequence',
            'checkpoint',
            *run_changed_fields,
        ),
    )
    return _append_transition(
        run=run,
        sequence=sequence,
        target_kind=TransitionTargetKind.STAGE,
        stage=stage,
        from_status=source_status,
        to_status=target_status,
        run_version_before=run_version_before,
        stage_version_before=stage_version_before,
        reason_code=reason,
        actor=actor,
        database=database,
    )


def _touch_run_request(
    *,
    run: AIRun,
    stages: list[AIRunStage],
    field_name: str,
    now: datetime,
    database: str,
) -> AIRun:
    setattr(run, field_name, now)
    run.version += 1
    _refresh_checkpoints(run=run, stages=stages, stage=None, now=now)
    _save_run(
        run,
        database=database,
        fields=(field_name, 'version', 'checkpoint'),
    )
    return run


def _require_active_lease(
    *,
    stage: AIRunStage,
    worker_id: str,
    lease_token: uuid.UUID,
    now: datetime,
) -> None:
    if (
        stage.status != StageStatus.PROCESSING.value
        or stage.lease_owner != worker_id
        or stage.lease_token != lease_token
        or stage.lease_expires_at is None
        or stage.lease_expires_at <= now
    ):
        raise StageLeaseRejectedError('AIRun stage lease was rejected.')


def _next_pending_stage(stages: Iterable[AIRunStage]) -> AIRunStage | None:
    return next((stage for stage in stages if stage.status == StageStatus.PENDING.value), None)


def _all_required_stages_succeeded(
    definition: WorkflowDefinition,
    stages: Iterable[AIRunStage],
) -> bool:
    by_key = {stage.stage_key: stage for stage in stages}
    return all(
        by_key[stage_definition.stage_key].status == StageStatus.SUCCEEDED.value
        for stage_definition in definition.stages
        if stage_definition.required
    )


def _advance_after_terminal_stage(
    *,
    run: AIRun,
    stages: list[AIRunStage],
    stage: AIRunStage,
    definition: WorkflowDefinition,
    now: datetime,
    database: str,
    actor=None,
) -> None:
    stage_definition = definition.stage_for_key(stage.stage_key)
    if stage.status == StageStatus.FAILED.value and stage_definition.required:
        run.completed_at = now
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.FAILED.value,
            reason_code='stage_failed',
            actor=actor,
            now=now,
            database=database,
            changed_fields=('completed_at',),
        )
        return
    if stage.status == StageStatus.DEAD_LETTER.value and stage_definition.required:
        run.completed_at = now
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.DEAD_LETTER.value,
            reason_code='stage_dead_letter',
            actor=actor,
            now=now,
            database=database,
            changed_fields=('completed_at',),
        )
        return
    next_stage = _next_pending_stage(stages)
    if next_stage is not None:
        run.current_stage_key = next_stage.stage_key
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=next_stage,
            target_status=StageStatus.READY.value,
            reason_code='stage_ready',
            actor=actor,
            now=now,
            database=database,
            run_changed_fields=('current_stage_key',),
        )
        return
    if _all_required_stages_succeeded(definition, stages):
        run.completed_at = now
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.SUCCEEDED.value,
            reason_code='workflow_completed',
            actor=actor,
            now=now,
            database=database,
            changed_fields=('completed_at',),
        )


def _build_new_run(
    *,
    project,
    workflow: WorkflowDefinition,
    objective: object,
    input_artifact: object,
    client_idempotency_key: object,
    parent_run: AIRun | None,
    database: str,
) -> tuple[dict[str, object], str]:
    project, project_uid = _validated_project(project, database=database)
    if parent_run is not None and parent_run.project_id != project.pk:
        raise WorkflowValidationError('Parent AIRun project is invalid.')
    validated_artifact = validate_artifact(
        input_artifact,
        field='input_artifact',
        project_uid=project_uid,
        allowed_types=(ArtifactType.CONTEXT_BUNDLE, ArtifactType.REPORT),
    )
    input_hash = artifact_sha256(validated_artifact, field='input_artifact')
    client_digest = _client_idempotency_digest(client_idempotency_key)
    try:
        idempotency_key = compute_run_idempotency_key(
            project_uid=project_uid,
            run_type=workflow.run_type,
            workflow_hash=workflow.workflow_hash,
            actor_uid_or_null=None,
            parent_run_uid_or_null=None if parent_run is None else parent_run.uid,
            input_hash=input_hash,
            client_idempotency_key_digest=client_digest,
        )
    except Exception:
        raise WorkflowValidationError('AIRun idempotency identity is invalid.') from None
    return (
        {
            'project': project,
            'actor': None,
            'run_type': workflow.run_type.value,
            'objective': objective,
            'workflow_name': workflow.workflow_name,
            'workflow_version': workflow.workflow_version,
            'workflow_hash': workflow.workflow_hash,
            'status': RunStatus.CREATED.value,
            'input_artifact': validated_artifact,
            'input_hash': input_hash,
            'idempotency_key': idempotency_key,
            'client_idempotency_key_digest': client_digest,
            'parent_run': parent_run,
        },
        idempotency_key,
    )


def _same_run_identity(run: AIRun, values: dict[str, object]) -> bool:
    parent = values['parent_run']
    return (
        run.run_type == values['run_type']
        and run.workflow_name == values['workflow_name']
        and run.workflow_version == values['workflow_version']
        and run.workflow_hash == values['workflow_hash']
        and run.input_hash == values['input_hash']
        and run.idempotency_key == values['idempotency_key']
        and run.client_idempotency_key_digest
        == values['client_idempotency_key_digest']
        and run.parent_run_id == (None if parent is None else parent.uid)
    )


def _create_or_get_run(
    *,
    values: dict[str, object],
    workflow: WorkflowDefinition,
    database: str,
) -> WorkflowRunCreation:
    project = values['project']
    idempotency_key = values['idempotency_key']
    client_idempotency_key_digest = values['client_idempotency_key_digest']
    existing = (
        AIRun.objects.using(database)
        .select_for_update()
        .filter(
            project=project,
            client_idempotency_key_digest=client_idempotency_key_digest,
        )
        .first()
    )
    if existing is not None:
        if not _same_run_identity(existing, values):
            raise WorkflowTransitionError('AIRun idempotency conflict.')
        return WorkflowRunCreation(run=existing, created=False)
    if (
        AIRun.objects.using(database)
        .select_for_update()
        .filter(project=project, idempotency_key=idempotency_key)
        .exists()
    ):
        raise WorkflowTransitionError('AIRun idempotency conflict.')
    try:
        with transaction.atomic(using=database):
            run = AIRun.objects.using(database).create(**values)
            for stage_definition in workflow.stages:
                AIRunStage.objects.using(database).create(
                    run=run,
                    stage_key=stage_definition.stage_key,
                    ordinal=stage_definition.ordinal,
                    definition_hash=stage_definition.definition_hash,
                    status=StageStatus.PENDING.value,
                    input_hash=run.input_hash,
                    contract_hash=stage_definition.contract_hash,
                    max_attempts=stage_definition.max_attempts,
                )
    except IntegrityError:
        existing = (
            AIRun.objects.using(database)
            .select_for_update()
            .filter(
                project=project,
                client_idempotency_key_digest=client_idempotency_key_digest,
            )
            .first()
        )
        if existing is None or not _same_run_identity(existing, values):
            raise WorkflowTransitionError('AIRun idempotency conflict.') from None
        return WorkflowRunCreation(run=existing, created=False)
    return WorkflowRunCreation(run=run, created=True)


def create_workflow_run(
    *,
    registry: WorkflowRegistry,
    project,
    run_type: RunType | str,
    workflow_name: str,
    workflow_version: str,
    objective: str,
    input_artifact: dict[str, object],
    client_idempotency_key: str,
    actor=None,
    using: str | None = None,
) -> WorkflowRunCreation:
    """Create a durable Run and pending stages using exact server-side identity."""

    if not isinstance(registry, WorkflowRegistry):
        raise WorkflowValidationError('Workflow registry is invalid.')
    _validated_run_actor(actor)
    database = _database_alias(using)
    try:
        workflow = registry.resolve(
            workflow_name=workflow_name,
            workflow_version=workflow_version,
            run_type=run_type,
        )
    except WorkflowRegistryError:
        raise WorkflowValidationError('Workflow definition is unavailable.') from None
    values, _ = _build_new_run(
        project=project,
        workflow=workflow,
        objective=objective,
        input_artifact=input_artifact,
        client_idempotency_key=client_idempotency_key,
        parent_run=None,
        database=database,
    )
    with transaction.atomic(using=database):
        return _create_or_get_run(values=values, workflow=workflow, database=database)


def enqueue_run(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    expected_run_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRun:
    """Move a newly created Run to queued and expose its first stage as ready."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        _assert_expected_run_version(run, expected_run_version)
        if run.status != RunStatus.CREATED.value:
            raise WorkflowTransitionError('AIRun is not available for enqueue.')
        first_stage = stages[0]
        run.current_stage_key = first_stage.stage_key
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.QUEUED.value,
            reason_code='enqueued',
            actor=None,
            now=current,
            database=database,
            changed_fields=('current_stage_key',),
        )
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=first_stage,
            target_status=StageStatus.READY.value,
            reason_code='stage_ready',
            actor=None,
            now=current,
            database=database,
            run_changed_fields=('current_stage_key',),
        )
        return run


def claim_stage(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    worker_id: str,
    config: WorkflowLeaseConfig = WorkflowLeaseConfig(),
    now: datetime | None = None,
    using: str | None = None,
) -> StageClaim:
    """Commit a ready-stage lease; callers execute only after this returns."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    canonical_stage_uid = _uuid7(stage_uid, label='AIRun stage UID')
    worker = _worker_id(worker_id)
    if not isinstance(config, WorkflowLeaseConfig):
        raise WorkflowValidationError('Workflow lease configuration is invalid.')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        stage = _locked_stage(stages, canonical_stage_uid)
        _assert_expected_run_version(run, expected_run_version)
        _assert_expected_stage_version(stage, expected_stage_version)
        if stage.status != StageStatus.READY.value:
            raise WorkflowTransitionError('AIRun stage is not available for claim.')
        if stage.next_retry_at is not None and stage.next_retry_at > current:
            raise WorkflowTransitionError('AIRun stage retry time has not arrived.')
        if run.status not in (RunStatus.QUEUED.value, RunStatus.RUNNING.value):
            raise WorkflowTransitionError('AIRun is not available for stage claim.')
        lease_expires_at = current + timedelta(seconds=config.lease_seconds)
        if run.status == RunStatus.QUEUED.value:
            run.started_at = run.started_at or current
            run.current_stage_key = stage.stage_key
            _commit_run_transition(
                run=run,
                stages=stages,
                target_status=RunStatus.RUNNING.value,
                reason_code='stage_claimed',
                actor=None,
                now=current,
                database=database,
                changed_fields=('started_at', 'current_stage_key'),
            )
        stage.attempts += 1
        if stage.attempts > stage.max_attempts:
            raise WorkflowTransitionError('AIRun stage attempt budget is exhausted.')
        stage.lease_owner = worker
        stage.lease_token = uuid.uuid4()
        stage.lease_expires_at = lease_expires_at
        stage.heartbeat_at = current
        stage.next_retry_at = None
        stage.started_at = stage.started_at or current
        run.heartbeat_at = current
        run.current_stage_key = stage.stage_key
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=stage,
            target_status=StageStatus.PROCESSING.value,
            reason_code='stage_claimed',
            actor=None,
            now=current,
            database=database,
            stage_changed_fields=(
                'attempts',
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'heartbeat_at',
                'next_retry_at',
                'started_at',
            ),
            run_changed_fields=('heartbeat_at', 'current_stage_key'),
        )
        return StageClaim(
            run_uid=run.uid,
            stage_uid=stage.uid,
            stage_key=stage.stage_key,
            lease_owner=worker,
            lease_token=stage.lease_token,
            lease_expires_at=lease_expires_at,
            run_version=run.version,
            stage_version=stage.version,
            attempt=stage.attempts,
        )


def heartbeat_stage(
    *,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    config: WorkflowLeaseConfig = WorkflowLeaseConfig(),
    now: datetime | None = None,
    using: str | None = None,
) -> AIRunStage:
    """Renew only a matching, unexpired processing lease under both CAS versions."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    canonical_stage_uid = _uuid7(stage_uid, label='AIRun stage UID')
    worker = _worker_id(worker_id)
    token = _uuid4(lease_token, label='AIRun stage lease token')
    if not isinstance(config, WorkflowLeaseConfig):
        raise WorkflowValidationError('Workflow lease configuration is invalid.')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        stage = _locked_stage(stages, canonical_stage_uid)
        _assert_expected_run_version(run, expected_run_version)
        _assert_expected_stage_version(stage, expected_stage_version)
        _require_active_lease(stage=stage, worker_id=worker, lease_token=token, now=current)
        stage.lease_expires_at = current + timedelta(seconds=config.lease_seconds)
        stage.heartbeat_at = current
        run.heartbeat_at = current
        stage.version += 1
        run.version += 1
        _save_stage(
            stage,
            database=database,
            fields=('lease_expires_at', 'heartbeat_at', 'version'),
        )
        _save_run(run, database=database, fields=('heartbeat_at', 'version'))
        return stage


def request_pause(
    *,
    run_uid: uuid.UUID | str,
    expected_run_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRun:
    """Record a pause request; a safe checkpoint applies it later."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _assert_expected_run_version(run, expected_run_version)
        if _run_is_terminal(run):
            raise WorkflowTransitionError('AIRun is terminal.')
        if run.pause_requested_at is not None:
            return run
        return _touch_run_request(
            run=run,
            stages=stages,
            field_name='pause_requested_at',
            now=current,
            database=database,
        )


def request_cancel(
    *,
    run_uid: uuid.UUID | str,
    expected_run_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRun:
    """Record cancellation without consuming a currently executing result."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _assert_expected_run_version(run, expected_run_version)
        if _run_is_terminal(run) and run.status != RunStatus.DEAD_LETTER.value:
            raise WorkflowTransitionError('AIRun is terminal.')
        if run.cancel_requested_at is not None:
            return run
        return _touch_run_request(
            run=run,
            stages=stages,
            field_name='cancel_requested_at',
            now=current,
            database=database,
        )


def apply_control_request(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    expected_run_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRun:
    """Apply a pending pause/cancel only when no stage is actively leased."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        _assert_expected_run_version(run, expected_run_version)
        if any(stage.status == StageStatus.PROCESSING.value for stage in stages):
            raise WorkflowTransitionError('AIRun has no safe checkpoint yet.')
        if run.cancel_requested_at is not None:
            for stage in stages:
                if not _stage_is_terminal(stage):
                    _commit_stage_transition(
                        run=run,
                        stages=stages,
                        stage=stage,
                        target_status=StageStatus.CANCELLED.value,
                        reason_code='cancelled_at_checkpoint',
                        actor=None,
                        now=current,
                        database=database,
                    )
            run.completed_at = current
            _commit_run_transition(
                run=run,
                stages=stages,
                target_status=RunStatus.CANCELLED.value,
                reason_code='cancelled_at_checkpoint',
                actor=None,
                now=current,
                database=database,
                changed_fields=('completed_at',),
            )
            return run
        if run.pause_requested_at is None:
            raise WorkflowTransitionError('AIRun has no pending control request.')
        if run.status not in (RunStatus.QUEUED.value, RunStatus.RUNNING.value):
            raise WorkflowTransitionError('AIRun is unavailable for pause.')
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.PAUSED.value,
            reason_code='paused_at_checkpoint',
            actor=None,
            now=current,
            database=database,
        )
        return run


def resume_run(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    expected_run_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRun:
    """Resume a paused Run and make its next pending stage ready when needed."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        _assert_expected_run_version(run, expected_run_version)
        if run.status != RunStatus.PAUSED.value:
            raise WorkflowTransitionError('AIRun is unavailable for resume.')
        run.pause_requested_at = None
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.QUEUED.value,
            reason_code='resumed',
            actor=None,
            now=current,
            database=database,
            changed_fields=('pause_requested_at',),
        )
        if not any(stage.status == StageStatus.READY.value for stage in stages):
            next_stage = _next_pending_stage(stages)
            if next_stage is not None:
                run.current_stage_key = next_stage.stage_key
                _commit_stage_transition(
                    run=run,
                    stages=stages,
                    stage=next_stage,
                    target_status=StageStatus.READY.value,
                    reason_code='stage_ready',
                    actor=None,
                    now=current,
                    database=database,
                    run_changed_fields=('current_stage_key',),
                )
        return run


def acknowledge_stage_success(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    result: DeterministicStageResult,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRunStage:
    """Verify a deterministic output reference then atomically acknowledge it."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    canonical_stage_uid = _uuid7(stage_uid, label='AIRun stage UID')
    worker = _worker_id(worker_id)
    token = _uuid4(lease_token, label='AIRun stage lease token')
    if type(result) is not DeterministicStageResult:
        raise WorkflowValidationError('Deterministic stage result is invalid.')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        definition = _workflow_for_run(registry, run, stages)
        stage = _locked_stage(stages, canonical_stage_uid)
        _assert_safe_checkpoint_run_version(run, expected_run_version)
        _assert_expected_stage_version(stage, expected_stage_version)
        _require_active_lease(stage=stage, worker_id=worker, lease_token=token, now=current)
        if run.cancel_requested_at is not None:
            _clear_lease(stage)
            _commit_stage_transition(
                run=run,
                stages=stages,
                stage=stage,
                target_status=StageStatus.CANCELLED.value,
                reason_code='cancelled_at_checkpoint',
                actor=None,
                now=current,
                database=database,
                stage_changed_fields=('lease_owner', 'lease_token', 'lease_expires_at'),
            )
            for pending_stage in stages:
                if not _stage_is_terminal(pending_stage):
                    _commit_stage_transition(
                        run=run,
                        stages=stages,
                        stage=pending_stage,
                        target_status=StageStatus.CANCELLED.value,
                        reason_code='cancelled_at_checkpoint',
                        actor=None,
                        now=current,
                        database=database,
                    )
            run.completed_at = current
            _commit_run_transition(
                run=run,
                stages=stages,
                target_status=RunStatus.CANCELLED.value,
                reason_code='cancelled_at_checkpoint',
                actor=None,
                now=current,
                database=database,
                changed_fields=('completed_at',),
            )
            return stage
        stage_definition = definition.stage_for_key(stage.stage_key)
        if result.output_schema_version != stage_definition.output_schema_version:
            raise WorkflowValidationError('Deterministic stage output Schema is invalid.')
        project_uid = parse_uuid7(run.project.uid)
        stage.output_artifact = validate_artifact(
            result.output_artifact,
            field='output_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.REPORT, ArtifactType.CONTEXT_BUNDLE, ArtifactType.MODEL_RESPONSE),
        )
        stage.output_schema_version = result.output_schema_version
        stage.output_hash = artifact_sha256(stage.output_artifact, field='output_artifact')
        stage.completed_at = current
        _clear_lease(stage)
        run.current_stage_key = stage.stage_key
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=stage,
            target_status=StageStatus.SUCCEEDED.value,
            reason_code='stage_succeeded',
            actor=None,
            now=current,
            database=database,
            stage_changed_fields=(
                'output_schema_version',
                'output_artifact',
                'output_hash',
                'completed_at',
                'lease_owner',
                'lease_token',
                'lease_expires_at',
            ),
            run_changed_fields=('current_stage_key',),
        )
        if run.pause_requested_at is not None:
            _commit_run_transition(
                run=run,
                stages=stages,
                target_status=RunStatus.PAUSED.value,
                reason_code='paused_at_checkpoint',
                actor=None,
                now=current,
                database=database,
            )
            return stage
        _advance_after_terminal_stage(
            run=run,
            stages=stages,
            stage=stage,
            definition=definition,
            now=current,
            database=database,
        )
        return stage


def retry_stage(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    retry_at: datetime | None = None,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRunStage:
    """Release a matching lease into retry-wait without consuming another attempt."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    canonical_stage_uid = _uuid7(stage_uid, label='AIRun stage UID')
    worker = _worker_id(worker_id)
    token = _uuid4(lease_token, label='AIRun stage lease token')
    current = _now(now)
    retry_time = current if retry_at is None else _now(retry_at)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        stage = _locked_stage(stages, canonical_stage_uid)
        _assert_expected_run_version(run, expected_run_version)
        _assert_expected_stage_version(stage, expected_stage_version)
        _require_active_lease(stage=stage, worker_id=worker, lease_token=token, now=current)
        _clear_lease(stage)
        stage.next_retry_at = retry_time
        stage.last_error_code = 'stage_retry'
        stage.last_error_digest = hashlib.sha256(b'stage_retry').hexdigest()
        stage.last_error_retryable = True
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=stage,
            target_status=StageStatus.RETRY_WAIT.value,
            reason_code='stage_retry',
            actor=None,
            now=current,
            database=database,
            stage_changed_fields=(
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'next_retry_at',
                'last_error_code',
                'last_error_digest',
                'last_error_retryable',
            ),
        )
        return stage


def make_stage_ready(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRunStage:
    """Promote a due retry-wait stage to ready under Run and Stage CAS."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    canonical_stage_uid = _uuid7(stage_uid, label='AIRun stage UID')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        stage = _locked_stage(stages, canonical_stage_uid)
        _assert_expected_run_version(run, expected_run_version)
        _assert_expected_stage_version(stage, expected_stage_version)
        if stage.status != StageStatus.RETRY_WAIT.value:
            raise WorkflowTransitionError('AIRun stage is unavailable for retry release.')
        if stage.next_retry_at is None or stage.next_retry_at > current:
            raise WorkflowTransitionError('AIRun stage retry time has not arrived.')
        if run.status not in (RunStatus.QUEUED.value, RunStatus.RUNNING.value):
            raise WorkflowTransitionError('AIRun is unavailable for retry release.')
        stage.next_retry_at = None
        run.current_stage_key = stage.stage_key
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=stage,
            target_status=StageStatus.READY.value,
            reason_code='stage_ready',
            actor=None,
            now=current,
            database=database,
            stage_changed_fields=('next_retry_at',),
            run_changed_fields=('current_stage_key',),
        )
        return stage


def fail_stage(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    error_digest: str | None = None,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRunStage:
    """Persist a deterministic permanent failure under the active worker lease."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    canonical_stage_uid = _uuid7(stage_uid, label='AIRun stage UID')
    worker = _worker_id(worker_id)
    token = _uuid4(lease_token, label='AIRun stage lease token')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        definition = _workflow_for_run(registry, run, stages)
        stage = _locked_stage(stages, canonical_stage_uid)
        _assert_expected_run_version(run, expected_run_version)
        _assert_expected_stage_version(stage, expected_stage_version)
        _require_active_lease(stage=stage, worker_id=worker, lease_token=token, now=current)
        _clear_lease(stage)
        stage.last_error_code = 'stage_failed'
        stage.last_error_digest = error_digest or hashlib.sha256(b'stage_failed').hexdigest()
        stage.last_error_retryable = False
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=stage,
            target_status=StageStatus.FAILED.value,
            reason_code='stage_failed',
            actor=None,
            now=current,
            database=database,
            stage_changed_fields=(
                'lease_owner',
                'lease_token',
                'lease_expires_at',
                'last_error_code',
                'last_error_digest',
                'last_error_retryable',
            ),
        )
        _advance_after_terminal_stage(
            run=run,
            stages=stages,
            stage=stage,
            definition=definition,
            now=current,
            database=database,
        )
        return stage


def wait_for_input(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    worker_id: str,
    lease_token: uuid.UUID | str,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRunStage:
    """Safely release a stage for user input; a changed input creates a child Run."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    canonical_stage_uid = _uuid7(stage_uid, label='AIRun stage UID')
    worker = _worker_id(worker_id)
    token = _uuid4(lease_token, label='AIRun stage lease token')
    current = _now(now)
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        stage = _locked_stage(stages, canonical_stage_uid)
        _assert_expected_run_version(run, expected_run_version)
        _assert_expected_stage_version(stage, expected_stage_version)
        _require_active_lease(stage=stage, worker_id=worker, lease_token=token, now=current)
        _clear_lease(stage)
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=stage,
            target_status=StageStatus.WAITING_INPUT.value,
            reason_code='waiting_for_input',
            actor=None,
            now=current,
            database=database,
            stage_changed_fields=('lease_owner', 'lease_token', 'lease_expires_at'),
        )
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.WAITING_FOR_USER.value,
            reason_code='waiting_for_input',
            actor=None,
            now=current,
            database=database,
        )
        return stage


def reap_expired_stage_leases(
    *,
    registry: WorkflowRegistry,
    config: WorkflowLeaseConfig = WorkflowLeaseConfig(),
    now: datetime | None = None,
    using: str | None = None,
) -> tuple[uuid.UUID, ...]:
    """Recover only expired leases; it never infers completion from worker state."""

    if not isinstance(registry, WorkflowRegistry):
        raise WorkflowValidationError('Workflow registry is invalid.')
    if not isinstance(config, WorkflowLeaseConfig):
        raise WorkflowValidationError('Workflow lease configuration is invalid.')
    current = _now(now)
    database = _database_alias(using)
    candidate_uids = list(
        AIRunStage.objects.using(database)
        .filter(status=StageStatus.PROCESSING.value, lease_expires_at__lte=current)
        .order_by('lease_expires_at', 'uid')
        .values_list('uid', flat=True)[: config.watchdog_batch_size]
    )
    recovered: list[uuid.UUID] = []
    for stage_uid in candidate_uids:
        with transaction.atomic(using=database):
            stage_identity = _uuid7(stage_uid, label='AIRun stage UID')
            run_uid = (
                AIRunStage.objects.using(database)
                .filter(pk=stage_identity)
                .values_list('run_id', flat=True)
                .first()
            )
            if run_uid is None:
                continue
            run, stages = _locked_run_and_stages(run_uid=run_uid, database=database)
            definition = _workflow_for_run(registry, run, stages)
            stage = _locked_stage(stages, stage_identity)
            if (
                stage.status != StageStatus.PROCESSING.value
                or stage.lease_expires_at is None
                or stage.lease_expires_at > current
            ):
                continue
            _clear_lease(stage)
            stage.last_error_code = 'lease_expired'
            stage.last_error_digest = hashlib.sha256(b'lease_expired').hexdigest()
            stage.last_error_retryable = stage.attempts < stage.max_attempts
            if stage.attempts >= stage.max_attempts:
                _commit_stage_transition(
                    run=run,
                    stages=stages,
                    stage=stage,
                    target_status=StageStatus.DEAD_LETTER.value,
                    reason_code='lease_expired',
                    actor=None,
                    now=current,
                    database=database,
                    stage_changed_fields=(
                        'lease_owner',
                        'lease_token',
                        'lease_expires_at',
                        'last_error_code',
                        'last_error_digest',
                        'last_error_retryable',
                    ),
                )
                _advance_after_terminal_stage(
                    run=run,
                    stages=stages,
                    stage=stage,
                    definition=definition,
                    now=current,
                    database=database,
                )
            else:
                stage.next_retry_at = current
                _commit_stage_transition(
                    run=run,
                    stages=stages,
                    stage=stage,
                    target_status=StageStatus.RETRY_WAIT.value,
                    reason_code='lease_expired',
                    actor=None,
                    now=current,
                    database=database,
                    stage_changed_fields=(
                        'lease_owner',
                        'lease_token',
                        'lease_expires_at',
                        'next_retry_at',
                        'last_error_code',
                        'last_error_digest',
                        'last_error_retryable',
                    ),
                )
            recovered.append(stage.uid)
    return tuple(recovered)


def requeue_dead_letter_run(
    *,
    registry: WorkflowRegistry,
    run_uid: uuid.UUID | str,
    expected_run_version: int,
    actor,
    now: datetime | None = None,
    using: str | None = None,
) -> AIRun:
    """Audit and requeue a dead-letter Run and its current dead-letter stage."""

    canonical_run_uid = _uuid7(run_uid, label='AIRun UID')
    current = _now(now)
    database = _database_alias(using)
    audit_actor = _validated_audit_actor(actor, database=database)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=canonical_run_uid, database=database)
        _workflow_for_run(registry, run, stages)
        _assert_expected_run_version(run, expected_run_version)
        if run.status != RunStatus.DEAD_LETTER.value:
            raise WorkflowTransitionError('AIRun is unavailable for requeue.')
        stage = next((item for item in stages if item.stage_key == run.current_stage_key), None)
        if stage is None or stage.status != StageStatus.DEAD_LETTER.value:
            raise WorkflowTransitionError('AIRun dead-letter stage is unavailable.')
        run.completed_at = None
        run.requeue_count += 1
        run.last_requeued_at = current
        run.last_requeued_by = audit_actor
        run.last_requeue_reason_code = 'operator_requeue'
        _commit_run_transition(
            run=run,
            stages=stages,
            target_status=RunStatus.QUEUED.value,
            reason_code='operator_requeue',
            actor=audit_actor,
            now=current,
            database=database,
            changed_fields=(
                'completed_at',
                'requeue_count',
                'last_requeued_at',
                'last_requeued_by',
                'last_requeue_reason_code',
            ),
        )
        stage.attempts = 0
        stage.next_retry_at = None
        _commit_stage_transition(
            run=run,
            stages=stages,
            stage=stage,
            target_status=StageStatus.READY.value,
            reason_code='operator_requeue',
            actor=audit_actor,
            now=current,
            database=database,
            stage_changed_fields=('attempts', 'next_retry_at'),
            run_changed_fields=('current_stage_key',),
        )
        return run


def create_child_run(
    *,
    registry: WorkflowRegistry,
    parent_run_uid: uuid.UUID | str,
    expected_parent_version: int,
    workflow_name: str,
    workflow_version: str,
    run_type: RunType | str,
    objective: str,
    input_artifact: dict[str, object],
    client_idempotency_key: str,
    actor=None,
    now: datetime | None = None,
    using: str | None = None,
) -> WorkflowRunCreation:
    """Create a changed-input child and atomically supersede its waiting parent."""

    canonical_parent_uid = _uuid7(parent_run_uid, label='Parent AIRun UID')
    _validated_run_actor(actor)
    current = _now(now)
    database = _database_alias(using)
    try:
        workflow = registry.resolve(
            workflow_name=workflow_name,
            workflow_version=workflow_version,
            run_type=run_type,
        )
    except (AttributeError, WorkflowRegistryError):
        raise WorkflowValidationError('Workflow definition is unavailable.') from None
    with transaction.atomic(using=database):
        parent, parent_stages = _locked_run_and_stages(
            run_uid=canonical_parent_uid,
            database=database,
        )
        _workflow_for_run(registry, parent, parent_stages)
        values, _ = _build_new_run(
            project=parent.project,
            workflow=workflow,
            objective=objective,
            input_artifact=input_artifact,
            client_idempotency_key=client_idempotency_key,
            parent_run=parent,
            database=database,
        )
        existing = (
            AIRun.objects.using(database)
            .select_for_update()
            .filter(
                project=parent.project,
                client_idempotency_key_digest=values['client_idempotency_key_digest'],
            )
            .first()
        )
        if existing is not None:
            if not _same_run_identity(existing, values) or parent.status != RunStatus.SUPERSEDED.value:
                raise WorkflowTransitionError('AIRun child idempotency conflict.')
            return WorkflowRunCreation(run=existing, created=False)
        _assert_expected_run_version(parent, expected_parent_version)
        if parent.status not in (
            RunStatus.WAITING_FOR_USER.value,
            RunStatus.WAITING_FOR_PROVIDER.value,
            RunStatus.PAUSED.value,
        ):
            raise WorkflowTransitionError('AIRun is unavailable for child creation.')
        creation = _create_or_get_run(values=values, workflow=workflow, database=database)
        if not creation.created:
            if parent.status != RunStatus.SUPERSEDED.value:
                raise WorkflowTransitionError('AIRun child idempotency conflict.')
            return creation
        parent.completed_at = current
        _commit_run_transition(
            run=parent,
            stages=parent_stages,
            target_status=RunStatus.SUPERSEDED.value,
            reason_code='child_created',
            actor=None,
            now=current,
            database=database,
            changed_fields=('completed_at',),
        )
        return creation


def execute_one_deterministic_stage(
    *,
    workflow_registry: WorkflowRegistry,
    handler_registry: DeterministicStageRegistry,
    run_uid: uuid.UUID | str,
    stage_uid: uuid.UUID | str,
    expected_run_version: int,
    expected_stage_version: int,
    worker_id: str,
    config: WorkflowLeaseConfig = WorkflowLeaseConfig(),
    now: datetime | None = None,
    using: str | None = None,
) -> AIRunStage:
    """Claim, run a deterministic handler outside the claim transaction, then ack."""

    if not isinstance(handler_registry, DeterministicStageRegistry):
        raise WorkflowValidationError('Deterministic stage registry is invalid.')
    current = _now(now)
    claim = claim_stage(
        registry=workflow_registry,
        run_uid=run_uid,
        stage_uid=stage_uid,
        expected_run_version=expected_run_version,
        expected_stage_version=expected_stage_version,
        worker_id=worker_id,
        config=config,
        now=current,
        using=using,
    )
    database = _database_alias(using)
    with transaction.atomic(using=database):
        run, stages = _locked_run_and_stages(run_uid=claim.run_uid, database=database)
        definition = _workflow_for_run(workflow_registry, run, stages)
        stage = _locked_stage(stages, claim.stage_uid)
        stage_definition = definition.stage_for_key(stage.stage_key)
        request = DeterministicStageRequest(
            run_uid=str(run.uid),
            stage_uid=str(stage.uid),
            stage_key=stage.stage_key,
            run_type=run.run_type,
            workflow_hash=run.workflow_hash,
            input_hash=stage.input_hash,
            contract_hash=stage.contract_hash,
            attempt=stage.attempts,
        )
        handler = handler_registry.resolve(stage_definition.executor_id)
    try:
        result = handler(request)
        if type(result) is not DeterministicStageResult:
            raise WorkflowValidationError('Deterministic stage handler result is invalid.')
    except Exception as error:
        # No raw exception/body is persisted; fail_stage records only fixed code and digest.
        return fail_stage(
            registry=workflow_registry,
            run_uid=claim.run_uid,
            stage_uid=claim.stage_uid,
            expected_run_version=claim.run_version,
            expected_stage_version=claim.stage_version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            error_digest=_error_digest(error),
            now=current,
            using=using,
        )
    return acknowledge_stage_success(
        registry=workflow_registry,
        run_uid=claim.run_uid,
        stage_uid=claim.stage_uid,
        expected_run_version=claim.run_version,
        expected_stage_version=claim.stage_version,
        worker_id=claim.lease_owner,
        lease_token=claim.lease_token,
        result=result,
        now=current,
        using=using,
    )


__all__ = [
    'RunVersionConflictError',
    'StageClaim',
    'StageLeaseRejectedError',
    'StageVersionConflictError',
    'WorkflowLeaseConfig',
    'WorkflowRunCreation',
    'WorkflowStateError',
    'WorkflowTransitionError',
    'WorkflowValidationError',
    'acknowledge_stage_success',
    'allowed_run_transitions',
    'allowed_stage_transitions',
    'apply_control_request',
    'claim_stage',
    'create_child_run',
    'create_workflow_run',
    'enqueue_run',
    'execute_one_deterministic_stage',
    'fail_stage',
    'heartbeat_stage',
    'make_stage_ready',
    'reap_expired_stage_leases',
    'request_cancel',
    'request_pause',
    'requeue_dead_letter_run',
    'resume_run',
    'retry_stage',
    'wait_for_input',
]
