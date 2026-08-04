"""Explicit, inert registry for Projection Outbox handlers."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from apps.knowledge.models import ProjectionTarget
from apps.knowledge.projections.canonical import (
    IDENTIFIER_PATTERN,
    SCHEMA_VERSION_PATTERN,
)


_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_SCHEMA_VERSION_RE = re.compile(SCHEMA_VERSION_PATTERN, re.ASCII)


class ProjectionHandlerRegistrationError(ValueError):
    """Raised with an input-free message for an invalid registration."""


class ProjectionHandlerNotRegisteredError(LookupError):
    """Raised when an explicitly requested handler is absent."""


@dataclass(frozen=True, slots=True, order=True)
class ProjectionHandlerKey:
    target: str
    event_type: str
    schema_version: str


@dataclass(frozen=True, slots=True)
class ProjectionEventEnvelope:
    """Detached event data passed to a handler outside the claim transaction."""

    uid: uuid.UUID
    project_uid: uuid.UUID
    cursor_id: int
    target: str
    aggregate_type: str
    aggregate_uid: uuid.UUID
    causation_uid: uuid.UUID
    event_type: str
    schema_version: str
    payload: object
    payload_hash: str
    idempotency_key: str
    sequence: int
    attempt: int


@runtime_checkable
class ProjectionHandler(Protocol):
    """A handler must make external effects idempotent by idempotency_key."""

    def handle(self, event: ProjectionEventEnvelope) -> None:
        """Apply one detached projection event or raise an explicit error."""


def _validated_handler_key(
    *,
    target: object,
    event_type: object,
    schema_version: object,
) -> ProjectionHandlerKey:
    if not isinstance(target, str) or target not in ProjectionTarget.values:
        raise ProjectionHandlerRegistrationError(
            'Projection handler target is invalid.'
        )
    if not isinstance(event_type, str) or _IDENTIFIER_RE.fullmatch(event_type) is None:
        raise ProjectionHandlerRegistrationError(
            'Projection handler event type is invalid.'
        )
    if (
        not isinstance(schema_version, str)
        or len(schema_version) > 64
        or _SCHEMA_VERSION_RE.fullmatch(schema_version) is None
    ):
        raise ProjectionHandlerRegistrationError(
            'Projection handler schema version is invalid.'
        )
    return ProjectionHandlerKey(
        target=str(target),
        event_type=str(event_type),
        schema_version=str(schema_version),
    )


class ProjectionHandlerRegistry:
    """An explicit registry with no import-time or global registrations."""

    def __init__(self) -> None:
        self._handlers: dict[ProjectionHandlerKey, ProjectionHandler] = {}

    def register(
        self,
        *,
        target: str,
        event_type: str,
        schema_version: str,
        handler: ProjectionHandler,
    ) -> ProjectionHandlerKey:
        key = _validated_handler_key(
            target=target,
            event_type=event_type,
            schema_version=schema_version,
        )
        if not callable(getattr(handler, 'handle', None)):
            raise ProjectionHandlerRegistrationError(
                'Projection handler must provide a callable handle method.'
            )
        if key in self._handlers:
            raise ProjectionHandlerRegistrationError(
                'Projection handler key is already registered.'
            )
        self._handlers[key] = handler
        return key

    def resolve(
        self,
        *,
        target: str,
        event_type: str,
        schema_version: str,
    ) -> ProjectionHandler | None:
        try:
            key = _validated_handler_key(
                target=target,
                event_type=event_type,
                schema_version=schema_version,
            )
        except ProjectionHandlerRegistrationError:
            return None
        return self._handlers.get(key)

    def require(
        self,
        *,
        target: str,
        event_type: str,
        schema_version: str,
    ) -> ProjectionHandler:
        handler = self.resolve(
            target=target,
            event_type=event_type,
            schema_version=schema_version,
        )
        if handler is None:
            raise ProjectionHandlerNotRegisteredError(
                'Projection handler is not registered.'
            )
        return handler

    @property
    def keys(self) -> tuple[ProjectionHandlerKey, ...]:
        return tuple(sorted(self._handlers))

    def __len__(self) -> int:
        return len(self._handlers)


__all__ = [
    'ProjectionEventEnvelope',
    'ProjectionHandler',
    'ProjectionHandlerKey',
    'ProjectionHandlerNotRegisteredError',
    'ProjectionHandlerRegistrationError',
    'ProjectionHandlerRegistry',
]
