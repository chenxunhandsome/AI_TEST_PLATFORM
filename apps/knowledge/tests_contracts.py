from __future__ import annotations

import ast
import hashlib
import math
import uuid
from decimal import Decimal
from enum import Enum
from pathlib import Path
from unittest import TestCase, mock

from pydantic import ValidationError

from apps.knowledge import contracts as contracts_module
from apps.knowledge.contracts import (
    ACLMode,
    ACLPrincipalRule,
    ACLPrincipalType,
    ACLSnapshot,
    ACLEffect,
    ArtifactKind,
    ArtifactStatus,
    BlockAttributes,
    CanonicalJSONError,
    ChunkKind,
    DocumentAttributes,
    IngestionCheckpoint,
    IngestionJobStatus,
    IngestionJobType,
    IngestionStage,
    IngestionStats,
    KnowledgeContractValidationError,
    Locator,
    MAX_CANONICAL_JSON_BYTES,
    ParsedBlock,
    ParsedBlockKind,
    ParsedDocument,
    ParserDiagnosticsCounts,
    ProcessingProfile,
    RevisionStatus,
    SourceStatus,
    SourceType,
    StructuralPathSegment,
    canonical_chunk_identity,
    canonical_chunk_set_identity,
    canonical_ingestion_request_identity,
    canonical_json_bytes,
    canonical_revision_identity,
    canonical_sha256,
    canonical_structural_path,
    canonicalize_title,
    compute_chunk_set_hash,
    compute_chunk_uid,
    compute_ingestion_request_fingerprint,
    compute_revision_identity_hash,
)


PROJECT_UID = "01890f9e-4c7b-7cc2-98c4-dc0c0c07398f"
SOURCE_UID = "01890f9e-4c7c-7cc2-98c4-dc0c0c07398f"
ARTIFACT_UID = "01890f9e-4c7d-7cc2-98c4-dc0c0c07398f"
REVISION_UID = "01890f9e-4c7e-7cc2-98c4-dc0c0c07398f"
MANIFEST_UID = "01890f9e-4c7f-7cc2-98c4-dc0c0c07398f"

PROFILE_GOLDEN_BYTES = (
    b'{"chunker_version":"hierarchical-chunker/1.0",'
    b'"dlp_policy_version":"knowledge-dlp-policy/1.0",'
    b'"mime_policy_version":"knowledge-mime-policy/1.0",'
    b'"normalizer_version":"knowledge-normalizer/1.0",'
    b'"ocr_capability_version":null,'
    b'"parser_registry_version":"knowledge-parser-registry/1.0",'
    b'"parser_route_policy_version":"knowledge-parser-route/1.0",'
    b'"schema_version":"knowledge-processing-profile/1.0",'
    b'"security_policy_version":"knowledge-security-policy/1.0",'
    b'"tokenizer_name":"cl100k_base",'
    b'"tokenizer_version":"0.7.0"}'
)
PROFILE_GOLDEN_HASH = "94117404ebb41e8b72b60815b22b0a31f630e09bc962beb0d000c6c244359d7b"

ACL_GOLDEN_BYTES = (
    b'{"entries":[{"effect":"allow",'
    b'"principal_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
    b'"principal_type":"group"},{"effect":"deny",'
    b'"principal_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",'
    b'"principal_type":"user"}],"mode":"restricted",'
    b'"schema_version":"knowledge-acl-snapshot/1.0"}'
)
ACL_GOLDEN_HASH = "dc1795815f2b6cc85088c5f2946a21389d82150f0ba88ee13b08d4c1338ba0ca"

LOCATOR_GOLDEN_BYTES = (
    b'{"block":"heading-0001","cell":null,"comment":null,"page":7,'
    b'"paragraph":null,"row":null,"schema_version":"knowledge-locator/1.0",'
    b'"section":null,"sheet":null,"table":null}'
)
LOCATOR_GOLDEN_HASH = "9782c6db166b5631b4794274c72a775c899936b22ffdf45c9709b45663590849"

