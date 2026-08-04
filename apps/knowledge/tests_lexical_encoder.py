"""Pure lexical-v1 tokenizer and encoder tests for WP-202 action 5."""

from __future__ import annotations

import json
import math
import unicodedata
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from apps.knowledge.retrieval import lexical as lexical_module
from apps.knowledge.retrieval.lexical import (
    LEXICAL_HASH_DOMAIN,
    LEXICAL_UNICODE_VERSION,
    LexicalConfigurationError,
    LexicalContractError,
    LexicalIDFSnapshot,
    LexicalInput,
    LexicalTokenStream,
    LexicalV1Encoder,
    LexicalV1Tokenizer,
    RuntimeLexicalUnicodeData,
    SparseVectorPrimitive,
    binary32_little_endian_bytes,
    is_lexical_cjk_scalar,
    lexical_token_index,
)


FIXTURE_PATH = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "wp202_retrieval_contracts_v1.json"
)


def _fixture() -> dict[str, object]:
    value = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    if type(value) is not dict:
        raise AssertionError("Golden fixture root must be an object.")
    return value


class SyntheticUnicode15:
    """Explicit synthetic-only test binding; not production capability evidence."""

    version = LEXICAL_UNICODE_VERSION

    def normalize(self, form: str, value: str) -> str:
        return unicodedata.normalize(form, value)

    def casefold(self, value: str) -> str:
        return value.casefold()

    def category(self, value: str) -> str:
        return unicodedata.category(value)


def _tokenizer() -> LexicalV1Tokenizer:
    return LexicalV1Tokenizer(unicode_data=SyntheticUnicode15())


def _encoder(*, digest_function=None) -> LexicalV1Encoder:
    return LexicalV1Encoder(
        unicode_data=SyntheticUnicode15(),
        digest_function=digest_function,
    )


def _golden_snapshot() -> LexicalIDFSnapshot:
    exact = _fixture()["lexical_exact"]
    assert type(exact) is dict
    indices = exact["indices"]
    assert type(indices) is list
    return LexicalIDFSnapshot(
        document_count=1,
        document_length_sum=6,
        index_document_frequency=tuple((index, 1) for index in indices),
    )


class LexicalUnicodeCapabilityTests(TestCase):
    def test_runtime_binding_fail_closes_unless_it_is_exact_unicode_15(self):
        runtime = RuntimeLexicalUnicodeData()
        if runtime.version == LEXICAL_UNICODE_VERSION:
            LexicalV1Tokenizer(unicode_data=runtime)
        else:
            with self.assertRaises(LexicalConfigurationError):
                LexicalV1Tokenizer(unicode_data=runtime)

        wrong = SyntheticUnicode15()
        wrong.version = "14.0.0"
        with self.assertRaises(LexicalConfigurationError):
            LexicalV1Tokenizer(unicode_data=wrong)

    def test_capability_failure_is_safe_and_does_not_echo_input(self):
        class BrokenUnicode15(SyntheticUnicode15):
            def normalize(self, form: str, value: str) -> str:
                raise RuntimeError(value)

        marker = "synthetic-private-marker"
        tokenizer = LexicalV1Tokenizer(unicode_data=BrokenUnicode15())
        with self.assertRaises(LexicalConfigurationError) as captured:
            tokenizer.build_query_input(marker)
        self.assertNotIn(marker, str(captured.exception))
        self.assertNotIn(marker, repr(captured.exception))


