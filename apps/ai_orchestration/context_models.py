"""Immutable ContextBundle and RetrievalTrace metadata records."""

from __future__ import annotations

from django.core.exceptions import ObjectDoesNotExist
from django.db import models

from apps.ai_orchestration.contracts import (
    CONTRACT_VERSION_PATTERN,
    SHA256_PATTERN,
    AIContractValidationError,
    ContextBundleType,
    DataClassification,
    RetrievalTraceStatus,
)
from apps.ai_orchestration.model_support import (
    CONTEXT_BUNDLE_SCHEMA_VERSION,
    RETRIEVAL_TRACE_SCHEMA_VERSION,
    SAFE_CODE_PATTERN,
    ImmutableIdentityManager,
    ImmutableIdentityMixin,
    artifact_sha256,
    canonical_hash,
    default_truncation_report,
    direct_project_uid,
    enum_choices,
    fixed_validation_error,
    include_update_fields,
    validate_artifact,
    validate_contract_version,
    validate_digest,
    validate_identifier,
    validate_truncation_report,
    validated_uuid7,
)
from apps.ai_orchestration.run_models import AIRun, AIRunStage
from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts.manifest import ArtifactType


def _closed_value(enum_type, value: object, *, field: str, label: str) -> str:
    try:
        return enum_type.parse(value).value
    except AIContractValidationError:
        raise fixed_validation_error(field, f'{label} is invalid.') from None


