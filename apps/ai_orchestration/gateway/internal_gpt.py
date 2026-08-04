"""OpenAI-compatible adapter for the approved internal GPT endpoint."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Protocol

import openai
from asgiref.sync import sync_to_async

from apps.ai_orchestration.contracts import DispatchCertainty, ProviderName
from apps.ai_orchestration.gateway.base import (
    ProviderCapabilities,
    ProviderDiagnosticCode,
    ProviderLookup,
    ProviderRequest,
    ProviderResponse,
    ProviderTransportFailure,
)
from apps.ai_orchestration.gateway.sdk_common import (
    CredentialSource,
    TrustedProviderEndpoint,
    consume_invocation_credential,
    parse_messages,
    parse_output_schema,
    provider_timeout,
    safe_int,
    safe_string,
    safe_transport_failure,
    sdk_connection_failure,
    status_error_response,
)


class InternalGPTClientFactory(Protocol):
    def __call__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout: object,
        max_retries: int,
    ) -> object:
        ...


def _default_client_factory(**kwargs: object) -> openai.AsyncOpenAI:
    return openai.AsyncOpenAI(**kwargs)


def _finish_reason(value: object, *, tool_call: bool) -> str:
    if tool_call:
        return "tool_call"
    return {
        "stop": "stop",
        "length": "length",
        "content_filter": "content_filter",
        "tool_calls": "tool_call",
        "function_call": "tool_call",
    }.get(value, "other")


class InternalGPTAdapter:
    """Invocation-scoped official SDK adapter with no implicit retries or lookup."""

    provider = ProviderName.INTERNAL_GPT
    capabilities = ProviderCapabilities(
        provider=ProviderName.INTERNAL_GPT,
        supports_idempotency=True,
        supports_result_lookup=False,
        supports_structured_output=True,
    )

    def __init__(
        self,
        *,
        endpoint: TrustedProviderEndpoint,
        credential_source: CredentialSource,
        client_factory: InternalGPTClientFactory = _default_client_factory,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if endpoint.provider is not self.provider:
            raise ValueError("Internal GPT endpoint identity is invalid.")
        if not callable(credential_source) or not callable(client_factory):
            raise ValueError("Internal GPT adapter dependency is invalid.")
        self._endpoint = endpoint
        self._credential_source = credential_source
        self._client_factory = client_factory
        self._monotonic = monotonic
        self._clock = clock

    def __repr__(self) -> str:
        return "InternalGPTAdapter(provider='internal_gpt')"

    async def invoke(self, request: ProviderRequest) -> ProviderResponse:
        if request.provider is not self.provider:
            raise ProviderTransportFailure(
                error_code="configuration_invalid",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        messages = parse_messages(request.messages)
        schema = parse_output_schema(request.output_schema_json, request.output_schema_hash)
        credential = await sync_to_async(
            consume_invocation_credential,
            thread_sensitive=True,
        )(self._credential_source)
        try:
            client = self._client_factory(
                api_key=credential,
                base_url=self._endpoint.base_url,
                timeout=provider_timeout(request),
                max_retries=0,
            )
        except Exception:
            raise ProviderTransportFailure(
                error_code="configuration_invalid",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            ) from None
        finally:
            credential = ""

        started = self._monotonic()
        try:
            async with client:  # type: ignore[attr-defined]
                completion = await client.chat.completions.create(  # type: ignore[attr-defined]
                    model=request.model_id,
                    messages=list(messages),
                    temperature=request.temperature_milli / 1000,
                    max_completion_tokens=request.max_output_tokens,
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": f"testhub_{request.output_schema_hash[:16]}",
                            "strict": True,
                            "schema": schema,
                        },
                    },
                    n=1,
                    store=False,
                    stream=False,
                    extra_headers={"Idempotency-Key": request.idempotency_key},
                )
        except openai.APITimeoutError as exception:
            raise sdk_connection_failure(exception) from None
        except openai.APIConnectionError as exception:
            raise sdk_connection_failure(exception) from None
        except openai.APIStatusError as exception:
            response = status_error_response(exception, now=self._clock())
            if response is not None:
                return response
            raise safe_transport_failure(timeout=False, connection=False) from None
        except ProviderTransportFailure:
            raise
        except Exception:
            raise safe_transport_failure(
                timeout=False,
                connection=False,
                diagnostic_code=ProviderDiagnosticCode.SDK_INVOKE_FAILED_AFTER_DISPATCH,
            ) from None
        latency_ms = max(0, int((self._monotonic() - started) * 1000))
        try:
            return self._response(completion, latency_ms=latency_ms)
        except ProviderTransportFailure:
            raise
        except Exception:
            raise safe_transport_failure(
                timeout=False,
                connection=False,
                diagnostic_code=ProviderDiagnosticCode.RESPONSE_CONTRACT_INVALID,
            ) from None

    async def lookup_result(self, lookup: ProviderLookup) -> ProviderResponse | None:
        if lookup.provider is not self.provider:
            raise ProviderTransportFailure(
                error_code="configuration_invalid",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        return None

    @staticmethod
    def _response(completion: Any, *, latency_ms: int) -> ProviderResponse:
        choices = getattr(completion, "choices", None)
        if type(choices) is not list or len(choices) != 1:
            raise safe_transport_failure(
                timeout=False,
                connection=False,
                diagnostic_code=ProviderDiagnosticCode.RESPONSE_CHOICES_INVALID,
            )
        choice = choices[0]
        message = getattr(choice, "message", None)
        if message is None:
            raise safe_transport_failure(
                timeout=False,
                connection=False,
                diagnostic_code=ProviderDiagnosticCode.RESPONSE_MESSAGE_INVALID,
            )
        tool_calls = getattr(message, "tool_calls", None)
        tool_call = bool(tool_calls)
        content = getattr(message, "content", None)
        if content is None and tool_call:
            content = ""
        if type(content) is not str:
            raise safe_transport_failure(
                timeout=False,
                connection=False,
                diagnostic_code=ProviderDiagnosticCode.RESPONSE_CONTENT_INVALID,
            )

        usage = getattr(completion, "usage", None)
        input_tokens = safe_int(getattr(usage, "prompt_tokens", None))
        output_tokens = safe_int(getattr(usage, "completion_tokens", None))
        total_tokens = safe_int(getattr(usage, "total_tokens", None))
        prompt_details = getattr(usage, "prompt_tokens_details", None)
        completion_details = getattr(usage, "completion_tokens_details", None)
        cache_tokens = safe_int(getattr(prompt_details, "cached_tokens", None))
        reasoning_tokens = safe_int(getattr(completion_details, "reasoning_tokens", None))
        request_id = safe_string(getattr(completion, "_request_id", None))
        if request_id is None:
            request_id = safe_string(getattr(completion, "id", None))
        return ProviderResponse(
            outcome="success",
            dispatch_certainty=DispatchCertainty.ACCEPTED,
            response_bytes=content.encode("utf-8"),
            provider_request_id=request_id,
            finish_reason=_finish_reason(getattr(choice, "finish_reason", None), tool_call=tool_call),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_tokens=cache_tokens,
            reasoning_tokens=reasoning_tokens,
            total_tokens=total_tokens,
            usage_complete=all(value is not None for value in (input_tokens, output_tokens, total_tokens)),
            latency_ms=latency_ms,
            tool_call_detected=tool_call,
        )


__all__ = ["InternalGPTAdapter", "InternalGPTClientFactory"]
