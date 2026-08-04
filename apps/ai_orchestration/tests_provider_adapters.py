"""WP-103 action-7 cassette and zero-network provider adapter contracts."""

from __future__ import annotations

import asyncio
import inspect
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx
import openai
from asgiref.sync import async_to_sync
from django.conf import settings
from django.test import SimpleTestCase
from pydantic import BaseModel, ConfigDict

from apps.ai_orchestration.contracts import (
    AIErrorCode,
    DispatchCertainty,
    ProviderName,
    canonical_json_bytes,
)
from apps.ai_orchestration.gateway import (
    AnthropicAdapter,
    InternalGPTAdapter,
    TrustedProviderEndpoint,
    build_provider_registry,
)
from apps.ai_orchestration.gateway.base import (
    ProviderDiagnosticCode,
    ProviderLookup,
    ProviderOutcome,
    ProviderRequest,
    ProviderTransportFailure,
)
from apps.ai_orchestration.gateway.structured import OutputSchema
from apps.core.identifiers import generate_uuid7


CASSETTE_ROOT = Path(__file__).with_name("test_cassettes")


class AdapterOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str


class _CredentialValue:
    __slots__ = ("_value",)

    def __init__(self) -> None:
        self._value = "fixture-credential"

    def consume(self) -> str:
        return self._value

    def __str__(self) -> str:
        return "[REDACTED]"

    __repr__ = __str__


class _CredentialSource:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> _CredentialValue:
        self.calls += 1
        return _CredentialValue()


class _CreateEndpoint:
    def __init__(self, client: "_CassetteClient") -> None:
        self.client = client

    async def create(self, **kwargs):
        self.client.create_calls.append(kwargs)
        if self.client.failure is not None:
            raise self.client.failure
        return self.client.response