class RetrievalTrace(ImmutableIdentityMixin):
    """Bounded metadata for an artifact-backed retrieval trace."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'run_id',
        'stage_id',
        'schema_version',
        'query_artifact',
        'query_hash',
        'filters_hash',
        'trace_artifact',
        'trace_hash',
        'candidate_count',
        'selected_count',
        'latency_ms',
        'status',
        'degraded_reason_code',
        'identity_hash',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'identity_hash'
    _STRICT_INTEGER_FIELDS = ('candidate_count', 'selected_count', 'latency_ms')

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    run = models.ForeignKey(AIRun, on_delete=models.PROTECT, related_name='retrieval_traces')
    stage = models.ForeignKey(
        AIRunStage,
        on_delete=models.PROTECT,
        related_name='retrieval_traces',
    )
    schema_version = models.CharField(
        max_length=32,
        default=RETRIEVAL_TRACE_SCHEMA_VERSION,
        editable=False,
    )
    query_artifact = models.JSONField()
    query_hash = models.CharField(max_length=64)
    filters_hash = models.CharField(max_length=64)
    trace_artifact = models.JSONField()
    trace_hash = models.CharField(max_length=64)
    candidate_count = models.PositiveIntegerField(default=0)
    selected_count = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, choices=enum_choices(RetrievalTraceStatus))
    degraded_reason_code = models.CharField(max_length=64, null=True, blank=True)
    identity_hash = models.CharField(max_length=64, unique=True, editable=False, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ImmutableIdentityManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_retrieval_traces'
        ordering = ['-created_at', '-uid']
        indexes = [
            models.Index(fields=['run', 'stage', 'created_at'], name='airetrieval_run_stage_idx'),
            models.Index(fields=['status', 'created_at'], name='airetrieval_status_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                check=models.Q(schema_version=RETRIEVAL_TRACE_SCHEMA_VERSION),
                name='airetrieval_schema_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in RetrievalTraceStatus]),
                name='airetrieval_status_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(query_hash__regex=SHA256_PATTERN)
                    & models.Q(filters_hash__regex=SHA256_PATTERN)
                    & models.Q(trace_hash__regex=SHA256_PATTERN)
                    & models.Q(identity_hash__regex=SHA256_PATTERN)
                ),
                name='airetrieval_hashes_ck',
            ),
            models.CheckConstraint(
                check=models.Q(selected_count__lte=models.F('candidate_count')),
                name='airetrieval_counts_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=RetrievalTraceStatus.DEGRADED.value,
                        degraded_reason_code__isnull=False,
                        degraded_reason_code__regex=SAFE_CODE_PATTERN,
                    )
                    | (
                        ~models.Q(status=RetrievalTraceStatus.DEGRADED.value)
                        & models.Q(degraded_reason_code__isnull=True)
                    )
                ),
                name='airetrieval_degraded_ck',
            ),
        ]

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='Retrieval trace UID')
        try:
            run = self.run
            stage = self.stage
        except ObjectDoesNotExist:
            raise fixed_validation_error('stage', 'Retrieval Run or Stage is unavailable.') from None
        if stage.run_id != run.uid:
            raise fixed_validation_error('stage', 'Retrieval Stage does not belong to the AIRun.')
        project_uid = direct_project_uid(run)
        if self.schema_version != RETRIEVAL_TRACE_SCHEMA_VERSION:
            raise fixed_validation_error('schema_version', 'Retrieval trace version is invalid.')
        self.query_artifact = validate_artifact(
            self.query_artifact,
            field='query_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.REPORT,),
        )
        self.query_hash = validate_digest(
            self.query_hash,
            field='query_hash',
            label='Retrieval query hash',
        )
        if artifact_sha256(self.query_artifact, field='query_artifact') != self.query_hash:
            raise fixed_validation_error('query_hash', 'Query hash does not match query artifact.')
        self.filters_hash = validate_digest(
            self.filters_hash,
            field='filters_hash',
            label='Retrieval filters hash',
        )
        self.trace_artifact = validate_artifact(
            self.trace_artifact,
            field='trace_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.REPORT,),
        )
        self.trace_hash = validate_digest(
            self.trace_hash,
            field='trace_hash',
            label='Retrieval trace hash',
        )
        if artifact_sha256(self.trace_artifact, field='trace_artifact') != self.trace_hash:
            raise fixed_validation_error('trace_hash', 'Trace hash does not match trace artifact.')
        for field_name in ('candidate_count', 'selected_count', 'latency_ms'):
            value = getattr(self, field_name)
            if type(value) is not int or value < 0:
                raise fixed_validation_error(field_name, 'Retrieval numeric value is invalid.')
        if self.selected_count > self.candidate_count:
            raise fixed_validation_error('selected_count', 'Selected count exceeds candidate count.')
        self.status = _closed_value(
            RetrievalTraceStatus,
            self.status,
            field='status',
            label='Retrieval status',
        )
        if self.status == RetrievalTraceStatus.DEGRADED.value:
            self.degraded_reason_code = validate_identifier(
                self.degraded_reason_code,
                field='degraded_reason_code',
                label='Retrieval degraded reason',
            )
        elif self.degraded_reason_code is not None:
            raise fixed_validation_error(
                'degraded_reason_code',
                'Only degraded retrieval may have a degraded reason.',
            )
        self.identity_hash = canonical_hash(
            {
                'run_uid': str(run.uid),
                'stage_uid': str(stage.uid),
                'schema_version': self.schema_version,
                'query_artifact_uid': self.query_artifact['artifact_uid'],
                'query_hash': self.query_hash,
                'filters_hash': self.filters_hash,
                'trace_artifact_uid': self.trace_artifact['artifact_uid'],
                'trace_hash': self.trace_hash,
                'candidate_count': self.candidate_count,
                'selected_count': self.selected_count,
                'latency_ms': self.latency_ms,
                'status': self.status,
                'degraded_reason_code': self.degraded_reason_code,
            }
        )

    def save(self, *args, **kwargs):
        self.identity_hash = ''
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=kwargs.get('using'))
        include_update_fields(kwargs, 'query_artifact', 'trace_artifact', 'identity_hash')
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f'RetrievalTrace {self.uid}'


class ContextBundle(ImmutableIdentityMixin):
    """The exact minimal artifact-backed context supplied to one stage."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'run_id',
        'stage_id',
        'retrieval_trace_id',
        'schema_version',
        'bundle_type',
        'objective_hash',
        'snapshot_hash',
        'content_artifact',
        'content_hash',
        'token_count',
        'truncation_report',
        'data_classification',
        'dlp_policy_version',
        'dlp_report_hash',
        'identity_hash',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'identity_hash'
    _STRICT_INTEGER_FIELDS = ('token_count',)

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    run = models.ForeignKey(AIRun, on_delete=models.PROTECT, related_name='context_bundles')
    stage = models.ForeignKey(
        AIRunStage,
        on_delete=models.PROTECT,
        related_name='context_bundles',
    )
    retrieval_trace = models.ForeignKey(
        RetrievalTrace,
        on_delete=models.PROTECT,
        related_name='context_bundles',
        null=True,
        blank=True,
    )
    schema_version = models.CharField(
        max_length=32,
        default=CONTEXT_BUNDLE_SCHEMA_VERSION,
        editable=False,
    )
    bundle_type = models.CharField(max_length=24, choices=enum_choices(ContextBundleType))
    objective_hash = models.CharField(max_length=64)
    snapshot_hash = models.CharField(max_length=64)
    content_artifact = models.JSONField()
    content_hash = models.CharField(max_length=64)
    token_count = models.PositiveIntegerField(default=0)
    truncation_report = models.JSONField(default=default_truncation_report)
    data_classification = models.CharField(
        max_length=16,
        choices=enum_choices(DataClassification),
    )
    dlp_policy_version = models.CharField(max_length=64)
    dlp_report_hash = models.CharField(max_length=64)
    identity_hash = models.CharField(max_length=64, unique=True, editable=False, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ImmutableIdentityManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_context_bundles'
        ordering = ['-created_at', '-uid']
        indexes = [
            models.Index(fields=['run', 'stage', 'created_at'], name='aicontext_run_stage_idx'),
            models.Index(fields=['data_classification', 'created_at'], name='aicontext_class_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                check=models.Q(schema_version=CONTEXT_BUNDLE_SCHEMA_VERSION),
                name='aicontext_schema_ck',
            ),
            models.CheckConstraint(
                check=models.Q(bundle_type__in=[item.value for item in ContextBundleType]),
                name='aicontext_type_ck',
            ),
            models.CheckConstraint(
                check=models.Q(data_classification__in=[item.value for item in DataClassification]),
                name='aicontext_classification_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(objective_hash__regex=SHA256_PATTERN)
                    & models.Q(snapshot_hash__regex=SHA256_PATTERN)
                    & models.Q(content_hash__regex=SHA256_PATTERN)
                    & models.Q(dlp_report_hash__regex=SHA256_PATTERN)
                    & models.Q(identity_hash__regex=SHA256_PATTERN)
                ),
                name='aicontext_hashes_ck',
            ),
            models.CheckConstraint(
                check=models.Q(dlp_policy_version__regex=CONTRACT_VERSION_PATTERN),
                name='aicontext_dlp_version_ck',
            ),
        ]

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='Context bundle UID')
        try:
            run = self.run
            stage = self.stage
        except ObjectDoesNotExist:
            raise fixed_validation_error('stage', 'Context Run or Stage is unavailable.') from None
        if stage.run_id != run.uid:
            raise fixed_validation_error('stage', 'Context Stage does not belong to the AIRun.')
        if self.retrieval_trace_id is not None:
            try:
                retrieval_trace = self.retrieval_trace
            except ObjectDoesNotExist:
                raise fixed_validation_error('retrieval_trace', 'Retrieval trace is unavailable.') from None
            if (
                retrieval_trace.run_id != run.uid
                or retrieval_trace.stage_id != stage.uid
            ):
                raise fixed_validation_error(
                    'retrieval_trace',
                    'Retrieval trace does not belong to the same Run and Stage.',
                )
        if self.schema_version != CONTEXT_BUNDLE_SCHEMA_VERSION:
            raise fixed_validation_error('schema_version', 'Context bundle version is invalid.')
        self.bundle_type = _closed_value(
            ContextBundleType,
            self.bundle_type,
            field='bundle_type',
            label='Context bundle type',
        )
        self.objective_hash = validate_digest(
            self.objective_hash,
            field='objective_hash',
            label='Context objective hash',
        )
        self.snapshot_hash = validate_digest(
            self.snapshot_hash,
            field='snapshot_hash',
            label='Context snapshot hash',
        )
        project_uid = direct_project_uid(run)
        self.content_artifact = validate_artifact(
            self.content_artifact,
            field='content_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.CONTEXT_BUNDLE,),
        )
        self.content_hash = validate_digest(
            self.content_hash,
            field='content_hash',
            label='Context content hash',
        )
        if artifact_sha256(self.content_artifact, field='content_artifact') != self.content_hash:
            raise fixed_validation_error('content_hash', 'Context hash does not match content artifact.')
        if type(self.token_count) is not int or self.token_count < 0:
            raise fixed_validation_error('token_count', 'Context token count is invalid.')
        self.truncation_report = validate_truncation_report(self.truncation_report)
        self.data_classification = _closed_value(
            DataClassification,
            self.data_classification,
            field='data_classification',
            label='Data classification',
        )
        self.dlp_policy_version = validate_contract_version(
            self.dlp_policy_version,
            field='dlp_policy_version',
            label='DLP policy version',
        )
        self.dlp_report_hash = validate_digest(
            self.dlp_report_hash,
            field='dlp_report_hash',
            label='DLP report hash',
        )
        truncation_hash = canonical_hash(self.truncation_report, field='truncation_report')
        self.identity_hash = canonical_hash(
            {
                'run_uid': str(run.uid),
                'stage_uid': str(stage.uid),
                'retrieval_trace_uid_or_null': (
                    None if self.retrieval_trace_id is None else str(self.retrieval_trace_id)
                ),
                'schema_version': self.schema_version,
                'bundle_type': self.bundle_type,
                'objective_hash': self.objective_hash,
                'snapshot_hash': self.snapshot_hash,
                'content_artifact_uid': self.content_artifact['artifact_uid'],
                'content_hash': self.content_hash,
                'token_count': self.token_count,
                'truncation_hash': truncation_hash,
                'data_classification': self.data_classification,
                'dlp_policy_version': self.dlp_policy_version,
                'dlp_report_hash': self.dlp_report_hash,
            }
        )

    def save(self, *args, **kwargs):
        self.identity_hash = ''
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=kwargs.get('using'))
        include_update_fields(kwargs, 'content_artifact', 'truncation_report', 'identity_hash')
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f'ContextBundle {self.uid}'


__all__ = ['ContextBundle', 'RetrievalTrace']