REVISION_GOLDEN_BYTES = (
    b'{"processing_profile_sha256":"1111111111111111111111111111111111111111111111111111111111111111",'
    b'"raw_content_sha256":"0000000000000000000000000000000000000000000000000000000000000000",'
    b'"schema_version":"knowledge-revision-id/1.0"}'
)
REVISION_GOLDEN_HASH = "3d71d5b742cd28b1916b787ec43d658f9f8f73caec0ad1dfae85a68856d2ab6f"

STRUCTURAL_PATH_GOLDEN = "/section:0:Caf\u00e9~1A~0B/table_row:2:R~11"
CHUNK_GOLDEN_BYTES = (
    b'{"chunk_kind":"leaf","revision_uid":"01890f9e-4c7e-7cc2-98c4-dc0c0c07398f",'
    b'"schema_version":"knowledge-chunk-id/1.0",'
    b'"search_text_sha256":"2222222222222222222222222222222222222222222222222222222222222222",'
    b'"structural_path":"/section:0:Caf\xc3\xa9~1A~0B/table_row:2:R~11"}'
)
CHUNK_GOLDEN_HASH = "281d3412a8b92d43eda26a8b83d9e389a525c536909dee750578dba0c03e3d7c"

CHUNK_SET_GOLDEN_BYTES = (
    b'{"chunk_uids":["3333333333333333333333333333333333333333333333333333333333333333",'
    b'"4444444444444444444444444444444444444444444444444444444444444444"],'
    b'"revision_uid":"01890f9e-4c7e-7cc2-98c4-dc0c0c07398f",'
    b'"schema_version":"knowledge-chunk-set/1.0"}'
)
CHUNK_SET_GOLDEN_HASH = "b49e07e25d86df42d52e409b4cdcc4ce38850ec553e4936be64e200e12f5c76a"

REQUEST_GOLDEN_BYTES = (
    b'{"artifact_uid_or_null":"01890f9e-4c7d-7cc2-98c4-dc0c0c07398f",'
    b'"processing_profile_sha256":"1111111111111111111111111111111111111111111111111111111111111111",'
    b'"project_uid":"01890f9e-4c7b-7cc2-98c4-dc0c0c07398f",'
    b'"raw_content_sha256":"0000000000000000000000000000000000000000000000000000000000000000",'
    b'"raw_size_bytes":4096,"schema_version":"knowledge-ingestion-request/1.0",'
    b'"source_uid":"01890f9e-4c7c-7cc2-98c4-dc0c0c07398f","title":"Caf\xc3\xa9 Run"}'
)
REQUEST_GOLDEN_HASH = "0cc6920fda3ce0b9b56bee2677c20ae87ed876d484180c35926c17c6fbd761a9"

CHECKPOINT_GOLDEN_BYTES = (
    b'{"batch_count":10,"batch_offset":20,"expected_version":3,'
    b'"manifest_sha256":"5555555555555555555555555555555555555555555555555555555555555555",'
    b'"manifest_uid":"01890f9e-4c7f-7cc2-98c4-dc0c0c07398f",'
    b'"schema_version":"knowledge-ingestion-checkpoint/1.0","stage":"chunked"}'
)
CHECKPOINT_GOLDEN_HASH = "09c28b43a0cdeb1e03abec0de277a8b254d64cb1a780113f3f755d224d1f1780"

STATS_GOLDEN_BYTES = (
    b'{"batches_committed":2,"blocks_parsed":12,"bytes_received":4096,'
    b'"bytes_stored":4096,"chunks_emitted":10,"pages_processed":3,'
    b'"retries":1,"schema_version":"knowledge-ingestion-stats/1.0","warnings":0}'
)
STATS_GOLDEN_HASH = "6102278cec0b6d9bf41002946b1107b6e74c878ae47ce2b76c370a373879ad9e"


