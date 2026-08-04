"""Durable AIRun, stage, and append-only transition records."""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import models

from apps.ai_orchestration.contracts import (
    CONTRACT_VERSION_PATTERN,
    IDENTIFIER_PATTERN,
    SHA256_PATTERN,
    AIContractValidationError,
    RunStatus,
    RunType,
    StageStatus,
    compute_stage_idempotency_key,
)
from apps.ai_orchestration.model_support import (
    AIRUN_CHECKPOINT_SCHEMA_VERSION,
    SAFE_CODE_PATTERN,
    AppendOnlyManager,
    ImmutableIdentityManager,
    ImmutableIdentityMixin,
    artifact_sha256,
    checkpoint_hash,
    direct_project_uid,
    enum_choices,
    fixed_validation_error,
    include_update_fields,
    validate_artifact,
    validate_contract_version,
    validate_digest,
    validate_identifier,
    validate_checkpoint,
    validated_uuid4,
    validated_uuid7,
)
from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts.manifest import ArtifactType


RUN_TERMINAL_STATUSES = (
    RunStatus.SUCCEEDED.value,
    RunStatus.FAILED.value,
    RunStatus.CANCELLED.value,
    RunStatus.BUDGET_EXCEEDED.value,
    RunStatus.DEAD_LETTER.value,
    RunStatus.SUPERSEDED.value,
)


def _closed_value(enum_type, value: object, *, field: str, label: str) -> str:
    try:
        return enum_type.parse(value).value
    except AIContractValidationError:
        raise fixed_validation_error(field, f'{label} is invalid.') from None


