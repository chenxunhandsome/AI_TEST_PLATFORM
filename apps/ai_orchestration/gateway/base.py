"""Provider-neutral, credential-free values for the local LLM Gateway.

This module deliberately knows nothing about provider SDKs, endpoints, credential
reference resolution, sockets, logging, or Django models.  Adapters receive and return
only frozen, strict value objects; the Gateway owns persistence and retry
decisions.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Annotated, Final, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from apps.ai_orchestration.contracts import (
    AIErrorCode,
    DispatchCertainty,
    ProviderName,
    StrictContractVersion,
    StrictSha256,
)


MAX_PROVIDER_REQUEST_BYTES: Final = 1024 * 1024
MAX_PROVIDER_RESPONSE_BYTES: Final = 4 * 1024 * 1024
MAX_RETRY_AFTER_MS: Final = 120_000
_FINISH_REASONS: Final = frozenset(("stop", "length", "tool_call", "content_filter", "other"))

StrictProviderBytes = Annotated[
    bytes,
    Field(strict=True, min_length=0, max_length=MAX_PROVIDER_RESPONSE_BYTES),
]
StrictProviderRequestBytes = Annotated[
    bytes,
    Field(strict=True, min_length=1, max_length=MAX_PROVIDER_REQUEST_BYTES),
]
StrictNonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
StrictPositiveInt = Annotated[int, Field(strict=True, ge=1)]
StrictTemperatureMilli = Annotated[int, Field(strict=True, ge=0, le=2000)]


class ProviderOutcome(str, Enum):
    """The only provider result classes visible to Gateway policy."""

    SUCCESS = "success"
    RETRYABLE_ERROR = "retryable_error"
    PERMANENT_ERROR = "permanent_error"
    UNKNOWN_OUTCOME = "unknown_outcome"

    @classmethod
    def parse(cls, value: object) -> "ProviderOutcome":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        raise ValueError("Provider outcome is invalid.")


class ProviderDiagnosticCode(str, Enum):
    """Fixed, input-free operator diagnostics for unknown adapter outcomes.

    These codes may be inspected by an explicitly approved smoke harness.  They
    are never provider error codes, never persisted on invocation records, and
    never contain SDK text, response fields, endpoints, or request identities.
    """

    SDK_INVOKE_FAILED_AFTER_DISPATCH = "sdk_invoke_failed_after_dispatch"
    RESPONSE_CHOICES_INVALID = "response_choices_invalid"
    RESPONSE_MESSAGE_INVALID = "response_message_invalid"
    RESPONSE_CONTENT_INVALID = "response_content_invalid"
    RESPONSE_BLOCKS_INVALID = "response_blocks_invalid"
    RESPONSE_BLOCK_INVALID = "response_block_invalid"
    RESPONSE_CONTRACT_INVALID = "response_contract_invalid"

    @classmethod
    def parse(cls, value: object) -> "ProviderDiagnosticCode":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        raise ValueError("Provider diagnostic code is invalid.")


class _StrictProviderValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class ProviderCapabilities(_StrictProviderValue):
    """Immutable capability declaration supplied with an injected adapter."""

    provider: ProviderName
    supports_idempotency: bool
    supports_result_lookup: bool
    supports_structured_output: bool

    @field_validator("provider", mode="before")
    @classmethod
    def validate_provider(cls, value: object) -> ProviderName:
        return ProviderName.parse(value)  # type: ignore[return-value]


class ProviderRequest(_StrictProviderValue):
    """SDK-free outbound request.  It never contains URL, header, or credential."""

    provider: ProviderName
    invocation_uid: uuid.UUID
    request_group_uid: uuid.UUID
    idempotency_key: StrictSha256
    model_id: Annotated[str, Field(strict=True, min_length=1, max_length=128)]
    messages: StrictProviderRequestBytes
    messages_hash: StrictSha256
    output_schema_version: StrictContractVersion
    output_schema_hash: StrictSha256
    output_schema_json: StrictProviderRequestBytes
    tool_policy_hash: StrictSha256
    temperature_milli: StrictTemperatureMilli
    max_output_tokens: StrictPositiveInt
    connect_timeout_ms: StrictPositiveInt
    write_timeout_ms: StrictPositiveInt
    read_timeout_ms: StrictPositiveInt
    pool_timeout_ms: StrictPositiveInt
    deadline_at: datetime

    @field_validator("provider", mode="before")
    @classmethod
    def validate_provider(cls, value: object) -> ProviderName:
        return ProviderName.parse(value)  # type: ignore[return-value]

    @field_validator("deadline_at")
    @classmethod
    def validate_deadline(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Provider deadline must be timezone-aware.")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_message_hash(self) -> "ProviderRequest":
        if hashlib.sha256(self.messages).hexdigest() != self.messages_hash:
            raise ValueError("Provider message hash is invalid.")
        return self


class ProviderResponse(_StrictProviderValue):
    """SDK-free response with safe category metadata only.

    Error bodies, headers, SDK objects, URLs, and exception text have no field
    here by design.  A provider request identifier remains transient until the
    Gateway applies the model's safe-ID/hash policy.
    """

    outcome: ProviderOutcome
    dispatch_certainty: DispatchCertainty
    response_bytes: StrictProviderBytes | None = None
    error_code: AIErrorCode | None = None
    provider_request_id: Annotated[str, Field(strict=True, min_length=1, max_length=4096)] | None = None
    finish_reason: Annotated[str, Field(strict=True, min_length=1, max_length=24)] | None = None
    input_tokens: StrictNonNegativeInt | None = None
    output_tokens: StrictNonNegativeInt | None = None
    cache_tokens: StrictNonNegativeInt | None = None
    reasoning_tokens: StrictNonNegativeInt | None = None
    total_tokens: StrictNonNegativeInt | None = None
    usage_complete: bool = False
    cost_microunits: StrictNonNegativeInt | None = None
    currency: Annotated[str, Field(strict=True, min_length=3, max_length=8)] | None = None
    cost_complete: bool = False
    latency_ms: StrictNonNegativeInt | None = None
    retry_after_ms: StrictNonNegativeInt | None = None
    tool_call_detected: bool = False

    @field_validator("outcome", mode="before")
    @classmethod
    def validate_outcome(cls, value: object) -> ProviderOutcome:
        return ProviderOutcome.parse(value)

    @field_validator("dispatch_certainty", mode="before")
    @classmethod
    def validate_dispatch_certainty(cls, value: object) -> DispatchCertainty:
        return DispatchCertainty.parse(value)  # type: ignore[return-value]

    @field_validator("error_code", mode="before")
    @classmethod
    def validate_error_code(cls, value: object) -> AIErrorCode | None:
        if value is None:
            return None
        return AIErrorCode.parse(value)  # type: ignore[return-value]

    @field_validator("finish_reason")
    @classmethod
    def validate_finish_reason(cls, value: str | None) -> str | None:
        if value is not None and value not in _FINISH_REASONS:
            raise ValueError("Provider finish reason is invalid.")
        return value

    @field_validator("currency")
    @classmethod
    def validate_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.upper()
        if not normalized.isascii() or not normalized.isalpha():
            raise ValueError("Provider currency is invalid.")
        return normalized

    @model_validator(mode="after")
    def validate_shape(self) -> "ProviderResponse":
        if self.outcome is ProviderOutcome.SUCCESS:
            if (
                self.dispatch_certainty is not DispatchCertainty.ACCEPTED
                or self.response_bytes is None
                or self.finish_reason is None
                or self.error_code is not None
            ):
                raise ValueError("Successful provider response is incomplete.")
        elif self.outcome is ProviderOutcome.UNKNOWN_OUTCOME:
            if self.dispatch_certainty is not DispatchCertainty.UNKNOWN or self.response_bytes is not None:
                raise ValueError("Unknown provider outcome is invalid.")
        elif self.error_code is None or self.response_bytes is not None:
            raise ValueError("Provider error response is invalid.")
        if self.usage_complete and any(
            value is None for value in (self.input_tokens, self.output_tokens, self.total_tokens)
        ):
            raise ValueError("Complete provider usage is incomplete.")
        if self.cost_complete:
            if self.cost_microunits is None or self.currency is None:
                raise ValueError("Complete provider cost is incomplete.")
        elif self.cost_microunits is not None or self.currency is not None:
            raise ValueError("Incomplete provider cost cannot include an amount.")
        return self


class ProviderLookup(_StrictProviderValue):
    """Identity-only reconciliation query for an accepted-or-unknown attempt."""

    provider: ProviderName
    invocation_uid: uuid.UUID
    idempotency_key: StrictSha256

    @field_validator("provider", mode="before")
    @classmethod
    def validate_provider(cls, value: object) -> ProviderName:
        return ProviderName.parse(value)  # type: ignore[return-value]


@runtime_checkable
class ProviderAdapter(Protocol):
    """The provider boundary; implementations must not persist or route."""

    provider: ProviderName
    capabilities: ProviderCapabilities

    async def invoke(self, request: ProviderRequest) -> ProviderResponse:
        ...

    async def lookup_result(self, lookup: ProviderLookup) -> ProviderResponse | None:
        ...


class ProviderTransportFailure(RuntimeError):
    """Safe transport signal without an SDK/body/header payload."""

    def __init__(
        self,
        *,
        error_code: AIErrorCode | str,
        dispatch_certainty: DispatchCertainty | str,
        retry_after_ms: int | None = None,
        diagnostic_code: ProviderDiagnosticCode | str | None = None,
    ) -> None:
        self.error_code = AIErrorCode.parse(error_code)
        self.dispatch_certainty = DispatchCertainty.parse(dispatch_certainty)
        if retry_after_ms is not None and (type(retry_after_ms) is not int or retry_after_ms < 0):
            raise ValueError("Provider retry delay is invalid.")
        self.retry_after_ms = retry_after_ms
        self.diagnostic_code = (
            None if diagnostic_code is None else ProviderDiagnosticCode.parse(diagnostic_code)
        )
        super().__init__(self.error_code.value)


def clamp_retry_after_ms(value: int | None) -> int | None:
    """Clamp a provider-supplied retry hint before it reaches the record model."""

    if value is None:
        return None
    if type(value) is not int or value < 0:
        return None
    return min(value, MAX_RETRY_AFTER_MS)


def utc_now(value: datetime) -> datetime:
    """Validate injected time without relying on process-local timezone settings."""

    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Gateway clock must return a timezone-aware datetime.")
    return value.astimezone(timezone.utc)


__all__ = [
    "MAX_PROVIDER_REQUEST_BYTES",
    "MAX_PROVIDER_RESPONSE_BYTES",
    "MAX_RETRY_AFTER_MS",
    "ProviderAdapter",
    "ProviderCapabilities",
    "ProviderDiagnosticCode",
    "ProviderLookup",
    "ProviderOutcome",
    "ProviderRequest",
    "ProviderResponse",
    "ProviderTransportFailure",
    "clamp_retry_after_ms",
    "utc_now",
]