def processing_profile_kwargs() -> dict[str, object]:
    return {
        "security_policy_version": "knowledge-security-policy/1.0",
        "mime_policy_version": "knowledge-mime-policy/1.0",
        "parser_registry_version": "knowledge-parser-registry/1.0",
        "parser_route_policy_version": "knowledge-parser-route/1.0",
        "tokenizer_version": "0.7.0",
        "dlp_policy_version": "knowledge-dlp-policy/1.0",
    }


def restricted_acl() -> ACLSnapshot:
    return ACLSnapshot(
        mode="restricted",
        entries=(
            ACLPrincipalRule(
                principal_type="group",
                principal_sha256="a" * 64,
                effect="allow",
            ),
            ACLPrincipalRule(
                principal_type="user",
                principal_sha256="b" * 64,
                effect="deny",
            ),
        ),
    )


def page_locator(*, page: int = 1, block: str = "block-0001") -> Locator:
    return Locator(page=page, block=block)


def heading_block(*, child_refs: tuple[str, ...] = ("paragraph-0001",)) -> ParsedBlock:
    return ParsedBlock(
        block_id="heading-0001",
        block_kind="heading",
        structural_path="/heading:0:Overview",
        text="Overview",
        locator=page_locator(block="heading-0001"),
        attributes=BlockAttributes(heading_level=1),
        derived=False,
        child_refs=child_refs,
    )


def paragraph_block(*, text: str = "Body") -> ParsedBlock:
    return ParsedBlock(
        block_id="paragraph-0001",
        block_kind="paragraph",
        structural_path="/heading:0:Overview/paragraph:0:body",
        text=text,
        locator=page_locator(block="paragraph-0001"),
        attributes=BlockAttributes(),
        derived=False,
        child_refs=(),
    )


def parsed_document(*, blocks: tuple[ParsedBlock, ...] | None = None) -> ParsedDocument:
    return ParsedDocument(
        detected_mime="application/pdf",
        title="Overview",
        language="en",
        attributes=DocumentAttributes(page_count=1, source_block_count=2),
        diagnostics=ParserDiagnosticsCounts(),
        blocks=blocks if blocks is not None else (heading_block(), paragraph_block()),
    )


class _StringSubclass(str):
    pass


class _IntegerSubclass(int):
    pass


class _ListSubclass(list):
    pass


class _DictSubclass(dict):
    pass


class _ForeignStringEnum(str, Enum):
    UPLOAD = "upload"


class ClosedSetContractTests(TestCase):
    def test_all_wp_201_closed_sets_match_dec_018_exactly(self):
        expected = {
            SourceType: ("upload", "confluence", "jira", "mcp"),
            SourceStatus: ("draft", "active", "disabled", "tombstoned"),
            ArtifactKind: (
                "document",
                "page",
                "issue",
                "test_case",
                "test_plan",
                "defect",
                "attachment",
                "comment",
                "image",
                "structured_data",
                "other",
            ),
            ArtifactStatus: ("active", "tombstoned"),
            ACLMode: ("project", "source_acl", "restricted"),
            RevisionStatus: (
                "pending_security",
                "quarantined",
                "processing",
                "chunks_ready",
                "indexing",
                "ready",
                "degraded",
                "failed",
                "tombstoned",
            ),
            ChunkKind: (
                "leaf",
                "parent_summary",
                "table_row",
                "comment",
                "image_caption",
                "code_block",
            ),
            IngestionJobType: (
                "upload",
                "reparse",
                "full_sync",
                "incremental_sync",
                "reconcile",
            ),
            IngestionJobStatus: (
                "queued",
                "running",
                "retry_wait",
                "pause_requested",
                "paused",
                "cancel_requested",
                "cancelled",
                "succeeded",
                "failed",
                "dead_letter",
            ),
            IngestionStage: (
                "received",
                "quarantined",
                "security_validated",
                "raw_stored",
                "parsed",
                "chunked",
                "committed",
                "projection_enqueued",
                "completed",
            ),
        }
        for enum_type, values in expected.items():
            with self.subTest(enum_type=enum_type.__name__):
                self.assertEqual(tuple(item.value for item in enum_type), values)

    def test_closed_parser_accepts_only_exact_member_or_plain_exact_string(self):
        self.assertIs(SourceType.parse(SourceType.UPLOAD), SourceType.UPLOAD)
        self.assertIs(SourceType.parse("upload"), SourceType.UPLOAD)

        rejected = (
            "",
            "UPLOAD",
            " upload",
            "upload ",
            "unknown",
            _StringSubclass("upload"),
            _ForeignStringEnum.UPLOAD,
            True,
            1,
            None,
        )
        for value in rejected:
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(KnowledgeContractValidationError):
                    SourceType.parse(value)


