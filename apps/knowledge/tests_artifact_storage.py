"""Streaming, integrity, race, and filesystem tests for artifact storage."""

from __future__ import annotations

import hashlib
import io
import tempfile
from datetime import datetime, timezone
from unittest import mock

from django.core.files.storage import FileSystemStorage, Storage
from django.test import SimpleTestCase

import apps.knowledge.artifacts.storage as storage_module
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType, derive_storage_key
from apps.knowledge.artifacts.storage import (
    ARTIFACT_STREAM_CHUNK_BYTES,
    ArtifactCleanupError,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactStorageAdapter,
    ArtifactStorageConfigurationError,
    ArtifactStorageValidationError,
    ArtifactStreamError,
    ArtifactTooLargeError,
)


PROJECT_UID = "0190a11c-8c9d-7a6b-8c4d-1234567890ab"
ARTIFACT_UID = "0190a11c-8c9d-7a6b-9c4d-1234567890ab"
OTHER_ARTIFACT_UID = "0190a11c-8c9d-7a6b-ac4d-1234567890ab"
CREATED_AT = datetime(2026, 7, 17, 8, 0, tzinfo=timezone.utc)
CONTENT_TYPE = "application/octet-stream"
_MISSING = object()


class GuardedInputStream:
    """Byte stream that rejects unbounded or non-contract read requests."""

    def __init__(self, data: bytes) -> None:
        self._buffer = io.BytesIO(data)
        self.read_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        if size != ARTIFACT_STREAM_CHUNK_BYTES:
            raise AssertionError("adapter must use its fixed chunk size")
        self.read_sizes.append(size)
        return self._buffer.read(size)


class FailingInputStream:
    def __init__(self) -> None:
        self.read_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        raise OSError("synthetic read failure")


class OversizedChunkStream:
    def __init__(self) -> None:
        self.calls = 0

    def read(self, size: int = -1) -> bytes:
        self.calls += 1
        return b"x" * (size + 1)


class TrackingStoredFile(io.BytesIO):
    def __init__(self, data: bytes, read_sizes: list[int]) -> None:
        super().__init__(data)
        self._read_sizes = read_sizes

    def read(self, size: int = -1) -> bytes:
        self._read_sizes.append(size)
        return super().read(size)


