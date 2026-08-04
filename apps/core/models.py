"""
Core 应用模型
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models

from apps.core.identifiers import UUID7ValidationError, generate_uuid7, parse_uuid7

User = get_user_model()


class UnifiedNotificationConfig(models.Model):
    """统一通知配置模型 - 用于配置飞书、企微、钉钉机器人"""

    CONFIG_TYPE_CHOICES = [
        ('webhook_feishu', '飞书机器人'),
        ('webhook_wechat', '企业微信机器人'),
        ('webhook_dingtalk', '钉钉机器人'),
    ]

    name = models.CharField(max_length=100, verbose_name='配置名称', help_text='用于标识该通知配置的名称')
    config_type = models.CharField(max_length=20, choices=CONFIG_TYPE_CHOICES, default='webhook_feishu',
                                   verbose_name='配置类型')
    webhook_bots = models.JSONField(default=dict, blank=True, null=True, verbose_name='Webhook机器人配置',
                                    help_text='飞书、企微、钉钉机器人配置')
    is_default = models.BooleanField(default=False, verbose_name='是否默认配置')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name='创建者')

    class Meta:
        db_table = 'unified_notification_configs'
        verbose_name = '统一通知配置'
        verbose_name_plural = '统一通知配置'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['config_type']),
            models.Index(fields=['is_default']),
            models.Index(fields=['is_active']),
            models.Index(fields=['created_by']),
        ]

    def __str__(self):
        return f"{self.name} - {self.get_config_type_display()}"

    def get_webhook_bots(self):
        """获取配置的所有webhook机器人"""
        bots = []
        if self.webhook_bots:
            for bot_type, bot_config in self.webhook_bots.items():
                bot_data = {
                    'type': bot_type,
                    'name': bot_config.get('name', f'{bot_type}机器人'),
                    'webhook_url': bot_config.get('webhook_url'),
                    'enabled': bot_config.get('enabled', True),
                    # 业务类型勾选框
                    'enable_ui_automation': bot_config.get('enable_ui_automation', True),
                    'enable_api_testing': bot_config.get('enable_api_testing', True)
                }
                # 钉钉机器人需要额外包含secret字段
                if bot_type == 'dingtalk' and bot_config.get('secret'):
                    bot_data['secret'] = bot_config.get('secret')
                bots.append(bot_data)
        return bots


class SecretScope(models.TextChoices):
    PLATFORM = 'platform', 'Platform'
    PROJECT = 'project', 'Project'


class SecretPurpose(models.TextChoices):
    LLM = 'llm', 'LLM'
    SOURCE = 'source', 'Source'
    OBJECT_STORAGE = 'object_storage', 'Object storage'
    BROWSER = 'browser', 'Browser'
    MCP = 'mcp', 'MCP'
    WEBHOOK = 'webhook', 'Webhook'
    OTHER = 'other', 'Other'


class SecretProvider(models.TextChoices):
    ENVIRONMENT = 'environment', 'Environment'
    VAULT = 'vault', 'Vault'


class SecretStatus(models.TextChoices):
    ACTIVE = 'active', 'Active'
    REVOKED = 'revoked', 'Revoked'


_ENVIRONMENT_LOCATOR_PATTERN = r'^[A-Z][A-Z0-9_]{0,127}$'
_ENVIRONMENT_LOCATOR_RE = re.compile(_ENVIRONMENT_LOCATOR_PATTERN, re.ASCII)
_VAULT_VERSION_PATTERN = r'^[0-9]+$'
_VAULT_VERSION_RE = re.compile(_VAULT_VERSION_PATTERN, re.ASCII)
_CONTROL_CHARACTER_RE = re.compile(r'[\x00-\x1f\x7f]')


class _SecretRefIdentityError(ValueError):
    """Internal validation error whose message never includes caller input."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def _validate_vault_locator(locator: str) -> None:
    if (
        _CONTROL_CHARACTER_RE.search(locator)
        or '\\' in locator
        or '?' in locator
    ):
        raise _SecretRefIdentityError(
            'locator',
            'SecretRef Vault locator format is invalid.',
        )

    try:
        parsed = urlsplit(locator)
    except ValueError:
        raise _SecretRefIdentityError(
            'locator',
            'SecretRef Vault locator format is invalid.',
        ) from None

    path, separator, field = locator.partition('#')
    path_segments = path.split('/')
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.query
        or separator != '#'
        or not field
        or '#' in field
        or parsed.fragment != field
        or len(path_segments) < 2
        or any(segment in {'', '.', '..'} for segment in path_segments)
    ):
        raise _SecretRefIdentityError(
            'locator',
            'SecretRef Vault locator format is invalid.',
        )


