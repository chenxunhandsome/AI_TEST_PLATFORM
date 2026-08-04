"""Canonical payload and identity helpers for Projection Outbox events."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
import uuid
from typing import Final

from apps.core.identifiers import UUID7ValidationError, parse_uuid7


MAX_PROJECTION_PAYLOAD_BYTES: Final = 262_144
PROJECTION_TARGET_VALUES: Final = (
    'qdrant',
    'neo4j',
    'object_storage',
)
IDENTIFIER_PATTERN: Final = r'^[a-z][a-z0-9_.-]{0,63}$'
SCHEMA_VERSION_PATTERN: Final = r'^[a-z][a-z0-9_.-]*/[0-9]+\.[0-9]+$'
DIGEST_PATTERN: Final = r'^[0-9a-f]{64}$'

_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_SCHEMA_VERSION_RE = re.compile(SCHEMA_VERSION_PATTERN, re.ASCII)
_DIGEST_RE = re.compile(DIGEST_PATTERN, re.ASCII)
_FORBIDDEN_NORMALIZED_KEYS: Final = frozenset(
    {
        'authorization',
        'proxy_authorization',
        'cookie',
        'set_cookie',
        'password',
        'passwd',
        'token',
        'access_token',
        'refresh_token',
        'api_key',
        'secret',
        'client_secret',
        'private_key',
        'credential',
        'credentials',
        'storage_state',
    }
)
_AUTHORIZATION_HEADER_RE = re.compile(
    r'(?im)^\s*(?:authorization|proxy-authorization)\s*:\s*\S[^\r\n]*$',
)
_AUTHORIZATION_VALUE_RE = re.compile(
    r'(?i)^\s*(?:bearer|basic|negotiate|ntlm|oauth|token|api-?key|'
    r'aws4-hmac-sha256)\s+[^\s\r\n]+\s*$',
)
_DIGEST_AUTHORIZATION_RE = re.compile(
    r'(?i)^\s*digest\s+[^\r\n]*(?:username|realm|nonce)\s*=',
)
_COOKIE_HEADER_RE = re.compile(
    r'(?im)^\s*(?:cookie|set-cookie)\s*:\s*[^\r\n;=]+=[^\r\n]*$',
)
_COOKIE_VALUE_RE = re.compile(
    r"(?i)^\s*[!#$%&'*+.^_`|~0-9A-Za-z-]+=[^;\r\n]*;\s*"
    r"(?:[!#$%&'*+.^_`|~0-9A-Za-z-]+=|path=|domain=|expires=|"
    r'max-age=|secure(?:\s*;|\s*$)|httponly(?:\s*;|\s*$)|samesite=)',
)
_COMMON_COOKIE_VALUE_RE = re.compile(
    r'(?i)^\s*(?:session(?:id)?|jsessionid|phpsessid|csrftoken|xsrf-token)='
    r'[^\s;\r\n]+\s*$',
)
_PRIVATE_KEY_MARKER_RE = re.compile(
    r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----',
    re.IGNORECASE,
)


class ProjectionPayloadValidationError(ValueError):
    """Raised with an input-free message when a payload is unsafe or invalid."""


class ProjectionIdentityValidationError(ValueError):
    """Raised when an Outbox identity component violates its fixed contract."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def _normalized_security_key(key: str) -> str:
    normalized = unicodedata.normalize('NFKC', key).lower()
    result: list[str] = []
    separator_pending = False
    for character in normalized:
        if character.isspace() or unicodedata.category(character) == 'Pd':
            separator_pending = True
            continue
        if separator_pending:
            if not result or result[-1] != '_':
                result.append('_')
            separator_pending = False
        result.append(character)
    if separator_pending and (not result or result[-1] != '_'):
        result.append('_')
    # Padding with separators must not turn an otherwise exact prohibited key
    # into an evasion. Interior underscores still retain complete-key matching.
    return ''.join(result).strip('_')


def _contains_obvious_sensitive_value(value: str) -> bool:
    return any(
        pattern.search(value) is not None
        for pattern in (
            _AUTHORIZATION_HEADER_RE,
            _AUTHORIZATION_VALUE_RE,
            _DIGEST_AUTHORIZATION_RE,
            _COOKIE_HEADER_RE,
            _COOKIE_VALUE_RE,
            _COMMON_COOKIE_VALUE_RE,
            _PRIVATE_KEY_MARKER_RE,
        )
    )


