"""Inert WP-201 knowledge persistence models.

The module owns schema validation only.  It deliberately contains no upload,
storage, scanner, parser, Celery, network, or state-machine execution path.
"""

from __future__ import annotations

import hashlib
import re
import uuid

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models
from django.utils import timezone

from apps.core.identifiers import generate_uuid7
from apps.core.models import SecretPurpose, SecretScope, SecretStatus
from apps.knowledge.artifacts.manifest import ArtifactType
from apps.knowledge.contracts import (
    ACLMode,
    ArtifactKind,
    ArtifactStatus,
    ChunkKind,
    CONTENT_TYPE_PATTERN,
    IngestionJobStatus,
    IngestionJobType,
    IngestionStage,
    KnowledgeContractValidationError,
    MAX_RAW_CONTENT_BYTES,
    RevisionStatus,
    SAFE_VERSION_PATTERN,
    SourceStatus,
    SourceType,
    canonical_chunk_identity,
    canonical_json_bytes,
    canonicalize_title,
    compute_chunk_uid,
    compute_revision_identity_hash,
)
from apps.knowledge.model_support import (
    CURSOR_SCHEMA_PATTERN,
    DIGEST_PATTERN,
    IDENTIFIER_PATTERN,
    SOURCE_KEY_PATTERN,
    ImmutableIdentityManager,
    ImmutableIdentityMixin,
    ImmutableRecordManager,
    canonical_safe_url,
    compute_source_config_hash,
    compute_utf8_hash,
    default_acl_snapshot,
    default_block_attributes,
    default_checkpoint,
    default_scope_config,
    default_stats,
    default_sync_policy,
    fixed_validation_error,
    include_update_fields,
    parse_uuid4_field,
    parse_uuid7_field,
    sanitize_display_filename,
    validate_acl_snapshot,
    validate_block_attributes,
    validate_checkpoint,
    validate_content_text,
    validate_cursor_schema,
    validate_digest,
    validate_identifier,
    validate_locator,
    validate_manifest,
    validate_processing_profile,
    validate_safe_json,
    validate_safe_text,
    validate_source_key,
    validate_stats,
)


_CONTENT_TYPE_RE = re.compile(CONTENT_TYPE_PATTERN, re.ASCII)
_VERSION_RE = re.compile(SAFE_VERSION_PATTERN, re.ASCII)
_CURRENT_REVISION_STATUSES = (
    RevisionStatus.CHUNKS_READY.value,
    RevisionStatus.INDEXING.value,
    RevisionStatus.READY.value,
    RevisionStatus.DEGRADED.value,
)
_TERMINAL_JOB_STATUSES = (
    IngestionJobStatus.CANCELLED.value,
    IngestionJobStatus.SUCCEEDED.value,
    IngestionJobStatus.FAILED.value,
    IngestionJobStatus.DEAD_LETTER.value,
)
_LEASE_JOB_STATUSES = (
    IngestionJobStatus.RUNNING.value,
    IngestionJobStatus.PAUSE_REQUESTED.value,
    IngestionJobStatus.CANCEL_REQUESTED.value,
)


def _choices(enum_type) -> tuple[tuple[str, str], ...]:
    return tuple((item.value, item.value.replace("_", " ").title()) for item in enum_type)


def _parse_closed(enum_type, value: object, field: str) -> str:
    try:
        return enum_type.parse(value).value
    except KnowledgeContractValidationError:
        raise fixed_validation_error(field, "Closed value is invalid.") from None