class CanonicalJSONContractTests(TestCase):
    def test_exact_unicode_utf8_key_order_and_compact_vector(self):
        value = {"z": [True, None, 1], "a": "\u00e9"}
        expected = b'{"a":"\xc3\xa9","z":[true,null,1]}'

        self.assertEqual(canonical_json_bytes(value), expected)
        self.assertEqual(canonical_sha256(value), hashlib.sha256(expected).hexdigest())

    def test_unicode_object_keys_sort_by_code_point(self):
        self.assertEqual(
            canonical_json_bytes({"\u00e9": 3, "a": 2, "A": 1}),
            b'{"A":1,"a":2,"\xc3\xa9":3}',
        )

    def test_exact_database_json_size_boundary(self):
        at_limit = {"x": "a" * (MAX_CANONICAL_JSON_BYTES - 8)}
        over_limit = {"x": "a" * (MAX_CANONICAL_JSON_BYTES - 7)}

        self.assertEqual(len(canonical_json_bytes(at_limit)), MAX_CANONICAL_JSON_BYTES)
        with self.assertRaises(CanonicalJSONError):
            canonical_json_bytes(over_limit)

    def test_non_domain_values_and_all_floats_fail_closed(self):
        circular: list[object] = []
        circular.append(circular)
        rejected = (
            0.0,
            1.25,
            math.nan,
            math.inf,
            -math.inf,
            b"bytes",
            (1,),
            {1},
            uuid.UUID(PROJECT_UID),
            Decimal("1.0"),
            _StringSubclass("text"),
            _IntegerSubclass(1),
            _ListSubclass([1]),
            _DictSubclass({"a": 1}),
            {1: "value"},
            {"": "value"},
            {"text": "\ud800"},
            circular,
        )
        for value in rejected:
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(CanonicalJSONError):
                    canonical_json_bytes(value)

    def test_canonical_errors_do_not_echo_input(self):
        marker = "must-not-be-reflected-4f652c"
        with self.assertRaises(CanonicalJSONError) as caught:
            canonical_json_bytes({"": marker})
        self.assertNotIn(marker, str(caught.exception))


