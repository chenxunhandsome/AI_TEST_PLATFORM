"""Deterministic, local-only provider adapter for Gateway contract tests."""

from __future__ import annotations

from collections.abc import Iterable

from apps.ai_orchestration.contracts import DispatchCertainty, ProviderName
from apps.ai_orchestration.gateway.base import (
    ProviderCapabilities,
    ProviderLookup,
    ProviderRequest,
    ProviderResponse,
    ProviderTransportFailure,
)


ProviderScriptItem = ProviderResponse | BaseException
LookupScriptItem = ProviderResponse | BaseException | None


class DeterministicFakeProvider:
    """A scripted adapter that never opens a connection or writes a log.

    Each invocation consumes exactly one supplied result.  Tests can inspect
    ``requests`` and ``lookups`` as in-memory evidence of routing/order without
    using transport mocks or a real endpoint.
    """

    def __init__(
        self,
        *,
        provider: ProviderName | str,
        responses: Iterable[ProviderScriptItem],
        lookup_results: Iterable[LookupScriptItem] = (),
        capabilities: ProviderCapabilities | None = None,
    ) -> None:
        self.provider = ProviderName.parse(provider)
        self.capabilities = capabilities or ProviderCapabilities(
            provider=self.provider,
            supports_idempotency=True,
            supports_result_lookup=True,
            supports_structured_output=True,
        )
        if self.capabilities.provider is not self.provider:
            raise ValueError("Fake provider capability identity is invalid.")
        self._responses = list(responses)
        self._lookup_results = list(lookup_results)
        self.requests: list[ProviderRequest] = []
        self.lookups: list[ProviderLookup] = []

    async def invoke(self, request: ProviderRequest) -> ProviderResponse:
        if request.provider is not self.provider:
            raise ProviderTransportFailure(
                error_code="configuration_invalid",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        self.requests.append(request)
        if not self._responses:
            raise ProviderTransportFailure(
                error_code="provider_unavailable",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        result = self._responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        if not isinstance(result, ProviderResponse):
            raise ProviderTransportFailure(
                error_code="internal_error",
                dispatch_certainty=DispatchCertainty.UNKNOWN,
            )
        return result

    async def lookup_result(self, lookup: ProviderLookup) -> ProviderResponse | None:
        if lookup.provider is not self.provider:
            raise ProviderTransportFailure(
                error_code="configuration_invalid",
                dispatch_certainty=DispatchCertainty.NOT_SENT,
            )
        self.lookups.append(lookup)
        if not self._lookup_results:
            return None
        result = self._lookup_results.pop(0)
        if isinstance(result, BaseException):
            raise result
        if result is not None and not isinstance(result, ProviderResponse):
            raise ProviderTransportFailure(
                error_code="internal_error",
                dispatch_certainty=DispatchCertainty.UNKNOWN,
            )
        return result


__all__ = ["DeterministicFakeProvider", "LookupScriptItem", "ProviderScriptItem"]