def _validate_version(value: object, field: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if type(value) is str and _VERSION_RE.fullmatch(value) is not None:
        return value
    raise fixed_validation_error(field, "Version value is invalid.")


def _project_uid(instance, field: str = "project"):
    if instance.project_id is None:
        raise fixed_validation_error(field, "Project is required.")
    try:
        return instance.project.uid
    except ObjectDoesNotExist:
        raise fixed_validation_error(field, "Project is unavailable.") from None


class KnowledgeSource(ImmutableIdentityMixin, models.Model):
    _IMMUTABLE_IDENTITY_FIELDS = (
        "project_id",
        "source_type",
        "source_key",
        "created_by_id",
    )
    _BULK_PROTECTED_FIELDS = (
        "display_name",
        "status",
        "base_url",
        "auth_ref_id",
        "scope_config",
        "sync_policy",
        "config_hash",
        "config_version",
        "tombstoned_at",
    )
    _STRICT_INTEGER_FIELDS = ("config_version",)
    _IMMUTABLE_ERROR_FIELD = "source_key"

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.PROTECT,
        related_name="knowledge_sources",
    )
    source_type = models.CharField(max_length=16, choices=_choices(SourceType))
    source_key = models.CharField(max_length=255)
    display_name = models.CharField(max_length=255)
    status = models.CharField(
        max_length=16,
        choices=_choices(SourceStatus),
        default=SourceStatus.DRAFT.value,
    )
    base_url = models.URLField(max_length=2_048, null=True, blank=True)
    auth_ref = models.ForeignKey(
        "core.SecretRef",
        on_delete=models.PROTECT,
        related_name="knowledge_sources",
        null=True,
        blank=True,
    )
    scope_config = models.JSONField(default=default_scope_config, blank=True)
    sync_policy = models.JSONField(default=default_sync_policy, blank=True)
    config_hash = models.CharField(max_length=64, editable=False, blank=True)
    config_version = models.PositiveBigIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_knowledge_sources",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    tombstoned_at = models.DateTimeField(null=True, blank=True)

    objects = ImmutableIdentityManager()

    class Meta:
        db_table = "knowledge_sources"
        ordering = ["created_at", "uid"]
        indexes = [
            models.Index(fields=["project", "status"], name="kn_source_project_idx"),
            models.Index(fields=["source_type", "status"], name="kn_source_type_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "source_type", "source_key"],
                name="kn_source_identity_uq",
            ),
            models.CheckConstraint(
                check=models.Q(source_type__in=[item.value for item in SourceType]),
                name="kn_source_type_ck",
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in SourceStatus]),
                name="kn_source_status_ck",
            ),
            models.CheckConstraint(
                check=models.Q(source_key__regex=SOURCE_KEY_PATTERN),
                name="kn_source_key_ck",
            ),
            models.CheckConstraint(
                check=models.Q(config_hash__regex=DIGEST_PATTERN),
                name="kn_source_hash_ck",
            ),
            models.CheckConstraint(
                check=models.Q(config_version__gte=1),
                name="kn_source_version_ck",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        source_type=SourceType.UPLOAD.value,
                        source_key="manual_upload",
                        base_url__isnull=True,
                        auth_ref__isnull=True,
                    )
                    | ~models.Q(source_type=SourceType.UPLOAD.value)
                ),
                name="kn_source_upload_ck",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=SourceStatus.TOMBSTONED.value,
                        tombstoned_at__isnull=False,
                    )
                    | (
                        ~models.Q(status=SourceStatus.TOMBSTONED.value)
                        & models.Q(tombstoned_at__isnull=True)
                    )
                ),
                name="kn_source_tombstone_ck",
            ),
        ]

    def clean(self):
        super().clean()
        self.source_type = _parse_closed(SourceType, self.source_type, "source_type")
        self.status = _parse_closed(SourceStatus, self.status, "status")
        self.source_key = validate_source_key(self.source_key)
        self.display_name = validate_safe_text(
            self.display_name,
            "display_name",
            max_bytes=255,
        )
        self.base_url = canonical_safe_url(self.base_url, "base_url")
        self.scope_config = validate_safe_json(self.scope_config, "scope_config")
        self.sync_policy = validate_safe_json(self.sync_policy, "sync_policy")
        if self.source_type == SourceType.UPLOAD.value:
            if self.source_key != "manual_upload" or self.base_url is not None or self.auth_ref_id is not None:
                raise fixed_validation_error("source_type", "Upload source identity is invalid.")
        if self.auth_ref_id is not None:
            try:
                auth_ref = self.auth_ref
            except ObjectDoesNotExist:
                raise fixed_validation_error("auth_ref", "Source credential reference is unavailable.") from None
            if (
                auth_ref.scope != SecretScope.PROJECT
                or auth_ref.project_id != self.project_id
                or auth_ref.purpose != SecretPurpose.SOURCE
                or auth_ref.status != SecretStatus.ACTIVE
            ):
                raise fixed_validation_error("auth_ref", "Source credential reference is invalid.")
        if (self.status == SourceStatus.TOMBSTONED.value) != (self.tombstoned_at is not None):
            raise fixed_validation_error("tombstoned_at", "Source tombstone state is invalid.")
        self.config_hash = compute_source_config_hash(
            source_type=self.source_type,
            base_url=self.base_url,
            scope_config=self.scope_config,
            sync_policy=self.sync_policy,
        )

    def _validate_config_version(self, *, using: str | None = None) -> None:
        persisted = self.persisted_values(
            "base_url",
            "auth_ref_id",
            "scope_config",
            "sync_policy",
            "config_version",
            using=using,
        )
        if persisted is None:
            return
        changed = any(
            getattr(self, field) != persisted[field]
            for field in ("base_url", "auth_ref_id", "scope_config", "sync_policy")
        )
        expected = persisted["config_version"] + 1 if changed else persisted["config_version"]
        if self.config_version != expected:
            raise fixed_validation_error("config_version", "Source config version is invalid.")

    def save(self, *args, **kwargs):
        self.uid = parse_uuid7_field(self.uid, "uid", "Knowledge source UID")
        database = kwargs.get("using") or self._state.db
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=database)
        self._validate_config_version(using=database)
        include_update_fields(kwargs, "config_hash")
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f"KnowledgeSource {self.uid}"


class SourceSyncCursor(ImmutableIdentityMixin, models.Model):
    _IMMUTABLE_IDENTITY_FIELDS = ("project_id", "source_id")
    _BULK_PROTECTED_FIELDS = (
        "cursor_schema_version",
        "cursor",
        "cursor_hash",
        "etag_hash",
        "version",
    )
    _STRICT_INTEGER_FIELDS = ("version",)
    _IMMUTABLE_ERROR_FIELD = "source"

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.PROTECT,
        related_name="knowledge_source_cursors",
    )
    source = models.OneToOneField(
        KnowledgeSource,
        on_delete=models.PROTECT,
        related_name="sync_cursor",
    )
    cursor_schema_version = models.CharField(max_length=64)
    cursor = models.JSONField(default=dict, blank=True)
    cursor_hash = models.CharField(max_length=64, editable=False, blank=True)
    etag_hash = models.CharField(max_length=64, null=True, blank=True)
    last_remote_updated_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ImmutableIdentityManager()

    class Meta:
        db_table = "knowledge_source_sync_cursors"
        indexes = [models.Index(fields=["project", "updated_at"], name="kn_cursor_project_idx")]
        constraints = [
            models.CheckConstraint(
                check=models.Q(cursor_schema_version__regex=CURSOR_SCHEMA_PATTERN),
                name="kn_cursor_schema_ck",
            ),
            models.CheckConstraint(
                check=models.Q(cursor_hash__regex=DIGEST_PATTERN),
                name="kn_cursor_hash_ck",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(etag_hash__isnull=True)
                    | models.Q(etag_hash__regex=DIGEST_PATTERN)
                ),
                name="kn_cursor_etag_ck",
            ),
            models.CheckConstraint(
                check=models.Q(version__gte=1),
                name="kn_cursor_version_ck",
            ),
        ]

    def clean(self):
        super().clean()
        self.cursor_schema_version = validate_cursor_schema(self.cursor_schema_version)
        self.cursor = validate_safe_json(self.cursor, "cursor")
        self.cursor_hash = hashlib.sha256(canonical_json_bytes(self.cursor)).hexdigest()
        self.etag_hash = validate_digest(self.etag_hash, "etag_hash", nullable=True)
        try:
            source = self.source
        except ObjectDoesNotExist:
            raise fixed_validation_error("source", "Knowledge source is unavailable.") from None
        if source.project_id != self.project_id:
            raise fixed_validation_error("project", "Cursor project ownership is invalid.")
        if source.source_type == SourceType.UPLOAD.value:
            raise fixed_validation_error("source", "Upload sources cannot have sync cursors.")

    def _validate_version(self, *, using: str | None = None) -> None:
        persisted = self.persisted_values(
            "cursor_schema_version",
            "cursor",
            "etag_hash",
            "version",
            using=using,
        )
        if persisted is None:
            return
        changed = any(
            getattr(self, field) != persisted[field]
            for field in ("cursor_schema_version", "cursor", "etag_hash")
        )
        expected = persisted["version"] + 1 if changed else persisted["version"]
        if self.version != expected:
            raise fixed_validation_error("version", "Cursor version is invalid.")

    def save(self, *args, **kwargs):
        self.uid = parse_uuid7_field(self.uid, "uid", "Source cursor UID")
        database = kwargs.get("using") or self._state.db
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=database)
        self._validate_version(using=database)
        include_update_fields(kwargs, "cursor_hash")
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f"SourceSyncCursor {self.uid}"


