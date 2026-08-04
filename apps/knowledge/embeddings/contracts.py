"""Pure provider-neutral contracts for WP-202 dense embeddings.

This module has no endpoint, HTTP client, settings, logging, filesystem, Django,
or provider SDK dependency.  Text is held only in explicitly redacted request
values; cache values and public errors cannot retain it by construction.
"""

from __future__ import annotations

import hashlib
import math
import re
import struct
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Annotated, Final, Literal, Protocol, Self, runtime_checkable

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from apps.knowledge.contracts import (
    ClosedCode,
    canonical_json_bytes,
    canonicalize_title,
    validate_structural_path,
)
from apps.knowledge.retrieval.contracts import DenseInputKind, DenseVectorCompatibility


DENSE_PROVIDER: Final = "ollama"
DENSE_MODEL_ALIAS: Final = "qwen3-embedding:0.6b"
DENSE_DIMENSIONS: Final = 1024
DENSE_DOCUMENT_INPUT_VERSION: Final = "dense-document-v1"
DENSE_QUERY_INPUT_VERSION: Final = "dense-query-v1"
DENSE_CACHE_KEY_SCHEMA_VERSION: Final = "dense-embedding-cache-key/1.0"
DENSE_FLOAT_ENCODING: Final = "ieee754-binary32-le"
DENSE_DEFAULT_BATCH_SIZE: Final = 16
DENSE_MAX_BATCH_SIZE: Final = 32
DENSE_DOCUMENT_MAX_BYTES: Final = 147_456
DENSE_QUERY_MAX_BYTES: Final = 4_096
DENSE_CACHE_MAX_TTL: Final = timedelta(days=7)
DENSE_QUERY_INSTRUCTION: Final = (
    "Retrieve authorized TestHub knowledge evidence relevant to the query. "
    "Match business meaning and exact identifiers; do not answer the query."
)

_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_PROVIDER_RE: Final = re.compile(r"^[a-z][a-z0-9_.-]{0,31}$", re.ASCII)


class DenseErrorCode(ClosedCode):
    CONFIGURATION_INVALID = "configuration_invalid"
    INPUT_INVALID = "input_invalid"
    INPUT_TOO_LARGE = "input_too_large"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    RESPONSE_INVALID = "response_invalid"
    DIMENSION_MISMATCH = "dimension_mismatch"
    NON_FINITE = "non_finite"
    MODEL_MISMATCH = "model_mismatch"
    INTERNAL_ERROR = "internal_error"


class DenseDiagnosticCode(ClosedCode):
    CONTRACT = "contract"
    UNICODE = "unicode"
    NUL = "nul"
    CANONICAL = "canonical"
    EMPTY = "empty"
    SIZE = "size"
    CONFIGURATION = "configuration"
    MODEL_IDENTITY = "model_identity"
    CACHE = "cache"
    CONNECT_TIMEOUT = "connect_timeout"
    READ_TIMEOUT = "read_timeout"
    WRITE_TIMEOUT = "write_timeout"
    POOL_TIMEOUT = "pool_timeout"
    BATCH_TIMEOUT = "batch_timeout"
    TRANSPORT = "transport"
    HTTP_408 = "http_408"
    HTTP_429 = "http_429"
    HTTP_502 = "http_502"
    HTTP_503 = "http_503"
    HTTP_504 = "http_504"
    HTTP_OTHER = "http_other"
    JSON = "json"
    SCHEMA = "schema"
    COUNT = "count"
    NUMBER = "number"
    DIMENSION = "dimension"
    FINITE = "finite"
    BINARY32 = "binary32"
    ZERO_VECTOR = "zero_vector"
    FAKE_SCRIPT = "fake_script"


