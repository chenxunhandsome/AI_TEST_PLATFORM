"""Standalone, network-denied parser runtime used by the ingestion Worker.

The parent process launches this file with Python isolated mode.  The child
accepts bounded bytes on stdin and emits exactly one fixed JSON envelope on
stdout.  It never receives an artifact path, storage key, credential, Django
object, or arbitrary import target.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import socket
import sys
import time
from typing import Any


_SCHEMA = "isolated-parser-result/1.0"
_MAX_BLOCK_TEXT_BYTES = 256 * 1024
_ALLOWED_KINDS = frozenset(
    (
        "builtin-csv",
        "builtin-html",
        "builtin-json",
        "builtin-markdown",
        "builtin-text",
        "builtin-yaml",
        "docling",
        "pypdf",
        "python-docx",
        "spreadsheet-readonly",
        "probe-cpu",
        "probe-handles",
        "probe-memory",
        "probe-output",
        "probe-wall",
    )
)
_ERROR_CODES = frozenset(
    (
        "corrupt",
        "encrypted",
        "internal_error",
        "invalid_output",
        "limit_exceeded",
        "mime_mismatch",
        "security",
        "unavailable",
        "unsupported",
    )
)


class _WorkerFailure(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code if code in _ERROR_CODES else "internal_error"
        super().__init__("Parser worker failed.")


def _deny_network() -> None:
    def denied(*_args: object, **_kwargs: object) -> None:
        raise _WorkerFailure("security")

    def audit(event: str, _args: tuple[object, ...]) -> None:
        if event.startswith("socket.") or event in {"subprocess.Popen", "os.system"}:
            raise _WorkerFailure("security")

    sys.addaudithook(audit)
    socket.socket = denied  # type: ignore[assignment]
    socket.create_connection = denied  # type: ignore[assignment]
    socket.create_server = denied  # type: ignore[assignment]
    socket.getaddrinfo = denied  # type: ignore[assignment]


def _emit(payload: dict[str, object]) -> None:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def _emit_error(code: str) -> None:
    safe_code = code if code in _ERROR_CODES else "internal_error"
    _emit({"code": safe_code, "schema_version": _SCHEMA, "status": "error"})


def _read_input(max_input_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = sys.stdin.buffer.read(min(1024 * 1024, max_input_bytes + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > max_input_bytes:
            raise _WorkerFailure("limit_exceeded")
        chunks.append(chunk)
    if total == 0:
        raise _WorkerFailure("unsupported")
    return b"".join(chunks)


def _safe_text(value: object) -> str:
    if value is None:
        return ""
    if type(value) in {str, int, bool}:
        text = str(value)
    elif type(value) is float:
        if value != value or value in {float("inf"), float("-inf")}:
            raise _WorkerFailure("corrupt")
        text = str(value)
    else:
        raise _WorkerFailure("unsupported")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise _WorkerFailure("corrupt") from None
    return text


def _split_text_bytes(text: str) -> tuple[str, ...]:
    if not text:
        return ()
    encoded = text.encode("utf-8")
    if len(encoded) <= _MAX_BLOCK_TEXT_BYTES:
        return (text,)
    pieces: list[str] = []
    start = 0
    while start < len(text):
        low = start + 1
        high = len(text)
        best = start
        while low <= high:
            middle = (low + high) // 2
            size = len(text[start:middle].encode("utf-8"))
            if size <= _MAX_BLOCK_TEXT_BYTES:
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        if best == start:
            raise _WorkerFailure("limit_exceeded")
        pieces.append(text[start:best])
        start = best
    return tuple(pieces)


class _DocumentBuilder:
    def __init__(
        self,
        *,
        detected_mime: str,
        max_output_bytes: int,
        max_blocks: int,
        max_pages: int,
    ) -> None:
        self.detected_mime = detected_mime
        self.max_output_bytes = max_output_bytes
        self.max_blocks = max_blocks
        self.max_pages = max_pages
        self.blocks: list[dict[str, object]] = []
        self.text_bytes = 0
        self.page_count: int | None = None
        self.sheet_count: int | None = None

    def set_page_count(self, value: int) -> None:
        if type(value) is not int or not 0 <= value <= self.max_pages:
            raise _WorkerFailure("limit_exceeded")
        self.page_count = value

    def set_sheet_count(self, value: int) -> None:
        if type(value) is not int or not 0 <= value <= 10_000:
            raise _WorkerFailure("limit_exceeded")
        self.sheet_count = value

    def add(
        self,
        *,
        block_kind: str,
        text: str | None,
        locator_kind: str,
        locator_value: int | str,
        heading_level: int | None = None,
        list_depth: int | None = None,
        derived: bool = False,
    ) -> None:
        pieces = (None,) if text is None else _split_text_bytes(text)
        for piece in pieces:
            if piece == "":
                continue
            ordinal = len(self.blocks)
            if ordinal >= self.max_blocks:
                raise _WorkerFailure("limit_exceeded")
            block_id = f"{block_kind.replace('_', '-')}-{ordinal + 1:06d}"
            if piece is not None:
                self.text_bytes += len(piece.encode("utf-8"))
                if self.text_bytes > self.max_output_bytes:
                    raise _WorkerFailure("limit_exceeded")
            attributes: dict[str, object] = {
                "heading_level": heading_level,
                "language": None,
                "list_depth": list_depth,
                "schema_version": "parsed-block-attributes/1.0",
                "table_header_sha256s": [],
                "test_step_number": None,
            }
            locator = {
                "block": block_id,
                "cell": None,
                "comment": None,
                "page": None,
                "paragraph": None,
                "row": None,
                "schema_version": "knowledge-locator/1.0",
                "section": None,
                "sheet": None,
                "table": None,
            }
            locator[locator_kind] = locator_value
            self.blocks.append(
                {
                    "attributes": attributes,
                    "block_id": block_id,
                    "block_kind": block_kind,
                    "child_refs": [],
                    "derived": derived,
                    "locator": locator,
                    "structural_path": f"/{block_kind}:{ordinal}:isolated-{ordinal}",
                    "text": piece,
                }
            )

    def document(self) -> dict[str, object]:
        if not self.blocks:
            raise _WorkerFailure("unsupported")
        return {
            "attributes": {
                "page_count": self.page_count,
                "schema_version": "parsed-document-attributes/1.0",
                "sheet_count": self.sheet_count,
                "source_block_count": len(self.blocks),
            },
            "blocks": self.blocks,
            "detected_mime": self.detected_mime,
            "diagnostics": {
                "derived_blocks": sum(1 for block in self.blocks if block["derived"]),
                "dropped_unsafe_elements": 0,
                "recovered_elements": 0,
                "schema_version": "parser-diagnostics-counts/1.0",
                "unsupported_elements": 0,
                "warnings": 0,
            },
            "language": None,
            "schema_version": "parsed-document/1.0",
            "title": None,
        }


def _validate_json_tree(value: object) -> None:
    stack: list[tuple[object, int]] = [(value, 1)]
    nodes = 0
    while stack:
        current, depth = stack.pop()
        nodes += 1
        if nodes > 200_000 or depth > 128:
            raise _WorkerFailure("limit_exceeded")
        if type(current) is str:
            if len(current.encode("utf-8")) > _MAX_BLOCK_TEXT_BYTES:
                raise _WorkerFailure("limit_exceeded")
        elif type(current) is list:
            stack.extend((item, depth + 1) for item in current)
        elif type(current) is dict:
            for key, item in current.items():
                if type(key) is not str:
                    raise _WorkerFailure("corrupt")
                stack.append((key, depth + 1))
                stack.append((item, depth + 1))
        elif current is not None and type(current) not in {bool, int, float}:
            raise _WorkerFailure("corrupt")


def _parse_text(data: bytes, builder: _DocumentBuilder, *, markdown: bool) -> None:
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        raise _WorkerFailure("corrupt") from None
    if "\x00" in text:
        raise _WorkerFailure("corrupt")
    paragraphs = [part.strip() for part in text.replace("\r\n", "\n").split("\n\n")]
    for paragraph_index, paragraph in enumerate(paragraphs):
        if not paragraph:
            continue
        if markdown and paragraph.startswith("#"):
            marker = len(paragraph) - len(paragraph.lstrip("#"))
            if 1 <= marker <= 6 and paragraph[marker : marker + 1] == " ":
                builder.add(
                    block_kind="heading",
                    text=paragraph[marker + 1 :].strip(),
                    locator_kind="paragraph",
                    locator_value=paragraph_index,
                    heading_level=marker,
                )
                continue
        builder.add(
            block_kind="paragraph",
            text=paragraph,
            locator_kind="paragraph",
            locator_value=paragraph_index,
        )


def _parse_json(data: bytes, builder: _DocumentBuilder) -> None:
    try:
        value = json.loads(data.decode("utf-8-sig", errors="strict"))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise _WorkerFailure("corrupt") from None
    _validate_json_tree(value)
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    builder.add(block_kind="code", text=rendered, locator_kind="paragraph", locator_value=0)


def _parse_yaml(data: bytes, builder: _DocumentBuilder) -> None:
    try:
        import yaml

        value = yaml.safe_load(data.decode("utf-8-sig", errors="strict"))
    except Exception:
        raise _WorkerFailure("corrupt") from None
    _validate_json_tree(value)
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    builder.add(block_kind="code", text=rendered, locator_kind="paragraph", locator_value=0)


def _parse_csv(data: bytes, builder: _DocumentBuilder) -> None:
    try:
        text = data.decode("utf-8-sig", errors="strict")
        rows = csv.reader(io.StringIO(text), strict=True)
        for row_index, row in enumerate(rows):
            rendered = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
            builder.add(
                block_kind="table_row",
                text=rendered,
                locator_kind="row",
                locator_value=row_index,
            )
    except _WorkerFailure:
        raise
    except Exception:
        raise _WorkerFailure("corrupt") from None


def _parse_html(data: bytes, builder: _DocumentBuilder) -> None:
    try:
        text = data.decode("utf-8-sig", errors="strict")
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "lxml")
    except Exception:
        raise _WorkerFailure("corrupt") from None
    for tag in soup.find_all(
        ["script", "style", "noscript", "iframe", "object", "embed", "link", "meta"]
    ):
        tag.decompose()
    selected = soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "tr"])
    for position, tag in enumerate(selected):
        content = tag.get_text(" ", strip=True)
        if not content:
            continue
        name = str(tag.name).lower()
        if name.startswith("h") and len(name) == 2 and name[1].isdigit():
            builder.add(
                block_kind="heading",
                text=content,
                locator_kind="paragraph",
                locator_value=position,
                heading_level=int(name[1]),
            )
        elif name == "li":
            builder.add(
                block_kind="list_item",
                text=content,
                locator_kind="paragraph",
                locator_value=position,
                list_depth=0,
            )
        elif name == "pre":
            builder.add(
                block_kind="code",
                text=content,
                locator_kind="paragraph",
                locator_value=position,
            )
        elif name == "tr":
            builder.add(
                block_kind="table_row",
                text=content,
                locator_kind="row",
                locator_value=position,
            )
        else:
            builder.add(
                block_kind="paragraph",
                text=content,
                locator_kind="paragraph",
                locator_value=position,
            )


def _parse_pdf(data: bytes, builder: _DocumentBuilder) -> None:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise _WorkerFailure("encrypted")
        page_count = len(reader.pages)
        builder.set_page_count(page_count)
        for page_index, page in enumerate(reader.pages, start=1):
            extracted = page.extract_text()
            if extracted and extracted.strip():
                builder.add(
                    block_kind="paragraph",
                    text=extracted.strip(),
                    locator_kind="page",
                    locator_value=page_index,
                )
            builder.add(
                block_kind="page_break",
                text=None,
                locator_kind="page",
                locator_value=page_index,
            )
    except _WorkerFailure:
        raise
    except ImportError:
        raise _WorkerFailure("unavailable") from None
    except Exception:
        raise _WorkerFailure("corrupt") from None


def _parse_docx(data: bytes, builder: _DocumentBuilder) -> None:
    try:
        from docx import Document

        document = Document(io.BytesIO(data))
        paragraph_index = 0
        for paragraph in document.paragraphs:
            text = paragraph.text.strip()
            if text:
                builder.add(
                    block_kind="paragraph",
                    text=text,
                    locator_kind="paragraph",
                    locator_value=paragraph_index,
                )
            paragraph_index += 1
        for table_index, table in enumerate(document.tables):
            for row_index, row in enumerate(table.rows):
                text = " | ".join(cell.text.strip() for cell in row.cells)
                if text.strip(" |"):
                    builder.add(
                        block_kind="table_row",
                        text=text,
                        locator_kind="row",
                        locator_value=row_index,
                    )
    except _WorkerFailure:
        raise
    except ImportError:
        raise _WorkerFailure("unavailable") from None
    except Exception:
        raise _WorkerFailure("corrupt") from None


def _parse_spreadsheet(data: bytes, builder: _DocumentBuilder) -> None:
    try:
        from openpyxl import load_workbook

        workbook = load_workbook(
            io.BytesIO(data),
            read_only=True,
            data_only=True,
            keep_links=False,
        )
    except ImportError:
        raise _WorkerFailure("unavailable") from None
    except Exception:
        raise _WorkerFailure("corrupt") from None
    try:
        builder.set_sheet_count(len(workbook.worksheets))
        for worksheet in workbook.worksheets:
            for row_index, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
                values = [_safe_text(value) for value in row]
                if any(values):
                    text = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
                    builder.add(
                        block_kind="table_row",
                        text=text,
                        locator_kind="row",
                        locator_value=row_index,
                    )
    finally:
        try:
            workbook.close()
        except Exception:
            pass


def _run_probe(kind: str) -> None:
    if kind == "probe-wall":
        while True:
            time.sleep(1)
    if kind == "probe-cpu":
        value = 1
        while True:
            value = (value * 1103515245 + 12345) & 0x7FFFFFFF
    if kind == "probe-memory":
        allocations: list[bytes] = []
        while True:
            allocations.append(b"x" * (8 * 1024 * 1024))
            time.sleep(0.01)
    if kind == "probe-handles":
        handles: list[object] = []
        while True:
            handles.append(open(__file__, "rb"))
            time.sleep(0.001)
    if kind == "probe-output":
        chunk = b"x" * (1024 * 1024)
        while True:
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
    raise _WorkerFailure("internal_error")


def _parse_arguments() -> tuple[str, str, int, int, int, int]:
    if len(sys.argv) != 7:
        raise _WorkerFailure("security")
    kind, detected_mime = sys.argv[1], sys.argv[2]
    if kind not in _ALLOWED_KINDS or "/" not in detected_mime or detected_mime != detected_mime.lower():
        raise _WorkerFailure("security")
    try:
        values = tuple(int(value) for value in sys.argv[3:])
    except ValueError:
        raise _WorkerFailure("security") from None
    max_input, max_output, max_blocks, max_pages = values
    if min(values) < 1:
        raise _WorkerFailure("security")
    return kind, detected_mime, max_input, max_output, max_blocks, max_pages


def _main() -> None:
    logging.disable(logging.CRITICAL)
    _deny_network()
    kind, detected_mime, max_input, max_output, max_blocks, max_pages = _parse_arguments()
    if kind.startswith("probe-"):
        _run_probe(kind)
    if kind == "docling":
        raise _WorkerFailure("unavailable")
    data = _read_input(max_input)
    builder = _DocumentBuilder(
        detected_mime=detected_mime,
        max_output_bytes=max_output,
        max_blocks=max_blocks,
        max_pages=max_pages,
    )
    if kind == "builtin-text":
        _parse_text(data, builder, markdown=False)
    elif kind == "builtin-markdown":
        _parse_text(data, builder, markdown=True)
    elif kind == "builtin-json":
        _parse_json(data, builder)
    elif kind == "builtin-yaml":
        _parse_yaml(data, builder)
    elif kind == "builtin-csv":
        _parse_csv(data, builder)
    elif kind == "builtin-html":
        _parse_html(data, builder)
    elif kind == "pypdf":
        _parse_pdf(data, builder)
    elif kind == "python-docx":
        _parse_docx(data, builder)
    elif kind == "spreadsheet-readonly":
        _parse_spreadsheet(data, builder)
    else:
        raise _WorkerFailure("unsupported")
    _emit({"document": builder.document(), "schema_version": _SCHEMA, "status": "ok"})


if __name__ == "__main__":
    try:
        _main()
    except _WorkerFailure as failure:
        _emit_error(failure.code)
    except BaseException:
        _emit_error("internal_error")
