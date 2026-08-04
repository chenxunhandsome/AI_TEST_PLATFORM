"""Cache-aware dense embedding orchestration with a fail-open cache seam."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from apps.knowledge.embeddings.contracts import (
    DENSE_CACHE_MAX_TTL,
    DenseCacheIdentity,
    DenseCacheValue,
    DenseDiagnosticCode,
    DenseEmbeddingAdapter,
    DenseEmbeddingCache,
    DenseEmbeddingConfig,
    DenseEmbeddingError,
    DenseEmbeddingRequest,
    DenseEmbeddingResult,
    DenseErrorCode,
    ensure_request_matches_config,
    ensure_result_matches_request,
)


class DenseEmbeddingService:
    """Use an optional performance cache without weakening provider semantics."""

    def __init__(
        self,
        *,
        adapter: DenseEmbeddingAdapter,
        cache: DenseEmbeddingCache,
        clock: Callable[[], datetime],
    ) -> None:
        if (
            type(getattr(adapter, "config", None)) is not DenseEmbeddingConfig
            or not callable(getattr(adapter, "embed", None))
            or not callable(getattr(cache, "get", None))
            or not callable(getattr(cache, "put", None))
            or not callable(clock)
        ):
            raise DenseEmbeddingError(
                DenseErrorCode.CONFIGURATION_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
            )
        self.adapter = adapter
        self.cache = cache
        self._clock = clock

    def _now(self) -> datetime:
        try:
            value = self._clock()
        except Exception:
            raise DenseEmbeddingError(
                DenseErrorCode.INTERNAL_ERROR,
                diagnostic_code=DenseDiagnosticCode.CACHE,
            ) from None
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise DenseEmbeddingError(
                DenseErrorCode.INTERNAL_ERROR,
                diagnostic_code=DenseDiagnosticCode.CACHE,
            )
        return value.astimezone(timezone.utc)

    async def _cached_result(
        self,
        request: DenseEmbeddingRequest,
        *,
        now: datetime,
    ) -> DenseEmbeddingResult | None:
        vectors = []
        for input_value in request.inputs:
            identity = DenseCacheIdentity.from_config_input(self.adapter.config, input_value)
            try:
                value = await self.cache.get(identity.cache_key)
            except Exception:
                return None
            if (
                type(value) is not DenseCacheValue
                or value.compatibility_hash != self.adapter.config.compatibility_hash
                or value.expires_at <= now
            ):
                return None
            try:
                vectors.append(value.vector(dimensions=request.dimensions))
            except Exception:
                return None
        try:
            return DenseEmbeddingResult.from_request(request, vectors=tuple(vectors))
        except DenseEmbeddingError:
            return None

    async def embed(self, request: DenseEmbeddingRequest) -> DenseEmbeddingResult:
        ensure_request_matches_config(request, self.adapter.config)
        now = self._now()
        cached = await self._cached_result(request, now=now)
        if cached is not None:
            return cached

        try:
            result = await self.adapter.embed(request)
        except DenseEmbeddingError:
            raise
        except Exception:
            raise DenseEmbeddingError(
                DenseErrorCode.INTERNAL_ERROR,
                diagnostic_code=DenseDiagnosticCode.CONTRACT,
                count=len(request.inputs),
            ) from None
        ensure_result_matches_request(result, request)

        created_at = self._now()
        expires_at = created_at + DENSE_CACHE_MAX_TTL
        for input_value, vector in zip(request.inputs, result.vectors, strict=True):
            identity = DenseCacheIdentity.from_config_input(self.adapter.config, input_value)
            cache_value = DenseCacheValue(
                vector_binary=vector.binary,
                vector_sha256=vector.vector_sha256,
                created_at=created_at,
                expires_at=expires_at,
                compatibility_hash=self.adapter.config.compatibility_hash,
            )
            try:
                await self.cache.put(identity.cache_key, cache_value)
            except Exception:
                continue
        return result


__all__ = ["DenseEmbeddingService"]