class DenseEmbeddingError(RuntimeError):
    """Input-free public failure with a closed code and deterministic digest."""

    __slots__ = ("code", "digest", "attempts", "count", "diagnostic_code")

    def __init__(
        self,
        code: DenseErrorCode | str,
        *,
        diagnostic_code: DenseDiagnosticCode | str = DenseDiagnosticCode.CONTRACT,
        attempts: int | None = None,
        count: int | None = None,
    ) -> None:
        self.code = DenseErrorCode.parse(code)
        self.diagnostic_code = DenseDiagnosticCode.parse(diagnostic_code)
        if attempts is not None and (type(attempts) is not int or not 1 <= attempts <= 3):
            raise ValueError("Dense error attempt count is invalid.")
        if count is not None and (type(count) is not int or not 0 <= count <= DENSE_MAX_BATCH_SIZE):
            raise ValueError("Dense error item count is invalid.")
        self.attempts = attempts
        self.count = count
        digest_payload: dict[str, object] = {
            "schema_version": "dense-embedding-error/1.0",
            "code": self.code.value,
            "diagnostic_code": self.diagnostic_code.value,
        }
        if attempts is not None:
            digest_payload["attempts"] = attempts
        if count is not None:
            digest_payload["count"] = count
        self.digest = hashlib.sha256(canonical_json_bytes(digest_payload)).hexdigest()
        super().__init__(self.code.value)

    def as_safe_dict(self) -> dict[str, object]:
        value: dict[str, object] = {"code": self.code.value, "digest": self.digest}
        if self.attempts is not None:
            value["attempts"] = self.attempts
        if self.count is not None:
            value["count"] = self.count
        return value

    def __repr__(self) -> str:
        fields = [f"code={self.code.value!r}", f"digest={self.digest!r}"]
        if self.attempts is not None:
            fields.append(f"attempts={self.attempts}")
        if self.count is not None:
            fields.append(f"count={self.count}")
        return f"DenseEmbeddingError({', '.join(fields)})"


def _require_plain_string(value: object) -> str:
    if type(value) is not str:
        raise ValueError("A plain string is required.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("String is not valid Unicode.") from None
    return value


def _require_plain_integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("A plain integer is required.")
    return value


def _require_sha256(value: object) -> str:
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    raise ValueError("SHA-256 digest is invalid.")


def _require_provider(value: object) -> str:
    exact = _require_plain_string(value)
    if _PROVIDER_RE.fullmatch(exact) is None:
        raise ValueError("Dense provider is invalid.")
    return exact


ExactString = Annotated[str, BeforeValidator(_require_plain_string)]
StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$"),
    BeforeValidator(_require_sha256),
]
StrictPositiveInt = Annotated[
    int,
    Field(strict=True, ge=1, le=(1 << 31) - 1),
    BeforeValidator(_require_plain_integer),
]


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


def _normalize_unicode(value: object) -> str:
    try:
        exact = _require_plain_string(value)
    except ValueError:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_INVALID,
            diagnostic_code=DenseDiagnosticCode.UNICODE,
        ) from None
    if "\x00" in exact:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_INVALID,
            diagnostic_code=DenseDiagnosticCode.NUL,
        )
    normalized = exact.replace("\r\n", "\n").replace("\r", "\n")
    normalized = unicodedata.normalize("NFC", normalized)
    try:
        normalized.encode("utf-8")
    except UnicodeEncodeError:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_INVALID,
            diagnostic_code=DenseDiagnosticCode.UNICODE,
        ) from None
    return normalized


