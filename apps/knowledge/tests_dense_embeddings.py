"""Focused WP-202 action-4 dense embedding contracts and offline adapter tests."""

from __future__ import annotations

import inspect
import hashlib
import json
import math
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from asgiref.sync import async_to_sync
from django.test import SimpleTestCase

from apps.knowledge.contracts import canonical_json_bytes
from apps.knowledge.embeddings import (
    DENSE_DIMENSIONS,
    DenseCacheIdentity,
    DenseEmbeddingConfig,
    DenseEmbeddingError,
    DenseEmbeddingInput,
    DenseEmbeddingRequest,
    DenseErrorCode,
    DenseVector,
    DeterministicFakeDenseAdapter,
    InMemoryDenseEmbeddingCache,
    build_dense_document_input,
    build_dense_query_input,
)
from apps.knowledge.embeddings.ollama import (
    OllamaConnectTimeout,
    OllamaDenseAdapter,
    OllamaPoolTimeout,
    OllamaReadTimeout,
    OllamaTransportResponse,
    OllamaWriteTimeout,
    TrustedOllamaEndpoint,
)
from apps.knowledge.embeddings.service import DenseEmbeddingService


FIXTURE = Path(__file__).with_name("fixtures") / "wp202_dense_embeddings_v1.json"
FINGERPRINT = "1" * 64
OTHER_FINGERPRINT = "2" * 64


class _ScriptedTransport:
    def __init__(self, *items: OllamaTransportResponse | BaseException) -> None:
        self.items = list(items)
        self.requests = []

    async def post(self, request):
        self.requests.append(request)
        if not self.items:
            raise AssertionError("scripted transport exhausted")
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _response(vectors: list[list[object]], **extra: object) -> OllamaTransportResponse:
    payload: dict[str, object] = {"embeddings": vectors}
    payload.update(extra)
    return OllamaTransportResponse(
        status_code=200,
        body=json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=True,
        ).encode("utf-8"),
    )


def _unit_vector(value: float = 1.0) -> list[float]:
    return [value, *([0.0] * (DENSE_DIMENSIONS - 1))]


