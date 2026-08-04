"""Pure lexical-v1 Unicode tokenizer, frozen snapshot, and sparse encoder.

The module is deliberately independent from Django, settings, filesystems,
clients, and external services.  Raw input and token occurrences exist only in
explicit repr-hidden transient values; encoder results retain hashes, counts,
and the sparse vector but never the input text or tokens.
"""

from __future__ import annotations

import hashlib
import math
import struct
import unicodedata
from bisect import bisect_left
from collections import Counter
from itertools import groupby
from typing import (
    Annotated,
    Callable,
    Final,
    Literal,
    Protocol,
    Self,
    TypeAlias,
    runtime_checkable,
)

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from apps.knowledge.contracts import (
    MAX_PARSED_BLOCK_TEXT_BYTES,
    canonical_json_bytes,
    canonicalize_title,
    validate_structural_path,
)


LEXICAL_ENCODER_VERSION: Final = "lexical-v1"
LEXICAL_IDF_SCHEMA_VERSION: Final = "lexical-idf-snapshot/1.0"
LEXICAL_HASH_DOMAIN: Final = b"lexical-v1\x00"
LEXICAL_HASH_SPACE: Final = 1 << 32
LEXICAL_UNICODE_VERSION: Final = "15.0.0"
LEXICAL_QUERY_MAX_BYTES: Final = 4_096
MAX_LEXICAL_TOKEN_BYTES: Final = 1_024
MAX_IDF_SNAPSHOT_ENTRIES: Final = 5_000_000
MAX_IDF_SNAPSHOT_BYTES: Final = 128 * 1_024 * 1_024
MAX_SAFE_COUNTER: Final = (1 << 63) - 1
BM25_K1: Final = 1.2
BM25_B: Final = 0.75
BM25_K3: Final = 8.0


class LexicalContractError(ValueError):
    """Input-free public failure for a lexical-v1 primitive."""


class LexicalConfigurationError(LexicalContractError):
    """Safe failure raised when the frozen Unicode capability is unavailable."""


def _require_exact_string(value: object) -> str:
    if type(value) is not str:
        raise LexicalContractError("A plain string is required.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise LexicalContractError("String is not valid Unicode.") from None
    return value


def _require_exact_integer(value: object) -> int:
    if type(value) is not int:
        raise LexicalContractError("A plain integer is required.")
    return value


def _validated_positive_integer(value: object, *, message: str) -> int:
    exact = _require_exact_integer(value)
    if not 1 <= exact <= MAX_SAFE_COUNTER:
        raise LexicalContractError(message)
    return exact


def _validated_uint32(value: object) -> int:
    exact = _require_exact_integer(value)
    if not 0 <= exact < LEXICAL_HASH_SPACE:
        raise LexicalContractError("Lexical index is invalid.")
    return exact


def _validated_finite_weight(value: object) -> float:
    if type(value) not in {int, float}:
        raise LexicalContractError("Lexical weight must be a finite number.")
    converted = float(value)
    if not math.isfinite(converted) or converted < 0:
        raise LexicalContractError("Lexical weight must be a finite number.")
    return converted


def _validated_token(value: object) -> str:
    exact = _require_exact_string(value)
    encoded = exact.encode("utf-8")
    if not encoded or len(encoded) > MAX_LEXICAL_TOKEN_BYTES or "\x00" in exact:
        raise LexicalContractError("Lexical token is invalid.")
    return exact


def _validated_sha256(value: object) -> str:
    exact = _require_exact_string(value)
    if len(exact) != 64 or any(
        character not in "0123456789abcdef" for character in exact
    ):
        raise LexicalContractError("Lexical SHA-256 digest is invalid.")
    return exact


@runtime_checkable
class LexicalUnicodeData(Protocol):
    """Version-bound Unicode operations required by lexical-v1."""

    version: str

    def normalize(self, form: str, value: str) -> str:
        ...

    def casefold(self, value: str) -> str:
        ...

    def category(self, value: str) -> str:
        ...


class RuntimeLexicalUnicodeData:
    """Production binding to the running Python Unicode data."""

    version = unicodedata.unidata_version

    def normalize(self, form: str, value: str) -> str:
        return unicodedata.normalize(form, value)

    def casefold(self, value: str) -> str:
        return value.casefold()

    def category(self, value: str) -> str:
        return unicodedata.category(value)


_CJK_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x20000, 0x2EBEF),
    (0x30000, 0x323AF),
    (0x3040, 0x309F),
    (0x30A0, 0x30FF),
    (0x31F0, 0x31FF),
    (0x3100, 0x312F),
    (0x31A0, 0x31BF),
    (0x1100, 0x11FF),
    (0x3130, 0x318F),
    (0xA960, 0xA97F),
    (0xAC00, 0xD7AF),
    (0xD7B0, 0xD7FF),
)


