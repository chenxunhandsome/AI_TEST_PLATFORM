"""Offline WP-202 action 6 tests for the locked typed Qdrant boundary."""

from __future__ import annotations

import hashlib
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from qdrant_client import models

from apps.knowledge.contracts import ACLPrincipalType
from apps.knowledge.retrieval.contracts import (
    ACTIVE_COLLECTION_ALIAS,
    DenseVectorCompatibility,
    MandatoryACLFilter,
    QdrantCollectionCompatibility,
    SparseVectorCompatibility,
    VectorStorageCompatibility,
    compute_acl_principal_sha256,
)
from apps.knowledge.retrieval.qdrant import (
    PAYLOAD_INDEX_DEFINITIONS,
    QDRANT_CLIENT_LICENSE,
    QDRANT_CLIENT_VERSION,
    QDRANT_CLIENT_WHEEL_SHA256,
    QdrantBoundaryError,
    TrustedQdrantEndpoint,
    build_collection_spec,
    create_sdk_admin_client,
    ensure_locked_qdrant_client,
    initialize_collection,
    inspect_collection,
    serialized_filter_payload,
)


PROJECT_UID = "01890f9e-4c7b-7cc2-98c4-dc0c0c07398f"
MODEL_FINGERPRINT = "1" * 64
IDF_SNAPSHOT_SHA256 = "2" * 64


def _compatibility() -> QdrantCollectionCompatibility:
    return QdrantCollectionCompatibility(
        dense=DenseVectorCompatibility(model_fingerprint=MODEL_FINGERPRINT),
        sparse=SparseVectorCompatibility(
            idf_snapshot_sha256=IDF_SNAPSHOT_SHA256,
        ),
        storage=VectorStorageCompatibility(),
    )


def _spec():
    return build_collection_spec(_compatibility(), build_number=1)


def _mandatory_filter() -> MandatoryACLFilter:
    principals = tuple(
        sorted(
            (
                compute_acl_principal_sha256(
                    project_uid=PROJECT_UID,
                    principal_type=ACLPrincipalType.PROJECT,
                    canonical_identifier=PROJECT_UID,
                ),
                compute_acl_principal_sha256(
                    project_uid=PROJECT_UID,
                    principal_type=ACLPrincipalType.EVERYONE,
                    canonical_identifier="*",
                ),
            )
        )
    )
    return MandatoryACLFilter(
        collection_compatibility_hash=_compatibility().compatibility_hash,
        project_uid=PROJECT_UID,
        request_principal_hashes=principals,
    )


class FakeQdrantAdmin:
    """Deterministic typed fake; it has no alias mutation surface."""

    def __init__(self, *, alias_target=None) -> None:
        self.alias_target = alias_target
        self.spec = None
        self.indexes: dict[str, models.PayloadSchemaType] = {}
        self.create_collection_calls = 0
        self.create_index_calls = 0
        self.extra_index = None
        self.dense_size = 1024
        self.fail_alias = False

    def collection_exists(self, collection_name: str) -> bool:
        return self.spec is not None and self.spec.physical_name == collection_name

    def get_aliases(self) -> models.CollectionsAliasesResponse:
        if self.fail_alias:
            raise RuntimeError("sensitive upstream detail")
        aliases = []
        if self.alias_target is not None:
            aliases.append(
                models.AliasDescription(
                    alias_name=ACTIVE_COLLECTION_ALIAS,
                    collection_name=self.alias_target,
                )
            )
        return models.CollectionsAliasesResponse(aliases=aliases)

    def get_collection(self, collection_name: str) -> models.CollectionInfo:
        dense = self.spec.dense_vectors_config()
        if self.dense_size != 1024:
            dense = {
                "dense": models.VectorParams(
                    size=self.dense_size,
                    distance=models.Distance.COSINE,
                    on_disk=False,
                )
            }
        params = models.CollectionParams(
            vectors=dense,
            sparse_vectors=self.spec.sparse_vectors_config(),
            shard_number=1,
            replication_factor=1,
            on_disk_payload=False,
        )
        config = models.CollectionConfig.model_construct(
            params=params,
            quantization_config=None,
        )
        payload_schema = {
            name: models.PayloadIndexInfo(data_type=schema, points=0)
            for name, schema in self.indexes.items()
        }
        if self.extra_index is not None:
            payload_schema[self.extra_index] = models.PayloadIndexInfo(
                data_type=models.PayloadSchemaType.KEYWORD,
                points=0,
            )
        return models.CollectionInfo.model_construct(
            config=config,
            payload_schema=payload_schema,
            segments_count=0,
        )

    def create_collection(self, spec) -> bool:
        self.create_collection_calls += 1
        self.spec = spec
        return True

    def create_payload_index(self, collection_name, definition) -> None:
        self.create_index_calls += 1
        self.indexes[definition.field_name] = definition.schema


