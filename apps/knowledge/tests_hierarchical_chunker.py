"""WP-201 action 8 deterministic hierarchical chunking coverage."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import os
import tempfile
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.knowledge.chunking import hierarchical as hierarchical_module
from apps.knowledge.chunking.hierarchical import (
    ChunkDraft,
    ChunkTextPolicyBinding,
    ChunkingError,
    ChunkingFailureKind,
    ChunkingResult,
    HierarchicalChunker,
    HierarchicalChunkerConfig,
    IdentityChunkTextPolicy,
    TiktokenTokenizer,
    TokenizerBinding,
)
from apps.knowledge.contracts import (
    BlockAttributes,
    DocumentAttributes,
    Locator,
    ParsedBlock,
    ParsedDocument,
    ParserDiagnosticsCounts,
    ProcessingProfile,
    canonical_json_bytes,
    compute_chunk_set_hash,
    compute_chunk_uid,
)


REVISION_UID = "01890f9e-4c7e-7cc2-98c4-dc0c0c07398f"
TOKENIZER_VERSION = "0.12.0"
FIXTURE_PATH = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "wp201_hierarchical_chunker_v1.json"
)


class ReplacingTextPolicy:
    def __init__(self, *, error: Exception | None = None, expand: bool = False) -> None:
        self.error = error
        self.expand = expand
        self.calls: list[tuple[str, bool]] = []

    def transform(self, text: str, *, derived: bool) -> str:
        self.calls.append((text, derived))
        if self.error is not None:
            raise self.error
        if self.expand:
            return text + (" expanded" * 2_000)
        return text.replace("sensitive", "[redacted]")


def paragraph(
    block_id: str,
    text: str,
    *,
    path: str | None = None,
    paragraph_ordinal: int = 0,
    test_step_number: int | None = None,
) -> ParsedBlock:
    return ParsedBlock(
        block_id=block_id,
        block_kind="paragraph",
        structural_path=path or f"/paragraph:{paragraph_ordinal}:{block_id}",
        text=text,
        locator=Locator(paragraph=paragraph_ordinal, block=block_id),
        attributes=BlockAttributes(test_step_number=test_step_number),
        derived=False,
        child_refs=(),
    )


def document(*blocks: ParsedBlock, language: str | None = "en") -> ParsedDocument:
    return ParsedDocument(
        detected_mime="application/pdf",
        title="Chunk fixture",
        language=language,
        attributes=DocumentAttributes(source_block_count=len(blocks)),
        diagnostics=ParserDiagnosticsCounts(
            derived_blocks=sum(1 for block in blocks if block.derived)
        ),
        blocks=tuple(blocks),
    )


class HierarchicalChunkerTests(SimpleTestCase):
    def profile(self, **overrides) -> ProcessingProfile:
        values = {
            "security_policy_version": "security/1.0",
            "mime_policy_version": "mime/1.0",
            "parser_registry_version": "parser-registry/1.0",
            "parser_route_policy_version": "parser-route/1.0",
            "tokenizer_version": TOKENIZER_VERSION,
            "dlp_policy_version": "dlp/1.0",
        }
        values.update(overrides)
        return ProcessingProfile(**values)

    def chunker(
        self,
        *,
        policy: object | None = None,
        tokenizer_version: str = TOKENIZER_VERSION,
        policy_version: str = "dlp/1.0",
    ) -> HierarchicalChunker:
        tokenizer = TiktokenTokenizer(expected_version=TOKENIZER_VERSION)
        return HierarchicalChunker(
            config=HierarchicalChunkerConfig(),
            tokenizer=TokenizerBinding(
                name="cl100k_base",
                version=tokenizer_version,
                adapter=tokenizer,
            ),
            text_policy=ChunkTextPolicyBinding(
                version=policy_version,
                adapter=policy or IdentityChunkTextPolicy(),
            ),
        )

    def test_registry_values_are_explicit_frozen_and_version_matched(self):
        chunker = self.chunker()
        with self.assertRaises((AttributeError, FrozenInstanceError, TypeError)):
            chunker.config = HierarchicalChunkerConfig()
        with self.assertRaises((AttributeError, FrozenInstanceError, TypeError)):
            chunker.config.overlap_tokens = 20
        self.assertFalse(
            any(
                isinstance(value, HierarchicalChunker)
                for value in vars(hierarchical_module).values()
            )
        )

        source = document(paragraph("p-1", "body"))
        for chunker, profile in (
            (self.chunker(tokenizer_version="0.11.0"), self.profile()),
            (self.chunker(policy_version="dlp/2.0"), self.profile()),
            (self.chunker(), self.profile(tokenizer_version="0.11.0")),
        ):
            with self.subTest(profile=profile.model_dump(mode="json")):
                with self.assertRaises(ChunkingError) as caught:
                    chunker.chunk(
                        revision_uid=REVISION_UID,
                        document=source,
                        processing_profile=profile,
                    )
                self.assertEqual(
                    caught.exception.kind,
                    ChunkingFailureKind.CAPABILITY_MISMATCH,
                )
        with self.assertRaises(Exception):
            self.profile(chunker_version="hierarchical-chunker/2.0")

    def test_missing_tokenizer_vocabulary_fails_before_implicit_fetch(self):
        with tempfile.TemporaryDirectory() as empty_cache:
            with patch.dict(
                os.environ,
                {"TIKTOKEN_CACHE_DIR": empty_cache},
                clear=False,
            ):
                with self.assertRaises(ChunkingError) as caught:
                    TiktokenTokenizer(expected_version=TOKENIZER_VERSION)
        self.assertEqual(
            caught.exception.kind,
            ChunkingFailureKind.CAPABILITY_MISMATCH,
        )

    def test_short_document_emits_one_exact_identity_leaf(self):
        source = document(paragraph("p-1", "A short governed paragraph."))
        result = self.chunker().chunk(
            revision_uid=REVISION_UID,
            document=source,
            processing_profile=self.profile(),
        )

        self.assertIsInstance(result, ChunkingResult)
        self.assertEqual(len(result.chunks), 1)
        chunk = result.chunks[0]
        self.assertIsInstance(chunk, ChunkDraft)
        self.assertEqual(chunk.ordinal, 0)
        self.assertIsNone(chunk.parent_uid)
        self.assertEqual(chunk.chunk_kind, "leaf")
        self.assertEqual(chunk.text, "A short governed paragraph.")
        self.assertEqual(chunk.source_text_hash, hashlib.sha256(chunk.text.encode()).hexdigest())
        self.assertEqual(chunk.search_text_hash, chunk.source_text_hash)
        self.assertEqual(
            chunk.uid,
            compute_chunk_uid(
                chunk_kind=chunk.chunk_kind,
                revision_uid=REVISION_UID,
                search_text_sha256=chunk.search_text_hash,
                structural_path=chunk.structural_path,
            ),
        )
        self.assertEqual(
            result.chunk_set_hash,
            compute_chunk_set_hash(
                revision_uid=REVISION_UID,
                chunk_uids=(chunk.uid,),
            ),
        )

    def test_long_section_has_parent_before_leaves_and_exact_overlap(self):
        heading = ParsedBlock(
            block_id="heading-1",
            block_kind="heading",
            structural_path="/heading:0:Rules",
            text="Rules",
            locator=Locator(page=1, block="heading-1"),
            attributes=BlockAttributes(heading_level=1),
            derived=False,
            child_refs=(),
        )
        body = paragraph(
            "p-1",
            "The service keeps deterministic evidence for every governed transition. "
            * 180,
            path="/heading:0:Rules/paragraph:0:body",
        )
        chunker = self.chunker()
        result = chunker.chunk(
            revision_uid=REVISION_UID,
            document=document(heading, body),
            processing_profile=self.profile(),
        )

        parent = result.chunks[0]
        leaves = tuple(chunk for chunk in result.chunks if chunk.chunk_kind == "leaf")
        self.assertEqual(parent.chunk_kind, "parent_summary")
        self.assertTrue(parent.derived)
        self.assertIsNone(parent.parent_uid)
        self.assertGreaterEqual(parent.token_count, 80)
        self.assertLessEqual(parent.token_count, 150)
        self.assertGreaterEqual(len(leaves), 2)
        self.assertTrue(all(chunk.parent_uid == parent.uid for chunk in leaves))
        self.assertTrue(all(chunk.ordinal > parent.ordinal for chunk in leaves))
        self.assertTrue(
            all(
                chunk.token_count <= chunker.config.target_max_tokens
                for chunk in leaves
            )
        )

        for previous, current in zip(leaves, leaves[1:]):
            overlap = current.text.split("\n\n", 1)[0]
            self.assertTrue(previous.text.endswith(overlap))
            self.assertEqual(chunker.tokenizer.count(overlap), 80)

    def test_semantic_kinds_table_header_test_step_and_locators_are_preserved(self):
        blocks = (
            ParsedBlock(
                block_id="heading-1",
                block_kind="heading",
                structural_path="/heading:0:Case",
                text="Case",
                locator=Locator(page=1, block="heading-1"),
                attributes=BlockAttributes(heading_level=1),
                derived=False,
                child_refs=(),
            ),
            ParsedBlock(
                block_id="list-1",
                block_kind="list_item",
                structural_path="/heading:0:Case/list:0:items/list_item:0:first",
                text="Nested precondition",
                locator=Locator(page=1, block="list-1"),
                attributes=BlockAttributes(list_depth=2),
                derived=False,
                child_refs=(),
            ),
            paragraph(
                "step-action",
                "Action: submit the governed request.",
                path="/heading:0:Case/paragraph:0:action",
                test_step_number=1,
            ),
            paragraph(
                "step-expected",
                "Expected: the state becomes approved.",
                path="/heading:0:Case/paragraph:1:expected",
                paragraph_ordinal=1,
                test_step_number=1,
            ),
            ParsedBlock(
                block_id="table-1",
                block_kind="table",
                structural_path="/heading:0:Case/table:0:decision",
                text="State | Allowed",
                locator=Locator(page=1, table=0, block="table-1"),
                attributes=BlockAttributes(table_header_sha256s=("a" * 64,)),
                derived=False,
                child_refs=(),
            ),
            ParsedBlock(
                block_id="row-1",
                block_kind="table_row",
                structural_path="/heading:0:Case/table:0:decision/table_row:0:draft",
                text="Draft | submit",
                locator=Locator(page=2, table=0, row=0, block="row-1"),
                attributes=BlockAttributes(table_header_sha256s=("a" * 64,)),
                derived=False,
                child_refs=(),
            ),
            ParsedBlock(
                block_id="comment-1",
                block_kind="comment",
                structural_path="/heading:0:Case/comment:0:review",
                text="Reviewer note",
                locator=Locator(comment=0, block="comment-1"),
                attributes=BlockAttributes(),
                derived=False,
                child_refs=(),
            ),
            ParsedBlock(
                block_id="code-1",
                block_kind="code",
                structural_path="/heading:0:Case/code:0:sample",
                text="if state == 'draft':\n    submit()",
                locator=Locator(page=2, block="code-1"),
                attributes=BlockAttributes(language="python"),
                derived=False,
                child_refs=(),
            ),
            ParsedBlock(
                block_id="caption-1",
                block_kind="image_caption",
                structural_path="/heading:0:Case/image:0:flow/image_caption:0:caption",
                text="Derived workflow caption",
                locator=Locator(page=2, block="caption-1"),
                attributes=BlockAttributes(),
                derived=True,
                child_refs=(),
            ),
        )
        result = self.chunker().chunk(
            revision_uid=REVISION_UID,
            document=document(*blocks),
            processing_profile=self.profile(),
        )

        kinds = tuple(chunk.chunk_kind for chunk in result.chunks)
        self.assertIn("leaf", kinds)
        self.assertIn("table_row", kinds)
        self.assertIn("comment", kinds)
        self.assertIn("code_block", kinds)
        self.assertIn("image_caption", kinds)
        step_chunks = tuple(
            chunk
            for chunk in result.chunks
            if "Action: submit" in chunk.text or "Expected: the state" in chunk.text
        )
        self.assertEqual(len(step_chunks), 1)
        table_chunk = next(chunk for chunk in result.chunks if chunk.chunk_kind == "table_row")
        self.assertIn("State | Allowed", table_chunk.text)
        self.assertIn("Draft | submit", table_chunk.text)
        self.assertEqual(table_chunk.locator.page, 2)
        image_chunk = next(
            chunk for chunk in result.chunks if chunk.chunk_kind == "image_caption"
        )
        self.assertTrue(image_chunk.derived)

    def test_text_policy_preserves_source_hash_and_changes_search_identity(self):
        policy = ReplacingTextPolicy()
        source_text = "A sensitive governed value."
        result = self.chunker(policy=policy).chunk(
            revision_uid=REVISION_UID,
            document=document(paragraph("p-1", source_text)),
            processing_profile=self.profile(),
        )
        chunk = result.chunks[0]

        self.assertEqual(chunk.text, "A [redacted] governed value.")
        self.assertEqual(
            chunk.source_text_hash,
            hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            chunk.search_text_hash,
            hashlib.sha256(chunk.text.encode("utf-8")).hexdigest(),
        )
        self.assertNotEqual(chunk.source_text_hash, chunk.search_text_hash)
        self.assertEqual(len(policy.calls), 1)

    def test_text_policy_error_and_expansion_are_sanitized_and_bounded(self):
        source = document(paragraph("p-1", "body"))
        cases = (
            (
                ReplacingTextPolicy(error=RuntimeError("private policy detail")),
                ChunkingFailureKind.TEXT_POLICY_FAILURE,
            ),
            (ReplacingTextPolicy(expand=True), ChunkingFailureKind.LIMIT_EXCEEDED),
        )
        for policy, expected_kind in cases:
            with self.subTest(kind=expected_kind.value):
                with self.assertRaises(ChunkingError) as caught:
                    self.chunker(policy=policy).chunk(
                        revision_uid=REVISION_UID,
                        document=source,
                        processing_profile=self.profile(),
                    )
                self.assertEqual(caught.exception.kind, expected_kind)
                self.assertEqual(str(caught.exception), "Hierarchical chunking failed.")
                self.assertNotIn("private policy detail", str(caught.exception))

    def test_oversized_test_step_is_not_split_to_fake_semantic_success(self):
        step = paragraph(
            "step-1",
            "Perform one indivisible governed action and verify its expected result. "
            * 500,
            test_step_number=7,
        )
        with self.assertRaises(ChunkingError) as caught:
            self.chunker().chunk(
                revision_uid=REVISION_UID,
                document=document(step),
                processing_profile=self.profile(),
            )
        self.assertEqual(caught.exception.kind, ChunkingFailureKind.LIMIT_EXCEEDED)

    def test_page_break_only_document_cannot_emit_an_empty_chunk_set(self):
        page_break = ParsedBlock(
            block_id="page-break-1",
            block_kind="page_break",
            structural_path="/page_break:0:page-1",
            text=None,
            locator=Locator(page=1, block="page-break-1"),
            attributes=BlockAttributes(),
            derived=False,
            child_refs=(),
        )
        with self.assertRaises(ChunkingError) as caught:
            self.chunker().chunk(
                revision_uid=REVISION_UID,
                document=document(page_break),
                processing_profile=self.profile(),
            )
        self.assertEqual(caught.exception.kind, ChunkingFailureKind.INVALID_INPUT)

    def test_invalid_document_and_noncanonical_revision_fail_closed(self):
        source = document(paragraph("p-1", "body"))
        invalid = ParsedDocument.model_construct(
            detected_mime="application/pdf",
            attributes=DocumentAttributes(source_block_count=0),
            diagnostics=ParserDiagnosticsCounts(),
            blocks=(),
        )
        cases = (
            (invalid, REVISION_UID),
            (source, "not-a-revision"),
        )
        for candidate, revision_uid in cases:
            with self.subTest(revision_uid=revision_uid):
                with self.assertRaises(ChunkingError) as caught:
                    self.chunker().chunk(
                        revision_uid=revision_uid,
                        document=candidate,
                        processing_profile=self.profile(),
                    )
                self.assertEqual(caught.exception.kind, ChunkingFailureKind.INVALID_INPUT)

    def test_two_runs_are_byte_exact_and_chunk_graph_is_preorder(self):
        source = document(
            paragraph(
                "p-1",
                "A deterministic state transition is replayable and evidence bound. "
                * 160,
            )
        )
        chunker = self.chunker()
        first = chunker.chunk(
            revision_uid=REVISION_UID,
            document=source,
            processing_profile=self.profile(),
        )
        second = chunker.chunk(
            revision_uid=REVISION_UID,
            document=source,
            processing_profile=self.profile(),
        )

        self.assertEqual(first, second)
        self.assertEqual(first.canonical_bytes(), second.canonical_bytes())
        self.assertEqual(
            tuple(chunk.ordinal for chunk in first.chunks),
            tuple(range(len(first.chunks))),
        )
        positions = {chunk.uid: chunk.ordinal for chunk in first.chunks}
        self.assertTrue(
            all(
                chunk.parent_uid is None
                or positions[chunk.parent_uid] < chunk.ordinal
                for chunk in first.chunks
            )
        )
        self.assertEqual(
            len({chunk.structural_path for chunk in first.chunks}),
            len(first.chunks),
        )

    def test_special_token_text_is_treated_as_document_text(self):
        source = document(paragraph("p-1", "literal <|endoftext|> marker"))
        result = self.chunker().chunk(
            revision_uid=REVISION_UID,
            document=source,
            processing_profile=self.profile(),
        )
        self.assertIn("<|endoftext|>", result.chunks[0].text)

    def test_unicode_token_boundaries_keep_exact_overlap_and_valid_text(self):
        source = document(
            paragraph(
                "p-unicode",
                "状态迁移必须保留精确证据、可重放顺序与审计边界。🙂 " * 320,
            ),
            language="zh-CN",
        )
        chunker = self.chunker()
        result = chunker.chunk(
            revision_uid=REVISION_UID,
            document=source,
            processing_profile=self.profile(),
        )
        leaves = tuple(chunk for chunk in result.chunks if chunk.chunk_kind == "leaf")

        self.assertGreaterEqual(len(leaves), 2)
        self.assertTrue(
            all(
                chunk.token_count <= chunker.config.target_max_tokens
                and "�" not in chunk.text
                for chunk in leaves
            )
        )
        for previous, current in zip(leaves, leaves[1:]):
            overlap = current.text.split("\n\n", 1)[0]
            self.assertTrue(previous.text.endswith(overlap))
            self.assertEqual(chunker.tokenizer.count(overlap), 80)

    def test_exact_golden_fixture_locks_blocks_paths_overlap_uids_and_set_hash(self):
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        blocks = []
        for item in fixture["blocks"]:
            blocks.append(
                ParsedBlock(
                    block_id=item["block_id"],
                    block_kind=item["block_kind"],
                    structural_path=item["structural_path"],
                    text=(
                        None
                        if item["text"] is None
                        else item["text"] * item["repeat"]
                    ),
                    locator=Locator(**item["locator"]),
                    attributes=BlockAttributes(
                        **{
                            **item["attributes"],
                            "table_header_sha256s": tuple(
                                item["attributes"].get("table_header_sha256s", ())
                            ),
                        }
                    ),
                    derived=item["derived"],
                    child_refs=tuple(item["child_refs"]),
                )
            )
        source = document(*blocks)
        result = self.chunker().chunk(
            revision_uid=fixture["revision_uid"],
            document=source,
            processing_profile=ProcessingProfile(**fixture["processing_profile"]),
        )
        expected = fixture["expected"]

        self.assertEqual(result.normalized_blocks_sha256, expected["normalized_blocks_sha256"])
        self.assertEqual(
            hashlib.sha256(result.canonical_bytes()).hexdigest(),
            expected["result_sha256"],
        )
        self.assertEqual(
            [chunk.uid for chunk in result.chunks],
            expected["chunk_uids"],
        )
        self.assertEqual(result.chunk_set_hash, expected["chunk_set_hash"])
        self.assertEqual(len(result.chunks), expected["chunk_count"])
        overlaps = []
        evidence = tuple(
            chunk for chunk in result.chunks if chunk.chunk_kind != "parent_summary"
        )
        for previous, current in zip(evidence, evidence[1:]):
            prefix = current.text.split("\n\n", 1)[0]
            overlaps.append(
                self.chunker().tokenizer.count(prefix)
                if previous.text.endswith(prefix)
                else 0
            )
        self.assertEqual(overlaps, expected["adjacent_overlap_tokens"])
        self.assertEqual(
            hashlib.sha256(
                canonical_json_bytes(source.model_dump(mode="json"))
            ).hexdigest(),
            expected["source_document_sha256"],
        )

    def test_module_is_pure_offline_and_has_no_llm_or_persistence_surface(self):
        source = inspect.getsource(hierarchical_module)
        tree = ast.parse(source)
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
                    "httpx",
                    "logging",
                    "openai",
                    "requests",
                    "socket",
                    "urllib",
                }
            )
        )
        self.assertFalse(any(name.endswith("knowledge_models") for name in imported_names))
        self.assertNotIn("transaction.atomic", source)
        self.assertNotIn(".objects", source)
        self.assertNotIn(".save(", source)
        self.assertNotIn(".path(", source)
        self.assertNotIn("ArtifactStorage", source)


if __name__ == "__main__":
    import unittest

    unittest.main()
