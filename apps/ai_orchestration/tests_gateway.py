"""Focused WP-103 action-6 tests for the local provider-neutral Gateway."""

from __future__ import annotations

import inspect
import hashlib
import math
from datetime import datetime, timedelta, timezone
from unittest import mock

from pydantic import BaseModel, ConfigDict, ValidationError

from apps.ai_orchestration.contracts import (
    AIErrorCode,
    DENY_ALL_TOOL_POLICY,
    DispatchCertainty,
    InvocationKind,
    InvocationStatus,
    LLMRole,
    ProviderName,
)
from apps.ai_orchestration.gateway.artifacts import InMemoryArtifactStore
from apps.ai_orchestration.gateway.base import (
    ProviderCapabilities,
    ProviderOutcome,
    ProviderRequest,
    ProviderResponse,
    ProviderTransportFailure,
)
from apps.ai_orchestration.gateway.fake import DeterministicFakeProvider
from apps.ai_orchestration.gateway.router import (
    GatewayGenerateRequest,
    GenerationParameters,
    ProviderNeutralGateway,
    SchemaRepairPlan,
)
from apps.ai_orchestration.gateway.structured import (
    OutputSchema,
    StructuredOutputError,
    parse_structured_output,
)
from apps.ai_orchestration.models import LLMInvocation
from apps.ai_orchestration.tests_model_records import GovernanceRecordTestCase
from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts.manifest import ArtifactType


class GatewayOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str


class _ArtifactOrderProvider(DeterministicFakeProvider):
    def __init__(self, *, store: InMemoryArtifactStore, **kwargs) -> None:
        super().__init__(**kwargs)
        self._store = store
        self.write_count_at_invoke: int | None = None

    async def invoke(self, request: ProviderRequest) -> ProviderResponse:
        self.write_count_at_invoke = self._store.write_count
        return await super().invoke(request)


