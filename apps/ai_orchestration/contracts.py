"""Pure value contracts for AIRun identity and model-tool governance.

This module deliberately contains no Django model, provider SDK, network, or
logging dependency. It is safe to import from migrations, checks, workers, and
standalone unit tests without resolving configuration or credentials.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from enum import Enum
from types import MappingProxyType
from typing import Annotated, Final, Literal, Mapping

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    computed_field,
    field_serializer,
    field_validator,
    model_validator,
)

from apps.core.identifiers import UUID7ValidationError, parse_uuid7


TOOL_POLICY_SCHEMA_VERSION: Final = "tool-policy/1.0"
IDENTIFIER_PATTERN: Final = r"^[a-z][a-z0-9_.-]{0,63}$"
CONTRACT_VERSION_PATTERN: Final = r"^[a-z][a-z0-9_.-]*/[0-9]+\.[0-9]+$"
POLICY_VERSION_PATTERN: Final = r"^[0-9]+\.[0-9]+$"
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"

_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_CONTRACT_VERSION_RE = re.compile(CONTRACT_VERSION_PATTERN, re.ASCII)
_POLICY_VERSION_RE = re.compile(POLICY_VERSION_PATTERN, re.ASCII)
_SHA256_RE = re.compile(SHA256_PATTERN, re.ASCII)

StrictIdentifier = Annotated[
    str,
    StringConstraints(strict=True, pattern=IDENTIFIER_PATTERN),
]
StrictContractVersion = Annotated[
    str,
    StringConstraints(strict=True, pattern=CONTRACT_VERSION_PATTERN),
]
StrictPolicyVersion = Annotated[
    str,
    StringConstraints(strict=True, pattern=POLICY_VERSION_PATTERN),
]
StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
]
StrictNonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
StrictPositiveInt = Annotated[int, Field(strict=True, ge=1)]


class AIContractValidationError(ValueError):
    """Input-free public failure for a closed AI orchestration contract."""


class CanonicalJSONError(AIContractValidationError):
    """Raised when a value cannot enter the canonical JSON domain."""


class ClosedCode(str, Enum):
    """Base for code-owned string enums with safe, explicit parsing."""

    @classmethod
    def parse(cls, value: object) -> "ClosedCode":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            raw_value = value.value if isinstance(value, Enum) else str(value)
            try:
                return cls(raw_value)
            except ValueError:
                pass
        raise AIContractValidationError(f"{cls.__name__} value is invalid.")


class RunType(ClosedCode):
    QUERY_PLANNING = "query_planning"
    KNOWLEDGE_EXTRACTION = "knowledge_extraction"
    REQUIREMENT_ANALYSIS = "requirement_analysis"
    TESTCASE_GENERATION = "testcase_generation"
    TESTCASE_REVIEW = "testcase_review"
    EXECUTION_PLANNING = "execution_planning"
    RUNTIME_REPAIR = "runtime_repair"
    EXPLORATION_CHARTER = "exploration_charter"
    FINDING_TRIAGE = "finding_triage"
    LEGACY_COMPATIBILITY = "legacy_compatibility"


class LLMRole(ClosedCode):
    QUERY_PLANNER = "query_planner"
    KNOWLEDGE_EXTRACTOR = "knowledge_extractor"
    REQUIREMENT_ANALYST = "requirement_analyst"
    TESTCASE_DESIGNER = "testcase_designer"
    TESTCASE_REVIEWER = "testcase_reviewer"
    EXECUTION_PLANNER = "execution_planner"
    RUNTIME_REPAIR = "runtime_repair"
    BROWSER_AGENT_TEXT = "browser_agent_text"
    EXPLORATION_CHARTER = "exploration_charter"
    FINDING_TRIAGE = "finding_triage"
    SCHEMA_REPAIR = "schema_repair"
    API_DOCUMENT_EXTRACTOR = "api_document_extractor"
    API_NAMING = "api_naming"
    API_MOCK_DATA = "api_mock_data"
    API_DESCRIPTION = "api_description"


class ProviderName(ClosedCode):
    INTERNAL_GPT = "internal_gpt"
    ANTHROPIC = "anthropic"


class LegacyCallerID(ClosedCode):
    REQUIREMENT_GENERATION = "requirement_generation"
    UI_CASE_GENERATION = "ui_case_generation"
    UI_SKILL_OPTIMIZATION = "ui_skill_optimization"
    API_DOCUMENT_EXTRACTOR = "api_document_extractor"
    API_NAMING = "api_naming"
    API_MOCK_DATA = "api_mock_data"
    API_DESCRIPTION = "api_description"
    BROWSER_AGENT_TEXT = "browser_agent_text"


class RunStatus(ClosedCode):
    CREATED = "created"
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_FOR_USER = "waiting_for_user"
    WAITING_FOR_PROVIDER = "waiting_for_provider"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BUDGET_EXCEEDED = "budget_exceeded"
    DEAD_LETTER = "dead_letter"
    SUPERSEDED = "superseded"


class StageStatus(ClosedCode):
    PENDING = "pending"
    READY = "ready"
    PROCESSING = "processing"
    RETRY_WAIT = "retry_wait"
    WAITING_INPUT = "waiting_input"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DEAD_LETTER = "dead_letter"


class InvocationStatus(ClosedCode):
    PREPARED = "prepared"
    IN_FLIGHT = "in_flight"
    SUCCEEDED = "succeeded"
    RETRYABLE_ERROR = "retryable_error"
    PERMANENT_ERROR = "permanent_error"
    UNKNOWN_OUTCOME = "unknown_outcome"
    CANCELLED = "cancelled"


class RetrievalTraceStatus(ClosedCode):
    SUCCEEDED = "succeeded"
    DEGRADED = "degraded"
    FAILED = "failed"


class PromptVersionStatus(ClosedCode):
    DRAFT = "draft"
    CANDIDATE = "candidate"
    ACTIVE = "active"
    RETIRED = "retired"
    REJECTED = "rejected"


class ModelRouteStatus(ClosedCode):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    DISABLED = "disabled"
    RETIRED = "retired"


class InvocationKind(ClosedCode):
    PRIMARY = "primary"
    RETRY = "retry"
    FALLBACK = "fallback"
    SCHEMA_REPAIR = "schema_repair"


class ContextBundleType(ClosedCode):
    DIRECT_INPUT = "direct_input"
    RETRIEVAL = "retrieval"
    GENERATION = "generation"
    REVIEW = "review"
    REPAIR = "repair"
    LEGACY = "legacy"


class DataClassification(ClosedCode):
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


class DispatchCertainty(ClosedCode):
    NOT_SENT = "not_sent"
    ACCEPTED = "accepted"
    UNKNOWN = "unknown"


class ConfigurationScope(ClosedCode):
    PLATFORM = "platform"
    PROJECT = "project"


class AIErrorCode(ClosedCode):
    RUN_VERSION_CONFLICT = "run_version_conflict"
    STAGE_VERSION_CONFLICT = "stage_version_conflict"
    CONFIGURATION_INVALID = "configuration_invalid"
    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    PERMISSION_DENIED = "permission_denied"
    PROVIDER_CONNECT_FAILED = "provider_connect_failed"
    RATE_LIMITED = "rate_limited"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_TIMEOUT_UNKNOWN = "provider_timeout_unknown"
    INVALID_REQUEST = "invalid_request"
    CONTEXT_LIMIT_EXCEEDED = "context_limit_exceeded"
    CONTENT_REJECTED = "content_rejected"
    SCHEMA_INVALID = "schema_invalid"
    SCHEMA_REPAIR_FAILED = "schema_repair_failed"
    TOOL_POLICY_VIOLATION = "tool_policy_violation"
    BUDGET_EXCEEDED = "budget_exceeded"
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


class ToolEffectLevel(ClosedCode):
    READ_ONLY = "read_only"
    DRAFT_WRITE = "draft_write"
    REVERSIBLE_WRITE = "reversible_write"
    SENSITIVE_WRITE = "sensitive_write"
    FORBIDDEN = "forbidden"


class ToolApprovalRequirement(ClosedCode):
    NONE = "none"
    EXPLICIT = "explicit"


def _validate_json_native(value: object, active_containers: set[int]) -> None:
    value_type = type(value)
    if value is None or value_type in {bool, int, str}:
        return
    if value_type is float:
        if not math.isfinite(value):
            raise CanonicalJSONError("Canonical JSON contains a non-finite number.")
        return
    if value_type not in {list, dict}:
        raise CanonicalJSONError("Canonical JSON contains a non-JSON value.")

    container_id = id(value)
    if container_id in active_containers:
        raise CanonicalJSONError("Canonical JSON contains a circular structure.")
    active_containers.add(container_id)
    try:
        if value_type is list:
            for item in value:
                _validate_json_native(item, active_containers)
            return

        for key, item in value.items():
            if type(key) is not str:
                raise CanonicalJSONError("Canonical JSON contains a non-string object key.")
            _validate_json_native(item, active_containers)
    finally:
        active_containers.remove(container_id)


def canonical_json_bytes(value: object) -> bytes:
    """Encode the exact DEC-017 canonical JSON domain as UTF-8 bytes."""

    try:
        _validate_json_native(value, set())
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except CanonicalJSONError:
        raise
    except (RecursionError, TypeError, ValueError, UnicodeError):
        raise CanonicalJSONError("Value cannot be canonicalized as JSON.") from None


def canonical_sha256(value: object) -> str:
    """Hash canonical JSON bytes with lowercase SHA-256."""

    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _validated_uuid7(value: object) -> str:
    try:
        return str(parse_uuid7(value))  # type: ignore[arg-type]
    except (TypeError, UUID7ValidationError, ValueError):
        raise AIContractValidationError("Identifier must be a canonical UUIDv7.") from None


def _validated_identifier(value: object) -> str:
    if isinstance(value, str) and not isinstance(value, Enum):
        normalized = str(value)
        if _IDENTIFIER_RE.fullmatch(normalized) is not None:
            return normalized
    raise AIContractValidationError("Identifier is invalid.")


def _validated_contract_version(value: object) -> str:
    if isinstance(value, str) and not isinstance(value, Enum):
        normalized = str(value)
        if _CONTRACT_VERSION_RE.fullmatch(normalized) is not None:
            return normalized
    raise AIContractValidationError("Contract version is invalid.")


def _validated_policy_version(value: object) -> str:
    if isinstance(value, str) and not isinstance(value, Enum):
        normalized = str(value)
        if _POLICY_VERSION_RE.fullmatch(normalized) is not None:
            return normalized
    raise AIContractValidationError("Policy version is invalid.")


def _validated_sha256(value: object) -> str:
    if isinstance(value, str) and not isinstance(value, Enum):
        normalized = str(value)
        if _SHA256_RE.fullmatch(normalized) is not None:
            return normalized
    raise AIContractValidationError("SHA-256 digest is invalid.")


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
    )


class _IdempotencyIdentity(_FrozenStrictContract):
    def identity_payload(self) -> dict[str, object]:
        raise NotImplementedError

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.identity_payload())

    @property
    def idempotency_key(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


class RunIdempotencyIdentity(_IdempotencyIdentity):
    project_uid: str
    run_type: RunType
    workflow_hash: StrictSha256
    actor_uid_or_null: str | None
    parent_run_uid_or_null: str | None
    input_hash: StrictSha256
    client_idempotency_key_digest: StrictSha256

    @field_validator("project_uid", mode="before")
    @classmethod
    def validate_required_uuid7(cls, value: object) -> str:
        return _validated_uuid7(value)

    @field_validator("actor_uid_or_null", "parent_run_uid_or_null", mode="before")
    @classmethod
    def validate_optional_uuid7(cls, value: object) -> str | None:
        return None if value is None else _validated_uuid7(value)

    @field_validator("run_type", mode="before")
    @classmethod
    def validate_run_type(cls, value: object) -> RunType:
        return RunType.parse(value)  # type: ignore[return-value]

    @field_validator(
        "workflow_hash",
        "input_hash",
        "client_idempotency_key_digest",
        mode="before",
    )
    @classmethod
    def validate_hashes(cls, value: object) -> str:
        return _validated_sha256(value)

    def identity_payload(self) -> dict[str, object]:
        return {
            "project_uid": self.project_uid,
            "run_type": self.run_type.value,
            "workflow_hash": self.workflow_hash,
            "actor_uid_or_null": self.actor_uid_or_null,
            "parent_run_uid_or_null": self.parent_run_uid_or_null,
            "input_hash": self.input_hash,
            "client_idempotency_key_digest": self.client_idempotency_key_digest,
        }


class StageIdempotencyIdentity(_IdempotencyIdentity):
    run_uid: str
    stage_key: StrictIdentifier
    definition_hash: StrictSha256
    input_hash: StrictSha256
    contract_hash: StrictSha256

    @field_validator("run_uid", mode="before")
    @classmethod
    def validate_run_uid(cls, value: object) -> str:
        return _validated_uuid7(value)

    @field_validator("stage_key", mode="before")
    @classmethod
    def validate_stage_key(cls, value: object) -> str:
        return _validated_identifier(value)

    @field_validator("definition_hash", "input_hash", "contract_hash", mode="before")
    @classmethod
    def validate_hashes(cls, value: object) -> str:
        return _validated_sha256(value)

    def identity_payload(self) -> dict[str, object]:
        return {
            "run_uid": self.run_uid,
            "stage_key": self.stage_key,
            "definition_hash": self.definition_hash,
            "input_hash": self.input_hash,
            "contract_hash": self.contract_hash,
        }


class InvocationIdempotencyIdentity(_IdempotencyIdentity):
    stage_idempotency_key: StrictSha256
    request_group_uid: str
    invocation_kind: InvocationKind
    attempt: StrictPositiveInt
    role: LLMRole
    prompt_version_uid: str
    model_route_uid: str
    context_bundle_uid_or_null: str | None
    messages_hash: StrictSha256
    output_schema_version: StrictContractVersion
    output_schema_hash: StrictSha256
    tool_policy_hash: StrictSha256
    parameter_hash: StrictSha256

    @field_validator(
        "request_group_uid",
        "prompt_version_uid",
        "model_route_uid",
        mode="before",
    )
    @classmethod
    def validate_required_uuid7(cls, value: object) -> str:
        return _validated_uuid7(value)

    @field_validator("context_bundle_uid_or_null", mode="before")
    @classmethod
    def validate_optional_uuid7(cls, value: object) -> str | None:
        return None if value is None else _validated_uuid7(value)

    @field_validator("invocation_kind", mode="before")
    @classmethod
    def validate_invocation_kind(cls, value: object) -> InvocationKind:
        return InvocationKind.parse(value)  # type: ignore[return-value]

    @field_validator("role", mode="before")
    @classmethod
    def validate_role(cls, value: object) -> LLMRole:
        return LLMRole.parse(value)  # type: ignore[return-value]

    @field_validator("output_schema_version", mode="before")
    @classmethod
    def validate_output_schema_version(cls, value: object) -> str:
        return _validated_contract_version(value)

    @field_validator(
        "stage_idempotency_key",
        "messages_hash",
        "output_schema_hash",
        "tool_policy_hash",
        "parameter_hash",
        mode="before",
    )
    @classmethod
    def validate_hashes(cls, value: object) -> str:
        return _validated_sha256(value)

    def identity_payload(self) -> dict[str, object]:
        return {
            "stage_idempotency_key": self.stage_idempotency_key,
            "request_group_uid": self.request_group_uid,
            "invocation_kind": self.invocation_kind.value,
            "attempt": self.attempt,
            "role": self.role.value,
            "prompt_version_uid": self.prompt_version_uid,
            "model_route_uid": self.model_route_uid,
            "context_bundle_uid_or_null": self.context_bundle_uid_or_null,
            "messages_hash": self.messages_hash,
            "output_schema_version": self.output_schema_version,
            "output_schema_hash": self.output_schema_hash,
            "tool_policy_hash": self.tool_policy_hash,
            "parameter_hash": self.parameter_hash,
        }


def canonical_run_idempotency_identity(
    *,
    project_uid: object,
    run_type: object,
    workflow_hash: object,
    actor_uid_or_null: object,
    parent_run_uid_or_null: object,
    input_hash: object,
    client_idempotency_key_digest: object,
) -> bytes:
    try:
        identity = RunIdempotencyIdentity(
            project_uid=project_uid,
            run_type=run_type,
            workflow_hash=workflow_hash,
            actor_uid_or_null=actor_uid_or_null,
            parent_run_uid_or_null=parent_run_uid_or_null,
            input_hash=input_hash,
            client_idempotency_key_digest=client_idempotency_key_digest,
        )
    except (ValidationError, AIContractValidationError, TypeError, ValueError):
        raise AIContractValidationError("Run idempotency identity is invalid.") from None
    return identity.canonical_bytes()


def compute_run_idempotency_key(
    *,
    project_uid: object,
    run_type: object,
    workflow_hash: object,
    actor_uid_or_null: object,
    parent_run_uid_or_null: object,
    input_hash: object,
    client_idempotency_key_digest: object,
) -> str:
    canonical = canonical_run_idempotency_identity(
        project_uid=project_uid,
        run_type=run_type,
        workflow_hash=workflow_hash,
        actor_uid_or_null=actor_uid_or_null,
        parent_run_uid_or_null=parent_run_uid_or_null,
        input_hash=input_hash,
        client_idempotency_key_digest=client_idempotency_key_digest,
    )
    return hashlib.sha256(canonical).hexdigest()


def canonical_stage_idempotency_identity(
    *,
    run_uid: object,
    stage_key: object,
    definition_hash: object,
    input_hash: object,
    contract_hash: object,
) -> bytes:
    try:
        identity = StageIdempotencyIdentity(
            run_uid=run_uid,
            stage_key=stage_key,
            definition_hash=definition_hash,
            input_hash=input_hash,
            contract_hash=contract_hash,
        )
    except (ValidationError, AIContractValidationError, TypeError, ValueError):
        raise AIContractValidationError("Stage idempotency identity is invalid.") from None
    return identity.canonical_bytes()


def compute_stage_idempotency_key(
    *,
    run_uid: object,
    stage_key: object,
    definition_hash: object,
    input_hash: object,
    contract_hash: object,
) -> str:
    canonical = canonical_stage_idempotency_identity(
        run_uid=run_uid,
        stage_key=stage_key,
        definition_hash=definition_hash,
        input_hash=input_hash,
        contract_hash=contract_hash,
    )
    return hashlib.sha256(canonical).hexdigest()


def canonical_invocation_idempotency_identity(
    *,
    stage_idempotency_key: object,
    request_group_uid: object,
    invocation_kind: object,
    attempt: object,
    role: object,
    prompt_version_uid: object,
    model_route_uid: object,
    context_bundle_uid_or_null: object,
    messages_hash: object,
    output_schema_version: object,
    output_schema_hash: object,
    tool_policy_hash: object,
    parameter_hash: object,
) -> bytes:
    try:
        identity = InvocationIdempotencyIdentity(
            stage_idempotency_key=stage_idempotency_key,
            request_group_uid=request_group_uid,
            invocation_kind=invocation_kind,
            attempt=attempt,
            role=role,
            prompt_version_uid=prompt_version_uid,
            model_route_uid=model_route_uid,
            context_bundle_uid_or_null=context_bundle_uid_or_null,
            messages_hash=messages_hash,
            output_schema_version=output_schema_version,
            output_schema_hash=output_schema_hash,
            tool_policy_hash=tool_policy_hash,
            parameter_hash=parameter_hash,
        )
    except (ValidationError, AIContractValidationError, TypeError, ValueError):
        raise AIContractValidationError("Invocation idempotency identity is invalid.") from None
    return identity.canonical_bytes()


def compute_invocation_idempotency_key(
    *,
    stage_idempotency_key: object,
    request_group_uid: object,
    invocation_kind: object,
    attempt: object,
    role: object,
    prompt_version_uid: object,
    model_route_uid: object,
    context_bundle_uid_or_null: object,
    messages_hash: object,
    output_schema_version: object,
    output_schema_hash: object,
    tool_policy_hash: object,
    parameter_hash: object,
) -> str:
    canonical = canonical_invocation_idempotency_identity(
        stage_idempotency_key=stage_idempotency_key,
        request_group_uid=request_group_uid,
        invocation_kind=invocation_kind,
        attempt=attempt,
        role=role,
        prompt_version_uid=prompt_version_uid,
        model_route_uid=model_route_uid,
        context_bundle_uid_or_null=context_bundle_uid_or_null,
        messages_hash=messages_hash,
        output_schema_version=output_schema_version,
        output_schema_hash=output_schema_hash,
        tool_policy_hash=tool_policy_hash,
        parameter_hash=parameter_hash,
    )
    return hashlib.sha256(canonical).hexdigest()


class ToolPolicy(_FrozenStrictContract):
    """Immutable ToolPolicy v1; the default instance denies every call."""

    schema_version: Literal["tool-policy/1.0"] = TOOL_POLICY_SCHEMA_VERSION
    policy_name: StrictIdentifier = "deny_all"
    version: StrictPolicyVersion = "1.0"
    allowed_tool_ids: tuple[str, ...] = ()
    allowed_effect_levels: tuple[ToolEffectLevel, ...] = ()
    max_calls: StrictNonNegativeInt = 0
    argument_schema_hashes: Mapping[str, str] = Field(default_factory=dict)
    approval_requirement: ToolApprovalRequirement = ToolApprovalRequirement.NONE

    @field_validator("policy_name", mode="before")
    @classmethod
    def validate_policy_name(cls, value: object) -> str:
        return _validated_identifier(value)

    @field_validator("version", mode="before")
    @classmethod
    def validate_version(cls, value: object) -> str:
        return _validated_policy_version(value)

    @field_validator("allowed_tool_ids", mode="before")
    @classmethod
    def validate_allowed_tool_ids(cls, value: object) -> tuple[str, ...]:
        if type(value) is not tuple:
            raise AIContractValidationError("Allowed tool IDs must be an immutable tuple.")
        normalized = tuple(_validated_identifier(item) for item in value)
        if len(normalized) != len(set(normalized)):
            raise AIContractValidationError("Allowed tool IDs contain a duplicate.")
        return tuple(sorted(normalized))

    @field_validator("allowed_effect_levels", mode="before")
    @classmethod
    def validate_allowed_effect_levels(cls, value: object) -> tuple[ToolEffectLevel, ...]:
        if type(value) is not tuple:
            raise AIContractValidationError("Allowed effect levels must be an immutable tuple.")
        normalized = tuple(ToolEffectLevel.parse(item) for item in value)
        if len(normalized) != len(set(normalized)):
            raise AIContractValidationError("Allowed effect levels contain a duplicate.")
        return tuple(sorted(normalized, key=lambda item: item.value))

    @field_validator("argument_schema_hashes", mode="before")
    @classmethod
    def validate_argument_schema_hashes(cls, value: object) -> dict[str, str]:
        if type(value) is not dict:
            raise AIContractValidationError("Argument Schema hashes must be a JSON object.")
        return {
            _validated_identifier(tool_id): _validated_sha256(schema_hash)
            for tool_id, schema_hash in value.items()
        }

    @field_validator("argument_schema_hashes")
    @classmethod
    def freeze_argument_schema_hashes(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return MappingProxyType(dict(value))

    @field_serializer("argument_schema_hashes")
    def serialize_argument_schema_hashes(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(sorted(value.items()))

    @field_validator("approval_requirement", mode="before")
    @classmethod
    def validate_approval_requirement(cls, value: object) -> ToolApprovalRequirement:
        return ToolApprovalRequirement.parse(value)  # type: ignore[return-value]

    @model_validator(mode="after")
    def validate_policy_semantics(self) -> "ToolPolicy":
        tool_ids = set(self.allowed_tool_ids)
        schema_tool_ids = set(self.argument_schema_hashes)
        if ToolEffectLevel.FORBIDDEN in self.allowed_effect_levels:
            raise AIContractValidationError("The forbidden effect cannot be allowed.")
        if self.policy_name == "deny_all":
            if (
                tool_ids
                or self.allowed_effect_levels
                or self.max_calls != 0
                or schema_tool_ids
                or self.approval_requirement is not ToolApprovalRequirement.NONE
            ):
                raise AIContractValidationError("The deny-all policy cannot grant capability.")
            return self
        if not tool_ids:
            if self.allowed_effect_levels or self.max_calls != 0 or schema_tool_ids:
                raise AIContractValidationError("A policy without tools cannot grant capability.")
            return self
        if self.max_calls < 1 or not self.allowed_effect_levels:
            raise AIContractValidationError("An allow policy requires effects and a positive call budget.")
        if schema_tool_ids != tool_ids:
            raise AIContractValidationError("Every allowed tool requires exactly one argument Schema hash.")
        if (
            ToolEffectLevel.SENSITIVE_WRITE in self.allowed_effect_levels
            and self.approval_requirement is not ToolApprovalRequirement.EXPLICIT
        ):
            raise AIContractValidationError("Sensitive writes require explicit approval.")
        return self

    def identity_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "policy_name": self.policy_name,
            "version": self.version,
            "allowed_tool_ids": list(self.allowed_tool_ids),
            "allowed_effect_levels": [item.value for item in self.allowed_effect_levels],
            "max_calls": self.max_calls,
            "argument_schema_hashes": dict(sorted(self.argument_schema_hashes.items())),
            "approval_requirement": self.approval_requirement.value,
        }

    @computed_field(return_type=str)
    @property
    def policy_hash(self) -> str:
        return canonical_sha256(self.identity_payload())

    def permits(
        self,
        *,
        tool_id: object,
        effect_level: object,
        argument_schema_hash: object,
        calls_already_made: object,
        approval_granted: object = False,
    ) -> bool:
        """Return False for every unknown, malformed, exhausted, or unapproved call."""

        try:
            normalized_tool_id = _validated_identifier(tool_id)
            normalized_effect = ToolEffectLevel.parse(effect_level)
            normalized_schema_hash = _validated_sha256(argument_schema_hash)
        except AIContractValidationError:
            return False
        if type(calls_already_made) is not int or calls_already_made < 0:
            return False
        if type(approval_granted) is not bool:
            return False
        if self.policy_name == "deny_all" or calls_already_made >= self.max_calls:
            return False
        if normalized_tool_id not in self.allowed_tool_ids:
            return False
        if normalized_effect not in self.allowed_effect_levels:
            return False
        if self.argument_schema_hashes.get(normalized_tool_id) != normalized_schema_hash:
            return False
        if (
            self.approval_requirement is ToolApprovalRequirement.EXPLICIT
            and approval_granted is not True
        ):
            return False
        return True


DENY_ALL_TOOL_POLICY: Final = ToolPolicy()

# Stable design-language aliases. They are aliases, not additional code sets.
AIRunType = RunType
AIRunStatus = RunStatus
AIRunStageStatus = StageStatus
LLMProvider = ProviderName
LLMInvocationStatus = InvocationStatus


__all__ = [
    "AIContractValidationError",
    "AIErrorCode",
    "AIRunStageStatus",
    "AIRunStatus",
    "AIRunType",
    "CONTRACT_VERSION_PATTERN",
    "CanonicalJSONError",
    "ClosedCode",
    "ConfigurationScope",
    "ContextBundleType",
    "DENY_ALL_TOOL_POLICY",
    "DataClassification",
    "DispatchCertainty",
    "IDENTIFIER_PATTERN",
    "InvocationIdempotencyIdentity",
    "InvocationKind",
    "InvocationStatus",
    "LLMInvocationStatus",
    "LLMProvider",
    "LLMRole",
    "LegacyCallerID",
    "ModelRouteStatus",
    "POLICY_VERSION_PATTERN",
    "PromptVersionStatus",
    "ProviderName",
    "RetrievalTraceStatus",
    "RunIdempotencyIdentity",
    "RunStatus",
    "RunType",
    "SHA256_PATTERN",
    "StageIdempotencyIdentity",
    "StageStatus",
    "TOOL_POLICY_SCHEMA_VERSION",
    "ToolApprovalRequirement",
    "ToolEffectLevel",
    "ToolPolicy",
    "canonical_invocation_idempotency_identity",
    "canonical_json_bytes",
    "canonical_run_idempotency_identity",
    "canonical_sha256",
    "canonical_stage_idempotency_identity",
    "compute_invocation_idempotency_key",
    "compute_run_idempotency_key",
    "compute_stage_idempotency_key",
]