class DenseEmbeddingInput(_FrozenStrictContract):
    input_kind: DenseInputKind
    input_version: ExactString
    input_bytes: Annotated[bytes, Field(strict=True, min_length=1, repr=False)]
    input_sha256: StrictSha256
    canonical_query: str | None = Field(default=None, strict=True, repr=False)

    @field_validator("input_kind", mode="before")
    @classmethod
    def validate_input_kind(cls, value: object) -> DenseInputKind:
        return DenseInputKind.parse(value)

    @field_validator("canonical_query", mode="before")
    @classmethod
    def validate_canonical_query_string(cls, value: object) -> str | None:
        return None if value is None else _require_plain_string(value)

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        expected_version = (
            DENSE_DOCUMENT_INPUT_VERSION
            if self.input_kind is DenseInputKind.DOCUMENT
            else DENSE_QUERY_INPUT_VERSION
        )
        if self.input_version != expected_version:
            raise ValueError("Dense input version is invalid.")
        if hashlib.sha256(self.input_bytes).hexdigest() != self.input_sha256:
            raise ValueError("Dense input digest is invalid.")
        try:
            decoded = self.input_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Dense input encoding is invalid.") from None
        if (
            "\x00" in decoded
            or "\r" in decoded
            or unicodedata.normalize("NFC", decoded) != decoded
        ):
            raise ValueError("Dense input text is not canonical.")
        if self.input_kind is DenseInputKind.DOCUMENT:
            if self.canonical_query is not None or len(self.input_bytes) > DENSE_DOCUMENT_MAX_BYTES:
                raise ValueError("Dense document input is invalid.")
            if not decoded.startswith("Title: "):
                raise ValueError("Dense document input is invalid.")
            title, path_separator, remainder = decoded[7:].partition("\nPath: ")
            path, content_separator, content = remainder.partition("\nContent:\n")
            if (
                not path_separator
                or not content_separator
                or not content
                or content.endswith("\n")
            ):
                raise ValueError("Dense document input is invalid.")
            try:
                if canonicalize_title(title) != title or validate_structural_path(path) != path:
                    raise ValueError
            except ValueError:
                raise ValueError("Dense document input is invalid.") from None
        else:
            if self.canonical_query is None:
                raise ValueError("Dense query input is invalid.")
            query_bytes = self.canonical_query.encode("utf-8")
            if (
                not query_bytes
                or len(query_bytes) > DENSE_QUERY_MAX_BYTES
                or "\x00" in self.canonical_query
                or "\r" in self.canonical_query
                or self.canonical_query.strip() != self.canonical_query
                or unicodedata.normalize("NFC", self.canonical_query) != self.canonical_query
                or decoded
                != (
                    f"Instruct: {DENSE_QUERY_INSTRUCTION}\n"
                    f"Query:\n{self.canonical_query}"
                )
            ):
                raise ValueError("Dense query input is invalid.")
        return self


def build_dense_document_input(
    *,
    title: object,
    structural_path: object,
    text: object,
) -> DenseEmbeddingInput:
    normalized_title = _normalize_unicode(title)
    normalized_path = _normalize_unicode(structural_path)
    normalized_text = _normalize_unicode(text)
    if (
        normalized_title != title
        or normalized_path != structural_path
        or normalized_text != text
        or not normalized_text
        or normalized_text.endswith("\n")
    ):
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_INVALID,
            diagnostic_code=DenseDiagnosticCode.CANONICAL,
        )
    try:
        if canonicalize_title(normalized_title) != normalized_title:
            raise ValueError
        if validate_structural_path(normalized_path) != normalized_path:
            raise ValueError
    except ValueError:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_INVALID,
            diagnostic_code=DenseDiagnosticCode.CANONICAL,
        ) from None
    rendered = (
        f"Title: {normalized_title}\n"
        f"Path: {normalized_path}\n"
        f"Content:\n{normalized_text}"
    ).encode("utf-8")
    if len(rendered) > DENSE_DOCUMENT_MAX_BYTES:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_TOO_LARGE,
            diagnostic_code=DenseDiagnosticCode.SIZE,
        )
    return DenseEmbeddingInput(
        input_kind=DenseInputKind.DOCUMENT,
        input_version=DENSE_DOCUMENT_INPUT_VERSION,
        input_bytes=rendered,
        input_sha256=hashlib.sha256(rendered).hexdigest(),
    )


def build_dense_query_input(query: object) -> DenseEmbeddingInput:
    normalized = _normalize_unicode(query).strip()
    normalized = unicodedata.normalize("NFC", normalized)
    query_bytes = normalized.encode("utf-8")
    if not query_bytes:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_INVALID,
            diagnostic_code=DenseDiagnosticCode.EMPTY,
        )
    if len(query_bytes) > DENSE_QUERY_MAX_BYTES:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_TOO_LARGE,
            diagnostic_code=DenseDiagnosticCode.SIZE,
        )
    rendered = (
        f"Instruct: {DENSE_QUERY_INSTRUCTION}\n"
        f"Query:\n{normalized}"
    ).encode("utf-8")
    return DenseEmbeddingInput(
        input_kind=DenseInputKind.QUERY,
        input_version=DENSE_QUERY_INPUT_VERSION,
        input_bytes=rendered,
        input_sha256=hashlib.sha256(rendered).hexdigest(),
        canonical_query=normalized,
    )


