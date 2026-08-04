"""Django Storage adapter for immutable binary artifacts.

The adapter streams every byte through a bounded temporary spool before a
canonical object name is known. It never depends on a filesystem path and does
not perform database, network, or audit writes on behalf of its caller.
"""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import BinaryIO, Final

from django.core.files.base import File
from django.core.files.storage import Storage, storages

from .manifest import (
    ARTIFACT_HARD_MAX_BYTES,
    ArtifactManifest,
    ArtifactType,
    derive_storage_key,
)


ARTIFACT_STREAM_CHUNK_BYTES: Final = 1024 * 1024
_SPOOL_MEMORY_BYTES: Final = ARTIFACT_STREAM_CHUNK_BYTES
_PREFLIGHT_SHA256: Final = "0" * 64

StorageResolver = Callable[[str], Storage]


class ArtifactStorageError(Exception):
    """Base class for deterministic artifact storage failures."""


class ArtifactStorageValidationError(ArtifactStorageError):
    """Raised when an adapter input violates the artifact contract."""


class ArtifactTooLargeError(ArtifactStorageValidationError):
    """Raised as soon as streamed bytes exceed either configured limit."""


class ArtifactStreamError(ArtifactStorageValidationError):
    """Raised when the supplied file-like object violates the byte-stream contract."""


class ArtifactStorageConfigurationError(ArtifactStorageError):
    """Raised when a validated Django storage alias cannot be resolved."""


class ArtifactStorageBackendError(ArtifactStorageError):
    """Raised when a configured storage backend cannot complete an operation."""


class ArtifactNotFoundError(ArtifactStorageError):
    """Raised when a manifest's canonical object does not exist."""


class ArtifactIntegrityError(ArtifactStorageError):
    """Raised when canonical object bytes do not match their manifest."""


class ArtifactCleanupError(ArtifactStorageError):
    """Raised when an automatically renamed race object cannot be removed."""


def _django_storage_resolver(alias: str) -> Storage:
    return storages[alias]