def is_lexical_cjk_scalar(value: object) -> bool:
    """Return whether one exact Unicode scalar is in a frozen lexical range."""

    exact = _require_exact_string(value)
    if len(exact) != 1:
        raise LexicalContractError("A single Unicode scalar is required.")
    scalar = ord(exact)
    return any(start <= scalar <= end for start, end in _CJK_RANGES)


StrictPositiveInt = Annotated[
    int,
    Field(strict=True, ge=1, le=MAX_SAFE_COUNTER),
    BeforeValidator(_require_exact_integer),
]
StrictNonNegativeInt = Annotated[
    int,
    Field(strict=True, ge=0, le=MAX_SAFE_COUNTER),
    BeforeValidator(_require_exact_integer),
]
StrictUInt32 = Annotated[
    int,
    Field(strict=True, ge=0, lt=LEXICAL_HASH_SPACE),
    BeforeValidator(_validated_uint32),
]
StrictFiniteWeight = Annotated[
    float,
    Field(strict=True, ge=0, allow_inf_nan=False),
    BeforeValidator(_validated_finite_weight),
]
StrictSha256 = Annotated[str, BeforeValidator(_validated_sha256)]
LexicalInputKind: TypeAlias = Literal["document", "query"]
StrictLexicalInputKind = Annotated[
    LexicalInputKind,
    BeforeValidator(_require_exact_string),
]


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class LexicalInput(_FrozenStrictContract):
    """Canonical casefolded lexical input with text hidden from repr."""

    input_kind: StrictLexicalInputKind
    input_version: Annotated[
        Literal[LEXICAL_ENCODER_VERSION],
        BeforeValidator(_require_exact_string),
    ] = LEXICAL_ENCODER_VERSION
    input_bytes: Annotated[bytes, Field(strict=True, min_length=1, repr=False)]
    input_sha256: StrictSha256

    @model_validator(mode="after")
    def validate_input_identity(self) -> Self:
        if hashlib.sha256(self.input_bytes).hexdigest() != self.input_sha256:
            raise LexicalContractError("Lexical input digest is invalid.")
        try:
            decoded = self.input_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise LexicalContractError("Lexical input encoding is invalid.") from None
        if not decoded or "\x00" in decoded or "\r" in decoded:
            raise LexicalContractError("Lexical input text is invalid.")
        if self.input_kind == "document":
            title, title_separator, remainder = decoded.partition("\n")
            structural_path, path_separator, text = remainder.partition("\n")
            if (
                not title_separator
                or not path_separator
                or not title
                or not structural_path
                or not text
                or text.endswith("\n")
            ):
                raise LexicalContractError("Lexical document input is invalid.")
        return self


class LexicalTokenStream(_FrozenStrictContract):
    """Transient occurrence stream; tokens are deliberately repr-hidden."""

    tokens: tuple[str, ...] = Field(repr=False)
    occurrence_count: StrictNonNegativeInt
    dropped_oversize_count: StrictNonNegativeInt

    @field_validator("tokens", mode="before")
    @classmethod
    def validate_tokens(cls, value: object) -> tuple[str, ...]:
        if type(value) is not tuple:
            raise LexicalContractError("Lexical token stream is invalid.")
        return tuple(_validated_token(item) for item in value)

    @model_validator(mode="after")
    def validate_counts(self) -> Self:
        if self.occurrence_count != len(self.tokens):
            raise LexicalContractError("Lexical occurrence count is invalid.")
        return self


_ASCII_IDENTIFIER_SEPARATORS: Final = frozenset("._:/#-")


def _is_ascii_alnum(value: str) -> bool:
    scalar = ord(value)
    return (
        0x30 <= scalar <= 0x39
        or 0x41 <= scalar <= 0x5A
        or 0x61 <= scalar <= 0x7A
    )