class DenseInputContractTests(SimpleTestCase):
    databases = set()

    @staticmethod
    def fixture() -> dict[str, object]:
        return json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_document_and_query_exact_golden_bytes_and_hashes(self):
        fixture = self.fixture()
        document_fixture = fixture["document"]
        query_fixture = fixture["query"]
        assert isinstance(document_fixture, dict)
        assert isinstance(query_fixture, dict)

        document = build_dense_document_input(
            title=document_fixture["title"],
            structural_path=document_fixture["structural_path"],
            text=document_fixture["text"],
        )
        query = build_dense_query_input(query_fixture["raw_query"])

        self.assertEqual(document.input_bytes.decode("utf-8"), document_fixture["model_input"])
        self.assertEqual(document.input_sha256, document_fixture["input_sha256"])
        self.assertEqual(query.canonical_query, query_fixture["canonical_query"])
        self.assertEqual(query.input_bytes.decode("utf-8"), query_fixture["model_input"])
        self.assertEqual(query.input_sha256, query_fixture["input_sha256"])
        self.assertNotIn(query_fixture["instruction"], query.canonical_query)

    def test_document_requires_canonical_fields_and_enforces_hard_limit(self):
        valid = {
            "title": "Synthetic rule",
            "structural_path": "/document:0:root/paragraph:1:PAY-123",
            "text": "PAY-123 refund rule",
        }
        invalid = (
            {**valid, "title": " Synthetic rule "},
            {**valid, "title": "Cafe\u0301"},
            {**valid, "text": "line\r\nline"},
            {**valid, "text": "bad\x00text"},
            {**valid, "text": "bad\ud800text"},
        )
        for values in invalid:
            with self.subTest(values=tuple(values)):
                with self.assertRaises(DenseEmbeddingError) as raised:
                    build_dense_document_input(**values)
                self.assertEqual(raised.exception.code, DenseErrorCode.INPUT_INVALID)

        with self.assertRaises(DenseEmbeddingError) as raised:
            build_dense_document_input(**{**valid, "text": "x" * 147_456})
        self.assertEqual(raised.exception.code, DenseErrorCode.INPUT_TOO_LARGE)

        forged = b"synthetic text without the versioned labels"
        with self.assertRaises(Exception) as raised:
            DenseEmbeddingInput(
                input_kind="document",
                input_version="dense-document-v1",
                input_bytes=forged,
                input_sha256=hashlib.sha256(forged).hexdigest(),
            )
        self.assertNotIn(forged.decode("utf-8"), str(raised.exception))

    def test_query_trims_unicode_whitespace_normalizes_lf_nfc_and_rejects_bad_bounds(self):
        value = build_dense_query_input("\u2003Cafe\u0301\r\nPAY-123\t")
        self.assertEqual(value.canonical_query, "Café\nPAY-123")

        for invalid in (" \t\r\n", "bad\x00query", "bad\ud800query", 7):
            with self.subTest(kind=type(invalid).__name__):
                with self.assertRaises(DenseEmbeddingError) as raised:
                    build_dense_query_input(invalid)
                self.assertEqual(raised.exception.code, DenseErrorCode.INPUT_INVALID)

        with self.assertRaises(DenseEmbeddingError) as raised:
            build_dense_query_input("界" * 1_366)
        self.assertEqual(raised.exception.code, DenseErrorCode.INPUT_TOO_LARGE)

    def test_public_errors_have_only_safe_fixed_surface(self):
        marker = "sensitive-marker-must-not-escape"
        with self.assertRaises(DenseEmbeddingError) as raised:
            build_dense_query_input(marker + "\x00")
        error = raised.exception
        rendered = f"{error!s} {error!r} {error.digest}"
        self.assertNotIn(marker, rendered)
        self.assertEqual(len(error.digest), 64)
        self.assertEqual(set(error.as_safe_dict()), {"code", "digest"})


class TrustedOllamaEndpointTests(SimpleTestCase):
    databases = set()

    def test_loopback_http_and_allowlisted_public_https_are_the_only_trusted_shapes(self):
        loopback = TrustedOllamaEndpoint(base_url="http://127.0.0.1:11434")
        public = TrustedOllamaEndpoint(
            base_url="https://embedding.invalid:11434",
            allowed_hosts=("embedding.invalid",),
        )
        self.assertTrue(loopback.is_loopback)
        self.assertFalse(public.is_loopback)
        self.assertNotIn("127.0.0.1", repr(loopback))
        self.assertNotIn("embedding.invalid", repr(public))

        invalid = (
            {"base_url": "http://embedding.invalid", "allowed_hosts": ("embedding.invalid",)},
            {"base_url": "https://embedding.invalid"},
            {"base_url": "https://user@embedding.invalid", "allowed_hosts": ("embedding.invalid",)},
            {"base_url": "https://embedding.invalid/base", "allowed_hosts": ("embedding.invalid",)},
            {"base_url": "https://embedding.invalid?x=1", "allowed_hosts": ("embedding.invalid",)},
            {"base_url": "https://embedding.invalid#x", "allowed_hosts": ("embedding.invalid",)},
        )
        for values in invalid:
            with self.subTest(keys=tuple(values)):
                with self.assertRaises(DenseEmbeddingError):
                    TrustedOllamaEndpoint(**values)


