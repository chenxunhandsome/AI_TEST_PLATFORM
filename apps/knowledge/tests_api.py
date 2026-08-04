"""WP-201 action 10 API, flag, permission, and compatibility coverage."""

from __future__ import annotations

import hashlib
import inspect
from io import BytesIO
from unittest.mock import patch

from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import Resolver404, resolve, reverse
from rest_framework.parsers import MultiPartParser

from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts import ArtifactStorageAdapter
from apps.knowledge.contracts import BlockAttributes, Locator, ProcessingProfile
from apps.knowledge.ingestion.upload_security import (
    UploadIdempotencyConflictError,
    UploadReceipt,
    receive_upload,
)
from apps.knowledge.knowledge_models import KnowledgeChunk
from apps.projects.models import Project, ProjectMember
from apps.users.models import User


WRITE_ROOTS = {
    "knowledge_api": True,
    "upload_ingestion": True,
}
READ_ROOTS = {"knowledge_api": True}
FORBIDDEN_RESPONSE_KEYS = frozenset(
    {
        "checkpoint",
        "idempotency_key",
        "manifest",
        "parsed_manifest",
        "processing_profile",
        "quarantine_manifest",
        "raw_manifest",
        "stats",
        "storage_alias",
        "storage_key",
        "text",
    }
)


def _nested_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _nested_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _nested_keys(child)


def _processing_profile():
    return ProcessingProfile(
        security_policy_version="security/1.0",
        mime_policy_version="mime/1.0",
        parser_registry_version="parser-registry/1.0",
        parser_route_policy_version="parser-route/1.0",
        tokenizer_version="tokenizer/1.0",
        dlp_policy_version="dlp/1.0",
    ).model_dump(mode="json")


class KnowledgeAPIFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="knowledge-api-owner")
        cls.admin = User.objects.create_user(username="knowledge-api-admin")
        cls.viewer = User.objects.create_user(username="knowledge-api-viewer")
        cls.other_owner = User.objects.create_user(username="knowledge-api-other")
        cls.project = Project.objects.create(name="Knowledge API", owner=cls.owner)
        cls.other_project = Project.objects.create(
            name="Other Knowledge API",
            owner=cls.other_owner,
        )
        ProjectMember.objects.create(
            project=cls.project,
            user=cls.admin,
            role="admin",
        )
        ProjectMember.objects.create(
            project=cls.project,
            user=cls.viewer,
            role="viewer",
        )

    def upload_url(self, project=None):
        selected = self.project if project is None else project
        return f"{reverse('knowledge:upload')}?project_uid={selected.uid}"

    def read_url(self, name, *args, project=None):
        selected = self.project if project is None else project
        return f"{reverse(name, args=args)}?project_uid={selected.uid}"