class ProcessingProfileAndSafeValueTests(TestCase):
    def test_processing_profile_exact_bytes_hash_and_fixed_capabilities(self):
        profile = ProcessingProfile(**processing_profile_kwargs())

        self.assertEqual(profile.schema_version, "knowledge-processing-profile/1.0")
        self.assertEqual(profile.normalizer_version, "knowledge-normalizer/1.0")
        self.assertEqual(profile.chunker_version, "hierarchical-chunker/1.0")
        self.assertEqual(profile.tokenizer_name, "cl100k_base")
        self.assertIsNone(profile.ocr_capability_version)
        self.assertEqual(profile.canonical_bytes(), PROFILE_GOLDEN_BYTES)
        self.assertEqual(profile.canonical_hash, PROFILE_GOLDEN_HASH)
        with self.assertRaises(ValidationError):
            profile.tokenizer_name = "other"

    def test_processing_profile_rejects_extra_subclass_and_unpinned_values(self):
        invalid = (
            {**processing_profile_kwargs(), "unknown": "value"},
            {**processing_profile_kwargs(), "tokenizer_name": "other"},
            {**processing_profile_kwargs(), "normalizer_version": "knowledge-normalizer/2.0"},
            {**processing_profile_kwargs(), "security_policy_version": " version"},
            {**processing_profile_kwargs(), "tokenizer_version": _StringSubclass("0.7.0")},
        )
        for values in invalid:
            with self.subTest(fields=tuple(sorted(values))):
                with self.assertRaises(ValidationError):
                    ProcessingProfile(**values)

    def test_acl_snapshot_is_ordered_hashed_principal_only_and_deeply_frozen(self):
        snapshot = restricted_acl()

        self.assertEqual(snapshot.canonical_bytes(), ACL_GOLDEN_BYTES)
        self.assertEqual(snapshot.canonical_hash, ACL_GOLDEN_HASH)
        self.assertEqual(snapshot.entries[0].principal_type, ACLPrincipalType.GROUP)
        self.assertNotIn("principal_id", snapshot.model_dump(mode="json"))
        with self.assertRaises(ValidationError):
            snapshot.mode = ACLMode.PROJECT
        with self.assertRaises(ValidationError):
            snapshot.entries[0].effect = ACLEffect.DENY

    def test_acl_semantics_reject_ambiguous_or_unsafe_shapes(self):
        group = ACLPrincipalRule(
            principal_type="group",
            principal_sha256="a" * 64,
            effect="allow",
        )
        user = ACLPrincipalRule(
            principal_type="user",
            principal_sha256="b" * 64,
            effect="deny",
        )
        invalid = (
            {"mode": "project", "entries": (group,)},
            {"mode": "restricted", "entries": ()},
            {"mode": "restricted", "entries": (user, group)},
            {"mode": "restricted", "entries": (group, group)},
            {"mode": "restricted", "entries": [group]},
            {"mode": "restricted", "entries": (group,), "principal": "raw"},
        )
        for values in invalid:
            with self.subTest(fields=tuple(sorted(values))):
                with self.assertRaises(ValidationError):
                    ACLSnapshot(**values)

    def test_locator_exact_vector_and_closed_location_fields(self):
        locator = Locator(page=7, block="heading-0001")

        self.assertEqual(locator.canonical_bytes(), LOCATOR_GOLDEN_BYTES)
        self.assertEqual(locator.canonical_hash, LOCATOR_GOLDEN_HASH)
        with self.assertRaises(ValidationError):
            Locator()
        with self.assertRaises(ValidationError):
            Locator(page=True)
        with self.assertRaises(ValidationError):
            Locator(page=1, storage_key="projects/hidden")
        with self.assertRaises(ValidationError):
            Locator(page=1, url="https://example.invalid/?x=y")

    def test_checkpoint_and_stats_are_reference_or_count_only_exact_vectors(self):
        checkpoint = IngestionCheckpoint(
            stage="chunked",
            manifest_uid=MANIFEST_UID,
            manifest_sha256="5" * 64,
            batch_offset=20,
            batch_count=10,
            expected_version=3,
        )
        stats = IngestionStats(
            bytes_received=4096,
            bytes_stored=4096,
            pages_processed=3,
            blocks_parsed=12,
            chunks_emitted=10,
            batches_committed=2,
            retries=1,
            warnings=0,
        )

        self.assertEqual(checkpoint.canonical_bytes(), CHECKPOINT_GOLDEN_BYTES)
        self.assertEqual(checkpoint.canonical_hash, CHECKPOINT_GOLDEN_HASH)
        self.assertEqual(stats.canonical_bytes(), STATS_GOLDEN_BYTES)
        self.assertEqual(stats.canonical_hash, STATS_GOLDEN_HASH)

        with self.assertRaises(ValidationError):
            IngestionCheckpoint(stage="parsed", manifest_uid=MANIFEST_UID)
        with self.assertRaises(ValidationError):
            IngestionCheckpoint(stage="parsed", request_body="secret")
        with self.assertRaises(ValidationError):
            IngestionCheckpoint(stage="parsed", storage_key="projects/hidden")
        with self.assertRaises(ValidationError):
            IngestionStats(bytes_received=True)
        with self.assertRaises(ValidationError):
            IngestionStats(raw_error="unsafe")