def _is_ascii_letter(value: str) -> bool:
    scalar = ord(value)
    return 0x41 <= scalar <= 0x5A or 0x61 <= scalar <= 0x7A


def _is_ascii_digit(value: str) -> bool:
    scalar = ord(value)
    return 0x30 <= scalar <= 0x39


class LexicalV1Tokenizer:
    """Deterministic lexical-v1 input builder and occurrence tokenizer."""

    __slots__ = ("_unicode_data",)

    def __init__(self, *, unicode_data: LexicalUnicodeData | None = None) -> None:
        binding = RuntimeLexicalUnicodeData() if unicode_data is None else unicode_data
        try:
            version = binding.version
            operations = (
                binding.normalize,
                binding.casefold,
                binding.category,
            )
        except Exception:
            raise LexicalConfigurationError(
                "Lexical Unicode capability is invalid."
            ) from None
        if (
            type(version) is not str
            or version != LEXICAL_UNICODE_VERSION
            or any(not callable(operation) for operation in operations)
        ):
            raise LexicalConfigurationError(
                "Lexical Unicode capability version is invalid."
            )
        self._unicode_data = binding

    @property
    def unicode_version(self) -> str:
        return LEXICAL_UNICODE_VERSION

    def _normalize(self, value: str) -> str:
        try:
            normalized = self._unicode_data.normalize("NFC", value)
        except Exception:
            raise LexicalConfigurationError(
                "Lexical Unicode normalization failed."
            ) from None
        return self._validate_capability_string(normalized)

    def _casefold(self, value: str) -> str:
        try:
            folded = self._unicode_data.casefold(value)
        except Exception:
            raise LexicalConfigurationError(
                "Lexical Unicode casefold failed."
            ) from None
        return self._validate_capability_string(folded)

    def _category(self, value: str) -> str:
        try:
            category = self._unicode_data.category(value)
        except Exception:
            raise LexicalConfigurationError(
                "Lexical Unicode category lookup failed."
            ) from None
        if (
            type(category) is not str
            or len(category) != 2
            or category[0] not in "CLMNPSZ"
        ):
            raise LexicalConfigurationError(
                "Lexical Unicode category is invalid."
            )
        return category

    @staticmethod
    def _validate_capability_string(value: object) -> str:
        if type(value) is not str or "\x00" in value:
            raise LexicalConfigurationError(
                "Lexical Unicode capability returned invalid text."
            )
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise LexicalConfigurationError(
                "Lexical Unicode capability returned invalid text."
            ) from None
        return value

    def _canonical_lf_nfc(self, value: object) -> str:
        try:
            exact = _require_exact_string(value)
        except LexicalContractError:
            raise LexicalContractError("Lexical input is invalid.") from None
        if "\x00" in exact:
            raise LexicalContractError("Lexical input is invalid.")
        return self._normalize(exact.replace("\r\n", "\n").replace("\r", "\n"))

    def _lexical_normalize(self, value: str) -> str:
        return self._normalize(self._casefold(self._normalize(value)))

    @staticmethod
    def _make_input(*, input_kind: LexicalInputKind, value: str) -> LexicalInput:
        encoded = value.encode("utf-8")
        try:
            return LexicalInput(
                input_kind=input_kind,
                input_bytes=encoded,
                input_sha256=hashlib.sha256(encoded).hexdigest(),
            )
        except Exception:
            raise LexicalContractError("Lexical input contract is invalid.") from None

    def build_document_input(
        self,
        *,
        title: object,
        structural_path: object,
        text: object,
    ) -> LexicalInput:
        normalized_title = self._canonical_lf_nfc(title)
        normalized_path = self._canonical_lf_nfc(structural_path)
        normalized_text = self._canonical_lf_nfc(text)
        if (
            normalized_title != title
            or normalized_path != structural_path
            or normalized_text != text
            or not normalized_text
            or normalized_text.endswith("\n")
            or len(normalized_text.encode("utf-8")) > MAX_PARSED_BLOCK_TEXT_BYTES
        ):
            raise LexicalContractError("Lexical document input is invalid.")
        try:
            if canonicalize_title(normalized_title) != normalized_title:
                raise ValueError
            if validate_structural_path(normalized_path) != normalized_path:
                raise ValueError
        except ValueError:
            raise LexicalContractError("Lexical document input is invalid.") from None
        rendered = self._lexical_normalize(
            normalized_title + "\n" + normalized_path + "\n" + normalized_text
        )
        return self._make_input(input_kind="document", value=rendered)

    def build_query_input(self, query: object) -> LexicalInput:
        normalized = self._canonical_lf_nfc(query)
        if (
            normalized != query
            or normalized.strip() != normalized
            or not normalized
            or len(normalized.encode("utf-8")) > LEXICAL_QUERY_MAX_BYTES
        ):
            raise LexicalContractError("Lexical query input is invalid.")
        rendered = self._lexical_normalize(normalized)
        return self._make_input(input_kind="query", value=rendered)

    def _is_other_unicode_word_scalar(self, value: str) -> bool:
        return (
            not _is_ascii_alnum(value)
            and not is_lexical_cjk_scalar(value)
            and self._category(value)[0] in {"L", "N"}
        )

    @staticmethod
    def _identifier_components(run: str) -> tuple[str, ...]:
        components: list[str] = []
        start = 0
        for position, character in enumerate(run):
            if character in _ASCII_IDENTIFIER_SEPARATORS:
                components.append(run[start:position])
                start = position + 1
        components.append(run[start:])
        return tuple(component for component in components if component)

    @staticmethod
    def _letter_digit_components(run: str) -> tuple[str, ...]:
        boundaries = [0]
        for position in range(1, len(run)):
            previous = run[position - 1]
            current = run[position]
            if (
                _is_ascii_letter(previous)
                and _is_ascii_digit(current)
            ) or (
                _is_ascii_digit(previous)
                and _is_ascii_letter(current)
            ):
                boundaries.append(position)
        if len(boundaries) == 1:
            return ()
        boundaries.append(len(run))
        return tuple(
            run[boundaries[index] : boundaries[index + 1]]
            for index in range(len(boundaries) - 1)
        )

    def tokenize(self, input_value: LexicalInput) -> LexicalTokenStream:
        if type(input_value) is not LexicalInput:
            raise LexicalContractError("Lexical input is invalid.")
        try:
            value = input_value.input_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise LexicalContractError("Lexical input encoding is invalid.") from None
        if self._lexical_normalize(value) != value:
            raise LexicalContractError("Lexical input is not canonical.")

        tokens: list[str] = []
        dropped_oversize_count = 0

        def emit(candidate: str) -> None:
            nonlocal dropped_oversize_count
            if len(candidate.encode("utf-8")) > MAX_LEXICAL_TOKEN_BYTES:
                dropped_oversize_count += 1
                if dropped_oversize_count > MAX_SAFE_COUNTER:
                    raise LexicalContractError(
                        "Lexical dropped token count is invalid."
                    )
                return
            tokens.append(candidate)

        position = 0
        while position < len(value):
            character = value[position]
            if is_lexical_cjk_scalar(character):
                end = position + 1
                while end < len(value) and is_lexical_cjk_scalar(value[end]):
                    end += 1
                run = value[position:end]
                for scalar in run:
                    emit("c1:" + scalar)
                for pair_position in range(len(run) - 1):
                    emit("c2:" + run[pair_position : pair_position + 2])
                position = end
                continue

            if _is_ascii_alnum(character):
                end = position + 1
                while end < len(value):
                    current = value[end]
                    if _is_ascii_alnum(current):
                        end += 1
                        continue
                    if (
                        current in _ASCII_IDENTIFIER_SEPARATORS
                        and _is_ascii_alnum(value[end - 1])
                        and end + 1 < len(value)
                        and _is_ascii_alnum(value[end + 1])
                    ):
                        end += 1
                        continue
                    break
                run = value[position:end]
                if any(
                    separator in run for separator in _ASCII_IDENTIFIER_SEPARATORS
                ):
                    emit("i:" + run)
                    for component in self._identifier_components(run):
                        emit("w:" + component)
                else:
                    emit("w:" + run)
                    for component in self._letter_digit_components(run):
                        emit("w:" + component)
                position = end
                continue

            if self._is_other_unicode_word_scalar(character):
                end = position + 1
                while end < len(value) and self._is_other_unicode_word_scalar(
                    value[end]
                ):
                    end += 1
                emit("w:" + value[position:end])
                position = end
                continue

            position += 1

        return LexicalTokenStream(
            tokens=tuple(tokens),
            occurrence_count=len(tokens),
            dropped_oversize_count=dropped_oversize_count,
        )


