"""Production MIME/container detection and malware scanning for WP-201.

Nothing in this module probes the host at import time.  The ingestion worker
must explicitly build the registry when it is ready to process a claimed Job.
Scanner output, temporary paths, and third-party exception material never
cross the adapter boundary.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Final

from apps.knowledge.artifacts import ARTIFACT_HARD_MAX_BYTES, ARTIFACT_STREAM_CHUNK_BYTES
from apps.knowledge.ingestion.upload_security import (
    ContainerVerdict,
    MalwareScanResult,
    MalwareVerdict,
    MimeDetectionResult,
    UploadSecurityRegistry,
)


DEFAULT_UPLOAD_BYTES: Final = 50 * 1024 * 1024
MAX_CONTAINER_ENTRIES: Final = 10_000
MAX_CONTAINER_EXPANDED_BYTES: Final = 1024 * 1024 * 1024
MAX_COMPRESSION_RATIO: Final = 100
MAX_XML_SCAN_BYTES: Final = 128 * 1024 * 1024

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_MIME_RE = re.compile(
    r"^[!#$%&'*+.^_`|~0-9a-z-]+/[!#$%&'*+.^_`|~0-9a-z-]+$",
    re.ASCII,
)
_HTML_RE = re.compile(r"(?is)^\s*(?:<!doctype\s+html\b|<html\b|<head\b|<body\b)")
_DANGEROUS_ARCHIVE_SUFFIXES = frozenset(
    (
        ".bat",
        ".cmd",
        ".com",
        ".dll",
        ".exe",
        ".hta",
        ".jar",
        ".js",
        ".jse",
        ".lnk",
        ".msi",
        ".ps1",
        ".scr",
        ".sh",
        ".sys",
        ".vbe",
        ".vbs",
    )
)
_XML_FORBIDDEN_MARKERS = (b"<!doctype", b"<!entity")
_AMSI_WORKER_PATH = Path(__file__).with_name("scanner_runtime.py")


class ProductionSecurityCapabilityError(RuntimeError):
    """Fixed production capability error without host or input detail."""

    def __init__(self) -> None:
        super().__init__("Upload security capability is unavailable.")


@dataclass(frozen=True, slots=True)
class MimePolicyLimits:
    max_input_bytes: int = DEFAULT_UPLOAD_BYTES
    max_container_entries: int = MAX_CONTAINER_ENTRIES
    max_expanded_bytes: int = MAX_CONTAINER_EXPANDED_BYTES
    max_compression_ratio: int = MAX_COMPRESSION_RATIO
    max_xml_scan_bytes: int = MAX_XML_SCAN_BYTES

    def __post_init__(self) -> None:
        values = (
            self.max_input_bytes,
            self.max_container_entries,
            self.max_expanded_bytes,
            self.max_compression_ratio,
            self.max_xml_scan_bytes,
        )
        if any(type(value) is not int for value in values):
            raise ProductionSecurityCapabilityError()
        if not 1 <= self.max_input_bytes <= ARTIFACT_HARD_MAX_BYTES:
            raise ProductionSecurityCapabilityError()
        if not 1 <= self.max_container_entries <= MAX_CONTAINER_ENTRIES:
            raise ProductionSecurityCapabilityError()
        if not 1 <= self.max_expanded_bytes <= MAX_CONTAINER_EXPANDED_BYTES:
            raise ProductionSecurityCapabilityError()
        if not 1 <= self.max_compression_ratio <= MAX_COMPRESSION_RATIO:
            raise ProductionSecurityCapabilityError()
        if not 1 <= self.max_xml_scan_bytes <= self.max_expanded_bytes:
            raise ProductionSecurityCapabilityError()


def _copy_bounded(stream: BinaryIO, target: BinaryIO, *, max_bytes: int) -> int:
    total = 0
    while True:
        try:
            raw = stream.read(ARTIFACT_STREAM_CHUNK_BYTES)
        except Exception:
            raise ProductionSecurityCapabilityError() from None
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise ProductionSecurityCapabilityError()
        chunk = bytes(raw)
        if len(chunk) > ARTIFACT_STREAM_CHUNK_BYTES:
            raise ProductionSecurityCapabilityError()
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ProductionSecurityCapabilityError()
        try:
            target.write(chunk)
        except Exception:
            raise ProductionSecurityCapabilityError() from None
    return total


def _unsafe(mime: str = "application/octet-stream") -> MimeDetectionResult:
    return MimeDetectionResult(
        detected_mime=mime,
        container_verdict=ContainerVerdict.UNSAFE,
    )


def _safe(mime: str) -> MimeDetectionResult:
    return MimeDetectionResult(
        detected_mime=mime,
        container_verdict=ContainerVerdict.SAFE,
    )


def _archive_name_is_unsafe(name: str) -> bool:
    if not name or "\\" in name or "\x00" in name or ":" in name:
        return True
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        return True
    lowered = name.casefold()
    if lowered.startswith(("word/embeddings/", "xl/embeddings/")):
        return True
    if any(lowered.endswith(suffix) for suffix in _DANGEROUS_ARCHIVE_SUFFIXES):
        return True
    if lowered.endswith("vbaproject.bin"):
        return True
    return False


def _zip_entry_is_link(info: zipfile.ZipInfo) -> bool:
    unix_mode = (info.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(unix_mode)
    if file_type == 0:
        return False
    return file_type not in {stat.S_IFREG, stat.S_IFDIR}


def _xml_has_forbidden_markup(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bool:
    tail = b""
    try:
        with archive.open(info, "r") as source:
            while True:
                chunk = source.read(ARTIFACT_STREAM_CHUNK_BYTES)
                if not chunk:
                    return False
                lowered = (tail + chunk).lower()
                if any(marker in lowered for marker in _XML_FORBIDDEN_MARKERS):
                    return True
                tail = lowered[-32:]
    except Exception:
        return True


def _detect_ooxml(spool: BinaryIO, *, limits: MimePolicyLimits) -> MimeDetectionResult:
    try:
        with zipfile.ZipFile(spool, "r") as archive:
            infos = archive.infolist()
            if not infos or len(infos) > limits.max_container_entries:
                return _unsafe()
            names: set[str] = set()
            expanded_total = 0
            compressed_total = 0
            xml_total = 0
            for info in infos:
                folded = info.filename.casefold()
                if (
                    folded in names
                    or _archive_name_is_unsafe(info.filename)
                    or _zip_entry_is_link(info)
                    or bool(info.flag_bits & 0x1)
                    or info.file_size < 0
                    or info.compress_size < 0
                ):
                    return _unsafe()
                names.add(folded)
                expanded_total += info.file_size
                compressed_total += info.compress_size
                if expanded_total > limits.max_expanded_bytes:
                    return _unsafe()
                if info.file_size and (
                    info.compress_size == 0
                    or info.file_size > info.compress_size * limits.max_compression_ratio
                ):
                    return _unsafe()
                if folded.endswith((".xml", ".rels")):
                    xml_total += info.file_size
                    if xml_total > limits.max_xml_scan_bytes:
                        return _unsafe()
                    if _xml_has_forbidden_markup(archive, info):
                        return _unsafe()
            if expanded_total and (
                compressed_total == 0
                or expanded_total > compressed_total * limits.max_compression_ratio
            ):
                return _unsafe()
            if "[content_types].xml" not in names:
                return _unsafe()
            if "word/document.xml" in names:
                return _safe(_DOCX_MIME)
            if "xl/workbook.xml" in names:
                return _safe(_XLSX_MIME)
            return _unsafe()
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return _unsafe()
    except Exception:
        raise ProductionSecurityCapabilityError() from None


def _decode_text(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    return text


def _looks_like_csv(text: str) -> bool:
    sample = text[:64 * 1024]
    try:
        rows = list(csv.reader(io.StringIO(sample), strict=True))
    except (csv.Error, UnicodeError):
        return False
    return bool(rows) and any(len(row) > 1 for row in rows)


@dataclass(frozen=True, slots=True)
class ProductionMimeDetector:
    """Bounded signature and OOXML-aware detector with no host probing."""

    limits: MimePolicyLimits = MimePolicyLimits()

    def __post_init__(self) -> None:
        if type(self.limits) is not MimePolicyLimits:
            raise ProductionSecurityCapabilityError()

    def detect(
        self,
        stream: BinaryIO,
        *,
        display_filename: str,
    ) -> MimeDetectionResult:
        if type(display_filename) is not str or not display_filename:
            raise ProductionSecurityCapabilityError()
        suffix = display_filename.rsplit(".", 1)[-1].casefold() if "." in display_filename else ""
        with tempfile.SpooledTemporaryFile(
            max_size=ARTIFACT_STREAM_CHUNK_BYTES,
            mode="w+b",
        ) as spool:
            size = _copy_bounded(stream, spool, max_bytes=self.limits.max_input_bytes)
            if size == 0:
                return _unsafe()
            spool.seek(0)
            prefix = spool.read(min(size, 64 * 1024))
            spool.seek(0)
            if prefix.startswith(b"%PDF-"):
                return _safe("application/pdf")
            if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
                return _safe("image/png")
            if prefix.startswith(b"\xff\xd8\xff"):
                return _safe("image/jpeg")
            if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
                return _detect_ooxml(spool, limits=self.limits)
            spool.seek(0)
            data = spool.read(self.limits.max_input_bytes + 1)

        if len(data) != size:
            raise ProductionSecurityCapabilityError()
        text = _decode_text(data)
        if text is None:
            return _unsafe()
        if _HTML_RE.match(text):
            return _safe("text/html")
        if suffix == "json":
            try:
                json.loads(text)
            except (json.JSONDecodeError, RecursionError, UnicodeError):
                return _unsafe("application/json")
            return _safe("application/json")
        if suffix == "csv":
            return _safe("text/csv") if _looks_like_csv(text) else _unsafe("text/csv")
        if suffix in {"yaml", "yml"}:
            return _safe("application/yaml")
        if suffix in {"md", "markdown"}:
            return _safe("text/markdown")
        if suffix == "txt":
            return _safe("text/plain")
        return _unsafe("text/plain")


def _validated_scanner_executable(value: object) -> Path:
    if type(value) is not str or not value:
        raise ProductionSecurityCapabilityError()
    try:
        executable = Path(value)
        if (
            not executable.is_absolute()
            or executable.name.casefold() != "mpcmdrun.exe"
            or not executable.is_file()
        ):
            raise ValueError
        return executable.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ProductionSecurityCapabilityError() from None


def _validated_clamscan_executable(value: object) -> Path:
    if type(value) is not str or not value:
        raise ProductionSecurityCapabilityError()
    try:
        executable = Path(value)
        if (
            not executable.is_absolute()
            or executable.name.casefold() not in {"clamscan", "clamscan.exe"}
            or not executable.is_file()
        ):
            raise ValueError
        return executable.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ProductionSecurityCapabilityError() from None


@dataclass(frozen=True, slots=True)
class ClamAvScanner:
    """Timeout-enforced ClamAV scanner with unambiguous documented exits."""

    executable: str
    timeout_seconds: int = 120
    max_input_bytes: int = DEFAULT_UPLOAD_BYTES

    def __post_init__(self) -> None:
        executable = _validated_clamscan_executable(self.executable)
        if (
            type(self.timeout_seconds) is not int
            or not 1 <= self.timeout_seconds <= 900
            or type(self.max_input_bytes) is not int
            or not 1 <= self.max_input_bytes <= ARTIFACT_HARD_MAX_BYTES
        ):
            raise ProductionSecurityCapabilityError()
        object.__setattr__(self, "executable", str(executable))

    def scan(
        self,
        stream: BinaryIO,
        *,
        detected_mime: str,
    ) -> MalwareScanResult:
        if (
            type(detected_mime) is not str
            or detected_mime != detected_mime.lower()
            or _MIME_RE.fullmatch(detected_mime) is None
        ):
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        return_code: int | None = None
        try:
            with tempfile.TemporaryDirectory(prefix="testhub-clamav-") as directory:
                os.chmod(directory, 0o700)
                candidate = Path(directory) / "artifact.bin"
                with candidate.open("xb") as target:
                    os.chmod(candidate, 0o600)
                    _copy_bounded(stream, target, max_bytes=self.max_input_bytes)
                    target.flush()
                    os.fsync(target.fileno())
                completed = subprocess.run(
                    (
                        self.executable,
                        "--infected",
                        "--no-summary",
                        str(candidate),
                    ),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=self.timeout_seconds,
                    check=False,
                    shell=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return_code = completed.returncode
        except (OSError, subprocess.SubprocessError, ProductionSecurityCapabilityError):
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        except Exception:
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        if return_code == 0:
            return MalwareScanResult(verdict=MalwareVerdict.CLEAN)
        if return_code == 1:
            return MalwareScanResult(verdict=MalwareVerdict.MALWARE)
        return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)


def discover_clamscan() -> str:
    """Resolve PATH or standard installation locations only on explicit use."""

    candidates: list[Path] = []
    resolved = shutil.which("clamscan") or shutil.which("clamscan.exe")
    if resolved:
        candidates.append(Path(resolved))
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.extend(
            (
                Path(program_files) / "ClamAV" / "clamscan.exe",
                Path(program_files) / "Cisco" / "ClamAV" / "clamscan.exe",
            )
        )
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate.resolve(strict=True))
        except OSError:
            continue
    raise ProductionSecurityCapabilityError()


@dataclass(frozen=True, slots=True)
class WindowsDefenderScanner:
    """Fail-closed Windows Defender command adapter over a bounded stream."""

    executable: str
    timeout_seconds: int = 120
    max_input_bytes: int = DEFAULT_UPLOAD_BYTES

    def __post_init__(self) -> None:
        executable = _validated_scanner_executable(self.executable)
        if (
            type(self.timeout_seconds) is not int
            or not 1 <= self.timeout_seconds <= 900
            or type(self.max_input_bytes) is not int
            or not 1 <= self.max_input_bytes <= ARTIFACT_HARD_MAX_BYTES
        ):
            raise ProductionSecurityCapabilityError()
        object.__setattr__(self, "executable", str(executable))

    def scan(
        self,
        stream: BinaryIO,
        *,
        detected_mime: str,
    ) -> MalwareScanResult:
        if (
            type(detected_mime) is not str
            or detected_mime != detected_mime.lower()
            or _MIME_RE.fullmatch(detected_mime) is None
        ):
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        return_code: int | None = None
        try:
            with tempfile.TemporaryDirectory(prefix="testhub-scan-") as directory:
                os.chmod(directory, 0o700)
                candidate = Path(directory) / "artifact.bin"
                with candidate.open("xb") as target:
                    os.chmod(candidate, 0o600)
                    _copy_bounded(stream, target, max_bytes=self.max_input_bytes)
                    target.flush()
                    os.fsync(target.fileno())
                creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                completed = subprocess.run(
                    (
                        self.executable,
                        "-Scan",
                        "-ScanType",
                        "3",
                        "-File",
                        str(candidate),
                        "-DisableRemediation",
                    ),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=self.timeout_seconds,
                    check=False,
                    shell=False,
                    creationflags=creation_flags,
                )
                return_code = completed.returncode
        except (OSError, subprocess.SubprocessError, ProductionSecurityCapabilityError):
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        except Exception:
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        if return_code == 0:
            return MalwareScanResult(verdict=MalwareVerdict.CLEAN)
        return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)


def _validated_python_executable(value: object) -> str:
    if type(value) is not str or not value:
        raise ProductionSecurityCapabilityError()
    try:
        executable = Path(value)
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError
        return str(executable.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        raise ProductionSecurityCapabilityError() from None


def _amsi_worker_path() -> str:
    try:
        worker = _AMSI_WORKER_PATH.resolve(strict=True)
        if worker.parent != Path(__file__).resolve(strict=True).parent or not worker.is_file():
            raise ValueError
        return str(worker)
    except (OSError, RuntimeError, ValueError):
        raise ProductionSecurityCapabilityError() from None


def _minimal_scanner_environment(directory: str) -> dict[str, str]:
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


@dataclass(frozen=True, slots=True)
class WindowsAmsiScanner:
    """Timeout-enforced Windows antimalware scan over stdin with fixed output."""

    timeout_seconds: int = 120
    max_input_bytes: int = DEFAULT_UPLOAD_BYTES
    python_executable: str = sys.executable

    def __post_init__(self) -> None:
        if (
            os.name != "nt"
            or type(self.timeout_seconds) is not int
            or not 1 <= self.timeout_seconds <= 900
            or type(self.max_input_bytes) is not int
            or not 1 <= self.max_input_bytes <= ARTIFACT_HARD_MAX_BYTES
        ):
            raise ProductionSecurityCapabilityError()
        object.__setattr__(
            self,
            "python_executable",
            _validated_python_executable(self.python_executable),
        )
        _amsi_worker_path()

    def scan(
        self,
        stream: BinaryIO,
        *,
        detected_mime: str,
    ) -> MalwareScanResult:
        if (
            type(detected_mime) is not str
            or detected_mime != detected_mime.lower()
            or _MIME_RE.fullmatch(detected_mime) is None
        ):
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        buffer = io.BytesIO()
        try:
            _copy_bounded(stream, buffer, max_bytes=self.max_input_bytes)
            data = buffer.getvalue()
            if not data:
                return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
            with tempfile.TemporaryDirectory(prefix="testhub-amsi-") as directory:
                os.chmod(directory, 0o700)
                completed = subprocess.run(
                    (
                        self.python_executable,
                        "-I",
                        "-B",
                        _amsi_worker_path(),
                        str(self.max_input_bytes),
                    ),
                    input=data,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=self.timeout_seconds,
                    check=False,
                    shell=False,
                    cwd=directory,
                    env=_minimal_scanner_environment(directory),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        except (OSError, subprocess.SubprocessError, ProductionSecurityCapabilityError):
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        except Exception:
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        if completed.returncode != 0:
            return MalwareScanResult(verdict=MalwareVerdict.UNKNOWN)
        verdicts = {
            b"C": MalwareVerdict.CLEAN,
            b"M": MalwareVerdict.MALWARE,
            b"U": MalwareVerdict.UNKNOWN,
        }
        return MalwareScanResult(verdict=verdicts.get(completed.stdout, MalwareVerdict.UNKNOWN))


def discover_windows_defender_cli() -> str:
    """Resolve only code-owned Defender locations when explicitly invoked."""

    candidates: list[Path] = []
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.append(Path(program_files) / "Windows Defender" / "MpCmdRun.exe")
    program_data = os.environ.get("ProgramData")
    if program_data:
        platform_root = Path(program_data) / "Microsoft" / "Windows Defender" / "Platform"
        try:
            version_dirs = sorted(
                (entry for entry in platform_root.iterdir() if entry.is_dir()),
                key=lambda entry: entry.name,
                reverse=True,
            )
        except OSError:
            version_dirs = []
        candidates.extend(entry / "MpCmdRun.exe" for entry in version_dirs)
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate.resolve(strict=True))
        except OSError:
            continue
    raise ProductionSecurityCapabilityError()


def build_production_upload_security_registry(
    *,
    max_input_bytes: int = DEFAULT_UPLOAD_BYTES,
    scanner_timeout_seconds: int = 120,
) -> UploadSecurityRegistry:
    """Build the immutable Windows production registry on explicit Worker use."""

    limits = MimePolicyLimits(max_input_bytes=max_input_bytes)
    try:
        scanner = ClamAvScanner(
            executable=discover_clamscan(),
            timeout_seconds=scanner_timeout_seconds,
            max_input_bytes=max_input_bytes,
        )
    except ProductionSecurityCapabilityError:
        scanner = WindowsAmsiScanner(
            timeout_seconds=scanner_timeout_seconds,
            max_input_bytes=max_input_bytes,
        )
    return UploadSecurityRegistry(
        mime_policy_version="mime/1.0",
        security_policy_version="security/1.0",
        detector=ProductionMimeDetector(limits=limits),
        scanner=scanner,
    )


__all__ = [
    "ClamAvScanner",
    "MimePolicyLimits",
    "ProductionMimeDetector",
    "ProductionSecurityCapabilityError",
    "WindowsAmsiScanner",
    "WindowsDefenderScanner",
    "build_production_upload_security_registry",
    "discover_clamscan",
    "discover_windows_defender_cli",
]