class KnowledgeUploadAPITests(KnowledgeAPIFixtureMixin, TestCase):
    def test_write_gate_returns_404_before_multipart_parse_for_every_false_latch(self):
        configurations = (
            ({}, False),
            ({}, True),
            ({"knowledge_api": True}, False),
            ({"knowledge_api": True}, True),
            ({"upload_ingestion": True}, False),
            ({"upload_ingestion": True}, True),
            ({"knowledge_api": True, "upload_ingestion": True}, False),
        )

        for roots, secondary in configurations:
            with self.subTest(roots=roots, secondary=secondary):
                with override_settings(
                    AI_PLATFORM_FEATURE_FLAGS=roots,
                    KNOWLEDGE_INGESTION_V2_WRITE=secondary,
                ):
                    with patch.object(
                        MultiPartParser,
                        "parse",
                        side_effect=AssertionError("disabled upload body was parsed"),
                    ) as parser:
                        response = self.client.post(
                            self.upload_url(),
                            data=b"not-read",
                            content_type="multipart/form-data; boundary=disabled",
                        )

                self.assertEqual(response.status_code, 404)
                parser.assert_not_called()

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=WRITE_ROOTS,
        KNOWLEDGE_INGESTION_V2_WRITE=True,
    )
    def test_enabled_write_gate_returns_401_before_body_parse(self):
        with patch.object(
            MultiPartParser,
            "parse",
            side_effect=AssertionError("unauthenticated upload body was parsed"),
        ) as parser:
            response = self.client.post(
                self.upload_url(),
                data=b"not-read",
                content_type="multipart/form-data; boundary=unauthenticated",
            )

        self.assertEqual(response.status_code, 401)
        parser.assert_not_called()

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=WRITE_ROOTS,
        KNOWLEDGE_INGESTION_V2_WRITE=True,
    )
    def test_project_permission_is_checked_before_body_parse(self):
        self.client.force_login(self.other_owner)

        with patch.object(
            MultiPartParser,
            "parse",
            side_effect=AssertionError("forbidden upload body was parsed"),
        ) as parser:
            response = self.client.post(
                self.upload_url(),
                data=b"not-read",
                content_type="multipart/form-data; boundary=forbidden",
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"code": "knowledge_project_forbidden"})
        parser.assert_not_called()

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=WRITE_ROOTS,
        KNOWLEDGE_INGESTION_V2_WRITE=True,
    )
    def test_viewer_cannot_write_but_admin_can_receive_safe_202(self):
        self.client.force_login(self.viewer)
        denied = self.client.post(
            self.upload_url(),
            {"file": SimpleUploadedFile("denied.txt", b"denied")},
        )
        self.assertEqual(denied.status_code, 403)

        receipt = UploadReceipt(
            job_uid=generate_uuid7(),
            artifact_uid=generate_uuid7(),
            revision_uid=generate_uuid7(),
            status="queued",
            deduplicated=False,
        )
        self.client.force_login(self.admin)
        with patch(
            "apps.knowledge.api.views.receive_http_upload",
            return_value=receipt,
        ) as receiver, patch(
            "apps.knowledge.tasks.process_knowledge_ingestion.delay"
        ) as dispatcher:
            with self.captureOnCommitCallbacks(execute=True):
                accepted = self.client.post(
                    self.upload_url(),
                    {
                        "file": SimpleUploadedFile("../unsafe-name.txt", b"safe"),
                        "title": "Safe title",
                    },
                    HTTP_IDEMPOTENCY_KEY="client-value-never-returned",
                )

        self.assertEqual(accepted.status_code, 202)
        self.assertEqual(
            set(accepted.json()),
            {
                "job_uid",
                "artifact_uid",
                "revision_uid",
                "status_url",
                "deduplicated",
            },
        )
        self.assertEqual(accepted.json()["job_uid"], str(receipt.job_uid))
        self.assertNotIn("client-value-never-returned", accepted.content.decode())
        receiver.assert_called_once()
        call = receiver.call_args.kwargs
        self.assertEqual(call["project"], self.project)
        self.assertEqual(call["requested_by"], self.admin)
        dispatcher.assert_called_once()
        task_args = dispatcher.call_args.args
        self.assertEqual(task_args[:2], (str(receipt.job_uid), receipt.version))
        self.assertRegex(task_args[2], r"^knowledge-upload-[0-9a-f-]{36}$")

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=WRITE_ROOTS,
        KNOWLEDGE_INGESTION_V2_WRITE=True,
    )
    def test_idempotency_conflict_is_fixed_409_without_echo(self):
        self.client.force_login(self.owner)
        raw_key = "sensitive-client-idempotency-value"
        with patch(
            "apps.knowledge.api.views.receive_http_upload",
            side_effect=UploadIdempotencyConflictError(),
        ):
            response = self.client.post(
                self.upload_url(),
                {"file": SimpleUploadedFile("safe.txt", b"safe")},
                HTTP_IDEMPOTENCY_KEY=raw_key,
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"code": "knowledge_idempotency_conflict"})
        self.assertNotIn(raw_key, response.content.decode())

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=WRITE_ROOTS,
        KNOWLEDGE_INGESTION_V2_WRITE=True,
        KNOWLEDGE_INGESTION_MAX_UPLOAD_BYTES=4,
    )
    def test_file_limit_is_fixed_413_without_invoking_receiver(self):
        self.client.force_login(self.owner)
        with patch("apps.knowledge.api.views.receive_http_upload") as receiver:
            response = self.client.post(
                self.upload_url(),
                {"file": SimpleUploadedFile("large.txt", b"12345")},
            )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json(), {"code": "knowledge_upload_too_large"})
        receiver.assert_not_called()


