"""Contract and rejection-path tests for ArtifactManifest v1."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase
from pydantic import ValidationError

from apps.knowledge.artifacts.manifest import (
    ARTIFACT_HARD_MAX_BYTES,
    CONTENT_TYPE_PATTERN,
    MANIFEST_SCHEMA_VERSION,
    SHA256_PATTERN,
    STORAGE_ALIAS_PATTERN,
    ArtifactManifest,
    ArtifactType,
    derive_storage_key,
)


PROJECT_UID = "0190a11c-8c9d-7a6b-8c4d-1234567890ab"
ARTIFACT_UID = "0190a11c-8c9d-7a6b-9c4d-1234567890ab"
OTHER_ARTIFACT_UID = "0190a11c-8c9d-7a6b-ac4d-1234567890ab"
DIGEST = "ab" * 32
CREATED_AT = datetime(2026, 7, 17, 7, 30, tzinfo=timezone.utc)


def manifest_data(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "artifact_uid": ARTIFACT_UID,
        "project_uid": PROJECT_UID,
        "artifact_type": ArtifactType.REPORT,
        "storage_alias": "default",
        "storage_key": derive_storage_key(
            project_uid=PROJECT_UID,
            artifact_type=ArtifactType.REPORT,
            artifact_uid=ARTIFACT_UID,
            sha256=DIGEST,
        ),
        "sha256": DIGEST,
        "size_bytes": 42,
        "content_type": "application/vnd.testhub.report+json",
        "created_at": CREATED_AT,
    }
    data.update(overrides)
    return data


class ArtifactManifestContractTests(SimpleTestCase):
    def test_artifact_type_is_the_complete_closed_set(self):
        self.assertEqual(
            [item.value for item in ArtifactType],
            [
                "source_raw",
                "source_parsed",
                "attachment",
                "dom_snapshot",
                "screenshot",
                "trace",
                "video",
                "report",
                "context_bundle",
                "model_response",
                "other",
            ],
        )

    def test_valid_manifest_is_typed_and_frozen(self):
        manifest = ArtifactManifest.model_validate(manifest_data())

        self.assertIsInstance(manifest.artifact_uid, uuid.UUID)
        self.assertEqual(manifest.artifact_uid.version, 7)
        self.assertEqual(manifest.artifact_type, ArtifactType.REPORT)
        self.assertEqual(manifest.created_at.tzinfo, timezone.utc)
        with self.assertRaises(ValidationError):
            manifest.size_bytes = 43

    def test_json_round_trip_is_lossless_and_uses_utc_z(self):
        manifest = ArtifactManifest.model_validate(manifest_data())

        encoded = manifest.model_dump_json()
        restored = ArtifactManifest.model_validate_json(encoded)

        self.assertEqual(restored, manifest)
        self.assertEqual(json.loads(encoded)["created_at"], "2026-07-17T07:30:00Z")

    def test_json_schema_exposes_the_v1_constraints(self):
        schema = ArtifactManifest.model_json_schema()
        properties = schema["properties"]

        self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(properties["schema_version"]["const"], MANIFEST_SCHEMA_VERSION)
        self.assertEqual(schema["$defs"]["ArtifactType"]["enum"], [item.value for item in ArtifactType])
        self.assertEqual(properties["storage_alias"]["pattern"], STORAGE_ALIAS_PATTERN)
        self.assertEqual(properties["sha256"]["pattern"], SHA256_PATTERN)
        self.assertEqual(properties["content_type"]["pattern"], CONTENT_TYPE_PATTERN)
        self.assertEqual(properties["content_type"]["maxLength"], 127)
        self.assertEqual(properties["size_bytes"]["minimum"], 0)
        self.assertEqual(properties["size_bytes"]["maximum"], ARTIFACT_HARD_MAX_BYTES)
        self.assertEqual(
            set(properties),
            {
                "schema_version",
                "artifact_uid",
                "project_uid",
                "artifact_type",
                "storage_alias",
                "storage_key",
                "sha256",
                "size_bytes",
                "content_type",
                "created_at",
            },
        )

    def test_storage_key_derivation_is_stable_and_has_no_filename_segment(self):
        first = derive_storage_key(
            project_uid=PROJECT_UID,
            artifact_type="report",
            artifact_uid=ARTIFACT_UID,
            sha256=DIGEST,
        )
        second = derive_storage_key(
            project_uid=uuid.UUID(PROJECT_UID),
            artifact_type=ArtifactType.REPORT,
            artifact_uid=uuid.UUID(ARTIFACT_UID),
            sha256=DIGEST,
        )

        self.assertEqual(first, second)
        self.assertEqual(
            first,
            f"projects/{PROJECT_UID}/artifacts/report/{ARTIFACT_UID}/{DIGEST}",
        )
        self.assertNotIn("report.json", first)


class ArtifactManifestRejectionTests(SimpleTestCase):
    def assert_manifest_rejected(self, **overrides: object) -> None:
        with self.assertRaises(ValidationError):
            ArtifactManifest.model_validate(manifest_data(**overrides))

    def test_rejects_wrong_schema_version_and_unknown_artifact_type(self):
        self.assert_manifest_rejected(schema_version="artifact-manifest/2.0")
        self.assert_manifest_rejected(artifact_type="archive")

    def test_rejects_non_v7_and_noncanonical_uuid_inputs_before_normalization(self):
        invalid_values: list[object] = [
            str(uuid.uuid4()),
            uuid.uuid4(),
            ARTIFACT_UID.upper(),
            ARTIFACT_UID.replace("-", ""),
            "{" + ARTIFACT_UID + "}",
            " " + ARTIFACT_UID,
            ARTIFACT_UID + " ",
        ]

        for field_name in ("artifact_uid", "project_uid"):
            for value in invalid_values:
                with self.subTest(field=field_name, value_type=type(value).__name__, value=str(value)):
                    self.assert_manifest_rejected(**{field_name: value})

    def test_rejects_invalid_storage_aliases(self):
        for value in ("", "Default", "1default", "default.store", "default/store", "a" * 65):
            with self.subTest(value=value):
                self.assert_manifest_rejected(storage_alias=value)

    def test_rejects_invalid_sha256_values(self):
        for value in (DIGEST.upper(), "g" * 64, "a" * 63, "a" * 65):
            with self.subTest(value=value):
                self.assert_manifest_rejected(sha256=value)

    def test_rejects_non_integer_or_out_of_range_sizes(self):
        for value in (True, False, -1, ARTIFACT_HARD_MAX_BYTES + 1, "42", 42.0):
            with self.subTest(value=value):
                self.assert_manifest_rejected(size_bytes=value)

    def test_rejects_noncanonical_content_types(self):
        invalid_values = (
            "Application/json",
            "application/json; charset=utf-8",
            "application /json",
            "application/ json",
            "application\n/json",
            "application-json",
            "a/" + "b" * 126,
        )
        for value in invalid_values:
            with self.subTest(value=repr(value)):
                self.assert_manifest_rejected(content_type=value)

    def test_rejects_naive_and_non_utc_created_at(self):
        self.assert_manifest_rejected(created_at=datetime(2026, 7, 17, 7, 30))
        self.assert_manifest_rejected(
            created_at=datetime(2026, 7, 17, 15, 30, tzinfo=timezone(timedelta(hours=8)))
        )

    def test_rejects_every_noncanonical_storage_key_variant(self):
        canonical = str(manifest_data()["storage_key"])
        other_valid_shape = derive_storage_key(
            project_uid=PROJECT_UID,
            artifact_type=ArtifactType.REPORT,
            artifact_uid=OTHER_ARTIFACT_UID,
            sha256=DIGEST,
        )
        invalid_values = (
            canonical.replace("/artifacts/", "/../artifacts/"),
            canonical.replace("/artifacts/", "\\artifacts\\"),
            "/" + canonical,
            canonical.replace("/artifacts/", "//artifacts/"),
            canonical.replace("/artifacts/", "/%2e%2e/artifacts/"),
            canonical + "\n",
            "prefix/" + canonical,
            canonical + "/suffix",
            other_valid_shape,
        )
        for value in invalid_values:
            with self.subTest(value=repr(value)):
                self.assert_manifest_rejected(storage_key=value)

    def test_rejects_extra_fields_including_original_filename(self):
        self.assert_manifest_rejected(original_filename="report.json")
