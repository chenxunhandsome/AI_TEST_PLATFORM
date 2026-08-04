"""WP-201 action 7 parser routing, fallback, and isolation coverage."""

from __future__ import annotations

import ast
import hashlib
import inspect
import io
from dataclasses import FrozenInstanceError

from django.core.files.storage import Storage
from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.knowledge import contracts as contracts_module
from apps.knowledge.artifacts import (
    ARTIFACT_STREAM_CHUNK_BYTES,
    ArtifactManifest,
    ArtifactStorageAdapter,
    ArtifactType,
)
from apps.knowledge.contracts import (
    ACLSnapshot,
    BlockAttributes,
    DocumentAttributes,
    Locator,
    ParsedBlock,
    ParsedDocument,
    ParserDiagnosticsCounts,
    ProcessingProfile,
)
from apps.knowledge.ingestion import parser_registry as parser_registry_module
from apps.knowledge.ingestion.parser_registry import (
    ParsedArtifactResult,
    ParserBinding,
    ParserCapabilityError,
    ParserExecutionError,
    ParserFailureKind,
    ParserLimits,
    ParserRegistry,
    ParserRoute,
    parse_verified_artifact,
)
from apps.knowledge.models import ArtifactRevision, KnowledgeArtifact, KnowledgeSource
from apps.projects.models import Project
from apps.users.models import User


PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class TrackingFile(io.BytesIO):
    def __init__(self, data: bytes, read_sizes: list[int]) -> None:
        super().__init__(data)
        self.read_sizes = read_sizes

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return super().read(size)


class MemoryStorage(Storage):
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.open_read_sizes: list[int] = []
        self.path_calls = 0

    def exists(self, name: str) -> bool:
        return name in self.objects

    def open(self, name: str, mode: str = "rb") -> TrackingFile:
        if mode != "rb" or name not in self.objects:
            raise FileNotFoundError(name)
        return TrackingFile(self.objects[name], self.open_read_sizes)

    def save(self, name: str, content: object, max_length: int | None = None) -> str:
        reader = getattr(content, "read")
        seek = getattr(content, "seek")
        seek(0)
        chunks: list[bytes] = []
        while True:
            chunk = reader(8192)
            if not chunk:
                break
            chunks.append(chunk)
        self.objects[name] = b"".join(chunks)
        return name

    def delete(self, name: str) -> None:
        self.objects.pop(name, None)

    def path(self, name: str) -> str:
        self.path_calls += 1
        raise AssertionError("parser orchestration must never request a storage path")


class RecordingGuard:
    def __init__(self, error: ParserExecutionError | None = None) -> None:
        self.error = error
        self.calls = 0
        self.limits: list[ParserLimits] = []

    def checkpoint(self, *, limits: ParserLimits) -> None:
        self.calls += 1
        self.limits.append(limits)
        if self.error is not None:
            raise self.error


class FakeParser:
    def __init__(
        self,
        result: object,
        *,
        error: Exception | None = None,
        unbounded_read: bool = False,
    ) -> None:
        self.result = result
        self.error = error
        self.unbounded_read = unbounded_read
        self.calls = 0
        self.detected_mimes: list[str] = []
        self.contexts: list[object] = []
        self.limits: list[ParserLimits] = []
        self.stream_shapes: list[tuple[bool, bool, bool]] = []
        self.in_atomic_blocks: list[bool] = []

    def parse(self, stream, *, detected_mime: str, context, limits: ParserLimits):
        self.calls += 1
        self.detected_mimes.append(detected_mime)
        self.contexts.append(context)
        self.limits.append(limits)
        self.stream_shapes.append(
            (
                hasattr(stream, "name"),
                hasattr(stream, "path"),
                hasattr(stream, "storage_key"),
            )
        )
        self.in_atomic_blocks.append(connection.in_atomic_block)
        context.checkpoint()
        if self.error is not None:
            raise self.error
        if self.unbounded_read:
            stream.read()
        else:
            while stream.read(4):
                pass
        return self.result


