"""Provider-neutral, single-attempt reranker contracts and offline fake."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Annotated, Final, Protocol, runtime_checkable

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from apps.knowledge.contracts import ClosedCode, canonical_json_bytes
from apps.knowledge.embeddings.contracts import (
    DENSE_QUERY_MAX_BYTES,
    DenseEmbeddingInput,
)


MAX_RERANKER_DOCUMENTS: Final = 80
MAX_RERANKER_TOP_N: Final = 20
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
_SHA256_RE: Final = re.compile(SHA256_PATTERN, re.ASCII)


class RerankerErrorCode(ClosedCode):
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    INPUT_TOO_LARGE = "input_too_large"
    MODEL_MISMATCH = "model_mismatch"
    RESPONSE_INVALID = "response_invalid"
    POLICY_REJECTED = "policy_rejected"
    INTERNAL_ERROR = "internal_error"


class RerankerError(RuntimeError):
    """Input-free adapter failure; provider response and document text are absent."""

    __slots__ = ("code", "digest", "count")

    def __init__(
        self,
        code: RerankerErrorCode | str,
        *,
        count: int | None = None,
    ) -> None:
        self.code = RerankerErrorCode.parse(code)
        if count is not None and (
            type(count) is not int or not 0 <= count <= MAX_RERANKER_DOCUMENTS
        ):
            raise ValueError("Reranker error count is invalid.")
        self.count = count
        payload: dict[str, object] = {
            "schema_version": "reranker-error/1.0",
            "code": self.code.value,
        }
        if count is not None:
            payload["count"] = count
        self.digest = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
        super().__init__(self.code.value)

    def __repr__(self) -> str:
        return (
            f"RerankerError(code={self.code.value!r}, digest={self.digest!r}, "
            f"count={self.count!r})"
        )


def _plain_string(value: object) -> str:
    if type(value) is not str:
        raise ValueError("A plain string is required.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("String is not valid Unicode.") from None
    return value


def _sha256(value: object) -> str:
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    raise ValueError("Chunk UID is invalid.")


def _plain_integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("A plain integer is required.")
    return value


def _finite_score(value: object) -> float:
    if type(value) not in {int, float}:
        raise ValueError("Reranker score is invalid.")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("Reranker score is invalid.")
    return converted


StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
    BeforeValidator(_sha256),
]
StrictFiniteScore = Annotated[
    float,
    Field(strict=True, allow_inf_nan=False),
    BeforeValidator(_finite_score),
]
StrictIndex = Annotated[
    int,
    Field(strict=True, ge=0, le=MAX_RERANKER_DOCUMENTS - 1),
    BeforeValidator(_plain_integer),
]
StrictTopN = Annotated[
    int,
    Field(strict=True, ge=1, le=MAX_RERANKER_TOP_N),
    BeforeValidator(_plain_integer),
]


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class RerankerDocument(_FrozenStrictContract):
    chunk_uid: StrictSha256
    dense_input: DenseEmbeddingInput = Field(repr=False)

    @field_validator("dense_input", mode="before")
    @classmethod
    def validate_dense_input(cls, value: object) -> DenseEmbeddingInput:
        if (
            type(value) is not DenseEmbeddingInput
            or value.input_kind.value != "document"
            or value.input_version != "dense-document-v1"
            or value.canonical_query is not None
        ):
            raise ValueError("Reranker document input is invalid.")
        return value

    @property
    def document_text(self) -> str:
        return self.dense_input.input_bytes.decode("utf-8")


class RerankerRequest(_FrozenStrictContract):
    canonical_query: str = Field(strict=True, repr=False)
    documents: tuple[RerankerDocument, ...] = Field(repr=False)
    top_n: StrictTopN

    @field_validator("canonical_query", mode="before")
    @classmethod
    def validate_query(cls, value: object) -> str:
        exact = _plain_string(value)
        if (
            not exact
            or exact.strip() != exact
            or "\x00" in exact
            or "\r" in exact
            or len(exact.encode("utf-8")) > DENSE_QUERY_MAX_BYTES
        ):
            raise ValueError("Reranker query is invalid.")
        return exact

    @field_validator("documents", mode="before")
    @classmethod
    def validate_documents(cls, value: object) -> tuple[RerankerDocument, ...]:
        if (
            type(value) is not tuple
            or not 1 <= len(value) <= MAX_RERANKER_DOCUMENTS
            or any(type(item) is not RerankerDocument for item in value)
        ):
            raise ValueError("Reranker documents are invalid.")
        chunk_uids = tuple(item.chunk_uid for item in value)
        if len(chunk_uids) != len(set(chunk_uids)):
            raise ValueError("Reranker documents contain a duplicate.")
        return value

    @model_validator(mode="after")
    def validate_top_n(self):
        if self.top_n > len(self.documents):
            raise ValueError("Reranker top_n exceeds document count.")
        return self


class RerankerScore(_FrozenStrictContract):
    index: StrictIndex
    relevance_score: StrictFiniteScore


class RerankerResponse(_FrozenStrictContract):
    items: tuple[RerankerScore, ...]

    @field_validator("items", mode="before")
    @classmethod
    def validate_items(cls, value: object) -> tuple[RerankerScore, ...]:
        if (
            type(value) is not tuple
            or not 1 <= len(value) <= MAX_RERANKER_TOP_N
            or any(type(item) is not RerankerScore for item in value)
        ):
            raise ValueError("Reranker response is invalid.")
        return value


@runtime_checkable
class RerankerAdapter(Protocol):
    async def rerank(self, request: RerankerRequest) -> RerankerResponse:
        ...


@dataclass(frozen=True, slots=True)
class RerankerFakeCall:
    query_sha256: str
    chunk_uids: tuple[str, ...]
    document_input_sha256s: tuple[str, ...]
    top_n: int


class DeterministicFakeReranker:
    """Single-attempt fake; call evidence contains no query or document body."""

    def __init__(
        self,
        *,
        responses: tuple[object, ...] = (),
        failures: tuple[RerankerErrorCode | str, ...] = (),
    ) -> None:
        if type(responses) is not tuple or type(failures) is not tuple:
            raise RerankerError(RerankerErrorCode.INTERNAL_ERROR)
        self._responses = list(responses)
        self._failures = [RerankerErrorCode.parse(item) for item in failures]
        self.calls: list[RerankerFakeCall] = []

    async def rerank(self, request: RerankerRequest) -> RerankerResponse:
        if type(request) is not RerankerRequest:
            raise RerankerError(RerankerErrorCode.POLICY_REJECTED)
        self.calls.append(
            RerankerFakeCall(
                query_sha256=hashlib.sha256(
                    request.canonical_query.encode("utf-8")
                ).hexdigest(),
                chunk_uids=tuple(item.chunk_uid for item in request.documents),
                document_input_sha256s=tuple(
                    item.dense_input.input_sha256 for item in request.documents
                ),
                top_n=request.top_n,
            )
        )
        if self._failures:
            raise RerankerError(
                self._failures.pop(0),
                count=len(request.documents),
            )
        if self._responses:
            return self._responses.pop(0)  # type: ignore[return-value]
        return RerankerResponse(
            items=tuple(
                RerankerScore(index=index, relevance_score=1.0 / (index + 1))
                for index in range(request.top_n)
            )
        )


__all__ = [
    "DeterministicFakeReranker",
    "MAX_RERANKER_DOCUMENTS",
    "MAX_RERANKER_TOP_N",
    "RerankerAdapter",
    "RerankerDocument",
    "RerankerError",
    "RerankerErrorCode",
    "RerankerFakeCall",
    "RerankerRequest",
    "RerankerResponse",
    "RerankerScore",
]
