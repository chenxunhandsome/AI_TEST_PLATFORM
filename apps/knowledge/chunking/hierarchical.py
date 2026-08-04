"""Deterministic, offline hierarchical chunking for WP-201.

The module accepts only the strict ``ParsedDocument`` and frozen processing
profile contracts.  It emits in-memory chunk drafts; persistence, current
revision changes, projection events, and worker orchestration belong to later
WP-201 actions.

No chunker instance is created at import time.  Callers must explicitly bind a
pinned tokenizer implementation and a versioned text policy.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import os
import re
import tempfile
from bisect import bisect_right
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Protocol

import tiktoken

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.contracts import (
    MAX_PARSED_BLOCKS,
    MAX_PARSED_TEXT_BYTES,
    SAFE_VERSION_PATTERN,
    ChunkKind,
    Locator,
    ParsedBlock,
    ParsedBlockKind,
    ParsedDocument,
    ProcessingProfile,
    canonical_json_bytes,
    compute_chunk_set_hash,
    compute_chunk_uid,
)


_VERSION_RE = re.compile(SAFE_VERSION_PATTERN, re.ASCII)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?。！？])(?:\s+|$)")
_CHUNK_CANONICAL_MAX_BYTES = MAX_PARSED_TEXT_BYTES + (MAX_PARSED_BLOCKS * 1_024)
_CL100K_CACHE_KEY = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
_CL100K_VOCAB_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"


class ChunkingFailureKind(str, Enum):
    """Closed, input-free failure surface for the chunking boundary."""

    INVALID_INPUT = "invalid_input"
    CAPABILITY_MISMATCH = "capability_mismatch"
    TEXT_POLICY_FAILURE = "text_policy_failure"
    LIMIT_EXCEEDED = "limit_exceeded"
    INTERNAL_ERROR = "internal_error"


class ChunkingError(RuntimeError):
    """Sanitized chunking failure without document or third-party material."""

    def __init__(self, kind: ChunkingFailureKind) -> None:
        if type(kind) is not ChunkingFailureKind:
            kind = ChunkingFailureKind.INTERNAL_ERROR
        self.kind = kind
        self.safe_code = f"chunking_{kind.value}"
        super().__init__("Hierarchical chunking failed.")


class TokenizerAdapter(Protocol):
    name: str
    version: str

    def encode(self, text: str) -> tuple[int, ...]: ...

    def decode(self, tokens: tuple[int, ...]) -> str: ...

    def count(self, text: str) -> int: ...


class ChunkTextPolicy(Protocol):
    def transform(self, text: str, *, derived: bool) -> str: ...


@dataclass(frozen=True, slots=True)
class HierarchicalChunkerConfig:
    """Frozen v1 boundaries; changing any value requires a new profile."""

    chunker_version: str = "hierarchical-chunker/1.0"
    tokenizer_name: str = "cl100k_base"
    target_min_tokens: int = 400
    target_max_tokens: int = 800
    hard_max_tokens: int = 1_200
    overlap_tokens: int = 80
    parent_min_tokens: int = 80
    parent_target_tokens: int = 120
    parent_max_tokens: int = 150
    max_chunks: int = MAX_PARSED_BLOCKS

    def __post_init__(self) -> None:
        integer_values = (
            self.target_min_tokens,
            self.target_max_tokens,
            self.hard_max_tokens,
            self.overlap_tokens,
            self.parent_min_tokens,
            self.parent_target_tokens,
            self.parent_max_tokens,
            self.max_chunks,
        )
        if (
            type(self.chunker_version) is not str
            or self.chunker_version != "hierarchical-chunker/1.0"
            or type(self.tokenizer_name) is not str
            or self.tokenizer_name != "cl100k_base"
            or any(type(value) is not int for value in integer_values)
            or not 1 <= self.target_min_tokens <= self.target_max_tokens
            or not self.target_max_tokens <= self.hard_max_tokens
            or not 1 <= self.overlap_tokens < self.target_min_tokens
            or not 1 <= self.parent_min_tokens <= self.parent_target_tokens
            or not self.parent_target_tokens <= self.parent_max_tokens
            or self.parent_max_tokens > self.hard_max_tokens
            or not 1 <= self.max_chunks <= MAX_PARSED_BLOCKS
        ):
            raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)


def _require_verified_cl100k_cache() -> None:
    """Reject an absent/corrupt vocabulary before tiktoken can fetch it."""

    cache_root = os.environ.get("TIKTOKEN_CACHE_DIR")
    if cache_root is None:
        cache_root = os.environ.get("DATA_GYM_CACHE_DIR")
    if cache_root is None:
        cache_root = str(Path(tempfile.gettempdir()) / "data-gym-cache")
    if not cache_root:
        raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)
    try:
        vocabulary = (Path(cache_root) / _CL100K_CACHE_KEY).read_bytes()
    except OSError:
        raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH) from None
    if hashlib.sha256(vocabulary).hexdigest() != _CL100K_VOCAB_SHA256:
        raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)


@dataclass(frozen=True, slots=True)
class TiktokenTokenizer:
    """Pinned ``cl100k_base`` adapter.

    The tiktoken package and vocabulary are deployment capabilities.  Any
    unavailable or version-mismatched capability fails with a fixed error.
    Special-token-looking document text is always treated as ordinary text.
    """

    expected_version: str
    name: str = field(init=False, default="cl100k_base")
    version: str = field(init=False)
    _encoding: object = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if (
            type(self.expected_version) is not str
            or _VERSION_RE.fullmatch(self.expected_version) is None
        ):
            raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)
        try:
            installed_version = importlib.metadata.version("tiktoken")
            if installed_version != self.expected_version:
                raise ValueError
            _require_verified_cl100k_cache()
            encoding = tiktoken.get_encoding("cl100k_base")
        except Exception:
            raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH) from None
        object.__setattr__(self, "version", installed_version)
        object.__setattr__(self, "_encoding", encoding)

    def encode(self, text: str) -> tuple[int, ...]:
        if type(text) is not str:
            raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
        try:
            text.encode("utf-8")
            return tuple(self._encoding.encode(text, disallowed_special=()))
        except ChunkingError:
            raise
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INVALID_INPUT) from None

    def decode(self, tokens: tuple[int, ...]) -> str:
        if type(tokens) is not tuple or any(type(token) is not int for token in tokens):
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
        try:
            decoded = self._encoding.decode(list(tokens), errors="strict")
            if tuple(self._encoding.encode(decoded, disallowed_special=())) != tokens:
                raise ValueError
            return decoded
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR) from None

    def count(self, text: str) -> int:
        return len(self.encode(text))

    def token_bytes(self, token: int) -> bytes:
        if type(token) is not int:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
        try:
            return self._encoding.decode_single_token_bytes(token)
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR) from None


@dataclass(frozen=True, slots=True)
class TokenizerBinding:
    """Explicit name/version binding for one tokenizer adapter."""

    name: str
    version: str
    adapter: TokenizerAdapter

    def __post_init__(self) -> None:
        if (
            type(self.name) is not str
            or self.name != "cl100k_base"
            or type(self.version) is not str
            or _VERSION_RE.fullmatch(self.version) is None
            or not callable(getattr(self.adapter, "encode", None))
            or not callable(getattr(self.adapter, "decode", None))
            or not callable(getattr(self.adapter, "count", None))
        ):
            raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)

    def encode(self, text: str) -> tuple[int, ...]:
        return self.adapter.encode(text)

    def decode(self, tokens: tuple[int, ...]) -> str:
        return self.adapter.decode(tokens)

    def count(self, text: str) -> int:
        return self.adapter.count(text)


@dataclass(frozen=True, slots=True)
class IdentityChunkTextPolicy:
    """Explicit no-op text policy used by controlled fixtures."""

    def transform(self, text: str, *, derived: bool) -> str:
        if type(text) is not str or type(derived) is not bool:
            raise ChunkingError(ChunkingFailureKind.TEXT_POLICY_FAILURE)
        return text


@dataclass(frozen=True, slots=True)
class ChunkTextPolicyBinding:
    """Versioned DLP/search-text transformation binding."""

    version: str
    adapter: ChunkTextPolicy

    def __post_init__(self) -> None:
        if (
            type(self.version) is not str
            or _VERSION_RE.fullmatch(self.version) is None
            or not callable(getattr(self.adapter, "transform", None))
        ):
            raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    """Immutable, in-memory deterministic chunk ready for later persistence."""

    uid: str
    revision_uid: str
    ordinal: int
    parent_uid: str | None
    chunk_kind: str
    structural_path: str
    text: str
    source_text_hash: str
    search_text_hash: str
    token_count: int
    locator: Locator
    language: str | None
    derived: bool
    source_block_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            type(self.uid) is not str
            or _SHA256_RE.fullmatch(self.uid) is None
            or type(self.revision_uid) is not str
            or type(self.ordinal) is not int
            or self.ordinal < 0
            or (
                self.parent_uid is not None
                and (
                    type(self.parent_uid) is not str
                    or _SHA256_RE.fullmatch(self.parent_uid) is None
                )
            )
            or type(self.chunk_kind) is not str
            or type(self.structural_path) is not str
            or type(self.text) is not str
            or not self.text
            or type(self.source_text_hash) is not str
            or _SHA256_RE.fullmatch(self.source_text_hash) is None
            or type(self.search_text_hash) is not str
            or _SHA256_RE.fullmatch(self.search_text_hash) is None
            or hashlib.sha256(self.text.encode("utf-8")).hexdigest()
            != self.search_text_hash
            or type(self.token_count) is not int
            or self.token_count < 1
            or type(self.locator) is not Locator
            or (self.language is not None and type(self.language) is not str)
            or type(self.derived) is not bool
            or type(self.source_block_ids) is not tuple
            or not self.source_block_ids
            or any(type(item) is not str or not item for item in self.source_block_ids)
        ):
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
        try:
            expected_uid = compute_chunk_uid(
                chunk_kind=self.chunk_kind,
                revision_uid=self.revision_uid,
                search_text_sha256=self.search_text_hash,
                structural_path=self.structural_path,
            )
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR) from None
        if self.uid != expected_uid:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)

    def canonical_payload(self) -> dict[str, object]:
        return {
            "uid": self.uid,
            "revision_uid": self.revision_uid,
            "ordinal": self.ordinal,
            "parent_uid": self.parent_uid,
            "chunk_kind": self.chunk_kind,
            "structural_path": self.structural_path,
            "text": self.text,
            "source_text_hash": self.source_text_hash,
            "search_text_hash": self.search_text_hash,
            "token_count": self.token_count,
            "locator": self.locator.model_dump(mode="json"),
            "language": self.language,
            "derived": self.derived,
            "source_block_ids": list(self.source_block_ids),
        }


@dataclass(frozen=True, slots=True)
class ChunkingResult:
    """Exact action 8 output; no storage or model references are included."""

    revision_uid: str
    chunker_version: str
    tokenizer_name: str
    tokenizer_version: str
    text_policy_version: str
    normalized_blocks_sha256: str
    chunk_set_hash: str
    chunks: tuple[ChunkDraft, ...]

    def __post_init__(self) -> None:
        if (
            type(self.revision_uid) is not str
            or type(self.chunker_version) is not str
            or type(self.tokenizer_name) is not str
            or type(self.tokenizer_version) is not str
            or type(self.text_policy_version) is not str
            or type(self.normalized_blocks_sha256) is not str
            or _SHA256_RE.fullmatch(self.normalized_blocks_sha256) is None
            or type(self.chunk_set_hash) is not str
            or _SHA256_RE.fullmatch(self.chunk_set_hash) is None
            or type(self.chunks) is not tuple
            or not self.chunks
            or any(type(chunk) is not ChunkDraft for chunk in self.chunks)
            or tuple(chunk.ordinal for chunk in self.chunks)
            != tuple(range(len(self.chunks)))
        ):
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
        positions = {chunk.uid: chunk.ordinal for chunk in self.chunks}
        if len(positions) != len(self.chunks):
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
        if any(
            chunk.revision_uid != self.revision_uid
            or (
                chunk.parent_uid is not None
                and (
                    chunk.parent_uid not in positions
                    or positions[chunk.parent_uid] >= chunk.ordinal
                )
            )
            for chunk in self.chunks
        ):
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
        expected_set_hash = compute_chunk_set_hash(
            revision_uid=self.revision_uid,
            chunk_uids=tuple(chunk.uid for chunk in self.chunks),
        )
        if self.chunk_set_hash != expected_set_hash:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)

    def canonical_payload(self) -> dict[str, object]:
        return {
            "schema_version": "hierarchical-chunking-result/1.0",
            "revision_uid": self.revision_uid,
            "chunker_version": self.chunker_version,
            "tokenizer_name": self.tokenizer_name,
            "tokenizer_version": self.tokenizer_version,
            "text_policy_version": self.text_policy_version,
            "normalized_blocks_sha256": self.normalized_blocks_sha256,
            "chunk_set_hash": self.chunk_set_hash,
            "chunks": [chunk.canonical_payload() for chunk in self.chunks],
        }

    def canonical_bytes(self) -> bytes:
        try:
            return canonical_json_bytes(
                self.canonical_payload(),
                max_bytes=_CHUNK_CANONICAL_MAX_BYTES,
            )
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR) from None


@dataclass(frozen=True, slots=True)
class _SemanticUnit:
    text: str
    structural_path: str
    locator: Locator
    chunk_kind: str
    derived: bool
    source_block_ids: tuple[str, ...]
    heading_context: str | None = None
    indivisible: bool = False


def _validated_document(document: object) -> ParsedDocument:
    if type(document) is not ParsedDocument:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
    try:
        if not set(document.__dict__).issubset(frozenset(ParsedDocument.model_fields)):
            raise ValueError
        return ParsedDocument(
            schema_version=document.schema_version,
            detected_mime=document.detected_mime,
            title=document.title,
            language=document.language,
            attributes=document.attributes,
            diagnostics=document.diagnostics,
            blocks=document.blocks,
        )
    except Exception:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT) from None


def _validated_profile(profile: object) -> ProcessingProfile:
    if type(profile) is not ProcessingProfile:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
    try:
        if not set(profile.__dict__).issubset(frozenset(ProcessingProfile.model_fields)):
            raise ValueError
        return ProcessingProfile.model_validate(
            profile.model_dump(mode="python", round_trip=True)
        )
    except Exception:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT) from None


def _canonical_revision_uid(value: object) -> str:
    if type(value) is not str:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
    try:
        parsed = str(parse_uuid7(value))
    except (TypeError, UUID7ValidationError, ValueError):
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT) from None
    if parsed != value:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
    return parsed


def _normalized_blocks_hash(document: ParsedDocument) -> str:
    payload = {
        "schema_version": "knowledge-normalized-blocks/1.0",
        "blocks": [block.model_dump(mode="json") for block in document.blocks],
    }
    try:
        encoded = canonical_json_bytes(payload, max_bytes=_CHUNK_CANONICAL_MAX_BYTES)
    except Exception:
        raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED) from None
    return hashlib.sha256(encoded).hexdigest()


def _semantic_units(document: ParsedDocument) -> tuple[_SemanticUnit, ...]:
    units: list[_SemanticUnit] = []
    headings: list[tuple[int, str]] = []
    table_header: ParsedBlock | None = None
    blocks = document.blocks

    def heading_context() -> str | None:
        if not headings:
            return None
        return " > ".join(text for _, text in headings)

    def flush_table_header() -> None:
        nonlocal table_header
        if table_header is not None and table_header.text is not None:
            units.append(
                _SemanticUnit(
                    text=table_header.text,
                    structural_path=table_header.structural_path,
                    locator=table_header.locator,
                    chunk_kind=ChunkKind.LEAF.value,
                    derived=table_header.derived,
                    source_block_ids=(table_header.block_id,),
                    heading_context=heading_context(),
                )
            )
        table_header = None

    index = 0
    while index < len(blocks):
        block = blocks[index]
        kind = block.block_kind
        if kind is ParsedBlockKind.HEADING:
            flush_table_header()
            if block.text is not None:
                level = block.attributes.heading_level
                if level is None:
                    raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
                headings = [(old_level, text) for old_level, text in headings if old_level < level]
                headings.append((level, block.text))
            index += 1
            continue
        if kind is ParsedBlockKind.PAGE_BREAK:
            index += 1
            continue
        if kind is ParsedBlockKind.TABLE:
            flush_table_header()
            table_header = block
            index += 1
            continue
        if kind is ParsedBlockKind.TABLE_ROW:
            header = table_header
            text_parts = []
            source_ids = []
            if header is not None and header.text is not None:
                text_parts.append(header.text)
                source_ids.append(header.block_id)
            if block.text is not None:
                text_parts.append(block.text)
                source_ids.append(block.block_id)
            if text_parts:
                units.append(
                    _SemanticUnit(
                        text="\n\n".join(text_parts),
                        structural_path=block.structural_path,
                        locator=block.locator,
                        chunk_kind=ChunkKind.TABLE_ROW.value,
                        derived=block.derived or bool(header and header.derived),
                        source_block_ids=tuple(source_ids),
                        heading_context=heading_context(),
                        indivisible=True,
                    )
                )
            index += 1
            continue

        flush_table_header()
        if block.text is None:
            index += 1
            continue
        if (
            kind is ParsedBlockKind.PARAGRAPH
            and block.attributes.test_step_number is not None
        ):
            step_number = block.attributes.test_step_number
            grouped = [block]
            cursor = index + 1
            while cursor < len(blocks):
                candidate = blocks[cursor]
                if (
                    candidate.block_kind is not ParsedBlockKind.PARAGRAPH
                    or candidate.attributes.test_step_number != step_number
                    or candidate.text is None
                ):
                    break
                grouped.append(candidate)
                cursor += 1
            units.append(
                _SemanticUnit(
                    text="\n\n".join(item.text for item in grouped if item.text is not None),
                    structural_path=block.structural_path,
                    locator=block.locator,
                    chunk_kind=ChunkKind.LEAF.value,
                    derived=any(item.derived for item in grouped),
                    source_block_ids=tuple(item.block_id for item in grouped),
                    heading_context=heading_context(),
                    indivisible=True,
                )
            )
            index = cursor
            continue

        kind_map = {
            ParsedBlockKind.CODE: ChunkKind.CODE_BLOCK.value,
            ParsedBlockKind.COMMENT: ChunkKind.COMMENT.value,
            ParsedBlockKind.IMAGE_CAPTION: ChunkKind.IMAGE_CAPTION.value,
        }
        units.append(
            _SemanticUnit(
                text=block.text,
                structural_path=block.structural_path,
                locator=block.locator,
                chunk_kind=kind_map.get(kind, ChunkKind.LEAF.value),
                derived=block.derived,
                source_block_ids=(block.block_id,),
                heading_context=heading_context(),
                indivisible=kind in {
                    ParsedBlockKind.CODE,
                    ParsedBlockKind.COMMENT,
                    ParsedBlockKind.IMAGE_CAPTION,
                },
            )
        )
        index += 1

    flush_table_header()
    if not units:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
    return tuple(units)


def _safe_token_positions(
    tokenizer: TokenizerBinding,
    tokens: tuple[int, ...],
) -> tuple[tuple[int, ...], dict[int, int]]:
    token_bytes = getattr(tokenizer.adapter, "token_bytes", None)
    if not callable(token_bytes):
        return tuple(range(len(tokens) + 1)), {}
    safe = [0]
    char_offsets: dict[int, int] = {0: 0}
    pending = b""
    character_count = 0
    for index, token in enumerate(tokens, start=1):
        try:
            pending += token_bytes(token)
            decoded = pending.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.reason == "unexpected end of data" and exc.end == len(pending):
                continue
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR) from None
        except ChunkingError:
            raise
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR) from None
        character_count += len(decoded)
        pending = b""
        safe.append(index)
        char_offsets[index] = character_count
    if pending or safe[-1] != len(tokens):
        raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
    return tuple(safe), char_offsets


def _sentence_token_ends(
    text: str,
    safe_positions: tuple[int, ...],
    char_offsets: dict[int, int],
) -> frozenset[int]:
    if not char_offsets:
        return frozenset()
    sentence_chars = {match.end() for match in _SENTENCE_END_RE.finditer(text)}
    return frozenset(
        position
        for position in safe_positions
        if char_offsets.get(position) in sentence_chars
    )


def _previous_position(positions: tuple[int, ...], upper: int, lower: int) -> int | None:
    index = bisect_right(positions, upper) - 1
    if index < 0 or positions[index] < lower:
        return None
    return positions[index]


def _split_unit_text(
    text: str,
    *,
    tokenizer: TokenizerBinding,
    config: HierarchicalChunkerConfig,
) -> tuple[str, ...]:
    tokens = tokenizer.encode(text)
    if not tokens:
        raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
    if len(tokens) <= config.target_max_tokens:
        return (text,)

    safe_positions, char_offsets = _safe_token_positions(tokenizer, tokens)
    safe_set = frozenset(safe_positions)
    sentence_ends = _sentence_token_ends(text, safe_positions, char_offsets)
    pieces: list[str] = []
    previous_end = 0
    total = len(tokens)

    while previous_end < total:
        if previous_end == 0:
            maximum_end = min(total, config.target_max_tokens)
            minimum_end = min(total, config.target_min_tokens)
        else:
            overlap_start = previous_end - config.overlap_tokens
            if overlap_start < 0 or overlap_start not in safe_set:
                raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR)
            separator_cost = tokenizer.count("\n\n")
            fresh_budget = (
                config.target_max_tokens - config.overlap_tokens - separator_cost
            )
            if fresh_budget < 1:
                raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)
            maximum_end = min(total, previous_end + fresh_budget)
            minimum_end = min(total, previous_end + 1)

        candidates = tuple(
            position
            for position in safe_positions
            if minimum_end <= position <= maximum_end
            and (
                position == total
                or position - config.overlap_tokens in safe_set
            )
        )
        sentence_candidates = tuple(
            position for position in candidates if position in sentence_ends
        )
        end = (
            sentence_candidates[-1]
            if sentence_candidates
            else (candidates[-1] if candidates else None)
        )
        if end is None or end <= previous_end:
            raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)

        if previous_end == 0:
            piece = tokenizer.decode(tokens[:end])
        else:
            overlap = tokenizer.decode(
                tokens[previous_end - config.overlap_tokens : previous_end]
            )
            fresh = tokenizer.decode(tokens[previous_end:end])
            piece = f"{overlap}\n\n{fresh}"

        while tokenizer.count(piece) > config.target_max_tokens:
            end = _previous_position(safe_positions, end - 1, previous_end + 1)
            if end is None:
                raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)
            if previous_end == 0:
                piece = tokenizer.decode(tokens[:end])
            else:
                overlap = tokenizer.decode(
                    tokens[previous_end - config.overlap_tokens : previous_end]
                )
                fresh = tokenizer.decode(tokens[previous_end:end])
                piece = f"{overlap}\n\n{fresh}"
        pieces.append(piece)
        previous_end = end

    return tuple(pieces)


def _append_path(path: str, *, ordinal: int, value: str) -> str:
    candidate = f"{path}/block:{ordinal}:{value}"
    if len(candidate.encode("utf-8")) > 8_192:
        raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)
    return candidate


@dataclass(frozen=True, slots=True)
class HierarchicalChunker:
    """Pure hierarchical chunker with explicit immutable capabilities."""

    config: HierarchicalChunkerConfig
    tokenizer: TokenizerBinding
    text_policy: ChunkTextPolicyBinding

    def __post_init__(self) -> None:
        if (
            type(self.config) is not HierarchicalChunkerConfig
            or type(self.tokenizer) is not TokenizerBinding
            or type(self.text_policy) is not ChunkTextPolicyBinding
        ):
            raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)

    def _validate_capabilities(self, profile: ProcessingProfile) -> None:
        adapter_name = getattr(self.tokenizer.adapter, "name", None)
        adapter_version = getattr(self.tokenizer.adapter, "version", None)
        if (
            profile.chunker_version != self.config.chunker_version
            or profile.tokenizer_name != self.config.tokenizer_name
            or self.tokenizer.name != self.config.tokenizer_name
            or profile.tokenizer_version != self.tokenizer.version
            or adapter_name != self.tokenizer.name
            or adapter_version != self.tokenizer.version
            or profile.dlp_policy_version != self.text_policy.version
        ):
            raise ChunkingError(ChunkingFailureKind.CAPABILITY_MISMATCH)

    def _apply_text_policy(self, text: str, *, derived: bool) -> str:
        try:
            transformed = self.text_policy.adapter.transform(text, derived=derived)
            if type(transformed) is not str or not transformed:
                raise ValueError
            transformed.encode("utf-8")
        except Exception:
            raise ChunkingError(ChunkingFailureKind.TEXT_POLICY_FAILURE) from None
        if (
            len(transformed.encode("utf-8")) > MAX_PARSED_TEXT_BYTES
            or self.tokenizer.count(transformed) > self.config.hard_max_tokens
        ):
            raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)
        return transformed

    def _make_draft(
        self,
        *,
        revision_uid: str,
        ordinal: int,
        parent_uid: str | None,
        chunk_kind: str,
        structural_path: str,
        source_text: str,
        locator: Locator,
        language: str | None,
        derived: bool,
        source_block_ids: tuple[str, ...],
    ) -> ChunkDraft:
        search_text = self._apply_text_policy(source_text, derived=derived)
        token_count = self.tokenizer.count(search_text)
        source_hash = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
        search_hash = hashlib.sha256(search_text.encode("utf-8")).hexdigest()
        try:
            uid = compute_chunk_uid(
                chunk_kind=chunk_kind,
                revision_uid=revision_uid,
                search_text_sha256=search_hash,
                structural_path=structural_path,
            )
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INVALID_INPUT) from None
        return ChunkDraft(
            uid=uid,
            revision_uid=revision_uid,
            ordinal=ordinal,
            parent_uid=parent_uid,
            chunk_kind=chunk_kind,
            structural_path=structural_path,
            text=search_text,
            source_text_hash=source_hash,
            search_text_hash=search_hash,
            token_count=token_count,
            locator=locator,
            language=language,
            derived=derived,
            source_block_ids=source_block_ids,
        )

    def _parent_summary_text(self, unit: _SemanticUnit) -> str:
        source = (
            f"{unit.heading_context}\n\n{unit.text}"
            if unit.heading_context
            else unit.text
        )
        tokens = self.tokenizer.encode(source)
        if len(tokens) < self.config.parent_min_tokens:
            raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)
        safe_positions, _ = _safe_token_positions(self.tokenizer, tokens)
        end = _previous_position(
            safe_positions,
            min(len(tokens), self.config.parent_target_tokens),
            self.config.parent_min_tokens,
        )
        if end is None or end > self.config.parent_max_tokens:
            raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)
        summary = self.tokenizer.decode(tokens[:end])
        count = self.tokenizer.count(summary)
        if not self.config.parent_min_tokens <= count <= self.config.parent_max_tokens:
            raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)
        return summary

    def chunk(
        self,
        *,
        revision_uid: object,
        document: object,
        processing_profile: object,
    ) -> ChunkingResult:
        """Create one exact in-memory chunk graph without side effects."""

        canonical_revision = _canonical_revision_uid(revision_uid)
        canonical_document = _validated_document(document)
        profile = _validated_profile(processing_profile)
        self._validate_capabilities(profile)
        normalized_blocks_sha256 = _normalized_blocks_hash(canonical_document)
        units = _semantic_units(canonical_document)
        drafts: list[ChunkDraft] = []

        for unit in units:
            original_count = self.tokenizer.count(unit.text)
            if unit.indivisible and original_count > self.config.hard_max_tokens:
                raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)
            pieces = (
                (unit.text,)
                if unit.indivisible
                else _split_unit_text(
                    unit.text,
                    tokenizer=self.tokenizer,
                    config=self.config,
                )
            )
            parent_uid = None
            if len(pieces) > 1:
                parent_path = _append_path(
                    unit.structural_path,
                    ordinal=0,
                    value="parent-summary",
                )
                parent = self._make_draft(
                    revision_uid=canonical_revision,
                    ordinal=len(drafts),
                    parent_uid=None,
                    chunk_kind=ChunkKind.PARENT_SUMMARY.value,
                    structural_path=parent_path,
                    source_text=self._parent_summary_text(unit),
                    locator=unit.locator,
                    language=canonical_document.language,
                    derived=True,
                    source_block_ids=unit.source_block_ids,
                )
                drafts.append(parent)
                parent_uid = parent.uid

            for piece_index, piece in enumerate(pieces):
                path = (
                    unit.structural_path
                    if len(pieces) == 1
                    else _append_path(
                        unit.structural_path,
                        ordinal=piece_index,
                        value="leaf",
                    )
                )
                draft = self._make_draft(
                    revision_uid=canonical_revision,
                    ordinal=len(drafts),
                    parent_uid=parent_uid,
                    chunk_kind=unit.chunk_kind,
                    structural_path=path,
                    source_text=piece,
                    locator=unit.locator,
                    language=canonical_document.language,
                    derived=unit.derived,
                    source_block_ids=unit.source_block_ids,
                )
                drafts.append(draft)
                if len(drafts) > self.config.max_chunks:
                    raise ChunkingError(ChunkingFailureKind.LIMIT_EXCEEDED)

        if not drafts:
            raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
        paths = tuple(draft.structural_path for draft in drafts)
        if len(paths) != len(set(paths)):
            raise ChunkingError(ChunkingFailureKind.INVALID_INPUT)
        chunk_uids = tuple(draft.uid for draft in drafts)
        try:
            chunk_set_hash = compute_chunk_set_hash(
                revision_uid=canonical_revision,
                chunk_uids=chunk_uids,
            )
        except Exception:
            raise ChunkingError(ChunkingFailureKind.INTERNAL_ERROR) from None
        return ChunkingResult(
            revision_uid=canonical_revision,
            chunker_version=self.config.chunker_version,
            tokenizer_name=self.tokenizer.name,
            tokenizer_version=self.tokenizer.version,
            text_policy_version=self.text_policy.version,
            normalized_blocks_sha256=normalized_blocks_sha256,
            chunk_set_hash=chunk_set_hash,
            chunks=tuple(drafts),
        )


__all__ = [
    "ChunkDraft",
    "ChunkTextPolicy",
    "ChunkTextPolicyBinding",
    "ChunkingError",
    "ChunkingFailureKind",
    "ChunkingResult",
    "HierarchicalChunker",
    "HierarchicalChunkerConfig",
    "IdentityChunkTextPolicy",
    "TiktokenTokenizer",
    "TokenizerAdapter",
    "TokenizerBinding",
]
