"""Immutable Prompt/Route identities and durable provider result records."""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import models

from apps.ai_orchestration.context_models import ContextBundle
from apps.ai_orchestration.contracts import (
    CONTRACT_VERSION_PATTERN,
    IDENTIFIER_PATTERN,
    SHA256_PATTERN,
    AIContractValidationError,
    AIErrorCode,
    ConfigurationScope,
    DataClassification,
    DispatchCertainty,
    InvocationKind,
    InvocationStatus,
    LLMRole,
    ModelRouteStatus,
    PromptVersionStatus,
    ProviderName,
    compute_invocation_idempotency_key,
)
from apps.ai_orchestration.model_support import (
    SAFE_PROVIDER_ID_PATTERN,
    SEMVER_PATTERN,
    ImmutableIdentityManager,
    ImmutableIdentityMixin,
    artifact_sha256,
    canonical_hash,
    direct_project_uid,
    enum_choices,
    fixed_validation_error,
    include_update_fields,
    normalize_decimal,
    optional_artifact,
    validate_artifact,
    validate_contract_version,
    validate_digest,
    validate_identifier,
    validate_safe_provider_id,
    validate_semver,
    validated_uuid7,
)
from apps.ai_orchestration.run_models import AIRun, AIRunStage
from apps.core.identifiers import generate_uuid7
from apps.knowledge.artifacts.manifest import ArtifactType


MODEL_ID_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$'
CURRENCY_PATTERN = r'^[A-Z]{3,8}$'
TEMPLATE_PATH_PATTERN = r'^prompts/[a-z][a-z0-9_.-]*/[a-z][a-z0-9_.-]*/[^/]+\.j2$'
_MODEL_ID_RE = re.compile(MODEL_ID_PATTERN, re.ASCII)
_SAFE_PROVIDER_ID_RE = re.compile(SAFE_PROVIDER_ID_PATTERN, re.ASCII)
_CLASSIFICATION_RANK = {
    DataClassification.INTERNAL.value: 0,
    DataClassification.CONFIDENTIAL.value: 1,
    DataClassification.RESTRICTED.value: 2,
}


def _closed_value(enum_type, value: object, *, field: str, label: str) -> str:
    try:
        return enum_type.parse(value).value
    except AIContractValidationError:
        raise fixed_validation_error(field, f'{label} is invalid.') from None


def _scope_project_uid(instance) -> object | None:
    if instance.scope == ConfigurationScope.PLATFORM.value:
        if instance.project_id is not None:
            raise fixed_validation_error('project', 'Platform scope cannot reference a project.')
        return None
    if instance.scope == ConfigurationScope.PROJECT.value:
        if instance.project_id is None:
            raise fixed_validation_error('project', 'Project scope requires a project.')
        return direct_project_uid(instance)
    raise fixed_validation_error('scope', 'Configuration scope is invalid.')