class StructuralPathAndParsedDocumentTests(TestCase):
    def test_structural_path_nfc_typed_ordinal_and_rfc6901_vector(self):
        segments = (
            StructuralPathSegment(
                segment_type="section",
                source_ordinal=0,
                value="Cafe\u0301/A~B",
            ),
            StructuralPathSegment(
                segment_type="table_row",
                source_ordinal=2,
                value="R/1",
            ),
        )

        self.assertEqual(segments[0].value, "Caf\u00e9/A~B")
        self.assertEqual(canonical_structural_path(segments), STRUCTURAL_PATH_GOLDEN)

    def test_structural_path_rejects_empty_controls_subclasses_and_noncanonical_wire(self):
        invalid_segment_values = (
            "",
            "line\nfeed",
            "zero\x00byte",
            _StringSubclass("name"),
        )
        for value in invalid_segment_values:
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises((ValidationError, KnowledgeContractValidationError)):
                    StructuralPathSegment(segment_type="section", source_ordinal=0, value=value)

        with self.assertRaises(KnowledgeContractValidationError):
            canonical_structural_path([])  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            ParsedBlock(
                block_id="bad-path",
                block_kind="paragraph",
                structural_path="/paragraph:00:body",
                text="body",
                locator=page_locator(block="bad-path"),
                attributes=BlockAttributes(),
                derived=False,
                child_refs=(),
            )

    def test_parsed_document_is_strict_ordered_frozen_and_round_trippable(self):
        document = parsed_document()

        self.assertEqual(document.schema_version, "parsed-document/1.0")
        self.assertEqual(
            tuple(block.block_id for block in document.blocks),
            ("heading-0001", "paragraph-0001"),
        )
        self.assertEqual(document.blocks[0].child_refs, ("paragraph-0001",))
        self.assertEqual(document.total_text_bytes, len("OverviewBody".encode("utf-8")))
        self.assertEqual(document.model_dump(mode="json")["blocks"][0]["block_kind"], "heading")
        with self.assertRaises(ValidationError):
            document.title = "changed"
        with self.assertRaises(ValidationError):
            document.blocks[0].text = "changed"

    def test_parsed_document_rejects_duplicate_unknown_backward_and_extra_refs(self):
        duplicate_id = paragraph_block()
        duplicate_id = duplicate_id.model_copy(update={"block_id": "heading-0001"})
        duplicate_path = paragraph_block().model_copy(
            update={"structural_path": "/heading:0:Overview"}
        )
        invalid_blocks = (
            (heading_block(), duplicate_id),
            (heading_block(), duplicate_path),
            (heading_block(child_refs=("missing",)), paragraph_block()),
            (
                heading_block(child_refs=()),
                paragraph_block().model_copy(update={"child_refs": ("heading-0001",)}),
            ),
        )
        for blocks in invalid_blocks:
            with self.subTest(ids=tuple(block.block_id for block in blocks)):
                with self.assertRaises(ValidationError):
                    parsed_document(blocks=blocks)

        with self.assertRaises(ValidationError):
            ParsedBlock(
                block_id="paragraph-extra",
                block_kind="paragraph",
                structural_path="/paragraph:0:extra",
                text="body",
                locator=page_locator(block="paragraph-extra"),
                attributes=BlockAttributes(),
                derived=False,
                child_refs=(),
                raw_exception="unsafe",
            )

    def test_parsed_document_enforces_block_count_single_block_and_total_text_limits(self):
        oversized_text = "x" * (contracts_module.MAX_PARSED_BLOCK_TEXT_BYTES + 1)
        with self.assertRaises(ValidationError):
            paragraph_block(text=oversized_text)

        with mock.patch.object(contracts_module, "MAX_PARSED_BLOCKS", 1):
            with self.assertRaises(ValidationError):
                parsed_document()

        with mock.patch.object(contracts_module, "MAX_PARSED_TEXT_BYTES", 10):
            with self.assertRaises(ValidationError):
                parsed_document()

        with self.assertRaises(ValidationError):
            paragraph_block(text="\ud800")

    def test_image_caption_must_be_marked_derived(self):
        values = {
            "block_id": "image-caption-0001",
            "block_kind": "image_caption",
            "structural_path": "/image:0:figure/image_caption:0:caption",
            "text": "Figure",
            "locator": page_locator(block="image-caption-0001"),
            "attributes": BlockAttributes(),
            "derived": False,
            "child_refs": (),
        }
        with self.assertRaises(ValidationError):
            ParsedBlock(**values)
        values["derived"] = True
        self.assertTrue(ParsedBlock(**values).derived)


