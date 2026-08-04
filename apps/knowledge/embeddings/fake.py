"""Deterministic no-network dense adapter and in-memory cache test doubles."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from apps.knowledge.embeddings.contracts import (
    DENSE_DIMENSIONS,
    DenseCacheValue,
    DenseDiagnosticCode,
    DenseEmbeddingConfig,
    DenseEmbeddingError,
    DenseEmbeddingRequest,
    DenseEmbeddingResult,
    DenseErrorCode,
    DenseVector,
    ensure_request_matches_config,
)


class DeterministicFakeDenseAdapter:
    """Derive stable binary32 vectors from input hashes without opening a socket."""

    def __init__(
        self,
        *,
        config: DenseEmbeddingConfig,
        failures: Iterable[DenseErrorCode | str] = (),
    ) -> None:
        if type(config) is not DenseEmbeddingConfig:
            raise DenseEmbeddingError(
                DenseErrorCode.CONFIGURATION_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
            )
        self.config = config
        self._failures = [DenseErrorCode.parse(item) for item in failures]
        self.requests: list[DenseEmbeddingRequest] = []

    @staticmethod
    def _vector(input_sha256: str) -> DenseVector:
        seed = bytes.fromhex(input_sha256)
        values: list[float] = []
        for index in range(DENSE_DIMENSIONS):
            block = hashlib.sha256(seed + index.to_bytes(4, "big")).digest()
            unsigned = int.from_bytes(block[:4], "big")
            values.append((unsigned - (1 << 31)) / float(1 << 31))
        return DenseVector.from_values(values)

    async def embed(self, request: DenseEmbeddingRequest) -> DenseEmbeddingResult:
        ensure_request_matches_config(request, self.config)
        self.requests.append(request)
        if self._failures:
            raise DenseEmbeddingError(
                self._failures.pop(0),
                diagnostic_code=DenseDiagnosticCode.FAKE_SCRIPT,
                attempts=1,
                count=len(request.inputs),
            )
        vectors = tuple(self._vector(item.input_sha256) for item in request.inputs)
        return DenseEmbeddingResult.from_request(request, vectors=vectors)

    def __repr__(self) -> str:
        return "DeterministicFakeDenseAdapter(redacted)"


class InMemoryDenseEmbeddingCache:
    """Key-only cache fake; neither keys nor values can contain model input text."""

    def __init__(self, *, fail_get: bool = False, fail_put: bool = False) -> None:
        self._values: dict[str, DenseCacheValue] = {}
        self.fail_get = fail_get
        self.fail_put = fail_put
        self.get_count = 0
        self.put_count = 0

    @staticmethod
    def _validate_key(cache_key: object) -> str:
        if (
            type(cache_key) is not str
            or len(cache_key) != 64
            or any(character not in "0123456789abcdef" for character in cache_key)
        ):
            raise RuntimeError("cache_key_invalid")
        return cache_key

    async def get(self, cache_key: str) -> DenseCacheValue | None:
        self.get_count += 1
        exact = self._validate_key(cache_key)
        if self.fail_get:
            raise RuntimeError("cache_unavailable")
        return self._values.get(exact)

    async def put(self, cache_key: str, value: DenseCacheValue) -> None:
        self.put_count += 1
        exact = self._validate_key(cache_key)
        if self.fail_put:
            raise RuntimeError("cache_unavailable")
        if type(value) is not DenseCacheValue:
            raise RuntimeError("cache_value_invalid")
        self._values[exact] = value

    @property
    def entry_count(self) -> int:
        return len(self._values)

    @property
    def value_field_names(self) -> tuple[str, ...]:
        return tuple(DenseCacheValue.model_fields)

    def corrupt_compatibility_hash(self, value: str) -> None:
        for key, current in tuple(self._values.items()):
            self._values[key] = DenseCacheValue(
                vector_binary=current.vector_binary,
                vector_sha256=current.vector_sha256,
                created_at=current.created_at,
                expires_at=current.expires_at,
                compatibility_hash=value,
            )

    def __repr__(self) -> str:
        return f"InMemoryDenseEmbeddingCache(entries={len(self._values)})"


__all__ = ["DeterministicFakeDenseAdapter", "InMemoryDenseEmbeddingCache"]