def parsed_document(detected_mime: str = PDF_MIME) -> ParsedDocument:
    block = ParsedBlock(
        block_id="paragraph-0001",
        block_kind="paragraph",
        structural_path="/paragraph:0:body",
        text="Deterministic fixture body",
        locator=Locator(paragraph=0, block="paragraph-0001"),
        attributes=BlockAttributes(),
        derived=False,
        child_refs=(),
    )
    return ParsedDocument(
        detected_mime=detected_mime,
        title="Fixture",
        language="en",
        attributes=DocumentAttributes(source_block_count=1),
        diagnostics=ParserDiagnosticsCounts(),
        blocks=(block,),
    )


class ParserRegistryTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(username="wp201-parser-owner")
        self.project = Project.objects.create(name="WP-201 Parser Project", owner=self.owner)
        self.storage = MemoryStorage()
        self.adapter = ArtifactStorageAdapter(storage_resolver=lambda alias: self.storage)
        self.guard = RecordingGuard()
        self.limits = ParserLimits(
            max_input_bytes=1024,
            max_output_bytes=1024,
            max_blocks=10,
            max_pages=10,
            wall_clock_seconds=30,
            cpu_seconds=20,
            memory_bytes=64 * 1024 * 1024,
            max_open_files=16,
        )

    def profile(self, **overrides) -> dict[str, object]:
        values = {
            "security_policy_version": "security/1.0",
            "mime_policy_version": "mime/1.0",
            "parser_registry_version": "parser-registry/1.0",
            "parser_route_policy_version": "parser-route/1.0",
            "tokenizer_version": "tokenizer/1.0",
            "dlp_policy_version": "dlp/1.0",
        }
        values.update(overrides)
        return ProcessingProfile(**values).model_dump(mode="json")

    def revision(
        self,
        *,
        detected_mime: str = PDF_MIME,
        data: bytes = b"%PDF-parser-fixture",
        profile: dict[str, object] | None = None,
    ) -> tuple[ArtifactRevision, ArtifactManifest]:
        source, _ = KnowledgeSource.objects.get_or_create(
            project=self.project,
            source_type="upload",
            source_key="manual_upload",
            defaults={
                "display_name": "Manual upload",
                "status": "active",
                "created_by": self.owner,
            },
        )
        digest = hashlib.sha256(data).hexdigest()
        artifact = KnowledgeArtifact.objects.create(
            project=self.project,
            source=source,
            external_id=f"sha256:{digest}:{generate_uuid7()}",
            artifact_kind="document",
            title="Parser fixture",
            acl_mode="project",
            acl_snapshot=ACLSnapshot(mode="project", entries=()).model_dump(mode="json"),
            created_by=self.owner,
        )
        manifest = self.adapter.put(
            stream=io.BytesIO(data),
            project_uid=self.project.uid,
            artifact_type=ArtifactType.SOURCE_RAW,
            artifact_uid=generate_uuid7(),
            created_at=timezone.now(),
            content_type=detected_mime,
            storage_alias="knowledge_raw",
            max_bytes=1024,
        )
        revision_number = ArtifactRevision.objects.filter(artifact=artifact).count() + 1
        revision = ArtifactRevision.objects.create(
            project=self.project,
            artifact=artifact,
            revision_number=revision_number,
            raw_content_hash=manifest.sha256,
            raw_size=manifest.size_bytes,
            processing_profile=profile or self.profile(),
            display_filename="fixture.bin",
            detected_mime=detected_mime,
            raw_manifest=manifest.model_dump(mode="json"),
            status="processing",
            created_by=self.owner,
        )
        return revision, manifest

    @staticmethod
    def binding(
        name: str,
        adapter: FakeParser,
        detected_mime: str,
        *,
        version: str | None = None,
    ) -> ParserBinding:
        return ParserBinding(
            name=name,
            version=version or f"{name}/1.0",
            supported_mimes=(detected_mime,),
            adapter=adapter,
        )

    def registry(self, *routes: ParserRoute, **overrides) -> ParserRegistry:
        values = {
            "version": "parser-registry/1.0",
            "route_policy_version": "parser-route/1.0",
            "routes": tuple(routes),
        }
        values.update(overrides)
        return ParserRegistry(**values)

    def pdf_route(
        self,
        primary: FakeParser,
        fallback: FakeParser | None = None,
    ) -> ParserRoute:
        return ParserRoute(
            detected_mime=PDF_MIME,
            format_name="pdf",
            primary=self.binding("docling", primary, PDF_MIME),
            fallback=(
                self.binding("pypdf", fallback, PDF_MIME) if fallback is not None else None
            ),
        )

    def parse(
        self,
        revision: ArtifactRevision,
        manifest: ArtifactManifest,
        registry: ParserRegistry,
        **overrides,
    ) -> ParsedArtifactResult:
        values = {
            "revision": revision,
            "raw_manifest": manifest,
            "storage": self.adapter,
            "registry": registry,
            "limits": self.limits,
            "guard": self.guard,
        }
        values.update(overrides)
        return parse_verified_artifact(**values)

    def test_registry_is_explicit_frozen_versioned_and_has_no_global_instance(self):
        parser = FakeParser(parsed_document())
        registry = self.registry(self.pdf_route(parser))

        with self.assertRaises((AttributeError, FrozenInstanceError, TypeError)):
            registry.version = "changed/1.0"
        with self.assertRaises((AttributeError, FrozenInstanceError, TypeError)):
            registry.routes = ()
        self.assertFalse(
            any(isinstance(value, ParserRegistry) for value in vars(parser_registry_module).values())
        )

        revision, manifest = self.revision()
        mismatches = (
            self.registry(self.pdf_route(parser), version="parser-registry/2.0"),
            self.registry(
                self.pdf_route(parser),
                route_policy_version="parser-route/2.0",
            ),
        )
        for mismatch in mismatches:
            with self.subTest(version=mismatch.version, policy=mismatch.route_policy_version):
                with self.assertRaises(ParserCapabilityError):
                    self.parse(revision, manifest, mismatch)
        self.assertEqual(parser.calls, 0)

    def test_manifest_revision_identity_and_detected_mime_are_revalidated(self):
        revision, manifest = self.revision()
        parser = FakeParser(parsed_document())
        registry = self.registry(self.pdf_route(parser))
        other_manifest = self.adapter.put(
            stream=io.BytesIO(b"other bytes"),
            project_uid=self.project.uid,
            artifact_type=ArtifactType.SOURCE_RAW,
            artifact_uid=generate_uuid7(),
            created_at=timezone.now(),
            content_type=PDF_MIME,
            storage_alias="knowledge_raw",
            max_bytes=1024,
        )

        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(revision, other_manifest, registry)
        self.assertEqual(caught.exception.kind, ParserFailureKind.SECURITY)

        revision.raw_size += 1
        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(revision, manifest, registry)
        self.assertEqual(caught.exception.kind, ParserFailureKind.SECURITY)
        self.assertEqual(parser.calls, 0)

    def test_primary_success_uses_only_bounded_reference_free_stream(self):
        revision, manifest = self.revision()
        primary = FakeParser(parsed_document())
        fallback = FakeParser(parsed_document())

        result = self.parse(revision, manifest, self.registry(self.pdf_route(primary, fallback)))

        self.assertIsInstance(result, ParsedArtifactResult)
        self.assertEqual(result.parser_name, "docling")
        self.assertEqual(result.parser_version, "docling/1.0")
        self.assertFalse(result.fallback_used)
        self.assertEqual(result.document, parsed_document())
        self.assertEqual(primary.calls, 1)
        self.assertEqual(fallback.calls, 0)
        self.assertEqual(primary.stream_shapes, [(False, False, False)])
        self.assertEqual(primary.in_atomic_blocks, [False])
        self.assertEqual(self.storage.path_calls, 0)
        self.assertTrue(all(size != -1 for size in self.storage.open_read_sizes))

    def test_docling_unavailable_or_unsupported_uses_one_pdf_fallback(self):
        revision, manifest = self.revision()
        for kind in (ParserFailureKind.UNAVAILABLE, ParserFailureKind.UNSUPPORTED):
            primary = FakeParser(parsed_document(), error=ParserExecutionError(kind))
            fallback = FakeParser(parsed_document())
            with self.subTest(kind=kind.value):
                result = self.parse(
                    revision,
                    manifest,
                    self.registry(self.pdf_route(primary, fallback)),
                )
                self.assertTrue(result.fallback_used)
                self.assertEqual(result.parser_name, "pypdf")
                self.assertEqual(primary.calls, 1)
                self.assertEqual(fallback.calls, 1)

    def test_docx_and_xlsx_allow_only_their_configured_same_format_fallback(self):
        cases = (
            (DOCX_MIME, "docx", "python-docx"),
            (XLSX_MIME, "xlsx", "spreadsheet-readonly"),
        )
        for detected_mime, format_name, fallback_name in cases:
            revision, manifest = self.revision(detected_mime=detected_mime)
            primary = FakeParser(
                parsed_document(detected_mime),
                error=ParserExecutionError(ParserFailureKind.UNAVAILABLE),
            )
            fallback = FakeParser(parsed_document(detected_mime))
            route = ParserRoute(
                detected_mime=detected_mime,
                format_name=format_name,
                primary=self.binding("docling", primary, detected_mime),
                fallback=self.binding(fallback_name, fallback, detected_mime),
            )
            with self.subTest(format_name=format_name):
                result = self.parse(revision, manifest, self.registry(route))
                self.assertEqual(result.parser_name, fallback_name)
                self.assertTrue(result.fallback_used)

        parser = FakeParser(parsed_document())
        with self.assertRaises(ParserCapabilityError):
            ParserRoute(
                detected_mime=PDF_MIME,
                format_name="pdf",
                primary=self.binding("docling", parser, PDF_MIME),
                fallback=self.binding("python-docx", parser, DOCX_MIME),
            )

    def test_deterministic_builtin_has_no_implicit_fallback(self):
        mime = "text/plain"
        revision, manifest = self.revision(detected_mime=mime, data=b"fixture text")
        builtin = FakeParser(parsed_document(mime))
        route = ParserRoute(
            detected_mime=mime,
            format_name="text",
            primary=self.binding("builtin-text", builtin, mime),
        )

        result = self.parse(revision, manifest, self.registry(route))

        self.assertEqual(result.parser_name, "builtin-text")
        self.assertFalse(result.fallback_used)
        self.assertEqual(builtin.calls, 1)

    def test_image_route_requires_matching_frozen_ocr_capability(self):
        mime = "image/png"
        parser = FakeParser(parsed_document(mime))
        route = ParserRoute(
            detected_mime=mime,
            format_name="image",
            primary=self.binding("ocr", parser, mime, version="ocr/1.0"),
            requires_ocr=True,
        )
        registry = self.registry(route)

        revision, manifest = self.revision(detected_mime=mime, data=b"png-fixture")
        with self.assertRaises(ParserCapabilityError):
            self.parse(revision, manifest, registry)
        self.assertEqual(parser.calls, 0)

        revision, manifest = self.revision(
            detected_mime=mime,
            data=b"png-fixture-with-ocr",
            profile=self.profile(ocr_capability_version="ocr/1.0"),
        )
        result = self.parse(revision, manifest, registry)
        self.assertEqual(result.parser_name, "ocr")

    def test_security_corrupt_limit_mime_schema_and_unknown_failures_never_fallback(self):
        revision, manifest = self.revision()
        forbidden = (
            ParserFailureKind.SECURITY,
            ParserFailureKind.CORRUPT,
            ParserFailureKind.ENCRYPTED,
            ParserFailureKind.LIMIT_EXCEEDED,
            ParserFailureKind.CANCELLED,
            ParserFailureKind.MIME_MISMATCH,
            ParserFailureKind.INVALID_OUTPUT,
            ParserFailureKind.INTERNAL_ERROR,
            ParserFailureKind.CAPABILITY_MISSING,
        )
        for kind in forbidden:
            primary = FakeParser(parsed_document(), error=ParserExecutionError(kind))
            fallback = FakeParser(parsed_document())
            with self.subTest(kind=kind.value):
                with self.assertRaises(ParserExecutionError) as caught:
                    self.parse(
                        revision,
                        manifest,
                        self.registry(self.pdf_route(primary, fallback)),
                    )
                self.assertEqual(caught.exception.kind, kind)
                self.assertEqual(fallback.calls, 0)

        primary = FakeParser(parsed_document(), error=RuntimeError("private parser path detail"))
        fallback = FakeParser(parsed_document())
        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(revision, manifest, self.registry(self.pdf_route(primary, fallback)))
        self.assertEqual(caught.exception.kind, ParserFailureKind.INTERNAL_ERROR)
        self.assertNotIn("private parser path detail", str(caught.exception))
        self.assertEqual(fallback.calls, 0)

    def test_fallback_failure_stops_after_the_single_configured_hop(self):
        revision, manifest = self.revision()
        primary = FakeParser(
            parsed_document(),
            error=ParserExecutionError(ParserFailureKind.UNAVAILABLE),
        )
        fallback = FakeParser(
            parsed_document(),
            error=ParserExecutionError(ParserFailureKind.UNAVAILABLE),
        )

        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(revision, manifest, self.registry(self.pdf_route(primary, fallback)))

        self.assertEqual(caught.exception.kind, ParserFailureKind.UNAVAILABLE)
        self.assertEqual(primary.calls, 1)
        self.assertEqual(fallback.calls, 1)

    def test_pypdf_fallback_cannot_report_textless_pdf_as_ocr_success(self):
        revision, manifest = self.revision()
        primary = FakeParser(
            parsed_document(),
            error=ParserExecutionError(ParserFailureKind.UNAVAILABLE),
        )
        textless = ParsedDocument(
            detected_mime=PDF_MIME,
            attributes=DocumentAttributes(page_count=1, source_block_count=1),
            diagnostics=ParserDiagnosticsCounts(),
            blocks=(
                ParsedBlock(
                    block_id="page-break-0001",
                    block_kind="page_break",
                    structural_path="/page_break:0:page-1",
                    text=None,
                    locator=Locator(page=1, block="page-break-0001"),
                    attributes=BlockAttributes(),
                    derived=False,
                    child_refs=(),
                ),
            ),
        )
        fallback = FakeParser(textless)

        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(revision, manifest, self.registry(self.pdf_route(primary, fallback)))

        self.assertEqual(caught.exception.kind, ParserFailureKind.UNSUPPORTED)
        self.assertEqual(primary.calls, 1)
        self.assertEqual(fallback.calls, 1)

    def test_invalid_parser_result_wrong_mime_and_output_limits_fail_closed(self):
        revision, manifest = self.revision()
        invalid_document = ParsedDocument.model_construct(
            detected_mime=PDF_MIME,
            attributes=DocumentAttributes(source_block_count=0),
            diagnostics=ParserDiagnosticsCounts(),
            blocks=(),
        )
        results = (
            {"raw_response": "not a contract"},
            parsed_document("text/plain"),
            invalid_document,
        )
        for output in results:
            parser = FakeParser(output)
            with self.subTest(output_type=type(output).__name__):
                with self.assertRaises(ParserExecutionError) as caught:
                    self.parse(revision, manifest, self.registry(self.pdf_route(parser)))
                self.assertIn(
                    caught.exception.kind,
                    (ParserFailureKind.INVALID_OUTPUT, ParserFailureKind.MIME_MISMATCH),
                )

        parser = FakeParser(parsed_document())
        tiny_output_limit = ParserLimits(
            max_input_bytes=1024,
            max_output_bytes=1,
            max_blocks=10,
            max_pages=10,
            wall_clock_seconds=30,
            cpu_seconds=20,
            memory_bytes=64 * 1024 * 1024,
            max_open_files=16,
        )
        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(
                revision,
                manifest,
                self.registry(self.pdf_route(parser)),
                limits=tiny_output_limit,
            )
        self.assertEqual(caught.exception.kind, ParserFailureKind.LIMIT_EXCEEDED)

    def test_unbounded_parser_read_and_explicit_cancellation_are_fixed_failures(self):
        revision, manifest = self.revision()
        parser = FakeParser(parsed_document(), unbounded_read=True)
        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(revision, manifest, self.registry(self.pdf_route(parser)))
        self.assertEqual(caught.exception.kind, ParserFailureKind.LIMIT_EXCEEDED)

        cancelled = RecordingGuard(ParserExecutionError(ParserFailureKind.CANCELLED))
        parser = FakeParser(parsed_document())
        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(
                revision,
                manifest,
                self.registry(self.pdf_route(parser)),
                guard=cancelled,
            )
        self.assertEqual(caught.exception.kind, ParserFailureKind.CANCELLED)
        self.assertEqual(parser.calls, 0)

    def test_parser_cannot_run_inside_database_transaction(self):
        revision, manifest = self.revision()
        parser = FakeParser(parsed_document())
        with transaction.atomic():
            with self.assertRaises(ParserExecutionError) as caught:
                self.parse(revision, manifest, self.registry(self.pdf_route(parser)))
        self.assertEqual(caught.exception.kind, ParserFailureKind.SECURITY)
        self.assertEqual(parser.calls, 0)

    def test_failure_does_not_persist_parser_output_or_third_party_detail(self):
        revision, manifest = self.revision()
        parser = FakeParser(
            parsed_document(),
            error=RuntimeError("raw body and local path must remain private"),
        )
        with self.assertRaises(ParserExecutionError) as caught:
            self.parse(revision, manifest, self.registry(self.pdf_route(parser)))
        self.assertEqual(str(caught.exception), "Parser execution failed.")

        revision.refresh_from_db()
        self.assertIsNone(revision.parsed_manifest)
        self.assertIsNone(revision.parser_name)
        self.assertIsNone(revision.parser_version)
        self.assertEqual(revision.status, "processing")
        self.assertNotIn("raw body and local path", str(revision.__dict__))

    def test_deterministic_parsed_document_round_trip_is_exact(self):
        revision, manifest = self.revision()
        expected = parsed_document()
        parser = FakeParser(expected)

        result = self.parse(revision, manifest, self.registry(self.pdf_route(parser)))
        round_trip = ParsedDocument(
            schema_version=result.document.schema_version,
            detected_mime=result.document.detected_mime,
            title=result.document.title,
            language=result.document.language,
            attributes=result.document.attributes,
            diagnostics=result.document.diagnostics,
            blocks=result.document.blocks,
        )

        self.assertEqual(round_trip, expected)
        self.assertEqual(round_trip.model_dump(mode="json"), expected.model_dump(mode="json"))
        self.assertEqual(round_trip.total_text_bytes, len(expected.blocks[0].text.encode("utf-8")))

    def test_module_has_no_celery_network_logging_upload_or_path_escape(self):
        source = inspect.getsource(parser_registry_module)
        tree = ast.parse(source)
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])

        self.assertTrue(
            imported_roots.isdisjoint(
                {"celery", "docling", "httpx", "logging", "requests", "socket", "urllib"}
            )
        )
        self.assertNotIn("UploadedFile", source)
        self.assertNotIn("HttpRequest", source)
        self.assertNotIn(".path(", source)
        self.assertNotIn("transaction.atomic", source)
        self.assertNotIn("traceback", source)

    def test_parser_limits_are_frozen_and_reject_invalid_resource_bounds(self):
        with self.assertRaises((AttributeError, FrozenInstanceError, TypeError)):
            self.limits.max_blocks = 20

        invalid = (
            {"max_input_bytes": 0},
            {"max_output_bytes": contracts_module.MAX_PARSED_TEXT_BYTES + 1},
            {"max_blocks": 200_001},
            {"max_pages": 2_001},
            {"wall_clock_seconds": True},
            {"cpu_seconds": 0},
            {"memory_bytes": 1024},
            {"max_open_files": 0},
        )
        defaults = {
            "max_input_bytes": 1024,
            "max_output_bytes": 1024,
            "max_blocks": 10,
            "max_pages": 10,
            "wall_clock_seconds": 30,
            "cpu_seconds": 20,
            "memory_bytes": 64 * 1024 * 1024,
            "max_open_files": 16,
        }
        for override in invalid:
            values = {**defaults, **override}
            with self.subTest(override=override):
                with self.assertRaises((ParserCapabilityError, TypeError, ValueError)):
                    ParserLimits(**values)


if __name__ == "__main__":
    import unittest

    unittest.main()
