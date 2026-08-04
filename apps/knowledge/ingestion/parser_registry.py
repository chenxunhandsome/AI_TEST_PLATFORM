"""Isolated parser routing and strict ParsedDocument validation for WP-201.

The module deliberately contains no production parser instance. Callers must
inject a frozen registry, an execution guard, resource limits, and an artifact
storage adapter. Parser capabilities receive only a bounded stream and frozen
value objects; storage references and Django model objects do not cross the
capability boundary.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Protocol

from django.db import connections, router

from apps.knowledge.artifacts import (
    ARTIFACT_HARD_MAX_BYTES,
    ARTIFACT_STREAM_CHUNK_BYTES,
    ArtifactIntegrityError,
    ArtifactManifest,
    ArtifactStorageAdapter,
    ArtifactStorageError,
    ArtifactStorageValidationError,
    ArtifactType,
)
from apps.knowledge.contracts import (
    MAX_PARSED_BLOCKS,
    MAX_PARSED_TEXT_BYTES,
    ParsedDocument,
    ProcessingProfile,
    RevisionStatus,
    SAFE_VERSION_PATTERN,
)
from apps.knowledge.models import ArtifactRevision


_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$", re.ASCII)
_FORMAT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$", re.ASCII)
_MIME_RE = re.compile(
    r"^[!#$%&'*+.^_`|~0-9a-z-]+/[!#$%&'*+.^_`|~0-9a-z-]+$",
    re.ASCII,
)
_VERSION_RE = re.compile(SAFE_VERSION_PATTERN, re.ASCII)

_PDF_MIME = "application/pdf"
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_IMAGE_MIMES = frozenset(("image/jpeg", "image/png"))
_BUILTIN_FORMATS = MappingProxyType(
    {
        "application/csv": "csv",
        "application/json": "json",
        "application/x-yaml": "yaml",
        "application/yaml": "yaml",
        "text/csv": "csv",
        "text/html": "html",
        "text/json": "json",
        "text/markdown": "markdown",
        "text/plain": "text",
        "text/yaml": "yaml",
    }
)
_DOCLING_ROUTES = MappingProxyType(
    {
        _PDF_MIME: ("pdf", "pypdf"),
        _DOCX_MIME: ("docx", "python-docx"),
        _XLSX_MIME: ("xlsx", "spreadsheet-readonly"),
    }
)
_FALLBACK_FAILURES = frozenset(
    (
        "unavailable",
        "unsupported",
    )
)


class ParserFailureKind(str, Enum):
    """Closed, safe parser failure surface."""

    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"
    SECURITY = "security"
    CORRUPT = "corrupt"
    ENCRYPTED = "encrypted"
    LIMIT_EXCEEDED = "limit_exceeded"
    CANCELLED = "cancelled"
    MIME_MISMATCH = "mime_mismatch"
    INVALID_OUTPUT = "invalid_output"
    INTERNAL_ERROR = "internal_error"
    CAPABILITY_MISSING = "capability_missing"


class ParserExecutionError(RuntimeError):
    """Fixed parser error that retains no third-party exception material."""

    def __init__(self, kind: ParserFailureKind) -> None:
        if type(kind) is not ParserFailureKind:
            kind = ParserFailureKind.INTERNAL_ERROR
        self.kind = kind
        self.safe_code = f"parser_{kind.value}"
        super().__init__("Parser execution failed.")


class ParserCapabilityError(ParserExecutionError):
    """Fail-closed registry, route, or frozen-capability mismatch."""

    def __init__(self) -> None:
        super().__init__(ParserFailureKind.CAPABILITY_MISSING)
        self.args = ("Parser capability is unavailable.",)


@dataclass(frozen=True, slots=True)
class ParserLimits:
    """Explicit worker-enforced parser resource envelope."""

    max_input_bytes: int = 50 * 1024 * 1024
    max_output_bytes: int = MAX_PARSED_TEXT_BYTES
    max_blocks: int = MAX_PARSED_BLOCKS
    max_pages: int = 2_000
    wall_clock_seconds: int = 300
    cpu_seconds: int = 240
    memory_bytes: int = 1024 * 1024 * 1024
    max_open_files: int = 64

    def __post_init__(self) -> None:
        integer_values = (
            self.max_input_bytes,
            self.max_output_bytes,
            self.max_blocks,
            self.max_pages,
            self.wall_clock_seconds,
            self.cpu_seconds,
            self.memory_bytes,
            self.max_open_files,
        )
        if any(type(value) is not int for value in integer_values):
            raise ParserCapabilityError()
        if not 1 <= self.max_input_bytes <= ARTIFACT_HARD_MAX_BYTES:
            raise ParserCapabilityError()
        if not 1 <= self.max_output_bytes <= MAX_PARSED_TEXT_BYTES:
            raise ParserCapabilityError()
        if not 1 <= self.max_blocks <= MAX_PARSED_BLOCKS:
            raise ParserCapabilityError()
        if not 1 <= self.max_pages <= 2_000:
            raise ParserCapabilityError()
        if not 1 <= self.wall_clock_seconds <= 3_600:
            raise ParserCapabilityError()
        if not 1 <= self.cpu_seconds <= 3_600:
            raise ParserCapabilityError()
        if not 16 * 1024 * 1024 <= self.memory_bytes <= 16 * 1024 * 1024 * 1024:
            raise ParserCapabilityError()
        if not 1 <= self.max_open_files <= 4_096:
            raise ParserCapabilityError()


class ParserExecutionGuard(Protocol):
    """Worker isolation seam for cancellation and resource checkpoints."""

    def checkpoint(self, *, limits: ParserLimits) -> None: ...


@dataclass(frozen=True, slots=True)
class ParserContext:
    """Frozen processing snapshot passed to one parser invocation."""

    processing_profile: ProcessingProfile
    limits: ParserLimits
    guard: ParserExecutionGuard

    def __post_init__(self) -> None:
        if (
            type(self.processing_profile) is not ProcessingProfile
            or type(self.limits) is not ParserLimits
            or not callable(getattr(self.guard, "checkpoint", None))
        ):
            raise ParserCapabilityError()

    def checkpoint(self) -> None:
        try:
            self.guard.checkpoint(limits=self.limits)
        except ParserExecutionError as exc:
            raise ParserExecutionError(exc.kind) from None
        except Exception:
            raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR) from None


class ParserAdapter(Protocol):
    """Parser capability boundary; implementations are injected per registry."""

    def parse(
        self,
        stream: object,
        *,
        detected_mime: str,
        context: ParserContext,
        limits: ParserLimits,
    ) -> ParsedDocument: ...


@dataclass(frozen=True, slots=True)
class ParserBinding:
    """Versioned adapter registration for exact detected MIME values."""

    name: str
    version: str
    supported_mimes: tuple[str, ...]
    adapter: ParserAdapter

    def __post_init__(self) -> None:
        if type(self.name) is not str or _IDENTIFIER_RE.fullmatch(self.name) is None:
            raise ParserCapabilityError()
        if type(self.version) is not str or _VERSION_RE.fullmatch(self.version) is None:
            raise ParserCapabilityError()
        if (
            type(self.supported_mimes) is not tuple
            or not self.supported_mimes
            or len(self.supported_mimes) != len(set(self.supported_mimes))
        ):
            raise ParserCapabilityError()
        for detected_mime in self.supported_mimes:
            if not _is_detected_mime(detected_mime):
                raise ParserCapabilityError()
        if not callable(getattr(self.adapter, "parse", None)):
            raise ParserCapabilityError()


@dataclass(frozen=True, slots=True)
class ParserRoute:
    """One deterministic primary and at most one same-format fallback."""

    detected_mime: str
    format_name: str
    primary: ParserBinding
    fallback: ParserBinding | None = None
    requires_ocr: bool = False

    def __post_init__(self) -> None:
        if not _is_detected_mime(self.detected_mime):
            raise ParserCapabilityError()
        if type(self.format_name) is not str or _FORMAT_RE.fullmatch(self.format_name) is None:
            raise ParserCapabilityError()
        if type(self.primary) is not ParserBinding:
            raise ParserCapabilityError()
        if self.fallback is not None and type(self.fallback) is not ParserBinding:
            raise ParserCapabilityError()
        if type(self.requires_ocr) is not bool:
            raise ParserCapabilityError()
        if self.detected_mime not in self.primary.supported_mimes:
            raise ParserCapabilityError()
        if self.fallback is not None and self.detected_mime not in self.fallback.supported_mimes:
            raise ParserCapabilityError()
        self._validate_policy()

    def _validate_policy(self) -> None:
        docling_policy = _DOCLING_ROUTES.get(self.detected_mime)
        if docling_policy is not None:
            expected_format, expected_fallback = docling_policy
            if (
                self.format_name != expected_format
                or self.primary.name != "docling"
                or self.requires_ocr
            ):
                raise ParserCapabilityError()
            if self.fallback is not None and self.fallback.name != expected_fallback:
                raise ParserCapabilityError()
            return

        builtin_format = _BUILTIN_FORMATS.get(self.detected_mime)
        if builtin_format is not None:
            if (
                self.format_name != builtin_format
                or not self.primary.name.startswith("builtin-")
                or self.fallback is not None
                or self.requires_ocr
            ):
                raise ParserCapabilityError()
            return

        if self.detected_mime in _IMAGE_MIMES:
            if (
                self.format_name != "image"
                or self.primary.name != "ocr"
                or self.fallback is not None
                or not self.requires_ocr
            ):
                raise ParserCapabilityError()
            return
        raise ParserCapabilityError()


@dataclass(frozen=True, slots=True)
class ParserRegistry:
    """Explicit immutable route table; no module-global instance is created."""

    version: str
    route_policy_version: str
    routes: tuple[ParserRoute, ...]

    def __post_init__(self) -> None:
        if (
            type(self.version) is not str
            or _VERSION_RE.fullmatch(self.version) is None
            or type(self.route_policy_version) is not str
            or _VERSION_RE.fullmatch(self.route_policy_version) is None
            or type(self.routes) is not tuple
            or not self.routes
            or any(type(route) is not ParserRoute for route in self.routes)
        ):
            raise ParserCapabilityError()
        detected_mimes = tuple(route.detected_mime for route in self.routes)
        if len(detected_mimes) != len(set(detected_mimes)):
            raise ParserCapabilityError()

    def route_for(self, detected_mime: str) -> ParserRoute:
        if not _is_detected_mime(detected_mime):
            raise ParserCapabilityError()
        for route in self.routes:
            if route.detected_mime == detected_mime:
                return route
        raise ParserCapabilityError()


@dataclass(frozen=True, slots=True)
class ParsedArtifactResult:
    """In-memory action 7 result; persistence belongs to later actions."""

    document: ParsedDocument
    parser_name: str
    parser_version: str
    fallback_used: bool

    def __post_init__(self) -> None:
        if (
            type(self.document) is not ParsedDocument
            or type(self.parser_name) is not str
            or _IDENTIFIER_RE.fullmatch(self.parser_name) is None
            or type(self.parser_version) is not str
            or _VERSION_RE.fullmatch(self.parser_version) is None
            or type(self.fallback_used) is not bool
        ):
            raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)


class _BoundedParserStream:
    """Read-only parser stream with no name, path, or storage reference."""

    __slots__ = ("__bytes_read", "__failed_kind", "__max_bytes", "__reader")

    def __init__(self, source: object, *, max_bytes: int) -> None:
        reader = getattr(source, "read", None)
        if not callable(reader) or type(max_bytes) is not int or max_bytes < 1:
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        self.__reader = reader
        self.__max_bytes = max_bytes
        self.__bytes_read = 0
        self.__failed_kind: ParserFailureKind | None = None

    @property
    def failed_kind(self) -> ParserFailureKind | None:
        return self.__failed_kind

    def read(self, size: int = -1) -> bytes:
        if type(size) is not int or not 1 <= size <= ARTIFACT_STREAM_CHUNK_BYTES:
            self.__failed_kind = ParserFailureKind.LIMIT_EXCEEDED
            raise ParserExecutionError(self.__failed_kind)
        try:
            raw = self.__reader(size)
        except Exception:
            self.__failed_kind = ParserFailureKind.INTERNAL_ERROR
            raise ParserExecutionError(self.__failed_kind) from None
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            self.__failed_kind = ParserFailureKind.SECURITY
            raise ParserExecutionError(self.__failed_kind)
        chunk = bytes(raw)
        if len(chunk) > size:
            self.__failed_kind = ParserFailureKind.SECURITY
            raise ParserExecutionError(self.__failed_kind)
        next_size = self.__bytes_read + len(chunk)
        if next_size > self.__max_bytes:
            self.__failed_kind = ParserFailureKind.LIMIT_EXCEEDED
            raise ParserExecutionError(self.__failed_kind)
        self.__bytes_read = next_size
        return chunk


def _is_detected_mime(value: object) -> bool:
    return (
        type(value) is str
        and len(value) <= 127
        and value == value.lower()
        and _MIME_RE.fullmatch(value) is not None
    )


def _database_alias(revision: ArtifactRevision) -> str:
    return revision._state.db or router.db_for_read(ArtifactRevision)


def _raise_sanitized(error: ParserExecutionError) -> None:
    raise ParserExecutionError(error.kind) from None


def _validated_boundary(
    *,
    revision: ArtifactRevision,
    raw_manifest: ArtifactManifest,
    storage: ArtifactStorageAdapter,
    registry: ParserRegistry,
    limits: ParserLimits,
    guard: ParserExecutionGuard,
) -> tuple[ArtifactManifest, ProcessingProfile, ParserRoute, ParserContext]:
    if (
        type(revision) is not ArtifactRevision
        or revision._state.adding
        or revision.pk is None
        or type(raw_manifest) is not ArtifactManifest
        or type(storage) is not ArtifactStorageAdapter
        or type(registry) is not ParserRegistry
        or type(limits) is not ParserLimits
        or not callable(getattr(guard, "checkpoint", None))
    ):
        raise ParserExecutionError(ParserFailureKind.SECURITY)
    if connections[_database_alias(revision)].in_atomic_block:
        raise ParserExecutionError(ParserFailureKind.SECURITY)
    if revision.status != RevisionStatus.PROCESSING.value:
        raise ParserExecutionError(ParserFailureKind.SECURITY)

    try:
        profile = ProcessingProfile.model_validate(revision.processing_profile)
    except Exception:
        raise ParserExecutionError(ParserFailureKind.SECURITY) from None
    if (
        registry.version != profile.parser_registry_version
        or registry.route_policy_version != profile.parser_route_policy_version
    ):
        raise ParserCapabilityError()

    try:
        canonical_manifest = ArtifactManifest.model_validate(
            raw_manifest.model_dump(mode="python", round_trip=True)
        )
        revision_manifest = ArtifactManifest.model_validate(revision.raw_manifest)
        project_uid = revision.project.uid
        artifact_project_id = revision.artifact.project_id
    except Exception:
        raise ParserExecutionError(ParserFailureKind.SECURITY) from None
    if (
        canonical_manifest != revision_manifest
        or canonical_manifest.project_uid != project_uid
        or artifact_project_id != revision.project_id
        or canonical_manifest.artifact_type is not ArtifactType.SOURCE_RAW
        or canonical_manifest.sha256 != revision.raw_content_hash
        or canonical_manifest.size_bytes != revision.raw_size
        or canonical_manifest.content_type != revision.detected_mime
        or not _is_detected_mime(revision.detected_mime)
    ):
        raise ParserExecutionError(ParserFailureKind.SECURITY)
    if canonical_manifest.size_bytes > limits.max_input_bytes:
        raise ParserExecutionError(ParserFailureKind.LIMIT_EXCEEDED)

    route = registry.route_for(canonical_manifest.content_type)
    if route.requires_ocr:
        if (
            profile.ocr_capability_version is None
            or profile.ocr_capability_version != route.primary.version
        ):
            raise ParserCapabilityError()
    context = ParserContext(
        processing_profile=profile,
        limits=limits,
        guard=guard,
    )
    return canonical_manifest, profile, route, context


def _validate_document(
    result: object,
    *,
    detected_mime: str,
    limits: ParserLimits,
) -> ParsedDocument:
    if type(result) is not ParsedDocument:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)
    try:
        allowed_fields = frozenset(ParsedDocument.model_fields)
        if not set(result.__dict__).issubset(allowed_fields):
            raise ValueError
        document = ParsedDocument(
            schema_version=result.schema_version,
            detected_mime=result.detected_mime,
            title=result.title,
            language=result.language,
            attributes=result.attributes,
            diagnostics=result.diagnostics,
            blocks=result.blocks,
        )
    except Exception:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT) from None
    if document.detected_mime != detected_mime:
        raise ParserExecutionError(ParserFailureKind.MIME_MISMATCH)
    if (
        len(document.blocks) > limits.max_blocks
        or document.total_text_bytes > limits.max_output_bytes
        or (
            document.attributes.page_count is not None
            and document.attributes.page_count > limits.max_pages
        )
    ):
        raise ParserExecutionError(ParserFailureKind.LIMIT_EXCEEDED)
    return document


def _execute_binding(
    *,
    binding: ParserBinding,
    manifest: ArtifactManifest,
    storage: ArtifactStorageAdapter,
    context: ParserContext,
) -> ParsedDocument:
    context.checkpoint()
    stored = None
    controlled = None
    try:
        stored = storage.open(manifest=manifest)
        controlled = _BoundedParserStream(stored, max_bytes=manifest.size_bytes)
        result = binding.adapter.parse(
            controlled,
            detected_mime=manifest.content_type,
            context=context,
            limits=context.limits,
        )
    except ParserExecutionError as exc:
        _raise_sanitized(exc)
    except ArtifactStorageError:
        raise ParserExecutionError(ParserFailureKind.UNAVAILABLE) from None
    except Exception:
        raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR) from None
    finally:
        if stored is not None:
            try:
                stored.close()
            except Exception:
                pass
    if controlled is None:
        raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR)
    if controlled.failed_kind is not None:
        raise ParserExecutionError(controlled.failed_kind)
    document = _validate_document(
        result,
        detected_mime=manifest.content_type,
        limits=context.limits,
    )
    context.checkpoint()
    return document


def parse_verified_artifact(
    *,
    revision: ArtifactRevision,
    raw_manifest: ArtifactManifest,
    storage: ArtifactStorageAdapter,
    registry: ParserRegistry,
    limits: ParserLimits,
    guard: ParserExecutionGuard,
) -> ParsedArtifactResult:
    """Parse one security-validated raw artifact without persisting output.

    The caller must invoke this outside a database transaction. This action 7
    boundary intentionally does not write a parsed manifest, parser evidence,
    Job checkpoint, Revision status, chunks, current pointer, or Outbox event.
    """

    manifest, _, route, context = _validated_boundary(
        revision=revision,
        raw_manifest=raw_manifest,
        storage=storage,
        registry=registry,
        limits=limits,
        guard=guard,
    )
    context.checkpoint()
    try:
        storage.verify(manifest=manifest)
    except (ArtifactIntegrityError, ArtifactStorageValidationError):
        raise ParserExecutionError(ParserFailureKind.SECURITY) from None
    except ArtifactStorageError:
        raise ParserExecutionError(ParserFailureKind.UNAVAILABLE) from None
    except Exception:
        raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR) from None

    selected = route.primary
    fallback_used = False
    try:
        document = _execute_binding(
            binding=selected,
            manifest=manifest,
            storage=storage,
            context=context,
        )
    except ParserExecutionError as exc:
        if exc.kind.value not in _FALLBACK_FAILURES or route.fallback is None:
            _raise_sanitized(exc)
        selected = route.fallback
        fallback_used = True
        document = _execute_binding(
            binding=selected,
            manifest=manifest,
            storage=storage,
            context=context,
        )
    if selected.name == "pypdf" and not any(
        block.text is not None and bool(block.text.strip()) for block in document.blocks
    ):
        raise ParserExecutionError(ParserFailureKind.UNSUPPORTED)

    return ParsedArtifactResult(
        document=document,
        parser_name=selected.name,
        parser_version=selected.version,
        fallback_used=fallback_used,
    )


__all__ = [
    "ParsedArtifactResult",
    "ParserAdapter",
    "ParserBinding",
    "ParserCapabilityError",
    "ParserContext",
    "ParserExecutionError",
    "ParserExecutionGuard",
    "ParserFailureKind",
    "ParserLimits",
    "ParserRegistry",
    "ParserRoute",
    "parse_verified_artifact",
]