class PromptVersion(ImmutableIdentityMixin):
    """An immutable prompt, Schema, and ToolPolicy identity."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'scope',
        'project_id',
        'role',
        'name',
        'semantic_version',
        'template_path',
        'template_hash',
        'output_schema_version',
        'output_schema_hash',
        'tool_policy_version',
        'tool_policy_hash',
        'identity_hash',
        'created_by_id',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'identity_hash'
    _BULK_PROTECTED_FIELDS = ('active_slot',)

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    scope = models.CharField(max_length=16, choices=enum_choices(ConfigurationScope))
    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.PROTECT,
        related_name='prompt_versions',
        null=True,
        blank=True,
    )
    role = models.CharField(max_length=32, choices=enum_choices(LLMRole))
    name = models.CharField(max_length=64)
    semantic_version = models.CharField(max_length=64)
    template_path = models.CharField(max_length=255)
    template_hash = models.CharField(max_length=64)
    output_schema_version = models.CharField(max_length=64)
    output_schema_hash = models.CharField(max_length=64)
    tool_policy_version = models.CharField(max_length=64)
    tool_policy_hash = models.CharField(max_length=64)
    identity_hash = models.CharField(max_length=64, unique=True, editable=False, blank=True)
    status = models.CharField(
        max_length=16,
        choices=enum_choices(PromptVersionStatus),
        default=PromptVersionStatus.DRAFT.value,
    )
    active_slot = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        editable=False,
    )
    evaluation_artifact = models.JSONField(null=True, blank=True)
    evaluation_hash = models.CharField(max_length=64, null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='created_prompt_versions',
        null=True,
        blank=True,
    )
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='activated_prompt_versions',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    objects = ImmutableIdentityManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_prompt_versions'
        ordering = ['scope', 'project_id', 'role', 'name', '-created_at']
        indexes = [
            models.Index(fields=['scope', 'project', 'role', 'status'], name='aiprompt_resolution_idx'),
            models.Index(fields=['role', 'name', 'status'], name='aiprompt_lifecycle_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                check=(
                    models.Q(scope=ConfigurationScope.PLATFORM.value, project__isnull=True)
                    | models.Q(scope=ConfigurationScope.PROJECT.value, project__isnull=False)
                ),
                name='aiprompt_scope_project_ck',
            ),
            models.CheckConstraint(
                check=models.Q(role__in=[item.value for item in LLMRole]),
                name='aiprompt_role_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in PromptVersionStatus]),
                name='aiprompt_status_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(name__regex=IDENTIFIER_PATTERN)
                    & models.Q(semantic_version__regex=SEMVER_PATTERN)
                    & models.Q(template_path__regex=TEMPLATE_PATH_PATTERN)
                    & models.Q(output_schema_version__regex=CONTRACT_VERSION_PATTERN)
                    & models.Q(tool_policy_version__regex=CONTRACT_VERSION_PATTERN)
                ),
                name='aiprompt_identity_shape_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(template_hash__regex=SHA256_PATTERN)
                    & models.Q(output_schema_hash__regex=SHA256_PATTERN)
                    & models.Q(tool_policy_hash__regex=SHA256_PATTERN)
                    & models.Q(identity_hash__regex=SHA256_PATTERN)
                ),
                name='aiprompt_hashes_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=PromptVersionStatus.ACTIVE.value,
                        active_slot__isnull=False,
                        active_slot__regex=SHA256_PATTERN,
                        evaluation_artifact__isnull=False,
                        evaluation_hash__isnull=False,
                        evaluation_hash__regex=SHA256_PATTERN,
                        activated_at__isnull=False,
                    )
                    | (
                        ~models.Q(status=PromptVersionStatus.ACTIVE.value)
                        & models.Q(active_slot__isnull=True)
                    )
                ),
                name='aiprompt_active_slot_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(evaluation_artifact__isnull=True, evaluation_hash__isnull=True)
                    | models.Q(
                        evaluation_artifact__isnull=False,
                        evaluation_hash__isnull=False,
                        evaluation_hash__regex=SHA256_PATTERN,
                    )
                ),
                name='aiprompt_evaluation_ck',
            ),
        ]

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='PromptVersion UID')
        self.scope = _closed_value(
            ConfigurationScope,
            self.scope,
            field='scope',
            label='Prompt scope',
        )
        project_uid = _scope_project_uid(self)
        self.role = _closed_value(LLMRole, self.role, field='role', label='Prompt role')
        self.name = validate_identifier(self.name, field='name', label='Prompt name')
        self.semantic_version = validate_semver(self.semantic_version)
        expected_path = f'prompts/{self.role}/{self.name}/{self.semantic_version}.j2'
        if type(self.template_path) is not str or self.template_path != expected_path:
            raise fixed_validation_error('template_path', 'Prompt template path is not canonical.')
        self.template_hash = validate_digest(
            self.template_hash,
            field='template_hash',
            label='Prompt template hash',
        )
        self.output_schema_version = validate_contract_version(
            self.output_schema_version,
            field='output_schema_version',
            label='Prompt output Schema version',
        )
        self.output_schema_hash = validate_digest(
            self.output_schema_hash,
            field='output_schema_hash',
            label='Prompt output Schema hash',
        )
        self.tool_policy_version = validate_contract_version(
            self.tool_policy_version,
            field='tool_policy_version',
            label='Prompt ToolPolicy version',
        )
        self.tool_policy_hash = validate_digest(
            self.tool_policy_hash,
            field='tool_policy_hash',
            label='Prompt ToolPolicy hash',
        )
        self.identity_hash = canonical_hash(
            {
                'scope': self.scope,
                'project_uid': None if project_uid is None else str(project_uid),
                'role': self.role,
                'name': self.name,
                'semantic_version': self.semantic_version,
                'template_path': self.template_path,
                'template_hash': self.template_hash,
                'output_schema_version': self.output_schema_version,
                'output_schema_hash': self.output_schema_hash,
                'tool_policy_version': self.tool_policy_version,
                'tool_policy_hash': self.tool_policy_hash,
            }
        )
        self.status = _closed_value(
            PromptVersionStatus,
            self.status,
            field='status',
            label='Prompt status',
        )
        if self.evaluation_artifact is not None:
            self.evaluation_artifact = optional_artifact(
                self.evaluation_artifact,
                field='evaluation_artifact',
                project_uid=project_uid,
                allowed_types=(ArtifactType.REPORT,),
            )
            self.evaluation_hash = validate_digest(
                self.evaluation_hash,
                field='evaluation_hash',
                label='Prompt evaluation hash',
            )
            if artifact_sha256(self.evaluation_artifact, field='evaluation_artifact') != self.evaluation_hash:
                raise fixed_validation_error(
                    'evaluation_hash',
                    'Prompt evaluation hash does not match artifact.',
                )
        elif self.evaluation_hash is not None:
            raise fixed_validation_error('evaluation_hash', 'Evaluation hash requires an artifact.')
        if self.status == PromptVersionStatus.ACTIVE.value:
            if self.evaluation_artifact is None or self.activated_at is None:
                raise fixed_validation_error('status', 'Active PromptVersion lacks evaluation evidence.')
            self.active_slot = canonical_hash(
                {
                    'scope': self.scope,
                    'project_uid': None if project_uid is None else str(project_uid),
                    'role': self.role,
                    'name': self.name,
                },
                field='active_slot',
            )
        else:
            self.active_slot = None

    def save(self, *args, **kwargs):
        self.identity_hash = ''
        self.active_slot = None
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=kwargs.get('using'))
        include_update_fields(
            kwargs,
            'identity_hash',
            'active_slot',
            'evaluation_artifact',
            'evaluation_hash',
        )
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f'PromptVersion {self.uid}'


class LLMModelRoute(ImmutableIdentityMixin):
    """An immutable, SecretRef-backed provider route snapshot."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'scope',
        'project_id',
        'role',
        'name',
        'semantic_version',
        'provider',
        'endpoint_alias',
        'model_id',
        'secret_ref_id',
        'supports_structured_output',
        'supports_tools',
        'supports_vision',
        'supports_provider_idempotency',
        'supports_result_lookup',
        'max_context_tokens',
        'max_output_tokens',
        'default_temperature',
        'default_top_p',
        'max_data_classification',
        'data_residency_policy',
        'connect_timeout_seconds',
        'write_timeout_seconds',
        'read_timeout_seconds',
        'pool_timeout_seconds',
        'input_price_microunits_per_million',
        'output_price_microunits_per_million',
        'cache_price_microunits_per_million',
        'reasoning_price_microunits_per_million',
        'currency',
        'capability_version',
        'capability_hash',
        'fallback_route_id',
        'route_hash',
        'identity_hash',
        'created_by_id',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'identity_hash'
    _BULK_PROTECTED_FIELDS = ('active_slot',)
    _STRICT_INTEGER_FIELDS = (
        'max_context_tokens',
        'max_output_tokens',
        'input_price_microunits_per_million',
        'output_price_microunits_per_million',
        'cache_price_microunits_per_million',
        'reasoning_price_microunits_per_million',
    )
    _STRICT_DECIMAL_FIELDS = (
        'default_temperature',
        'default_top_p',
        'connect_timeout_seconds',
        'write_timeout_seconds',
        'read_timeout_seconds',
        'pool_timeout_seconds',
    )
    _STRICT_BOOLEAN_FIELDS = (
        'supports_structured_output',
        'supports_tools',
        'supports_vision',
        'supports_provider_idempotency',
        'supports_result_lookup',
    )

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    scope = models.CharField(max_length=16, choices=enum_choices(ConfigurationScope))
    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.PROTECT,
        related_name='llm_model_routes',
        null=True,
        blank=True,
    )
    role = models.CharField(max_length=32, choices=enum_choices(LLMRole))
    name = models.CharField(max_length=64)
    semantic_version = models.CharField(max_length=64)
    provider = models.CharField(max_length=16, choices=enum_choices(ProviderName))
    endpoint_alias = models.CharField(max_length=64)
    model_id = models.CharField(max_length=128)
    secret_ref = models.ForeignKey(
        'core.SecretRef',
        on_delete=models.PROTECT,
        related_name='llm_model_routes',
    )
    supports_structured_output = models.BooleanField(default=False)
    supports_tools = models.BooleanField(default=False)
    supports_vision = models.BooleanField(default=False)
    supports_provider_idempotency = models.BooleanField(default=False)
    supports_result_lookup = models.BooleanField(default=False)
    max_context_tokens = models.PositiveIntegerField()
    max_output_tokens = models.PositiveIntegerField()
    default_temperature = models.DecimalField(max_digits=4, decimal_places=3, default=Decimal('0'))
    default_top_p = models.DecimalField(max_digits=4, decimal_places=3, default=Decimal('1'))
    max_data_classification = models.CharField(
        max_length=16,
        choices=enum_choices(DataClassification),
    )
    data_residency_policy = models.CharField(max_length=64)
    connect_timeout_seconds = models.DecimalField(
        max_digits=7,
        decimal_places=3,
        default=Decimal('5'),
    )
    write_timeout_seconds = models.DecimalField(
        max_digits=7,
        decimal_places=3,
        default=Decimal('30'),
    )
    read_timeout_seconds = models.DecimalField(
        max_digits=7,
        decimal_places=3,
        default=Decimal('120'),
    )
    pool_timeout_seconds = models.DecimalField(
        max_digits=7,
        decimal_places=3,
        default=Decimal('5'),
    )
    input_price_microunits_per_million = models.PositiveBigIntegerField(null=True, blank=True)
    output_price_microunits_per_million = models.PositiveBigIntegerField(null=True, blank=True)
    cache_price_microunits_per_million = models.PositiveBigIntegerField(null=True, blank=True)
    reasoning_price_microunits_per_million = models.PositiveBigIntegerField(null=True, blank=True)
    currency = models.CharField(max_length=8, null=True, blank=True)
    capability_version = models.CharField(max_length=64)
    capability_hash = models.CharField(max_length=64)
    fallback_route = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        related_name='primary_routes',
        null=True,
        blank=True,
    )
    route_hash = models.CharField(max_length=64, editable=False, blank=True)
    identity_hash = models.CharField(max_length=64, unique=True, editable=False, blank=True)
    status = models.CharField(
        max_length=16,
        choices=enum_choices(ModelRouteStatus),
        default=ModelRouteStatus.CANDIDATE.value,
    )
    active_slot = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        editable=False,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='created_llm_routes',
        null=True,
        blank=True,
    )
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='activated_llm_routes',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    objects = ImmutableIdentityManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_llm_model_routes'
        ordering = ['scope', 'project_id', 'role', '-created_at']
        indexes = [
            models.Index(fields=['scope', 'project', 'role', 'status'], name='airoute_resolution_idx'),
            models.Index(fields=['provider', 'status'], name='airoute_provider_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                check=(
                    models.Q(scope=ConfigurationScope.PLATFORM.value, project__isnull=True)
                    | models.Q(scope=ConfigurationScope.PROJECT.value, project__isnull=False)
                ),
                name='airoute_scope_project_ck',
            ),
            models.CheckConstraint(
                check=models.Q(role__in=[item.value for item in LLMRole]),
                name='airoute_role_ck',
            ),
            models.CheckConstraint(
                check=models.Q(provider__in=[item.value for item in ProviderName]),
                name='airoute_provider_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in ModelRouteStatus]),
                name='airoute_status_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(name__regex=IDENTIFIER_PATTERN)
                    & models.Q(semantic_version__regex=SEMVER_PATTERN)
                    & models.Q(endpoint_alias__regex=IDENTIFIER_PATTERN)
                    & models.Q(model_id__regex=MODEL_ID_PATTERN)
                    & models.Q(data_residency_policy__regex=IDENTIFIER_PATTERN)
                    & models.Q(capability_version__regex=CONTRACT_VERSION_PATTERN)
                ),
                name='airoute_identity_shape_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(capability_hash__regex=SHA256_PATTERN)
                    & models.Q(route_hash__regex=SHA256_PATTERN)
                    & models.Q(identity_hash__regex=SHA256_PATTERN)
                ),
                name='airoute_hashes_ck',
            ),
            models.CheckConstraint(
                check=models.Q(max_context_tokens__gte=1, max_output_tokens__gte=1),
                name='airoute_token_limits_ck',
            ),
            models.CheckConstraint(
                check=models.Q(
                    max_data_classification__in=[item.value for item in DataClassification]
                ),
                name='airoute_classification_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(default_temperature__gte=0, default_temperature__lte=2)
                    & models.Q(default_top_p__gte=0, default_top_p__lte=1)
                ),
                name='airoute_parameters_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(connect_timeout_seconds__gt=0, connect_timeout_seconds__lte=30)
                    & models.Q(write_timeout_seconds__gt=0, write_timeout_seconds__lte=60)
                    & models.Q(read_timeout_seconds__gt=0, read_timeout_seconds__lte=300)
                    & models.Q(pool_timeout_seconds__gt=0, pool_timeout_seconds__lte=30)
                ),
                name='airoute_timeouts_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        input_price_microunits_per_million__isnull=True,
                        output_price_microunits_per_million__isnull=True,
                        cache_price_microunits_per_million__isnull=True,
                        reasoning_price_microunits_per_million__isnull=True,
                        currency__isnull=True,
                    )
                    | (
                        (
                            models.Q(input_price_microunits_per_million__isnull=False)
                            | models.Q(output_price_microunits_per_million__isnull=False)
                            | models.Q(cache_price_microunits_per_million__isnull=False)
                            | models.Q(reasoning_price_microunits_per_million__isnull=False)
                        )
                        & models.Q(currency__isnull=False, currency__regex=CURRENCY_PATTERN)
                    )
                ),
                name='airoute_price_currency_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=ModelRouteStatus.ACTIVE.value,
                        active_slot__isnull=False,
                        active_slot__regex=SHA256_PATTERN,
                        activated_at__isnull=False,
                    )
                    | (
                        ~models.Q(status=ModelRouteStatus.ACTIVE.value)
                        & models.Q(active_slot__isnull=True)
                    )
                ),
                name='airoute_active_slot_ck',
            ),
        ]

    def _decimal(self, field: str, minimum: Decimal, maximum: Decimal) -> Decimal:
        value = getattr(self, field)
        if type(value) is bool:
            raise fixed_validation_error(field, 'Route decimal value is invalid.')
        try:
            decimal_value = Decimal(value)
        except (InvalidOperation, TypeError, ValueError):
            raise fixed_validation_error(field, 'Route decimal value is invalid.') from None
        if not decimal_value.is_finite() or not minimum <= decimal_value <= maximum:
            raise fixed_validation_error(field, 'Route decimal value is outside its bounds.')
        setattr(self, field, decimal_value)
        return decimal_value

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='Model route UID')
        self.scope = _closed_value(
            ConfigurationScope,
            self.scope,
            field='scope',
            label='Route scope',
        )
        project_uid = _scope_project_uid(self)
        self.role = _closed_value(LLMRole, self.role, field='role', label='Route role')
        self.name = validate_identifier(self.name, field='name', label='Route name')
        self.semantic_version = validate_semver(self.semantic_version)
        self.provider = _closed_value(
            ProviderName,
            self.provider,
            field='provider',
            label='Route provider',
        )
        self.endpoint_alias = validate_identifier(
            self.endpoint_alias,
            field='endpoint_alias',
            label='Endpoint alias',
        )
        if (
            type(self.model_id) is not str
            or not 1 <= len(self.model_id) <= 128
            or _MODEL_ID_RE.fullmatch(self.model_id) is None
        ):
            raise fixed_validation_error('model_id', 'Provider model ID is invalid.')
        try:
            secret_ref = self.secret_ref
        except ObjectDoesNotExist:
            raise fixed_validation_error('secret_ref', 'Route SecretRef is unavailable.') from None
        if secret_ref.purpose != 'llm' or secret_ref.status != 'active':
            raise fixed_validation_error('secret_ref', 'Route SecretRef purpose or status is invalid.')
        if self.scope == ConfigurationScope.PLATFORM.value:
            if secret_ref.scope != 'platform' or secret_ref.project_id is not None:
                raise fixed_validation_error('secret_ref', 'Route SecretRef scope does not match.')
        elif secret_ref.scope != 'project' or secret_ref.project_id != self.project_id:
            raise fixed_validation_error('secret_ref', 'Route SecretRef project does not match.')
        if type(self.max_context_tokens) is not int or self.max_context_tokens < 1:
            raise fixed_validation_error('max_context_tokens', 'Route context limit is invalid.')
        if type(self.max_output_tokens) is not int or self.max_output_tokens < 1:
            raise fixed_validation_error('max_output_tokens', 'Route output limit is invalid.')
        self._decimal('default_temperature', Decimal('0'), Decimal('2'))
        self._decimal('default_top_p', Decimal('0'), Decimal('1'))
        self.max_data_classification = _closed_value(
            DataClassification,
            self.max_data_classification,
            field='max_data_classification',
            label='Route data classification',
        )
        self.data_residency_policy = validate_identifier(
            self.data_residency_policy,
            field='data_residency_policy',
            label='Data residency policy',
        )
        for field_name, upper in (
            ('connect_timeout_seconds', Decimal('30')),
            ('write_timeout_seconds', Decimal('60')),
            ('read_timeout_seconds', Decimal('300')),
            ('pool_timeout_seconds', Decimal('30')),
        ):
            self._decimal(field_name, Decimal('0.001'), upper)
        price_fields = (
            'input_price_microunits_per_million',
            'output_price_microunits_per_million',
            'cache_price_microunits_per_million',
            'reasoning_price_microunits_per_million',
        )
        for field_name in price_fields:
            value = getattr(self, field_name)
            if value is not None and (type(value) is not int or value < 0):
                raise fixed_validation_error(field_name, 'Route price is invalid.')
        if any(getattr(self, field_name) is not None for field_name in price_fields):
            if type(self.currency) is not str or not self.currency.isascii() or not 3 <= len(self.currency) <= 8:
                raise fixed_validation_error('currency', 'Route currency is invalid.')
            self.currency = self.currency.upper()
            if not self.currency.isalpha():
                raise fixed_validation_error('currency', 'Route currency is invalid.')
        elif self.currency is not None:
            raise fixed_validation_error('currency', 'Currency requires a price snapshot.')
        self.capability_version = validate_contract_version(
            self.capability_version,
            field='capability_version',
            label='Capability version',
        )
        self.capability_hash = validate_digest(
            self.capability_hash,
            field='capability_hash',
            label='Capability hash',
        )
        if self.fallback_route_id is not None:
            if self.fallback_route_id == self.uid:
                raise fixed_validation_error('fallback_route', 'Route cannot fallback to itself.')
            try:
                fallback = self.fallback_route
            except ObjectDoesNotExist:
                raise fixed_validation_error('fallback_route', 'Fallback route is unavailable.') from None
            if (
                fallback.scope != self.scope
                or fallback.project_id != self.project_id
                or fallback.role != self.role
                or fallback.fallback_route_id is not None
            ):
                raise fixed_validation_error('fallback_route', 'Fallback route identity is incompatible.')
            for capability in (
                'supports_structured_output',
                'supports_tools',
                'supports_vision',
                'supports_provider_idempotency',
                'supports_result_lookup',
            ):
                if getattr(self, capability) and not getattr(fallback, capability):
                    raise fixed_validation_error('fallback_route', 'Fallback route capability is insufficient.')
            if (
                fallback.max_context_tokens < self.max_context_tokens
                or fallback.max_output_tokens < self.max_output_tokens
                or fallback.data_residency_policy != self.data_residency_policy
                or _CLASSIFICATION_RANK[fallback.max_data_classification]
                < _CLASSIFICATION_RANK[self.max_data_classification]
            ):
                raise fixed_validation_error('fallback_route', 'Fallback route capacity is insufficient.')
        route_payload = {
            'scope': self.scope,
            'project_uid': None if project_uid is None else str(project_uid),
            'role': self.role,
            'provider': self.provider,
            'endpoint_alias': self.endpoint_alias,
            'model_id': self.model_id,
            'secret_ref_uid': str(secret_ref.uid),
            'supports_structured_output': self.supports_structured_output,
            'supports_tools': self.supports_tools,
            'supports_vision': self.supports_vision,
            'supports_provider_idempotency': self.supports_provider_idempotency,
            'supports_result_lookup': self.supports_result_lookup,
            'max_context_tokens': self.max_context_tokens,
            'max_output_tokens': self.max_output_tokens,
            'default_temperature': normalize_decimal(self.default_temperature),
            'default_top_p': normalize_decimal(self.default_top_p),
            'max_data_classification': self.max_data_classification,
            'data_residency_policy': self.data_residency_policy,
            'timeouts': {
                'connect': normalize_decimal(self.connect_timeout_seconds),
                'write': normalize_decimal(self.write_timeout_seconds),
                'read': normalize_decimal(self.read_timeout_seconds),
                'pool': normalize_decimal(self.pool_timeout_seconds),
            },
            'prices': {field_name: getattr(self, field_name) for field_name in price_fields},
            'currency': self.currency,
            'capability_version': self.capability_version,
            'capability_hash': self.capability_hash,
            'fallback_route_uid_or_null': (
                None if self.fallback_route_id is None else str(self.fallback_route_id)
            ),
        }
        self.route_hash = canonical_hash(route_payload, field='route_hash')
        self.identity_hash = canonical_hash(
            {
                'scope': self.scope,
                'project_uid': None if project_uid is None else str(project_uid),
                'role': self.role,
                'name': self.name,
                'semantic_version': self.semantic_version,
                'route_hash': self.route_hash,
            }
        )
        self.status = _closed_value(
            ModelRouteStatus,
            self.status,
            field='status',
            label='Route status',
        )
        if self.status == ModelRouteStatus.ACTIVE.value:
            if self.activated_at is None:
                raise fixed_validation_error('activated_at', 'Active route lacks activation time.')
            self.active_slot = canonical_hash(
                {
                    'scope': self.scope,
                    'project_uid': None if project_uid is None else str(project_uid),
                    'role': self.role,
                },
                field='active_slot',
            )
        else:
            self.active_slot = None

    def save(self, *args, **kwargs):
        self.route_hash = ''
        self.identity_hash = ''
        self.active_slot = None
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=kwargs.get('using'))
        include_update_fields(kwargs, 'route_hash', 'identity_hash', 'active_slot', 'currency')
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f'LLMModelRoute {self.uid}'