def canonical_secret_ref_identity(
    *,
    scope: str,
    project_uid: uuid.UUID | str | None,
    purpose: str,
    provider: str,
    locator: str,
    version: str = '',
) -> bytes:
    """Return the exact canonical identity bytes for a SecretRef.

    Locator values are reference metadata, but validation failures are still
    deliberately input-free so they remain safe for ordinary error handling.
    """

    if scope not in SecretScope.values:
        raise _SecretRefIdentityError('scope', 'SecretRef scope is invalid.')

    canonical_project_uid: str | None
    if scope == SecretScope.PLATFORM:
        if project_uid is not None:
            raise _SecretRefIdentityError(
                'project',
                'Platform SecretRef cannot belong to a project.',
            )
        canonical_project_uid = None
    else:
        if project_uid is None:
            raise _SecretRefIdentityError(
                'project',
                'Project SecretRef requires a project.',
            )
        try:
            canonical_project_uid = str(parse_uuid7(project_uid))
        except (TypeError, UUID7ValidationError):
            raise _SecretRefIdentityError(
                'project',
                'SecretRef project UID must be a UUIDv7.',
            ) from None

    if purpose not in SecretPurpose.values:
        raise _SecretRefIdentityError('purpose', 'SecretRef purpose is invalid.')
    if provider not in SecretProvider.values:
        raise _SecretRefIdentityError('provider', 'SecretRef provider is invalid.')
    if not isinstance(locator, str) or not 1 <= len(locator) <= 512:
        raise _SecretRefIdentityError('locator', 'SecretRef locator format is invalid.')
    if not isinstance(version, str) or len(version) > 128:
        raise _SecretRefIdentityError('version', 'SecretRef version format is invalid.')

    if provider == SecretProvider.ENVIRONMENT:
        if _ENVIRONMENT_LOCATOR_RE.fullmatch(locator) is None:
            raise _SecretRefIdentityError(
                'locator',
                'SecretRef environment locator format is invalid.',
            )
        if version:
            raise _SecretRefIdentityError(
                'version',
                'Environment SecretRef version must be empty.',
            )
    else:
        _validate_vault_locator(locator)
        if version and _VAULT_VERSION_RE.fullmatch(version) is None:
            raise _SecretRefIdentityError(
                'version',
                'SecretRef Vault version format is invalid.',
            )

    payload = {
        'scope': scope,
        'project_uid': canonical_project_uid,
        'purpose': purpose,
        'provider': provider,
        'locator': locator,
        'version': version,
    }
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=False,
        allow_nan=False,
    ).encode('utf-8')


def compute_secret_ref_identity_hash(**identity: object) -> str:
    """Return the lowercase SHA-256 digest for canonical SecretRef identity."""

    canonical = canonical_secret_ref_identity(**identity)
    return hashlib.sha256(canonical).hexdigest()