class IdentityGoldenVectorTests(TestCase):
    def test_revision_identity_exact_bytes_hash_and_change_sensitivity(self):
        canonical = canonical_revision_identity(
            raw_content_sha256="0" * 64,
            processing_profile_sha256="1" * 64,
        )

        self.assertEqual(canonical, REVISION_GOLDEN_BYTES)
        self.assertEqual(
            compute_revision_identity_hash(
                raw_content_sha256="0" * 64,
                processing_profile_sha256="1" * 64,
            ),
            REVISION_GOLDEN_HASH,
        )
        self.assertNotEqual(
            compute_revision_identity_hash(
                raw_content_sha256="0" * 64,
                processing_profile_sha256="2" * 64,
            ),
            REVISION_GOLDEN_HASH,
        )

    def test_chunk_identity_exact_bytes_hash_and_path_change_sensitivity(self):
        canonical = canonical_chunk_identity(
            chunk_kind="leaf",
            revision_uid=REVISION_UID,
            search_text_sha256="2" * 64,
            structural_path=STRUCTURAL_PATH_GOLDEN,
        )

        self.assertEqual(canonical, CHUNK_GOLDEN_BYTES)
        self.assertEqual(
            compute_chunk_uid(
                chunk_kind="leaf",
                revision_uid=REVISION_UID,
                search_text_sha256="2" * 64,
                structural_path=STRUCTURAL_PATH_GOLDEN,
            ),
            CHUNK_GOLDEN_HASH,
        )
        self.assertNotEqual(
            compute_chunk_uid(
                chunk_kind="leaf",
                revision_uid=REVISION_UID,
                search_text_sha256="2" * 64,
                structural_path="/section:1:Caf\u00e9~1A~0B/table_row:2:R~11",
            ),
            CHUNK_GOLDEN_HASH,
        )

    def test_chunk_set_preserves_caller_ordinal_order_and_rejects_empty_or_list(self):
        chunk_uids = ("3" * 64, "4" * 64)
        canonical = canonical_chunk_set_identity(
            revision_uid=REVISION_UID,
            chunk_uids=chunk_uids,
        )

        self.assertEqual(canonical, CHUNK_SET_GOLDEN_BYTES)
        self.assertEqual(
            compute_chunk_set_hash(revision_uid=REVISION_UID, chunk_uids=chunk_uids),
            CHUNK_SET_GOLDEN_HASH,
        )
        self.assertNotEqual(
            compute_chunk_set_hash(
                revision_uid=REVISION_UID,
                chunk_uids=tuple(reversed(chunk_uids)),
            ),
            CHUNK_SET_GOLDEN_HASH,
        )
        with self.assertRaises(KnowledgeContractValidationError):
            canonical_chunk_set_identity(revision_uid=REVISION_UID, chunk_uids=())
        with self.assertRaises(KnowledgeContractValidationError):
            canonical_chunk_set_identity(
                revision_uid=REVISION_UID,
                chunk_uids=list(chunk_uids),  # type: ignore[arg-type]
            )

    def test_ingestion_request_fingerprint_exact_schema_title_and_hash(self):
        values = {
            "project_uid": PROJECT_UID,
            "source_uid": SOURCE_UID,
            "artifact_uid_or_null": ARTIFACT_UID,
            "raw_content_sha256": "0" * 64,
            "raw_size_bytes": 4096,
            "processing_profile_sha256": "1" * 64,
            "title": "  Cafe\u0301\tRun  ",
        }

        self.assertEqual(canonicalize_title(values["title"]), "Caf\u00e9 Run")
        self.assertEqual(canonical_ingestion_request_identity(**values), REQUEST_GOLDEN_BYTES)
        self.assertEqual(
            compute_ingestion_request_fingerprint(**values),
            REQUEST_GOLDEN_HASH,
        )
        self.assertNotEqual(
            compute_ingestion_request_fingerprint(**{**values, "raw_size_bytes": 4097}),
            REQUEST_GOLDEN_HASH,
        )

    def test_identity_helpers_reject_noncanonical_or_subclass_inputs_without_echo(self):
        invalid_calls = (
            lambda: canonical_revision_identity(
                raw_content_sha256="A" * 64,
                processing_profile_sha256="1" * 64,
            ),
            lambda: canonical_chunk_identity(
                chunk_kind=_StringSubclass("leaf"),
                revision_uid=REVISION_UID,
                search_text_sha256="2" * 64,
                structural_path=STRUCTURAL_PATH_GOLDEN,
            ),
            lambda: canonical_chunk_identity(
                chunk_kind="leaf",
                revision_uid=uuid.UUID(REVISION_UID),
                search_text_sha256="2" * 64,
                structural_path=STRUCTURAL_PATH_GOLDEN,
            ),
            lambda: canonical_ingestion_request_identity(
                project_uid=PROJECT_UID,
                source_uid=SOURCE_UID,
                artifact_uid_or_null=None,
                raw_content_sha256="0" * 64,
                raw_size_bytes=True,
                processing_profile_sha256="1" * 64,
                title="safe",
            ),
        )
        for call in invalid_calls:
            with self.subTest(call=call):
                with self.assertRaises(KnowledgeContractValidationError):
                    call()

        marker = "must-not-be-reflected-5652d0"
        with self.assertRaises(KnowledgeContractValidationError) as caught:
            canonical_ingestion_request_identity(
                project_uid=PROJECT_UID,
                source_uid=SOURCE_UID,
                artifact_uid_or_null=None,
                raw_content_sha256="0" * 64,
                raw_size_bytes=1,
                processing_profile_sha256="1" * 64,
                title=marker + "\x00",
            )
        self.assertNotIn(marker, str(caught.exception))


