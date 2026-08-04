"""Ollama ``/api/embed`` adapter over an injected, zero-default transport."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Final, Protocol
from urllib.parse import urlsplit

from apps.knowledge.embeddings.contracts import (
    DENSE_DIMENSIONS,
    DENSE_MAX_BATCH_SIZE,
    DENSE_MODEL_ALIAS,
    DENSE_PROVIDER,
    DenseDiagnosticCode,
    DenseEmbeddingConfig,
    DenseEmbeddingError,
    DenseEmbeddingRequest,
    DenseEmbeddingResult,
    DenseErrorCode,
    DenseVector,
    ensure_request_matches_config,
)


OLLAMA_EMBED_PATH: Final = "/api/embed"
OLLAMA_KEEP_ALIVE: Final = "30m"
OLLAMA_TOTAL_ATTEMPTS: Final = 3
OLLAMA_RETRY_DELAYS: Final = (0.25, 1.0)
OLLAMA_BATCH_DEADLINE_SECONDS: Final = 180.0
OLLAMA_MAX_RESPONSE_BYTES: Final = 16 * 1024 * 1024

_HOST_RE: Final = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$", re.ASCII)
_RETRYABLE_STATUS: Final = frozenset((408, 429, 502, 503, 504))


@dataclass(frozen=True, slots=True, repr=False)
class TrustedOllamaEndpoint:
    base_url: str = field(repr=False)
    allowed_hosts: tuple[str, ...] = field(default=(), repr=False)
    is_loopback: bool = field(init=False)

    def __post_init__(self) -> None:
        if (
            type(self.base_url) is not str
            or type(self.allowed_hosts) is not tuple
            or "\\" in self.base_url
            or any(ord(character) < 32 or ord(character) == 127 for character in self.base_url)
        ):
            self._invalid()
        allowlist: set[str] = set()
        for value in self.allowed_hosts:
            if type(value) is not str:
                self._invalid()
            normalized = value.lower()
            if _HOST_RE.fullmatch(normalized) is None:
                try:
                    ipaddress.ip_address(normalized)
                except ValueError:
                    self._invalid()
            allowlist.add(normalized)

        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            self._invalid()
        try:
            parsed.port
        except ValueError:
            self._invalid()
        host = parsed.hostname.lower()
        loopback = host == "localhost"
        if not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                if _HOST_RE.fullmatch(host) is None:
                    self._invalid()
        if not loopback and (parsed.scheme != "https" or host not in allowlist):
            self._invalid()
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))
        object.__setattr__(self, "allowed_hosts", tuple(sorted(allowlist)))
        object.__setattr__(self, "is_loopback", loopback)

    @staticmethod
    def _invalid() -> None:
        raise DenseEmbeddingError(
            DenseErrorCode.CONFIGURATION_INVALID,
            diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
        )

    @property
    def embed_url(self) -> str:
        return self.base_url + OLLAMA_EMBED_PATH

    def __repr__(self) -> str:
        return "TrustedOllamaEndpoint(redacted)"


@dataclass(frozen=True, slots=True)
class OllamaTimeouts:
    connect: float = 5.0
    write: float = 10.0
    read: float = 120.0
    pool: float = 5.0

    def __post_init__(self) -> None:
        if (self.connect, self.write, self.read, self.pool) != (5.0, 10.0, 120.0, 5.0):
            raise DenseEmbeddingError(
                DenseErrorCode.CONFIGURATION_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
            )


@dataclass(frozen=True, slots=True, repr=False)
class OllamaTransportRequest:
    url: str = field(repr=False)
    body: bytes = field(repr=False)
    timeout: OllamaTimeouts
    method: str = "POST"
    follow_redirects: bool = False
    batch_deadline_seconds: float = OLLAMA_BATCH_DEADLINE_SECONDS

    def __post_init__(self) -> None:
        if (
            type(self.url) is not str
            or type(self.body) is not bytes
            or not self.body
            or len(self.body) > 1024 * 1024
            or type(self.timeout) is not OllamaTimeouts
            or self.method != "POST"
            or self.follow_redirects is not False
            or self.batch_deadline_seconds != OLLAMA_BATCH_DEADLINE_SECONDS
        ):
            raise DenseEmbeddingError(
                DenseErrorCode.CONFIGURATION_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
            )

    def __repr__(self) -> str:
        return "OllamaTransportRequest(method='POST', redacted=True)"


@dataclass(frozen=True, slots=True, repr=False)
class OllamaTransportResponse:
    status_code: int
    body: bytes = field(repr=False)
    retry_after: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (
            type(self.status_code) is not int
            or not 100 <= self.status_code <= 599
            or type(self.body) is not bytes
            or len(self.body) > OLLAMA_MAX_RESPONSE_BYTES
            or (self.retry_after is not None and type(self.retry_after) is not str)
        ):
            raise DenseEmbeddingError(
                DenseErrorCode.RESPONSE_INVALID,
                diagnostic_code=DenseDiagnosticCode.SCHEMA,
            )

    def __repr__(self) -> str:
        return f"OllamaTransportResponse(status_code={self.status_code}, redacted=True)"


class OllamaTransport(Protocol):
    async def post(self, request: OllamaTransportRequest) -> OllamaTransportResponse:
        ...


class _SafeOllamaTransportFailure(RuntimeError):
    phase: str = "transport"

    def __init__(self, *_ignored: object) -> None:
        super().__init__(self.phase)

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"


class OllamaConnectTimeout(_SafeOllamaTransportFailure):
    phase = "connect_timeout"


class OllamaReadTimeout(_SafeOllamaTransportFailure):
    phase = "read_timeout"


class OllamaWriteTimeout(_SafeOllamaTransportFailure):
    phase = "write_timeout"


class OllamaPoolTimeout(_SafeOllamaTransportFailure):
    phase = "pool_timeout"


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


def _parse_success(
    body: bytes,
    request: DenseEmbeddingRequest,
    *,
    attempt: int,
) -> DenseEmbeddingResult:
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        raise DenseEmbeddingError(
            DenseErrorCode.RESPONSE_INVALID,
            diagnostic_code=DenseDiagnosticCode.JSON,
            attempts=attempt,
            count=len(request.inputs),
        ) from None
    if type(payload) is not dict or "embeddings" not in payload:
        raise DenseEmbeddingError(
            DenseErrorCode.RESPONSE_INVALID,
            diagnostic_code=DenseDiagnosticCode.SCHEMA,
            attempts=attempt,
            count=len(request.inputs),
        )
    embeddings = payload["embeddings"]
    if type(embeddings) is not list or len(embeddings) != len(request.inputs):
        response_count = len(embeddings) if type(embeddings) is list else None
        raise DenseEmbeddingError(
            DenseErrorCode.RESPONSE_INVALID,
            diagnostic_code=DenseDiagnosticCode.COUNT,
            attempts=attempt,
            count=(
                response_count
                if response_count is not None and response_count <= DENSE_MAX_BATCH_SIZE
                else None
            ),
        )
    vectors: list[DenseVector] = []
    for raw_vector in embeddings:
        try:
            vectors.append(
                DenseVector.from_values(raw_vector, expected_dimensions=request.dimensions)
            )
        except DenseEmbeddingError as error:
            raise DenseEmbeddingError(
                error.code,
                diagnostic_code=error.diagnostic_code,
                attempts=attempt,
                count=len(request.inputs),
            ) from None
    return DenseEmbeddingResult.from_request(request, vectors=tuple(vectors))


def _retry_after_seconds(value: object) -> float | None:
    if type(value) is not str or not value or not value.isascii() or not value.isdecimal():
        return None
    parsed = int(value)
    if not 0 <= parsed <= 2:
        return None
    return float(parsed)


def _status_failure(status: int) -> tuple[DenseErrorCode, DenseDiagnosticCode, bool]:
    diagnostics = {
        408: DenseDiagnosticCode.HTTP_408,
        429: DenseDiagnosticCode.HTTP_429,
        502: DenseDiagnosticCode.HTTP_502,
        503: DenseDiagnosticCode.HTTP_503,
        504: DenseDiagnosticCode.HTTP_504,
    }
    if status == 408:
        return DenseErrorCode.TIMEOUT, diagnostics[status], True
    if status == 429:
        return DenseErrorCode.RATE_LIMITED, diagnostics[status], True
    if status in {502, 503, 504}:
        return DenseErrorCode.UNAVAILABLE, diagnostics[status], True
    if status in {400, 413, 422}:
        return DenseErrorCode.INPUT_INVALID, DenseDiagnosticCode.HTTP_OTHER, False
    if status in {300, 301, 302, 303, 307, 308, 401, 403, 404}:
        return DenseErrorCode.CONFIGURATION_INVALID, DenseDiagnosticCode.HTTP_OTHER, False
    return DenseErrorCode.UNAVAILABLE, DenseDiagnosticCode.HTTP_OTHER, False


class OllamaDenseAdapter:
    """Exact one-batch Ollama adapter; it cannot create a real HTTP client."""

    def __init__(
        self,
        *,
        config: DenseEmbeddingConfig,
        endpoint: TrustedOllamaEndpoint,
        transport: OllamaTransport,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            type(config) is not DenseEmbeddingConfig
            or type(endpoint) is not TrustedOllamaEndpoint
            or config.provider != DENSE_PROVIDER
            or config.model_alias != DENSE_MODEL_ALIAS
            or config.dimensions != DENSE_DIMENSIONS
            or not callable(getattr(transport, "post", None))
            or not callable(sleep)
            or not callable(monotonic)
        ):
            raise DenseEmbeddingError(
                DenseErrorCode.CONFIGURATION_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
            )
        self.config = config
        self._endpoint = endpoint
        self._transport = transport
        self._sleep = sleep
        self._monotonic = monotonic

    def _time(self) -> float:
        try:
            value = self._monotonic()
        except Exception:
            raise DenseEmbeddingError(
                DenseErrorCode.INTERNAL_ERROR,
                diagnostic_code=DenseDiagnosticCode.BATCH_TIMEOUT,
            ) from None
        if type(value) not in (int, float) or not float("-inf") < float(value) < float("inf"):
            raise DenseEmbeddingError(
                DenseErrorCode.INTERNAL_ERROR,
                diagnostic_code=DenseDiagnosticCode.BATCH_TIMEOUT,
            )
        return float(value)

    def _wire_body(self, request: DenseEmbeddingRequest) -> bytes:
        try:
            ordered_inputs = [item.input_bytes.decode("utf-8") for item in request.inputs]
            return json.dumps(
                {
                    "model": self.config.model_alias,
                    "input": ordered_inputs,
                    "truncate": False,
                    "keep_alive": OLLAMA_KEEP_ALIVE,
                },
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (UnicodeError, TypeError, ValueError):
            raise DenseEmbeddingError(
                DenseErrorCode.INPUT_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONTRACT,
                count=len(request.inputs),
            ) from None

    async def embed(self, request: DenseEmbeddingRequest) -> DenseEmbeddingResult:
        ensure_request_matches_config(request, self.config)
        body = self._wire_body(request)
        outbound = OllamaTransportRequest(
            url=self._endpoint.embed_url,
            body=body,
            timeout=OllamaTimeouts(),
        )
        deadline = self._time() + OLLAMA_BATCH_DEADLINE_SECONDS
        failure_code = DenseErrorCode.INTERNAL_ERROR
        failure_diagnostic = DenseDiagnosticCode.TRANSPORT

        for attempt in range(1, OLLAMA_TOTAL_ATTEMPTS + 1):
            remaining = deadline - self._time()
            if remaining <= 0:
                raise DenseEmbeddingError(
                    DenseErrorCode.TIMEOUT,
                    diagnostic_code=DenseDiagnosticCode.BATCH_TIMEOUT,
                    attempts=max(1, attempt - 1),
                    count=len(request.inputs),
                )
            response: OllamaTransportResponse | None = None
            retryable = False
            retry_hint: float | None = None
            try:
                response = await asyncio.wait_for(
                    self._transport.post(outbound),
                    timeout=remaining,
                )
                if type(response) is not OllamaTransportResponse:
                    raise DenseEmbeddingError(
                        DenseErrorCode.RESPONSE_INVALID,
                        diagnostic_code=DenseDiagnosticCode.SCHEMA,
                        attempts=attempt,
                        count=len(request.inputs),
                    )
            except OllamaConnectTimeout:
                failure_code = DenseErrorCode.TIMEOUT
                failure_diagnostic = DenseDiagnosticCode.CONNECT_TIMEOUT
                retryable = True
            except OllamaReadTimeout:
                failure_code = DenseErrorCode.TIMEOUT
                failure_diagnostic = DenseDiagnosticCode.READ_TIMEOUT
                retryable = True
            except OllamaWriteTimeout:
                raise DenseEmbeddingError(
                    DenseErrorCode.TIMEOUT,
                    diagnostic_code=DenseDiagnosticCode.WRITE_TIMEOUT,
                    attempts=attempt,
                    count=len(request.inputs),
                ) from None
            except OllamaPoolTimeout:
                raise DenseEmbeddingError(
                    DenseErrorCode.TIMEOUT,
                    diagnostic_code=DenseDiagnosticCode.POOL_TIMEOUT,
                    attempts=attempt,
                    count=len(request.inputs),
                ) from None
            except asyncio.TimeoutError:
                raise DenseEmbeddingError(
                    DenseErrorCode.TIMEOUT,
                    diagnostic_code=DenseDiagnosticCode.BATCH_TIMEOUT,
                    attempts=attempt,
                    count=len(request.inputs),
                ) from None
            except DenseEmbeddingError:
                raise
            except Exception:
                raise DenseEmbeddingError(
                    DenseErrorCode.INTERNAL_ERROR,
                    diagnostic_code=DenseDiagnosticCode.TRANSPORT,
                    attempts=attempt,
                    count=len(request.inputs),
                ) from None

            if response is not None:
                if self._time() > deadline:
                    raise DenseEmbeddingError(
                        DenseErrorCode.TIMEOUT,
                        diagnostic_code=DenseDiagnosticCode.BATCH_TIMEOUT,
                        attempts=attempt,
                        count=len(request.inputs),
                    )
                if response.status_code == 200:
                    return _parse_success(response.body, request, attempt=attempt)
                failure_code, failure_diagnostic, retryable = _status_failure(
                    response.status_code
                )
                if retryable:
                    retry_hint = _retry_after_seconds(response.retry_after)

            if not retryable or attempt == OLLAMA_TOTAL_ATTEMPTS:
                raise DenseEmbeddingError(
                    failure_code,
                    diagnostic_code=failure_diagnostic,
                    attempts=attempt,
                    count=len(request.inputs),
                )

            delay = retry_hint if retry_hint is not None else OLLAMA_RETRY_DELAYS[attempt - 1]
            if self._time() + delay > deadline:
                raise DenseEmbeddingError(
                    failure_code,
                    diagnostic_code=failure_diagnostic,
                    attempts=attempt,
                    count=len(request.inputs),
                )
            try:
                await self._sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception:
                raise DenseEmbeddingError(
                    DenseErrorCode.INTERNAL_ERROR,
                    diagnostic_code=DenseDiagnosticCode.TRANSPORT,
                    attempts=attempt,
                    count=len(request.inputs),
                ) from None

        raise DenseEmbeddingError(
            DenseErrorCode.INTERNAL_ERROR,
            diagnostic_code=DenseDiagnosticCode.TRANSPORT,
            attempts=OLLAMA_TOTAL_ATTEMPTS,
            count=len(request.inputs),
        )

    def __repr__(self) -> str:
        return "OllamaDenseAdapter(redacted)"


__all__ = [
    "OLLAMA_BATCH_DEADLINE_SECONDS",
    "OLLAMA_EMBED_PATH",
    "OLLAMA_KEEP_ALIVE",
    "OLLAMA_RETRY_DELAYS",
    "OLLAMA_TOTAL_ATTEMPTS",
    "OllamaConnectTimeout",
    "OllamaDenseAdapter",
    "OllamaPoolTimeout",
    "OllamaReadTimeout",
    "OllamaTimeouts",
    "OllamaTransport",
    "OllamaTransportRequest",
    "OllamaTransportResponse",
    "OllamaWriteTimeout",
    "TrustedOllamaEndpoint",
]
