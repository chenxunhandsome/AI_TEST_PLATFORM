"""Versioned, immutable metadata for binary artifacts.

This module only defines and validates manifest values. Object persistence is
deliberately owned by the storage adapter so constructing a manifest cannot
perform filesystem, network, or database I/O.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from apps.core.identifiers import parse_uuid7


MANIFEST_SCHEMA_VERSION: Final = "artifact-manifest/1.0"
ARTIFACT_HARD_MAX_BYTES: Final = 512 * 1024 * 1024

STORAGE_ALIAS_PATTERN: Final = r"^[a-z][a-z0-9_-]{0,63}$"
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
CONTENT_TYPE_PATTERN: Final = r"^[!#$%&'*+.^_`|~0-9a-z-]+/[!#$%&'*+.^_`|~0-9a-z-]+$"

_UUID7_CANONICAL_PATTERN: Final = (
    r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
_SHA256_RE: Final = re.compile(SHA256_PATTERN)


class ArtifactType(str, Enum):
    """Closed set of binary artifact categories supported by manifest v1."""

    SOURCE_RAW = "source_raw"
    SOURCE_PARSED = "source_parsed"
    ATTACHMENT = "attachment"
    DOM_SNAPSHOT = "dom_snapshot"
    SCREENSHOT = "screenshot"
    TRACE = "trace"
    VIDEO = "video"
    REPORT = "report"
    CONTEXT_BUNDLE = "context_bundle"
    MODEL_RESPONSE = "model_response"
    OTHER = "other"


_ARTIFACT_TYPE_PATTERN: Final = "(?:" + "|".join(item.value for item in ArtifactType) + ")"
STORAGE_KEY_PATTERN: Final = (
    rf"^projects/{_UUID7_CANONICAL_PATTERN}/artifacts/{_ARTIFACT_TYPE_PATTERN}/"
    rf"{_UUID7_CANONICAL_PATTERN}/[0-9a-f]{{64}}$"
)

StrictStorageAlias = Annotated[
    str,
    StringConstraints(strict=True, pattern=STORAGE_ALIAS_PATTERN),
]
StrictStorageKey = Annotated[
    str,
    StringConstraints(strict=True, pattern=STORAGE_KEY_PATTERN),
]
StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
]
StrictContentType = Annotated[
    str,
    StringConstraints(strict=True, max_length=127, pattern=CONTENT_TYPE_PATTERN),
]
StrictSizeBytes = Annotated[
    int,
    Field(strict=True, ge=0, le=ARTIFACT_HARD_MAX_BYTES),
]


def _validated_artifact_type(value: ArtifactType | str) -> ArtifactType:
    if isinstance(value, ArtifactType):
        return value
    if not isinstance(value, str):
        raise TypeError("Artifact type must be an ArtifactType or string")
    try:
        return ArtifactType(value)
    except ValueError as exc:
        raise ValueError("Artifact type is not supported") from exc


def derive_storage_key(
    *,
    project_uid: uuid.UUID | str,
    artifact_type: ArtifactType | str,
    artifact_uid: uuid.UUID | str,
    sha256: str,
) -> str:
    """Derive the sole canonical object key accepted by manifest v1."""

    validated_project_uid = parse_uuid7(project_uid)
    validated_artifact_uid = parse_uuid7(artifact_uid)
    validated_artifact_type = _validated_artifact_type(artifact_type)
    if not isinstance(sha256, str):
        raise TypeError("SHA-256 digest must be a string")
    if _SHA256_RE.fullmatch(sha256) is None:
        raise ValueError("SHA-256 digest must be 64 lowercase hexadecimal characters")

    return (
        f"projects/{validated_project_uid}/artifacts/{validated_artifact_type.value}/"
        f"{validated_artifact_uid}/{sha256}"
    )


class ArtifactManifest(BaseModel):
    """Frozen ArtifactManifest v1 value object.

    ``artifact_uid`` identifies one binary artifact. It is intentionally not a
    logical KnowledgeArtifact identifier and does not imply content deduplication.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["artifact-manifest/1.0"] = MANIFEST_SCHEMA_VERSION
    artifact_uid: uuid.UUID
    project_uid: uuid.UUID
    artifact_type: ArtifactType
    storage_alias: StrictStorageAlias
    storage_key: StrictStorageKey
    sha256: StrictSha256
    size_bytes: StrictSizeBytes
    content_type: StrictContentType
    created_at: datetime

    @field_validator("artifact_uid", "project_uid", mode="before")
    @classmethod
    def validate_uuid7(cls, value: object) -> uuid.UUID:
        try:
            return parse_uuid7(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError("Identifier must be a canonical UUIDv7") from exc

    @field_validator("created_at")
    @classmethod
    def validate_created_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware UTC")
        if value.utcoffset() != timedelta(0):
            raise ValueError("created_at must be UTC")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_storage_key(self) -> "ArtifactManifest":
        expected = derive_storage_key(
            project_uid=self.project_uid,
            artifact_type=self.artifact_type,
            artifact_uid=self.artifact_uid,
            sha256=self.sha256,
        )
        if self.storage_key != expected:
            raise ValueError("storage_key does not match the canonical derived key")
        return self


__all__ = [
    "ARTIFACT_HARD_MAX_BYTES",
    "CONTENT_TYPE_PATTERN",
    "MANIFEST_SCHEMA_VERSION",
    "SHA256_PATTERN",
    "STORAGE_ALIAS_PATTERN",
    "STORAGE_KEY_PATTERN",
    "ArtifactManifest",
    "ArtifactType",
    "derive_storage_key",
]