def _validate_json_native(value: object, active_containers: set[int]) -> None:
    value_type = type(value)
    if value is None or value_type in {bool, int}:
        return
    if value_type is float:
        if not math.isfinite(value):
            raise ProjectionPayloadValidationError(
                'Projection payload contains a non-finite number.'
            )
        return
    if value_type is str:
        if _contains_obvious_sensitive_value(value):
            raise ProjectionPayloadValidationError(
                'Projection payload contains prohibited sensitive material.'
            )
        return
    if value_type not in {list, dict}:
        raise ProjectionPayloadValidationError(
            'Projection payload contains a non-JSON value.'
        )

    container_id = id(value)
    if container_id in active_containers:
        raise ProjectionPayloadValidationError(
            'Projection payload contains a circular structure.'
        )
    active_containers.add(container_id)
    try:
        if value_type is list:
            for item in value:
                _validate_json_native(item, active_containers)
            return

        for key, item in value.items():
            if type(key) is not str:
                raise ProjectionPayloadValidationError(
                    'Projection payload contains a non-string object key.'
                )
            if _normalized_security_key(key) in _FORBIDDEN_NORMALIZED_KEYS:
                raise ProjectionPayloadValidationError(
                    'Projection payload contains a prohibited key.'
                )
            _validate_json_native(item, active_containers)
    finally:
        active_containers.remove(container_id)


def canonical_projection_payload(payload: object) -> bytes:
    """Return the fixed canonical UTF-8 JSON representation of a safe payload."""

    try:
        _validate_json_native(payload, set())
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(',', ':'),
            ensure_ascii=False,
            allow_nan=False,
        ).encode('utf-8')
    except ProjectionPayloadValidationError:
        raise
    except (RecursionError, TypeError, ValueError, UnicodeError):
        raise ProjectionPayloadValidationError(
            'Projection payload cannot be canonicalized.'
        ) from None

    if len(encoded) > MAX_PROJECTION_PAYLOAD_BYTES:
        raise ProjectionPayloadValidationError(
            'Projection payload exceeds the maximum encoded size.'
        )
    return encoded


def compute_projection_payload_hash(payload: object) -> str:
    """Return the lowercase SHA-256 digest of canonical payload bytes."""

    return hashlib.sha256(canonical_projection_payload(payload)).hexdigest()


def _canonical_uuid7(value: uuid.UUID | str, field: str) -> str:
    try:
        return str(parse_uuid7(value))
    except (TypeError, UUID7ValidationError):
        raise ProjectionIdentityValidationError(
            field,
            'Projection identity requires a canonical UUIDv7.',
        ) from None


def _validate_identity_component(
    value: object,
    *,
    field: str,
    pattern: re.Pattern[str],
    message: str,
    max_length: int = 64,
) -> str:
    if (
        type(value) is not str
        or len(value) > max_length
        or pattern.fullmatch(value) is None
    ):
        raise ProjectionIdentityValidationError(field, message)
    return value


def canonical_projection_event_identity(
    *,
    project_uid: uuid.UUID | str,
    target: str,
    aggregate_type: str,
    aggregate_uid: uuid.UUID | str,
    causation_uid: uuid.UUID | str,
    event_type: str,
    schema_version: str,
    payload_hash: str,
) -> bytes:
    """Return canonical bytes used to derive an event idempotency key."""

    if target not in PROJECTION_TARGET_VALUES:
        raise ProjectionIdentityValidationError(
            'target',
            'Projection target is invalid.',
        )
    aggregate_type = _validate_identity_component(
        aggregate_type,
        field='aggregate_type',
        pattern=_IDENTIFIER_RE,
        message='Projection aggregate type is invalid.',
    )
    event_type = _validate_identity_component(
        event_type,
        field='event_type',
        pattern=_IDENTIFIER_RE,
        message='Projection event type is invalid.',
    )
    schema_version = _validate_identity_component(
        schema_version,
        field='schema_version',
        pattern=_SCHEMA_VERSION_RE,
        message='Projection schema version is invalid.',
    )
    payload_hash = _validate_identity_component(
        payload_hash,
        field='payload_hash',
        pattern=_DIGEST_RE,
        message='Projection payload digest is invalid.',
    )
    identity = {
        'project_uid': _canonical_uuid7(project_uid, 'project_uid'),
        'target': target,
        'aggregate_type': aggregate_type,
        'aggregate_uid': _canonical_uuid7(aggregate_uid, 'aggregate_uid'),
        'causation_uid': _canonical_uuid7(causation_uid, 'causation_uid'),
        'event_type': event_type,
        'schema_version': schema_version,
        'payload_hash': payload_hash,
    }
    return json.dumps(
        identity,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=False,
        allow_nan=False,
    ).encode('utf-8')


def compute_projection_idempotency_key(**identity: object) -> str:
    """Return the fixed lowercase SHA-256 event idempotency key."""

    return hashlib.sha256(canonical_projection_event_identity(**identity)).hexdigest()


__all__ = [
    'DIGEST_PATTERN',
    'IDENTIFIER_PATTERN',
    'MAX_PROJECTION_PAYLOAD_BYTES',
    'PROJECTION_TARGET_VALUES',
    'ProjectionIdentityValidationError',
    'ProjectionPayloadValidationError',
    'SCHEMA_VERSION_PATTERN',
    'canonical_projection_event_identity',
    'canonical_projection_payload',
    'compute_projection_idempotency_key',
    'compute_projection_payload_hash',
]
