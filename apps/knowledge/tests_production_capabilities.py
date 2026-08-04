"""WP-201 production scanner, MIME, isolated parser, and Worker acceptance."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import zipfile
from dataclasses import FrozenInstanceError
from unittest import skipUnless
from unittest.mock import patch

from django.core.files.storage import Storage
from django.test import SimpleTestCase, TransactionTestCase

from apps.knowledge.artifacts import ArtifactStorageAdapter
from apps.knowledge.chunking.hierarchical import (
    ChunkTextPolicyBinding,
    HierarchicalChunker,
    HierarchicalChunkerConfig,
    IdentityChunkTextPolicy,
    TokenizerBinding,
)
from apps.knowledge.contracts import ProcessingProfile
from apps.knowledge.ingestion.parser_registry import (
    ParserContext,
    ParserExecutionError,
    ParserFailureKind,
    ParserLimits,
)
from apps.knowledge.ingestion.production_security import (
    ClamAvScanner,
    MimePolicyLimits,
    ProductionMimeDetector,
    build_production_upload_security_registry,
)
from apps.knowledge.ingestion.upload_security import (
    ContainerVerdict,
    MalwareScanResult,
    MalwareVerdict,
    UploadIngestionConfig,
    UploadSecurityRegistry,
    receive_upload,
)
from apps.knowledge.ingestion.worker import (
    ProductionIngestionCapabilities,
    run_production_ingestion_job,
)
from apps.knowledge.models import IngestionJob, KnowledgeArtifact
from apps.knowledge.parsing.isolated_executor import (
    IsolatedParserExecutor,
    build_production_parser_capabilities,
)
from apps.projects.models import Project
from apps.users.models import User


class _NoopGuard:
    def checkpoint(self, *, limits: ParserLimits) -> None:
        if type(limits) is not ParserLimits:
            raise ParserExecutionError(ParserFailureKind.SECURITY)


class _CancellingGuard:
    def __init__(self) -> None:
        self.calls = 0

    def checkpoint(self, *, limits: ParserLimits) -> None:
        self.calls += 1
        if self.calls >= 2:
            raise ParserExecutionError(ParserFailureKind.CANCELLED)


class _CleanScanner:
    def scan(self, stream, *, detected_mime: str) -> MalwareScanResult:
        while stream.read(1024 * 1024):
            pass
        return MalwareScanResult(verdict=MalwareVerdict.CLEAN)


class _CharacterTokenizer:
    name = "cl100k_base"
    version = "0.12.0"

    def encode(self, text: str) -> tuple[int, ...]:
        return tuple(ord(character) for character in text)

    def decode(self, tokens: tuple[int, ...]) -> str:
        return "".join(chr(token) for token in tokens)

    def count(self, text: str) -> int:
        return len(text)


class _TrackingFile(io.BytesIO):
    pass


class _MemoryStorage(Storage):
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def exists(self, name: str) -> bool:
        return name in self.objects

    def open(self, name: str, mode: str = "rb") -> _TrackingFile:
        if mode != "rb" or name not in self.objects:
            raise FileNotFoundError
        return _TrackingFile(self.objects[name])

    def save(self, name: str, content, max_length: int | None = None) -> str:
        content.seek(0)
        chunks = []
        while True:
            chunk = content.read(8192)
            if not chunk:
                break
            chunks.append(bytes(chunk))
        self.objects[name] = b"".join(chunks)
        return name

    def delete(self, name: str) -> None:
        self.objects.pop(name, None)


def _profile() -> ProcessingProfile:
    return ProcessingProfile(
        security_policy_version="security/1.0",
        mime_policy_version="mime/1.0",
        parser_registry_version="parser-registry/1.0",
        parser_route_policy_version="parser-route/1.0",
        tokenizer_version="0.12.0",
        dlp_policy_version="dlp/1.0",
    )


def _limits(**overrides) -> ParserLimits:
    values = {
        "max_input_bytes": 1024 * 1024,
        "max_output_bytes": 1024 * 1024,
        "max_blocks": 100,
        "max_pages": 100,
        "wall_clock_seconds": 10,
        "cpu_seconds": 5,
        "memory_bytes": 1024 * 1024 * 1024,
        "max_open_files": 4096,
    }
    values.update(overrides)
    return ParserLimits(**values)


class ProductionMimeDetectorTests(SimpleTestCase):
    def setUp(self):
        self.detector = ProductionMimeDetector(
            limits=MimePolicyLimits(max_input_bytes=1024 * 1024)
        )

    def test_signature_text_and_ooxml_detection_are_real_and_bounded(self):
        pdf = self.detector.detect(io.BytesIO(b"%PDF-1.7\nsynthetic"), display_filename="a.pdf")
        text = self.detector.detect(
            io.BytesIO("synthetic UTF-8 body".encode()),
            display_filename="a.txt",
        )
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as package:
            package.writestr("[Content_Types].xml", "<Types></Types>")
            package.writestr("word/document.xml", "<document></document>")
        archive.seek(0)
        docx = self.detector.detect(archive, display_filename="a.docx")

        self.assertEqual(pdf.detected_mime, "application/pdf")
        self.assertEqual(text.detected_mime, "text/plain")
        self.assertEqual(
            docx.detected_mime,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        self.assertTrue(
            all(
                result.container_verdict is ContainerVerdict.SAFE
                for result in (pdf, text, docx)
            )
        )

    def test_ooxml_traversal_dtd_and_general_zip_fail_closed(self):
        entries = (
            (("../document.xml", b"safe"),),
            (("word/document.xml", b"<!DOCTYPE x>"),),
            (("ordinary.bin", b"safe"),),
        )
        for extra_entries in entries:
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as package:
                package.writestr("[Content_Types].xml", "<Types></Types>")
                for name, value in extra_entries:
                    package.writestr(name, value)
            archive.seek(0)
            with self.subTest(entries=tuple(name for name, _ in extra_entries)):
                result = self.detector.detect(archive, display_filename="a.docx")
                self.assertIs(result.container_verdict, ContainerVerdict.UNSAFE)

    def test_detector_and_limits_are_frozen(self):
        with self.assertRaises((AttributeError, FrozenInstanceError, TypeError)):
            self.detector.limits = MimePolicyLimits()


class IsolatedParserCapabilityTests(SimpleTestCase):
    def test_real_isolated_text_parser_returns_strict_document_and_metrics(self):
        executor = IsolatedParserExecutor()
        limits = ParserLimits(max_input_bytes=1024 * 1024)
        context = ParserContext(
            processing_profile=_profile(),
            limits=limits,
            guard=_NoopGuard(),
        )
        document, evidence = executor.execute(
            parser_kind="builtin-text",
            detected_mime="text/plain",
            data=b"Synthetic isolated parser body.",
            limits=limits,
            context=context,
        )

        self.assertEqual(document.detected_mime, "text/plain")
        self.assertEqual(document.blocks[0].text, "Synthetic isolated parser body.")
        self.assertGreater(evidence.output_bytes, 0)
        self.assertGreater(evidence.peak_rss_bytes, 0)

    def test_production_registry_is_explicit_frozen_and_versioned(self):
        capabilities = build_production_parser_capabilities(max_input_bytes=1024 * 1024)
        self.assertEqual(capabilities.registry.version, "parser-registry/1.0")
        self.assertEqual(
            capabilities.registry.route_for("application/pdf").fallback.name,
            "pypdf",
        )
        self.assertEqual(
            capabilities.registry.route_for("text/plain").primary.name,
            "builtin-text",
        )
        with self.assertRaises((AttributeError, FrozenInstanceError, TypeError)):
            capabilities.registry.routes = ()

    def test_real_pypdf_and_python_docx_fallbacks_run_in_isolated_children(self):
        from docx import Document
        from reportlab.pdfgen.canvas import Canvas

        limits = ParserLimits(max_input_bytes=1024 * 1024)
        context = ParserContext(
            processing_profile=_profile(),
            limits=limits,
            guard=_NoopGuard(),
        )
        executor = IsolatedParserExecutor()

        pdf = io.BytesIO()
        canvas = Canvas(pdf)
        canvas.drawString(72, 720, "Synthetic isolated PDF fallback body.")
        canvas.save()
        pdf_document, _ = executor.execute(
            parser_kind="pypdf",
            detected_mime="application/pdf",
            data=pdf.getvalue(),
            limits=limits,
            context=context,
        )

        docx = io.BytesIO()
        source_document = Document()
        source_document.add_paragraph("Synthetic isolated DOCX fallback body.")
        source_document.save(docx)
        docx_document, _ = executor.execute(
            parser_kind="python-docx",
            detected_mime=(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ),
            data=docx.getvalue(),
            limits=limits,
            context=context,
        )

        self.assertTrue(any(block.text for block in pdf_document.blocks))
        self.assertEqual(pdf_document.attributes.page_count, 1)
        self.assertEqual(docx_document.blocks[0].text, "Synthetic isolated DOCX fallback body.")

    @skipUnless(
        os.environ.get("TESTHUB_RUN_PARSER_RESOURCE_SMOKE") == "true",
        "explicit production resource smoke is disabled",
    )
    def test_parent_really_terminates_each_resource_probe_and_cancellation(self):
        executor = IsolatedParserExecutor()
        cases = (
            ("probe-wall", _limits(wall_clock_seconds=1)),
            ("probe-cpu", _limits(cpu_seconds=1)),
            ("probe-memory", _limits(memory_bytes=64 * 1024 * 1024)),
            (
                "probe-handles",
                _limits(max_open_files=64, cpu_seconds=30, wall_clock_seconds=30),
            ),
            ("probe-output", _limits(max_output_bytes=1, max_blocks=1)),
        )
        for probe_kind, limits in cases:
            with self.subTest(probe_kind=probe_kind):
                evidence = executor.probe_enforcement(
                    probe_kind=probe_kind,
                    limits=limits,
                )
                self.assertTrue(evidence.terminated)

        cancellation_limits = _limits()
        guard = _CancellingGuard()
        cancellation = executor.probe_cancellation(
            limits=cancellation_limits,
            context=ParserContext(
                processing_profile=_profile(),
                limits=cancellation_limits,
                guard=guard,
            ),
        )
        self.assertEqual(cancellation.boundary, "cancellation")
        self.assertTrue(cancellation.terminated)

    @skipUnless(
        os.name == "nt" and os.environ.get("TESTHUB_RUN_SCANNER_SMOKE") == "true",
        "explicit production ClamAV clean-file smoke is disabled",
    )
    def test_real_production_clamav_clean_synthetic_file(self):
        registry = build_production_upload_security_registry(
            max_input_bytes=1024 * 1024,
        )
        self.assertIsInstance(registry.scanner, ClamAvScanner)
        result = registry.scanner.scan(
            io.BytesIO(b"TestHub synthetic clean scanner acceptance file."),
            detected_mime="text/plain",
        )
        self.assertIs(result.verdict, MalwareVerdict.CLEAN)

    def test_clamav_documented_exit_codes_map_without_output_parsing(self):
        with tempfile.TemporaryDirectory(prefix="testhub-clamav-test-") as directory:
            executable = os.path.join(directory, "clamscan.exe")
            with open(executable, "xb") as handle:
                handle.write(b"synthetic executable placeholder")
            scanner = ClamAvScanner(executable=executable, max_input_bytes=1024)
            cases = (
                (0, MalwareVerdict.CLEAN),
                (1, MalwareVerdict.MALWARE),
                (2, MalwareVerdict.UNKNOWN),
            )
            for return_code, expected in cases:
                with self.subTest(return_code=return_code), patch(
                    "apps.knowledge.ingestion.production_security.subprocess.run",
                    return_value=subprocess.CompletedProcess((), return_code),
                ):
                    result = scanner.scan(
                        io.BytesIO(b"synthetic scanner mapping fixture"),
                        detected_mime="text/plain",
                    )
                    self.assertIs(result.verdict, expected)


class ProductionIngestionWorkerTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(username="wp201-production-worker-owner")
        self.project = Project.objects.create(
            name="WP-201 Production Worker",
            owner=self.owner,
        )
        self.backends = {
            alias: _MemoryStorage()
            for alias in ("knowledge_quarantine", "knowledge_raw", "knowledge_parsed")
        }
        self.storage = ArtifactStorageAdapter(
            storage_resolver=lambda alias: self.backends[alias]
        )

    def test_real_isolated_parser_is_wired_through_job_to_atomic_completion(self):
        profile = _profile()
        receipt = receive_upload(
            stream=io.BytesIO(b"Synthetic end-to-end production worker body."),
            filename="synthetic.txt",
            title="Synthetic worker acceptance",
            processing_profile=profile.model_dump(mode="json"),
            project=self.project,
            requested_by=self.owner,
            quarantine_storage=self.storage,
            config=UploadIngestionConfig(max_upload_bytes=1024 * 1024),
            declared_length=44,
        )
        job = IngestionJob.objects.get(pk=receipt.job_uid)
        parser = build_production_parser_capabilities(max_input_bytes=1024 * 1024)
        tokenizer = _CharacterTokenizer()
        chunker = HierarchicalChunker(
            config=HierarchicalChunkerConfig(),
            tokenizer=TokenizerBinding(
                name=tokenizer.name,
                version=tokenizer.version,
                adapter=tokenizer,
            ),
            text_policy=ChunkTextPolicyBinding(
                version="dlp/1.0",
                adapter=IdentityChunkTextPolicy(),
            ),
        )
        capabilities = ProductionIngestionCapabilities(
            security_registry=UploadSecurityRegistry(
                mime_policy_version="mime/1.0",
                security_policy_version="security/1.0",
                detector=ProductionMimeDetector(
                    limits=MimePolicyLimits(max_input_bytes=1024 * 1024)
                ),
                scanner=_CleanScanner(),
            ),
            parser=parser,
            chunker=chunker,
            storage=self.storage,
            upload_config=UploadIngestionConfig(max_upload_bytes=1024 * 1024),
            chunk_batch_size=2,
        )

        result = run_production_ingestion_job(
            job_uid=job.uid,
            expected_version=job.version,
            worker_id="wp201-production-worker-1",
            capabilities=capabilities,
        )

        job.refresh_from_db()
        self.assertEqual(result.status, "succeeded", job.safe_error_code)
        self.assertEqual(result.stage, "completed")
        artifact = KnowledgeArtifact.objects.get(pk=receipt.artifact_uid)
        self.assertEqual(artifact.current_revision_id, receipt.revision_uid)
        self.assertEqual(job.status, "succeeded")
        self.assertEqual(job.stage, "completed")
        self.assertIsNone(job.lease_token)