class KnowledgeArtifact(ImmutableIdentityMixin, models.Model):
    _IMMUTABLE_IDENTITY_FIELDS = (
        "project_id",
        "source_id",
        "external_id",
        "created_by_id",
    )
    _BULK_PROTECTED_FIELDS = (
        "external_id_hash",
        "artifact_kind",
        "title",
        "canonical_url",
        "status",
        "acl_mode",
        "acl_snapshot",
        "acl_hash",
        "current_revision_id",
        "next_revision_number",
        "tombstoned_at",
    )
    _STRICT_INTEGER_FIELDS = ("next_revision_number",)
    _IMMUTABLE_ERROR_FIELD = "external_id"

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.PROTECT,
        related_name="knowledge_artifacts",
    )
    source = models.ForeignKey(
        KnowledgeSource,
        on_delete=models.PROTECT,
        related_name="artifacts",
    )
    external_id = models.CharField(max_length=2_048)
    external_id_hash = models.CharField(max_length=64, editable=False, blank=True)
    artifact_kind = models.CharField(max_length=32, choices=_choices(ArtifactKind))
    title = models.CharField(max_length=512)
    canonical_url = models.URLField(max_length=2_048, null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=_choices(ArtifactStatus),
        default=ArtifactStatus.ACTIVE.value,
    )
    acl_mode = models.CharField(
        max_length=16,
        choices=_choices(ACLMode),
        default=ACLMode.PROJECT.value,
    )
    acl_snapshot = models.JSONField(default=default_acl_snapshot)
    acl_hash = models.CharField(max_length=64, editable=False, blank=True)
    current_revision = models.ForeignKey(
        "ArtifactRevision",
        on_delete=models.PROTECT,
        related_name="current_for_artifacts",
        null=True,
        blank=True,
    )
    next_revision_number = models.PositiveBigIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_knowledge_artifacts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    tombstoned_at = models.DateTimeField(null=True, blank=True)

    objects = ImmutableIdentityManager()

    class Meta:
        db_table = "knowledge_artifacts"
        ordering = ["created_at", "uid"]
        indexes = [
            models.Index(fields=["project", "status"], name="kn_artifact_project_idx"),
            models.Index(fields=["source", "artifact_kind"], name="kn_artifact_source_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id_hash"],
                name="kn_artifact_external_uq",
            ),
            models.CheckConstraint(
                check=models.Q(external_id_hash__regex=DIGEST_PATTERN),
                name="kn_artifact_external_ck",
            ),
            models.CheckConstraint(
                check=models.Q(artifact_kind__in=[item.value for item in ArtifactKind]),
                name="kn_artifact_kind_ck",
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in ArtifactStatus]),
                name="kn_artifact_status_ck",
            ),
            models.CheckConstraint(
                check=models.Q(acl_mode__in=[item.value for item in ACLMode]),
                name="kn_artifact_acl_mode_ck",
            ),
            models.CheckConstraint(
                check=models.Q(acl_hash__regex=DIGEST_PATTERN),
                name="kn_artifact_acl_hash_ck",
            ),
            models.CheckConstraint(
                check=models.Q(next_revision_number__gte=1),
                name="kn_artifact_next_rev_ck",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=ArtifactStatus.TOMBSTONED.value,
                        tombstoned_at__isnull=False,
                    )
                    | (
                        ~models.Q(status=ArtifactStatus.TOMBSTONED.value)
                        & models.Q(tombstoned_at__isnull=True)
                    )
                ),
                name="kn_artifact_tombstone_ck",
            ),
        ]

    def clean(self):
        super().clean()
        self.artifact_kind = _parse_closed(ArtifactKind, self.artifact_kind, "artifact_kind")
        self.status = _parse_closed(ArtifactStatus, self.status, "status")
        self.acl_mode = _parse_closed(ACLMode, self.acl_mode, "acl_mode")
        self.external_id = validate_safe_text(
            self.external_id,
            "external_id",
            max_bytes=2_048,
        )
        self.external_id_hash = compute_utf8_hash(self.external_id)
        try:
            self.title = canonicalize_title(self.title)
        except KnowledgeContractValidationError:
            raise fixed_validation_error("title", "Artifact title is invalid.") from None
        self.canonical_url = canonical_safe_url(self.canonical_url, "canonical_url")
        self.acl_snapshot, self.acl_hash, snapshot_mode = validate_acl_snapshot(
            self.acl_snapshot
        )
        if self.acl_mode != snapshot_mode:
            raise fixed_validation_error("acl_mode", "Artifact ACL mode is invalid.")
        try:
            source = self.source
        except ObjectDoesNotExist:
            raise fixed_validation_error("source", "Knowledge source is unavailable.") from None
        if source.project_id != self.project_id:
            raise fixed_validation_error("project", "Artifact project ownership is invalid.")
        if (self.status == ArtifactStatus.TOMBSTONED.value) != (self.tombstoned_at is not None):
            raise fixed_validation_error("tombstoned_at", "Artifact tombstone state is invalid.")
        if self.current_revision_id is not None:
            try:
                current = self.current_revision
            except ObjectDoesNotExist:
                raise fixed_validation_error("current_revision", "Current revision is unavailable.") from None
            if current.artifact_id != self.uid or current.status not in _CURRENT_REVISION_STATUSES:
                raise fixed_validation_error("current_revision", "Current revision is invalid.")

    def save(self, *args, **kwargs):
        self.uid = parse_uuid7_field(self.uid, "uid", "Knowledge artifact UID")
        database = kwargs.get("using") or self._state.db
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=database)
        include_update_fields(kwargs, "external_id_hash", "acl_hash")
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f"KnowledgeArtifact {self.uid}"