class AIRun(ImmutableIdentityMixin):
    """One immutable-input, recoverable AI workflow execution."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'project_id',
        'actor_id',
        'run_type',
        'objective',
        'workflow_name',
        'workflow_version',
        'workflow_hash',
        'input_artifact',
        'input_hash',
        'idempotency_key',
        'client_idempotency_key_digest',
        'parent_run_id',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'idempotency_key'
    _STRICT_INTEGER_FIELDS = ('version', 'next_transition_sequence', 'requeue_count')
    _STRICT_BOOLEAN_FIELDS = ('last_error_retryable',)

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.PROTECT,
        related_name='ai_runs',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='ai_runs',
        null=True,
        blank=True,
    )
    run_type = models.CharField(max_length=32, choices=enum_choices(RunType))
    objective = models.TextField(max_length=4096)
    workflow_name = models.CharField(max_length=64)
    workflow_version = models.CharField(max_length=64)
    workflow_hash = models.CharField(max_length=64)
    status = models.CharField(
        max_length=32,
        choices=enum_choices(RunStatus),
        default=RunStatus.CREATED.value,
    )
    current_stage_key = models.CharField(max_length=64, null=True, blank=True)
    input_artifact = models.JSONField()
    input_hash = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=64)
    client_idempotency_key_digest = models.CharField(max_length=64)
    parent_run = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        related_name='child_runs',
        null=True,
        blank=True,
    )
    version = models.PositiveBigIntegerField(default=1)
    next_transition_sequence = models.PositiveBigIntegerField(default=1)
    checkpoint_schema_version = models.CharField(
        max_length=32,
        default=AIRUN_CHECKPOINT_SCHEMA_VERSION,
        editable=False,
    )
    checkpoint = models.JSONField(default=dict, blank=True)
    checkpoint_hash = models.CharField(max_length=64, editable=False, blank=True)
    pause_requested_at = models.DateTimeField(null=True, blank=True)
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=64, null=True, blank=True)
    last_error_digest = models.CharField(max_length=64, null=True, blank=True)
    last_error_retryable = models.BooleanField(null=True, blank=True)
    requeue_count = models.PositiveIntegerField(default=0)
    last_requeued_at = models.DateTimeField(null=True, blank=True)
    last_requeued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='requeued_ai_runs',
        null=True,
        blank=True,
    )
    last_requeue_reason_code = models.CharField(max_length=64, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ImmutableIdentityManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_runs'
        ordering = ['-created_at', '-uid']
        indexes = [
            models.Index(fields=['project', 'status', 'created_at'], name='airun_project_status_idx'),
            models.Index(fields=['status', 'heartbeat_at'], name='airun_watchdog_idx'),
            models.Index(fields=['parent_run', 'created_at'], name='airun_parent_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'idempotency_key'],
                name='airun_project_idem_uq',
            ),
            models.UniqueConstraint(
                fields=['project', 'client_idempotency_key_digest'],
                name='airun_project_client_idem_uq',
            ),
            models.CheckConstraint(
                check=models.Q(run_type__in=[item.value for item in RunType]),
                name='airun_run_type_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in RunStatus]),
                name='airun_status_ck',
            ),
            models.CheckConstraint(
                check=models.Q(workflow_name__regex=IDENTIFIER_PATTERN),
                name='airun_workflow_name_ck',
            ),
            models.CheckConstraint(
                check=models.Q(workflow_version__regex=CONTRACT_VERSION_PATTERN),
                name='airun_workflow_version_ck',
            ),
            models.CheckConstraint(
                check=models.Q(workflow_hash__regex=SHA256_PATTERN),
                name='airun_workflow_hash_ck',
            ),
            models.CheckConstraint(
                check=models.Q(input_hash__regex=SHA256_PATTERN),
                name='airun_input_hash_ck',
            ),
            models.CheckConstraint(
                check=models.Q(idempotency_key__regex=SHA256_PATTERN),
                name='airun_idem_hash_ck',
            ),
            models.CheckConstraint(
                check=models.Q(client_idempotency_key_digest__regex=SHA256_PATTERN),
                name='airun_client_idem_hash_ck',
            ),
            models.CheckConstraint(
                check=models.Q(checkpoint_schema_version=AIRUN_CHECKPOINT_SCHEMA_VERSION),
                name='airun_checkpoint_ver_ck',
            ),
            models.CheckConstraint(
                check=models.Q(checkpoint_hash__regex=SHA256_PATTERN),
                name='airun_checkpoint_hash_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(current_stage_key__isnull=True)
                    | models.Q(current_stage_key__regex=IDENTIFIER_PATTERN)
                ),
                name='airun_current_stage_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_code__isnull=True)
                    | models.Q(last_error_code__regex=SAFE_CODE_PATTERN)
                ),
                name='airun_error_code_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_digest__isnull=True)
                    | models.Q(last_error_digest__regex=SHA256_PATTERN)
                ),
                name='airun_error_digest_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_requeue_reason_code__isnull=True)
                    | models.Q(last_requeue_reason_code__regex=SAFE_CODE_PATTERN)
                ),
                name='airun_requeue_code_ck',
            ),
            models.CheckConstraint(
                check=models.Q(version__gte=1, next_transition_sequence__gte=1),
                name='airun_versions_positive_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(status__in=RUN_TERMINAL_STATUSES, completed_at__isnull=False)
                    | (
                        ~models.Q(status__in=RUN_TERMINAL_STATUSES)
                        & models.Q(completed_at__isnull=True)
                    )
                ),
                name='airun_completed_status_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        requeue_count=0,
                        last_requeued_at__isnull=True,
                        last_requeued_by__isnull=True,
                        last_requeue_reason_code__isnull=True,
                    )
                    | (
                        models.Q(
                            requeue_count__gte=1,
                            last_requeued_at__isnull=False,
                            last_requeue_reason_code__isnull=False,
                        )
                        & models.Q(last_requeue_reason_code__regex=SAFE_CODE_PATTERN)
                    )
                ),
                name='airun_requeue_audit_ck',
            ),
        ]

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='AIRun UID')
        project_uid = direct_project_uid(self)
        self.run_type = _closed_value(RunType, self.run_type, field='run_type', label='Run type')
        self.status = _closed_value(RunStatus, self.status, field='status', label='Run status')
        if type(self.objective) is not str or not 1 <= len(self.objective) <= 4096:
            raise fixed_validation_error('objective', 'AIRun objective length is invalid.')
        try:
            self.objective.encode('utf-8')
        except UnicodeEncodeError:
            raise fixed_validation_error('objective', 'AIRun objective must be valid UTF-8.') from None
        self.workflow_name = validate_identifier(
            self.workflow_name,
            field='workflow_name',
            label='Workflow name',
        )
        self.workflow_version = validate_contract_version(
            self.workflow_version,
            field='workflow_version',
            label='Workflow version',
        )
        self.workflow_hash = validate_digest(
            self.workflow_hash,
            field='workflow_hash',
            label='Workflow hash',
        )
        if self.current_stage_key is not None:
            self.current_stage_key = validate_identifier(
                self.current_stage_key,
                field='current_stage_key',
                label='Current stage key',
            )
        self.input_artifact = validate_artifact(
            self.input_artifact,
            field='input_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.CONTEXT_BUNDLE, ArtifactType.REPORT),
        )
        self.input_hash = validate_digest(self.input_hash, field='input_hash', label='Input hash')
        if artifact_sha256(self.input_artifact, field='input_artifact') != self.input_hash:
            raise fixed_validation_error('input_hash', 'Input hash does not match the input artifact.')
        self.idempotency_key = validate_digest(
            self.idempotency_key,
            field='idempotency_key',
            label='Run idempotency key',
        )
        self.client_idempotency_key_digest = validate_digest(
            self.client_idempotency_key_digest,
            field='client_idempotency_key_digest',
            label='Client idempotency key digest',
        )
        if self.parent_run_id is not None:
            if self.parent_run_id == self.uid:
                raise fixed_validation_error('parent_run', 'AIRun cannot be its own parent.')
            try:
                parent = self.parent_run
            except ObjectDoesNotExist:
                raise fixed_validation_error('parent_run', 'Parent AIRun is unavailable.') from None
            if parent.project_id != self.project_id:
                raise fixed_validation_error('parent_run', 'Parent AIRun project does not match.')
        if type(self.version) is not int or self.version < 1:
            raise fixed_validation_error('version', 'AIRun version must be positive.')
        if type(self.next_transition_sequence) is not int or self.next_transition_sequence < 1:
            raise fixed_validation_error(
                'next_transition_sequence',
                'AIRun transition sequence must be positive.',
            )
        if self.checkpoint_schema_version != AIRUN_CHECKPOINT_SCHEMA_VERSION:
            raise fixed_validation_error('checkpoint_schema_version', 'Checkpoint version is invalid.')
        self.checkpoint = validate_checkpoint(self.checkpoint)
        if self.checkpoint.get('run_uid', str(self.uid)) != str(self.uid):
            raise fixed_validation_error('checkpoint', 'Checkpoint AIRun UID does not match.')
        if self.checkpoint.get('workflow_hash', self.workflow_hash) != self.workflow_hash:
            raise fixed_validation_error('checkpoint', 'Checkpoint workflow hash does not match.')
        if (
            'current_stage_key' in self.checkpoint
            and self.checkpoint['current_stage_key'] != self.current_stage_key
        ):
            raise fixed_validation_error('checkpoint', 'Checkpoint current stage does not match.')
        self.checkpoint_hash = checkpoint_hash(self.checkpoint)
        if self.last_error_code is not None:
            self.last_error_code = validate_identifier(
                self.last_error_code,
                field='last_error_code',
                label='Run error code',
            )
        if self.last_error_digest is not None:
            self.last_error_digest = validate_digest(
                self.last_error_digest,
                field='last_error_digest',
                label='Run error digest',
            )
        if self.last_requeue_reason_code is not None:
            self.last_requeue_reason_code = validate_identifier(
                self.last_requeue_reason_code,
                field='last_requeue_reason_code',
                label='Run requeue reason',
            )
        is_terminal = self.status in RUN_TERMINAL_STATUSES
        if is_terminal != (self.completed_at is not None):
            raise fixed_validation_error('completed_at', 'AIRun completion timestamp is inconsistent.')
        if self.requeue_count == 0:
            if (
                self.last_requeued_at is not None
                or self.last_requeued_by_id is not None
                or self.last_requeue_reason_code is not None
            ):
                raise fixed_validation_error('requeue_count', 'AIRun requeue audit is inconsistent.')
        elif self.last_requeued_at is None or self.last_requeue_reason_code is None:
            raise fixed_validation_error('requeue_count', 'AIRun requeue audit is incomplete.')

    def save(self, *args, **kwargs):
        self.checkpoint_hash = ''
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=kwargs.get('using'))
        include_update_fields(kwargs, 'checkpoint_hash', 'input_artifact')
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f'AIRun {self.uid}'


class AIRunStage(ImmutableIdentityMixin):
    """One idempotent, lease-governed logical stage of an AIRun."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'run_id',
        'stage_key',
        'ordinal',
        'definition_hash',
        'input_hash',
        'contract_hash',
        'idempotency_key',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'idempotency_key'
    _STRICT_INTEGER_FIELDS = ('ordinal', 'version', 'attempts', 'max_attempts')
    _STRICT_BOOLEAN_FIELDS = ('last_error_retryable',)

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    run = models.ForeignKey(AIRun, on_delete=models.PROTECT, related_name='stages')
    stage_key = models.CharField(max_length=64)
    ordinal = models.PositiveIntegerField()
    definition_hash = models.CharField(max_length=64)
    status = models.CharField(
        max_length=32,
        choices=enum_choices(StageStatus),
        default=StageStatus.PENDING.value,
    )
    input_hash = models.CharField(max_length=64)
    contract_hash = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=64, unique=True, editable=False, blank=True)
    version = models.PositiveBigIntegerField(default=1)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=8)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    lease_owner = models.CharField(max_length=128, null=True, blank=True)
    lease_token = models.UUIDField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    checkpoint_schema_version = models.CharField(
        max_length=32,
        default=AIRUN_CHECKPOINT_SCHEMA_VERSION,
        editable=False,
    )
    checkpoint = models.JSONField(default=dict, blank=True)
    checkpoint_hash = models.CharField(max_length=64, editable=False, blank=True)
    output_schema_version = models.CharField(max_length=64, null=True, blank=True)
    output_artifact = models.JSONField(null=True, blank=True)
    output_hash = models.CharField(max_length=64, null=True, blank=True)
    last_error_code = models.CharField(max_length=64, null=True, blank=True)
    last_error_digest = models.CharField(max_length=64, null=True, blank=True)
    last_error_retryable = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ImmutableIdentityManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_run_stages'
        ordering = ['run_id', 'ordinal']
        indexes = [
            models.Index(fields=['status', 'next_retry_at', 'created_at'], name='aistage_ready_idx'),
            models.Index(fields=['status', 'lease_expires_at'], name='aistage_lease_idx'),
            models.Index(fields=['run', 'status', 'ordinal'], name='aistage_run_status_idx'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['run', 'stage_key'], name='aistage_run_key_uq'),
            models.UniqueConstraint(fields=['run', 'ordinal'], name='aistage_run_ordinal_uq'),
            models.CheckConstraint(
                check=models.Q(stage_key__regex=IDENTIFIER_PATTERN),
                name='aistage_key_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in StageStatus]),
                name='aistage_status_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(definition_hash__regex=SHA256_PATTERN)
                    & models.Q(input_hash__regex=SHA256_PATTERN)
                    & models.Q(contract_hash__regex=SHA256_PATTERN)
                    & models.Q(idempotency_key__regex=SHA256_PATTERN)
                    & models.Q(checkpoint_hash__regex=SHA256_PATTERN)
                ),
                name='aistage_identity_hashes_ck',
            ),
            models.CheckConstraint(
                check=models.Q(checkpoint_schema_version=AIRUN_CHECKPOINT_SCHEMA_VERSION),
                name='aistage_checkpoint_ver_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(ordinal__gte=1, version__gte=1, max_attempts__gte=1, max_attempts__lte=32)
                    & models.Q(attempts__lte=models.F('max_attempts'))
                ),
                name='aistage_numeric_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=StageStatus.PROCESSING.value,
                        lease_owner__isnull=False,
                        lease_token__isnull=False,
                        lease_expires_at__isnull=False,
                    )
                    | (
                        ~models.Q(status=StageStatus.PROCESSING.value)
                        & models.Q(
                            lease_owner__isnull=True,
                            lease_token__isnull=True,
                            lease_expires_at__isnull=True,
                        )
                    )
                ),
                name='aistage_lease_tuple_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=StageStatus.SUCCEEDED.value,
                        output_schema_version__isnull=False,
                        output_artifact__isnull=False,
                        output_hash__isnull=False,
                        output_hash__regex=SHA256_PATTERN,
                        completed_at__isnull=False,
                    )
                    | (
                        ~models.Q(status=StageStatus.SUCCEEDED.value)
                        & models.Q(
                            output_schema_version__isnull=True,
                            output_artifact__isnull=True,
                            output_hash__isnull=True,
                            completed_at__isnull=True,
                        )
                    )
                ),
                name='aistage_output_status_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_code__isnull=True)
                    | models.Q(last_error_code__regex=SAFE_CODE_PATTERN)
                ),
                name='aistage_error_code_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_digest__isnull=True)
                    | models.Q(last_error_digest__regex=SHA256_PATTERN)
                ),
                name='aistage_error_digest_ck',
            ),
        ]

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='AIRun stage UID')
        try:
            run = self.run
        except ObjectDoesNotExist:
            raise fixed_validation_error('run', 'AIRun is unavailable.') from None
        self.stage_key = validate_identifier(self.stage_key, field='stage_key', label='Stage key')
        self.status = _closed_value(StageStatus, self.status, field='status', label='Stage status')
        if type(self.ordinal) is not int or self.ordinal < 1:
            raise fixed_validation_error('ordinal', 'Stage ordinal must be positive.')
        self.definition_hash = validate_digest(
            self.definition_hash,
            field='definition_hash',
            label='Stage definition hash',
        )
        self.input_hash = validate_digest(self.input_hash, field='input_hash', label='Stage input hash')
        self.contract_hash = validate_digest(
            self.contract_hash,
            field='contract_hash',
            label='Stage contract hash',
        )
        try:
            self.idempotency_key = compute_stage_idempotency_key(
                run_uid=run.uid,
                stage_key=self.stage_key,
                definition_hash=self.definition_hash,
                input_hash=self.input_hash,
                contract_hash=self.contract_hash,
            )
        except AIContractValidationError:
            raise fixed_validation_error('idempotency_key', 'Stage identity is invalid.') from None
        if type(self.version) is not int or self.version < 1:
            raise fixed_validation_error('version', 'Stage version must be positive.')
        if (
            type(self.attempts) is not int
            or type(self.max_attempts) is not int
            or self.attempts < 0
            or not 1 <= self.max_attempts <= 32
            or self.attempts > self.max_attempts
        ):
            raise fixed_validation_error('attempts', 'Stage attempts are invalid.')
        lease_values = (self.lease_owner, self.lease_token, self.lease_expires_at)
        lease_is_empty = all(value is None for value in lease_values)
        lease_is_complete = all(value is not None for value in lease_values)
        if self.status == StageStatus.PROCESSING.value:
            if not lease_is_complete:
                raise fixed_validation_error('lease_token', 'Processing stage requires a complete lease.')
            if (
                type(self.lease_owner) is not str
                or not self.lease_owner.isascii()
                or not self.lease_owner
                or any(ord(char) < 33 or ord(char) > 126 for char in self.lease_owner)
            ):
                raise fixed_validation_error('lease_owner', 'Stage lease owner is invalid.')
            self.lease_token = validated_uuid4(
                self.lease_token,
                field='lease_token',
                label='Stage lease token',
            )
        elif not lease_is_empty:
            raise fixed_validation_error('lease_token', 'Only a processing stage may hold a lease.')
        self.checkpoint = validate_checkpoint(self.checkpoint)
        if self.checkpoint.get('run_uid', str(run.uid)) != str(run.uid):
            raise fixed_validation_error('checkpoint', 'Stage checkpoint AIRun UID does not match.')
        if self.checkpoint.get('workflow_hash', run.workflow_hash) != run.workflow_hash:
            raise fixed_validation_error('checkpoint', 'Stage checkpoint workflow hash does not match.')
        if (
            'current_stage_key' in self.checkpoint
            and self.checkpoint['current_stage_key'] != self.stage_key
        ):
            raise fixed_validation_error('checkpoint', 'Stage checkpoint key does not match.')
        self.checkpoint_hash = checkpoint_hash(self.checkpoint)
        project_uid = direct_project_uid(run)
        if self.status == StageStatus.SUCCEEDED.value:
            if self.output_schema_version is None or self.output_artifact is None:
                raise fixed_validation_error('output_artifact', 'Successful stage output is incomplete.')
            self.output_schema_version = validate_contract_version(
                self.output_schema_version,
                field='output_schema_version',
                label='Stage output Schema version',
            )
            self.output_artifact = validate_artifact(
                self.output_artifact,
                field='output_artifact',
                project_uid=project_uid,
                allowed_types=(ArtifactType.REPORT, ArtifactType.CONTEXT_BUNDLE, ArtifactType.MODEL_RESPONSE),
            )
            self.output_hash = validate_digest(
                self.output_hash,
                field='output_hash',
                label='Stage output hash',
            )
            if artifact_sha256(self.output_artifact, field='output_artifact') != self.output_hash:
                raise fixed_validation_error('output_hash', 'Stage output hash does not match artifact.')
            if self.completed_at is None:
                raise fixed_validation_error('completed_at', 'Successful stage requires completion time.')
        elif any(
            value is not None
            for value in (self.output_schema_version, self.output_artifact, self.output_hash, self.completed_at)
        ):
            raise fixed_validation_error('output_artifact', 'Non-success stage cannot persist output.')
        if self.last_error_code is not None:
            self.last_error_code = validate_identifier(
                self.last_error_code,
                field='last_error_code',
                label='Stage error code',
            )
        if self.last_error_digest is not None:
            self.last_error_digest = validate_digest(
                self.last_error_digest,
                field='last_error_digest',
                label='Stage error digest',
            )

    def save(self, *args, **kwargs):
        self.idempotency_key = ''
        self.checkpoint_hash = ''
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=kwargs.get('using'))
        include_update_fields(
            kwargs,
            'idempotency_key',
            'checkpoint_hash',
            'output_artifact',
        )
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f'AIRunStage {self.uid}'


