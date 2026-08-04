"""Local provider-neutral Gateway orchestration and durable invocation records.

The class in this module is intentionally synchronous at its public boundary so
Django ORM work stays outside an async event loop.  Its injected providers and
cancelable sleep operation are async and are called only after each short ORM
write has completed.  No adapter, secret resolver, endpoint, SDK, socket, or
real artifact store is imported here.
"""

from __future__ import annotations

import hashlib
import math
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Final

from asgiref.sync import async_to_sync
from pydantic import BaseModel

from apps.ai_orchestration.contracts import (
    AIErrorCode,
    DENY_ALL_TOOL_POLICY,
    DataClassification,
    DispatchCertainty,
    InvocationKind,
    InvocationStatus,
    LLMRole,
    ProviderName,
    ToolPolicy,
    canonical_json_bytes,
)
from apps.ai_orchestration.gateway.artifacts import InMemoryArtifactStore
from apps.ai_orchestration.gateway.base import (
    ProviderAdapter,
    ProviderLookup,
    ProviderOutcome,
    ProviderRequest,
    ProviderResponse,
    ProviderTransportFailure,
    clamp_retry_after_ms,
    utc_now,
)
from apps.ai_orchestration.gateway.structured import (
    OutputSchema,
    StructuredOutput,
    StructuredOutputError,
    parse_structured_output,
)
from apps.ai_orchestration.models import AIRun, AIRunStage, ContextBundle, LLMInvocation, LLMModelRoute, PromptVersion
from apps.core.identifiers import generate_uuid7, parse_uuid7
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType


MAX_SAFE_RETRIES: Final = 2
MAX_PROVIDER_INVOCATIONS: Final = 4
_FALLBACK_CODES: Final = frozenset((AIErrorCode.RATE_LIMITED, AIErrorCode.PROVIDER_UNAVAILABLE))
_RETRYABLE_RESPONSE_CODES: Final = frozenset(
    (AIErrorCode.RATE_LIMITED, AIErrorCode.PROVIDER_UNAVAILABLE)
)
_CLASSIFICATION_RANK: Final = {
    DataClassification.INTERNAL.value: 1,
    DataClassification.CONFIDENTIAL.value: 2,
    DataClassification.RESTRICTED.value: 3,
}


async def _immediate_not_cancelled_sleep(_: int) -> bool:
    """Local default only; deployment code must inject a real cancelable sleeper."""

    return False