class ArtifactStorageAdapter:
    """Stream-safe adapter over a Django ``Storage`` backend.

    The optional resolver is a test seam. Production callers omit it so every
    backend is resolved through Django's ``storages[alias]`` registry.
    """

    def __init__(self, *, storage_resolver: StorageResolver | None = None) -> None:
        self._storage_resolver = storage_resolver or _django_storage_resolver

    def put(
        self,
        *,
        stream: BinaryIO,
        project_uid: uuid.UUID | str,
        artifact_type: ArtifactType | str,
        artifact_uid: uuid.UUID | str,
        created_at: datetime,
        content_type: str,
        storage_alias: str,
        max_bytes: int,
    ) -> ArtifactManifest:
        """Stream, hash, store, and verify one immutable binary artifact.

        ``artifact_uid`` and ``created_at`` must be generated once by the
        caller and reused for every retry of the same upload operation.
        """

        caller_limit = self._validate_max_bytes(max_bytes)
        preflight = self._validate_put_metadata(
            project_uid=project_uid,
            artifact_type=artifact_type,
            artifact_uid=artifact_uid,
            created_at=created_at,
            content_type=content_type,
            storage_alias=storage_alias,
        )
        if not callable(getattr(stream, "read", None)):
            raise ArtifactStreamError("Artifact stream must provide a read method")

        effective_limit = min(caller_limit, ARTIFACT_HARD_MAX_BYTES)
        with tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES, mode="w+b") as spool:
            digest, size_bytes = self._spool_and_hash(
                stream=stream,
                spool=spool,
                effective_limit=effective_limit,
            )
            storage_key = derive_storage_key(
                project_uid=preflight.project_uid,
                artifact_type=preflight.artifact_type,
                artifact_uid=preflight.artifact_uid,
                sha256=digest,
            )
            manifest = ArtifactManifest(
                artifact_uid=preflight.artifact_uid,
                project_uid=preflight.project_uid,
                artifact_type=preflight.artifact_type,
                storage_alias=preflight.storage_alias,
                storage_key=storage_key,
                sha256=digest,
                size_bytes=size_bytes,
                content_type=preflight.content_type,
                created_at=preflight.created_at,
            )
            storage = self._resolve_storage(manifest.storage_alias)

            if self._exists(storage, manifest.storage_key):
                self._verify_canonical_for_put(storage, manifest)
                return manifest

            spool.flush()
            spool.seek(0)
            content = File(spool, name=manifest.storage_key)
            content.content_type = manifest.content_type
            saved_name = self._save(storage, manifest.storage_key, content)
            if not isinstance(saved_name, str) or not saved_name:
                raise ArtifactStorageBackendError("Storage backend returned an invalid object name")

            if saved_name != manifest.storage_key:
                self._delete_unexpected_name(storage, saved_name)

            self._verify_canonical_for_put(storage, manifest)
            return manifest

    def open(self, *, manifest: ArtifactManifest) -> File:
        """Open a revalidated manifest's canonical object in binary read mode."""

        validated = self._revalidate_manifest(manifest)
        storage = self._resolve_storage(validated.storage_alias)
        if not self._exists(storage, validated.storage_key):
            raise ArtifactNotFoundError("Artifact object does not exist")
        return self._open(storage, validated.storage_key)

    def verify(self, *, manifest: ArtifactManifest) -> bool:
        """Stream and compare canonical object size and SHA-256."""

        validated = self._revalidate_manifest(manifest)
        storage = self._resolve_storage(validated.storage_alias)
        self._verify_with_storage(storage, validated)
        return True

    def delete(self, *, manifest: ArtifactManifest) -> bool:
        """Explicitly delete a canonical object; the caller owns audit policy.

        Returns ``False`` when the object is already absent and ``True`` only
        after the backend confirms that the object is no longer present.
        """

        validated = self._revalidate_manifest(manifest)
        storage = self._resolve_storage(validated.storage_alias)
        if not self._exists(storage, validated.storage_key):
            return False
        self._delete(storage, validated.storage_key)
        if self._exists(storage, validated.storage_key):
            raise ArtifactStorageBackendError("Storage backend did not delete the artifact object")
        return True

    @staticmethod
    def _validate_max_bytes(value: int) -> int:
        if type(value) is not int or value < 0:
            raise ArtifactStorageValidationError("max_bytes must be a non-negative integer")
        return value

    @staticmethod
    def _validate_put_metadata(
        *,
        project_uid: uuid.UUID | str,
        artifact_type: ArtifactType | str,
        artifact_uid: uuid.UUID | str,
        created_at: datetime,
        content_type: str,
        storage_alias: str,
    ) -> ArtifactManifest:
        if not isinstance(created_at, datetime):
            raise ArtifactStorageValidationError("created_at must be a datetime")
        try:
            storage_key = derive_storage_key(
                project_uid=project_uid,
                artifact_type=artifact_type,
                artifact_uid=artifact_uid,
                sha256=_PREFLIGHT_SHA256,
            )
            return ArtifactManifest(
                artifact_uid=artifact_uid,
                project_uid=project_uid,
                artifact_type=artifact_type,
                storage_alias=storage_alias,
                storage_key=storage_key,
                sha256=_PREFLIGHT_SHA256,
                size_bytes=0,
                content_type=content_type,
                created_at=created_at,
            )
        except (TypeError, ValueError) as exc:
            raise ArtifactStorageValidationError("Artifact metadata is invalid") from exc

    @staticmethod
    def _revalidate_manifest(manifest: ArtifactManifest) -> ArtifactManifest:
        if not isinstance(manifest, ArtifactManifest):
            raise ArtifactStorageValidationError("A validated ArtifactManifest is required")
        try:
            return ArtifactManifest.model_validate(manifest.model_dump(mode="python", round_trip=True))
        except (TypeError, ValueError) as exc:
            raise ArtifactStorageValidationError("Artifact manifest is invalid") from exc

    def _resolve_storage(self, alias: str) -> Storage:
        try:
            storage = self._storage_resolver(alias)
        except ArtifactStorageError:
            raise
        except Exception as exc:
            raise ArtifactStorageConfigurationError("Storage alias is unavailable") from exc
        if not isinstance(storage, Storage):
            raise ArtifactStorageConfigurationError("Storage resolver returned an invalid backend")
        return storage

    @staticmethod
    def _spool_and_hash(*, stream: BinaryIO, spool: BinaryIO, effective_limit: int) -> tuple[str, int]:
        digest = hashlib.sha256()
        size_bytes = 0

        while True:
            try:
                raw_chunk = stream.read(ARTIFACT_STREAM_CHUNK_BYTES)
            except Exception as exc:
                raise ArtifactStreamError("Artifact stream could not be read") from exc
            chunk = ArtifactStorageAdapter._validated_chunk(raw_chunk, source="input")
            if not chunk:
                break

            next_size = size_bytes + len(chunk)
            if next_size > effective_limit:
                raise ArtifactTooLargeError("Artifact exceeds the configured size limit")
            try:
                written = spool.write(chunk)
            except Exception as exc:
                raise ArtifactStreamError("Artifact temporary spool could not be written") from exc
            if written != len(chunk):
                raise ArtifactStreamError("Artifact temporary spool accepted a partial chunk")
            digest.update(chunk)
            size_bytes = next_size

        return digest.hexdigest(), size_bytes

    @staticmethod
    def _validated_chunk(value: object, *, source: str) -> bytes:
        if not isinstance(value, (bytes, bytearray, memoryview)):
            if source == "input":
                raise ArtifactStreamError("Artifact stream must return bytes")
            raise ArtifactIntegrityError("Stored artifact did not return bytes")
        chunk = bytes(value)
        if len(chunk) > ARTIFACT_STREAM_CHUNK_BYTES:
            if source == "input":
                raise ArtifactStreamError("Artifact stream returned an oversized chunk")
            raise ArtifactIntegrityError("Stored artifact returned an oversized chunk")
        return chunk

    def _verify_canonical_for_put(self, storage: Storage, manifest: ArtifactManifest) -> None:
        try:
            self._verify_with_storage(storage, manifest)
        except (ArtifactNotFoundError, ArtifactIntegrityError) as exc:
            raise ArtifactIntegrityError("Canonical artifact object is missing or inconsistent") from exc

    def _verify_with_storage(self, storage: Storage, manifest: ArtifactManifest) -> None:
        if not self._exists(storage, manifest.storage_key):
            raise ArtifactNotFoundError("Artifact object does not exist")

        stored_file = self._open(storage, manifest.storage_key)
        try:
            digest = hashlib.sha256()
            size_bytes = 0
            while True:
                try:
                    raw_chunk = stored_file.read(ARTIFACT_STREAM_CHUNK_BYTES)
                except Exception as exc:
                    raise ArtifactStorageBackendError("Stored artifact could not be read") from exc
                chunk = self._validated_chunk(raw_chunk, source="storage")
                if not chunk:
                    break
                size_bytes += len(chunk)
                if size_bytes > manifest.size_bytes or size_bytes > ARTIFACT_HARD_MAX_BYTES:
                    raise ArtifactIntegrityError("Stored artifact size does not match its manifest")
                digest.update(chunk)
        except Exception:
            try:
                stored_file.close()
            except Exception:
                pass
            raise

        try:
            stored_file.close()
        except Exception as exc:
            raise ArtifactStorageBackendError("Stored artifact could not be closed") from exc

        if size_bytes != manifest.size_bytes or digest.hexdigest() != manifest.sha256:
            raise ArtifactIntegrityError("Stored artifact does not match its manifest")

    @staticmethod
    def _exists(storage: Storage, name: str) -> bool:
        try:
            result = storage.exists(name)
        except Exception as exc:
            raise ArtifactStorageBackendError("Storage existence check failed") from exc
        if type(result) is not bool:
            raise ArtifactStorageBackendError("Storage backend returned an invalid existence result")
        return result

    @staticmethod
    def _open(storage: Storage, name: str) -> File:
        try:
            return storage.open(name, mode="rb")
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError("Artifact object does not exist") from exc
        except Exception as exc:
            raise ArtifactStorageBackendError("Storage backend could not open the artifact object") from exc

    @staticmethod
    def _save(storage: Storage, name: str, content: File) -> str:
        try:
            return storage.save(name, content)
        except Exception as exc:
            raise ArtifactStorageBackendError("Storage backend could not save the artifact object") from exc

    @staticmethod
    def _delete(storage: Storage, name: str) -> None:
        try:
            storage.delete(name)
        except Exception as exc:
            raise ArtifactStorageBackendError("Storage backend could not delete the artifact object") from exc

    def _delete_unexpected_name(self, storage: Storage, name: str) -> None:
        try:
            self._delete(storage, name)
            if self._exists(storage, name):
                raise ArtifactCleanupError("Automatically renamed artifact object was not removed")
        except ArtifactCleanupError:
            raise
        except ArtifactStorageError as exc:
            raise ArtifactCleanupError("Automatically renamed artifact object could not be removed") from exc


__all__ = [
    "ARTIFACT_STREAM_CHUNK_BYTES",
    "ArtifactCleanupError",
    "ArtifactIntegrityError",
    "ArtifactNotFoundError",
    "ArtifactStorageAdapter",
    "ArtifactStorageBackendError",
    "ArtifactStorageConfigurationError",
    "ArtifactStorageError",
    "ArtifactStorageValidationError",
    "ArtifactStreamError",
    "ArtifactTooLargeError",
]