class ArtifactRevision(ImmutableIdentityMixin, models.Model):
    _IMMUTABLE_IDENTITY_FIELDS = (
        "project_id",
        "artifact_id",
        "revision_number",
        "raw_content_hash",
        "raw_size",
        "processing_profile",
        "processing_profile_hash",
        "identity_hash",
        "display_filename",
        "source_revision",
        "remote_updated_at",
        "created_by_id",
    )
    _WRITE_ONCE_FIELDS = (
        "detected_mime",
        "raw_manifest",
        "parsed_manifest",
        "parser_name",
        "parser_version",
        "normalizer_version",
        "chunker_version",
        "tokenizer_name",
        "tokenizer_version",
        "chunk_set_hash",
        "chunk_count",
        "safe_error_code",
        "safe_error_digest",
    )
    _BULK_PROTECTED_FIELDS = _WRITE_ONCE_FIELDS
    _STRICT_INTEGER_FIELDS = ("revision_number", "raw_size", "chunk_count")
    _IMMUTABLE_ERROR_FIELD = "identity_hash"

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.PROTECT,
        related_name="knowledge_revisions",
    )
    artifact = models.ForeignKey(
        KnowledgeArtifact,
        on_delete=models.PROTECT,
        related_name="revisions",
    )
    revision_number = models.PositiveBigIntegerField()
    raw_content_hash = models.CharField(max_length=64)
    raw_size = models.PositiveBigIntegerField()
    processing_profile = models.JSONField()
    processing_profile_hash = models.CharField(max_length=64, editable=False, blank=True)
    identity_hash = models.CharField(max_length=64, editable=False, blank=True)
    display_filename = models.CharField(max_length=255)
    detected_mime = models.CharField(max_length=127, null=True, blank=True)
    raw_manifest = models.JSONField(null=True, blank=True)
    parsed_manifest = models.JSONField(null=True, blank=True)
    parser_name = models.CharField(max_length=64, null=True, blank=True)
    parser_version = models.CharField(max_length=96, null=True, blank=True)
    normalizer_version = models.CharField(max_length=96, null=True, blank=True)
    chunker_version = models.CharField(max_length=96, null=True, blank=True)
    tokenizer_name = models.CharField(max_length=64, null=True, blank=True)
    tokenizer_version = models.CharField(max_length=96, null=True, blank=True)
    chunk_set_hash = models.CharField(max_length=64, null=True, blank=True)
    chunk_count = models.PositiveIntegerField(null=True, blank=True)
    source_revision = models.CharField(max_length=255, null=True, blank=True)
    remote_updated_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=_choices(RevisionStatus),
        default=RevisionStatus.PENDING_SECURITY.value,
    )
    safe_error_code = models.CharField(max_length=64, null=True, blank=True)
    safe_error_digest = models.CharField(max_length=64, null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_artifact_revisions",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ImmutableIdentityManager()

    class Meta:
        db_table = "artifact_revisions"
        ordering = ["artifact", "revision_number"]
        indexes = [
            models.Index(fields=["project", "status"], name="kn_revision_project_idx"),
            models.Index(fields=["artifact", "status"], name="kn_revision_artifact_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["artifact", "revision_number"],
                name="kn_revision_number_uq",
            ),
            models.UniqueConstraint(
                fields=["artifact", "identity_hash"],
                name="kn_revision_identity_uq",
            ),
            models.CheckConstraint(
                check=models.Q(revision_number__gte=1),
                name="kn_revision_number_ck",
            ),
            models.CheckConstraint(
                check=models.Q(raw_size__gte=0) & models.Q(raw_size__lte=MAX_RAW_CONTENT_BYTES),
                name="kn_revision_raw_size_ck",
            ),
            models.CheckConstraint(
                check=models.Q(raw_content_hash__regex=DIGEST_PATTERN),
                name="kn_revision_raw_hash_ck",
            ),
            models.CheckConstraint(
                check=models.Q(processing_profile_hash__regex=DIGEST_PATTERN),
                name="kn_revision_profile_ck",
            ),
            models.CheckConstraint(
                check=models.Q(identity_hash__regex=DIGEST_PATTERN),
                name="kn_revision_identity_ck",
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in RevisionStatus]),
                name="kn_revision_status_ck",
            ),
            models.CheckConstraint(
                check=(
                    (models.Q(chunk_set_hash__isnull=True) & models.Q(chunk_count__isnull=True))
                    | (
                        models.Q(chunk_set_hash__regex=DIGEST_PATTERN)
                        & models.Q(chunk_count__gte=1)
                    )
                ),
                name="kn_revision_chunks_ck",
            ),
            models.CheckConstraint(
                check=(
                    (
                        models.Q(safe_error_code__isnull=True)
                        & models.Q(safe_error_digest__isnull=True)
                    )
                    | (
                        models.Q(safe_error_code__regex=IDENTIFIER_PATTERN)
                        & models.Q(safe_error_digest__regex=DIGEST_PATTERN)
                    )
                ),
                name="kn_revision_error_ck",
            ),
            models.CheckConstraint(
                check=(
                    ~models.Q(status__in=list(_CURRENT_REVISION_STATUSES))
                    | (
                        models.Q(raw_manifest__isnull=False)
                        & models.Q(parsed_manifest__isnull=False)
                        & models.Q(parser_name__isnull=False)
                        & models.Q(parser_version__isnull=False)
                        & models.Q(normalizer_version__isnull=False)
                        & models.Q(chunker_version__isnull=False)
                        & models.Q(tokenizer_name__isnull=False)
                        & models.Q(tokenizer_version__isnull=False)
                        & models.Q(chunk_set_hash__isnull=False)
                        & models.Q(chunk_count__gte=1)
                    )
                ),
                name="kn_revision_ready_ck",
            ),
        ]

    def clean(self):
        super().clean()
        self.status = _parse_closed(RevisionStatus, self.status, "status")
        self.raw_content_hash = validate_digest(self.raw_content_hash, "raw_content_hash")
        self.processing_profile, self.processing_profile_hash = validate_processing_profile(
            self.processing_profile
        )
        self.identity_hash = compute_revision_identity_hash(
            raw_content_sha256=self.raw_content_hash,
            processing_profile_sha256=self.processing_profile_hash,
        )
        self.display_filename = sanitize_display_filename(self.display_filename)
        if self.detected_mime is not None:
            if type(self.detected_mime) is not str or _CONTENT_TYPE_RE.fullmatch(self.detected_mime) is None:
                raise fixed_validation_error("detected_mime", "Detected MIME is invalid.")
        if self.raw_size > MAX_RAW_CONTENT_BYTES:
            raise fixed_validation_error("raw_size", "Raw artifact size is invalid.")
        try:
            artifact = self.artifact
        except ObjectDoesNotExist:
            raise fixed_validation_error("artifact", "Knowledge artifact is unavailable.") from None
        if artifact.project_id != self.project_id:
            raise fixed_validation_error("project", "Revision project ownership is invalid.")
        project_uid = _project_uid(self)
        self.raw_manifest = validate_manifest(
            self.raw_manifest,
            "raw_manifest",
            project_uid=project_uid,
            artifact_type=ArtifactType.SOURCE_RAW,
            sha256=self.raw_content_hash,
            size_bytes=self.raw_size,
        )
        self.parsed_manifest = validate_manifest(
            self.parsed_manifest,
            "parsed_manifest",
            project_uid=project_uid,
            artifact_type=ArtifactType.SOURCE_PARSED,
        )
        self.parser_name = validate_identifier(self.parser_name, "parser_name", nullable=True)
        for field in (
            "parser_version",
            "normalizer_version",
            "chunker_version",
            "tokenizer_version",
        ):
            setattr(self, field, _validate_version(getattr(self, field), field, nullable=True))
        self.tokenizer_name = validate_identifier(
            self.tokenizer_name,
            "tokenizer_name",
            nullable=True,
        )
        self.chunk_set_hash = validate_digest(
            self.chunk_set_hash,
            "chunk_set_hash",
            nullable=True,
        )
        self.safe_error_code = validate_identifier(
            self.safe_error_code,
            "safe_error_code",
            nullable=True,
        )
        self.safe_error_digest = validate_digest(
            self.safe_error_digest,
            "safe_error_digest",
            nullable=True,
        )
        if (self.chunk_set_hash is None) != (self.chunk_count is None):
            raise fixed_validation_error("chunk_set_hash", "Revision chunk set is incomplete.")
        if (self.safe_error_code is None) != (self.safe_error_digest is None):
            raise fixed_validation_error("safe_error_code", "Revision error evidence is incomplete.")
        if self.source_revision is not None:
            self.source_revision = validate_safe_text(
                self.source_revision,
                "source_revision",
                max_bytes=255,
            )
        if self.status in _CURRENT_REVISION_STATUSES:
            required = (
                self.raw_manifest,
                self.parsed_manifest,
                self.parser_name,
                self.parser_version,
                self.normalizer_version,
                self.chunker_version,
                self.tokenizer_name,
                self.tokenizer_version,
                self.chunk_set_hash,
                self.chunk_count,
            )
            if any(value is None for value in required):
                raise fixed_validation_error("status", "Ready revision evidence is incomplete.")
            profile = self.processing_profile
            if (
                self.normalizer_version != profile["normalizer_version"]
                or self.chunker_version != profile["chunker_version"]
                or self.tokenizer_name != profile["tokenizer_name"]
                or self.tokenizer_version != profile["tokenizer_version"]
            ):
                raise fixed_validation_error(
                    "processing_profile",
                    "Revision processing evidence differs from its profile.",
                )

    def _validate_write_once(self, *, using: str | None = None) -> None:
        persisted = self.persisted_values(*self._WRITE_ONCE_FIELDS, using=using)
        if persisted is None:
            return
        for field in self._WRITE_ONCE_FIELDS:
            previous = persisted[field]
            current = getattr(self, field)
            if previous is not None and current != previous:
                raise fixed_validation_error(field, "Revision evidence is write-once.", "immutable")

    def save(self, *args, **kwargs):
        self.uid = parse_uuid7_field(self.uid, "uid", "Artifact revision UID")
        database = kwargs.get("using") or self._state.db
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=database)
        self._validate_write_once(using=database)
        include_update_fields(kwargs, "processing_profile", "processing_profile_hash", "identity_hash")
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f"ArtifactRevision {self.uid}"


