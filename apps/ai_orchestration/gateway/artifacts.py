"""In-memory artifact seam used by the local Gateway and its deterministic tests.

It intentionally is not a storage adapter: it performs no filesystem, object
store, network, or settings access.  Production storage integration remains a
separate, explicitly approved action.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Final

from apps.ai_orchestration.gateway.base import utc_now
from apps.core.identifiers import parse_uuid7
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType, derive_storage_key


GATEWAY_MEMORY_STORAGE_ALIAS: Final = "gateway_memory"


class InMemoryArtifactStore:
    """Controlled byte store whose manifests obey ArtifactManifest v1 exactly."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], uuid.UUID],
        storage_alias: str = GATEWAY_MEMORY_STORAGE_ALIAS,
    ) -> None:
        if type(storage_alias) is not str or not storage_alias:
            raise ValueError("Gateway artifact storage alias is invalid.")
        self._clock = clock
        self._uuid_factory = uuid_factory
        self._storage_alias = storage_alias
        self._payloads: dict[uuid.UUID, bytes] = {}
        self._write_order: list[ArtifactManifest] = []

    @property
    def write_order(self) -> tuple[ArtifactManifest, ...]:
        return tuple(self._write_order)

    @property
    def write_count(self) -> int:
        return len(self._write_order)

    def put(
        self,
        *,
        project_uid: uuid.UUID | str,
        artifact_type: ArtifactType,
        payload: bytes,
        content_type: str = "application/json",
    ) -> ArtifactManifest:
        if type(payload) is not bytes:
            raise ValueError("Gateway artifact payload must be bytes.")
        if not isinstance(artifact_type, ArtifactType):
            raise ValueError("Gateway artifact type is invalid.")
        try:
            canonical_project_uid = parse_uuid7(project_uid)
            artifact_uid = parse_uuid7(self._uuid_factory())
        except (TypeError, ValueError):
            raise ValueError("Gateway artifact identity is invalid.") from None
        sha256 = hashlib.sha256(payload).hexdigest()
        manifest = ArtifactManifest(
            artifact_uid=artifact_uid,
            project_uid=canonical_project_uid,
            artifact_type=artifact_type,
            storage_alias=self._storage_alias,
            storage_key=derive_storage_key(
                project_uid=canonical_project_uid,
                artifact_type=artifact_type,
                artifact_uid=artifact_uid,
                sha256=sha256,
            ),
            sha256=sha256,
            size_bytes=len(payload),
            content_type=content_type,
            created_at=utc_now(self._clock()),
        )
        self._payloads[manifest.artifact_uid] = payload
        self._write_order.append(manifest)
        return manifest

    def bytes_for(self, manifest: ArtifactManifest | dict[str, object]) -> bytes:
        """Return a controlled payload for tests without exposing a storage backend."""

        try:
            validated = (
                manifest if isinstance(manifest, ArtifactManifest) else ArtifactManifest.model_validate(manifest)
            )
            payload = self._payloads[validated.artifact_uid]
        except (KeyError, TypeError, ValueError):
            raise ValueError("Gateway artifact is unavailable.") from None
        if hashlib.sha256(payload).hexdigest() != validated.sha256:
            raise ValueError("Gateway artifact integrity is invalid.")
        return payload


__all__ = ["GATEWAY_MEMORY_STORAGE_ALIAS", "InMemoryArtifactStore"]