class DependencyAndTypedGoldenTests(SimpleTestCase):
    def test_reviewed_dependency_is_exactly_locked_and_declared(self):
        ensure_locked_qdrant_client()
        self.assertEqual(QDRANT_CLIENT_VERSION, "1.18.0")
        self.assertEqual(QDRANT_CLIENT_LICENSE, "Apache-2.0")
        self.assertEqual(
            QDRANT_CLIENT_WHEEL_SHA256,
            "093aa8cf8a420ee3ad2a68b007e1378d7992b2600e0b53c193fc172674f659cd",
        )
        requirements = (
            Path(__file__).resolve().parents[2] / "requirements.txt"
        ).read_text(encoding="utf-8")
        self.assertEqual(requirements.count("qdrant-client==1.18.0"), 1)

    def test_collection_sdk_models_have_exact_named_vector_and_index_shape(self):
        spec = _spec()
        self.assertEqual(
            spec.typed_configuration_payload(),
            {
                "on_disk_payload": False,
                "quantization_config": None,
                "replication_factor": 1,
                "shard_number": 1,
                "sparse_vectors_config": {
                    "lexical": {"index": {"on_disk": False}},
                },
                "vectors_config": {
                    "dense": {
                        "distance": "Cosine",
                        "on_disk": False,
                        "size": 1024,
                    },
                },
            },
        )
        self.assertEqual(len(PAYLOAD_INDEX_DEFINITIONS), 23)
        self.assertEqual(
            len({item.field_name for item in PAYLOAD_INDEX_DEFINITIONS}),
            23,
        )
        self.assertEqual(
            hashlib.sha256(spec.canonical_typed_configuration()).hexdigest(),
            "d4bc2c804226dd8d531be54f7b524953469e66b32bf8253e4d33a5e90bbc1c9d",
        )

    def test_sdk_typed_filter_serialization_matches_provider_neutral_golden(self):
        contract = _mandatory_filter()
        self.assertEqual(serialized_filter_payload(contract), contract.as_filter_payload())
        self.assertEqual(
            hashlib.sha256(contract.canonical_bytes()).hexdigest(),
            contract.filter_hash,
        )


class EndpointAndClientBoundaryTests(SimpleTestCase):
    def test_endpoint_allows_loopback_or_explicit_https_and_redacts_repr(self):
        loopback = TrustedQdrantEndpoint(base_url="http://127.0.0.1:6333/")
        remote = TrustedQdrantEndpoint(
            base_url="https://vectors.example.test:6333",
            allowed_hosts=("vectors.example.test",),
        )
        self.assertTrue(loopback.is_loopback)
        self.assertFalse(remote.is_loopback)
        self.assertNotIn("127.0.0.1", repr(loopback))
        self.assertNotIn("vectors.example.test", repr(remote))

    def test_endpoint_rejects_untrusted_or_ambiguous_values(self):
        invalid = (
            "http://vectors.example.test:6333",
            "https://user@vectors.example.test:6333",
            "https://vectors.example.test:6333/path",
            "https://vectors.example.test:6333?x=1",
            "file:///tmp/qdrant",
        )
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaisesRegex(QdrantBoundaryError, "configuration_invalid"):
                    TrustedQdrantEndpoint(base_url=value)

    def test_sdk_admin_construction_is_redacted_and_does_not_call_service(self):
        with patch(
            "qdrant_client.qdrant_remote.QdrantRemote._check_compatibility"
        ) as compatibility_check:
            admin = create_sdk_admin_client(
                endpoint=TrustedQdrantEndpoint(
                    base_url="http://127.0.0.1:6333"
                ),
                api_key=None,
            )
        self.assertEqual(repr(admin), "SDKQdrantAdminClient(redacted)")
        compatibility_check.assert_not_called()