class LexicalIDFSnapshot(_FrozenStrictContract):
    schema_version: Annotated[
        Literal[LEXICAL_IDF_SCHEMA_VERSION],
        BeforeValidator(_require_exact_string),
    ] = LEXICAL_IDF_SCHEMA_VERSION
    encoder_version: Annotated[
        Literal[LEXICAL_ENCODER_VERSION],
        BeforeValidator(_require_exact_string),
    ] = LEXICAL_ENCODER_VERSION
    document_count: StrictPositiveInt
    document_length_sum: StrictPositiveInt
    index_document_frequency: tuple[tuple[StrictUInt32, StrictPositiveInt], ...]

    @field_validator("index_document_frequency", mode="before")
    @classmethod
    def validate_frequency_shape(
        cls,
        value: object,
    ) -> tuple[tuple[int, int], ...]:
        if (
            type(value) is not tuple
            or not value
            or len(value) > MAX_IDF_SNAPSHOT_ENTRIES
        ):
            raise LexicalContractError("IDF snapshot frequencies are invalid.")
        validated: list[tuple[int, int]] = []
        for item in value:
            if type(item) is not tuple or len(item) != 2:
                raise LexicalContractError("IDF snapshot frequencies are invalid.")
            index = _validated_uint32(item[0])
            frequency = _validated_positive_integer(
                item[1],
                message="IDF document frequency is invalid.",
            )
            validated.append((index, frequency))
        return tuple(validated)

    @model_validator(mode="after")
    def validate_frequency_semantics(self) -> Self:
        indices = tuple(item[0] for item in self.index_document_frequency)
        if indices != tuple(sorted(set(indices))):
            raise LexicalContractError(
                "IDF snapshot indices must be strictly increasing."
            )
        if any(
            frequency > self.document_count
            for _, frequency in self.index_document_frequency
        ):
            raise LexicalContractError(
                "IDF document frequency exceeds document count."
            )
        if sum(
            frequency for _, frequency in self.index_document_frequency
        ) > self.document_length_sum:
            raise LexicalContractError(
                "IDF frequencies exceed total document length."
            )
        return self

    def canonical_payload(self) -> dict[str, object]:
        payload = self.model_dump(mode="json")
        if type(payload) is not dict:
            raise LexicalContractError("IDF snapshot payload is invalid.")
        return payload

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(
            self.canonical_payload(),
            max_bytes=MAX_IDF_SNAPSHOT_BYTES,
        )

    @property
    def snapshot_sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()

    def document_frequency(self, index: object) -> int:
        validated = _validated_uint32(index)
        entries = self.index_document_frequency
        position = bisect_left(entries, (validated, -1))
        if position < len(entries) and entries[position][0] == validated:
            return entries[position][1]
        return 0


