"""Optional Anthropic adapter; importing this module never registers it."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Protocol

import anthropic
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


class AnthropicClientFactory(Protocol):
    def __call__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout: object,
        max_retries: int,
    ) -> object:
        ...


def _default_client_factory(**kwargs: object) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(**kwargs)


def _finish_reason(value: object, *, tool_call: bool) -> str:
    if tool_call:
        return "tool_call"
    return {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "max_tokens": "length",
        "refusal": "content_filter",
        "tool_use": "tool_call",
    }.get(value, "other")


class AnthropicAdapter:
    """Explicit opt-in SDK extension; default registries remain empty of Claude."""

    provider = ProviderName.ANTHROPIC
    capabilities = ProviderCapabilities(
        provider=ProviderName.ANTHROPIC,
        supports_idempotency=True,
        supports_result_lookup=False,
        supports_structured_output=False,
    )

    def __init__(
        self,
        *,
        endpoint: TrustedProviderEndpoint,
        credential_source: CredentialSource,
        client_factory: AnthropicClientFactory = _default_client_factory,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if endpoint.provider is not self.provider:
            raise ValueError("Anthropic endpoint identity is invalid.")
        if not callable(credential_source) or not callable(client_factory):
            raise ValueError("Anthropic adapter dependency is invalid.")
        self._endpoint = endpoint
        self._credential_source = credential_source
        self._client_factory = client_factory
        self._monotonic = monotonic
        self._clock = clock

    def __repr__(self) -> str:
        return "AnthropicAdapter(provider='anthropic')"

    async def invoke(self, request: ProviderRequest) -> ProviderResponse:
        if request.provider is not self.provider:
            raise ProviderTransportFailure(
                error_code="configuration_invalid",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        rendered = parse_messages(request.messages)
        parse_output_schema(request.output_schema_json, request.output_schema_hash)
        system_parts: list[str] = []
        messages: list[dict[str, str]] = []
        for message in rendered:
            if message["role"] in {"system", "developer"}:
                system_parts.append(message["content"])
            else:
                messages.append(message)
        if not messages:
            raise ProviderTransportFailure(
                error_code="invalid_request",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        system_parts.append(
            "Return exactly one JSON value matching this JSON Schema: "
            + request.output_schema_json.decode("utf-8")
        )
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
                response = await client.messages.create(  # type: ignore[attr-defined]
                    model=request.model_id,
                    max_tokens=request.max_output_tokens,
                    messages=messages,
                    system="\n\n".join(system_parts),
                    temperature=request.temperature_milli / 1000,
                    stream=False,
                    extra_headers={"Idempotency-Key": request.idempotency_key},
                )
        except anthropic.APITimeoutError as exception:
            raise sdk_connection_failure(exception) from None
        except anthropic.APIConnectionError as exception:
            raise sdk_connection_failure(exception) from None
        except anthropic.APIStatusError as exception:
            result = status_error_response(exception, now=self._clock())
            if result is not None:
                return result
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
            return self._response(response, latency_ms=latency_ms)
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
    def _response(response: Any, *, latency_ms: int) -> ProviderResponse:
        blocks = getattr(response, "content", None)
        if type(blocks) is not list or not blocks:
            raise safe_transport_failure(
                timeout=False,
                connection=False,
                diagnostic_code=ProviderDiagnosticCode.RESPONSE_BLOCKS_INVALID,
            )
        text_parts: list[str] = []
        tool_call = False
        for block in blocks:
            block_type = getattr(block, "type", None)
            if block_type == "text" and type(getattr(block, "text", None)) is str:
                text_parts.append(block.text)
            elif block_type == "tool_use":
                tool_call = True
            else:
                raise safe_transport_failure(
                    timeout=False,
                    connection=False,
                    diagnostic_code=ProviderDiagnosticCode.RESPONSE_BLOCK_INVALID,
                )
        if not text_parts and not tool_call:
            raise safe_transport_failure(
                timeout=False,
                connection=False,
                diagnostic_code=ProviderDiagnosticCode.RESPONSE_CONTENT_INVALID,
            )
        content = "".join(text_parts)
        usage = getattr(response, "usage", None)
        input_tokens = safe_int(getattr(usage, "input_tokens", None))
        output_tokens = safe_int(getattr(usage, "output_tokens", None))
        cache_read = safe_int(getattr(usage, "cache_read_input_tokens", None)) or 0
        cache_write = safe_int(getattr(usage, "cache_creation_input_tokens", None)) or 0
        cache_tokens = cache_read + cache_write
        complete = input_tokens is not None and output_tokens is not None
        total_tokens = input_tokens + output_tokens if complete else None
        request_id = safe_string(getattr(response, "_request_id", None))
        if request_id is None:
            request_id = safe_string(getattr(response, "id", None))
        return ProviderResponse(
            outcome="success",
            dispatch_certainty=DispatchCertainty.ACCEPTED,
            response_bytes=content.encode("utf-8"),
            provider_request_id=request_id,
            finish_reason=_finish_reason(getattr(response, "stop_reason", None), tool_call=tool_call),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_tokens=cache_tokens,
            total_tokens=total_tokens,
            usage_complete=complete,
            latency_ms=latency_ms,
            tool_call_detected=tool_call,
        )


__all__ = ["AnthropicAdapter", "AnthropicClientFactory"]