def _utc_clock() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, slots=True)
class GenerationParameters:
    """Canonical, integer-only generation controls used in invocation identity."""

    temperature_milli: int
    max_output_tokens: int

    def __post_init__(self) -> None:
        if type(self.temperature_milli) is not int or not 0 <= self.temperature_milli <= 2000:
            raise ValueError("Gateway temperature is invalid.")
        if type(self.max_output_tokens) is not int or self.max_output_tokens < 1:
            raise ValueError("Gateway output token limit is invalid.")

    @property
    def hash(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(
                {
                    "max_output_tokens": self.max_output_tokens,
                    "temperature_milli": self.temperature_milli,
                }
            )
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class SchemaRepairPlan:
    """Independent Prompt/route pair permitted for the one repair attempt."""

    prompt_version: PromptVersion
    model_route: LLMModelRoute


@dataclass(frozen=True, slots=True)
class GatewayGenerateRequest:
    """Django-bound request accepted by the orchestration boundary only."""

    run: AIRun
    stage: AIRunStage
    prompt_version: PromptVersion
    model_route: LLMModelRoute
    role: LLMRole | str
    rendered_messages: bytes
    output_schema: OutputSchema
    parameters: GenerationParameters
    estimated_input_tokens: int
    deadline_at: datetime
    context_bundle: ContextBundle | None = None
    tool_policy: ToolPolicy = field(default_factory=ToolPolicy)
    domain_validator: Callable[[BaseModel], None] | None = None
    request_group_uid: uuid.UUID | str | None = None
    schema_repair: SchemaRepairPlan | None = None


@dataclass(frozen=True, slots=True)
class GatewayResult:
    """Safe caller result; response/error bodies never cross this boundary."""

    invocation_uid: uuid.UUID | None
    invocation_status: str | None
    error_code: AIErrorCode | None
    parsed_output: BaseModel | None
    normalization_code: str | None
    waiting_for_provider: bool
    provider_attempts: int


@dataclass(slots=True)
class _AttemptOutcome:
    invocation: LLMInvocation | None
    route: LLMModelRoute
    prompt_version: PromptVersion
    kind: str
    error_code: AIErrorCode | None = None
    parsed_output: StructuredOutput | None = None
    retry_after_ms: int | None = None
    safe_retry: bool = False
    validation_code: str | None = None
    validation_path: tuple[str, ...] = ()


class ProviderNeutralGateway:
    """Persisted request/result Gateway with bounded retry, fallback, and repair."""

    def __init__(
        self,
        *,
        providers: Mapping[ProviderName | str, ProviderAdapter],
        artifacts: InMemoryArtifactStore,
        clock: Callable[[], datetime] = _utc_clock,
        sleep: Callable[[int], Awaitable[bool]] = _immediate_not_cancelled_sleep,
        uuid_factory: Callable[[], uuid.UUID] = generate_uuid7,
    ) -> None:
        normalized: dict[ProviderName, ProviderAdapter] = {}
        for provider_name, adapter in providers.items():
            try:
                parsed_name = ProviderName.parse(provider_name)
            except ValueError:
                raise ValueError("Gateway provider registry is invalid.") from None
            if (
                not isinstance(adapter, ProviderAdapter)
                or adapter.provider is not parsed_name
                or adapter.capabilities.provider is not parsed_name
            ):
                raise ValueError("Gateway provider registry is invalid.")
            normalized[parsed_name] = adapter
        self._providers = normalized
        self._artifacts = artifacts
        self._clock = clock
        self._sleep = sleep
        self._uuid_factory = uuid_factory

    def generate(self, request: GatewayGenerateRequest) -> GatewayResult:
        """Run one logical generation without ever calling a provider in a DB transaction."""

        error = self._validate_request(request)
        if error is not None:
            return self._result_without_invocation(error)
        now = self._now()
        if now >= utc_now(request.deadline_at):
            return self._result_without_invocation(AIErrorCode.BUDGET_EXCEEDED)
        request_group_uid = self._request_group_uid(request.request_group_uid)
        if request_group_uid is None:
            return self._result_without_invocation(AIErrorCode.CONFIGURATION_INVALID)
        attempts: list[LLMInvocation] = []
        role = LLMRole.parse(request.role)
        current = self._attempt(
            request=request,
            route=request.model_route,
            prompt_version=request.prompt_version,
            role=role,
            rendered_messages=request.rendered_messages,
            parameters=request.parameters,
            tool_policy=request.tool_policy,
            request_group_uid=request_group_uid,
            invocation_kind=InvocationKind.PRIMARY,
            attempt=1,
            repair_of=None,
            attempts=attempts,
        )
        if current.kind == "success":
            return self._result_for(current, provider_attempts=len(attempts))
        if current.kind == "schema":
            return self._repair_or_fail(request, current, request_group_uid, attempts)
        if current.kind == "unknown":
            current = self._reconcile_unknown(request, current)
            if current.kind == "success":
                return self._result_for(current, provider_attempts=len(attempts))
            if current.kind == "schema":
                return self._repair_or_fail(request, current, request_group_uid, attempts)
            return self._result_for(current, provider_attempts=len(attempts), waiting_for_provider=True)

        for retry_number in range(1, MAX_SAFE_RETRIES + 1):
            if not current.safe_retry:
                break
            delay_ms = self._retry_delay_ms(current, retry_number)
            if self._now() + timedelta(milliseconds=delay_ms) >= utc_now(request.deadline_at):
                return self._result_for(
                    current,
                    provider_attempts=len(attempts),
                    error_code=AIErrorCode.BUDGET_EXCEEDED,
                )
            try:
                cancelled = bool(async_to_sync(self._sleep)(delay_ms))
            except Exception:
                return self._result_for(
                    current,
                    provider_attempts=len(attempts),
                    error_code=AIErrorCode.INTERNAL_ERROR,
                )
            if cancelled:
                return self._result_for(
                    current,
                    provider_attempts=len(attempts),
                    error_code=AIErrorCode.CANCELLED,
                )
            current = self._attempt(
                request=request,
                route=request.model_route,
                prompt_version=request.prompt_version,
                role=role,
                rendered_messages=request.rendered_messages,
                parameters=request.parameters,
                tool_policy=request.tool_policy,
                request_group_uid=request_group_uid,
                invocation_kind=InvocationKind.RETRY,
                attempt=retry_number,
                repair_of=None,
                attempts=attempts,
            )
            if current.kind == "success":
                return self._result_for(current, provider_attempts=len(attempts))
            if current.kind == "schema":
                return self._repair_or_fail(request, current, request_group_uid, attempts)
            if current.kind == "unknown":
                current = self._reconcile_unknown(request, current)
                if current.kind == "success":
                    return self._result_for(current, provider_attempts=len(attempts))
                if current.kind == "schema":
                    return self._repair_or_fail(request, current, request_group_uid, attempts)
                return self._result_for(current, provider_attempts=len(attempts), waiting_for_provider=True)

        fallback = self._compatible_fallback(request, current)
        if fallback is None or len(attempts) >= MAX_PROVIDER_INVOCATIONS:
            return self._result_for(current, provider_attempts=len(attempts))
        current = self._attempt(
            request=request,
            route=fallback,
            prompt_version=request.prompt_version,
            role=role,
            rendered_messages=request.rendered_messages,
            parameters=request.parameters,
            tool_policy=request.tool_policy,
            request_group_uid=request_group_uid,
            invocation_kind=InvocationKind.FALLBACK,
            attempt=1,
            repair_of=None,
            attempts=attempts,
        )
        if current.kind == "success":
            return self._result_for(current, provider_attempts=len(attempts))
        if current.kind == "schema":
            return self._repair_or_fail(request, current, request_group_uid, attempts)
        if current.kind == "unknown":
            current = self._reconcile_unknown(request, current)
            if current.kind == "success":
                return self._result_for(current, provider_attempts=len(attempts))
            if current.kind == "schema":
                return self._repair_or_fail(request, current, request_group_uid, attempts)
            return self._result_for(current, provider_attempts=len(attempts), waiting_for_provider=True)
        return self._result_for(current, provider_attempts=len(attempts))

    def _validate_request(self, request: GatewayGenerateRequest) -> AIErrorCode | None:
        if not isinstance(request, GatewayGenerateRequest):
            return AIErrorCode.CONFIGURATION_INVALID
        try:
            role = LLMRole.parse(request.role)
            deadline = utc_now(request.deadline_at)
        except (TypeError, ValueError):
            return AIErrorCode.CONFIGURATION_INVALID
        if (
            not isinstance(request.run, AIRun)
            or not isinstance(request.stage, AIRunStage)
            or not isinstance(request.prompt_version, PromptVersion)
            or not isinstance(request.model_route, LLMModelRoute)
            or not isinstance(request.output_schema, OutputSchema)
            or not isinstance(request.parameters, GenerationParameters)
            or not isinstance(request.tool_policy, ToolPolicy)
            or type(request.rendered_messages) is not bytes
            or not request.rendered_messages
            or type(request.estimated_input_tokens) is not int
            or request.estimated_input_tokens < 0
            or deadline.tzinfo is None
        ):
            return AIErrorCode.CONFIGURATION_INVALID
        if request.run.pk is None or request.stage.pk is None or request.stage.run_id != request.run.uid:
            return AIErrorCode.CONFIGURATION_INVALID
        if request.context_bundle is not None and (
            not isinstance(request.context_bundle, ContextBundle)
            or request.context_bundle.run_id != request.run.uid
            or request.context_bundle.stage_id != request.stage.uid
        ):
            return AIErrorCode.CONFIGURATION_INVALID
        if request.prompt_version.role != role.value or request.model_route.role != role.value:
            return AIErrorCode.CONFIGURATION_INVALID
        if (
            request.prompt_version.output_schema_version != request.output_schema.version
            or request.prompt_version.output_schema_hash != request.output_schema.schema_hash
            or request.prompt_version.tool_policy_version != request.tool_policy.schema_version
            or request.prompt_version.tool_policy_hash != request.tool_policy.policy_hash
        ):
            return AIErrorCode.CONFIGURATION_INVALID
        if (
            request.parameters.max_output_tokens > request.model_route.max_output_tokens
            or request.estimated_input_tokens + request.parameters.max_output_tokens
            > request.model_route.max_context_tokens
        ):
            return AIErrorCode.CONTEXT_LIMIT_EXCEEDED
        return None

    def _attempt(
        self,
        *,
        request: GatewayGenerateRequest,
        route: LLMModelRoute,
        prompt_version: PromptVersion,
        role: LLMRole,
        rendered_messages: bytes,
        parameters: GenerationParameters,
        tool_policy: ToolPolicy,
        request_group_uid: uuid.UUID,
        invocation_kind: InvocationKind,
        attempt: int,
        repair_of: LLMInvocation | None,
        attempts: list[LLMInvocation],
    ) -> _AttemptOutcome:
        request_artifact = self._request_artifact(
            request=request,
            prompt_version=prompt_version,
            route=route,
            rendered_messages=rendered_messages,
            parameters=parameters,
            tool_policy=tool_policy,
            repair_of=repair_of,
        )
        if request_artifact is None:
            return _AttemptOutcome(
                invocation=None,
                route=route,
                prompt_version=prompt_version,
                kind="permanent",
                error_code=AIErrorCode.INTERNAL_ERROR,
            )
        invocation = self._create_invocation(
            request=request,
            prompt_version=prompt_version,
            route=route,
            role=role,
            request_group_uid=request_group_uid,
            invocation_kind=invocation_kind,
            attempt=attempt,
            repair_of=repair_of,
            request_artifact=request_artifact,
            rendered_messages=rendered_messages,
            parameters=parameters,
            tool_policy=tool_policy,
        )
        if invocation is None:
            return _AttemptOutcome(
                invocation=None,
                route=route,
                prompt_version=prompt_version,
                kind="permanent",
                error_code=AIErrorCode.CONFIGURATION_INVALID,
            )
        attempts.append(invocation)
        if not self._mark_in_flight(invocation):
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="unknown",
                error_code=AIErrorCode.INTERNAL_ERROR,
            )
        try:
            provider_name = ProviderName.parse(route.provider)
        except ValueError:
            self._save_error(
                invocation,
                status=InvocationStatus.PERMANENT_ERROR,
                error_code=AIErrorCode.CONFIGURATION_INVALID,
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="permanent",
                error_code=AIErrorCode.CONFIGURATION_INVALID,
            )
        adapter = self._providers.get(provider_name)
        if adapter is None:
            self._save_error(
                invocation,
                status=InvocationStatus.PERMANENT_ERROR,
                error_code=AIErrorCode.CONFIGURATION_INVALID,
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="permanent",
                error_code=AIErrorCode.CONFIGURATION_INVALID,
            )
        try:
            provider_request = ProviderRequest(
                provider=provider_name,
                invocation_uid=invocation.uid,
                request_group_uid=request_group_uid,
                idempotency_key=invocation.idempotency_key,
                model_id=route.model_id,
                messages=rendered_messages,
                messages_hash=hashlib.sha256(rendered_messages).hexdigest(),
                output_schema_version=request.output_schema.version,
                output_schema_hash=request.output_schema.schema_hash,
                output_schema_json=request.output_schema.schema_json,
                tool_policy_hash=tool_policy.policy_hash,
                temperature_milli=parameters.temperature_milli,
                max_output_tokens=parameters.max_output_tokens,
                connect_timeout_ms=self._timeout_ms(route.connect_timeout_seconds),
                write_timeout_ms=self._timeout_ms(route.write_timeout_seconds),
                read_timeout_ms=self._timeout_ms(route.read_timeout_seconds),
                pool_timeout_ms=self._timeout_ms(route.pool_timeout_seconds),
                deadline_at=utc_now(request.deadline_at),
            )
        except Exception:
            self._save_error(
                invocation,
                status=InvocationStatus.PERMANENT_ERROR,
                error_code=AIErrorCode.CONFIGURATION_INVALID,
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="permanent",
                error_code=AIErrorCode.CONFIGURATION_INVALID,
            )
        try:
            response = async_to_sync(adapter.invoke)(provider_request)
        except ProviderTransportFailure as failure:
            return self._transport_failure(invocation, route, prompt_version, failure)
        except Exception as failure:
            self._save_error(
                invocation,
                status=InvocationStatus.UNKNOWN_OUTCOME,
                error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
                dispatch_certainty=DispatchCertainty.UNKNOWN,
                exception=failure,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="unknown",
                error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
            )
        if not isinstance(response, ProviderResponse):
            self._save_error(
                invocation,
                status=InvocationStatus.UNKNOWN_OUTCOME,
                error_code=AIErrorCode.INTERNAL_ERROR,
                dispatch_certainty=DispatchCertainty.UNKNOWN,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="unknown",
                error_code=AIErrorCode.INTERNAL_ERROR,
            )
        return self._handle_response(request, invocation, route, prompt_version, response)

    def _handle_response(
        self,
        request: GatewayGenerateRequest,
        invocation: LLMInvocation,
        route: LLMModelRoute,
        prompt_version: PromptVersion,
        response: ProviderResponse,
    ) -> _AttemptOutcome:
        if response.outcome is ProviderOutcome.SUCCESS:
            raw_artifact = self._response_artifact(request, response.response_bytes)
            if raw_artifact is None:
                self._save_error(
                    invocation,
                    status=InvocationStatus.UNKNOWN_OUTCOME,
                    error_code=AIErrorCode.INTERNAL_ERROR,
                    dispatch_certainty=DispatchCertainty.ACCEPTED,
                    response=response,
                )
                return _AttemptOutcome(
                    invocation=invocation,
                    route=route,
                    prompt_version=prompt_version,
                    kind="unknown",
                    error_code=AIErrorCode.INTERNAL_ERROR,
                )
            if response.tool_call_detected or response.finish_reason == "tool_call":
                self._save_error(
                    invocation,
                    status=InvocationStatus.PERMANENT_ERROR,
                    error_code=AIErrorCode.TOOL_POLICY_VIOLATION,
                    dispatch_certainty=DispatchCertainty.ACCEPTED,
                    response=response,
                    response_artifact=raw_artifact,
                )
                return _AttemptOutcome(
                    invocation=invocation,
                    route=route,
                    prompt_version=prompt_version,
                    kind="permanent",
                    error_code=AIErrorCode.TOOL_POLICY_VIOLATION,
                )
            try:
                structured = parse_structured_output(
                    response_bytes=response.response_bytes or b"",
                    output_schema=request.output_schema,
                    domain_validator=request.domain_validator,
                )
            except StructuredOutputError as validation_error:
                self._save_error(
                    invocation,
                    status=InvocationStatus.PERMANENT_ERROR,
                    error_code=AIErrorCode.SCHEMA_INVALID,
                    dispatch_certainty=DispatchCertainty.ACCEPTED,
                    response=response,
                    response_artifact=raw_artifact,
                )
                return _AttemptOutcome(
                    invocation=invocation,
                    route=route,
                    prompt_version=prompt_version,
                    kind="schema",
                    error_code=AIErrorCode.SCHEMA_INVALID,
                    validation_code=validation_error.code,
                    validation_path=validation_error.path,
                )
            parsed_artifact = self._parsed_artifact(request, structured.parsed_json_bytes)
            if parsed_artifact is None:
                self._save_error(
                    invocation,
                    status=InvocationStatus.UNKNOWN_OUTCOME,
                    error_code=AIErrorCode.INTERNAL_ERROR,
                    dispatch_certainty=DispatchCertainty.ACCEPTED,
                    response=response,
                    response_artifact=raw_artifact,
                )
                return _AttemptOutcome(
                    invocation=invocation,
                    route=route,
                    prompt_version=prompt_version,
                    kind="unknown",
                    error_code=AIErrorCode.INTERNAL_ERROR,
                )
            if not self._save_success(invocation, response, raw_artifact, parsed_artifact):
                return _AttemptOutcome(
                    invocation=invocation,
                    route=route,
                    prompt_version=prompt_version,
                    kind="unknown",
                    error_code=AIErrorCode.INTERNAL_ERROR,
                )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="success",
                parsed_output=structured,
            )
        if response.outcome is ProviderOutcome.UNKNOWN_OUTCOME:
            self._save_error(
                invocation,
                status=InvocationStatus.UNKNOWN_OUTCOME,
                error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
                dispatch_certainty=DispatchCertainty.UNKNOWN,
                response=response,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="unknown",
                error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
            )
        if response.outcome is ProviderOutcome.RETRYABLE_ERROR:
            error_code = response.error_code or AIErrorCode.INTERNAL_ERROR
            retry_after_ms = clamp_retry_after_ms(response.retry_after_ms)
            self._save_error(
                invocation,
                status=InvocationStatus.RETRYABLE_ERROR,
                error_code=error_code,
                dispatch_certainty=response.dispatch_certainty,
                response=response,
                retry_after_ms=retry_after_ms,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="retryable",
                error_code=error_code,
                retry_after_ms=retry_after_ms,
                safe_retry=self._safe_retry(error_code, response.dispatch_certainty),
            )
        error_code = response.error_code or AIErrorCode.INTERNAL_ERROR
        self._save_error(
            invocation,
            status=InvocationStatus.PERMANENT_ERROR,
            error_code=error_code,
            dispatch_certainty=response.dispatch_certainty,
            response=response,
        )
        return _AttemptOutcome(
            invocation=invocation,
            route=route,
            prompt_version=prompt_version,
            kind="permanent",
            error_code=error_code,
        )

    def _transport_failure(
        self,
        invocation: LLMInvocation,
        route: LLMModelRoute,
        prompt_version: PromptVersion,
        failure: ProviderTransportFailure,
    ) -> _AttemptOutcome:
        if failure.dispatch_certainty is DispatchCertainty.UNKNOWN:
            self._save_error(
                invocation,
                status=InvocationStatus.UNKNOWN_OUTCOME,
                error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
                dispatch_certainty=DispatchCertainty.UNKNOWN,
            )
            return _AttemptOutcome(
                invocation=invocation,
                route=route,
                prompt_version=prompt_version,
                kind="unknown",
                error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
            )
        safe_retry = self._safe_retry(failure.error_code, failure.dispatch_certainty)
        status = InvocationStatus.RETRYABLE_ERROR if safe_retry else InvocationStatus.PERMANENT_ERROR
        retry_after_ms = clamp_retry_after_ms(failure.retry_after_ms)
        self._save_error(
            invocation,
            status=status,
            error_code=failure.error_code,
            dispatch_certainty=failure.dispatch_certainty,
            retry_after_ms=retry_after_ms,
        )
        return _AttemptOutcome(
            invocation=invocation,
            route=route,
            prompt_version=prompt_version,
            kind="retryable" if safe_retry else "permanent",
            error_code=failure.error_code,
            retry_after_ms=retry_after_ms,
            safe_retry=safe_retry,
        )

    def _reconcile_unknown(
        self,
        request: GatewayGenerateRequest,
        current: _AttemptOutcome,
    ) -> _AttemptOutcome:
        invocation = current.invocation
        if invocation is None:
            return current
        try:
            provider_name = ProviderName.parse(current.route.provider)
            adapter = self._providers.get(provider_name)
        except ValueError:
            return current
        if (
            adapter is None
            or not current.route.supports_result_lookup
            or not adapter.capabilities.supports_result_lookup
        ):
            return current
        try:
            response = async_to_sync(adapter.lookup_result)(
                ProviderLookup(
                    provider=provider_name,
                    invocation_uid=invocation.uid,
                    idempotency_key=invocation.idempotency_key,
                )
            )
        except Exception:
            return current
        if response is None or not isinstance(response, ProviderResponse):
            return current
        if response.outcome is not ProviderOutcome.SUCCESS:
            return current
        return self._handle_response(request, invocation, current.route, current.prompt_version, response)

    def _repair_or_fail(
        self,
        request: GatewayGenerateRequest,
        original: _AttemptOutcome,
        request_group_uid: uuid.UUID,
        attempts: list[LLMInvocation],
    ) -> GatewayResult:
        if original.invocation is None or request.schema_repair is None:
            return self._result_for(original, provider_attempts=len(attempts))
        repair = request.schema_repair
        if not self._valid_repair_plan(request, repair):
            return self._result_for(
                original,
                provider_attempts=len(attempts),
                error_code=AIErrorCode.SCHEMA_REPAIR_FAILED,
            )
        try:
            raw_manifest = ArtifactManifest.model_validate(original.invocation.response_artifact)
            repair_messages = canonical_json_bytes(
                {
                    "instruction": "Return one corrected JSON value matching the target Schema without adding or deleting business facts.",
                    "raw_response_artifact_uid": str(raw_manifest.artifact_uid),
                    "target_schema_hash": request.output_schema.schema_hash,
                    "target_schema_version": request.output_schema.version,
                    "validation": [
                        {
                            "code": original.validation_code or "schema_validation_failed",
                            "path": list(original.validation_path or ("schema",)),
                        }
                    ],
                }
            )
        except Exception:
            return self._result_for(
                original,
                provider_attempts=len(attempts),
                error_code=AIErrorCode.SCHEMA_REPAIR_FAILED,
            )
        parameters = GenerationParameters(
            temperature_milli=0,
            max_output_tokens=request.parameters.max_output_tokens,
        )
        outcome = self._attempt(
            request=request,
            route=repair.model_route,
            prompt_version=repair.prompt_version,
            role=LLMRole.SCHEMA_REPAIR,
            rendered_messages=repair_messages,
            parameters=parameters,
            tool_policy=DENY_ALL_TOOL_POLICY,
            request_group_uid=request_group_uid,
            invocation_kind=InvocationKind.SCHEMA_REPAIR,
            attempt=1,
            repair_of=original.invocation,
            attempts=attempts,
        )
        if outcome.kind == "success":
            return self._result_for(outcome, provider_attempts=len(attempts))
        if outcome.kind == "unknown":
            return self._result_for(outcome, provider_attempts=len(attempts), waiting_for_provider=True)
        if outcome.invocation is not None:
            self._save_error(
                outcome.invocation,
                status=InvocationStatus.PERMANENT_ERROR,
                error_code=AIErrorCode.SCHEMA_REPAIR_FAILED,
                dispatch_certainty=DispatchCertainty.parse(outcome.invocation.dispatch_certainty),
            )
        return self._result_for(
            outcome,
            provider_attempts=len(attempts),
            error_code=AIErrorCode.SCHEMA_REPAIR_FAILED,
        )

    def _valid_repair_plan(self, request: GatewayGenerateRequest, repair: SchemaRepairPlan) -> bool:
        if not isinstance(repair, SchemaRepairPlan):
            return False
        prompt = repair.prompt_version
        route = repair.model_route
        if (
            not isinstance(prompt, PromptVersion)
            or not isinstance(route, LLMModelRoute)
            or prompt.role != LLMRole.SCHEMA_REPAIR.value
            or route.role != LLMRole.SCHEMA_REPAIR.value
            or prompt.project_id != request.run.project_id
            or route.project_id != request.run.project_id
            or prompt.output_schema_version != request.output_schema.version
            or prompt.output_schema_hash != request.output_schema.schema_hash
            or prompt.tool_policy_version != DENY_ALL_TOOL_POLICY.schema_version
            or prompt.tool_policy_hash != DENY_ALL_TOOL_POLICY.policy_hash
        ):
            return False
        return True

    def _compatible_fallback(
        self,
        request: GatewayGenerateRequest,
        current: _AttemptOutcome,
    ) -> LLMModelRoute | None:
        if (
            current.error_code not in _FALLBACK_CODES
            or current.invocation is None
            or current.invocation.dispatch_certainty == DispatchCertainty.UNKNOWN.value
        ):
            return None
        try:
            fallback = current.route.fallback_route
        except Exception:
            return None
        if fallback is None or fallback.fallback_route_id is not None:
            return None
        if (
            fallback.project_id != current.route.project_id
            or fallback.scope != current.route.scope
            or fallback.role != current.route.role
            or fallback.data_residency_policy != current.route.data_residency_policy
            or fallback.max_context_tokens < request.estimated_input_tokens + request.parameters.max_output_tokens
            or fallback.max_output_tokens < request.parameters.max_output_tokens
        ):
            return None
        if request.context_bundle is not None and (
            _CLASSIFICATION_RANK[request.context_bundle.data_classification]
            > _CLASSIFICATION_RANK[fallback.max_data_classification]
        ):
            return None
        if current.route.supports_structured_output and not fallback.supports_structured_output:
            return None
        if current.route.supports_provider_idempotency and not fallback.supports_provider_idempotency:
            return None
        if current.route.supports_result_lookup and not fallback.supports_result_lookup:
            return None
        if request.tool_policy.allowed_tool_ids and not fallback.supports_tools:
            return None
        try:
            provider_name = ProviderName.parse(fallback.provider)
        except ValueError:
            return None
        return fallback if provider_name in self._providers else None

    def _request_artifact(
        self,
        *,
        request: GatewayGenerateRequest,
        prompt_version: PromptVersion,
        route: LLMModelRoute,
        rendered_messages: bytes,
        parameters: GenerationParameters,
        tool_policy: ToolPolicy,
        repair_of: LLMInvocation | None,
    ) -> ArtifactManifest | None:
        try:
            payload = canonical_json_bytes(
                {
                    "context_bundle_uid_or_null": (
                        None if request.context_bundle is None else str(request.context_bundle.uid)
                    ),
                    "dlp_report_hash_or_null": (
                        None if request.context_bundle is None else request.context_bundle.dlp_report_hash
                    ),
                    "messages_utf8": rendered_messages.decode("utf-8"),
                    "model_route_uid": str(route.uid),
                    "output_schema_hash": request.output_schema.schema_hash,
                    "output_schema_version": request.output_schema.version,
                    "parameters": {
                        "max_output_tokens": parameters.max_output_tokens,
                        "temperature_milli": parameters.temperature_milli,
                    },
                    "prompt_version_uid": str(prompt_version.uid),
                    "repair_of_uid_or_null": None if repair_of is None else str(repair_of.uid),
                    "schema_version": "gateway-request/1.0",
                    "tool_policy_hash": tool_policy.policy_hash,
                    "tool_policy_version": tool_policy.schema_version,
                }
            )
            return self._artifacts.put(
                project_uid=request.run.project.uid,
                artifact_type=ArtifactType.CONTEXT_BUNDLE,
                payload=payload,
            )
        except Exception:
            return None

    def _response_artifact(
        self,
        request: GatewayGenerateRequest,
        response_bytes: bytes | None,
    ) -> ArtifactManifest | None:
        if type(response_bytes) is not bytes:
            return None
        try:
            return self._artifacts.put(
                project_uid=request.run.project.uid,
                artifact_type=ArtifactType.MODEL_RESPONSE,
                payload=response_bytes,
            )
        except Exception:
            return None

    def _parsed_artifact(
        self,
        request: GatewayGenerateRequest,
        parsed_json_bytes: bytes,
    ) -> ArtifactManifest | None:
        try:
            return self._artifacts.put(
                project_uid=request.run.project.uid,
                artifact_type=ArtifactType.MODEL_RESPONSE,
                payload=parsed_json_bytes,
            )
        except Exception:
            return None

    def _create_invocation(
        self,
        *,
        request: GatewayGenerateRequest,
        prompt_version: PromptVersion,
        route: LLMModelRoute,
        role: LLMRole,
        request_group_uid: uuid.UUID,
        invocation_kind: InvocationKind,
        attempt: int,
        repair_of: LLMInvocation | None,
        request_artifact: ArtifactManifest,
        rendered_messages: bytes,
        parameters: GenerationParameters,
        tool_policy: ToolPolicy,
    ) -> LLMInvocation | None:
        try:
            invocation = LLMInvocation(
                uid=parse_uuid7(self._uuid_factory()),
                run=request.run,
                stage=request.stage,
                request_group_uid=request_group_uid,
                invocation_kind=invocation_kind.value,
                attempt=attempt,
                repair_of=repair_of,
                role=role.value,
                prompt_version=prompt_version,
                model_route=route,
                context_bundle=request.context_bundle,
                request_artifact=request_artifact.model_dump(mode="json"),
                request_hash=request_artifact.sha256,
                messages_hash=hashlib.sha256(rendered_messages).hexdigest(),
                output_schema_version=request.output_schema.version,
                output_schema_hash=request.output_schema.schema_hash,
                tool_policy_version=tool_policy.schema_version,
                tool_policy_hash=tool_policy.policy_hash,
                parameter_hash=parameters.hash,
            )
            invocation.save()
            return invocation
        except Exception:
            return None

    def _mark_in_flight(self, invocation: LLMInvocation) -> bool:
        try:
            invocation.status = InvocationStatus.IN_FLIGHT.value
            invocation.dispatch_certainty = DispatchCertainty.NOT_SENT.value
            invocation.started_at = self._now()
            invocation.save(update_fields=("status", "dispatch_certainty", "started_at", "updated_at"))
            return True
        except Exception:
            return False

    def _save_success(
        self,
        invocation: LLMInvocation,
        response: ProviderResponse,
        response_artifact: ArtifactManifest,
        parsed_artifact: ArtifactManifest,
    ) -> bool:
        try:
            self._apply_response_metadata(invocation, response)
            invocation.status = InvocationStatus.SUCCEEDED.value
            invocation.dispatch_certainty = DispatchCertainty.ACCEPTED.value
            invocation.response_artifact = response_artifact.model_dump(mode="json")
            invocation.response_hash = response_artifact.sha256
            invocation.parsed_output_artifact = parsed_artifact.model_dump(mode="json")
            invocation.parsed_output_hash = parsed_artifact.sha256
            invocation.provider_request_id = response.provider_request_id
            invocation.finish_reason = response.finish_reason
            invocation.retry_after_ms = None
            invocation.last_error_code = None
            invocation.last_error_digest = None
            invocation.completed_at = self._now()
            invocation.save(
                update_fields=(
                    "status",
                    "dispatch_certainty",
                    "response_artifact",
                    "response_hash",
                    "parsed_output_artifact",
                    "parsed_output_hash",
                    "provider_request_id",
                    "provider_request_id_hash",
                    "finish_reason",
                    "input_tokens",
                    "output_tokens",
                    "cache_tokens",
                    "reasoning_tokens",
                    "total_tokens",
                    "usage_complete",
                    "cost_microunits",
                    "currency",
                    "cost_complete",
                    "latency_ms",
                    "retry_after_ms",
                    "last_error_code",
                    "last_error_digest",
                    "completed_at",
                    "updated_at",
                )
            )
            return True
        except Exception:
            return False

    def _save_error(
        self,
        invocation: LLMInvocation,
        *,
        status: InvocationStatus,
        error_code: AIErrorCode,
        dispatch_certainty: DispatchCertainty,
        response: ProviderResponse | None = None,
        response_artifact: ArtifactManifest | None = None,
        retry_after_ms: int | None = None,
        exception: BaseException | None = None,
    ) -> bool:
        try:
            if response is not None:
                self._apply_response_metadata(invocation, response)
                invocation.provider_request_id = response.provider_request_id
            if response_artifact is not None:
                invocation.response_artifact = response_artifact.model_dump(mode="json")
                invocation.response_hash = response_artifact.sha256
            invocation.status = status.value
            invocation.dispatch_certainty = dispatch_certainty.value
            invocation.retry_after_ms = clamp_retry_after_ms(retry_after_ms)
            invocation.last_error_code = error_code.value
            invocation.last_error_digest = self._safe_error_digest(error_code, exception)
            invocation.completed_at = self._now()
            invocation.save(
                update_fields=(
                    "status",
                    "dispatch_certainty",
                    "response_artifact",
                    "response_hash",
                    "provider_request_id",
                    "provider_request_id_hash",
                    "input_tokens",
                    "output_tokens",
                    "cache_tokens",
                    "reasoning_tokens",
                    "total_tokens",
                    "usage_complete",
                    "cost_microunits",
                    "currency",
                    "cost_complete",
                    "latency_ms",
                    "retry_after_ms",
                    "last_error_code",
                    "last_error_digest",
                    "completed_at",
                    "updated_at",
                )
            )
            return True
        except Exception:
            return False

    @staticmethod
    def _apply_response_metadata(invocation: LLMInvocation, response: ProviderResponse) -> None:
        invocation.input_tokens = response.input_tokens
        invocation.output_tokens = response.output_tokens
        invocation.cache_tokens = response.cache_tokens
        invocation.reasoning_tokens = response.reasoning_tokens
        invocation.total_tokens = response.total_tokens
        invocation.usage_complete = response.usage_complete
        invocation.cost_microunits = response.cost_microunits
        invocation.currency = response.currency
        invocation.cost_complete = response.cost_complete
        invocation.latency_ms = response.latency_ms

    @staticmethod
    def _safe_retry(error_code: AIErrorCode, dispatch_certainty: DispatchCertainty) -> bool:
        if dispatch_certainty is DispatchCertainty.UNKNOWN:
            return False
        if error_code is AIErrorCode.PROVIDER_CONNECT_FAILED:
            return dispatch_certainty is DispatchCertainty.NOT_SENT
        return error_code in _RETRYABLE_RESPONSE_CODES

    def _retry_delay_ms(self, current: _AttemptOutcome, retry_number: int) -> int:
        if current.retry_after_ms is not None:
            return current.retry_after_ms
        if current.invocation is None:
            return 0
        seed = int(hashlib.sha256(current.invocation.uid.bytes).hexdigest()[:8], 16)
        jitter_basis_points = seed % 2001
        return int(
            math.ceil(
                1000
                * (2 ** (retry_number - 1))
                * (10_000 + jitter_basis_points)
                / 10_000
            )
        )

    def _request_group_uid(self, value: uuid.UUID | str | None) -> uuid.UUID | None:
        try:
            return parse_uuid7(self._uuid_factory() if value is None else value)
        except Exception:
            return None

    def _now(self) -> datetime:
        return utc_now(self._clock())

    @staticmethod
    def _timeout_ms(seconds: object) -> int:
        """Routes validate bounded positive Decimals; adapters receive integer ms only."""

        try:
            milliseconds = int(seconds * 1000)
        except (TypeError, ValueError):
            return 0
        return milliseconds if milliseconds > 0 else 0

    @staticmethod
    def _safe_error_digest(error_code: AIErrorCode, exception: BaseException | None = None) -> str:
        material = f"gateway/{error_code.value}"
        if exception is not None:
            error_type = type(exception)
            material += f"/{error_type.__module__}.{error_type.__qualname__}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    @staticmethod
    def _result_without_invocation(error_code: AIErrorCode) -> GatewayResult:
        return GatewayResult(
            invocation_uid=None,
            invocation_status=None,
            error_code=error_code,
            parsed_output=None,
            normalization_code=None,
            waiting_for_provider=False,
            provider_attempts=0,
        )

    @staticmethod
    def _result_for(
        outcome: _AttemptOutcome,
        *,
        provider_attempts: int,
        error_code: AIErrorCode | None = None,
        waiting_for_provider: bool = False,
    ) -> GatewayResult:
        invocation = outcome.invocation
        if outcome.kind == "success" and outcome.parsed_output is not None:
            return GatewayResult(
                invocation_uid=None if invocation is None else invocation.uid,
                invocation_status=None if invocation is None else invocation.status,
                error_code=None,
                parsed_output=outcome.parsed_output.model,
                normalization_code=outcome.parsed_output.normalization_code,
                waiting_for_provider=False,
                provider_attempts=provider_attempts,
            )
        return GatewayResult(
            invocation_uid=None if invocation is None else invocation.uid,
            invocation_status=None if invocation is None else invocation.status,
            error_code=error_code or outcome.error_code or AIErrorCode.INTERNAL_ERROR,
            parsed_output=None,
            normalization_code=None,
            waiting_for_provider=waiting_for_provider,
            provider_attempts=provider_attempts,
        )


__all__ = [
    "GatewayGenerateRequest",
    "GatewayResult",
    "GenerationParameters",
    "ProviderNeutralGateway",
    "SchemaRepairPlan",
]