LexicalDigestFunction: TypeAlias = Callable[[bytes], bytes]


def _sha256_digest(material: bytes) -> bytes:
    return hashlib.sha256(material).digest()


def lexical_token_index(
    token: object,
    *,
    digest_function: LexicalDigestFunction | None = None,
) -> int:
    """Return uint32_be(SHA256("lexical-v1\\0" + UTF-8 token)[0:4])."""

    validated = _validated_token(token)
    digest = _sha256_digest if digest_function is None else digest_function
    if not callable(digest):
        raise LexicalContractError("Lexical digest function is invalid.")
    try:
        digest_bytes = digest(LEXICAL_HASH_DOMAIN + validated.encode("utf-8"))
    except Exception:
        raise LexicalContractError("Lexical digest function failed.") from None
    if type(digest_bytes) is not bytes or len(digest_bytes) != 32:
        raise LexicalContractError("Lexical digest function returned invalid bytes.")
    return int.from_bytes(digest_bytes[:4], byteorder="big", signed=False)


def bm25_document_term_weight(
    *,
    term_frequency: object,
    document_length: object,
    snapshot: LexicalIDFSnapshot,
) -> float:
    if type(snapshot) is not LexicalIDFSnapshot:
        raise LexicalContractError("IDF snapshot is invalid.")
    tf = _validated_positive_integer(
        term_frequency,
        message="Document term frequency is invalid.",
    )
    dl = _validated_positive_integer(
        document_length,
        message="Document length is invalid.",
    )
    if tf > dl:
        raise LexicalContractError("Document term frequency exceeds length.")
    average_length = snapshot.document_length_sum / snapshot.document_count
    if not math.isfinite(average_length) or average_length <= 0:
        raise LexicalContractError("IDF average document length is invalid.")
    denominator = tf + BM25_K1 * (
        1.0 - BM25_B + BM25_B * dl / average_length
    )
    if not math.isfinite(denominator) or denominator <= 0:
        raise LexicalContractError("Document BM25 denominator is invalid.")
    weight = tf * (BM25_K1 + 1.0) / denominator
    if not math.isfinite(weight) or weight < 0:
        raise LexicalContractError("Document BM25 weight is invalid.")
    return weight