class LexicalTokenizerTests(TestCase):
    def test_exact_query_golden_and_casefolded_input_identity(self):
        golden = _fixture()["lexical_exact"]
        assert type(golden) is dict
        tokenizer = _tokenizer()
        input_value = tokenizer.build_query_input(golden["text"])
        stream = tokenizer.tokenize(input_value)

        self.assertEqual(input_value.input_kind, "query")
        self.assertEqual(input_value.input_bytes.decode("utf-8"), "pay-123 退款")
        self.assertEqual(stream.tokens, tuple(golden["tokens"]))
        self.assertEqual(stream.occurrence_count, 6)
        self.assertEqual(stream.dropped_oversize_count, 0)

    def test_document_input_is_exact_unlabelled_lf_casefold_nfc(self):
        tokenizer = _tokenizer()
        input_value = tokenizer.build_document_input(
            title="Synthetic PAY",
            structural_path="/document:0:ROOT/paragraph:1:PAY-123",
            text="PAY-123 Caf\u00e9",
        )
        self.assertEqual(
            input_value.input_bytes.decode("utf-8"),
            "synthetic pay\n/document:0:root/paragraph:1:pay-123\n"
            "pay-123 caf\u00e9",
        )
        self.assertNotIn("Title:", input_value.input_bytes.decode("utf-8"))
        self.assertFalse(input_value.input_bytes.endswith(b"\n"))

    def test_document_and_query_builders_reject_noncanonical_or_unsafe_values(self):
        tokenizer = _tokenizer()
        invalid_queries = (
            "",
            " query",
            "query ",
            "query\r\nnext",
            "query\x00next",
            "\ud800",
            "q" * 4_097,
        )
        for value in invalid_queries:
            with self.subTest(kind="query", value_type=type(value).__name__):
                with self.assertRaises(LexicalContractError):
                    tokenizer.build_query_input(value)

        invalid_documents = (
            {"title": " Synthetic", "structural_path": "/document:0:root", "text": "x"},
            {"title": "Synthetic", "structural_path": "not-a-path", "text": "x"},
            {"title": "Synthetic", "structural_path": "/document:0:root", "text": ""},
            {"title": "Synthetic", "structural_path": "/document:0:root", "text": "x\n"},
            {"title": "Synthetic", "structural_path": "/document:0:root", "text": "x\x00"},
        )
        for values in invalid_documents:
            with self.subTest(kind="document", field=tuple(values)):
                with self.assertRaises(LexicalContractError):
                    tokenizer.build_document_input(**values)

        class StringSubclass(str):
            pass

        with self.assertRaises(LexicalContractError):
            tokenizer.build_query_input(StringSubclass("query"))

    def test_all_fixed_cjk_range_boundaries(self):
        ranges = (
            (0x3400, 0x4DBF),
            (0x4E00, 0x9FFF),
            (0xF900, 0xFAFF),
            (0x20000, 0x2EBEF),
            (0x30000, 0x323AF),
            (0x3040, 0x309F),
            (0x30A0, 0x30FF),
            (0x31F0, 0x31FF),
            (0x3100, 0x312F),
            (0x31A0, 0x31BF),
            (0x1100, 0x11FF),
            (0x3130, 0x318F),
            (0xA960, 0xA97F),
            (0xAC00, 0xD7AF),
            (0xD7B0, 0xD7FF),
        )
        expected_scalars = {scalar for bounds in ranges for scalar in bounds}
        for start, end in ranges:
            for scalar in (start, end):
                with self.subTest(scalar=hex(scalar)):
                    self.assertTrue(is_lexical_cjk_scalar(chr(scalar)))
            for scalar in (start - 1, end + 1):
                if 0xD800 <= scalar <= 0xDFFF:
                    continue
                if scalar not in expected_scalars and not any(
                    other_start <= scalar <= other_end
                    for other_start, other_end in ranges
                ):
                    with self.subTest(scalar=hex(scalar), expected=False):
                        self.assertFalse(is_lexical_cjk_scalar(chr(scalar)))
    def test_cjk_run_emits_all_unigrams_then_bigrams_without_crossing_punctuation(self):
        tokenizer = _tokenizer()
        stream = tokenizer.tokenize(tokenizer.build_query_input("退款，规则 测试"))
        self.assertEqual(
            stream.tokens,
            (
                "c1:退",
                "c1:款",
                "c2:退款",
                "c1:规",
                "c1:则",
                "c2:规则",
                "c1:测",
                "c1:试",
                "c2:测试",
            ),
        )

    def test_ascii_identifier_components_url_field_and_error_code(self):
        tokenizer = _tokenizer()
        value = "FIELD:Value API/V2 ERR#404 host.name/path PAY-123"
        stream = tokenizer.tokenize(tokenizer.build_query_input(value))
        self.assertEqual(
            stream.tokens,
            (
                "i:field:value",
                "w:field",
                "w:value",
                "i:api/v2",
                "w:api",
                "w:v2",
                "i:err#404",
                "w:err",
                "w:404",
                "i:host.name/path",
                "w:host",
                "w:name",
                "w:path",
                "i:pay-123",
                "w:pay",
                "w:123",
            ),
        )

    def test_separator_must_be_between_ascii_alnum_and_plain_runs_split_boundaries(self):
        tokenizer = _tokenizer()
        stream = tokenizer.tokenize(
            tokenizer.build_query_input("A::B A- B PAY123 123ABC45 plain")
        )
        self.assertEqual(
            stream.tokens,
            (
                "w:a",
                "w:b",
                "w:a",
                "w:b",
                "w:pay123",
                "w:pay",
                "w:123",
                "w:123abc45",
                "w:123",
                "w:abc",
                "w:45",
                "w:plain",
            ),
        )

    def test_other_unicode_letters_and_numbers_form_words(self):
        tokenizer = _tokenizer()
        stream = tokenizer.tokenize(
            tokenizer.build_query_input("ΔΩ Ⅻ العربية Straße")
        )
        self.assertEqual(
            stream.tokens,
            ("w:δω", "w:ⅻ", "w:العربية", "w:strasse"),
        )

    def test_oversize_candidates_are_dropped_with_count_only(self):
        tokenizer = _tokenizer()
        marker = "a" * 1_025
        input_value = tokenizer.build_query_input(marker)
        stream = tokenizer.tokenize(input_value)
        self.assertEqual(stream.tokens, ())
        self.assertEqual(stream.occurrence_count, 0)
        self.assertEqual(stream.dropped_oversize_count, 1)
        self.assertNotIn(marker, repr(stream))

        with_components = "a" * 1_022 + "-b"
        component_stream = tokenizer.tokenize(
            tokenizer.build_query_input(with_components)
        )
        self.assertEqual(component_stream.tokens, ("w:" + "a" * 1_022, "w:b"))
        self.assertEqual(component_stream.dropped_oversize_count, 1)

    def test_repeated_occurrences_are_preserved_and_punctuation_can_be_empty(self):
        tokenizer = _tokenizer()
        repeated = tokenizer.tokenize(tokenizer.build_query_input("Echo echo ECHO"))
        self.assertEqual(repeated.tokens, ("w:echo", "w:echo", "w:echo"))
        empty = tokenizer.tokenize(tokenizer.build_query_input("...，！"))
        self.assertEqual(
            empty,
            LexicalTokenStream(
                tokens=(),
                occurrence_count=0,
                dropped_oversize_count=0,
            ),
        )