class FakeStorage(Storage):
    """In-memory Django Storage fake with observable public API calls."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.exists_calls: list[str] = []
        self.open_calls: list[tuple[str, str]] = []
        self.open_read_sizes: list[int] = []
        self.save_calls: list[str] = []
        self.saved_content_types: list[str | None] = []
        self.delete_calls: list[str] = []
        self.path_calls = 0

    def exists(self, name: str) -> bool:
        self.exists_calls.append(name)
        return name in self.objects

    def open(self, name: str, mode: str = "rb") -> TrackingStoredFile:
        self.open_calls.append((name, mode))
        if mode != "rb":
            raise AssertionError("adapter must only open artifacts in binary read mode")
        if name not in self.objects:
            raise FileNotFoundError(name)
        return TrackingStoredFile(self.objects[name], self.open_read_sizes)

    def save(self, name: str, content: object, max_length: int | None = None) -> str:
        data = self._capture_saved_content(name, content)
        self.objects[name] = data
        return name

    def delete(self, name: str) -> None:
        self.delete_calls.append(name)
        self.objects.pop(name, None)

    def path(self, name: str) -> str:
        self.path_calls += 1
        raise AssertionError("artifact adapter must never call storage.path")

    def _capture_saved_content(self, name: str, content: object) -> bytes:
        self.save_calls.append(name)
        self.saved_content_types.append(getattr(content, "content_type", None))
        reader = getattr(content, "read")
        seek = getattr(content, "seek")
        seek(0)
        chunks: list[bytes] = []
        while True:
            chunk = reader(8192)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)


class RenameRaceStorage(FakeStorage):
    """Simulates another writer winning between exists() and save()."""

    def __init__(self, canonical_bytes: bytes | object) -> None:
        super().__init__()
        self.canonical_bytes = canonical_bytes
        self.unexpected_name: str | None = None

    def save(self, name: str, content: object, max_length: int | None = None) -> str:
        data = self._capture_saved_content(name, content)
        if self.canonical_bytes is not _MISSING:
            self.objects[name] = self.canonical_bytes  # type: ignore[assignment]
        self.unexpected_name = name + ".race-copy"
        self.objects[self.unexpected_name] = data
        return self.unexpected_name


class UndeletableRenameRaceStorage(RenameRaceStorage):
    def delete(self, name: str) -> None:
        self.delete_calls.append(name)


class CorruptingStorage(FakeStorage):
    def __init__(self, corrupted_bytes: bytes) -> None:
        super().__init__()
        self.corrupted_bytes = corrupted_bytes

    def save(self, name: str, content: object, max_length: int | None = None) -> str:
        self._capture_saved_content(name, content)
        self.objects[name] = self.corrupted_bytes
        return name


class RecordingResolver:
    def __init__(self, storage: Storage | None) -> None:
        self.storage = storage
        self.calls: list[str] = []

    def __call__(self, alias: str) -> Storage:
        self.calls.append(alias)
        if self.storage is None:
            raise KeyError(alias)
        return self.storage


def put_arguments(stream: object, **overrides: object) -> dict[str, object]:
    arguments: dict[str, object] = {
        "stream": stream,
        "project_uid": PROJECT_UID,
        "artifact_type": ArtifactType.ATTACHMENT,
        "artifact_uid": ARTIFACT_UID,
        "created_at": CREATED_AT,
        "content_type": CONTENT_TYPE,
        "storage_alias": "default",
        "max_bytes": ARTIFACT_STREAM_CHUNK_BYTES * 4,
    }
    arguments.update(overrides)
    return arguments


def build_manifest(data: bytes, *, artifact_uid: str = ARTIFACT_UID) -> ArtifactManifest:
    digest = hashlib.sha256(data).hexdigest()
    return ArtifactManifest(
        artifact_uid=artifact_uid,
        project_uid=PROJECT_UID,
        artifact_type=ArtifactType.ATTACHMENT,
        storage_alias="default",
        storage_key=derive_storage_key(
            project_uid=PROJECT_UID,
            artifact_type=ArtifactType.ATTACHMENT,
            artifact_uid=artifact_uid,
            sha256=digest,
        ),
        sha256=digest,
        size_bytes=len(data),
        content_type=CONTENT_TYPE,
        created_at=CREATED_AT,
    )


class ArtifactStoragePutTests(SimpleTestCase):
    def test_put_streams_fixed_chunks_and_verifies_saved_bytes(self):
        data = b"x" * (ARTIFACT_STREAM_CHUNK_BYTES + 37)
        stream = GuardedInputStream(data)
        storage = FakeStorage()
        resolver = RecordingResolver(storage)
        adapter = ArtifactStorageAdapter(storage_resolver=resolver)

        manifest = adapter.put(**put_arguments(stream))

        self.assertEqual(manifest.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(manifest.size_bytes, len(data))
        self.assertEqual(storage.objects[manifest.storage_key], data)
        self.assertEqual(storage.save_calls, [manifest.storage_key])
        self.assertEqual(storage.saved_content_types, [CONTENT_TYPE])
        self.assertEqual(resolver.calls, ["default"])
        self.assertGreaterEqual(len(stream.read_sizes), 3)
        self.assertTrue(all(size == ARTIFACT_STREAM_CHUNK_BYTES for size in stream.read_sizes))
        self.assertTrue(all(size == ARTIFACT_STREAM_CHUNK_BYTES for size in storage.open_read_sizes))

    def test_put_accepts_and_verifies_an_empty_file(self):
        storage = FakeStorage()
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))

        manifest = adapter.put(**put_arguments(GuardedInputStream(b""), max_bytes=0))

        self.assertEqual(manifest.size_bytes, 0)
        self.assertEqual(manifest.sha256, hashlib.sha256(b"").hexdigest())
        self.assertEqual(storage.objects[manifest.storage_key], b"")
        self.assertTrue(adapter.verify(manifest=manifest))

    def test_same_identity_and_content_retry_is_idempotent(self):
        data = b"same-upload"
        storage = FakeStorage()
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))

        first = adapter.put(**put_arguments(GuardedInputStream(data)))
        second = adapter.put(**put_arguments(GuardedInputStream(data)))

        self.assertEqual(first, second)
        self.assertEqual(storage.save_calls, [first.storage_key])
        self.assertEqual(list(storage.objects), [first.storage_key])

    def test_same_content_with_different_artifact_uid_is_not_globally_deduplicated(self):
        data = b"same-content-distinct-artifacts"
        storage = FakeStorage()
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))

        first = adapter.put(**put_arguments(GuardedInputStream(data)))
        second = adapter.put(
            **put_arguments(GuardedInputStream(data), artifact_uid=OTHER_ARTIFACT_UID)
        )

        self.assertNotEqual(first.storage_key, second.storage_key)
        self.assertEqual(len(storage.objects), 2)
        self.assertEqual(storage.objects[first.storage_key], data)
        self.assertEqual(storage.objects[second.storage_key], data)

    def test_caller_size_limit_stops_before_storage_resolution(self):
        storage = FakeStorage()
        resolver = RecordingResolver(storage)
        adapter = ArtifactStorageAdapter(storage_resolver=resolver)

        with self.assertRaises(ArtifactTooLargeError):
            adapter.put(**put_arguments(GuardedInputStream(b"1234"), max_bytes=3))

        self.assertEqual(resolver.calls, [])
        self.assertEqual(storage.objects, {})

    def test_platform_size_limit_is_independent_from_caller_limit(self):
        storage = FakeStorage()
        resolver = RecordingResolver(storage)
        adapter = ArtifactStorageAdapter(storage_resolver=resolver)

        with mock.patch.object(storage_module, "ARTIFACT_HARD_MAX_BYTES", 3):
            with self.assertRaises(ArtifactTooLargeError):
                adapter.put(**put_arguments(GuardedInputStream(b"1234"), max_bytes=100))

        self.assertEqual(resolver.calls, [])
        self.assertEqual(storage.objects, {})

    def test_max_bytes_is_a_strict_non_negative_integer(self):
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(FakeStorage()))
        for value in (True, -1, 1.0, "1"):
            stream = GuardedInputStream(b"x")
            with self.subTest(value=value):
                with self.assertRaises(ArtifactStorageValidationError):
                    adapter.put(**put_arguments(stream, max_bytes=value))
                self.assertEqual(stream.read_sizes, [])

    def test_invalid_metadata_fails_before_read_or_backend_resolution(self):
        stream = GuardedInputStream(b"data")
        resolver = RecordingResolver(FakeStorage())
        adapter = ArtifactStorageAdapter(storage_resolver=resolver)

        with self.assertRaises(ArtifactStorageValidationError):
            adapter.put(**put_arguments(stream, artifact_uid=ARTIFACT_UID.upper()))

        self.assertEqual(stream.read_sizes, [])
        self.assertEqual(resolver.calls, [])

    def test_non_byte_oversized_and_failing_streams_leave_storage_untouched(self):
        cases = (
            (io.StringIO("not-bytes"), ArtifactStreamError),
            (OversizedChunkStream(), ArtifactStreamError),
            (FailingInputStream(), ArtifactStreamError),
        )
        for stream, error_type in cases:
            storage = FakeStorage()
            resolver = RecordingResolver(storage)
            adapter = ArtifactStorageAdapter(storage_resolver=resolver)
            with self.subTest(stream=type(stream).__name__):
                with self.assertRaises(error_type):
                    adapter.put(**put_arguments(stream))
                self.assertEqual(resolver.calls, [])
                self.assertEqual(storage.objects, {})

    def test_storage_alias_is_resolved_only_after_stream_hashing(self):
        stream = GuardedInputStream(b"data")
        resolver = RecordingResolver(None)
        adapter = ArtifactStorageAdapter(storage_resolver=resolver)

        with self.assertRaises(ArtifactStorageConfigurationError):
            adapter.put(**put_arguments(stream))

        self.assertGreaterEqual(len(stream.read_sizes), 2)
        self.assertEqual(resolver.calls, ["default"])


class ArtifactStorageConflictAndRaceTests(SimpleTestCase):
    def test_existing_corrupt_canonical_object_is_never_overwritten_or_deleted(self):
        data = b"good"
        manifest = build_manifest(data)
        storage = FakeStorage()
        storage.objects[manifest.storage_key] = b"evil"
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))

        with self.assertRaises(ArtifactIntegrityError):
            adapter.put(**put_arguments(GuardedInputStream(data)))

        self.assertEqual(storage.objects[manifest.storage_key], b"evil")
        self.assertEqual(storage.save_calls, [])
        self.assertEqual(storage.delete_calls, [])

    def test_auto_rename_race_cleans_copy_and_accepts_matching_canonical_object(self):
        data = b"race-safe"
        storage = RenameRaceStorage(canonical_bytes=data)
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))

        manifest = adapter.put(**put_arguments(GuardedInputStream(data)))

        self.assertEqual(storage.objects[manifest.storage_key], data)
        self.assertIsNotNone(storage.unexpected_name)
        self.assertNotIn(storage.unexpected_name, storage.objects)
        self.assertEqual(storage.delete_calls, [storage.unexpected_name])

    def test_auto_rename_race_cleans_copy_but_preserves_conflicting_canonical_object(self):
        data = b"good"
        storage = RenameRaceStorage(canonical_bytes=b"evil")
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))
        expected = build_manifest(data)

        with self.assertRaises(ArtifactIntegrityError):
            adapter.put(**put_arguments(GuardedInputStream(data)))

        self.assertEqual(storage.objects[expected.storage_key], b"evil")
        self.assertNotIn(storage.unexpected_name, storage.objects)
        self.assertEqual(storage.delete_calls, [storage.unexpected_name])

    def test_auto_rename_without_a_canonical_winner_cleans_copy_and_fails(self):
        data = b"race-missing"
        storage = RenameRaceStorage(canonical_bytes=_MISSING)
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))

        with self.assertRaises(ArtifactIntegrityError):
            adapter.put(**put_arguments(GuardedInputStream(data)))

        self.assertEqual(storage.objects, {})
        self.assertEqual(storage.delete_calls, [storage.unexpected_name])

    def test_auto_rename_cleanup_failure_is_never_reported_as_success(self):
        data = b"cleanup-required"
        storage = UndeletableRenameRaceStorage(canonical_bytes=data)
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))

        with self.assertRaises(ArtifactCleanupError):
            adapter.put(**put_arguments(GuardedInputStream(data)))

        self.assertIn(storage.unexpected_name, storage.objects)

    def test_successful_name_with_corrupt_bytes_fails_verification_without_deleting_canonical(self):
        data = b"good"
        storage = CorruptingStorage(corrupted_bytes=b"evil")
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))
        expected = build_manifest(data)

        with self.assertRaises(ArtifactIntegrityError):
            adapter.put(**put_arguments(GuardedInputStream(data)))

        self.assertEqual(storage.objects[expected.storage_key], b"evil")
        self.assertEqual(storage.delete_calls, [])


class ArtifactStorageReadDeleteTests(SimpleTestCase):
    def test_open_verify_delete_use_storage_api_without_path(self):
        data = b"read-verify-delete"
        storage = FakeStorage()
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))
        manifest = adapter.put(**put_arguments(GuardedInputStream(data)))
        storage.open_read_sizes.clear()

        self.assertTrue(adapter.verify(manifest=manifest))
        self.assertTrue(
            all(size == ARTIFACT_STREAM_CHUNK_BYTES for size in storage.open_read_sizes)
        )
        with adapter.open(manifest=manifest) as stored_file:
            self.assertEqual(stored_file.read(), data)
        self.assertTrue(adapter.delete(manifest=manifest))
        self.assertFalse(adapter.delete(manifest=manifest))
        self.assertEqual(storage.path_calls, 0)

    def test_missing_open_and_verify_fail_while_delete_is_idempotent(self):
        storage = FakeStorage()
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))
        manifest = build_manifest(b"missing")

        with self.assertRaises(ArtifactNotFoundError):
            adapter.open(manifest=manifest)
        with self.assertRaises(ArtifactNotFoundError):
            adapter.verify(manifest=manifest)
        self.assertFalse(adapter.delete(manifest=manifest))

    def test_verify_detects_same_size_hash_mismatch_and_larger_object(self):
        data = b"good"
        storage = FakeStorage()
        adapter = ArtifactStorageAdapter(storage_resolver=RecordingResolver(storage))
        manifest = adapter.put(**put_arguments(GuardedInputStream(data)))

        storage.objects[manifest.storage_key] = b"evil"
        with self.assertRaises(ArtifactIntegrityError):
            adapter.verify(manifest=manifest)

        storage.objects[manifest.storage_key] = data + b"x"
        with self.assertRaises(ArtifactIntegrityError):
            adapter.verify(manifest=manifest)

        self.assertEqual(storage.delete_calls, [])

    def test_each_operation_revalidates_manifest_before_backend_access(self):
        data = b"validated"
        storage = FakeStorage()
        resolver = RecordingResolver(storage)
        adapter = ArtifactStorageAdapter(storage_resolver=resolver)
        manifest = adapter.put(**put_arguments(GuardedInputStream(data)))
        other_key = derive_storage_key(
            project_uid=PROJECT_UID,
            artifact_type=ArtifactType.ATTACHMENT,
            artifact_uid=OTHER_ARTIFACT_UID,
            sha256=manifest.sha256,
        )
        tampered = manifest.model_copy(update={"storage_key": other_key})
        resolver.calls.clear()

        for operation in (adapter.open, adapter.verify, adapter.delete):
            with self.subTest(operation=operation.__name__):
                with self.assertRaises(ArtifactStorageValidationError):
                    operation(manifest=tampered)
        self.assertEqual(resolver.calls, [])

    def test_default_resolver_round_trips_through_temporary_filesystem_storage(self):
        data = b"filesystem-round-trip"
        with tempfile.TemporaryDirectory() as location:
            backend = FileSystemStorage(location=location)
            with mock.patch.object(storage_module, "storages", {"default": backend}):
                adapter = ArtifactStorageAdapter()
                manifest = adapter.put(**put_arguments(GuardedInputStream(data)))

                self.assertIsInstance(backend, FileSystemStorage)
                self.assertTrue(backend.exists(manifest.storage_key))
                self.assertTrue(adapter.verify(manifest=manifest))
                with adapter.open(manifest=manifest) as stored_file:
                    self.assertEqual(stored_file.read(), data)
                self.assertTrue(adapter.delete(manifest=manifest))
                self.assertFalse(backend.exists(manifest.storage_key))