class InvocationFinishReason(models.TextChoices):
    STOP = 'stop', 'Stop'
    LENGTH = 'length', 'Length'
    TOOL_CALL = 'tool_call', 'Tool call'
    CONTENT_FILTER = 'content_filter', 'Content filter'
    OTHER = 'other', 'Other'


class LLMInvocation(ImmutableIdentityMixin):
    """One durable result record for one provider attempt."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'run_id',
        'stage_id',
        'request_group_uid',
        'invocation_kind',
        'attempt',
        'repair_of_id',
        'role',
        'prompt_version_id',
        'model_route_id',
        'context_bundle_id',
        'idempotency_key',
        'request_artifact',
        'request_hash',
        'messages_hash',
        'output_schema_version',
        'output_schema_hash',
        'tool_policy_version',
        'tool_policy_hash',
        'parameter_hash',
        'created_at',
    )
    _IMMUTABLE_ERROR_FIELD = 'idempotency_key'
    _STRICT_INTEGER_FIELDS = (
        'attempt',
        'input_tokens',
        'output_tokens',
        'cache_tokens',
        'reasoning_tokens',
        'total_tokens',
        'cost_microunits',
        'latency_ms',
        'retry_after_ms',
    )
    _STRICT_BOOLEAN_FIELDS = ('usage_complete', 'cost_complete')

    uid = models.UUIDField(primary_key=True, default=generate_uuid7, editable=False)
    run = models.ForeignKey(AIRun, on_delete=models.PROTECT, related_name='llm_invocations')
    stage = models.ForeignKey(
        AIRunStage,
        on_delete=models.PROTECT,
        related_name='llm_invocations',
    )
    request_group_uid = models.UUIDField()
    invocation_kind = models.CharField(max_length=16, choices=enum_choices(InvocationKind))
    attempt = models.PositiveSmallIntegerField()
    repair_of = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        related_name='repair_invocations',
        null=True,
        blank=True,
    )
    role = models.CharField(max_length=32, choices=enum_choices(LLMRole))
    prompt_version = models.ForeignKey(
        PromptVersion,
        on_delete=models.PROTECT,
        related_name='llm_invocations',
    )
    model_route = models.ForeignKey(
        LLMModelRoute,
        on_delete=models.PROTECT,
        related_name='llm_invocations',
    )
    context_bundle = models.ForeignKey(
        ContextBundle,
        on_delete=models.PROTECT,
        related_name='llm_invocations',
        null=True,
        blank=True,
    )
    idempotency_key = models.CharField(max_length=64, unique=True, editable=False, blank=True)
    status = models.CharField(
        max_length=24,
        choices=enum_choices(InvocationStatus),
        default=InvocationStatus.PREPARED.value,
    )
    request_artifact = models.JSONField()
    request_hash = models.CharField(max_length=64)
    messages_hash = models.CharField(max_length=64)
    output_schema_version = models.CharField(max_length=64)
    output_schema_hash = models.CharField(max_length=64)
    tool_policy_version = models.CharField(max_length=64)
    tool_policy_hash = models.CharField(max_length=64)
    parameter_hash = models.CharField(max_length=64)
    response_artifact = models.JSONField(null=True, blank=True)
    response_hash = models.CharField(max_length=64, null=True, blank=True)
    parsed_output_artifact = models.JSONField(null=True, blank=True)
    parsed_output_hash = models.CharField(max_length=64, null=True, blank=True)
    provider_request_id = models.CharField(max_length=200, null=True, blank=True)
    provider_request_id_hash = models.CharField(max_length=64, null=True, blank=True)
    finish_reason = models.CharField(
        max_length=24,
        choices=InvocationFinishReason.choices,
        null=True,
        blank=True,
    )
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    cache_tokens = models.PositiveIntegerField(null=True, blank=True)
    reasoning_tokens = models.PositiveIntegerField(null=True, blank=True)
    total_tokens = models.PositiveIntegerField(null=True, blank=True)
    usage_complete = models.BooleanField(default=False)
    cost_microunits = models.PositiveBigIntegerField(null=True, blank=True)
    currency = models.CharField(max_length=8, null=True, blank=True)
    cost_complete = models.BooleanField(default=False)
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    retry_after_ms = models.PositiveIntegerField(null=True, blank=True)
    dispatch_certainty = models.CharField(
        max_length=16,
        choices=enum_choices(DispatchCertainty),
        default=DispatchCertainty.NOT_SENT.value,
    )
    last_error_code = models.CharField(
        max_length=64,
        choices=enum_choices(AIErrorCode),
        null=True,
        blank=True,
    )
    last_error_digest = models.CharField(max_length=64, null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ImmutableIdentityManager()

    class Meta:
        app_label = 'ai_orchestration'
        db_table = 'ai_llm_invocations'
        ordering = ['stage_id', 'request_group_uid', 'attempt', 'created_at']
        indexes = [
            models.Index(fields=['run', 'stage', 'status'], name='aiinvoke_run_stage_idx'),
            models.Index(fields=['status', 'created_at'], name='aiinvoke_status_idx'),
            models.Index(fields=['model_route', 'created_at'], name='aiinvoke_route_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['stage', 'request_group_uid', 'invocation_kind', 'attempt'],
                name='aiinvoke_group_attempt_uq',
            ),
            models.CheckConstraint(
                check=models.Q(invocation_kind__in=[item.value for item in InvocationKind]),
                name='aiinvoke_kind_ck',
            ),
            models.CheckConstraint(
                check=models.Q(role__in=[item.value for item in LLMRole]),
                name='aiinvoke_role_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[item.value for item in InvocationStatus]),
                name='aiinvoke_status_ck',
            ),
            models.CheckConstraint(
                check=models.Q(dispatch_certainty__in=[item.value for item in DispatchCertainty]),
                name='aiinvoke_dispatch_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(idempotency_key__regex=SHA256_PATTERN)
                    & models.Q(request_hash__regex=SHA256_PATTERN)
                    & models.Q(messages_hash__regex=SHA256_PATTERN)
                    & models.Q(output_schema_hash__regex=SHA256_PATTERN)
                    & models.Q(tool_policy_hash__regex=SHA256_PATTERN)
                    & models.Q(parameter_hash__regex=SHA256_PATTERN)
                ),
                name='aiinvoke_identity_hashes_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(output_schema_version__regex=CONTRACT_VERSION_PATTERN)
                    & models.Q(tool_policy_version__regex=CONTRACT_VERSION_PATTERN)
                ),
                name='aiinvoke_contract_versions_ck',
            ),
            models.CheckConstraint(check=models.Q(attempt__gte=1), name='aiinvoke_attempt_ck'),
            models.CheckConstraint(
                check=(
                    models.Q(
                        invocation_kind=InvocationKind.SCHEMA_REPAIR.value,
                        repair_of__isnull=False,
                    )
                    | (
                        ~models.Q(invocation_kind=InvocationKind.SCHEMA_REPAIR.value)
                        & models.Q(repair_of__isnull=True)
                    )
                ),
                name='aiinvoke_repair_link_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status=InvocationStatus.SUCCEEDED.value,
                        dispatch_certainty=DispatchCertainty.ACCEPTED.value,
                        response_artifact__isnull=False,
                        response_hash__isnull=False,
                        response_hash__regex=SHA256_PATTERN,
                        parsed_output_artifact__isnull=False,
                        parsed_output_hash__isnull=False,
                        parsed_output_hash__regex=SHA256_PATTERN,
                        finish_reason__isnull=False,
                        completed_at__isnull=False,
                    )
                    | ~models.Q(status=InvocationStatus.SUCCEEDED.value)
                ),
                name='aiinvoke_success_result_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(provider_request_id__isnull=True)
                    | models.Q(provider_request_id__regex=SAFE_PROVIDER_ID_PATTERN)
                ),
                name='aiinvoke_request_id_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(provider_request_id_hash__isnull=True)
                    | models.Q(provider_request_id_hash__regex=SHA256_PATTERN)
                ),
                name='aiinvoke_request_hash_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(provider_request_id__isnull=True)
                    | models.Q(
                        provider_request_id_hash__isnull=False,
                        provider_request_id_hash__regex=SHA256_PATTERN,
                    )
                ),
                name='aiinvoke_request_id_pair_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(response_artifact__isnull=True, response_hash__isnull=True)
                    | models.Q(
                        response_artifact__isnull=False,
                        response_hash__isnull=False,
                        response_hash__regex=SHA256_PATTERN,
                    )
                ),
                name='aiinvoke_response_pair_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        parsed_output_artifact__isnull=True,
                        parsed_output_hash__isnull=True,
                    )
                    | models.Q(
                        parsed_output_artifact__isnull=False,
                        parsed_output_hash__isnull=False,
                        parsed_output_hash__regex=SHA256_PATTERN,
                    )
                ),
                name='aiinvoke_parsed_pair_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(finish_reason__isnull=True)
                    | models.Q(finish_reason__in=InvocationFinishReason.values)
                ),
                name='aiinvoke_finish_reason_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_code__isnull=True)
                    | models.Q(last_error_code__in=[item.value for item in AIErrorCode])
                ),
                name='aiinvoke_error_code_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(last_error_digest__isnull=True)
                    | models.Q(last_error_digest__regex=SHA256_PATTERN)
                ),
                name='aiinvoke_error_digest_ck',
            ),
            models.CheckConstraint(
                check=(models.Q(retry_after_ms__isnull=True) | models.Q(retry_after_ms__lte=120000)),
                name='aiinvoke_retry_after_ck',
            ),
            models.CheckConstraint(
                check=(models.Q(currency__isnull=True) | models.Q(currency__regex=CURRENCY_PATTERN)),
                name='aiinvoke_currency_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        cost_complete=False,
                        cost_microunits__isnull=True,
                        currency__isnull=True,
                    )
                    | models.Q(
                        cost_complete=True,
                        cost_microunits__isnull=False,
                        currency__isnull=False,
                        currency__regex=CURRENCY_PATTERN,
                    )
                ),
                name='aiinvoke_cost_complete_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(usage_complete=False)
                    | models.Q(
                        usage_complete=True,
                        input_tokens__isnull=False,
                        output_tokens__isnull=False,
                        total_tokens__isnull=False,
                    )
                ),
                name='aiinvoke_usage_complete_ck',
            ),
        ]

    def _normalize_provider_request_id(self) -> None:
        value = self.provider_request_id
        if value is None:
            return
        if type(value) is not str:
            raise fixed_validation_error(
                'provider_request_id',
                'Provider request ID must be text.',
            )
        encoded = value.encode('utf-8', errors='surrogatepass')
        self.provider_request_id_hash = hashlib.sha256(encoded).hexdigest()
        if _SAFE_PROVIDER_ID_RE.fullmatch(value) is None:
            self.provider_request_id = None

    def clean_fields(self, exclude=None):
        self._normalize_provider_request_id()
        return super().clean_fields(exclude=exclude)

    def clean(self):
        super().clean()
        self.uid = validated_uuid7(self.uid, field='uid', label='Invocation UID')
        self.request_group_uid = validated_uuid7(
            self.request_group_uid,
            field='request_group_uid',
            label='Request group UID',
        )
        try:
            run = self.run
            stage = self.stage
            prompt = self.prompt_version
            route = self.model_route
        except ObjectDoesNotExist:
            raise fixed_validation_error('stage', 'Invocation governance reference is unavailable.') from None
        if stage.run_id != run.uid:
            raise fixed_validation_error('stage', 'Invocation Stage does not belong to the AIRun.')
        self.invocation_kind = _closed_value(
            InvocationKind,
            self.invocation_kind,
            field='invocation_kind',
            label='Invocation kind',
        )
        if type(self.attempt) is not int or self.attempt < 1:
            raise fixed_validation_error('attempt', 'Invocation attempt must be positive.')
        if self.invocation_kind == InvocationKind.SCHEMA_REPAIR.value:
            try:
                repair_of = self.repair_of
            except ObjectDoesNotExist:
                raise fixed_validation_error('repair_of', 'Schema repair requires an original invocation.') from None
            if repair_of is None or (
                repair_of.run_id != run.uid
                or repair_of.stage_id != stage.uid
                or repair_of.request_group_uid != self.request_group_uid
            ):
                raise fixed_validation_error('repair_of', 'Schema repair linkage is invalid.')
        elif self.repair_of_id is not None:
            raise fixed_validation_error('repair_of', 'Only schema repair may reference an invocation.')
        self.role = _closed_value(LLMRole, self.role, field='role', label='Invocation role')
        if prompt.role != self.role or route.role != self.role:
            raise fixed_validation_error('role', 'Prompt and route roles must match invocation role.')
        if prompt.scope == ConfigurationScope.PROJECT.value and prompt.project_id != run.project_id:
            raise fixed_validation_error('prompt_version', 'Prompt project does not match AIRun project.')
        if route.scope == ConfigurationScope.PROJECT.value and route.project_id != run.project_id:
            raise fixed_validation_error('model_route', 'Route project does not match AIRun project.')
        if self.context_bundle_id is not None:
            try:
                context_bundle = self.context_bundle
            except ObjectDoesNotExist:
                raise fixed_validation_error('context_bundle', 'Context bundle is unavailable.') from None
            if context_bundle.run_id != run.uid or context_bundle.stage_id != stage.uid:
                raise fixed_validation_error('context_bundle', 'Context bundle Run or Stage does not match.')
            if (
                _CLASSIFICATION_RANK[context_bundle.data_classification]
                > _CLASSIFICATION_RANK[route.max_data_classification]
            ):
                raise fixed_validation_error(
                    'context_bundle',
                    'Context classification exceeds the route allowance.',
                )
        project_uid = direct_project_uid(run)
        self.request_artifact = validate_artifact(
            self.request_artifact,
            field='request_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.CONTEXT_BUNDLE,),
        )
        self.request_hash = validate_digest(
            self.request_hash,
            field='request_hash',
            label='Invocation request hash',
        )
        if artifact_sha256(self.request_artifact, field='request_artifact') != self.request_hash:
            raise fixed_validation_error('request_hash', 'Request hash does not match request artifact.')
        self.messages_hash = validate_digest(
            self.messages_hash,
            field='messages_hash',
            label='Invocation messages hash',
        )
        self.output_schema_version = validate_contract_version(
            self.output_schema_version,
            field='output_schema_version',
            label='Invocation output Schema version',
        )
        self.output_schema_hash = validate_digest(
            self.output_schema_hash,
            field='output_schema_hash',
            label='Invocation output Schema hash',
        )
        self.tool_policy_version = validate_contract_version(
            self.tool_policy_version,
            field='tool_policy_version',
            label='Invocation ToolPolicy version',
        )
        self.tool_policy_hash = validate_digest(
            self.tool_policy_hash,
            field='tool_policy_hash',
            label='Invocation ToolPolicy hash',
        )
        self.parameter_hash = validate_digest(
            self.parameter_hash,
            field='parameter_hash',
            label='Invocation parameter hash',
        )
        try:
            self.idempotency_key = compute_invocation_idempotency_key(
                stage_idempotency_key=stage.idempotency_key,
                request_group_uid=self.request_group_uid,
                invocation_kind=self.invocation_kind,
                attempt=self.attempt,
                role=self.role,
                prompt_version_uid=prompt.uid,
                model_route_uid=route.uid,
                context_bundle_uid_or_null=self.context_bundle_id,
                messages_hash=self.messages_hash,
                output_schema_version=self.output_schema_version,
                output_schema_hash=self.output_schema_hash,
                tool_policy_hash=self.tool_policy_hash,
                parameter_hash=self.parameter_hash,
            )
        except AIContractValidationError:
            raise fixed_validation_error('idempotency_key', 'Invocation identity is invalid.') from None
        self.status = _closed_value(
            InvocationStatus,
            self.status,
            field='status',
            label='Invocation status',
        )
        self.dispatch_certainty = _closed_value(
            DispatchCertainty,
            self.dispatch_certainty,
            field='dispatch_certainty',
            label='Dispatch certainty',
        )
        self.response_artifact = optional_artifact(
            self.response_artifact,
            field='response_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.MODEL_RESPONSE,),
        )
        self.parsed_output_artifact = optional_artifact(
            self.parsed_output_artifact,
            field='parsed_output_artifact',
            project_uid=project_uid,
            allowed_types=(ArtifactType.MODEL_RESPONSE,),
        )
        for artifact_field, hash_field in (
            ('response_artifact', 'response_hash'),
            ('parsed_output_artifact', 'parsed_output_hash'),
        ):
            artifact = getattr(self, artifact_field)
            digest = getattr(self, hash_field)
            if artifact is None:
                if digest is not None:
                    raise fixed_validation_error(hash_field, 'Artifact hash requires an artifact.')
            else:
                digest = validate_digest(digest, field=hash_field, label='Invocation result hash')
                if artifact_sha256(artifact, field=artifact_field) != digest:
                    raise fixed_validation_error(hash_field, 'Invocation result hash does not match artifact.')
                setattr(self, hash_field, digest)
        self._normalize_provider_request_id()
        if self.provider_request_id is not None:
            self.provider_request_id = validate_safe_provider_id(
                self.provider_request_id,
                field='provider_request_id',
            )
            self.provider_request_id_hash = hashlib.sha256(
                self.provider_request_id.encode('ascii')
            ).hexdigest()
        elif self.provider_request_id_hash is not None:
            self.provider_request_id_hash = validate_digest(
                self.provider_request_id_hash,
                field='provider_request_id_hash',
                label='Provider request ID hash',
            )
        if self.finish_reason is not None and self.finish_reason not in InvocationFinishReason.values:
            raise fixed_validation_error('finish_reason', 'Invocation finish reason is invalid.')
        for field_name in (
            'input_tokens',
            'output_tokens',
            'cache_tokens',
            'reasoning_tokens',
            'total_tokens',
            'cost_microunits',
            'latency_ms',
            'retry_after_ms',
        ):
            value = getattr(self, field_name)
            if value is not None and (type(value) is not int or value < 0):
                raise fixed_validation_error(field_name, 'Invocation numeric value is invalid.')
        if self.retry_after_ms is not None and self.retry_after_ms > 120000:
            raise fixed_validation_error('retry_after_ms', 'Retry-After exceeds the hard limit.')
        if self.usage_complete and any(
            getattr(self, field_name) is None
            for field_name in ('input_tokens', 'output_tokens', 'total_tokens')
        ):
            raise fixed_validation_error('usage_complete', 'Complete usage lacks required token totals.')
        if self.cost_complete:
            if self.cost_microunits is None or self.currency is None:
                raise fixed_validation_error('cost_complete', 'Complete cost lacks amount or currency.')
        elif self.cost_microunits is not None or self.currency is not None:
            raise fixed_validation_error('cost_complete', 'Incomplete cost cannot persist an amount or currency.')
        if self.currency is not None:
            if type(self.currency) is not str or not self.currency.isascii() or not 3 <= len(self.currency) <= 8:
                raise fixed_validation_error('currency', 'Invocation currency is invalid.')
            self.currency = self.currency.upper()
            if not self.currency.isalpha():
                raise fixed_validation_error('currency', 'Invocation currency is invalid.')
        if self.last_error_code is not None:
            self.last_error_code = _closed_value(
                AIErrorCode,
                self.last_error_code,
                field='last_error_code',
                label='Invocation error code',
            )
        if self.last_error_digest is not None:
            self.last_error_digest = validate_digest(
                self.last_error_digest,
                field='last_error_digest',
                label='Invocation error digest',
            )
        if self.status == InvocationStatus.SUCCEEDED.value:
            if (
                self.dispatch_certainty != DispatchCertainty.ACCEPTED.value
                or self.response_artifact is None
                or self.parsed_output_artifact is None
                or self.finish_reason is None
                or self.completed_at is None
            ):
                raise fixed_validation_error('status', 'Successful invocation result is incomplete.')

    def save(self, *args, **kwargs):
        self.idempotency_key = ''
        self._normalize_provider_request_id()
        self.full_clean(validate_unique=False, validate_constraints=False)
        self.validate_persisted_identity(using=kwargs.get('using'))
        include_update_fields(
            kwargs,
            'idempotency_key',
            'request_artifact',
            'response_artifact',
            'parsed_output_artifact',
            'provider_request_id_hash',
            'currency',
        )
        result = super().save(*args, **kwargs)
        self.remember_persisted_identity()
        return result

    def __str__(self):
        return f'LLMInvocation {self.uid}'


__all__ = [
    'InvocationFinishReason',
    'LLMInvocation',
    'LLMModelRoute',
    'PromptVersion',
]