class CollectionGovernanceTests(SimpleTestCase):
    def test_inspect_missing_is_read_only_and_apply_creates_exact_shape(self):
        fake = FakeQdrantAdmin()
        missing = inspect_collection(fake, _spec(), expected_alias_target=None)
        self.assertFalse(missing.collection_exists)
        self.assertEqual(len(missing.missing_indexes), 23)
        self.assertEqual(fake.create_collection_calls, 0)
        self.assertEqual(fake.create_index_calls, 0)

        ready = initialize_collection(fake, _spec(), expected_alias_target=None)
        self.assertTrue(ready.ready)
        self.assertEqual(fake.create_collection_calls, 1)
        self.assertEqual(fake.create_index_calls, 23)
        self.assertIsNone(fake.alias_target)

    def test_apply_is_idempotent_and_never_mutates_alias(self):
        fake = FakeQdrantAdmin()
        initialize_collection(fake, _spec(), expected_alias_target=None)
        initialize_collection(fake, _spec(), expected_alias_target=None)
        self.assertEqual(fake.create_collection_calls, 1)
        self.assertEqual(fake.create_index_calls, 23)
        self.assertFalse(hasattr(fake, "update_aliases"))

    def test_config_extra_index_and_alias_drift_fail_closed(self):
        fake = FakeQdrantAdmin()
        initialize_collection(fake, _spec(), expected_alias_target=None)
        fake.dense_size = 3
        with self.assertRaisesRegex(QdrantBoundaryError, "collection_config_mismatch"):
            inspect_collection(fake, _spec(), expected_alias_target=None)
        fake.dense_size = 1024
        fake.extra_index = "unexpected"
        with self.assertRaisesRegex(QdrantBoundaryError, "payload_index_mismatch"):
            inspect_collection(fake, _spec(), expected_alias_target=None)
        fake.extra_index = None
        fake.alias_target = _spec().physical_name
        with self.assertRaisesRegex(QdrantBoundaryError, "alias_mismatch"):
            inspect_collection(fake, _spec(), expected_alias_target=None)

    def test_upstream_exception_is_reduced_to_safe_code(self):
        fake = FakeQdrantAdmin()
        fake.fail_alias = True
        with self.assertRaises(QdrantBoundaryError) as caught:
            inspect_collection(fake, _spec(), expected_alias_target=None)
        self.assertEqual(str(caught.exception), "qdrant_unavailable")
        self.assertNotIn("sensitive", str(caught.exception))


class InitializeCollectionCommandTests(SimpleTestCase):
    def _base_args(self):
        spec = _spec()
        return (
            "--model-fingerprint",
            MODEL_FINGERPRINT,
            "--idf-snapshot-sha256",
            IDF_SNAPSHOT_SHA256,
            "--build-number",
            "1",
            "--expected-compatibility-hash",
            spec.compatibility_hash,
            "--expected-alias-target",
            "absent",
        )

    def test_default_mode_is_offline_dry_run_with_no_client_or_alias_mutation(self):
        output = StringIO()
        with patch(
            "apps.knowledge.management.commands."
            "initialize_knowledge_vector_collection.create_sdk_admin_client"
        ) as factory:
            call_command(
                "initialize_knowledge_vector_collection",
                *self._base_args(),
                stdout=output,
            )
        factory.assert_not_called()
        value = output.getvalue()
        self.assertIn("result=dry_run", value)
        self.assertIn("payload_index_count=23", value)
        self.assertIn("alias_mutations=0", value)
        self.assertNotIn("endpoint", value)
        self.assertNotIn("api_key", value)

    def test_apply_requires_auditable_gates(self):
        with self.assertRaisesRegex(CommandError, "apply_requires_safe_actor_and_reason"):
            call_command(
                "initialize_knowledge_vector_collection",
                *self._base_args(),
                "--apply",
            )

    def test_apply_and_check_use_injected_admin_and_safe_output(self):
        fake = FakeQdrantAdmin()
        target = (
            "apps.knowledge.management.commands."
            "initialize_knowledge_vector_collection.Command._live_admin"
        )
        apply_output = StringIO()
        with patch(target, return_value=fake):
            call_command(
                "initialize_knowledge_vector_collection",
                *self._base_args(),
                "--apply",
                "--actor",
                "operator-1",
                "--reason",
                "wp202-init",
                stdout=apply_output,
            )
        self.assertIn("result=applied", apply_output.getvalue())
        self.assertIn("alias_mutations=0", apply_output.getvalue())

        check_output = StringIO()
        with patch(target, return_value=fake):
            call_command(
                "initialize_knowledge_vector_collection",
                *self._base_args(),
                "--check",
                stdout=check_output,
            )
        self.assertIn("result=check_ready", check_output.getvalue())

    def test_hash_mismatch_and_mode_conflict_fail_before_live_client(self):
        args = list(self._base_args())
        args[args.index(_spec().compatibility_hash)] = "0" * 64
        with self.assertRaisesRegex(CommandError, "compatibility_hash_mismatch"):
            call_command("initialize_knowledge_vector_collection", *args)
        with self.assertRaisesRegex(CommandError, "mode_conflict"):
            call_command(
                "initialize_knowledge_vector_collection",
                *self._base_args(),
                "--check",
                "--apply",
            )
