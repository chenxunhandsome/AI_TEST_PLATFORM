"""Explicit, inert workflow and deterministic-stage registries for WP-103."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from apps.ai_orchestration.contracts import (
    CONTRACT_VERSION_PATTERN,
    IDENTIFIER_PATTERN,
    RunType,
    canonical_sha256,
)


_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_CONTRACT_VERSION_RE = re.compile(CONTRACT_VERSION_PATTERN, re.ASCII)


class WorkflowRegistryError(ValueError):
    """Raised for invalid or unavailable code-owned workflow definitions."""


def _identifier(value: object, *, label: str) -> str:
    if type(value) is not str or _IDENTIFIER_RE.fullmatch(value) is None:
        raise WorkflowRegistryError(f'{label} is invalid.')
    return value


def _contract_version(value: object, *, label: str) -> str:
    if type(value) is not str or _CONTRACT_VERSION_RE.fullmatch(value) is None:
        raise WorkflowRegistryError(f'{label} is invalid.')
    return value


def _positive_integer(value: object, *, label: str, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise WorkflowRegistryError(f'{label} is invalid.')
    return value


@dataclass(frozen=True, slots=True)
class WorkflowStageDefinition:
    """One immutable, code-owned stage in a registered workflow DAG."""

    stage_key: str
    ordinal: int
    required: bool = True
    max_attempts: int = 3
    output_schema_version: str = 'deterministic/1.0'
    executor_id: str = 'deterministic'
    definition_hash: str = field(init=False)
    contract_hash: str = field(init=False)

    def __post_init__(self) -> None:
        stage_key = _identifier(self.stage_key, label='Workflow stage key')
        executor_id = _identifier(self.executor_id, label='Workflow executor identifier')
        ordinal = _positive_integer(self.ordinal, label='Workflow stage ordinal', maximum=4096)
        max_attempts = _positive_integer(
            self.max_attempts,
            label='Workflow stage maximum attempts',
            maximum=32,
        )
        if type(self.required) is not bool:
            raise WorkflowRegistryError('Workflow stage required flag is invalid.')
        output_schema_version = _contract_version(
            self.output_schema_version,
            label='Workflow stage output Schema version',
        )
        definition = {
            'stage_key': stage_key,
            'ordinal': ordinal,
            'required': self.required,
            'max_attempts': max_attempts,
            'executor_id': executor_id,
            'output_schema_version': output_schema_version,
        }
        contract = {
            'executor_id': executor_id,
            'output_schema_version': output_schema_version,
        }
        object.__setattr__(self, 'stage_key', stage_key)
        object.__setattr__(self, 'executor_id', executor_id)
        object.__setattr__(self, 'ordinal', ordinal)
        object.__setattr__(self, 'max_attempts', max_attempts)
        object.__setattr__(self, 'output_schema_version', output_schema_version)
        object.__setattr__(self, 'definition_hash', canonical_sha256(definition))
        object.__setattr__(self, 'contract_hash', canonical_sha256(contract))

    def canonical_identity(self) -> dict[str, object]:
        """Return only deterministic data used by the workflow hash."""

        return {
            'stage_key': self.stage_key,
            'ordinal': self.ordinal,
            'required': self.required,
            'max_attempts': self.max_attempts,
            'executor_id': self.executor_id,
            'output_schema_version': self.output_schema_version,
            'definition_hash': self.definition_hash,
            'contract_hash': self.contract_hash,
        }


@dataclass(frozen=True, slots=True)
class WorkflowDefinition:
    """A finite, deterministic workflow definition with a derived DAG hash."""

    workflow_name: str
    workflow_version: str
    run_type: RunType | str
    stages: tuple[WorkflowStageDefinition, ...]
    workflow_hash: str = field(init=False)

    def __post_init__(self) -> None:
        workflow_name = _identifier(self.workflow_name, label='Workflow name')
        workflow_version = _contract_version(
            self.workflow_version,
            label='Workflow version',
        )
        try:
            run_type = RunType.parse(self.run_type)
        except ValueError:
            raise WorkflowRegistryError('Workflow run type is invalid.') from None
        if type(self.stages) not in (tuple, list):
            raise WorkflowRegistryError('Workflow stages are invalid.')
        stages = tuple(self.stages)
        if not stages or any(type(stage) is not WorkflowStageDefinition for stage in stages):
            raise WorkflowRegistryError('Workflow stages are invalid.')
        ordered = tuple(sorted(stages, key=lambda stage: stage.ordinal))
        if ordered != stages:
            raise WorkflowRegistryError('Workflow stage order is invalid.')
        if tuple(stage.ordinal for stage in stages) != tuple(range(1, len(stages) + 1)):
            raise WorkflowRegistryError('Workflow stage ordinals are invalid.')
        if len({stage.stage_key for stage in stages}) != len(stages):
            raise WorkflowRegistryError('Workflow stage keys are invalid.')
        workflow_identity = {
            'workflow_name': workflow_name,
            'workflow_version': workflow_version,
            'run_type': run_type.value,
            'stages': [stage.canonical_identity() for stage in stages],
        }
        object.__setattr__(self, 'workflow_name', workflow_name)
        object.__setattr__(self, 'workflow_version', workflow_version)
        object.__setattr__(self, 'run_type', run_type)
        object.__setattr__(self, 'stages', stages)
        object.__setattr__(self, 'workflow_hash', canonical_sha256(workflow_identity))

    def stage_for_key(self, stage_key: object) -> WorkflowStageDefinition:
        key = _identifier(stage_key, label='Workflow stage key')
        for stage in self.stages:
            if stage.stage_key == key:
                return stage
        raise WorkflowRegistryError('Workflow stage is unavailable.')


class WorkflowRegistry:
    """An explicit registry; module import never registers a business workflow."""

    def __init__(self) -> None:
        self._definitions: dict[tuple[str, str, str], WorkflowDefinition] = {}

    @property
    def keys(self) -> tuple[tuple[str, str, str], ...]:
        return tuple(sorted(self._definitions))

    def register(self, definition: WorkflowDefinition) -> WorkflowDefinition:
        if type(definition) is not WorkflowDefinition:
            raise WorkflowRegistryError('Workflow definition is invalid.')
        key = (
            definition.workflow_name,
            definition.workflow_version,
            definition.run_type.value,
        )
        if key in self._definitions:
            raise WorkflowRegistryError('Workflow definition is already registered.')
        self._definitions[key] = definition
        return definition

    def resolve(
        self,
        *,
        workflow_name: object,
        workflow_version: object,
        run_type: object,
    ) -> WorkflowDefinition:
        name = _identifier(workflow_name, label='Workflow name')
        version = _contract_version(workflow_version, label='Workflow version')
        try:
            parsed_run_type = RunType.parse(run_type)
        except ValueError:
            raise WorkflowRegistryError('Workflow run type is invalid.') from None
        try:
            return self._definitions[(name, version, parsed_run_type.value)]
        except KeyError:
            raise WorkflowRegistryError('Workflow definition is unavailable.') from None


@dataclass(frozen=True, slots=True)
class DeterministicStageRequest:
    """Detached, reference-only input delivered after a stage lease commits."""

    run_uid: str
    stage_uid: str
    stage_key: str
    run_type: str
    workflow_hash: str
    input_hash: str
    contract_hash: str
    attempt: int


@dataclass(frozen=True, slots=True)
class DeterministicStageResult:
    """A deterministic handler result whose artifact is verified during ack."""

    output_schema_version: str
    output_artifact: Mapping[str, object]

    def __post_init__(self) -> None:
        output_schema_version = _contract_version(
            self.output_schema_version,
            label='Deterministic stage output Schema version',
        )
        if type(self.output_artifact) is not dict:
            raise WorkflowRegistryError('Deterministic stage output artifact is invalid.')
        object.__setattr__(self, 'output_schema_version', output_schema_version)
        object.__setattr__(self, 'output_artifact', dict(self.output_artifact))


DeterministicStageHandler = Callable[[DeterministicStageRequest], DeterministicStageResult]


class DeterministicStageRegistry:
    """An explicit handler registry used only by deterministic non-LLM stages."""

    def __init__(self) -> None:
        self._handlers: dict[str, DeterministicStageHandler] = {}

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    def register(self, executor_id: object, handler: DeterministicStageHandler) -> None:
        identifier = _identifier(executor_id, label='Deterministic executor identifier')
        if not callable(handler):
            raise WorkflowRegistryError('Deterministic stage handler is invalid.')
        if identifier in self._handlers:
            raise WorkflowRegistryError('Deterministic stage handler is already registered.')
        self._handlers[identifier] = handler

    def resolve(self, executor_id: object) -> DeterministicStageHandler:
        identifier = _identifier(executor_id, label='Deterministic executor identifier')
        try:
            return self._handlers[identifier]
        except KeyError:
            raise WorkflowRegistryError('Deterministic stage handler is unavailable.') from None


__all__ = [
    'DeterministicStageHandler',
    'DeterministicStageRegistry',
    'DeterministicStageRequest',
    'DeterministicStageResult',
    'WorkflowDefinition',
    'WorkflowRegistry',
    'WorkflowRegistryError',
    'WorkflowStageDefinition',
]