class DenseEmbeddingConfig(_FrozenStrictContract):
    provider: Annotated[
        Literal[DENSE_PROVIDER],
        BeforeValidator(_require_plain_string),
    ] = DENSE_PROVIDER
    model_alias: Annotated[
        Literal[DENSE_MODEL_ALIAS],
        BeforeValidator(_require_plain_string),
    ] = DENSE_MODEL_ALIAS
    model_fingerprint: StrictSha256
    dimensions: Annotated[
        Literal[DENSE_DIMENSIONS],
        BeforeValidator(_require_plain_integer),
    ] = DENSE_DIMENSIONS
    batch_size: Annotated[
        int,
        Field(strict=True, ge=1, le=DENSE_MAX_BATCH_SIZE),
        BeforeValidator(_require_plain_integer),
    ] = DENSE_DEFAULT_BATCH_SIZE

    @property
    def compatibility_hash(self) -> str:
        dense_contract = DenseVectorCompatibility(
            model_fingerprint=self.model_fingerprint
        ).model_dump(mode="json")
        return hashlib.sha256(
            canonical_json_bytes(
                {
                    "schema_version": "dense-vector-compatibility/1.0",
                    "dense": dense_contract,
                }
            )
        ).hexdigest()


class DenseEmbeddingRequest(_FrozenStrictContract):
    provider: Annotated[ExactString, BeforeValidator(_require_provider)]
    model_alias: Annotated[str, Field(strict=True, min_length=1, max_length=128)]
    model_fingerprint: StrictSha256
    dimensions: StrictPositiveInt
    inputs: tuple[DenseEmbeddingInput, ...] = Field(repr=False)

    @field_validator("inputs", mode="before")
    @classmethod
    def validate_inputs(cls, value: object) -> tuple[DenseEmbeddingInput, ...]:
        if type(value) is not tuple or not 1 <= len(value) <= DENSE_MAX_BATCH_SIZE:
            raise ValueError("Dense request batch is invalid.")
        if any(type(item) is not DenseEmbeddingInput for item in value):
            raise ValueError("Dense request input is invalid.")
        kinds = {(item.input_kind, item.input_version) for item in value}
        if len(kinds) != 1:
            raise ValueError("Dense request input kinds are mixed.")
        return value

    @classmethod
    def from_config(
        cls,
        config: DenseEmbeddingConfig,
        *,
        inputs: tuple[DenseEmbeddingInput, ...],
    ) -> DenseEmbeddingRequest:
        if type(config) is not DenseEmbeddingConfig:
            raise DenseEmbeddingError(
                DenseErrorCode.CONFIGURATION_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
            )
        if type(inputs) is not tuple or not 1 <= len(inputs) <= config.batch_size:
            raise DenseEmbeddingError(
                DenseErrorCode.INPUT_INVALID,
                diagnostic_code=DenseDiagnosticCode.COUNT,
                count=len(inputs) if type(inputs) is tuple and len(inputs) <= DENSE_MAX_BATCH_SIZE else None,
            )
        try:
            return cls(
                provider=config.provider,
                model_alias=config.model_alias,
                model_fingerprint=config.model_fingerprint,
                dimensions=config.dimensions,
                inputs=inputs,
            )
        except Exception:
            raise DenseEmbeddingError(
                DenseErrorCode.INPUT_INVALID,
                diagnostic_code=DenseDiagnosticCode.CONTRACT,
                count=len(inputs),
            ) from None