class OllamaDenseAdapterTests(SimpleTestCase):
    databases = set()

    def setUp(self) -> None:
        self.config = DenseEmbeddingConfig(model_fingerprint=FINGERPRINT)
        self.endpoint = TrustedOllamaEndpoint(base_url="http://127.0.0.1:11434")
        self.sleeps: list[float] = []

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)

    def request(self, count: int = 1, *, config: DenseEmbeddingConfig | None = None):
        inputs = tuple(build_dense_query_input(f"synthetic query {index}") for index in range(count))
        return DenseEmbeddingRequest.from_config(config or self.config, inputs=inputs)

    def adapter(self, transport: _ScriptedTransport, **overrides: object) -> OllamaDenseAdapter:
        values = {
            "config": self.config,
            "endpoint": self.endpoint,
            "transport": transport,
            "sleep": self.sleep,
            "monotonic": lambda: 10.0,
        }
        values.update(overrides)
        return OllamaDenseAdapter(**values)

    def test_exact_wire_ordered_batch_timeouts_and_zero_real_network(self):
        for count in (1, 16, 32):
            with self.subTest(count=count):
                config = DenseEmbeddingConfig(
                    model_fingerprint=FINGERPRINT,
                    batch_size=count,
                )
                vectors = [_unit_vector(float(index + 1)) for index in range(count)]
                transport = _ScriptedTransport(_response(vectors, total_duration=999))
                with mock.patch(
                    "socket.create_connection",
                    side_effect=AssertionError("real network is forbidden"),
                ):
                    result = async_to_sync(
                        self.adapter(transport, config=config).embed
                    )(self.request(count, config=config))

                self.assertEqual(len(result.vectors), count)
                self.assertEqual(len(transport.requests), 1)
                outbound = transport.requests[0]
                expected_inputs = [
                    "Instruct: Retrieve authorized TestHub knowledge evidence relevant "
                    "to the query. Match business meaning and exact identifiers; do not "
                    f"answer the query.\nQuery:\nsynthetic query {index}"
                    for index in range(count)
                ]
                expected_body = json.dumps(
                    {
                        "model": "qwen3-embedding:0.6b",
                        "input": expected_inputs,
                        "truncate": False,
                        "keep_alive": "30m",
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.assertEqual(outbound.method, "POST")
                self.assertTrue(outbound.url.endswith("/api/embed"))
                self.assertEqual(outbound.body, expected_body)
                self.assertFalse(outbound.follow_redirects)
                self.assertNotIn("headers", outbound.__dataclass_fields__)
                self.assertNotIn("endpoint", DenseEmbeddingRequest.model_fields)
                self.assertEqual(
                    (
                        outbound.timeout.connect,
                        outbound.timeout.write,
                        outbound.timeout.read,
                        outbound.timeout.pool,
                        outbound.batch_deadline_seconds,
                    ),
                    (5.0, 10.0, 120.0, 5.0, 180.0),
                )

    def test_retry_allowlist_has_three_attempts_and_fixed_fallback_order(self):
        retryables: tuple[BaseException | int, ...] = (
            OllamaConnectTimeout(),
            OllamaReadTimeout(),
            408,
            429,
            502,
            503,
            504,
        )
        for first in retryables:
            with self.subTest(retryable=type(first).__name__ if isinstance(first, BaseException) else first):
                self.sleeps.clear()
                first_item = (
                    first
                    if isinstance(first, BaseException)
                    else OllamaTransportResponse(status_code=first, body=b"{}")
                )
                transport = _ScriptedTransport(first_item, first_item, _response([_unit_vector()]))
                result = async_to_sync(self.adapter(transport).embed)(self.request())
                self.assertEqual(len(result.vectors), 1)
                self.assertEqual(len(transport.requests), 3)
                self.assertEqual(self.sleeps, [0.25, 1.0])

    def test_retry_after_valid_hint_overrides_local_fallback_and_invalid_hint_does_not(self):
        transport = _ScriptedTransport(
            OllamaTransportResponse(status_code=429, body=b"{}", retry_after="2"),
            OllamaTransportResponse(status_code=503, body=b"{}", retry_after="3"),
            _response([_unit_vector()]),
        )
        async_to_sync(self.adapter(transport).embed)(self.request())
        self.assertEqual(self.sleeps, [2.0, 1.0])

    def test_non_retryable_transport_http_and_contract_failures_stop_after_one_attempt(self):
        items: tuple[OllamaTransportResponse | BaseException, ...] = (
            OllamaWriteTimeout(),
            OllamaPoolTimeout(),
            OllamaTransportResponse(status_code=400, body=b"sensitive body"),
            OllamaTransportResponse(status_code=401, body=b"sensitive body"),
            OllamaTransportResponse(status_code=404, body=b"sensitive body"),
            OllamaTransportResponse(status_code=500, body=b"sensitive body"),
            OllamaTransportResponse(status_code=200, body=b"not-json"),
            _response([]),
            _response([[0.0] * (DENSE_DIMENSIONS - 1)]),
        )
        for item in items:
            with self.subTest(item=type(item).__name__):
                self.sleeps.clear()
                transport = _ScriptedTransport(item)
                with self.assertRaises(DenseEmbeddingError):
                    async_to_sync(self.adapter(transport).embed)(self.request())
                self.assertEqual(len(transport.requests), 1)
                self.assertEqual(self.sleeps, [])

    def test_response_count_dimension_numeric_finite_binary32_and_zero_validation(self):
        invalid = (
            (_response([]), DenseErrorCode.RESPONSE_INVALID),
            (_response([[1.0]]), DenseErrorCode.DIMENSION_MISMATCH),
            (_response([[True, *([0.0] * (DENSE_DIMENSIONS - 1))]]), DenseErrorCode.RESPONSE_INVALID),
            (_response([[math.nan, *([0.0] * (DENSE_DIMENSIONS - 1))]]), DenseErrorCode.NON_FINITE),
            (_response([[math.inf, *([0.0] * (DENSE_DIMENSIONS - 1))]]), DenseErrorCode.NON_FINITE),
            (_response([[1e39, *([0.0] * (DENSE_DIMENSIONS - 1))]]), DenseErrorCode.NON_FINITE),
            (_response([[0.0] * DENSE_DIMENSIONS]), DenseErrorCode.RESPONSE_INVALID),
        )
        for response, code in invalid:
            with self.subTest(code=code.value):
                transport = _ScriptedTransport(response)
                with self.assertRaises(DenseEmbeddingError) as raised:
                    async_to_sync(self.adapter(transport).embed)(self.request())
                self.assertEqual(raised.exception.code, code)
                self.assertEqual(len(transport.requests), 1)

        duplicate = OllamaTransportResponse(
            status_code=200,
            body=b'{"embeddings":[],"embeddings":[]}',
        )
        with self.assertRaises(DenseEmbeddingError) as raised:
            async_to_sync(self.adapter(_ScriptedTransport(duplicate)).embed)(self.request())
        self.assertEqual(raised.exception.code, DenseErrorCode.RESPONSE_INVALID)

    def test_batch_deadline_is_hard_even_if_transport_returns_a_success_shape(self):
        values = iter((0.0, 0.0, 181.0))
        transport = _ScriptedTransport(_response([_unit_vector()]))
        with self.assertRaises(DenseEmbeddingError) as raised:
            async_to_sync(
                self.adapter(transport, monotonic=lambda: next(values)).embed
            )(self.request())
        self.assertEqual(raised.exception.code, DenseErrorCode.TIMEOUT)
        self.assertEqual(len(transport.requests), 1)

    def test_model_fingerprint_mismatch_is_pre_send_and_not_retried(self):
        request = self.request(config=DenseEmbeddingConfig(model_fingerprint=OTHER_FINGERPRINT))
        transport = _ScriptedTransport(_response([_unit_vector()]))
        with self.assertRaises(DenseEmbeddingError) as raised:
            async_to_sync(self.adapter(transport).embed)(request)
        self.assertEqual(raised.exception.code, DenseErrorCode.MODEL_MISMATCH)
        self.assertEqual(transport.requests, [])

    def test_raw_body_endpoint_header_and_provider_exception_never_escape_error_surface(self):
        marker = "sensitive-marker-must-not-escape"
        transport = _ScriptedTransport(RuntimeError(marker))
        with self.assertRaises(DenseEmbeddingError) as raised:
            async_to_sync(self.adapter(transport).embed)(self.request())
        rendered = f"{raised.exception!s} {raised.exception!r} {raised.exception.as_safe_dict()}"
        self.assertNotIn(marker, rendered)
        self.assertNotIn("127.0.0.1", rendered)
        self.assertEqual(raised.exception.code, DenseErrorCode.INTERNAL_ERROR)


class DenseCacheAndFakeTests(SimpleTestCase):
    databases = set()

    def setUp(self) -> None:
        self.now = datetime(2026, 8, 3, 8, 0, tzinfo=timezone.utc)
        self.config = DenseEmbeddingConfig(model_fingerprint=FINGERPRINT)
        self.request = DenseEmbeddingRequest.from_config(
            self.config,
            inputs=(build_dense_query_input("synthetic cache query"),),
        )

    def service(self, adapter, cache):
        return DenseEmbeddingService(
            adapter=adapter,
            cache=cache,
            clock=lambda: self.now,
        )

    def test_deterministic_fake_is_repeatable_binary32_nonzero_and_injectable(self):
        first = DeterministicFakeDenseAdapter(config=self.config)
        second = DeterministicFakeDenseAdapter(config=self.config)
        result_a = async_to_sync(first.embed)(self.request)
        result_b = async_to_sync(second.embed)(self.request)
        self.assertEqual(result_a, result_b)
        self.assertEqual(len(result_a.vectors[0].binary), DENSE_DIMENSIONS * 4)
        self.assertGreater(math.hypot(*result_a.vectors[0].values), 0.0)

        scripted = DeterministicFakeDenseAdapter(
            config=self.config,
            failures=(DenseErrorCode.TIMEOUT,),
        )
        with self.assertRaises(DenseEmbeddingError) as raised:
            async_to_sync(scripted.embed)(self.request)
        self.assertEqual(raised.exception.code, DenseErrorCode.TIMEOUT)

    def test_success_cache_hit_skips_adapter_and_cache_never_stores_input(self):
        cache = InMemoryDenseEmbeddingCache()
        adapter = DeterministicFakeDenseAdapter(config=self.config)
        service = self.service(adapter, cache)
        first = async_to_sync(service.embed)(self.request)
        second = async_to_sync(service.embed)(self.request)

        self.assertEqual(first, second)
        self.assertEqual(len(adapter.requests), 1)
        self.assertEqual(cache.put_count, 1)
        self.assertEqual(cache.get_count, 2)
        self.assertEqual(set(cache.value_field_names), {
            "vector_binary",
            "vector_sha256",
            "created_at",
            "expires_at",
            "compatibility_hash",
        })
        self.assertNotIn(b"synthetic cache query", repr(cache).encode("utf-8"))

    def test_failure_is_not_cached_and_cache_unavailability_only_changes_performance(self):
        cache = InMemoryDenseEmbeddingCache(fail_get=True, fail_put=True)
        adapter = DeterministicFakeDenseAdapter(config=self.config)
        result = async_to_sync(self.service(adapter, cache).embed)(self.request)
        self.assertEqual(len(result.vectors), 1)
        self.assertEqual(len(adapter.requests), 1)
        self.assertEqual(cache.entry_count, 0)

        failing = DeterministicFakeDenseAdapter(
            config=self.config,
            failures=(DenseErrorCode.UNAVAILABLE,),
        )
        healthy_cache = InMemoryDenseEmbeddingCache()
        with self.assertRaises(DenseEmbeddingError):
            async_to_sync(self.service(failing, healthy_cache).embed)(self.request)
        self.assertEqual(healthy_cache.put_count, 0)
        self.assertEqual(healthy_cache.entry_count, 0)

    def test_expiry_compatibility_or_input_identity_change_is_a_miss(self):
        cache = InMemoryDenseEmbeddingCache()
        adapter = DeterministicFakeDenseAdapter(config=self.config)
        service = self.service(adapter, cache)
        async_to_sync(service.embed)(self.request)
        self.now += timedelta(days=7, microseconds=1)
        async_to_sync(service.embed)(self.request)
        self.assertEqual(len(adapter.requests), 2)

        changed_request = DenseEmbeddingRequest.from_config(
            self.config,
            inputs=(build_dense_query_input("different synthetic query"),),
        )
        async_to_sync(service.embed)(changed_request)
        self.assertEqual(len(adapter.requests), 3)

        cache.corrupt_compatibility_hash("3" * 64)
        async_to_sync(service.embed)(changed_request)
        self.assertEqual(len(adapter.requests), 4)

    def test_cache_key_uses_only_the_eight_strict_canonical_identity_fields(self):
        input_value = self.request.inputs[0]
        identity = DenseCacheIdentity.from_config_input(self.config, input_value)
        expected = {
            "schema_version": "dense-embedding-cache-key/1.0",
            "input_kind": "query",
            "input_version": "dense-query-v1",
            "provider": "ollama",
            "model_alias": "qwen3-embedding:0.6b",
            "model_fingerprint": FINGERPRINT,
            "dimensions": 1024,
            "input_sha256": input_value.input_sha256,
        }
        self.assertEqual(identity.canonical_payload(), expected)
        self.assertEqual(set(identity.model_fields), set(expected))
        self.assertEqual(len(identity.cache_key), 64)
        keys = {identity.cache_key}
        mutations = {
            "schema_version": "dense-embedding-cache-key/2.0",
            "input_kind": "document",
            "input_version": "dense-document-v1",
            "provider": "synthetic-provider",
            "model_alias": "synthetic-model",
            "model_fingerprint": OTHER_FINGERPRINT,
            "dimensions": 768,
            "input_sha256": "3" * 64,
        }
        for field_name, replacement in mutations.items():
            payload = dict(expected)
            payload[field_name] = replacement
            keys.add(hashlib.sha256(canonical_json_bytes(payload)).hexdigest())
        self.assertEqual(len(keys), 9)

        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        golden_query = build_dense_query_input(fixture["query"]["raw_query"])
        golden_identity = DenseCacheIdentity.from_config_input(self.config, golden_query)
        self.assertEqual(golden_identity.cache_key, fixture["cache"]["query_cache_key"])
        self.assertEqual(
            self.config.compatibility_hash,
            fixture["cache"]["dense_compatibility_hash"],
        )

    def test_vector_binary_and_hash_match_synthetic_golden(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))["vector"]
        vector = DenseVector.from_values(
            [1.0, -0.5, 0.25, *([0.0] * (DENSE_DIMENSIONS - 3))]
        )
        self.assertEqual(vector.binary[:12].hex(), fixture["binary_prefix_hex"])
        self.assertEqual(vector.vector_sha256, fixture["vector_sha256"])
        self.assertEqual(vector.values[:3], (1.0, -0.5, 0.25))

    def test_dense_modules_have_no_real_client_or_django_runtime_dependency(self):
        from apps.knowledge.embeddings import contracts, fake, ollama, service

        source = "\n".join(inspect.getsource(module) for module in (contracts, fake, ollama, service))
        forbidden = (
            "import requests",
            "import httpx",
            "qdrant_client",
            "django.db",
            "from django",
            "os.environ",
            "subprocess",
        )
        for token in forbidden:
            self.assertNotIn(token, source)
        with mock.patch.object(socket, "create_connection") as connect:
            DeterministicFakeDenseAdapter(config=self.config)
        connect.assert_not_called()
