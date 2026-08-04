"""Stable identifier helpers shared by TestHub applications."""

from __future__ import annotations

import uuid
from typing import Final

from uuid_extensions import uuid7 as _uuid7


_UUID7_VERSION: Final = 7


class UUID7GenerationError(RuntimeError):
    """Raised when the configured UUIDv7 provider violates its contract."""


class UUID7ValidationError(ValueError):
    """Raised when a value is not a canonical UUIDv7 identifier."""


def generate_uuid7() -> uuid.UUID:
    """Return a standard-library UUIDv7 or fail closed.

    The third-party provider is deliberately hidden behind this stable project
    entry point so models and migrations do not depend on its import path.
    """

    try:
        value = _uuid7()
    except Exception as exc:
        raise UUID7GenerationError("UUIDv7 provider failed") from exc

    if not isinstance(value, uuid.UUID) or value.version != _UUID7_VERSION:
        raise UUID7GenerationError("UUIDv7 provider returned an invalid value")
    return value


def parse_uuid7(value: uuid.UUID | str) -> uuid.UUID:
    """Parse a standard UUID or an exact lowercase hyphenated UUIDv7 string."""

    if isinstance(value, uuid.UUID):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError) as exc:
            raise UUID7ValidationError("Value is not a canonical UUIDv7") from exc
        if str(parsed) != value:
            raise UUID7ValidationError("Value is not a canonical UUIDv7")
    else:
        raise TypeError("UUIDv7 value must be a uuid.UUID or string")

    if parsed.version != _UUID7_VERSION:
        raise UUID7ValidationError("Value is not a UUIDv7")
    return parsed


__all__ = [
    "UUID7GenerationError",
    "UUID7ValidationError",
    "generate_uuid7",
    "parse_uuid7",
]
