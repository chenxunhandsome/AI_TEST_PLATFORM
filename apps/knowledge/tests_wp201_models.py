"""WP-201 action 4 model, constraint, and immutability coverage."""

from __future__ import annotations

import hashlib

from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from apps.core.models import (
    SecretProvider,
    SecretPurpose,
    SecretRef,
    SecretScope,
    SecretStatus,
)
from apps.knowledge.contracts import (
    ACLSnapshot,
    BlockAttributes,
    IngestionCheckpoint,
    IngestionStage,
    IngestionStats,
    Locator,
    ProcessingProfile,
    StructuralPathSegment,
    canonical_structural_path,
    compute_chunk_uid,
    compute_revision_identity_hash,
)
from apps.knowledge.models import (
    ArtifactRevision,
    IngestionJob,
    KnowledgeArtifact,
    KnowledgeChunk,
    KnowledgeSource,
    SourceSyncCursor,
)
from apps.projects.models import Project
from apps.users.models import User


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class WP201ModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="wp201-model-owner")
        cls.project = Project.objects.create(name="WP-201 Project", owner=cls.owner)
        cls.other_project = Project.objects.create(name="WP-201 Other", owner=cls.owner)

    def setUp(self):
        self.sequence = 0

    def label(self, prefix: str) -> str:
        self.sequence += 1
        return f"{prefix}-{self.sequence}"

    def profile(self, **overrides) -> dict[str, object]:
        values = {
            "security_policy_version": "security/1.0",
            "mime_policy_version": "mime/1.0",
            "parser_registry_version": "parser-registry/1.0",
            "parser_route_policy_version": "parser-route/1.0",
            "tokenizer_version": "tokenizer/1.0",
            "dlp_policy_version": "dlp/1.0",
        }
        values.update(overrides)
        return ProcessingProfile(**values).model_dump(mode="json")

    def source(self, *, project=None, source_type="upload", **overrides):
        project = project or self.project
        if source_type == "upload" and not overrides:
            existing = KnowledgeSource.objects.filter(
                project=project,
                source_type="upload",
                source_key="manual_upload",
            ).first()
            if existing is not None:
                return existing
        values = {
            "project": project,
            "source_type": source_type,
            "source_key": "manual_upload" if source_type == "upload" else self.label("source"),
            "display_name": "Manual upload" if source_type == "upload" else "Remote source",
            "status": "active",
            "created_by": self.owner,
        }
        values.update(overrides)
        return KnowledgeSource.objects.create(**values)

    def artifact(self, *, source=None, project=None, **overrides):
        source = source or self.source(project=project)
        project = project or source.project
        values = {
            "project": project,
            "source": source,
            "external_id": self.label("external"),
            "artifact_kind": "document",
            "title": "  Governed   document  ",
            "acl_mode": "project",
            "acl_snapshot": ACLSnapshot(mode="project", entries=()).model_dump(mode="json"),
            "created_by": self.owner,
        }
        values.update(overrides)
        return KnowledgeArtifact.objects.create(**values)

    def revision(self, *, artifact=None, project=None, **overrides):
        artifact = artifact or self.artifact(project=project)
        project = project or artifact.project
        values = {
            "project": project,
            "artifact": artifact,
            "revision_number": 1,
            "raw_content_hash": digest(self.label("raw")),
            "raw_size": 12,
            "processing_profile": self.profile(),
            "display_filename": "../spec.txt",
            "created_by": self.owner,
        }
        values.update(overrides)
        return ArtifactRevision.objects.create(**values)

    def chunk(self, *, revision=None, project=None, ordinal=0, parent=None, **overrides):
        revision = revision or self.revision(project=project)
        project = project or revision.project
        path = canonical_structural_path(
            (
                StructuralPathSegment(
                    segment_type="paragraph",
                    source_ordinal=ordinal,
                    value=f"Paragraph {ordinal}",
                ),
            )
        )
        values = {
            "project": project,
            "revision": revision,
            "ordinal": ordinal,
            "parent": parent,
            "chunk_kind": "leaf",
            "structural_path": path,
            "text": f"Searchable text {ordinal}",
            "source_text_hash": digest(f"source:{ordinal}"),
            "token_count": 4,
            "locator": Locator(paragraph=ordinal).model_dump(mode="json"),
            "attributes": BlockAttributes().model_dump(mode="json"),
            "derived": False,
        }
        values.update(overrides)
        return KnowledgeChunk.objects.create(**values)

    def job(self, *, source=None, project=None, artifact=None, revision=None, **overrides):
        source = source or self.source(project=project)
        project = project or source.project
        values = {
            "project": project,
            "source": source,
            "artifact": artifact,
            "revision": revision,
            "requested_by": self.owner,
            "job_type": "upload",
            "request_fingerprint": digest(self.label("request")),
        }
        values.update(overrides)
        return IngestionJob.objects.create(**values)

    def test_six_core_models_are_public_and_chunk_has_no_qdrant_field(self):
        models = {
            KnowledgeSource,
            SourceSyncCursor,
            KnowledgeArtifact,
            ArtifactRevision,
            KnowledgeChunk,
            IngestionJob,
        }
        self.assertEqual(len(models), 6)
        self.assertNotIn("qdrant_point_id", {field.name for field in KnowledgeChunk._meta.fields})

    def test_source_derives_config_hash_and_requires_versioned_config_change(self):
        source = self.source(scope_config={"space": "P331"})
        self.assertRegex(source.config_hash, r"^[0-9a-f]{64}$")
        original_hash = source.config_hash
        source.scope_config = {"space": "PIMC"}
        with self.assertRaises(ValidationError):
            source.save()
        source.config_version += 1
        source.save()
        self.assertNotEqual(source.config_hash, original_hash)
        with self.assertRaises(ValidationError):
            KnowledgeSource.objects.filter(pk=source.pk).update(config_hash="0" * 64)

    def test_upload_source_and_source_auth_are_fail_closed(self):
        with self.assertRaises(ValidationError):
            self.source(base_url="https://example.invalid")
        secret = SecretRef.objects.create(
            project=self.other_project,
            scope=SecretScope.PROJECT,
            name="Source ref",
            purpose=SecretPurpose.SOURCE,
            provider=SecretProvider.ENVIRONMENT,
            locator="WP201_SOURCE_REF",
            status=SecretStatus.ACTIVE,
            created_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            self.source(source_type="jira", auth_ref=secret)

    def test_cursor_rejects_upload_cross_project_and_requires_cas_increment(self):
        upload = self.source()
        with self.assertRaises(ValidationError):
            SourceSyncCursor.objects.create(
                project=self.project,
                source=upload,
                cursor_schema_version="upload/1.0",
                cursor={},
            )
        remote = self.source(source_type="jira")
        cursor = SourceSyncCursor.objects.create(
            project=self.project,
            source=remote,
            cursor_schema_version="jira/1.0",
            cursor={"offset": 0},
        )
        self.assertRegex(cursor.cursor_hash, r"^[0-9a-f]{64}$")
        cursor.cursor = {"offset": 1}
        with self.assertRaises(ValidationError):
            cursor.save()
        cursor.version = 2
        cursor.save()
        with self.assertRaises(ValidationError):
            SourceSyncCursor.objects.create(
                project=self.other_project,
                source=self.source(source_type="confluence"),
                cursor_schema_version="confluence/1.0",
                cursor={},
            )

    def test_artifact_derives_external_and_acl_hash_and_freezes_identity(self):
        artifact = self.artifact(external_id="jira:PIMC-1")
        self.assertEqual(artifact.external_id_hash, digest("jira:PIMC-1"))
        self.assertRegex(artifact.acl_hash, r"^[0-9a-f]{64}$")
        self.assertEqual(artifact.title, "Governed document")
        artifact.external_id = "jira:PIMC-2"
        with self.assertRaises(ValidationError):
            artifact.save()
        with self.assertRaises(ValidationError):
            KnowledgeArtifact.objects.filter(pk=artifact.pk).update(next_revision_number=2)

    def test_revision_persists_profile_snapshot_and_server_derived_identity(self):
        revision = self.revision()
        profile = ProcessingProfile.model_validate(revision.processing_profile)
        self.assertEqual(revision.processing_profile_hash, profile.canonical_hash)
        self.assertEqual(
            revision.identity_hash,
            compute_revision_identity_hash(
                raw_content_sha256=revision.raw_content_hash,
                processing_profile_sha256=revision.processing_profile_hash,
            ),
        )
        self.assertEqual(revision.display_filename, "spec.txt")
        revision.processing_profile = self.profile(dlp_policy_version="dlp/2.0")
        with self.assertRaises(ValidationError):
            revision.save()

    def test_revision_write_once_and_ready_evidence_are_enforced(self):
        revision = self.revision(detected_mime="text/plain")
        revision.detected_mime = "application/pdf"
        with self.assertRaises(ValidationError):
            revision.save()
        with self.assertRaises(ValidationError):
            self.revision(revision_number=2, status="chunks_ready")
        with self.assertRaises(ValidationError):
            ArtifactRevision.objects.filter(pk=revision.pk).update(raw_manifest={})

    def test_chunk_identity_parent_rules_and_full_immutability(self):
        revision = self.revision()
        parent = self.chunk(revision=revision, ordinal=0)
        child = self.chunk(revision=revision, ordinal=1, parent=parent)
        self.assertEqual(child.search_text_hash, digest("Searchable text 1"))
        self.assertEqual(
            child.uid,
            compute_chunk_uid(
                chunk_kind=child.chunk_kind,
                revision_uid=str(revision.uid),
                search_text_sha256=child.search_text_hash,
                structural_path=child.structural_path,
            ),
        )
        child.text = "Changed text"
        with self.assertRaises(ValidationError):
            child.save()
        with self.assertRaises(ValidationError):
            KnowledgeChunk.objects.filter(pk=child.pk).update(text="Changed")
        with self.assertRaises(ValidationError):
            child.delete()

    def test_chunk_rejects_cross_revision_or_late_parent(self):
        first_revision = self.revision()
        second_revision = self.revision(artifact=self.artifact(), revision_number=1)
        parent = self.chunk(revision=first_revision, ordinal=2)
        with self.assertRaises(ValidationError):
            self.chunk(revision=second_revision, ordinal=1, parent=parent)
        with self.assertRaises(ValidationError):
            self.chunk(revision=first_revision, ordinal=1, parent=parent)

    def test_job_derives_checkpoint_stats_hashes_and_freezes_request_identity(self):
        job = self.job()
        self.assertRegex(job.checkpoint_hash, r"^[0-9a-f]{64}$")
        self.assertRegex(job.stats_hash, r"^[0-9a-f]{64}$")
        job.request_fingerprint = digest("other-request")
        with self.assertRaises(ValidationError):
            job.save()
        with self.assertRaises(ValidationError):
            IngestionJob.objects.filter(pk=job.pk).update(checkpoint_hash="0" * 64)

    def test_job_cross_ownership_checkpoint_and_lease_fail_closed(self):
        source = self.source()
        artifact = self.artifact(source=source)
        revision = self.revision(artifact=artifact)
        with self.assertRaises(ValidationError):
            self.job(source=source, project=self.other_project)
        with self.assertRaises(ValidationError):
            self.job(
                source=source,
                artifact=artifact,
                revision=revision,
                stage="parsed",
            )
        with self.assertRaises(ValidationError):
            self.job(status="running")

    def test_job_accepts_strict_matching_checkpoint_and_stats(self):
        checkpoint = IngestionCheckpoint(
            stage=IngestionStage.PARSED,
            expected_version=2,
        ).model_dump(mode="json")
        stats = IngestionStats(blocks_parsed=12).model_dump(mode="json")
        job = self.job(stage="parsed", version=2, checkpoint=checkpoint, stats=stats)
        self.assertEqual(job.checkpoint["stage"], "parsed")
        self.assertEqual(job.stats["blocks_parsed"], 12)

    def test_protected_foreign_keys_preserve_governance_history(self):
        source = self.source()
        artifact = self.artifact(source=source)
        revision = self.revision(artifact=artifact)
        self.chunk(revision=revision)
        self.job(source=source, artifact=artifact, revision=revision)
        with self.assertRaises(ProtectedError):
            source.delete()