class SecretRef(models.Model):
    """A stable reference to an externally managed secret, never its value."""

    _IMMUTABLE_IDENTITY_FIELDS = (
        'project_id',
        'scope',
        'purpose',
        'provider',
        'locator',
        'version',
    )

    uid = models.UUIDField(
        primary_key=True,
        default=generate_uuid7,
        editable=False,
    )
    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.PROTECT,
        related_name='secret_refs',
        null=True,
        blank=True,
    )
    scope = models.CharField(max_length=16, choices=SecretScope.choices)
    name = models.CharField(max_length=128)
    purpose = models.CharField(max_length=32, choices=SecretPurpose.choices)
    provider = models.CharField(max_length=32, choices=SecretProvider.choices)
    locator = models.CharField(max_length=512)
    version = models.CharField(max_length=128, blank=True, default='')
    status = models.CharField(
        max_length=16,
        choices=SecretStatus.choices,
        default=SecretStatus.ACTIVE,
    )
    identity_hash = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        blank=True,
    )
    last_rotated_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name='created_secret_refs',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'secret_refs'
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['project', 'purpose', 'status'],
                name='secret_ref_project_idx',
            ),
            models.Index(
                fields=['scope', 'purpose', 'status'],
                name='secret_ref_scope_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                check=(
                    models.Q(scope=SecretScope.PROJECT, project__isnull=False)
                    | models.Q(scope=SecretScope.PLATFORM, project__isnull=True)
                ),
                name='secret_ref_scope_project_ck',
            ),
            models.CheckConstraint(
                check=~models.Q(name=''),
                name='secret_ref_name_nonempty_ck',
            ),
            models.CheckConstraint(
                check=models.Q(purpose__in=SecretPurpose.values),
                name='secret_ref_purpose_ck',
            ),
            models.CheckConstraint(
                check=models.Q(status__in=SecretStatus.values),
                name='secret_ref_status_ck',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        provider=SecretProvider.ENVIRONMENT,
                        locator__regex=_ENVIRONMENT_LOCATOR_PATTERN,
                        version='',
                    )
                    | (
                        models.Q(provider=SecretProvider.VAULT)
                        & ~models.Q(locator='')
                        & (
                            models.Q(version='')
                            | models.Q(version__regex=_VAULT_VERSION_PATTERN)
                        )
                    )
                ),
                name='secret_ref_provider_format_ck',
            ),
            models.CheckConstraint(
                check=models.Q(identity_hash__regex=r'^[0-9a-f]{64}$'),
                name='secret_ref_identity_hash_ck',
            ),
        ]

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        if 'uid' in field_names:
            instance._persisted_uid = instance.uid
        return instance

    def _identity_project_uid(self) -> uuid.UUID | None:
        if self.project_id is None:
            return None
        try:
            return self.project.uid
        except ObjectDoesNotExist:
            raise ValidationError(
                {
                    'project': ValidationError(
                        'SecretRef project is unavailable.',
                        code='invalid',
                    )
                }
            ) from None

    def _set_canonical_identity_hash(self) -> None:
        try:
            self.identity_hash = compute_secret_ref_identity_hash(
                scope=self.scope,
                project_uid=self._identity_project_uid(),
                purpose=self.purpose,
                provider=self.provider,
                locator=self.locator,
                version=self.version,
            )
        except _SecretRefIdentityError as exc:
            raise ValidationError(
                {
                    exc.field: ValidationError(
                        str(exc),
                        code='invalid',
                    )
                }
            ) from None

    def clean(self):
        super().clean()
        self._set_canonical_identity_hash()

    def save(self, *args, **kwargs):
        try:
            self.uid = parse_uuid7(self.uid)
        except (TypeError, UUID7ValidationError):
            raise ValidationError(
                {
                    'uid': ValidationError(
                        'SecretRef UID must be a UUIDv7.',
                        code='invalid',
                    )
                }
            ) from None

        if not self._state.adding:
            database = kwargs.get('using') or self._state.db
            persisted_uid = getattr(self, '_persisted_uid', self.uid)
            persisted = (
                type(self).objects.using(database)
                .filter(pk=persisted_uid)
                .values('uid', *self._IMMUTABLE_IDENTITY_FIELDS)
                .first()
            )
            if persisted is not None:
                if self.uid != persisted['uid']:
                    raise ValidationError(
                        {
                            'uid': ValidationError(
                                'SecretRef UID is immutable.',
                                code='immutable',
                            )
                        }
                    )
                if any(
                    getattr(self, field) != persisted[field]
                    for field in self._IMMUTABLE_IDENTITY_FIELDS
                ):
                    raise ValidationError(
                        {
                            'identity_hash': ValidationError(
                                'SecretRef identity is immutable.',
                                code='immutable',
                            )
                        }
                    )

        # Replace any caller-supplied digest before CharField validation so an
        # arbitrary value cannot influence either persistence or validation.
        self._set_canonical_identity_hash()
        self.full_clean(validate_unique=False)
        result = super().save(*args, **kwargs)
        self._persisted_uid = self.uid
        return result

    def __str__(self):
        return f'SecretRef {self.uid}'

    def __repr__(self):
        return f'<SecretRef uid={self.uid}>'
