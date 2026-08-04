"""Fail-closed structured-output parsing for the local Gateway.

The parser deliberately does not search a response for a JSON-looking
substring, repair JSON punctuation, rewrite keys, or invent defaults.  It
accepts one complete JSON value and validates it with the code-owned Pydantic
model in strict mode.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel, ValidationError

from apps.ai_orchestration.contracts import (
    AIContractValidationError,
    CONTRACT_VERSION_PATTERN,
    canonical_json_bytes,
)
from apps.ai_orchestration.gateway.base import MAX_PROVIDER_RESPONSE_BYTES


_CONTRACT_VERSION_RE: Final = re.compile(CONTRACT_VERSION_PATTERN, re.ASCII)
_JSON_FENCE_RE: Final = re.compile(
    r"\A[ \t\r\n]*```json[ \t]*\r?\n(?P<body>.*?)\r?\n```[ \t\r\n]*\Z",
    re.DOTALL,
)


class StructuredOutputError(ValueError):
    """Input-free parsing failure with a safe validation location/code only."""

    def __init__(self, *, code: str, path: tuple[str, ...]) -> None:
        self.code = code
        self.path = path
        super().__init__("Structured output is invalid.")


class _DuplicateObjectKey(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class OutputSchema:
    """A code-owned Pydantic output model with its exact canonical JSON Schema."""

    version: str
    model: type[BaseModel]
    schema_json: bytes
    schema_hash: str

    @classmethod
    def from_model(cls, *, version: str, model: type[BaseModel]) -> "OutputSchema":
        if type(version) is not str or _CONTRACT_VERSION_RE.fullmatch(version) is None:
            raise ValueError("Output Schema version is invalid.")
        if not isinstance(model, type) or not issubclass(model, BaseModel):
            raise ValueError("Output Schema model is invalid.")
        if dict(model.model_config).get("extra") != "forbid":
            raise ValueError("Output Schema must forbid extra fields.")
        try:
            schema_json = canonical_json_bytes(model.model_json_schema())
        except (AIContractValidationError, TypeError, ValueError):
            raise ValueError("Output Schema JSON is invalid.") from None
        return cls(
            version=version,
            model=model,
            schema_json=schema_json,
            schema_hash=hashlib.sha256(schema_json).hexdigest(),
        )


@dataclass(frozen=True, slots=True)
class StructuredOutput:
    model: BaseModel
    normalized_response_bytes: bytes
    parsed_json_bytes: bytes
    normalization_code: str | None


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateObjectKey()
        result[key] = value
    return result


def _normalize_once(response_bytes: bytes, *, max_bytes: int) -> tuple[str, str | None]:
    if type(response_bytes) is not bytes or len(response_bytes) > max_bytes:
        raise StructuredOutputError(code="response_too_large", path=("response",))
    try:
        text = response_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise StructuredOutputError(code="invalid_utf8", path=("response",)) from None
    if not text.strip(" \t\r\n"):
        raise StructuredOutputError(code="empty_response", path=("response",))
    if text.startswith("\ufeff"):
        return text[1:], "utf8_bom_removed"
    match = _JSON_FENCE_RE.fullmatch(text)
    if match is not None:
        return match.group("body"), "json_fence_removed"
    return text, None


def parse_structured_output(
    *,
    response_bytes: bytes,
    output_schema: OutputSchema,
    domain_validator: Callable[[BaseModel], None] | None = None,
    max_bytes: int = MAX_PROVIDER_RESPONSE_BYTES,
) -> StructuredOutput:
    """Parse exactly one response value and run strict Schema/domain validation."""

    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("Structured response limit is invalid.")
    normalized_text, normalization_code = _normalize_once(response_bytes, max_bytes=max_bytes)
    # RFC 8259 permits only these four whitespace code points around a JSON
    # value.  Do not silently accept broader Unicode whitespace as a third
    # normalization rule.
    source = normalized_text.strip(" \t\r\n")
    if not source:
        raise StructuredOutputError(code="empty_response", path=("response",))
    decoder = json.JSONDecoder(object_pairs_hook=_reject_duplicate_keys, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    try:
        decoded, index = decoder.raw_decode(source)
    except (_DuplicateObjectKey, ValueError, json.JSONDecodeError):
        raise StructuredOutputError(code="invalid_json", path=("json",)) from None
    if index != len(source):
        raise StructuredOutputError(code="multiple_top_level_values", path=("json",))
    try:
        parsed_model = output_schema.model.model_validate(decoded, strict=True)
    except ValidationError:
        # Do not surface Pydantic's input/value/context fields: even an extra key
        # can itself be untrusted content.  The generic path is deliberate.
        raise StructuredOutputError(code="schema_validation_failed", path=("schema",)) from None
    if domain_validator is not None:
        try:
            domain_validator(parsed_model)
        except Exception:
            raise StructuredOutputError(code="domain_validation_failed", path=("domain",)) from None
    try:
        parsed_json_bytes = canonical_json_bytes(parsed_model.model_dump(mode="json"))
    except (AIContractValidationError, TypeError, ValueError):
        raise StructuredOutputError(code="schema_validation_failed", path=("schema",)) from None
    return StructuredOutput(
        model=parsed_model,
        normalized_response_bytes=normalized_text.encode("utf-8"),
        parsed_json_bytes=parsed_json_bytes,
        normalization_code=normalization_code,
    )


__all__ = [
    "OutputSchema",
    "StructuredOutput",
    "StructuredOutputError",
    "parse_structured_output",
]