class KnowledgeChunk(ImmutableIdentityMixin, models.Model):
    _IMMUTABLE_IDENTITY_FIELDS = (
        "project_id",
        "revision_id",
        "ordinal",
        "parent_id",
        "chunk_kind",
        "structural_path",
        "structural_path_hash",
        "text",
        "source_text_hash",
        "search_text_hash",
        "token_count",
        "locator",
        "attributes",
        "derived",
    )
    _STRICT_INTEGER_FIELDS = ("ordinal", "token_count")
    _STRICT_BOOLEAN_FIELDS = ("derived",)
    _IMMUTABLE_ERROR_FIELD = "uid"

    uid = models.CharField(
        max_length=64,
        primary_key=True,
        editable=False,
        blank=True,
    )
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.PROTECT,
        related_name="knowledge_chunks",
    )
    revision = models.ForeignKey(
        ArtifactRevision,
        on_delete=models.PROTECT,
        related_name="chunks",
    )
    ordinal = models.PositiveIntegerField()
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="children",
        null=True,
        blank=True,
        db_column="parent_uid",
    )
    chunk_kind = models.CharField(max_length=24, choices=_choices(ChunkKind))
    structural_path = models.CharField(max_length=8_192)
    structural_path_hash = models.CharField(max_length=64, editable=False, blank=True)
    text = models.TextField()
    source_text_hash = models.CharField(max_length=64)
    search_text_hash = models.CharField(max_length=64, editable=False, blank=True)
    token_count = models.PositiveIntegerField()
    locator = models.JSONField()
    attributes = models.JSONField(default=default_block_attributes)
    derived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ImmutableRecordManager()

    class Meta:
        db_table = "knowledge_chunks"
        ordering = ["revision", "ordinal"]
        indexes = [
            models.Index(fields=["project", "chunk_kind"], name="kn_chunk_project_idx"),
            models.Index(fields=["revision", "parent"], name="kn_chunk_parent_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "ordinal"],
                name="kn_chunk_ordinal_uq",
            ),
            models.UniqueConstraint(
                fields=["revision", "structural_path_hash"],
                name="kn_chunk_path_uq",
            ),
            models.CheckConstraint(
                check=models.Q(uid__regex=DIGEST_PATTERN),
                name="kn_chunk_uid_ck",
            ),
            models.CheckConstraint(
                check=models.Q(chunk_kind__in=[item.value for item in ChunkKind]),
                name="kn_chunk_kind_ck",
            ),
            models.CheckConstraint(
                check=models.Q(structural_path_hash__regex=DIGEST_PATTERN),
                name="kn_chunk_path_hash_ck",
            ),
            models.CheckConstraint(
                check=models.Q(source_text_hash__regex=DIGEST_PATTERN),
                name="kn_chunk_source_hash_ck",
            ),
            models.CheckConstraint(
                check=models.Q(search_text_hash__regex=DIGEST_PATTERN),
                name="kn_chunk_search_hash_ck",
            ),
            models.CheckConstraint(
                check=models.Q(ordinal__gte=0),
                name="kn_chunk_ordinal_ck",
            ),
            models.CheckConstraint(
                check=models.Q(token_count__gte=1) & models.Q(token_count__lte=1_200),
                name="kn_chunk_tokens_ck",
            ),
        ]

    def clean(self):
        super().clean()
        self.chunk_kind = _parse_closed(ChunkKind, self.chunk_kind, "chunk_kind")
        self.source_text_hash = validate_digest(self.source_text_hash, "source_text_hash")
        self.text = validate_content_text(self.text, "text", max_bytes=131_072)
        if not 1 <= self.token_count <= 1_200:
            raise fixed_validation_error("token_count", "Chunk token count is invalid.")
        try:
            revision = self.revision
        except ObjectDoesNotExist:
            raise fixed_validation_error("revision", "Artifact revision is unavailable.") from None
        if revision.project_id != self.project_id:
            raise fixed_validation_error("project", "Chunk project ownership is invalid.")
        self.search_text_hash = compute_utf8_hash(self.text)
        try:
            canonical_chunk_identity(
                chunk_kind=self.chunk_kind,
                revision_uid=str(revision.uid),
                search_text_sha256=self.search_text_hash,
                structural_path=self.structural_path,
            )
        except KnowledgeContractValidationError:
            raise fixed_validation_error("structural_path", "Structural path is invalid.") from None
        self.structural_path_hash = compute_utf8_hash(self.structural_path)
        self.uid = compute_chunk_uid(
            chunk_kind=self.chunk_kind,
            revision_uid=str(revision.uid),
            search_text_sha256=self.search_text_hash,
            structural_path=self.structural_path,
        )
        self.locator = validate_locator(self.locator)
        self.attributes = validate_block_attributes(self.attributes)
        if self.parent_id is not None:
            try:
                parent = self.parent
            except ObjectDoesNotExist:
                raise fixed_validation_error("parent", "Parent chunk is unavailable.") from None
            if parent.revision_id != self.revision_id or parent.ordinal >= self.ordinal:
                raise fixed_validation_error("parent", "Parent chunk relationship is invalid.")

    def save(self, *args, **kwargs):
        database = kwargs.get("using") or self._state.db
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=database)
        include_update_fields(kwargs, "uid", "structural_path_hash", "search_text_hash")
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def delete(self, *args, **kwargs):
        raise fixed_validation_error("uid", "Knowledge chunk is immutable.", "immutable")

    def __str__(self):
        return f"KnowledgeChunk {self.uid}"