class DenseVector(_FrozenStrictContract):
    dimensions: StrictPositiveInt
    binary: Annotated[bytes, Field(strict=True, min_length=4, repr=False)]
    vector_sha256: StrictSha256

    @model_validator(mode="after")
    def validate_vector(self) -> Self:
        if len(self.binary) != self.dimensions * 4:
            raise ValueError("Dense vector binary length is invalid.")
        if hashlib.sha256(self.binary).hexdigest() != self.vector_sha256:
            raise ValueError("Dense vector digest is invalid.")
        values = tuple(item[0] for item in struct.iter_unpack("<f", self.binary))
        if len(values) != self.dimensions or any(not math.isfinite(item) for item in values):
            raise ValueError("Dense vector is non-finite.")
        if math.hypot(*values) <= 0.0:
            raise ValueError("Dense vector norm is invalid.")
        return self

    @property
    def values(self) -> tuple[float, ...]:
        return tuple(item[0] for item in struct.iter_unpack("<f", self.binary))

    @classmethod
    def from_values(
        cls,
        values: object,
        *,
        expected_dimensions: int = DENSE_DIMENSIONS,
    ) -> DenseVector:
        if type(values) not in (list, tuple) or len(values) != expected_dimensions:
            raise DenseEmbeddingError(
                DenseErrorCode.DIMENSION_MISMATCH,
                diagnostic_code=DenseDiagnosticCode.DIMENSION,
            )
        output = bytearray()
        for value in values:
            if type(value) not in (int, float):
                raise DenseEmbeddingError(
                    DenseErrorCode.RESPONSE_INVALID,
                    diagnostic_code=DenseDiagnosticCode.NUMBER,
                )
            try:
                converted = float(value)
            except (OverflowError, TypeError, ValueError):
                raise DenseEmbeddingError(
                    DenseErrorCode.NON_FINITE,
                    diagnostic_code=DenseDiagnosticCode.FINITE,
                ) from None
            if not math.isfinite(converted):
                raise DenseEmbeddingError(
                    DenseErrorCode.NON_FINITE,
                    diagnostic_code=DenseDiagnosticCode.FINITE,
                )
            try:
                encoded = struct.pack("<f", converted)
                binary32 = struct.unpack("<f", encoded)[0]
            except (OverflowError, struct.error):
                raise DenseEmbeddingError(
                    DenseErrorCode.NON_FINITE,
                    diagnostic_code=DenseDiagnosticCode.BINARY32,
                ) from None
            if not math.isfinite(binary32):
                raise DenseEmbeddingError(
                    DenseErrorCode.NON_FINITE,
                    diagnostic_code=DenseDiagnosticCode.BINARY32,
                )
            output.extend(encoded)
        binary = bytes(output)
        binary_values = tuple(item[0] for item in struct.iter_unpack("<f", binary))
        if math.hypot(*binary_values) <= 0.0:
            raise DenseEmbeddingError(
                DenseErrorCode.RESPONSE_INVALID,
                diagnostic_code=DenseDiagnosticCode.ZERO_VECTOR,
            )
        return cls(
            dimensions=expected_dimensions,
            binary=binary,
            vector_sha256=hashlib.sha256(binary).hexdigest(),
        )


class DenseEmbeddingResult(_FrozenStrictContract):
    provider: Annotated[ExactString, BeforeValidator(_require_provider)]
    model_alias: Annotated[str, Field(strict=True, min_length=1, max_length=128)]
    model_fingerprint: StrictSha256
    dimensions: StrictPositiveInt
    input_sha256s: tuple[StrictSha256, ...]
    vectors: tuple[DenseVector, ...] = Field(repr=False)

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        if not self.vectors or len(self.input_sha256s) != len(self.vectors):
            raise ValueError("Dense result count is invalid.")
        if any(vector.dimensions != self.dimensions for vector in self.vectors):
            raise ValueError("Dense result dimensions are invalid.")
        return self

    @classmethod
    def from_request(
        cls,
        request: DenseEmbeddingRequest,
        *,
        vectors: tuple[DenseVector, ...],
    ) -> DenseEmbeddingResult:
        if type(request) is not DenseEmbeddingRequest or type(vectors) is not tuple:
            raise DenseEmbeddingError(
                DenseErrorCode.INTERNAL_ERROR,
                diagnostic_code=DenseDiagnosticCode.CONTRACT,
            )
        try:
            return cls(
                provider=request.provider,
                model_alias=request.model_alias,
                model_fingerprint=request.model_fingerprint,
                dimensions=request.dimensions,
                input_sha256s=tuple(item.input_sha256 for item in request.inputs),
                vectors=vectors,
            )
        except Exception:
            raise DenseEmbeddingError(
                DenseErrorCode.RESPONSE_INVALID,
                diagnostic_code=DenseDiagnosticCode.COUNT,
                count=len(vectors) if len(vectors) <= DENSE_MAX_BATCH_SIZE else None,
            ) from None