class LexicalEncoderTests(TestCase):
    def test_snapshot_builder_matches_exact_golden(self):
        golden = _fixture()["lexical_exact"]
        assert type(golden) is dict
        encoder = _encoder()
        query_input = encoder.build_query_input(golden["text"])
        stream = encoder.tokenize(query_input)
        snapshot = encoder.build_snapshot_from_streams((stream,))

        self.assertEqual(snapshot.canonical_bytes(), golden["snapshot_canonical_utf8"].encode())
        self.assertEqual(snapshot.snapshot_sha256, golden["snapshot_sha256"])

    def test_snapshot_document_frequency_is_post_hash_and_per_document_deduplicated(self):
        injected_index = 424242

        def colliding_digest(material: bytes) -> bytes:
            self.assertTrue(material.startswith(LEXICAL_HASH_DOMAIN))
            return injected_index.to_bytes(4, "big") + bytes(28)

        encoder = _encoder(digest_function=colliding_digest)
        streams = tuple(
            encoder.tokenize(encoder.build_query_input(value))
            for value in ("alpha alpha beta", "gamma")
        )
        snapshot = encoder.build_snapshot_from_streams(streams)
        self.assertEqual(snapshot.document_count, 2)
        self.assertEqual(snapshot.document_length_sum, 4)
        self.assertEqual(snapshot.index_document_frequency, ((injected_index, 2),))

    def test_snapshot_builder_rejects_empty_collection_and_all_empty_documents(self):
        encoder = _encoder()
        with self.assertRaises(LexicalContractError):
            encoder.build_snapshot_from_streams(())
        empty = encoder.tokenize(encoder.build_query_input("..."))
        with self.assertRaises(LexicalContractError):
            encoder.build_snapshot_from_streams((empty,))

    def test_query_encoder_matches_exact_binary32_golden(self):
        golden = _fixture()["lexical_exact"]
        assert type(golden) is dict
        encoder = _encoder()
        query_input = encoder.build_query_input(golden["text"])
        result = encoder.encode_query(query_input, snapshot=_golden_snapshot())

        self.assertEqual(result.vector.indices, tuple(golden["indices"]))
        self.assertEqual(
            result.vector.values,
            (golden["query_weight"],) * len(golden["indices"]),
        )
        self.assertTrue(
            all(
                binary32_little_endian_bytes(value).hex()
                == golden["query_weight_binary32_le"]
                for value in result.vector.values
            )
        )
        self.assertEqual(result.token_occurrence_count, 6)
        self.assertEqual(result.unique_token_count, 6)
        self.assertEqual(result.collision_count, 0)
        self.assertEqual(result.dropped_oversize_count, 0)

    def test_document_encoder_uses_tf_full_dl_and_snapshot_average_length(self):
        encoder = _encoder()
        document = encoder.build_document_input(
            title="Synthetic",
            structural_path="/document:0:root",
            text="Echo echo",
        )
        stream = encoder.tokenize(document)
        snapshot = encoder.build_snapshot_from_streams((stream,))
        self.assertEqual(encoder.build_snapshot((document,)), snapshot)
        result = encoder.encode_document(document, snapshot=snapshot)

        counts: dict[str, int] = {}
        for token in stream.tokens:
            counts[token] = counts.get(token, 0) + 1
        expected_by_index = {
            lexical_token_index(token): (
                frequency * 2.2 / (frequency + 1.2)
            )
            for token, frequency in counts.items()
        }
        self.assertEqual(result.vector.indices, tuple(sorted(expected_by_index)))
        for index, value in zip(result.vector.indices, result.vector.values):
            self.assertEqual(
                value,
                lexical_module.round_binary32(expected_by_index[index]),
            )
        self.assertEqual(result.token_occurrence_count, len(stream.tokens))
        self.assertEqual(result.unique_token_count, len(counts))

    def test_query_encoder_uses_df_zero_and_qtf_saturation(self):
        encoder = _encoder()
        known = lexical_token_index("w:known")
        snapshot = LexicalIDFSnapshot(
            document_count=2,
            document_length_sum=2,
            index_document_frequency=((known, 2),),
        )
        query = encoder.build_query_input("missing missing")
        result = encoder.encode_query(query, snapshot=snapshot)
        missing = lexical_token_index("w:missing")
        expected = math.log(1.0 + 2.5 / 0.5) * 2 * 9.0 / 10.0
        self.assertEqual(result.vector.indices, (missing,))
        self.assertEqual(
            result.vector.values,
            (lexical_module.round_binary32(expected),),
        )

    def test_full_encoder_merges_injected_collision_once_and_counts_it(self):
        injected_index = 424242

        def colliding_digest(_: bytes) -> bytes:
            return injected_index.to_bytes(4, "big") + bytes(28)

        encoder = _encoder(digest_function=colliding_digest)
        stream = encoder.tokenize(encoder.build_query_input("alpha beta"))
        snapshot = encoder.build_snapshot_from_streams((stream,))
        original_fsum = math.fsum
        with patch.object(lexical_module.math, "fsum", wraps=original_fsum) as fsum:
            result = encoder.encode_query(
                encoder.build_query_input("alpha beta"),
                snapshot=snapshot,
            )
        self.assertEqual(fsum.call_count, 1)
        self.assertEqual(result.vector.indices, (injected_index,))
        self.assertEqual(result.collision_count, 1)
        self.assertEqual(result.unique_token_count, 2)

    def test_empty_query_stream_produces_exact_empty_vector(self):
        encoder = _encoder()
        result = encoder.encode_query(
            encoder.build_query_input("...，！"),
            snapshot=_golden_snapshot(),
        )
        self.assertEqual(
            result.vector,
            SparseVectorPrimitive(indices=(), values=(), collision_count=0),
        )
        self.assertEqual(result.token_occurrence_count, 0)
        self.assertEqual(result.unique_token_count, 0)

    def test_encoding_result_does_not_retain_raw_input_or_tokens(self):
        marker = "synthetic-private-marker"
        encoder = _encoder()
        query = encoder.build_query_input(marker)
        result = encoder.encode_query(query, snapshot=_golden_snapshot())
        self.assertNotIn(marker, repr(result))
        self.assertNotIn(marker, json.dumps(result.model_dump(mode="json")))
        self.assertNotIn("tokens", type(result).model_fields)

    def test_encoder_rejects_kind_mismatch_and_forged_input_digest(self):
        encoder = _encoder()
        query = encoder.build_query_input("query")
        document = encoder.build_document_input(
            title="Synthetic",
            structural_path="/document:0:root",
            text="text",
        )
        with self.assertRaises(LexicalContractError):
            encoder.encode_document(query, snapshot=_golden_snapshot())
        with self.assertRaises(LexicalContractError):
            encoder.encode_query(document, snapshot=_golden_snapshot())
        with self.assertRaises(Exception):
            LexicalInput(
                input_kind="query",
                input_bytes=b"query",
                input_sha256="0" * 64,
            )


if __name__ == "__main__":
    import unittest

    unittest.main()