class IngestionJob(ImmutableIdentityMixin, models.Model):
    _IMMUTABLE_IDENTITY_FIELDS = (
        "project_id",
        "source_id",
        "artifact_id",
        "revision_id",
        "requested_by_id",
        "job_type",
        "request_fingerprint",
        "idempotency_key_digest",
    )
    _BULK_PROTECTED_FIELDS = (
        "version",
        "checkpoint",
        "checkpoint_hash",
        "stats",
        "stats_hash",
        "quarantine_manifest",
        "lease_token",
        "safe_error_code",
        "safe_error_digest",
        "requeue_actor_id",
        "requeue_reason",
        "requeue_count",
    )
    _STRICT_INTEGER_FIELDS = ("version", "attempts", "max_attempts", "requeue_count")
    _IMMUTABLE_ERROR_FIELD = "request_fingerprint"

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.PROTECT,
        related_name="knowledge_ingestion_jobs",
    )
    source = models.ForeignKey(
        KnowledgeSource,
        on_delete=models.PROTECT,
        related_name="ingestion_jobs",
    )
    artifact = models.ForeignKey(
        KnowledgeArtifact,
        on_delete=models.PROTECT,
        related_name="ingestion_jobs",
        null=True,
        blank=True,
    )
    revision = models.ForeignKey(
        ArtifactRevision,
        on_delete=models.PROTECT,
        related_name="ingestion_jobs",
        null=True,
        blank=True,
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="requested_knowledge_ingestion_jobs",
    )
    job_type = models.CharField(max_length=24, choices=_choices(IngestionJobType))
    status = models.CharField(
        max_length=24,
        choices=_choices(IngestionJobStatus),
        default=IngestionJobStatus.QUEUED.value,
    )
    stage = models.CharField(
        max_length=32,
        choices=_choices(IngestionStage),
        default=IngestionStage.RECEIVED.value,
    )
    version = models.PositiveBigIntegerField(default=1)
    request_fingerprint = models.CharField(max_length=64)
    idempotency_key_digest = models.CharField(max_length=64, null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=8)
    next_retry_at = models.DateTimeField(default=timezone.now)
    lease_owner = models.CharField(max_length=128, null=True, blank=True)
    lease_token = models.UUIDField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    checkpoint = models.JSONField(default=default_checkpoint)
    checkpoint_hash = models.CharField(max_length=64, editable=False, blank=True)
    stats = models.JSONField(default=default_stats)
    stats_hash = models.CharField(max_length=64, editable=False, blank=True)
    quarantine_manifest = models.JSONField(null=True, blank=True)
    safe_error_code = models.CharField(max_length=64, null=True, blank=True)
    safe_error_digest = models.CharField(max_length=64, null=True, blank=True)
    requeue_actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="requeued_knowledge_ingestion_jobs",
        null=True,
        blank=True,
    )
    requeue_reason = models.CharField(max_length=64, null=True, blank=True)
    requeue_count = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ImmutableIdentityManager()

    class Meta:
        db_table = "knowledge_ingestion_jobs"
        ordering = ["created_at", "uid"]
        indexes = [
            models.Index(
                fields=["status", "next_retry_at", "created_at"],
                name="kn_job_ready_idx",
            ),
            models.Index(fields=["project", "status", "stage"], name="kn_job_project_idx"),
            models.Index(fields=["source", "created_at"], name="kn_job_source_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "idempotency_key_digest"],
                name="kn_job_idempotency_uq",
            ),
            models.CheckConstraint(
                check=models.Q(job_type__in=[item.value for item in IngestionJobType]),
                name="kn_job_type_ck",
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in IngestionJobStatus]),
                name="kn_job_status_ck",
            ),
            models.CheckConstraint(
                check=models.Q(stage__in=[item.value for item in IngestionStage]),
                name="kn_job_stage_ck",
            ),
            models.CheckConstraint(
                check=models.Q(version__gte=1),
                name="kn_job_version_ck",
            ),
            models.CheckConstraint(
                check=models.Q(request_fingerprint__regex=DIGEST_PATTERN),
                name="kn_job_request_hash_ck",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(idempotency_key_digest__isnull=True)
                    | models.Q(idempotency_key_digest__regex=DIGEST_PATTERN)
                ),
                name="kn_job_idempotency_ck",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(max_attempts__gte=1)
                    & models.Q(max_attempts__lte=32)
                    & models.Q(attempts__lte=models.F("max_attempts"))
                ),
                name="kn_job_attempts_ck",
            ),
            models.CheckConstraint(
                check=(
                    (
                        models.Q(status__in=list(_LEASE_JOB_STATUSES))
                        & models.Q(lease_owner__isnull=False)
                        & models.Q(lease_token__isnull=False)
                        & models.Q(lease_expires_at__isnull=False)
                        & models.Q(heartbeat_at__isnull=False)
                    )
                    | (
                        ~models.Q(status__in=list(_LEASE_JOB_STATUSES))
                        & models.Q(lease_owner__isnull=True)
                        & models.Q(lease_token__isnull=True)
                        & models.Q(lease_expires_at__isnull=True)
                        & models.Q(heartbeat_at__isnull=True)
                    )
                ),
                name="kn_job_lease_ck",
            ),
            models.CheckConstraint(
                check=models.Q(checkpoint_hash__regex=DIGEST_PATTERN),
                name="kn_job_checkpoint_ck",
            ),
            models.CheckConstraint(
                check=models.Q(stats_hash__regex=DIGEST_PATTERN),
                name="kn_job_stats_ck",
            ),
            models.CheckConstraint(
                check=(
                    (
                        models.Q(safe_error_code__isnull=True)
                        & models.Q(safe_error_digest__isnull=True)
                    )
                    | (
                        models.Q(safe_error_code__regex=IDENTIFIER_PATTERN)
                        & models.Q(safe_error_digest__regex=DIGEST_PATTERN)
                    )
                ),
                name="kn_job_error_ck",
            ),
            models.CheckConstraint(
                check=(
                    (
                        models.Q(requeue_count=0)
                        & models.Q(requeue_actor__isnull=True)
                        & models.Q(requeue_reason__isnull=True)
                    )
                    | (
                        models.Q(requeue_count__gte=1)
                        & models.Q(requeue_actor__isnull=False)
                        & models.Q(requeue_reason__regex=IDENTIFIER_PATTERN)
                    )
                ),
                name="kn_job_requeue_ck",
            ),
        ]

    def clean(self):
        super().clean()
        self.job_type = _parse_closed(IngestionJobType, self.job_type, "job_type")
        self.status = _parse_closed(IngestionJobStatus, self.status, "status")
        self.stage = _parse_closed(IngestionStage, self.stage, "stage")
        self.request_fingerprint = validate_digest(
            self.request_fingerprint,
            "request_fingerprint",
        )
        self.idempotency_key_digest = validate_digest(
            self.idempotency_key_digest,
            "idempotency_key_digest",
            nullable=True,
        )
        if not 1 <= self.max_attempts <= 32 or self.attempts > self.max_attempts:
            raise fixed_validation_error("attempts", "Ingestion attempts are invalid.")
        try:
            source = self.source
        except ObjectDoesNotExist:
            raise fixed_validation_error("source", "Knowledge source is unavailable.") from None
        if source.project_id != self.project_id:
            raise fixed_validation_error("project", "Job source ownership is invalid.")
        artifact = None
        if self.artifact_id is not None:
            try:
                artifact = self.artifact
            except ObjectDoesNotExist:
                raise fixed_validation_error("artifact", "Knowledge artifact is unavailable.") from None
            if artifact.project_id != self.project_id or artifact.source_id != self.source_id:
                raise fixed_validation_error("artifact", "Job artifact ownership is invalid.")
        if self.revision_id is not None:
            try:
                revision = self.revision
            except ObjectDoesNotExist:
                raise fixed_validation_error("revision", "Artifact revision is unavailable.") from None
            if artifact is None or revision.project_id != self.project_id or revision.artifact_id != artifact.uid:
                raise fixed_validation_error("revision", "Job revision ownership is invalid.")
        lease_values = (
            self.lease_owner,
            self.lease_token,
            self.lease_expires_at,
            self.heartbeat_at,
        )
        if self.status in _LEASE_JOB_STATUSES:
            if any(value is None for value in lease_values):
                raise fixed_validation_error("lease_token", "Job lease is incomplete.")
            self.lease_token = parse_uuid4_field(self.lease_token, "lease_token", "Job lease token")
            self.lease_owner = validate_safe_text(
                self.lease_owner,
                "lease_owner",
                max_bytes=128,
            )
        elif any(value is not None for value in lease_values):
            raise fixed_validation_error("lease_token", "Job lease is invalid for its status.")
        self.checkpoint, self.checkpoint_hash, checkpoint_stage, expected_version = validate_checkpoint(
            self.checkpoint
        )
        if checkpoint_stage != self.stage or expected_version != self.version:
            raise fixed_validation_error("checkpoint", "Job checkpoint does not match job state.")
        self.stats, self.stats_hash = validate_stats(self.stats)
        self.quarantine_manifest = validate_manifest(
            self.quarantine_manifest,
            "quarantine_manifest",
            project_uid=_project_uid(self),
            artifact_type=ArtifactType.SOURCE_RAW,
        )
        self.safe_error_code = validate_identifier(
            self.safe_error_code,
            "safe_error_code",
            nullable=True,
        )
        self.safe_error_digest = validate_digest(
            self.safe_error_digest,
            "safe_error_digest",
            nullable=True,
        )
        if (self.safe_error_code is None) != (self.safe_error_digest is None):
            raise fixed_validation_error("safe_error_code", "Job error evidence is incomplete.")
        self.requeue_reason = validate_identifier(
            self.requeue_reason,
            "requeue_reason",
            nullable=True,
        )
        if self.requeue_count == 0:
            if self.requeue_actor_id is not None or self.requeue_reason is not None:
                raise fixed_validation_error("requeue_count", "Job requeue audit is invalid.")
        elif self.requeue_actor_id is None or self.requeue_reason is None:
            raise fixed_validation_error("requeue_count", "Job requeue audit is incomplete.")
        if (self.status in _TERMINAL_JOB_STATUSES) != (self.completed_at is not None):
            raise fixed_validation_error("completed_at", "Job completion timestamp is invalid.")

    def _validate_quarantine_write_once(self, *, using: str | None = None) -> None:
        persisted = self.persisted_values("quarantine_manifest", using=using)
        if persisted is None:
            return
        previous = persisted["quarantine_manifest"]
        if previous is not None and self.quarantine_manifest != previous:
            raise fixed_validation_error(
                "quarantine_manifest",
                "Quarantine manifest is write-once.",
                "immutable",
            )

    def save(self, *args, **kwargs):
        self.uid = parse_uuid7_field(self.uid, "uid", "Ingestion job UID")
        database = kwargs.get("using") or self._state.db
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=database)
        self._validate_quarantine_write_once(using=database)
        include_update_fields(
            kwargs,
            "checkpoint",
            "checkpoint_hash",
            "stats",
            "stats_hash",
            "quarantine_manifest",
        )
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f"IngestionJob {self.uid}"


__all__ = [
    "ArtifactRevision",
    "IngestionJob",
    "KnowledgeArtifact",
    "KnowledgeChunk",
    "KnowledgeSource",
    "SourceSyncCursor",
]