class DenseCacheIdentity(_FrozenStrictContract):
    schema_version: Annotated[
        Literal[DENSE_CACHE_KEY_SCHEMA_VERSION],
        BeforeValidator(_require_plain_string),
    ] = DENSE_CACHE_KEY_SCHEMA_VERSION
    input_kind: DenseInputKind
    input_version: ExactString
    provider: Annotated[ExactString, BeforeValidator(_require_provider)]
    model_alias: Annotated[str, Field(strict=True, min_length=1, max_length=128)]
    model_fingerprint: StrictSha256
    dimensions: StrictPositiveInt
    input_sha256: StrictSha256

    @field_validator("input_kind", mode="before")
    @classmethod
    def validate_input_kind(cls, value: object) -> DenseInputKind:
        return DenseInputKind.parse(value)

    @model_validator(mode="after")
    def validate_version(self) -> Self:
        expected = (
            DENSE_DOCUMENT_INPUT_VERSION
            if self.input_kind is DenseInputKind.DOCUMENT
            else DENSE_QUERY_INPUT_VERSION
        )
        if self.input_version != expected:
            raise ValueError("Dense cache input version is invalid.")
        return self

    def canonical_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "input_kind": self.input_kind.value,
            "input_version": self.input_version,
            "provider": self.provider,
            "model_alias": self.model_alias,
            "model_fingerprint": self.model_fingerprint,
            "dimensions": self.dimensions,
            "input_sha256": self.input_sha256,
        }

    @property
    def cache_key(self) -> str:
        return hashlib.sha256(canonical_json_bytes(self.canonical_payload())).hexdigest()

    @classmethod
    def from_config_input(
        cls,
        config: DenseEmbeddingConfig,
        input_value: DenseEmbeddingInput,
    ) -> DenseCacheIdentity:
        if type(config) is not DenseEmbeddingConfig or type(input_value) is not DenseEmbeddingInput:
            raise DenseEmbeddingError(
                DenseErrorCode.INTERNAL_ERROR,
                diagnostic_code=DenseDiagnosticCode.CACHE,
            )
        return cls(
            input_kind=input_value.input_kind,
            input_version=input_value.input_version,
            provider=config.provider,
            model_alias=config.model_alias,
            model_fingerprint=config.model_fingerprint,
            dimensions=config.dimensions,
            input_sha256=input_value.input_sha256,
        )


