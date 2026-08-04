"""Parent-enforced parser subprocess isolation and production registry.

The adapter reads only the bounded stream supplied by ``parser_registry`` and
passes its bytes to a code-owned worker over stdin.  The child receives no
artifact path or inherited application environment.  This module performs no
process launch, dependency import, or host probe until explicitly called.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import psutil

from apps.knowledge.artifacts import ARTIFACT_HARD_MAX_BYTES, ARTIFACT_STREAM_CHUNK_BYTES
from apps.knowledge.contracts import (
    BlockAttributes,
    DocumentAttributes,
    Locator,
    ParsedBlock,
    ParsedDocument,
    ParserDiagnosticsCounts,
)
from apps.knowledge.ingestion.parser_registry import (
    ParserBinding,
    ParserCapabilityError,
    ParserContext,
    ParserExecutionError,
    ParserFailureKind,
    ParserLimits,
    ParserRegistry,
    ParserRoute,
)


_SCHEMA: Final = "isolated-parser-result/1.0"
_MIME_RE = re.compile(
    r"^[!#$%&'*+.^_`|~0-9a-z-]+/[!#$%&'*+.^_`|~0-9a-z-]+$",
    re.ASCII,
)
_KIND_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$", re.ASCII)
_PROBE_KINDS = frozenset(
    (
        "probe-cpu",
        "probe-handles",
        "probe-memory",
        "probe-output",
        "probe-wall",
    )
)
_WORKER_PATH = Path(__file__).with_name("worker_runtime.py")


@dataclass(frozen=True, slots=True)
class IsolatedExecutionEvidence:
    wall_milliseconds: int
    cpu_milliseconds: int
    peak_rss_bytes: int
    peak_open_files: int
    output_bytes: int

    def __post_init__(self) -> None:
        values = (
            self.wall_milliseconds,
            self.cpu_milliseconds,
            self.peak_rss_bytes,
            self.peak_open_files,
            self.output_bytes,
        )
        if any(type(value) is not int or value < 0 for value in values):
            raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR)


@dataclass(frozen=True, slots=True)
class ResourceEnforcementEvidence:
    boundary: str
    terminated: bool

    def __post_init__(self) -> None:
        if self.boundary not in {
            "cancellation",
            "cpu",
            "memory",
            "open_files",
            "output",
            "wall_clock",
        } or self.terminated is not True:
            raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR)


@dataclass(frozen=True, slots=True)
class _ProcessOutcome:
    output: bytes
    evidence: IsolatedExecutionEvidence


class _BoundaryExceeded(RuntimeError):
    def __init__(self, boundary: str) -> None:
        self.boundary = boundary
        super().__init__("Parser resource boundary was exceeded.")


def _validated_executable(value: object) -> str:
    if type(value) is not str or not value:
        raise ParserCapabilityError()
    try:
        path = Path(value)
        if not path.is_absolute() or not path.is_file():
            raise ValueError
        return str(path.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        raise ParserCapabilityError() from None


def _code_owned_worker() -> str:
    try:
        worker = _WORKER_PATH.resolve(strict=True)
        if worker.parent != Path(__file__).resolve(strict=True).parent or not worker.is_file():
            raise ValueError
        return str(worker)
    except (OSError, RuntimeError, ValueError):
        raise ParserCapabilityError() from None


def _minimal_child_environment(directory: str) -> dict[str, str]:
    environment = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "TEMP": directory,
        "TMP": directory,
    }
    for name in ("SYSTEMROOT", "WINDIR"):
        value = os.environ.get(name)
        if value:
            environment[name] = value
    return environment


def _wire_limit(limits: ParserLimits) -> int:
    metadata_allowance = min(
        ARTIFACT_HARD_MAX_BYTES,
        limits.max_blocks * 1_024 + 1024 * 1024,
    )
    return min(
        ARTIFACT_HARD_MAX_BYTES,
        limits.max_output_bytes + metadata_allowance,
    )


def _process_family(process: psutil.Process) -> tuple[psutil.Process, ...]:
    try:
        children = tuple(process.children(recursive=True))
    except (psutil.Error, OSError):
        children = ()
    return (process, *children)


def _terminate_process_tree(process: subprocess.Popen[bytes]) -> None:
    try:
        root = psutil.Process(process.pid)
        family = tuple(reversed(_process_family(root)))
    except (psutil.Error, OSError):
        family = ()
    for member in family:
        try:
            member.terminate()
        except (psutil.Error, OSError):
            pass
    if family:
        try:
            _, alive = psutil.wait_procs(family, timeout=0.5)
        except (psutil.Error, OSError):
            alive = list(family)
        for member in alive:
            try:
                member.kill()
            except (psutil.Error, OSError):
                pass
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=2)
    except (OSError, subprocess.SubprocessError):
        pass


def _resource_usage(root: psutil.Process) -> tuple[float, int, int]:
    cpu_seconds = 0.0
    rss_bytes = 0
    open_files = 0
    for process in _process_family(root):
        try:
            times = process.cpu_times()
            cpu_seconds += float(times.user + times.system)
            rss_bytes += int(process.memory_info().rss)
            if os.name == "nt":
                open_files += int(process.num_handles())
            else:
                open_files += int(process.num_fds())
        except (psutil.Error, OSError):
            continue
    return cpu_seconds, rss_bytes, open_files


def _read_stdout(
    process: subprocess.Popen[bytes],
    *,
    max_bytes: int,
    chunks: list[bytes],
    overflow: threading.Event,
) -> None:
    assert process.stdout is not None
    total = 0
    try:
        while True:
            chunk = process.stdout.read(64 * 1024)
            if not chunk:
                return
            total += len(chunk)
            if total > max_bytes:
                overflow.set()
                return
            chunks.append(chunk)
    except Exception:
        overflow.set()


def _write_stdin(process: subprocess.Popen[bytes], data: bytes) -> None:
    assert process.stdin is not None
    try:
        for offset in range(0, len(data), ARTIFACT_STREAM_CHUNK_BYTES):
            process.stdin.write(data[offset : offset + ARTIFACT_STREAM_CHUNK_BYTES])
            process.stdin.flush()
    except (BrokenPipeError, OSError):
        pass
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass


def _run_worker(
    *,
    python_executable: str,
    parser_kind: str,
    detected_mime: str,
    data: bytes,
    limits: ParserLimits,
    context: ParserContext | None,
) -> _ProcessOutcome:
    output_chunks: list[bytes] = []
    output_overflow = threading.Event()
    wire_limit = _wire_limit(limits)
    with tempfile.TemporaryDirectory(prefix="testhub-parser-") as directory:
        try:
            os.chmod(directory, 0o700)
        except OSError:
            raise ParserExecutionError(ParserFailureKind.SECURITY) from None
        command = (
            python_executable,
            "-I",
            "-B",
            _code_owned_worker(),
            parser_kind,
            detected_mime,
            str(limits.max_input_bytes),
            str(limits.max_output_bytes),
            str(limits.max_blocks),
            str(limits.max_pages),
        )
        creation_flags = 0
        start_new_session = os.name != "nt"
        if os.name == "nt":
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess,
                "CREATE_NEW_PROCESS_GROUP",
                0,
            )
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=directory,
                env=_minimal_child_environment(directory),
                shell=False,
                close_fds=True,
                creationflags=creation_flags,
                start_new_session=start_new_session,
            )
        except (OSError, subprocess.SubprocessError):
            raise ParserExecutionError(ParserFailureKind.UNAVAILABLE) from None

        reader = threading.Thread(
            target=_read_stdout,
            kwargs={
                "process": process,
                "max_bytes": wire_limit,
                "chunks": output_chunks,
                "overflow": output_overflow,
            },
            daemon=True,
        )
        writer = threading.Thread(target=_write_stdin, args=(process, data), daemon=True)
        started = time.monotonic()
        reader.start()
        writer.start()
        peak_cpu = 0.0
        peak_rss = 0
        peak_files = 0
        baseline_files: int | None = None
        exceeded: str | None = None
        cancelled: ParserExecutionError | None = None
        try:
            root = psutil.Process(process.pid)
            while process.poll() is None:
                elapsed = time.monotonic() - started
                if elapsed > limits.wall_clock_seconds:
                    exceeded = "wall_clock"
                    break
                if output_overflow.is_set():
                    exceeded = "output"
                    break
                try:
                    cpu, rss, open_files = _resource_usage(root)
                except Exception:
                    exceeded = "memory"
                    break
                peak_cpu = max(peak_cpu, cpu)
                peak_rss = max(peak_rss, rss)
                if baseline_files is None or (os.name == "nt" and elapsed <= 0.5):
                    baseline_files = max(baseline_files or 0, open_files)
                additional_files = max(0, open_files - baseline_files)
                peak_files = max(peak_files, additional_files)
                if cpu > limits.cpu_seconds:
                    exceeded = "cpu"
                    break
                if rss > limits.memory_bytes:
                    exceeded = "memory"
                    break
                if additional_files > limits.max_open_files:
                    exceeded = "open_files"
                    break
                if context is not None:
                    try:
                        context.checkpoint()
                    except ParserExecutionError as error:
                        cancelled = error
                        break
                time.sleep(0.02)
        finally:
            if exceeded is not None or cancelled is not None:
                _terminate_process_tree(process)
            else:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    exceeded = "wall_clock"
                    _terminate_process_tree(process)
            writer.join(timeout=1)
            reader.join(timeout=1)

        if cancelled is not None:
            raise ParserExecutionError(cancelled.kind) from None
        if exceeded is not None:
            raise _BoundaryExceeded(exceeded)
        if output_overflow.is_set():
            raise _BoundaryExceeded("output")
        if process.returncode != 0:
            raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR)
        output = b"".join(output_chunks)
        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        return _ProcessOutcome(
            output=output,
            evidence=IsolatedExecutionEvidence(
                wall_milliseconds=elapsed_ms,
                cpu_milliseconds=max(0, int(peak_cpu * 1000)),
                peak_rss_bytes=peak_rss,
                peak_open_files=peak_files,
                output_bytes=len(output),
            ),
        )


def _exact_mapping(value: object, keys: frozenset[str]) -> dict[str, object]:
    if type(value) is not dict or frozenset(value) != keys:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)
    return value


def _decode_locator(value: object) -> Locator:
    payload = _exact_mapping(
        value,
        frozenset(
            (
                "block",
                "cell",
                "comment",
                "page",
                "paragraph",
                "row",
                "schema_version",
                "section",
                "sheet",
                "table",
            )
        ),
    )
    try:
        return Locator(**payload)
    except Exception:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT) from None


def _decode_block_attributes(value: object) -> BlockAttributes:
    payload = _exact_mapping(
        value,
        frozenset(
            (
                "heading_level",
                "language",
                "list_depth",
                "schema_version",
                "table_header_sha256s",
                "test_step_number",
            )
        ),
    )
    hashes = payload.get("table_header_sha256s")
    if type(hashes) is not list:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)
    values = dict(payload)
    values["table_header_sha256s"] = tuple(hashes)
    try:
        return BlockAttributes(**values)
    except Exception:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT) from None


def _decode_block(value: object) -> ParsedBlock:
    payload = _exact_mapping(
        value,
        frozenset(
            (
                "attributes",
                "block_id",
                "block_kind",
                "child_refs",
                "derived",
                "locator",
                "structural_path",
                "text",
            )
        ),
    )
    child_refs = payload.get("child_refs")
    if type(child_refs) is not list:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)
    values = dict(payload)
    values["attributes"] = _decode_block_attributes(payload.get("attributes"))
    values["locator"] = _decode_locator(payload.get("locator"))
    values["child_refs"] = tuple(child_refs)
    try:
        return ParsedBlock(**values)
    except Exception:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT) from None


def _decode_document(value: object) -> ParsedDocument:
    payload = _exact_mapping(
        value,
        frozenset(
            (
                "attributes",
                "blocks",
                "detected_mime",
                "diagnostics",
                "language",
                "schema_version",
                "title",
            )
        ),
    )
    attributes_payload = _exact_mapping(
        payload.get("attributes"),
        frozenset(("page_count", "schema_version", "sheet_count", "source_block_count")),
    )
    diagnostics_payload = _exact_mapping(
        payload.get("diagnostics"),
        frozenset(
            (
                "derived_blocks",
                "dropped_unsafe_elements",
                "recovered_elements",
                "schema_version",
                "unsupported_elements",
                "warnings",
            )
        ),
    )
    blocks_payload = payload.get("blocks")
    if type(blocks_payload) is not list:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)
    try:
        attributes = DocumentAttributes(**attributes_payload)
        diagnostics = ParserDiagnosticsCounts(**diagnostics_payload)
        blocks = tuple(_decode_block(block) for block in blocks_payload)
        return ParsedDocument(
            schema_version=payload.get("schema_version"),
            detected_mime=payload.get("detected_mime"),
            title=payload.get("title"),
            language=payload.get("language"),
            attributes=attributes,
            diagnostics=diagnostics,
            blocks=blocks,
        )
    except ParserExecutionError:
        raise
    except Exception:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT) from None


def _decode_worker_output(output: bytes) -> ParsedDocument:
    try:
        payload = json.loads(output.decode("utf-8", errors="strict"))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT) from None
    if type(payload) is not dict or payload.get("schema_version") != _SCHEMA:
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)
    status = payload.get("status")
    if status == "error":
        _exact_mapping(payload, frozenset(("code", "schema_version", "status")))
        code = payload.get("code")
        try:
            kind = ParserFailureKind(code)
        except (TypeError, ValueError):
            kind = ParserFailureKind.INTERNAL_ERROR
        raise ParserExecutionError(kind)
    if status != "ok":
        raise ParserExecutionError(ParserFailureKind.INVALID_OUTPUT)
    _exact_mapping(payload, frozenset(("document", "schema_version", "status")))
    return _decode_document(payload.get("document"))


def _read_parser_stream(stream: object, *, context: ParserContext, limits: ParserLimits) -> bytes:
    reader = getattr(stream, "read", None)
    if not callable(reader):
        raise ParserExecutionError(ParserFailureKind.SECURITY)
    chunks: list[bytes] = []
    total = 0
    while True:
        context.checkpoint()
        try:
            raw = reader(ARTIFACT_STREAM_CHUNK_BYTES)
        except ParserExecutionError:
            raise
        except Exception:
            raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR) from None
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        chunk = bytes(raw)
        if len(chunk) > ARTIFACT_STREAM_CHUNK_BYTES:
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        if not chunk:
            break
        total += len(chunk)
        if total > limits.max_input_bytes:
            raise ParserExecutionError(ParserFailureKind.LIMIT_EXCEEDED)
        chunks.append(chunk)
    return b"".join(chunks)


@dataclass(frozen=True, slots=True)
class IsolatedParserExecutor:
    python_executable: str = field(default_factory=lambda: sys.executable)

    def __post_init__(self) -> None:
        object.__setattr__(self, "python_executable", _validated_executable(self.python_executable))
        _code_owned_worker()

    def execute(
        self,
        *,
        parser_kind: str,
        detected_mime: str,
        data: bytes,
        limits: ParserLimits,
        context: ParserContext,
    ) -> tuple[ParsedDocument, IsolatedExecutionEvidence]:
        if (
            type(parser_kind) is not str
            or _KIND_RE.fullmatch(parser_kind) is None
            or parser_kind in _PROBE_KINDS
            or type(detected_mime) is not str
            or detected_mime != detected_mime.lower()
            or _MIME_RE.fullmatch(detected_mime) is None
            or type(data) is not bytes
            or type(limits) is not ParserLimits
            or type(context) is not ParserContext
        ):
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        try:
            outcome = _run_worker(
                python_executable=self.python_executable,
                parser_kind=parser_kind,
                detected_mime=detected_mime,
                data=data,
                limits=limits,
                context=context,
            )
        except _BoundaryExceeded:
            raise ParserExecutionError(ParserFailureKind.LIMIT_EXCEEDED) from None
        return _decode_worker_output(outcome.output), outcome.evidence

    def probe_enforcement(
        self,
        *,
        probe_kind: str,
        limits: ParserLimits,
    ) -> ResourceEnforcementEvidence:
        if probe_kind not in _PROBE_KINDS or type(limits) is not ParserLimits:
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        try:
            _run_worker(
                python_executable=self.python_executable,
                parser_kind=probe_kind,
                detected_mime="text/plain",
                data=b"synthetic probe",
                limits=limits,
                context=None,
            )
        except _BoundaryExceeded as exceeded:
            expected = {
                "probe-cpu": "cpu",
                "probe-handles": "open_files",
                "probe-memory": "memory",
                "probe-output": "output",
                "probe-wall": "wall_clock",
            }[probe_kind]
            if exceeded.boundary != expected:
                raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR) from None
            return ResourceEnforcementEvidence(boundary=expected, terminated=True)
        raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR)

    def probe_cancellation(
        self,
        *,
        limits: ParserLimits,
        context: ParserContext,
    ) -> ResourceEnforcementEvidence:
        """Prove that a live child is terminated when its guard cancels."""

        if type(limits) is not ParserLimits or type(context) is not ParserContext:
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        try:
            _run_worker(
                python_executable=self.python_executable,
                parser_kind="probe-wall",
                detected_mime="text/plain",
                data=b"synthetic cancellation probe",
                limits=limits,
                context=context,
            )
        except ParserExecutionError as error:
            if error.kind is ParserFailureKind.CANCELLED:
                return ResourceEnforcementEvidence(boundary="cancellation", terminated=True)
            raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR) from None
        except _BoundaryExceeded:
            raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR) from None
        raise ParserExecutionError(ParserFailureKind.INTERNAL_ERROR)


@dataclass(frozen=True, slots=True)
class IsolatedParserAdapter:
    parser_kind: str
    executor: IsolatedParserExecutor

    def __post_init__(self) -> None:
        if (
            type(self.parser_kind) is not str
            or _KIND_RE.fullmatch(self.parser_kind) is None
            or self.parser_kind in _PROBE_KINDS
            or type(self.executor) is not IsolatedParserExecutor
        ):
            raise ParserCapabilityError()

    def parse(
        self,
        stream: object,
        *,
        detected_mime: str,
        context: ParserContext,
        limits: ParserLimits,
    ) -> ParsedDocument:
        if type(context) is not ParserContext or limits is not context.limits:
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        data = _read_parser_stream(stream, context=context, limits=limits)
        document, _ = self.executor.execute(
            parser_kind=self.parser_kind,
            detected_mime=detected_mime,
            data=data,
            limits=limits,
            context=context,
        )
        return document


@dataclass(frozen=True, slots=True)
class ProductionParserCapabilities:
    registry: ParserRegistry
    limits: ParserLimits
    executor: IsolatedParserExecutor

    def __post_init__(self) -> None:
        if (
            type(self.registry) is not ParserRegistry
            or type(self.limits) is not ParserLimits
            or type(self.executor) is not IsolatedParserExecutor
        ):
            raise ParserCapabilityError()


def _package_version(package: str, *, missing: str) -> str:
    try:
        version = importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return missing
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][a-z0-9][a-z0-9.-]{0,31})?", version):
        return missing
    return version


def _binding(
    *,
    name: str,
    version: str,
    supported_mimes: tuple[str, ...],
    parser_kind: str,
    executor: IsolatedParserExecutor,
) -> ParserBinding:
    return ParserBinding(
        name=name,
        version=version,
        supported_mimes=supported_mimes,
        adapter=IsolatedParserAdapter(parser_kind=parser_kind, executor=executor),
    )


def build_production_parser_capabilities(
    *,
    max_input_bytes: int = 50 * 1024 * 1024,
) -> ProductionParserCapabilities:
    """Construct versioned routes without importing parser SDKs in-process."""

    limits = ParserLimits(max_input_bytes=max_input_bytes)
    executor = IsolatedParserExecutor()
    pdf = "application/pdf"
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    docling = _binding(
        name="docling",
        version=f"docling/{_package_version('docling', missing='0.0-missing')}",
        supported_mimes=(pdf, docx, xlsx),
        parser_kind="docling",
        executor=executor,
    )
    routes = [
        ParserRoute(
            detected_mime=pdf,
            format_name="pdf",
            primary=docling,
            fallback=_binding(
                name="pypdf",
                version=f"pypdf/{_package_version('pypdf', missing='0.0-missing')}",
                supported_mimes=(pdf,),
                parser_kind="pypdf",
                executor=executor,
            ),
        ),
        ParserRoute(
            detected_mime=docx,
            format_name="docx",
            primary=docling,
            fallback=_binding(
                name="python-docx",
                version=(
                    "python-docx/"
                    f"{_package_version('python-docx', missing='0.0-missing')}"
                ),
                supported_mimes=(docx,),
                parser_kind="python-docx",
                executor=executor,
            ),
        ),
        ParserRoute(
            detected_mime=xlsx,
            format_name="xlsx",
            primary=docling,
            fallback=_binding(
                name="spreadsheet-readonly",
                version=(
                    "openpyxl/"
                    f"{_package_version('openpyxl', missing='0.0-missing')}"
                ),
                supported_mimes=(xlsx,),
                parser_kind="spreadsheet-readonly",
                executor=executor,
            ),
        ),
    ]
    builtin_routes = (
        ("application/csv", "csv", "builtin-csv"),
        ("application/json", "json", "builtin-json"),
        ("application/x-yaml", "yaml", "builtin-yaml"),
        ("application/yaml", "yaml", "builtin-yaml"),
        ("text/csv", "csv", "builtin-csv"),
        ("text/html", "html", "builtin-html"),
        ("text/json", "json", "builtin-json"),
        ("text/markdown", "markdown", "builtin-markdown"),
        ("text/plain", "text", "builtin-text"),
        ("text/yaml", "yaml", "builtin-yaml"),
    )
    for detected_mime, format_name, parser_kind in builtin_routes:
        routes.append(
            ParserRoute(
                detected_mime=detected_mime,
                format_name=format_name,
                primary=_binding(
                    name=parser_kind,
                    version=f"{parser_kind}/1.0",
                    supported_mimes=(detected_mime,),
                    parser_kind=parser_kind,
                    executor=executor,
                ),
            )
        )
    registry = ParserRegistry(
        version="parser-registry/1.0",
        route_policy_version="parser-route/1.0",
        routes=tuple(routes),
    )
    return ProductionParserCapabilities(registry=registry, limits=limits, executor=executor)


__all__ = [
    "IsolatedExecutionEvidence",
    "IsolatedParserAdapter",
    "IsolatedParserExecutor",
    "ProductionParserCapabilities",
    "ResourceEnforcementEvidence",
    "build_production_parser_capabilities",
]