class _CassetteClient:
    def __init__(self, *, response=None, failure: BaseException | None = None) -> None:
        self.response = response
        self.failure = failure
        self.create_calls: list[dict[str, object]] = []
        self.closed = False
        self.chat = SimpleNamespace(completions=_CreateEndpoint(self))
        self.messages = _CreateEndpoint(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.closed = True


class _ClientFactory:
    def __init__(self, *, response=None, failure: BaseException | None = None) -> None:
        self.response = response
        self.failure = failure
        self.kwargs: list[dict[str, object]] = []
        self.clients: list[_CassetteClient] = []

    def __call__(self, **kwargs) -> _CassetteClient:
        self.kwargs.append(kwargs)
        client = _CassetteClient(response=self.response, failure=self.failure)
        self.clients.append(client)
        return client


class _Monotonic:
    def __init__(self) -> None:
        self.values = iter((10.0, 10.012))

    def __call__(self) -> float:
        return next(self.values)


class ProviderAdapterContractTests(SimpleTestCase):
    databases = set()

    @staticmethod
    def cassette(name: str) -> dict[str, object]:
        return json.loads((CASSETTE_ROOT / name).read_text(encoding="utf-8"))

    @staticmethod
    def endpoint(provider: ProviderName) -> TrustedProviderEndpoint:
        return TrustedProviderEndpoint(
            provider=provider,
            base_url="https://gateway.invalid/v1",
            allowed_host="gateway.invalid",
        )

    @staticmethod
    def request(provider: ProviderName, cassette: dict[str, object]) -> ProviderRequest:
        request = cassette["request"]
        assert isinstance(request, dict)
        schema = OutputSchema.from_model(version="adapter-output/1.0", model=AdapterOutput)
        messages = canonical_json_bytes({"messages": request["messages"]})
        return ProviderRequest(
            provider=provider,
            invocation_uid=generate_uuid7(),
            request_group_uid=generate_uuid7(),
            idempotency_key="a" * 64,
            model_id=request["model"],
            messages=messages,
            messages_hash=__import__("hashlib").sha256(messages).hexdigest(),
            output_schema_version=schema.version,
            output_schema_hash=schema.schema_hash,
            output_schema_json=schema.schema_json,
            tool_policy_hash="b" * 64,
            temperature_milli=request["temperature_milli"],
            max_output_tokens=request["max_output_tokens"],
            connect_timeout_ms=5000,
            write_timeout_ms=30000,
            read_timeout_ms=120000,
            pool_timeout_ms=5000,
            deadline_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
        )

    @staticmethod
    def internal_response(cassette: dict[str, object]):
        response = cassette["response"]
        assert isinstance(response, dict)
        usage = response["usage"]
        assert isinstance(usage, dict)
        return SimpleNamespace(
            _request_id=response["request_id"],
            id="completion_fixture_001",
            choices=[
                SimpleNamespace(
                    finish_reason=response["finish_reason"],
                    message=SimpleNamespace(content=response["content"], tool_calls=None),
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=usage["input_tokens"],
                completion_tokens=usage["output_tokens"],
                total_tokens=usage["total_tokens"],
                prompt_tokens_details=SimpleNamespace(cached_tokens=usage["cache_tokens"]),
                completion_tokens_details=SimpleNamespace(reasoning_tokens=usage["reasoning_tokens"]),
            ),
        )

    @staticmethod
    def anthropic_response(cassette: dict[str, object]):
        response = cassette["response"]
        assert isinstance(response, dict)
        usage = response["usage"]
        assert isinstance(usage, dict)
        return SimpleNamespace(
            _request_id=response["request_id"],
            id="message_fixture_001",
            stop_reason=response["stop_reason"],
            content=[SimpleNamespace(type="text", text=response["content"])],
            usage=SimpleNamespace(**usage),
        )

    def test_cassettes_are_synthetic_sanitized_and_contain_no_auth_material(self):
        forbidden = {"authorization", "cookie", "api_key", "secret", "credential", "headers"}
        for name, provider in (
            ("internal_gpt_success.json", "internal_gpt"),
            ("anthropic_success.json", "anthropic"),
        ):
            with self.subTest(name=name):
                cassette = self.cassette(name)
                self.assertEqual(cassette["schema_version"], "testhub.llm-provider-cassette/1.0")
                self.assertIs(cassette["synthetic"], True)
                self.assertIs(cassette["sanitized"], True)
                self.assertEqual(cassette["provider"], provider)
                keys: set[str] = set()

                def collect(value: object) -> None:
                    if isinstance(value, dict):
                        for key, item in value.items():
                            keys.add(key.lower())
                            collect(item)
                    elif isinstance(value, list):
                        for item in value:
                            collect(item)

                collect(cassette)
                self.assertTrue(keys.isdisjoint(forbidden))

    def test_provider_sdk_transport_loggers_cannot_emit_raw_metadata(self):
        for logger_name in ("httpx", "openai", "anthropic"):
            with self.subTest(logger=logger_name):
                config = settings.LOGGING["loggers"][logger_name]
                self.assertEqual(config["handlers"], [])
                self.assertEqual(config["level"], "CRITICAL")
                self.assertIs(config["propagate"], False)

    def test_internal_gpt_cassette_uses_scoped_client_no_sdk_retry_and_no_socket(self):
        cassette = self.cassette("internal_gpt_success.json")
        credential_source = _CredentialSource()
        factory = _ClientFactory(response=self.internal_response(cassette))
        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=credential_source,
            client_factory=factory,
            monotonic=_Monotonic(),
        )
        request = self.request(ProviderName.INTERNAL_GPT, cassette)
        with mock.patch.object(
            socket,
            "create_connection",
            side_effect=AssertionError("provider cassette must not open a socket"),
        ):
            result = async_to_sync(adapter.invoke)(request)

        self.assertEqual(credential_source.calls, 1)
        self.assertEqual(factory.kwargs[0]["base_url"], "https://gateway.invalid/v1")
        self.assertEqual(factory.kwargs[0]["max_retries"], 0)
        self.assertIsInstance(factory.kwargs[0]["timeout"], httpx.Timeout)
        self.assertTrue(factory.clients[0].closed)
        outbound = factory.clients[0].create_calls[0]
        self.assertEqual(outbound["extra_headers"], {"Idempotency-Key": "a" * 64})
        self.assertEqual(outbound["response_format"]["type"], "json_schema")
        self.assertEqual(result.outcome, ProviderOutcome.SUCCESS)
        self.assertEqual(result.response_bytes, b'{"name":"cassette"}')
        self.assertEqual(result.provider_request_id, "req_fixture_internal_001")
        self.assertEqual(result.total_tokens, 16)
        self.assertEqual(result.cache_tokens, 2)
        self.assertEqual(result.reasoning_tokens, 1)
        self.assertEqual(result.latency_ms, 12)

    def test_adapter_resolves_sync_credential_source_outside_async_event_loop(self):
        cassette = self.cassette("internal_gpt_success.json")
        calls = []

        def database_style_source():
            calls.append("called")
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return _CredentialValue()
            raise AssertionError("sync credential source ran inside the async event loop")

        factory = _ClientFactory(response=self.internal_response(cassette))
        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=database_style_source,
            client_factory=factory,
            monotonic=_Monotonic(),
        )

        result = async_to_sync(adapter.invoke)(
            self.request(ProviderName.INTERNAL_GPT, cassette)
        )

        self.assertEqual(calls, ["called"])
        self.assertEqual(result.outcome, ProviderOutcome.SUCCESS)

    def test_internal_gpt_unknown_diagnostics_are_fixed_and_input_free(self):
        cassette = self.cassette("internal_gpt_success.json")

        cases = (
            (
                _ClientFactory(failure=RuntimeError("fixture provider body")),
                ProviderDiagnosticCode.SDK_INVOKE_FAILED_AFTER_DISPATCH,
            ),
            (
                _ClientFactory(response=SimpleNamespace(choices=[])),
                ProviderDiagnosticCode.RESPONSE_CHOICES_INVALID,
            ),
            (
                _ClientFactory(response=SimpleNamespace(choices=[SimpleNamespace(message=None)])),
                ProviderDiagnosticCode.RESPONSE_MESSAGE_INVALID,
            ),
            (
                _ClientFactory(
                    response=SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content=object(), tool_calls=None))]
                    )
                ),
                ProviderDiagnosticCode.RESPONSE_CONTENT_INVALID,
            ),
        )
        for factory, expected in cases:
            with self.subTest(expected=expected):
                adapter = InternalGPTAdapter(
                    endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
                    credential_source=_CredentialSource(),
                    client_factory=factory,
                )
                with self.assertRaises(ProviderTransportFailure) as caught:
                    async_to_sync(adapter.invoke)(self.request(ProviderName.INTERNAL_GPT, cassette))
                self.assertEqual(caught.exception.error_code, AIErrorCode.INTERNAL_ERROR)
                self.assertEqual(caught.exception.dispatch_certainty, DispatchCertainty.UNKNOWN)
                self.assertEqual(caught.exception.diagnostic_code, expected)
                self.assertEqual(str(caught.exception), AIErrorCode.INTERNAL_ERROR.value)
                self.assertNotIn("fixture provider body", repr(caught.exception))

        response = self.internal_response(cassette)
        response._request_id = "x" * 4097
        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=_CredentialSource(),
            client_factory=_ClientFactory(response=response),
        )
        with self.assertRaises(ProviderTransportFailure) as caught:
            async_to_sync(adapter.invoke)(self.request(ProviderName.INTERNAL_GPT, cassette))
        self.assertEqual(caught.exception.diagnostic_code, ProviderDiagnosticCode.RESPONSE_CONTRACT_INVALID)
        self.assertEqual(str(caught.exception), AIErrorCode.INTERNAL_ERROR.value)
        router_source = inspect.getsource(
            __import__("apps.ai_orchestration.gateway.router", fromlist=["*"])
        )
        self.assertNotIn("diagnostic_code", router_source)

    def test_anthropic_sdk_unknown_diagnostic_is_fixed_and_input_free(self):
        cassette = self.cassette("anthropic_success.json")
        adapter = AnthropicAdapter(
            endpoint=self.endpoint(ProviderName.ANTHROPIC),
            credential_source=_CredentialSource(),
            client_factory=_ClientFactory(failure=RuntimeError("fixture provider body")),
        )
        with self.assertRaises(ProviderTransportFailure) as caught:
            async_to_sync(adapter.invoke)(self.request(ProviderName.ANTHROPIC, cassette))
        self.assertEqual(caught.exception.error_code, AIErrorCode.INTERNAL_ERROR)
        self.assertEqual(caught.exception.dispatch_certainty, DispatchCertainty.UNKNOWN)
        self.assertEqual(
            caught.exception.diagnostic_code,
            ProviderDiagnosticCode.SDK_INVOKE_FAILED_AFTER_DISPATCH,
        )
        self.assertEqual(str(caught.exception), AIErrorCode.INTERNAL_ERROR.value)
        self.assertNotIn("fixture provider body", repr(caught.exception))

    def test_internal_gpt_rejects_invalid_messages_before_resolving_credential(self):
        cassette = self.cassette("internal_gpt_success.json")
        credential_source = _CredentialSource()
        factory = _ClientFactory(response=self.internal_response(cassette))
        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=credential_source,
            client_factory=factory,
        )
        valid = self.request(ProviderName.INTERNAL_GPT, cassette)
        invalid = valid.model_copy(
            update={
                "messages": b'{"messages":[{"role":"tool","content":"local"}]}',
                "messages_hash": __import__("hashlib").sha256(
                    b'{"messages":[{"role":"tool","content":"local"}]}'
                ).hexdigest(),
            }
        )
        with self.assertRaises(ProviderTransportFailure) as caught:
            async_to_sync(adapter.invoke)(invalid)
        self.assertEqual(caught.exception.error_code, AIErrorCode.INVALID_REQUEST)
        self.assertEqual(caught.exception.dispatch_certainty, DispatchCertainty.NOT_SENT)
        self.assertEqual(credential_source.calls, 0)
        self.assertEqual(factory.clients, [])

    def test_credential_failure_is_input_free_and_never_constructs_a_client(self):
        cassette = self.cassette("internal_gpt_success.json")
        factory = _ClientFactory(response=self.internal_response(cassette))

        def unavailable():
            raise RuntimeError("fixture value must not escape")

        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=unavailable,
            client_factory=factory,
        )
        with self.assertRaises(ProviderTransportFailure) as caught:
            async_to_sync(adapter.invoke)(self.request(ProviderName.INTERNAL_GPT, cassette))
        self.assertEqual(caught.exception.error_code, AIErrorCode.CREDENTIAL_UNAVAILABLE)
        self.assertEqual(caught.exception.dispatch_certainty, DispatchCertainty.NOT_SENT)
        self.assertNotIn("fixture value", str(caught.exception))
        self.assertEqual(factory.clients, [])

    def test_internal_gpt_status_timeout_and_connect_errors_are_safe_and_classified(self):
        cassette = self.cassette("internal_gpt_success.json")
        request = httpx.Request("POST", "https://gateway.invalid/v1/chat/completions")
        status_response = httpx.Response(429, request=request, headers={"Retry-After": "999"})
        rate_limit = openai.APIStatusError("provider body omitted", response=status_response, body={})
        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=_CredentialSource(),
            client_factory=_ClientFactory(failure=rate_limit),
        )
        result = async_to_sync(adapter.invoke)(self.request(ProviderName.INTERNAL_GPT, cassette))
        self.assertEqual(result.outcome, ProviderOutcome.RETRYABLE_ERROR)
        self.assertEqual(result.error_code, AIErrorCode.RATE_LIMITED)
        self.assertEqual(result.retry_after_ms, 120000)
        self.assertNotIn("provider body omitted", str(result))

        connect_failure = openai.APIConnectionError(request=request)
        connect_failure.__cause__ = httpx.ConnectError("fixture connect", request=request)
        for failure, code, certainty in (
            (
                openai.APITimeoutError(request),
                AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
                DispatchCertainty.UNKNOWN,
            ),
            (
                connect_failure,
                AIErrorCode.PROVIDER_CONNECT_FAILED,
                DispatchCertainty.NOT_SENT,
            ),
            (
                openai.APIConnectionError(request=request),
                AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
                DispatchCertainty.UNKNOWN,
            ),
        ):
            with self.subTest(code=code):
                failing = InternalGPTAdapter(
                    endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
                    credential_source=_CredentialSource(),
                    client_factory=_ClientFactory(failure=failure),
                )
                with self.assertRaises(ProviderTransportFailure) as caught:
                    async_to_sync(failing.invoke)(self.request(ProviderName.INTERNAL_GPT, cassette))
                self.assertEqual(caught.exception.error_code, code)
                self.assertEqual(caught.exception.dispatch_certainty, certainty)

    def test_internal_gpt_tool_call_is_data_only_and_lookup_never_calls_transport(self):
        cassette = self.cassette("internal_gpt_success.json")
        response = self.internal_response(cassette)
        response.choices[0].message.content = None
        response.choices[0].message.tool_calls = [SimpleNamespace(id="tool_fixture")]
        factory = _ClientFactory(response=response)
        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=_CredentialSource(),
            client_factory=factory,
        )
        result = async_to_sync(adapter.invoke)(self.request(ProviderName.INTERNAL_GPT, cassette))
        self.assertIs(result.tool_call_detected, True)
        self.assertEqual(result.finish_reason, "tool_call")
        self.assertEqual(result.response_bytes, b"")
        lookup = ProviderLookup(
            provider=ProviderName.INTERNAL_GPT,
            invocation_uid=generate_uuid7(),
            idempotency_key="a" * 64,
        )
        self.assertIsNone(async_to_sync(adapter.lookup_result)(lookup))
        self.assertEqual(len(factory.clients), 1)

    def test_anthropic_cassette_is_explicit_opt_in_and_uses_no_native_schema_claim(self):
        cassette = self.cassette("anthropic_success.json")
        factory = _ClientFactory(response=self.anthropic_response(cassette))
        adapter = AnthropicAdapter(
            endpoint=self.endpoint(ProviderName.ANTHROPIC),
            credential_source=_CredentialSource(),
            client_factory=factory,
            monotonic=_Monotonic(),
        )
        with mock.patch.object(
            socket,
            "create_connection",
            side_effect=AssertionError("provider cassette must not open a socket"),
        ):
            result = async_to_sync(adapter.invoke)(self.request(ProviderName.ANTHROPIC, cassette))

        self.assertFalse(adapter.capabilities.supports_structured_output)
        self.assertFalse(adapter.capabilities.supports_result_lookup)
        self.assertEqual(factory.kwargs[0]["max_retries"], 0)
        self.assertTrue(factory.clients[0].closed)
        outbound = factory.clients[0].create_calls[0]
        self.assertNotIn("response_format", outbound)
        self.assertIn("JSON Schema", outbound["system"])
        self.assertEqual(outbound["messages"], [{"role": "user", "content": "Produce the local cassette value."}])
        self.assertEqual(result.response_bytes, b'{"name":"cassette"}')
        self.assertEqual(result.provider_request_id, "msg_fixture_anthropic_001")
        self.assertEqual(result.input_tokens, 13)
        self.assertEqual(result.output_tokens, 5)
        self.assertEqual(result.cache_tokens, 5)
        self.assertEqual(result.total_tokens, 18)

    def test_anthropic_error_is_safe_and_does_not_register_or_fallback(self):
        cassette = self.cassette("anthropic_success.json")
        request = httpx.Request("POST", "https://gateway.invalid/v1/messages")
        status_response = httpx.Response(403, request=request)
        failure = anthropic.APIStatusError("provider body omitted", response=status_response, body={})
        factory = _ClientFactory(failure=failure)
        adapter = AnthropicAdapter(
            endpoint=self.endpoint(ProviderName.ANTHROPIC),
            credential_source=_CredentialSource(),
            client_factory=factory,
        )
        result = async_to_sync(adapter.invoke)(self.request(ProviderName.ANTHROPIC, cassette))
        self.assertEqual(result.outcome, ProviderOutcome.PERMANENT_ERROR)
        self.assertEqual(result.error_code, AIErrorCode.PERMISSION_DENIED)
        self.assertEqual(result.dispatch_certainty, DispatchCertainty.ACCEPTED)
        self.assertNotIn("provider body omitted", str(result))
        self.assertTrue(factory.clients[0].closed)

    def test_trusted_endpoint_rejects_insecure_embedded_auth_and_query(self):
        invalid_values = (
            "http://gateway.invalid/v1",
            "https://name:word@gateway.invalid/v1",
            "https://gateway.invalid/v1?target=other",
        )
        for base_url in invalid_values:
            with self.subTest(base_url=base_url):
                with self.assertRaises(ValueError):
                    TrustedProviderEndpoint(
                        provider=ProviderName.INTERNAL_GPT,
                        base_url=base_url,
                        allowed_host="gateway.invalid",
                    )
        with self.assertRaises(ValueError):
            TrustedProviderEndpoint(
                provider=ProviderName.INTERNAL_GPT,
                base_url="https://gateway.invalid/v1",
                allowed_host="other.invalid",
            )

    def test_default_registry_is_empty_and_anthropic_requires_explicit_registration(self):
        self.assertEqual(dict(build_provider_registry()), {})
        cassette = self.cassette("internal_gpt_success.json")
        internal = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=_CredentialSource(),
            client_factory=_ClientFactory(response=self.internal_response(cassette)),
        )
        internal_only = build_provider_registry(internal)
        self.assertIn(ProviderName.INTERNAL_GPT, internal_only)
        self.assertNotIn(ProviderName.ANTHROPIC, internal_only)
        with self.assertRaises(TypeError):
            internal_only[ProviderName.ANTHROPIC] = internal  # type: ignore[index]

    def test_endpoint_and_adapter_representations_never_include_credential_or_sdk_client(self):
        source = "\n".join(
            inspect.getsource(module)
            for module in (
                __import__("apps.ai_orchestration.gateway.internal_gpt", fromlist=["*"]),
                __import__("apps.ai_orchestration.gateway.anthropic", fromlist=["*"]),
            )
        )
        self.assertNotIn("import logging", source)
        self.assertNotIn("requests.", source)
        self.assertNotIn("socket.", source)
        adapter = InternalGPTAdapter(
            endpoint=self.endpoint(ProviderName.INTERNAL_GPT),
            credential_source=_CredentialSource(),
            client_factory=_ClientFactory(response=SimpleNamespace()),
        )
        self.assertEqual(repr(adapter), "InternalGPTAdapter(provider='internal_gpt')")
        self.assertNotIn("credential_source", repr(adapter))
        self.assertNotIn("client_factory", repr(adapter))


__all__ = ["ProviderAdapterContractTests"]