class TransitionTargetKind(models.TextChoices):
    RUN = 'run', 'Run'
    STAGE = 'stage', 'Stage'


class AIRunTransition(ImmutableIdentityMixin):
    """Append-only evidence for one accepted Run or Stage transition."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'run_id',
        'sequence',
        'target_kind',
        'stage_id',
        'from_status',
        'to_status',
        'run_version_before',
        'run_version_after',
        'stage_version_before',
        'stage_version_after',
        'reason_code',
        'checkpoint_hash',
        'actor_id',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'sequence'
    _STRICT_INTEGER_FIELDS = (
        'sequence',
        'run_version_before',
        'run_version_after',
        'stage_version_before',
        'stage_version_after',
    )

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    run = models.ForeignKey(AIRun, on_delete=models.PROTECT, related_name='transitions')
    sequence = models.PositiveBigIntegerField()
    target_kind = models.CharField(max_length=8, choices=TransitionTargetKind.choices)
    stage = models.ForeignKey(
        AIRunStage,
        on_delete=models.PROTECT,
        related_name='transitions',
        null=True,
        blank=True,
    )
    from_status = models.CharField(max_length=32)
    to_status = models.CharField(max_length=32)
    run_version_before = models.PositiveBigIntegerField()
    run_version_after = models.PositiveBigIntegerField()
    stage_version_before = models.PositiveBigIntegerField(null=True, blank=True)
    stage_version_after = models.PositiveBigIntegerField(null=True, blank=True)
    reason_code = models.CharField(max_length=64)
    checkpoint_hash = models.CharField(max_length=64)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='ai_run_transitions',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = AppendOnlyManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_run_transitions'
        ordering = ['run_id', 'sequence']
        indexes = [
            models.Index(fields=['run', 'created_at'], name='aitransition_run_time_idx'),
            models.Index(fields=['stage', 'created_at'], name='aitransition_stage_idx'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['run', 'sequence'], name='aitransition_run_seq_uq'),
            models.CheckConstraint(
                check=models.Q(target_kind__in=TransitionTargetKind.values),
                name='aitransition_target_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(target_kind=TransitionTargetKind.RUN, stage__isnull=True)
                    | models.Q(target_kind=TransitionTargetKind.STAGE, stage__isnull=False)
                ),
                name='aitransition_stage_target_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        target_kind=TransitionTargetKind.RUN,
                        from_status__in=[item.value for item in RunStatus],
                        to_status__in=[item.value for item in RunStatus],
                        stage_version_before__isnull=True,
                        stage_version_after__isnull=True,
                    )
                    | models.Q(
                        target_kind=TransitionTargetKind.STAGE,
                        from_status__in=[item.value for item in StageStatus],
                        to_status__in=[item.value for item in StageStatus],
                        stage_version_before__isnull=False,
                        stage_version_after__isnull=False,
                    )
                ),
                name='aitransition_status_kind_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(sequence__gte=1, run_version_before__gte=1)
                    & models.Q(run_version_after=models.F('run_version_before') + 1)
                ),
                name='aitransition_run_version_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        stage_version_before__isnull=True,
                        stage_version_after__isnull=True,
                    )
                    | (
                        models.Q(stage_version_before__gte=1)
                        & models.Q(stage_version_after=models.F('stage_version_before') + 1)
                    )
                ),
                name='aitransition_stage_ver_ck',
            ),
            models.CheckConstraint(
                check=(
                    ~models.Q(from_status=models.F('to_status'))
                    & models.Q(reason_code__regex=SAFE_CODE_PATTERN)
                    & models.Q(checkpoint_hash__regex=SHA256_PATTERN)
                ),
                name='aitransition_evidence_ck',
            ),
        ]

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='Transition UID')
        try:
            run = self.run
        except ObjectDoesNotExist:
            raise fixed_validation_error('run', 'AIRun is unavailable.') from None
        if self.target_kind not in TransitionTargetKind.values:
            raise fixed_validation_error('target_kind', 'Transition target is invalid.')
        if self.target_kind == TransitionTargetKind.RUN:
            if self.stage_id is not None:
                raise fixed_validation_error('stage', 'Run transition cannot reference a stage.')
            self.from_status = _closed_value(
                RunStatus,
                self.from_status,
                field='from_status',
                label='Run source status',
            )
            self.to_status = _closed_value(
                RunStatus,
                self.to_status,
                field='to_status',
                label='Run target status',
            )
            if self.stage_version_before is not None or self.stage_version_after is not None:
                raise fixed_validation_error('stage_version_before', 'Run transition cannot have stage versions.')
        else:
            try:
                stage = self.stage
            except ObjectDoesNotExist:
                raise fixed_validation_error('stage', 'Stage transition requires a stage.') from None
            if stage is None or stage.run_id != run.uid:
                raise fixed_validation_error('stage', 'Transition stage does not belong to the AIRun.')
            self.from_status = _closed_value(
                StageStatus,
                self.from_status,
                field='from_status',
                label='Stage source status',
            )
            self.to_status = _closed_value(
                StageStatus,
                self.to_status,
                field='to_status',
                label='Stage target status',
            )
            if self.stage_version_before is None or self.stage_version_after is None:
                raise fixed_validation_error('stage_version_before', 'Stage transition versions are required.')
            if self.stage_version_after != self.stage_version_before + 1:
                raise fixed_validation_error('stage_version_after', 'Stage version transition is invalid.')
        if self.from_status == self.to_status:
            raise fixed_validation_error('to_status', 'Transition must change status.')
        if type(self.sequence) is not int or self.sequence < 1:
            raise fixed_validation_error('sequence', 'Transition sequence must be positive.')
        if (
            type(self.run_version_before) is not int
            or self.run_version_before < 1
            or self.run_version_after != self.run_version_before + 1
        ):
            raise fixed_validation_error('run_version_after', 'Run version transition is invalid.')
        self.reason_code = validate_identifier(
            self.reason_code,
            field='reason_code',
            label='Transition reason code',
        )
        self.checkpoint_hash = validate_digest(
            self.checkpoint_hash,
            field='checkpoint_hash',
            label='Transition checkpoint hash',
        )

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise fixed_validation_error('sequence', 'Transition evidence is append-only.', 'immutable')
        self.full_clean(validate_unique=False, validate_constraints=False)
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def delete(self, *args, **kwargs):
        raise fixed_validation_error('sequence', 'Transition evidence is append-only.', 'immutable')

    def __str__(self):
        return f'AIRunTransition {self.run_id}:{self.sequence}'


__all__ = [
    'AIRun',
    'AIRunStage',
    'AIRunTransition',
    'TransitionTargetKind',
]