class KnowledgeReadAPITests(KnowledgeAPIFixtureMixin, TestCase):
    def setUp(self):
        storage = InMemoryStorage()
        adapter = ArtifactStorageAdapter(storage_resolver=lambda _alias: storage)
        self.receipt = receive_upload(
            stream=BytesIO(b"safe knowledge body"),
            filename="safe.txt",
            title="Safe knowledge",
            processing_profile=_processing_profile(),
            project=self.project,
            requested_by=self.owner,
            quarantine_storage=adapter,
            config=self._config(),
        )
        self.job = self.project.knowledge_ingestion_jobs.get(uid=self.receipt.job_uid)
        self.revision = self.job.revision
        self.chunk = KnowledgeChunk.objects.create(
            project=self.project,
            revision=self.revision,
            ordinal=0,
            chunk_kind="leaf",
            structural_path="/document:0:doc/paragraph:0:body",
            text="body-that-must-not-be-returned",
            source_text_hash=hashlib.sha256(b"source-body").hexdigest(),
            token_count=5,
            locator=Locator(page=1).model_dump(mode="json"),
            attributes=BlockAttributes().model_dump(mode="json"),
            derived=False,
        )

    @staticmethod
    def _config():
        from apps.knowledge.ingestion.upload_security import UploadIngestionConfig

        return UploadIngestionConfig(
            max_upload_bytes=64,
            quarantine_alias="knowledge_quarantine",
            permanent_alias="knowledge_raw",
        )

    def test_read_gate_is_independent_and_returns_404(self):
        self.client.force_login(self.owner)
        url = self.read_url("knowledge:sync-job-detail", self.job.uid)

        configurations = (
            ({}, False),
            ({}, True),
            ({"knowledge_api": True}, False),
        )
        for roots, secondary in configurations:
            with self.subTest(roots=roots, secondary=secondary):
                with override_settings(
                    AI_PLATFORM_FEATURE_FLAGS=roots,
                    KNOWLEDGE_INGESTION_V2_READ=secondary,
                ):
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 404)

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=READ_ROOTS,
        KNOWLEDGE_INGESTION_V2_READ=True,
    )
    def test_enabled_read_gate_requires_authentication(self):
        response = self.client.get(
            self.read_url("knowledge:sync-job-detail", self.job.uid)
        )
        self.assertEqual(response.status_code, 401)

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=READ_ROOTS,
        KNOWLEDGE_INGESTION_V2_READ=True,
    )
    def test_job_detail_is_project_scoped_and_safe(self):
        self.client.force_login(self.owner)
        response = self.client.get(
            self.read_url("knowledge:sync-job-detail", self.job.uid)
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["uid"], str(self.job.uid))
        self.assertTrue(FORBIDDEN_RESPONSE_KEYS.isdisjoint(_nested_keys(response.json())))

        self.client.force_login(self.other_owner)
        cross_project = self.client.get(
            self.read_url(
                "knowledge:sync-job-detail",
                self.job.uid,
                project=self.other_project,
            )
        )
        self.assertEqual(cross_project.status_code, 404)
        self.assertEqual(cross_project.json(), {"code": "knowledge_resource_not_found"})

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=READ_ROOTS,
        KNOWLEDGE_INGESTION_V2_READ=True,
    )
    def test_pending_artifact_is_hidden_and_history_requires_audit_role(self):
        self.client.force_login(self.owner)
        artifact_list = self.client.get(reverse("knowledge:artifact-list"), {
            "project_uid": str(self.project.uid),
        })
        self.assertEqual(artifact_list.status_code, 200)
        self.assertEqual(artifact_list.json(), {"results": []})

        owner_history = self.client.get(
            self.read_url(
                "knowledge:artifact-revisions",
                self.receipt.artifact_uid,
            )
        )
        self.assertEqual(owner_history.status_code, 200)
        self.assertEqual(len(owner_history.json()["results"]), 1)
        self.assertTrue(
            FORBIDDEN_RESPONSE_KEYS.isdisjoint(_nested_keys(owner_history.json()))
        )

        self.client.force_login(self.viewer)
        viewer_history = self.client.get(
            self.read_url(
                "knowledge:artifact-revisions",
                self.receipt.artifact_uid,
            )
        )
        self.assertEqual(viewer_history.status_code, 200)
        self.assertEqual(viewer_history.json(), {"results": []})

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS=READ_ROOTS,
        KNOWLEDGE_INGESTION_V2_READ=True,
    )
    def test_revision_and_chunk_uid_guesses_are_scoped_and_never_return_text(self):
        self.client.force_login(self.owner)
        revision = self.client.get(
            self.read_url("knowledge:revision-detail", self.revision.uid)
        )
        chunk = self.client.get(
            self.read_url("knowledge:chunk-detail", self.chunk.uid)
        )

        self.assertEqual(revision.status_code, 200)
        self.assertEqual(chunk.status_code, 200)
        self.assertNotIn("body-that-must-not-be-returned", chunk.content.decode())
        self.assertTrue(FORBIDDEN_RESPONSE_KEYS.isdisjoint(_nested_keys(chunk.json())))

        self.client.force_login(self.viewer)
        viewer_hidden = self.client.get(
            self.read_url("knowledge:chunk-detail", self.chunk.uid)
        )
        self.assertEqual(viewer_hidden.status_code, 404)

        self.client.force_login(self.other_owner)
        hidden = self.client.get(
            self.read_url(
                "knowledge:chunk-detail",
                self.chunk.uid,
                project=self.other_project,
            )
        )
        self.assertEqual(hidden.status_code, 404)


class KnowledgeLegacyCompatibilityTests(TestCase):
    def test_new_api_does_not_import_or_route_to_legacy_parsers(self):
        from apps.knowledge.api import views

        source = inspect.getsource(views)
        self.assertNotIn("apps.requirement_analysis", source)
        self.assertNotIn("apps.ui_automation", source)
        self.assertNotIn("DocumentProcessor", source)
        self.assertNotIn("parse_uploaded_case_source", source)

    def test_remote_source_api_remains_unregistered(self):
        with self.assertRaises(Resolver404):
            resolve("/api/knowledge/sources/")