def bm25_query_term_weight(
    *,
    index: object,
    query_term_frequency: object,
    snapshot: LexicalIDFSnapshot,
) -> float:
    if type(snapshot) is not LexicalIDFSnapshot:
        raise LexicalContractError("IDF snapshot is invalid.")
    validated_index = _validated_uint32(index)
    qtf = _validated_positive_integer(
        query_term_frequency,
        message="Query term frequency is invalid.",
    )
    document_frequency = snapshot.document_frequency(validated_index)
    numerator = snapshot.document_count - document_frequency + 0.5
    denominator = document_frequency + 0.5
    if numerator <= 0 or denominator <= 0:
        raise LexicalContractError("Query IDF inputs are invalid.")
    idf = math.log(1.0 + numerator / denominator)
    saturation_denominator = qtf + BM25_K3
    if not math.isfinite(idf) or saturation_denominator <= 0:
        raise LexicalContractError("Query BM25 denominator is invalid.")
    weight = idf * qtf * (BM25_K3 + 1.0) / saturation_denominator
    if not math.isfinite(weight) or weight < 0:
        raise LexicalContractError("Query BM25 weight is invalid.")
    return weight


def round_binary32(value: object) -> float:
    validated = _validated_finite_weight(value)
    try:
        encoded = struct.pack("<f", validated)
        rounded = struct.unpack("<f", encoded)[0]
    except (OverflowError, struct.error):
        raise LexicalContractError("Lexical weight does not fit binary32.") from None
    if not math.isfinite(rounded) or rounded < 0:
        raise LexicalContractError("Lexical binary32 weight is invalid.")
    return rounded


def binary32_little_endian_bytes(value: object) -> bytes:
    return struct.pack("<f", round_binary32(value))


class LexicalTokenWeight(_FrozenStrictContract):
    token: str
    index: StrictUInt32
    weight: StrictFiniteWeight

    @field_validator("token", mode="before")
    @classmethod
    def validate_token(cls, value: object) -> str:
        return _validated_token(value)


class SparseVectorPrimitive(_FrozenStrictContract):
    indices: tuple[StrictUInt32, ...]
    values: tuple[StrictFiniteWeight, ...]
    collision_count: StrictNonNegativeInt

    @field_validator("indices", mode="before")
    @classmethod
    def validate_indices(cls, value: object) -> tuple[int, ...]:
        if type(value) is not tuple:
            raise LexicalContractError("Sparse indices are invalid.")
        return tuple(_validated_uint32(item) for item in value)

    @field_validator("values", mode="before")
    @classmethod
    def validate_values(cls, value: object) -> tuple[float, ...]:
        if type(value) is not tuple:
            raise LexicalContractError("Sparse weights are invalid.")
        return tuple(_validated_finite_weight(item) for item in value)

    @model_validator(mode="after")
    def validate_vector_shape(self) -> Self:
        if len(self.indices) != len(self.values):
            raise LexicalContractError("Sparse vector lengths do not match.")
        if self.indices != tuple(sorted(set(self.indices))):
            raise LexicalContractError(
                "Sparse vector indices must be strictly increasing."
            )
        return self

    @property
    def value_bytes_le(self) -> tuple[bytes, ...]:
        return tuple(binary32_little_endian_bytes(value) for value in self.values)


