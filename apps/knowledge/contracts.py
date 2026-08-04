"""Pure contracts and deterministic identities for knowledge ingestion.

The module deliberately has no Django model, uploaded-file, storage, scanner,
parser SDK, Celery, logging, environment, or network dependency.  It defines
only closed values, bounded immutable metadata, canonical JSON, and identity
formulae that can be imported without resolving runtime configuration.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from enum import Enum
from typing import Annotated, ClassVar, Final, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from apps.core.identifiers import UUID7ValidationError, parse_uuid7


MAX_CANONICAL_JSON_BYTES: Final = 65_536
MAX_LOCATOR_JSON_BYTES: Final = 16_384
MAX_ATTRIBUTES_JSON_BYTES: Final = 32_768
MAX_ACL_ENTRIES: Final = 4_096
MAX_STRUCTURAL_SEGMENTS: Final = 1_024
MAX_STRUCTURAL_PATH_BYTES: Final = 8_192
MAX_PARSED_BLOCKS: Final = 200_000
MAX_PARSED_BLOCK_TEXT_BYTES: Final = 256 * 1_024
MAX_PARSED_TEXT_BYTES: Final = 128 * 1_024 * 1_024
MAX_RAW_CONTENT_BYTES: Final = 512 * 1_024 * 1_024
MAX_TITLE_BYTES: Final = 512
MAX_SAFE_COUNTER: Final = (1 << 63) - 1

SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
SAFE_VERSION_PATTERN: Final = (
    r"^(?:[a-z][a-z0-9_.-]{0,47}/)?[0-9]+(?:\.[0-9]+){1,3}"
    r"(?:[-+][a-z0-9][a-z0-9.-]{0,31})?$"
)
BLOCK_ID_PATTERN: Final = r"^[a-z0-9][a-z0-9_.:-]{0,127}$"
LANGUAGE_PATTERN: Final = r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$"
CONTENT_TYPE_PATTERN: Final = r"^[!#$%&'*+.^_`|~0-9a-z-]+/[!#$%&'*+.^_`|~0-9a-z-]+$"
CELL_REFERENCE_PATTERN: Final = r"^[A-Z]{1,4}[1-9][0-9]{0,6}(?::[A-Z]{1,4}[1-9][0-9]{0,6})?$"

_SHA256_RE: Final = re.compile(SHA256_PATTERN, re.ASCII)
_SAFE_VERSION_RE: Final = re.compile(SAFE_VERSION_PATTERN, re.ASCII)
_BLOCK_ID_RE: Final = re.compile(BLOCK_ID_PATTERN, re.ASCII)
_LANGUAGE_RE: Final = re.compile(LANGUAGE_PATTERN, re.ASCII)
_CONTENT_TYPE_RE: Final = re.compile(CONTENT_TYPE_PATTERN, re.ASCII)
_CELL_REFERENCE_RE: Final = re.compile(CELL_REFERENCE_PATTERN, re.ASCII)
_CANONICAL_ORDINAL_RE: Final = re.compile(r"^(?:0|[1-9][0-9]*)$", re.ASCII)


class KnowledgeContractValidationError(ValueError):
    """Input-free public failure for a knowledge contract."""


class CanonicalJSONError(KnowledgeContractValidationError):
    """Raised when a value is outside the exact bounded JSON domain."""


def _ensure_valid_unicode(value: str, *, message: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise KnowledgeContractValidationError(message) from None


def _require_exact_string(value: object) -> str:
    if type(value) is not str:
        raise KnowledgeContractValidationError("A plain string is required.")
    _ensure_valid_unicode(value, message="String is not valid Unicode.")
    return value


def _require_exact_integer(value: object) -> int:
    if type(value) is not int:
        raise KnowledgeContractValidationError("A plain integer is required.")
    return value


def _validated_sha256(value: object) -> str:
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    raise KnowledgeContractValidationError("SHA-256 digest is invalid.")


def _validated_uuid7(value: object) -> str:
    if type(value) is not str:
        raise KnowledgeContractValidationError("Identifier must be a canonical UUIDv7.")
    try:
        return str(parse_uuid7(value))
    except (TypeError, UUID7ValidationError, ValueError):
        raise KnowledgeContractValidationError(
            "Identifier must be a canonical UUIDv7."
        ) from None


def _validated_version(value: object) -> str:
    if type(value) is str and _SAFE_VERSION_RE.fullmatch(value) is not None:
        return value
    raise KnowledgeContractValidationError("Version is invalid.")


ExactString = Annotated[str, BeforeValidator(_require_exact_string)]
StrictSha256 = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
    BeforeValidator(_require_exact_string),
]
StrictVersion = Annotated[
    str,
    StringConstraints(strict=True, max_length=96, pattern=SAFE_VERSION_PATTERN),
    BeforeValidator(_require_exact_string),
]
StrictNonNegativeInt = Annotated[
    int,
    Field(strict=True, ge=0, le=MAX_SAFE_COUNTER),
    BeforeValidator(_require_exact_integer),
]
StrictPositiveInt = Annotated[
    int,
    Field(strict=True, ge=1, le=MAX_SAFE_COUNTER),
    BeforeValidator(_require_exact_integer),
]
StrictBool = Annotated[bool, Field(strict=True)]


class ClosedCode(str, Enum):
    """Code-owned string enum with an exact fail-closed parser."""

    @classmethod
    def parse(cls, value: object) -> Self:
        if type(value) is cls:
            return value
        if type(value) is str:
            try:
                return cls(value)
            except ValueError:
                pass
        raise KnowledgeContractValidationError(f"{cls.__name__} value is invalid.")


class SourceType(ClosedCode):
    UPLOAD = "upload"
    CONFLUENCE = "confluence"
    JIRA = "jira"
    MCP = "mcp"


class SourceStatus(ClosedCode):
    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    TOMBSTONED = "tombstoned"


class ArtifactKind(ClosedCode):
    DOCUMENT = "document"
    PAGE = "page"
    ISSUE = "issue"
    TEST_CASE = "test_case"
    TEST_PLAN = "test_plan"
    DEFECT = "defect"
    ATTACHMENT = "attachment"
    COMMENT = "comment"
    IMAGE = "image"
    STRUCTURED_DATA = "structured_data"
    OTHER = "other"


class ArtifactStatus(ClosedCode):
    ACTIVE = "active"
    TOMBSTONED = "tombstoned"


class ACLMode(ClosedCode):
    PROJECT = "project"
    SOURCE_ACL = "source_acl"
    RESTRICTED = "restricted"


class RevisionStatus(ClosedCode):
    PENDING_SECURITY = "pending_security"
    QUARANTINED = "quarantined"
    PROCESSING = "processing"
    CHUNKS_READY = "chunks_ready"
    INDEXING = "indexing"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"
    TOMBSTONED = "tombstoned"


class ChunkKind(ClosedCode):
    LEAF = "leaf"
    PARENT_SUMMARY = "parent_summary"
    TABLE_ROW = "table_row"
    COMMENT = "comment"
    IMAGE_CAPTION = "image_caption"
    CODE_BLOCK = "code_block"


class IngestionJobType(ClosedCode):
    UPLOAD = "upload"
    REPARSE = "reparse"
    FULL_SYNC = "full_sync"
    INCREMENTAL_SYNC = "incremental_sync"
    RECONCILE = "reconcile"


class IngestionJobStatus(ClosedCode):
    QUEUED = "queued"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    PAUSE_REQUESTED = "pause_requested"
    PAUSED = "paused"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"


class IngestionStage(ClosedCode):
    RECEIVED = "received"
    QUARANTINED = "quarantined"
    SECURITY_VALIDATED = "security_validated"
    RAW_STORED = "raw_stored"
    PARSED = "parsed"
    CHUNKED = "chunked"
    COMMITTED = "committed"
    PROJECTION_ENQUEUED = "projection_enqueued"
    COMPLETED = "completed"


def _validate_json_native(value: object, active_containers: set[int]) -> None:
    value_type = type(value)
    if value is None or value_type in {bool, int}:
        return
    if value_type is str:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise CanonicalJSONError("Canonical JSON contains invalid Unicode.") from None
        return
    if value_type not in {list, dict}:
        raise CanonicalJSONError("Canonical JSON contains a non-JSON value.")

    container_id = id(value)
    if container_id in active_containers:
        raise CanonicalJSONError("Canonical JSON contains a circular structure.")
    active_containers.add(container_id)
    try:
        if value_type is list:
            for item in value:
                _validate_json_native(item, active_containers)
            return

        for key, item in value.items():
            if type(key) is not str or not key:
                raise CanonicalJSONError("Canonical JSON contains an invalid object key.")
            try:
                key.encode("utf-8")
            except UnicodeEncodeError:
                raise CanonicalJSONError(
                    "Canonical JSON contains an invalid object key."
                ) from None
            _validate_json_native(item, active_containers)
    finally:
        active_containers.remove(container_id)


def canonical_json_bytes(
    value: object,
    *,
    max_bytes: int = MAX_CANONICAL_JSON_BYTES,
) -> bytes:
    """Encode the exact bounded WP-201 JSON domain as canonical UTF-8."""

    if type(max_bytes) is not int or max_bytes < 1:
        raise CanonicalJSONError("Canonical JSON size limit is invalid.")
    try:
        _validate_json_native(value, set())
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except CanonicalJSONError:
        raise
    except (OverflowError, RecursionError, TypeError, ValueError, UnicodeError):
        raise CanonicalJSONError("Value cannot be canonicalized as JSON.") from None

    if len(encoded) > max_bytes:
        raise CanonicalJSONError("Canonical JSON exceeds the maximum encoded size.")
    return encoded


def canonical_sha256(
    value: object,
    *,
    max_bytes: int = MAX_CANONICAL_JSON_BYTES,
) -> str:
    """Return lowercase SHA-256 for exact canonical JSON bytes."""

    return hashlib.sha256(canonical_json_bytes(value, max_bytes=max_bytes)).hexdigest()


def _has_forbidden_control(value: str) -> bool:
    return any(unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in value)


def _normalized_safe_name(
    value: object,
    *,
    max_bytes: int,
    field_name: str,
    forbid_path_separators: bool = False,
) -> str:
    exact = _require_exact_string(value)
    normalized = unicodedata.normalize("NFC", exact)
    if not normalized or _has_forbidden_control(normalized):
        raise KnowledgeContractValidationError(f"{field_name} is invalid.")
    if forbid_path_separators and any(character in normalized for character in "/\\"):
        raise KnowledgeContractValidationError(f"{field_name} is invalid.")
    if len(normalized.encode("utf-8")) > max_bytes:
        raise KnowledgeContractValidationError(f"{field_name} is too long.")
    return normalized


def canonicalize_title(value: object) -> str:
    """NFC-normalize and deterministically collapse title whitespace."""

    exact = _require_exact_string(value)
    normalized = unicodedata.normalize("NFC", exact)
    output: list[str] = []
    whitespace_pending = False
    for character in normalized:
        if character.isspace():
            whitespace_pending = bool(output)
            continue
        if unicodedata.category(character) in {"Cc", "Cf", "Cs"}:
            raise KnowledgeContractValidationError("Title is invalid.")
        if whitespace_pending:
            output.append(" ")
            whitespace_pending = False
        output.append(character)
    canonical = "".join(output)
    if not canonical or len(canonical.encode("utf-8")) > MAX_TITLE_BYTES:
        raise KnowledgeContractValidationError("Title is invalid.")
    return canonical


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class _BoundedJSONContract(_FrozenStrictContract):
    MAX_CANONICAL_BYTES: ClassVar[int] = MAX_CANONICAL_JSON_BYTES

    @model_validator(mode="after")
    def validate_canonical_bound(self) -> Self:
        canonical_json_bytes(
            self.model_dump(mode="json"),
            max_bytes=self.MAX_CANONICAL_BYTES,
        )
        return self

    def canonical_payload(self) -> dict[str, object]:
        payload = self.model_dump(mode="json")
        if type(payload) is not dict:
            raise KnowledgeContractValidationError("Contract payload is invalid.")
        return payload

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(
            self.canonical_payload(),
            max_bytes=self.MAX_CANONICAL_BYTES,
        )

    @property
    def canonical_hash(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


class ProcessingProfile(_BoundedJSONContract):
    """Frozen server-derived processing capability snapshot."""

    schema_version: Annotated[
        Literal["knowledge-processing-profile/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "knowledge-processing-profile/1.0"
    security_policy_version: StrictVersion
    mime_policy_version: StrictVersion
    parser_registry_version: StrictVersion
    parser_route_policy_version: StrictVersion
    normalizer_version: Annotated[
        Literal["knowledge-normalizer/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "knowledge-normalizer/1.0"
    chunker_version: Annotated[
        Literal["hierarchical-chunker/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "hierarchical-chunker/1.0"
    tokenizer_name: Annotated[
        Literal["cl100k_base"],
        BeforeValidator(_require_exact_string),
    ] = "cl100k_base"
    tokenizer_version: StrictVersion
    dlp_policy_version: StrictVersion
    ocr_capability_version: StrictVersion | None = None

    @field_validator(
        "security_policy_version",
        "mime_policy_version",
        "parser_registry_version",
        "parser_route_policy_version",
        "tokenizer_version",
        "dlp_policy_version",
        "ocr_capability_version",
        mode="before",
    )
    @classmethod
    def validate_versions(cls, value: object) -> str | None:
        return None if value is None else _validated_version(value)


class ACLPrincipalType(ClosedCode):
    PROJECT = "project"
    USER = "user"
    GROUP = "group"
    ROLE = "role"
    EVERYONE = "everyone"


class ACLEffect(ClosedCode):
    ALLOW = "allow"
    DENY = "deny"


class ACLPrincipalRule(_FrozenStrictContract):
    principal_type: ACLPrincipalType
    principal_sha256: StrictSha256
    effect: ACLEffect

    @field_validator("principal_type", mode="before")
    @classmethod
    def validate_principal_type(cls, value: object) -> ACLPrincipalType:
        return ACLPrincipalType.parse(value)

    @field_validator("principal_sha256", mode="before")
    @classmethod
    def validate_principal_sha256(cls, value: object) -> str:
        return _validated_sha256(value)

    @field_validator("effect", mode="before")
    @classmethod
    def validate_effect(cls, value: object) -> ACLEffect:
        return ACLEffect.parse(value)


class ACLSnapshot(_BoundedJSONContract):
    schema_version: Annotated[
        Literal["knowledge-acl-snapshot/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "knowledge-acl-snapshot/1.0"
    mode: ACLMode
    entries: tuple[ACLPrincipalRule, ...] = ()

    @field_validator("mode", mode="before")
    @classmethod
    def validate_mode(cls, value: object) -> ACLMode:
        return ACLMode.parse(value)

    @field_validator("entries", mode="before")
    @classmethod
    def validate_entries_shape(cls, value: object) -> tuple[ACLPrincipalRule, ...]:
        if type(value) is not tuple or len(value) > MAX_ACL_ENTRIES:
            raise KnowledgeContractValidationError("ACL entries are invalid.")
        if any(type(item) is not ACLPrincipalRule for item in value):
            raise KnowledgeContractValidationError("ACL entries are invalid.")
        return value

    @model_validator(mode="after")
    def validate_acl_semantics(self) -> Self:
        if self.mode is ACLMode.PROJECT:
            if self.entries:
                raise KnowledgeContractValidationError(
                    "Project ACL cannot contain principal rules."
                )
            return self
        if not self.entries:
            raise KnowledgeContractValidationError("Restricted ACL requires rules.")

        canonical_order = tuple(
            sorted(
                self.entries,
                key=lambda item: (
                    item.principal_type.value,
                    item.principal_sha256,
                    item.effect.value,
                ),
            )
        )
        if self.entries != canonical_order:
            raise KnowledgeContractValidationError("ACL rules are not canonically ordered.")
        principal_keys = tuple(
            (item.principal_type.value, item.principal_sha256) for item in self.entries
        )
        if len(principal_keys) != len(set(principal_keys)):
            raise KnowledgeContractValidationError("ACL contains a duplicate principal rule.")
        return self


class StructuralSegmentType(ClosedCode):
    DOCUMENT = "document"
    PAGE = "page"
    SHEET = "sheet"
    SECTION = "section"
    HEADING = "heading"
    LIST = "list"
    LIST_ITEM = "list_item"
    TABLE = "table"
    TABLE_ROW = "table_row"
    PARAGRAPH = "paragraph"
    COMMENT = "comment"
    CODE = "code"
    IMAGE = "image"
    IMAGE_CAPTION = "image_caption"
    PAGE_BREAK = "page_break"
    BLOCK = "block"


class StructuralPathSegment(_FrozenStrictContract):
    segment_type: StructuralSegmentType
    source_ordinal: StrictNonNegativeInt
    value: ExactString

    @field_validator("segment_type", mode="before")
    @classmethod
    def validate_segment_type(cls, value: object) -> StructuralSegmentType:
        return StructuralSegmentType.parse(value)

    @field_validator("value", mode="before")
    @classmethod
    def validate_value(cls, value: object) -> str:
        return _normalized_safe_name(
            value,
            max_bytes=512,
            field_name="Structural segment",
        )


def _rfc6901_escape(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _rfc6901_unescape(value: str) -> str:
    output: list[str] = []
    index = 0
    while index < len(value):
        character = value[index]
        if character != "~":
            output.append(character)
            index += 1
            continue
        if index + 1 >= len(value) or value[index + 1] not in {"0", "1"}:
            raise KnowledgeContractValidationError("Structural path escaping is invalid.")
        output.append("~" if value[index + 1] == "0" else "/")
        index += 2
    return "".join(output)


def canonical_structural_path(segments: object) -> str:
    """Encode typed NFC segments as canonical RFC-6901-compatible path tokens."""

    if type(segments) is not tuple or not segments or len(segments) > MAX_STRUCTURAL_SEGMENTS:
        raise KnowledgeContractValidationError("Structural path segments are invalid.")
    if any(type(item) is not StructuralPathSegment for item in segments):
        raise KnowledgeContractValidationError("Structural path segments are invalid.")
    tokens = [
        _rfc6901_escape(
            f"{segment.segment_type.value}:{segment.source_ordinal}:{segment.value}"
        )
        for segment in segments
    ]
    path = "/" + "/".join(tokens)
    if len(path.encode("utf-8")) > MAX_STRUCTURAL_PATH_BYTES:
        raise KnowledgeContractValidationError("Structural path is too long.")
    return path


def _validated_structural_path(value: object) -> str:
    exact = _require_exact_string(value)
    if (
        not exact.startswith("/")
        or exact == "/"
        or len(exact.encode("utf-8")) > MAX_STRUCTURAL_PATH_BYTES
    ):
        raise KnowledgeContractValidationError("Structural path is invalid.")

    segments: list[StructuralPathSegment] = []
    for token in exact[1:].split("/"):
        if not token:
            raise KnowledgeContractValidationError("Structural path is invalid.")
        decoded = _rfc6901_unescape(token)
        parts = decoded.split(":", 2)
        if len(parts) != 3 or _CANONICAL_ORDINAL_RE.fullmatch(parts[1]) is None:
            raise KnowledgeContractValidationError("Structural path is invalid.")
        segment = StructuralPathSegment(
            segment_type=parts[0],
            source_ordinal=int(parts[1]),
            value=parts[2],
        )
        if segment.value != parts[2]:
            raise KnowledgeContractValidationError("Structural path is not canonical.")
        segments.append(segment)
    rebuilt = canonical_structural_path(tuple(segments))
    if rebuilt != exact:
        raise KnowledgeContractValidationError("Structural path is not canonical.")
    return exact


def validate_structural_path(value: object) -> str:
    """Return an exact canonical structural path or fail with a safe error."""

    return _validated_structural_path(value)


class Locator(_BoundedJSONContract):
    """Closed, reference-only source locator."""

    MAX_CANONICAL_BYTES: ClassVar[int] = MAX_LOCATOR_JSON_BYTES

    schema_version: Annotated[
        Literal["knowledge-locator/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "knowledge-locator/1.0"
    page: StrictPositiveInt | None = None
    sheet: ExactString | None = None
    cell: ExactString | None = None
    section: ExactString | None = None
    table: StrictNonNegativeInt | None = None
    row: StrictNonNegativeInt | None = None
    paragraph: StrictNonNegativeInt | None = None
    comment: StrictNonNegativeInt | None = None
    block: ExactString | None = None

    @field_validator("sheet", mode="before")
    @classmethod
    def validate_sheet(cls, value: object) -> str | None:
        if value is None:
            return None
        return _normalized_safe_name(
            value,
            max_bytes=255,
            field_name="Sheet locator",
            forbid_path_separators=True,
        )

    @field_validator("cell", mode="before")
    @classmethod
    def validate_cell(cls, value: object) -> str | None:
        if value is None:
            return None
        exact = _require_exact_string(value)
        if _CELL_REFERENCE_RE.fullmatch(exact) is None:
            raise KnowledgeContractValidationError("Cell locator is invalid.")
        return exact

    @field_validator("section", mode="before")
    @classmethod
    def validate_section(cls, value: object) -> str | None:
        return None if value is None else _validated_structural_path(value)

    @field_validator("block", mode="before")
    @classmethod
    def validate_block(cls, value: object) -> str | None:
        if value is None:
            return None
        exact = _require_exact_string(value)
        if _BLOCK_ID_RE.fullmatch(exact) is None:
            raise KnowledgeContractValidationError("Block locator is invalid.")
        return exact

    @model_validator(mode="after")
    def validate_locator_semantics(self) -> Self:
        fields = (
            self.page,
            self.sheet,
            self.cell,
            self.section,
            self.table,
            self.row,
            self.paragraph,
            self.comment,
            self.block,
        )
        if all(value is None for value in fields):
            raise KnowledgeContractValidationError("Locator requires a reference.")
        if self.cell is not None and self.sheet is None:
            raise KnowledgeContractValidationError("Cell locator requires a sheet reference.")
        return self


class IngestionCheckpoint(_BoundedJSONContract):
    """Reference-only recovery checkpoint; no body, path, key, or raw error."""

    schema_version: Annotated[
        Literal["knowledge-ingestion-checkpoint/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "knowledge-ingestion-checkpoint/1.0"
    stage: IngestionStage
    manifest_uid: ExactString | None = None
    manifest_sha256: StrictSha256 | None = None
    batch_offset: StrictNonNegativeInt = 0
    batch_count: StrictNonNegativeInt = 0
    expected_version: StrictPositiveInt = 1

    @field_validator("stage", mode="before")
    @classmethod
    def validate_stage(cls, value: object) -> IngestionStage:
        return IngestionStage.parse(value)

    @field_validator("manifest_uid", mode="before")
    @classmethod
    def validate_manifest_uid(cls, value: object) -> str | None:
        return None if value is None else _validated_uuid7(value)

    @field_validator("manifest_sha256", mode="before")
    @classmethod
    def validate_manifest_sha256(cls, value: object) -> str | None:
        return None if value is None else _validated_sha256(value)

    @model_validator(mode="after")
    def validate_manifest_pair(self) -> Self:
        if (self.manifest_uid is None) != (self.manifest_sha256 is None):
            raise KnowledgeContractValidationError(
                "Checkpoint manifest reference is incomplete."
            )
        return self


class IngestionStats(_BoundedJSONContract):
    """Bounded counters only; strings and error material have no field."""

    schema_version: Annotated[
        Literal["knowledge-ingestion-stats/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "knowledge-ingestion-stats/1.0"
    bytes_received: StrictNonNegativeInt = 0
    bytes_stored: StrictNonNegativeInt = 0
    pages_processed: StrictNonNegativeInt = 0
    blocks_parsed: StrictNonNegativeInt = 0
    chunks_emitted: StrictNonNegativeInt = 0
    batches_committed: StrictNonNegativeInt = 0
    retries: StrictNonNegativeInt = 0
    warnings: StrictNonNegativeInt = 0


class DocumentAttributes(_BoundedJSONContract):
    MAX_CANONICAL_BYTES: ClassVar[int] = MAX_ATTRIBUTES_JSON_BYTES

    schema_version: Annotated[
        Literal["parsed-document-attributes/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "parsed-document-attributes/1.0"
    page_count: Annotated[
        int,
        Field(strict=True, ge=0, le=2_000),
        BeforeValidator(_require_exact_integer),
    ] | None = None
    sheet_count: Annotated[
        int,
        Field(strict=True, ge=0, le=10_000),
        BeforeValidator(_require_exact_integer),
    ] | None = None
    source_block_count: Annotated[
        int,
        Field(strict=True, ge=0, le=MAX_PARSED_BLOCKS),
        BeforeValidator(_require_exact_integer),
    ] | None = None


class BlockAttributes(_BoundedJSONContract):
    MAX_CANONICAL_BYTES: ClassVar[int] = MAX_ATTRIBUTES_JSON_BYTES

    schema_version: Annotated[
        Literal["parsed-block-attributes/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "parsed-block-attributes/1.0"
    language: ExactString | None = None
    heading_level: Annotated[
        int,
        Field(strict=True, ge=1, le=6),
        BeforeValidator(_require_exact_integer),
    ] | None = None
    list_depth: Annotated[
        int,
        Field(strict=True, ge=0, le=64),
        BeforeValidator(_require_exact_integer),
    ] | None = None
    table_header_sha256s: tuple[StrictSha256, ...] = ()
    test_step_number: Annotated[
        int,
        Field(strict=True, ge=1, le=1_000_000),
        BeforeValidator(_require_exact_integer),
    ] | None = None

    @field_validator("language", mode="before")
    @classmethod
    def validate_language(cls, value: object) -> str | None:
        if value is None:
            return None
        exact = _require_exact_string(value)
        if _LANGUAGE_RE.fullmatch(exact) is None:
            raise KnowledgeContractValidationError("Language tag is invalid.")
        return exact

    @field_validator("table_header_sha256s", mode="before")
    @classmethod
    def validate_table_header_hashes(cls, value: object) -> tuple[str, ...]:
        if type(value) is not tuple or len(value) > 1_024:
            raise KnowledgeContractValidationError("Table header hashes are invalid.")
        return tuple(_validated_sha256(item) for item in value)


class ParserDiagnosticsCounts(_BoundedJSONContract):
    schema_version: Annotated[
        Literal["parser-diagnostics-counts/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "parser-diagnostics-counts/1.0"
    warnings: StrictNonNegativeInt = 0
    recovered_elements: StrictNonNegativeInt = 0
    dropped_unsafe_elements: StrictNonNegativeInt = 0
    unsupported_elements: StrictNonNegativeInt = 0
    derived_blocks: StrictNonNegativeInt = 0


class ParsedBlockKind(ClosedCode):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    TABLE_ROW = "table_row"
    CODE = "code"
    COMMENT = "comment"
    IMAGE_CAPTION = "image_caption"
    PAGE_BREAK = "page_break"


class ParsedBlock(_FrozenStrictContract):
    block_id: ExactString
    block_kind: ParsedBlockKind
    structural_path: ExactString
    text: ExactString | None
    locator: Locator
    attributes: BlockAttributes
    derived: StrictBool
    child_refs: tuple[ExactString, ...]

    @field_validator("block_id", mode="before")
    @classmethod
    def validate_block_id(cls, value: object) -> str:
        exact = _require_exact_string(value)
        if _BLOCK_ID_RE.fullmatch(exact) is None:
            raise KnowledgeContractValidationError("Block identifier is invalid.")
        return exact

    @field_validator("block_kind", mode="before")
    @classmethod
    def validate_block_kind(cls, value: object) -> ParsedBlockKind:
        return ParsedBlockKind.parse(value)

    @field_validator("structural_path", mode="before")
    @classmethod
    def validate_structural_path(cls, value: object) -> str:
        return _validated_structural_path(value)

    @field_validator("text", mode="before")
    @classmethod
    def validate_text(cls, value: object) -> str | None:
        if value is None:
            return None
        exact = _require_exact_string(value)
        if not exact or len(exact.encode("utf-8")) > MAX_PARSED_BLOCK_TEXT_BYTES:
            raise KnowledgeContractValidationError("Parsed block text is invalid.")
        return exact

    @field_validator("locator", mode="before")
    @classmethod
    def validate_locator(cls, value: object) -> Locator:
        if type(value) is not Locator:
            raise KnowledgeContractValidationError("Parsed block locator is invalid.")
        return value

    @field_validator("attributes", mode="before")
    @classmethod
    def validate_attributes(cls, value: object) -> BlockAttributes:
        if type(value) is not BlockAttributes:
            raise KnowledgeContractValidationError("Parsed block attributes are invalid.")
        return value

    @field_validator("child_refs", mode="before")
    @classmethod
    def validate_child_refs(cls, value: object) -> tuple[str, ...]:
        if type(value) is not tuple or len(value) > MAX_PARSED_BLOCKS:
            raise KnowledgeContractValidationError("Parsed block child references are invalid.")
        normalized: list[str] = []
        for item in value:
            exact = _require_exact_string(item)
            if _BLOCK_ID_RE.fullmatch(exact) is None:
                raise KnowledgeContractValidationError(
                    "Parsed block child reference is invalid."
                )
            normalized.append(exact)
        if len(normalized) != len(set(normalized)):
            raise KnowledgeContractValidationError(
                "Parsed block child references contain a duplicate."
            )
        return tuple(normalized)

    @model_validator(mode="after")
    def validate_block_semantics(self) -> Self:
        if self.block_id in self.child_refs:
            raise KnowledgeContractValidationError("Parsed block cannot reference itself.")
        if self.locator.block is not None and self.locator.block != self.block_id:
            raise KnowledgeContractValidationError("Parsed block locator does not match.")
        if self.block_kind is ParsedBlockKind.HEADING:
            if self.attributes.heading_level is None:
                raise KnowledgeContractValidationError("Heading level is required.")
        elif self.attributes.heading_level is not None:
            raise KnowledgeContractValidationError("Heading level is not allowed here.")
        if self.block_kind is ParsedBlockKind.LIST_ITEM:
            if self.attributes.list_depth is None:
                raise KnowledgeContractValidationError("List depth is required.")
        elif self.attributes.list_depth is not None:
            raise KnowledgeContractValidationError("List depth is not allowed here.")
        if self.attributes.table_header_sha256s and self.block_kind not in {
            ParsedBlockKind.TABLE,
            ParsedBlockKind.TABLE_ROW,
        }:
            raise KnowledgeContractValidationError("Table attributes are not allowed here.")
        if self.block_kind is ParsedBlockKind.PAGE_BREAK and self.text is not None:
            raise KnowledgeContractValidationError("Page break text must be null.")
        if self.block_kind is ParsedBlockKind.IMAGE_CAPTION and self.derived is not True:
            raise KnowledgeContractValidationError("Image caption must be derived.")
        return self


class ParsedDocument(_FrozenStrictContract):
    schema_version: Annotated[
        Literal["parsed-document/1.0"],
        BeforeValidator(_require_exact_string),
    ] = "parsed-document/1.0"
    detected_mime: ExactString
    title: ExactString | None = None
    language: ExactString | None = None
    attributes: DocumentAttributes
    diagnostics: ParserDiagnosticsCounts
    blocks: tuple[ParsedBlock, ...]

    @field_validator("detected_mime", mode="before")
    @classmethod
    def validate_detected_mime(cls, value: object) -> str:
        exact = _require_exact_string(value)
        if len(exact) > 127 or _CONTENT_TYPE_RE.fullmatch(exact) is None:
            raise KnowledgeContractValidationError("Detected MIME is invalid.")
        return exact

    @field_validator("title", mode="before")
    @classmethod
    def validate_title(cls, value: object) -> str | None:
        return None if value is None else canonicalize_title(value)

    @field_validator("language", mode="before")
    @classmethod
    def validate_language(cls, value: object) -> str | None:
        if value is None:
            return None
        exact = _require_exact_string(value)
        if _LANGUAGE_RE.fullmatch(exact) is None:
            raise KnowledgeContractValidationError("Language tag is invalid.")
        return exact

    @field_validator("attributes", mode="before")
    @classmethod
    def validate_attributes(cls, value: object) -> DocumentAttributes:
        if type(value) is not DocumentAttributes:
            raise KnowledgeContractValidationError("Document attributes are invalid.")
        return value

    @field_validator("diagnostics", mode="before")
    @classmethod
    def validate_diagnostics(cls, value: object) -> ParserDiagnosticsCounts:
        if type(value) is not ParserDiagnosticsCounts:
            raise KnowledgeContractValidationError("Parser diagnostics are invalid.")
        return value

    @field_validator("blocks", mode="before")
    @classmethod
    def validate_blocks_shape(cls, value: object) -> tuple[ParsedBlock, ...]:
        if type(value) is not tuple or not value or len(value) > MAX_PARSED_BLOCKS:
            raise KnowledgeContractValidationError("Parsed document blocks are invalid.")
        if any(type(item) is not ParsedBlock for item in value):
            raise KnowledgeContractValidationError("Parsed document blocks are invalid.")
        return value

    @model_validator(mode="after")
    def validate_document_graph_and_limits(self) -> Self:
        block_ids = tuple(block.block_id for block in self.blocks)
        paths = tuple(block.structural_path for block in self.blocks)
        if len(block_ids) != len(set(block_ids)):
            raise KnowledgeContractValidationError("Parsed document has duplicate block IDs.")
        if len(paths) != len(set(paths)):
            raise KnowledgeContractValidationError("Parsed document has duplicate paths.")

        positions = {block_id: position for position, block_id in enumerate(block_ids)}
        for position, block in enumerate(self.blocks):
            for child_ref in block.child_refs:
                child_position = positions.get(child_ref)
                if child_position is None or child_position <= position:
                    raise KnowledgeContractValidationError(
                        "Parsed document child reference is invalid."
                    )

        total_text_bytes = sum(
            len(block.text.encode("utf-8")) for block in self.blocks if block.text is not None
        )
        if total_text_bytes > MAX_PARSED_TEXT_BYTES:
            raise KnowledgeContractValidationError("Parsed document text exceeds the limit.")
        if (
            self.attributes.source_block_count is not None
            and self.attributes.source_block_count != len(self.blocks)
        ):
            raise KnowledgeContractValidationError("Source block count does not match.")
        derived_blocks = sum(1 for block in self.blocks if block.derived)
        if self.diagnostics.derived_blocks != derived_blocks:
            raise KnowledgeContractValidationError("Derived block count does not match.")
        return self

    @property
    def total_text_bytes(self) -> int:
        return sum(
            len(block.text.encode("utf-8")) for block in self.blocks if block.text is not None
        )


def canonical_revision_identity(
    *,
    raw_content_sha256: object,
    processing_profile_sha256: object,
) -> bytes:
    """Return exact bytes for ``knowledge-revision-id/1.0``."""

    try:
        identity = {
            "schema_version": "knowledge-revision-id/1.0",
            "raw_content_sha256": _validated_sha256(raw_content_sha256),
            "processing_profile_sha256": _validated_sha256(processing_profile_sha256),
        }
        return canonical_json_bytes(identity)
    except (CanonicalJSONError, KnowledgeContractValidationError, TypeError, ValueError):
        raise KnowledgeContractValidationError("Revision identity is invalid.") from None


def compute_revision_identity_hash(
    *,
    raw_content_sha256: object,
    processing_profile_sha256: object,
) -> str:
    return hashlib.sha256(
        canonical_revision_identity(
            raw_content_sha256=raw_content_sha256,
            processing_profile_sha256=processing_profile_sha256,
        )
    ).hexdigest()


def canonical_chunk_identity(
    *,
    chunk_kind: object,
    revision_uid: object,
    search_text_sha256: object,
    structural_path: object,
) -> bytes:
    """Return exact bytes for ``knowledge-chunk-id/1.0``."""

    try:
        parsed_kind = ChunkKind.parse(chunk_kind)
        identity = {
            "schema_version": "knowledge-chunk-id/1.0",
            "revision_uid": _validated_uuid7(revision_uid),
            "chunk_kind": parsed_kind.value,
            "structural_path": _validated_structural_path(structural_path),
            "search_text_sha256": _validated_sha256(search_text_sha256),
        }
        return canonical_json_bytes(identity)
    except (
        CanonicalJSONError,
        KnowledgeContractValidationError,
        TypeError,
        ValidationError,
        ValueError,
    ):
        raise KnowledgeContractValidationError("Chunk identity is invalid.") from None


def compute_chunk_uid(
    *,
    chunk_kind: object,
    revision_uid: object,
    search_text_sha256: object,
    structural_path: object,
) -> str:
    return hashlib.sha256(
        canonical_chunk_identity(
            chunk_kind=chunk_kind,
            revision_uid=revision_uid,
            search_text_sha256=search_text_sha256,
            structural_path=structural_path,
        )
    ).hexdigest()


def canonical_chunk_set_identity(
    *,
    revision_uid: object,
    chunk_uids: object,
) -> bytes:
    """Hash caller-supplied ordinal order; an empty final chunk set is invalid."""

    try:
        if (
            type(chunk_uids) is not tuple
            or not chunk_uids
            or len(chunk_uids) > MAX_PARSED_BLOCKS
        ):
            raise KnowledgeContractValidationError("Chunk set is invalid.")
        validated_uids = tuple(_validated_sha256(item) for item in chunk_uids)
        if len(validated_uids) != len(set(validated_uids)):
            raise KnowledgeContractValidationError("Chunk set contains a duplicate.")
        identity = {
            "schema_version": "knowledge-chunk-set/1.0",
            "revision_uid": _validated_uuid7(revision_uid),
            "chunk_uids": list(validated_uids),
        }
        return canonical_json_bytes(identity)
    except (CanonicalJSONError, KnowledgeContractValidationError, TypeError, ValueError):
        raise KnowledgeContractValidationError("Chunk set identity is invalid.") from None


def compute_chunk_set_hash(
    *,
    revision_uid: object,
    chunk_uids: object,
) -> str:
    return hashlib.sha256(
        canonical_chunk_set_identity(
            revision_uid=revision_uid,
            chunk_uids=chunk_uids,
        )
    ).hexdigest()


def canonical_ingestion_request_identity(
    *,
    project_uid: object,
    source_uid: object,
    artifact_uid_or_null: object,
    raw_content_sha256: object,
    raw_size_bytes: object,
    processing_profile_sha256: object,
    title: object,
) -> bytes:
    """Return exact bytes for the upload/reparse request fingerprint."""

    try:
        if type(raw_size_bytes) is not int or not 0 <= raw_size_bytes <= MAX_RAW_CONTENT_BYTES:
            raise KnowledgeContractValidationError("Raw size is invalid.")
        identity = {
            "schema_version": "knowledge-ingestion-request/1.0",
            "project_uid": _validated_uuid7(project_uid),
            "source_uid": _validated_uuid7(source_uid),
            "artifact_uid_or_null": (
                None
                if artifact_uid_or_null is None
                else _validated_uuid7(artifact_uid_or_null)
            ),
            "raw_content_sha256": _validated_sha256(raw_content_sha256),
            "raw_size_bytes": raw_size_bytes,
            "processing_profile_sha256": _validated_sha256(
                processing_profile_sha256
            ),
            "title": canonicalize_title(title),
        }
        return canonical_json_bytes(identity)
    except (CanonicalJSONError, KnowledgeContractValidationError, TypeError, ValueError):
        raise KnowledgeContractValidationError(
            "Ingestion request identity is invalid."
        ) from None


def compute_ingestion_request_fingerprint(
    *,
    project_uid: object,
    source_uid: object,
    artifact_uid_or_null: object,
    raw_content_sha256: object,
    raw_size_bytes: object,
    processing_profile_sha256: object,
    title: object,
) -> str:
    return hashlib.sha256(
        canonical_ingestion_request_identity(
            project_uid=project_uid,
            source_uid=source_uid,
            artifact_uid_or_null=artifact_uid_or_null,
            raw_content_sha256=raw_content_sha256,
            raw_size_bytes=raw_size_bytes,
            processing_profile_sha256=processing_profile_sha256,
            title=title,
        )
    ).hexdigest()


__all__ = [
    "ACLEffect",
    "ACLMode",
    "ACLPrincipalRule",
    "ACLPrincipalType",
    "ACLSnapshot",
    "ArtifactKind",
    "ArtifactStatus",
    "BLOCK_ID_PATTERN",
    "BlockAttributes",
    "CONTENT_TYPE_PATTERN",
    "CELL_REFERENCE_PATTERN",
    "CanonicalJSONError",
    "ChunkKind",
    "ClosedCode",
    "DocumentAttributes",
    "IngestionCheckpoint",
    "IngestionJobStatus",
    "IngestionJobType",
    "IngestionStage",
    "IngestionStats",
    "KnowledgeContractValidationError",
    "LANGUAGE_PATTERN",
    "Locator",
    "MAX_ACL_ENTRIES",
    "MAX_ATTRIBUTES_JSON_BYTES",
    "MAX_CANONICAL_JSON_BYTES",
    "MAX_LOCATOR_JSON_BYTES",
    "MAX_PARSED_BLOCKS",
    "MAX_PARSED_BLOCK_TEXT_BYTES",
    "MAX_PARSED_TEXT_BYTES",
    "MAX_RAW_CONTENT_BYTES",
    "MAX_STRUCTURAL_PATH_BYTES",
    "MAX_STRUCTURAL_SEGMENTS",
    "MAX_TITLE_BYTES",
    "ParsedBlock",
    "ParsedBlockKind",
    "ParsedDocument",
    "ParserDiagnosticsCounts",
    "ProcessingProfile",
    "RevisionStatus",
    "SAFE_VERSION_PATTERN",
    "SHA256_PATTERN",
    "SourceStatus",
    "SourceType",
    "StructuralPathSegment",
    "StructuralSegmentType",
    "canonical_chunk_identity",
    "canonical_chunk_set_identity",
    "canonical_ingestion_request_identity",
    "canonical_json_bytes",
    "canonical_revision_identity",
    "canonical_sha256",
    "canonical_structural_path",
    "canonicalize_title",
    "compute_chunk_set_hash",
    "compute_chunk_uid",
    "compute_ingestion_request_fingerprint",
    "compute_revision_identity_hash",
    "validate_structural_path",
]
