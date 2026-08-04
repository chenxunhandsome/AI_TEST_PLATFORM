"""Shared, fail-closed helpers for optional provider SDK adapters.

Only modules inside ``gateway`` may import provider SDK or HTTP timeout types.
This module validates the already-resolved trusted endpoint and converts SDK
failures into the provider-neutral, input-free error contract.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from types import MappingProxyType
from typing import Any, Final, Protocol
from urllib.parse import urlsplit

import httpx

from apps.ai_orchestration.contracts import AIErrorCode, DispatchCertainty, ProviderName
from apps.ai_orchestration.gateway.base import (
    ProviderAdapter,
    ProviderDiagnosticCode,
    ProviderResponse,
    ProviderTransportFailure,
    clamp_retry_after_ms,
    utc_now,
)


_HOST_RE: Final = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$", re.ASCII)
_MESSAGE_ROLES: Final = frozenset(("system", "developer", "user", "assistant"))


class ConsumableCredential(Protocol):
    """A redacted, invocation-scoped value returned by an injected resolver."""

    def consume(self) -> str:
        ...


CredentialSource = Callable[[], ConsumableCredential]


@dataclass(frozen=True, slots=True)
class TrustedProviderEndpoint:
    """A pre-approved endpoint resolved by code/settings, never by request data."""

    provider: ProviderName
    base_url: str
    allowed_host: str
    required_https: bool = True

    def __post_init__(self) -> None:
        provider = ProviderName.parse(self.provider)
        if (
            type(self.base_url) is not str
            or type(self.allowed_host) is not str
            or type(self.required_https) is not bool
            or "\\" in self.base_url
            or any(ord(character) < 32 or ord(character) == 127 for character in self.base_url)
        ):
            raise ValueError("Provider endpoint is invalid.")
        allowed_host = self.allowed_host.lower()
        if _HOST_RE.fullmatch(allowed_host) is None:
            raise ValueError("Provider endpoint host is invalid.")
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in ({"https"} if self.required_https else {"http", "https"})
            or parsed.hostname is None
            or parsed.hostname.lower() != allowed_host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Provider endpoint is invalid.")
        try:
            parsed.port
        except ValueError:
            raise ValueError("Provider endpoint port is invalid.") from None
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "allowed_host", allowed_host)
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))


def consume_invocation_credential(source: CredentialSource) -> str:
    """Resolve and consume a credential without retaining or echoing its value."""

    try:
        holder = source()
        value = holder.consume()
    except Exception:
        raise ProviderTransportFailure(
            error_code=AIErrorCode.CREDENTIAL_UNAVAILABLE,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        ) from None
    if type(value) is not str or not value:
        raise ProviderTransportFailure(
            error_code=AIErrorCode.CREDENTIAL_UNAVAILABLE,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        )
    return value


def provider_timeout(request: Any) -> httpx.Timeout:
    return httpx.Timeout(
        connect=request.connect_timeout_ms / 1000,
        write=request.write_timeout_ms / 1000,
        read=request.read_timeout_ms / 1000,
        pool=request.pool_timeout_ms / 1000,
    )


def parse_messages(raw: bytes) -> tuple[dict[str, str], ...]:
    """Parse the exact SDK-neutral rendered-message cassette shape."""

    def reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Rendered messages are invalid.")
            result[key] = value
        return result

    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicates)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        raise ProviderTransportFailure(
            error_code=AIErrorCode.INVALID_REQUEST,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        ) from None
    if type(document) is not dict or set(document) != {"messages"}:
        raise ProviderTransportFailure(
            error_code=AIErrorCode.INVALID_REQUEST,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        )
    values = document["messages"]
    if type(values) is not list or not values or len(values) > 256:
        raise ProviderTransportFailure(
            error_code=AIErrorCode.INVALID_REQUEST,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        )
    messages: list[dict[str, str]] = []
    for value in values:
        if type(value) is not dict or set(value) != {"role", "content"}:
            raise ProviderTransportFailure(
                error_code=AIErrorCode.INVALID_REQUEST,
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        role = value["role"]
        content = value["content"]
        if (
            type(role) is not str
            or role not in _MESSAGE_ROLES
            or type(content) is not str
            or not content
            or len(content) > 262_144
        ):
            raise ProviderTransportFailure(
                error_code=AIErrorCode.INVALID_REQUEST,
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        messages.append({"role": role, "content": content})
    return tuple(messages)


def parse_output_schema(raw: bytes, expected_hash: str) -> dict[str, object]:
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ProviderTransportFailure(
            error_code=AIErrorCode.CONFIGURATION_INVALID,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        )
    try:
        schema = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        raise ProviderTransportFailure(
            error_code=AIErrorCode.CONFIGURATION_INVALID,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        ) from None
    if type(schema) is not dict:
        raise ProviderTransportFailure(
            error_code=AIErrorCode.CONFIGURATION_INVALID,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        )
    return schema


def safe_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def safe_string(value: object) -> str | None:
    return value if type(value) is str and value else None


def retry_after_ms(value: object, *, now: datetime) -> int | None:
    if type(value) is not str or not value:
        return None
    if value.isascii() and value.isdecimal():
        return clamp_retry_after_ms(int(value) * 1000)
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    delay = max(0, int((parsed.astimezone(timezone.utc) - utc_now(now)).total_seconds() * 1000))
    return clamp_retry_after_ms(delay)


def status_error_response(exception: BaseException, *, now: datetime) -> ProviderResponse | None:
    status = getattr(exception, "status_code", None)
    if type(status) is not int:
        return None
    response = getattr(exception, "response", None)
    headers = getattr(response, "headers", {})
    retry_header = headers.get("retry-after") if isinstance(headers, Mapping) else None
    delay = retry_after_ms(retry_header, now=now)
    if status == 429:
        outcome = "retryable_error"
        code = AIErrorCode.RATE_LIMITED
    elif status in {408, 502, 503, 504}:
        outcome = "retryable_error"
        code = AIErrorCode.PROVIDER_UNAVAILABLE
    elif status == 401:
        outcome = "permanent_error"
        code = AIErrorCode.CREDENTIAL_UNAVAILABLE
    elif status == 403:
        outcome = "permanent_error"
        code = AIErrorCode.PERMISSION_DENIED
    elif status in {400, 404, 422}:
        outcome = "permanent_error"
        code = AIErrorCode.INVALID_REQUEST
    else:
        outcome = "permanent_error"
        code = AIErrorCode.PROVIDER_UNAVAILABLE
    return ProviderResponse(
        outcome=outcome,
        dispatch_certainty=DispatchCertainty.ACCEPTED,
        error_code=code,
        retry_after_ms=delay,
    )


def safe_transport_failure(
    *,
    timeout: bool,
    connection: bool,
    diagnostic_code: ProviderDiagnosticCode | str | None = None,
) -> ProviderTransportFailure:
    if timeout:
        return ProviderTransportFailure(
            error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
            dispatch_certainty=DispatchCertainty.UNKNOWN,
            diagnostic_code=diagnostic_code,
        )
    if connection:
        return ProviderTransportFailure(
            error_code=AIErrorCode.PROVIDER_CONNECT_FAILED,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
            diagnostic_code=diagnostic_code,
        )
    return ProviderTransportFailure(
        error_code=AIErrorCode.INTERNAL_ERROR,
        dispatch_certainty=DispatchCertainty.UNKNOWN,
        diagnostic_code=diagnostic_code,
    )


def sdk_connection_failure(exception: BaseException) -> ProviderTransportFailure:
    """Only a confirmed connect-phase failure is safe to classify as not sent."""

    cause = exception.__cause__
    if isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout)):
        return ProviderTransportFailure(
            error_code=AIErrorCode.PROVIDER_CONNECT_FAILED,
            dispatch_certainty=DispatchCertainty.NOT_SENT,
        )
    return ProviderTransportFailure(
        error_code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN,
        dispatch_certainty=DispatchCertainty.UNKNOWN,
    )


def build_provider_registry(*adapters: ProviderAdapter) -> Mapping[ProviderName, ProviderAdapter]:
    """Build an immutable explicit registry; no provider is registered by default."""

    values: dict[ProviderName, ProviderAdapter] = {}
    for adapter in adapters:
        if not isinstance(adapter, ProviderAdapter):
            raise ValueError("Provider adapter is invalid.")
        provider = ProviderName.parse(adapter.provider)
        if provider in values or adapter.capabilities.provider is not provider:
            raise ValueError("Provider adapter registration is invalid.")
        values[provider] = adapter
    return MappingProxyType(values)


__all__ = [
    "ConsumableCredential",
    "CredentialSource",
    "TrustedProviderEndpoint",
    "build_provider_registry",
    "consume_invocation_credential",
    "parse_messages",
    "parse_output_schema",
    "provider_timeout",
    "retry_after_ms",
    "safe_int",
    "safe_string",
    "safe_transport_failure",
    "sdk_connection_failure",
    "status_error_response",
]