def _utc_datetime(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Dense cache time is invalid.")
    return value.astimezone(timezone.utc)


class DenseCacheValue(_FrozenStrictContract):
    vector_binary: Annotated[bytes, Field(strict=True, min_length=4, repr=False)]
    vector_sha256: StrictSha256
    created_at: datetime
    expires_at: datetime
    compatibility_hash: StrictSha256

    @field_validator("created_at", "expires_at")
    @classmethod
    def validate_datetime(cls, value: datetime) -> datetime:
        return _utc_datetime(value)

    @model_validator(mode="after")
    def validate_cache_value(self) -> Self:
        if not self.created_at < self.expires_at:
            raise ValueError("Dense cache lifetime is invalid.")
        if self.expires_at - self.created_at > DENSE_CACHE_MAX_TTL:
            raise ValueError("Dense cache lifetime is too long.")
        if hashlib.sha256(self.vector_binary).hexdigest() != self.vector_sha256:
            raise ValueError("Dense cache vector digest is invalid.")
        return self

    def vector(self, *, dimensions: int) -> DenseVector:
        return DenseVector(
            dimensions=dimensions,
            binary=self.vector_binary,
            vector_sha256=self.vector_sha256,
        )


@runtime_checkable
class DenseEmbeddingAdapter(Protocol):
    config: DenseEmbeddingConfig

    async def embed(self, request: DenseEmbeddingRequest) -> DenseEmbeddingResult:
        ...


@runtime_checkable
class DenseEmbeddingCache(Protocol):
    async def get(self, cache_key: str) -> DenseCacheValue | None:
        ...

    async def put(self, cache_key: str, value: DenseCacheValue) -> None:
        ...


def ensure_request_matches_config(
    request: DenseEmbeddingRequest,
    config: DenseEmbeddingConfig,
) -> None:
    if type(request) is not DenseEmbeddingRequest or type(config) is not DenseEmbeddingConfig:
        raise DenseEmbeddingError(
            DenseErrorCode.CONFIGURATION_INVALID,
            diagnostic_code=DenseDiagnosticCode.CONFIGURATION,
        )
    if (
        request.provider != config.provider
        or request.model_alias != config.model_alias
        or request.model_fingerprint != config.model_fingerprint
        or request.dimensions != config.dimensions
    ):
        raise DenseEmbeddingError(
            DenseErrorCode.MODEL_MISMATCH,
            diagnostic_code=DenseDiagnosticCode.MODEL_IDENTITY,
            count=len(request.inputs),
        )
    if len(request.inputs) > config.batch_size:
        raise DenseEmbeddingError(
            DenseErrorCode.INPUT_INVALID,
            diagnostic_code=DenseDiagnosticCode.COUNT,
            count=len(request.inputs),
        )


def ensure_result_matches_request(
    result: DenseEmbeddingResult,
    request: DenseEmbeddingRequest,
) -> None:
    if type(result) is not DenseEmbeddingResult:
        raise DenseEmbeddingError(
            DenseErrorCode.RESPONSE_INVALID,
            diagnostic_code=DenseDiagnosticCode.CONTRACT,
            count=len(request.inputs),
        )
    if (
        result.provider != request.provider
        or result.model_alias != request.model_alias
        or result.model_fingerprint != request.model_fingerprint
        or result.dimensions != request.dimensions
    ):
        raise DenseEmbeddingError(
            DenseErrorCode.MODEL_MISMATCH,
            diagnostic_code=DenseDiagnosticCode.MODEL_IDENTITY,
            count=len(request.inputs),
        )
    expected_hashes = tuple(item.input_sha256 for item in request.inputs)
    if result.input_sha256s != expected_hashes or len(result.vectors) != len(request.inputs):
        raise DenseEmbeddingError(
            DenseErrorCode.RESPONSE_INVALID,
            diagnostic_code=DenseDiagnosticCode.COUNT,
            count=len(result.vectors) if len(result.vectors) <= DENSE_MAX_BATCH_SIZE else None,
        )


__all__ = [
    "DENSE_CACHE_KEY_SCHEMA_VERSION",
    "DENSE_CACHE_MAX_TTL",
    "DENSE_DEFAULT_BATCH_SIZE",
    "DENSE_DIMENSIONS",
    "DENSE_DOCUMENT_INPUT_VERSION",
    "DENSE_DOCUMENT_MAX_BYTES",
    "DENSE_FLOAT_ENCODING",
    "DENSE_MAX_BATCH_SIZE",
    "DENSE_MODEL_ALIAS",
    "DENSE_PROVIDER",
    "DENSE_QUERY_INPUT_VERSION",
    "DENSE_QUERY_INSTRUCTION",
    "DENSE_QUERY_MAX_BYTES",
    "DenseCacheIdentity",
    "DenseCacheValue",
    "DenseDiagnosticCode",
    "DenseEmbeddingAdapter",
    "DenseEmbeddingCache",
    "DenseEmbeddingConfig",
    "DenseEmbeddingError",
    "DenseEmbeddingInput",
    "DenseEmbeddingRequest",
    "DenseEmbeddingResult",
    "DenseErrorCode",
    "DenseVector",
    "build_dense_document_input",
    "build_dense_query_input",
    "ensure_request_matches_config",
    "ensure_result_matches_request",
]