class LexicalEncodingResult(_FrozenStrictContract):
    """Safe sparse result without raw lexical input or token retention."""

    input_kind: StrictLexicalInputKind
    input_sha256: StrictSha256
    vector: SparseVectorPrimitive
    token_occurrence_count: StrictNonNegativeInt
    unique_token_count: StrictNonNegativeInt
    collision_count: StrictNonNegativeInt
    dropped_oversize_count: StrictNonNegativeInt

    @field_validator("vector", mode="before")
    @classmethod
    def validate_vector(cls, value: object) -> SparseVectorPrimitive:
        if type(value) is not SparseVectorPrimitive:
            raise LexicalContractError("Lexical sparse vector is invalid.")
        return value

    @model_validator(mode="after")
    def validate_result_counts(self) -> Self:
        if (
            self.unique_token_count > self.token_occurrence_count
            or self.collision_count != self.vector.collision_count
            or self.unique_token_count
            != len(self.vector.indices) + self.collision_count
        ):
            raise LexicalContractError("Lexical encoding counts are invalid.")
        return self


def merge_lexical_token_weights(
    contributions: object,
) -> SparseVectorPrimitive:
    """Merge distinct token weights by index using fsum then one f32 round."""

    if type(contributions) is not tuple:
        raise LexicalContractError("Lexical token contributions are invalid.")
    if any(type(item) is not LexicalTokenWeight for item in contributions):
        raise LexicalContractError("Lexical token contributions are invalid.")
    tokens = tuple(item.token for item in contributions)
    if len(tokens) != len(set(tokens)):
        raise LexicalContractError(
            "Lexical token contributions contain a duplicate token."
        )

    ordered = tuple(sorted(contributions, key=lambda item: (item.index, item.token)))
    indices: list[int] = []
    values: list[float] = []
    collision_count = 0
    for index, group in groupby(ordered, key=lambda item: item.index):
        grouped = tuple(group)
        combined = math.fsum(item.weight for item in grouped)
        indices.append(index)
        values.append(round_binary32(combined))
        collision_count += len(grouped) - 1

    return SparseVectorPrimitive(
        indices=tuple(indices),
        values=tuple(values),
        collision_count=collision_count,
    )