class ProviderNeutralGatewayTests(GovernanceRecordTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.current_time = datetime(2026, 7, 21, 6, 30, tzinfo=timezone.utc)
        self.store = InMemoryArtifactStore(clock=self.clock, uuid_factory=generate_uuid7)
        self.schema = OutputSchema.from_model(version="gateway-output/1.0", model=GatewayOutput)
        self.policy = DENY_ALL_TOOL_POLICY
        self.run = self.create_run()
        self.stage = self.create_stage(run=self.run, stage_key="generate", ordinal=1)
        self.prompt = self.create_prompt(
            project=self.project,
            role=LLMRole.TESTCASE_DESIGNER.value,
            output_schema_version=self.schema.version,
            output_schema_hash=self.schema.schema_hash,
            tool_policy_version=self.policy.schema_version,
            tool_policy_hash=self.policy.policy_hash,
        )
        self.route = self.create_route(
            project=self.project,
            role=LLMRole.TESTCASE_DESIGNER.value,
        )
        self.sleeps: list[int] = []

    def clock(self) -> datetime:
        return self.current_time

    async def sleeper(self, delay_ms: int) -> bool:
        self.sleeps.append(delay_ms)
        return False

    def success(
        self,
        payload: bytes = b'{"name":"valid"}',
        **overrides,
    ) -> ProviderResponse:
        values: dict[str, object] = {
            "outcome": ProviderOutcome.SUCCESS,
            "dispatch_certainty": DispatchCertainty.ACCEPTED,
            "response_bytes": payload,
            "finish_reason": "stop",
        }
        values.update(overrides)
        return ProviderResponse(**values)

    def retryable(
        self,
        *,
        error_code: AIErrorCode = AIErrorCode.RATE_LIMITED,
        retry_after_ms: int | None = None,
    ) -> ProviderResponse:
        return ProviderResponse(
            outcome=ProviderOutcome.RETRYABLE_ERROR,
            dispatch_certainty=DispatchCertainty.ACCEPTED,
            error_code=error_code,
            retry_after_ms=retry_after_ms,
        )

    def permanent(self, error_code: AIErrorCode) -> ProviderResponse:
        return ProviderResponse(
            outcome=ProviderOutcome.PERMANENT_ERROR,
            dispatch_certainty=DispatchCertainty.ACCEPTED,
            error_code=error_code,
        )

    def unknown(self) -> ProviderResponse:
        return ProviderResponse(
            outcome=ProviderOutcome.UNKNOWN_OUTCOME,
            dispatch_certainty=DispatchCertainty.UNKNOWN,
        )

    def gateway(
        self,
        *providers: DeterministicFakeProvider,
    ) -> ProviderNeutralGateway:
        return ProviderNeutralGateway(
            providers={provider.provider: provider for provider in providers},
            artifacts=self.store,
            clock=self.clock,
            sleep=self.sleeper,
            uuid_factory=generate_uuid7,
        )

    def request(self, **overrides) -> GatewayGenerateRequest:
        values: dict[str, object] = {
            "run": self.run,
            "stage": self.stage,
            "prompt_version": self.prompt,
            "model_route": self.route,
            "role": LLMRole.TESTCASE_DESIGNER,
            "rendered_messages": b'{"messages":["local test"]}',
            "output_schema": self.schema,
            "parameters": GenerationParameters(temperature_milli=200, max_output_tokens=128),
            "estimated_input_tokens": 32,
            "deadline_at": self.current_time + timedelta(hours=1),
            "tool_policy": self.policy,
        }
        values.update(overrides)
        return GatewayGenerateRequest(**values)

    def test_request_is_persisted_before_provider_and_success_has_complete_result_records(self):
        provider = _ArtifactOrderProvider(
            store=self.store,
            provider=ProviderName.INTERNAL_GPT,
            responses=[
                self.success(
                    provider_request_id="request-safe-1",
                    input_tokens=11,
                    output_tokens=7,
                    total_tokens=18,
                    usage_complete=True,
                    cost_microunits=9,
                    currency="cny",
                    cost_complete=True,
                    latency_ms=4,
                )
            ],
        )

        result = self.gateway(provider).generate(self.request())

        self.assertIsInstance(result.parsed_output, GatewayOutput)
        self.assertEqual(provider.write_count_at_invoke, 1)
        self.assertEqual(self.store.write_order[0].artifact_type, ArtifactType.CONTEXT_BUNDLE)
        invocation = LLMInvocation.objects.get(pk=result.invocation_uid)
        self.assertEqual(invocation.status, InvocationStatus.SUCCEEDED.value)
        self.assertEqual(invocation.dispatch_certainty, DispatchCertainty.ACCEPTED.value)
        self.assertIsNotNone(invocation.response_artifact)
        self.assertIsNotNone(invocation.response_hash)
        self.assertIsNotNone(invocation.parsed_output_artifact)
        self.assertIsNotNone(invocation.parsed_output_hash)
        self.assertEqual(invocation.finish_reason, "stop")
        self.assertIsNotNone(invocation.completed_at)
        self.assertEqual(invocation.input_tokens, 11)
        self.assertEqual(invocation.cost_microunits, 9)

    def test_provider_values_are_sdk_free_and_socket_guard_observes_zero_calls(self):
        provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.success()],
        )
        # ``async_to_sync`` owns a local event-loop wakeup socket.  Guard the
        # outbound connection entry point instead, so this proves the Gateway
        # opens no provider connection without breaking asyncio internals.
        with mock.patch(
            "socket.create_connection",
            side_effect=AssertionError("outbound connection must not be used"),
        ):
            result = self.gateway(provider).generate(self.request())

        self.assertIsNone(result.error_code)
        outbound = provider.requests[0]
        self.assertIsInstance(outbound, ProviderRequest)
        self.assertNotIn("headers", ProviderRequest.model_fields)
        self.assertNotIn("credential", ProviderRequest.model_fields)
        self.assertNotIn("sdk_client", ProviderRequest.model_fields)
        self.assertGreater(outbound.connect_timeout_ms, 0)
        self.assertGreater(outbound.write_timeout_ms, 0)
        self.assertGreater(outbound.read_timeout_ms, 0)
        self.assertGreater(outbound.pool_timeout_ms, 0)
        source = "\n".join(
            (
                inspect.getsource(__import__("apps.ai_orchestration.gateway.base", fromlist=["*"])),
                inspect.getsource(__import__("apps.ai_orchestration.gateway.router", fromlist=["*"])),
            )
        )
        self.assertNotIn("import socket", source)
        self.assertNotIn("import httpx", source)
        self.assertNotIn("import requests", source)

    def test_bom_and_one_complete_json_fence_are_the_only_successful_normalizations(self):
        cases = (
            (b'\xef\xbb\xbf{"name":"valid"}', "utf8_bom_removed"),
            (b"```json\n{\"name\":\"valid\"}\n```", "json_fence_removed"),
        )
        for payload, normalization in cases:
            with self.subTest(normalization=normalization):
                provider = DeterministicFakeProvider(
                    provider=ProviderName.INTERNAL_GPT,
                    responses=[self.success(payload)],
                )
                result = self.gateway(provider).generate(self.request())
                self.assertIsNone(result.error_code)
                self.assertEqual(result.normalization_code, normalization)

        double_normalized = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.success(b'\xef\xbb\xbf```json\n{\"name\":\"valid\"}\n```')],
        )
        rejected = self.gateway(double_normalized).generate(self.request())
        self.assertEqual(rejected.error_code, AIErrorCode.SCHEMA_INVALID)

    def test_response_size_limit_is_checked_before_json_or_schema_processing(self):
        with self.assertRaises(StructuredOutputError) as caught:
            parse_structured_output(
                response_bytes=b"x" * 33,
                output_schema=self.schema,
                max_bytes=32,
            )
        self.assertEqual(caught.exception.code, "response_too_large")

    def test_empty_truncated_multiple_substring_extra_duplicate_and_domain_invalid_outputs_are_rejected(self):
        cases = (
            (b"", None),
            (b'{"name":', None),
            (b'{"name":"valid"}{"name":"second"}', None),
            (b'before {"name":"valid"}', None),
            (b'{"name":"valid"} after', None),
            (b'\xc2\xa0{"name":"valid"}', None),
            (b'{"name":"valid","extra":"x"}', None),
            (b'{"name":"valid","name":"duplicate"}', None),
            (b'{"name":"outside-domain"}', self._domain_validator),
        )
        for payload, validator in cases:
            with self.subTest(payload_kind=len(payload), domain=validator is not None):
                provider = DeterministicFakeProvider(
                    provider=ProviderName.INTERNAL_GPT,
                    responses=[self.success(payload)],
                )
                result = self.gateway(provider).generate(self.request(domain_validator=validator))
                self.assertEqual(result.error_code, AIErrorCode.SCHEMA_INVALID)
                invocation = LLMInvocation.objects.get(pk=result.invocation_uid)
                self.assertEqual(invocation.status, InvocationStatus.PERMANENT_ERROR.value)
                self.assertEqual(invocation.last_error_code, AIErrorCode.SCHEMA_INVALID.value)
                self.assertIsNotNone(invocation.response_artifact)
                self.assertIsNone(invocation.parsed_output_artifact)

    @staticmethod
    def _domain_validator(value: BaseModel) -> None:
        if getattr(value, "name", None) != "valid":
            raise ValueError("domain predicate failed")

    def test_schema_repair_is_exactly_once_and_never_contains_invalid_value(self):
        repair_prompt = self.create_prompt(
            project=self.project,
            role=LLMRole.SCHEMA_REPAIR.value,
            output_schema_version=self.schema.version,
            output_schema_hash=self.schema.schema_hash,
            tool_policy_version=self.policy.schema_version,
            tool_policy_hash=self.policy.policy_hash,
        )
        repair_route = self.create_route(project=self.project, role=LLMRole.SCHEMA_REPAIR.value)
        invalid_value = "not-a-string-value"
        provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[
                self.success(("{\"name\":123,\"marker\":\"" + invalid_value + "\"}").encode()),
                self.success(b'{"name":"valid"}'),
            ],
        )

        result = self.gateway(provider).generate(
            self.request(schema_repair=SchemaRepairPlan(repair_prompt, repair_route))
        )

        self.assertIsNone(result.error_code)
        self.assertEqual(len(provider.requests), 2)
        primary, repair = LLMInvocation.objects.order_by("created_at")
        self.assertEqual(primary.invocation_kind, InvocationKind.PRIMARY.value)
        self.assertEqual(repair.invocation_kind, InvocationKind.SCHEMA_REPAIR.value)
        self.assertEqual(repair.repair_of_id, primary.uid)
        self.assertEqual(repair.request_group_uid, primary.request_group_uid)
        self.assertEqual(provider.requests[1].temperature_milli, 0)
        self.assertEqual(provider.requests[1].tool_policy_hash, DENY_ALL_TOOL_POLICY.policy_hash)
        repair_artifact_bytes = self.store.bytes_for(repair.request_artifact)
        self.assertNotIn(invalid_value.encode(), repair_artifact_bytes)
        self.assertNotIn(b"123", repair_artifact_bytes)

    def test_second_schema_repair_failure_stops_without_a_third_provider_call(self):
        repair_prompt = self.create_prompt(
            project=self.project,
            role=LLMRole.SCHEMA_REPAIR.value,
            output_schema_version=self.schema.version,
            output_schema_hash=self.schema.schema_hash,
            tool_policy_version=self.policy.schema_version,
            tool_policy_hash=self.policy.policy_hash,
        )
        repair_route = self.create_route(project=self.project, role=LLMRole.SCHEMA_REPAIR.value)
        provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.success(b'{"name":123}'), self.success(b'{"name":456}')],
        )

        result = self.gateway(provider).generate(
            self.request(schema_repair=SchemaRepairPlan(repair_prompt, repair_route))
        )

        self.assertEqual(result.error_code, AIErrorCode.SCHEMA_REPAIR_FAILED)
        self.assertEqual(len(provider.requests), 2)
        repair = LLMInvocation.objects.get(pk=result.invocation_uid)
        self.assertEqual(repair.invocation_kind, InvocationKind.SCHEMA_REPAIR.value)
        self.assertEqual(repair.last_error_code, AIErrorCode.SCHEMA_REPAIR_FAILED.value)

    def test_connect_not_sent_and_rate_limit_are_safely_retried_with_deterministic_backoff_and_clamp(self):
        connect_provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[
                ProviderTransportFailure(
                    error_code=AIErrorCode.PROVIDER_CONNECT_FAILED,
                    dispatch_certainty=DispatchCertainty.NOT_SENT,
                ),
                self.success(),
            ],
        )
        connect_result = self.gateway(connect_provider).generate(self.request())
        self.assertIsNone(connect_result.error_code)
        self.assertEqual(len(connect_provider.requests), 2)
        records = list(LLMInvocation.objects.order_by("created_at"))
        seed = int(hashlib.sha256(records[0].uid.bytes).hexdigest()[:8], 16)
        expected_delay = math.ceil(1000 * (10_000 + (seed % 2001)) / 10_000)
        self.assertEqual(self.sleeps, [expected_delay])
        self.assertEqual([record.invocation_kind for record in records], ["primary", "retry"])
        self.assertEqual(records[1].attempt, 1)

        self.sleeps.clear()
        rate_provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.retryable(retry_after_ms=500_000), self.success()],
        )
        rate_result = self.gateway(rate_provider).generate(self.request())
        self.assertIsNone(rate_result.error_code)
        self.assertEqual(self.sleeps, [120_000])
        first_rate_record = LLMInvocation.objects.filter(request_group_uid__isnull=False).order_by("created_at")[2]
        self.assertEqual(first_rate_record.retry_after_ms, 120_000)

    def test_deadline_prevents_sleep_and_second_dispatch(self):
        provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.retryable(), self.success()],
        )

        result = self.gateway(provider).generate(
            self.request(deadline_at=self.current_time + timedelta(milliseconds=10))
        )

        self.assertEqual(result.error_code, AIErrorCode.BUDGET_EXCEEDED)
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(self.sleeps, [])

    def test_auth_invalid_content_tool_and_schema_failures_never_retry_or_fallback(self):
        cases = (
            (self.permanent(AIErrorCode.PERMISSION_DENIED), AIErrorCode.PERMISSION_DENIED),
            (self.permanent(AIErrorCode.INVALID_REQUEST), AIErrorCode.INVALID_REQUEST),
            (self.permanent(AIErrorCode.CONTENT_REJECTED), AIErrorCode.CONTENT_REJECTED),
            (self.success(tool_call_detected=True), AIErrorCode.TOOL_POLICY_VIOLATION),
            (self.success(b'{"name":123}'), AIErrorCode.SCHEMA_INVALID),
        )
        for response, expected_code in cases:
            with self.subTest(expected_code=expected_code.value):
                fallback = self.create_route(project=self.project, role=LLMRole.TESTCASE_DESIGNER.value)
                primary = self.create_route(
                    project=self.project,
                    role=LLMRole.TESTCASE_DESIGNER.value,
                    fallback_route=fallback,
                )
                provider = DeterministicFakeProvider(
                    provider=ProviderName.INTERNAL_GPT,
                    responses=[response, self.success()],
                )
                result = self.gateway(provider).generate(self.request(model_route=primary))
                self.assertEqual(result.error_code, expected_code)
                self.assertEqual(len(provider.requests), 1)
                self.assertEqual(result.provider_attempts, 1)

    def test_only_explicit_compatible_single_hop_fallback_creates_one_fallback_record(self):
        fallback = self.create_route(
            project=self.project,
            role=LLMRole.TESTCASE_DESIGNER.value,
            provider=ProviderName.ANTHROPIC.value,
        )
        primary = self.create_route(
            project=self.project,
            role=LLMRole.TESTCASE_DESIGNER.value,
            fallback_route=fallback,
        )
        primary_provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.retryable(), self.retryable(), self.retryable()],
        )
        fallback_provider = DeterministicFakeProvider(
            provider=ProviderName.ANTHROPIC,
            responses=[self.success()],
        )

        result = self.gateway(primary_provider, fallback_provider).generate(
            self.request(model_route=primary)
        )

        self.assertIsNone(result.error_code)
        self.assertEqual(result.provider_attempts, 4)
        self.assertEqual(len(primary_provider.requests), 3)
        self.assertEqual(len(fallback_provider.requests), 1)
        records = list(LLMInvocation.objects.order_by("created_at"))
        self.assertEqual(
            [record.invocation_kind for record in records],
            ["primary", "retry", "retry", "fallback"],
        )
        self.assertEqual(len({record.request_group_uid for record in records}), 1)

    def test_unknown_outcome_reuses_lookup_result_or_waits_without_second_invoke(self):
        resolved_provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.unknown()],
            lookup_results=[self.success()],
        )
        resolved = self.gateway(resolved_provider).generate(self.request())
        self.assertIsNone(resolved.error_code)
        self.assertEqual(len(resolved_provider.requests), 1)
        self.assertEqual(len(resolved_provider.lookups), 1)
        self.assertEqual(LLMInvocation.objects.count(), 1)
        self.assertEqual(LLMInvocation.objects.get().status, InvocationStatus.SUCCEEDED.value)

        unresolved_provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.unknown()],
            lookup_results=[None],
        )
        unresolved = self.gateway(unresolved_provider).generate(self.request())
        self.assertTrue(unresolved.waiting_for_provider)
        self.assertEqual(unresolved.error_code, AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN)
        self.assertEqual(len(unresolved_provider.requests), 1)
        self.assertEqual(len(unresolved_provider.lookups), 1)

        unsupported_route = self.create_route(
            project=self.project,
            role=LLMRole.TESTCASE_DESIGNER.value,
            supports_result_lookup=False,
        )
        unsupported_provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.unknown()],
            capabilities=ProviderCapabilities(
                provider=ProviderName.INTERNAL_GPT,
                supports_idempotency=True,
                supports_result_lookup=False,
                supports_structured_output=True,
            ),
        )
        unsupported = self.gateway(unsupported_provider).generate(
            self.request(model_route=unsupported_route)
        )
        self.assertTrue(unsupported.waiting_for_provider)
        self.assertEqual(len(unsupported_provider.requests), 1)
        self.assertEqual(len(unsupported_provider.lookups), 0)

    def test_error_bodies_headers_and_exception_text_have_no_persistence_or_result_path(self):
        marker = "synthetic-provider-error-marker"
        provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[RuntimeError(marker)],
        )
        with self.assertRaises(ValidationError):
            ProviderResponse(
                outcome=ProviderOutcome.PERMANENT_ERROR,
                dispatch_certainty=DispatchCertainty.ACCEPTED,
                error_code=AIErrorCode.INTERNAL_ERROR,
                error_body=marker,
            )

        result = self.gateway(provider).generate(self.request())

        record = LLMInvocation.objects.get(pk=result.invocation_uid)
        persisted = "|".join(str(getattr(record, field.attname)) for field in record._meta.fields)
        self.assertNotIn(marker, persisted)
        self.assertNotIn(marker, repr(result))
        self.assertIsNone(record.response_artifact)
        for manifest in self.store.write_order:
            self.assertNotIn(marker.encode(), self.store.bytes_for(manifest))

    def test_missing_usage_cost_remain_null_and_unsafe_provider_id_is_hash_only(self):
        provider = DeterministicFakeProvider(
            provider=ProviderName.INTERNAL_GPT,
            responses=[self.success(provider_request_id="unsafe/request\nidentifier")],
        )

        result = self.gateway(provider).generate(self.request())

        record = LLMInvocation.objects.get(pk=result.invocation_uid)
        self.assertIsNone(record.provider_request_id)
        self.assertIsNotNone(record.provider_request_id_hash)
        self.assertEqual(len(record.provider_request_id_hash), 64)
        self.assertIsNone(record.input_tokens)
        self.assertIsNone(record.output_tokens)
        self.assertIsNone(record.total_tokens)
        self.assertFalse(record.usage_complete)
        self.assertIsNone(record.cost_microunits)
        self.assertIsNone(record.currency)
        self.assertFalse(record.cost_complete)


if __name__ == "__main__":
    import unittest

    unittest.main()