class PureModuleBoundaryTests(TestCase):
    def test_contract_module_imports_no_framework_io_parser_network_or_logging_code(self):
        source_path = Path(contracts_module.__file__).resolve()
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported_roots: set[str] = set()
        imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".", 1)[0])
                    imported_names.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])
                imported_names.add(node.module)

        self.assertTrue(
            imported_roots.isdisjoint(
                {
                    "anthropic",
                    "celery",
                    "django",
                    "docling",
                    "httpx",
                    "logging",
                    "openai",
                    "requests",
                    "socket",
                    "urllib",
                }
            ),
            imported_roots,
        )
        self.assertFalse(any(name.startswith("apps.knowledge.artifacts.storage") for name in imported_names))
        self.assertFalse(any(name.startswith("apps.knowledge.parsing") for name in imported_names))

    def test_contract_classes_are_pydantic_values_not_django_models(self):
        for contract in (
            ProcessingProfile,
            ACLPrincipalRule,
            ACLSnapshot,
            Locator,
            IngestionCheckpoint,
            IngestionStats,
            StructuralPathSegment,
            BlockAttributes,
            ParsedBlock,
            ParsedDocument,
        ):
            with self.subTest(contract=contract.__name__):
                self.assertFalse(any(base.__module__.startswith("django.db") for base in contract.__mro__))


if __name__ == "__main__":
    import unittest

    unittest.main()