class LexicalV1Encoder:
    """Pure document/query sparse encoder using one frozen IDF snapshot."""

    __slots__ = ("_digest_function", "_tokenizer")

    def __init__(
        self,
        *,
        unicode_data: LexicalUnicodeData | None = None,
        digest_function: LexicalDigestFunction | None = None,
    ) -> None:
        if digest_function is not None and not callable(digest_function):
            raise LexicalContractError("Lexical digest function is invalid.")
        self._tokenizer = LexicalV1Tokenizer(unicode_data=unicode_data)
        self._digest_function = digest_function

    @property
    def unicode_version(self) -> str:
        return self._tokenizer.unicode_version

    def build_document_input(
        self,
        *,
        title: object,
        structural_path: object,
        text: object,
    ) -> LexicalInput:
        return self._tokenizer.build_document_input(
            title=title,
            structural_path=structural_path,
            text=text,
        )

    def build_query_input(self, query: object) -> LexicalInput:
        return self._tokenizer.build_query_input(query)

    def tokenize(self, input_value: LexicalInput) -> LexicalTokenStream:
        return self._tokenizer.tokenize(input_value)

    def _index(self, token: str) -> int:
        return lexical_token_index(
            token,
            digest_function=self._digest_function,
        )

    def build_snapshot(
        self,
        document_inputs: object,
    ) -> LexicalIDFSnapshot:
        if type(document_inputs) is not tuple or not document_inputs:
            raise LexicalContractError("Lexical snapshot documents are invalid.")
        if any(
            type(item) is not LexicalInput or item.input_kind != "document"
            for item in document_inputs
        ):
            raise LexicalContractError("Lexical snapshot documents are invalid.")
        return self.build_snapshot_from_streams(
            tuple(self.tokenize(item) for item in document_inputs)
        )

    def build_snapshot_from_streams(
        self,
        document_streams: object,
    ) -> LexicalIDFSnapshot:
        if type(document_streams) is not tuple or not document_streams:
            raise LexicalContractError("Lexical snapshot streams are invalid.")
        if any(type(item) is not LexicalTokenStream for item in document_streams):
            raise LexicalContractError("Lexical snapshot streams are invalid.")
        document_count = len(document_streams)
        if document_count > MAX_SAFE_COUNTER:
            raise LexicalContractError("Lexical document count is invalid.")
        document_length_sum = sum(
            stream.occurrence_count for stream in document_streams
        )
        if not 1 <= document_length_sum <= MAX_SAFE_COUNTER:
            raise LexicalContractError("Lexical document length sum is invalid.")

        document_frequency: Counter[int] = Counter()
        for stream in document_streams:
            document_frequency.update({self._index(token) for token in stream.tokens})
        if not document_frequency:
            raise LexicalContractError("Lexical snapshot frequencies are empty.")
        try:
            return LexicalIDFSnapshot(
                document_count=document_count,
                document_length_sum=document_length_sum,
                index_document_frequency=tuple(sorted(document_frequency.items())),
            )
        except Exception:
            raise LexicalContractError("Lexical snapshot is invalid.") from None

    def _encode(
        self,
        input_value: LexicalInput,
        *,
        expected_kind: LexicalInputKind,
        snapshot: LexicalIDFSnapshot,
    ) -> LexicalEncodingResult:
        if (
            type(input_value) is not LexicalInput
            or input_value.input_kind != expected_kind
        ):
            raise LexicalContractError("Lexical input kind is invalid.")
        if type(snapshot) is not LexicalIDFSnapshot:
            raise LexicalContractError("IDF snapshot is invalid.")

        stream = self.tokenize(input_value)
        frequencies = Counter(stream.tokens)
        contributions: list[LexicalTokenWeight] = []
        for token in sorted(frequencies):
            frequency = frequencies[token]
            index = self._index(token)
            if expected_kind == "document":
                weight = bm25_document_term_weight(
                    term_frequency=frequency,
                    document_length=stream.occurrence_count,
                    snapshot=snapshot,
                )
            else:
                weight = bm25_query_term_weight(
                    index=index,
                    query_term_frequency=frequency,
                    snapshot=snapshot,
                )
            contributions.append(
                LexicalTokenWeight(
                    token=token,
                    index=index,
                    weight=weight,
                )
            )
        vector = merge_lexical_token_weights(tuple(contributions))
        try:
            return LexicalEncodingResult(
                input_kind=expected_kind,
                input_sha256=input_value.input_sha256,
                vector=vector,
                token_occurrence_count=stream.occurrence_count,
                unique_token_count=len(frequencies),
                collision_count=vector.collision_count,
                dropped_oversize_count=stream.dropped_oversize_count,
            )
        except Exception:
            raise LexicalContractError("Lexical encoding result is invalid.") from None

    def encode_document(
        self,
        input_value: LexicalInput,
        *,
        snapshot: LexicalIDFSnapshot,
    ) -> LexicalEncodingResult:
        return self._encode(
            input_value,
            expected_kind="document",
            snapshot=snapshot,
        )

    def encode_query(
        self,
        input_value: LexicalInput,
        *,
        snapshot: LexicalIDFSnapshot,
    ) -> LexicalEncodingResult:
        return self._encode(
            input_value,
            expected_kind="query",
            snapshot=snapshot,
        )


__all__ = [
    "BM25_B",
    "BM25_K1",
    "BM25_K3",
    "LEXICAL_ENCODER_VERSION",
    "LEXICAL_HASH_DOMAIN",
    "LEXICAL_HASH_SPACE",
    "LEXICAL_IDF_SCHEMA_VERSION",
    "LEXICAL_QUERY_MAX_BYTES",
    "LEXICAL_UNICODE_VERSION",
    "LexicalConfigurationError",
    "LexicalContractError",
    "LexicalDigestFunction",
    "LexicalEncodingResult",
    "LexicalIDFSnapshot",
    "LexicalInput",
    "LexicalInputKind",
    "LexicalTokenWeight",
    "LexicalTokenStream",
    "LexicalUnicodeData",
    "LexicalV1Encoder",
    "LexicalV1Tokenizer",
    "MAX_IDF_SNAPSHOT_ENTRIES",
    "MAX_IDF_SNAPSHOT_BYTES",
    "MAX_LEXICAL_TOKEN_BYTES",
    "RuntimeLexicalUnicodeData",
    "SparseVectorPrimitive",
    "binary32_little_endian_bytes",
    "bm25_document_term_weight",
    "bm25_query_term_weight",
    "is_lexical_cjk_scalar",
    "lexical_token_index",
    "merge_lexical_token_weights",
    "round_binary32",
]
