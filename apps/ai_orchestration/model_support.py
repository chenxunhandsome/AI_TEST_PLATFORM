"""Shared, zero-I/O model validation for WP-103 governance records.

The helpers in this module deliberately avoid provider SDKs, environment
access, logging, and network clients.  They validate only values already
present in a model instance and safe relationship metadata.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Final

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models
from pydantic import ValidationError as PydanticValidationError

from apps.ai_orchestration.contracts import (
    CONTRACT_VERSION_PATTERN,
    IDENTIFIER_PATTERN,
    SHA256_PATTERN,
    AIContractValidationError,
    canonical_json_bytes,
    canonical_sha256,
)
from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType


AIRUN_CHECKPOINT_SCHEMA_VERSION: Final = 'airun-checkpoint/1.0'
CONTEXT_BUNDLE_SCHEMA_VERSION: Final = 'context-bundle/1.0'
RETRIEVAL_TRACE_SCHEMA_VERSION: Final = 'retrieval-trace/1.0'
TRUNCATION_SCHEMA_VERSION: Final = 'context-truncation/1.0'
MAX_CHECKPOINT_BYTES: Final = 65536
MAX_SUMMARY_JSON_BYTES: Final = 65536

SEMVER_PATTERN: Final = (
    r'^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
    r'(-((0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)'
    r'(\.(0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?'
    r'(\+([0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*))?$'
)
SAFE_CODE_PATTERN: Final = IDENTIFIER_PATTERN
SAFE_PROVIDER_ID_PATTERN: Final = r'^[!-~]{1,200}$'
SAFE_REFERENCE_PATTERN: Final = r'^[a-z0-9][a-z0-9_.:/-]{0,127}$'
UTC_TIMESTAMP_PATTERN: Final = (
    r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:'
    r'[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$'
)

_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_CONTRACT_VERSION_RE = re.compile(CONTRACT_VERSION_PATTERN, re.ASCII)
_SHA256_RE = re.compile(SHA256_PATTERN, re.ASCII)
_SEMVER_RE = re.compile(SEMVER_PATTERN, re.ASCII)
_SAFE_PROVIDER_ID_RE = re.compile(SAFE_PROVIDER_ID_PATTERN, re.ASCII)
_SAFE_REFERENCE_RE = re.compile(SAFE_REFERENCE_PATTERN, re.ASCII)
_UTC_TIMESTAMP_RE = re.compile(UTC_TIMESTAMP_PATTERN, re.ASCII)

_CHECKPOINT_FIELDS: Final = frozenset(
    {
        'run_uid',
        'workflow_hash',
        'current_stage_key',
        'completed_stage_keys',
        'stage_input_hashes',
        'stage_output_refs',
        'context_bundle_uids',
        'retrieval_trace_uids',
        'prompt_version_uids',
        'invocation_uids',
        'safe_decision_codes',
        'open_question_refs',
        'updated_at',
    }
)
_FORBIDDEN_REFERENCE_KEYS: Final = frozenset(
    {
        'authorization',
        'cookie',
        'credential',
        'credentials',
        'objective',
        'password',
        'prompt',
        'provider_body',
        'raw',
        'rendered_prompt',
        'secret',
        'secret_locator',
        'secret_value',
        'storage_state',
        'token',
    }
)


def enum_choices(enum_type: type[Enum]) -> tuple[tuple[str, str], ...]:
    """Return deterministic Django choices for a string Enum."""

    return tuple((str(member.value), member.name.replace('_', ' ').title()) for member in enum_type)


def fixed_validation_error(field: str, message: str, code: str = 'invalid') -> ValidationError:
    """Build an input-free field error suitable for public model boundaries."""

    return ValidationError({field: ValidationError(message, code=code)})


def validated_uuid7(value: object, *, field: str, label: str) -> uuid.UUID:
    try:
        return parse_uuid7(value)  # type: ignore[arg-type]
    except (TypeError, UUID7ValidationError, ValueError):
        raise fixed_validation_error(field, f'{label} must be a canonical UUIDv7.') from None


def validated_uuid4(value: object, *, field: str, label: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError):
            raise fixed_validation_error(field, f'{label} must be a canonical UUIDv4.') from None
        if str(parsed) != value:
            raise fixed_validation_error(field, f'{label} must be a canonical UUIDv4.')
    else:
        raise fixed_validation_error(field, f'{label} must be a canonical UUIDv4.')
    if parsed.version != 4:
        raise fixed_validation_error(field, f'{label} must be a canonical UUIDv4.')
    return parsed


def validate_digest(value: object, *, field: str, label: str) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise fixed_validation_error(field, f'{label} must be a lowercase SHA-256 digest.')
    return value


def validate_identifier(value: object, *, field: str, label: str) -> str:
    if type(value) is not str or _IDENTIFIER_RE.fullmatch(value) is None:
        raise fixed_validation_error(field, f'{label} is invalid.')
    return value


def validate_contract_version(value: object, *, field: str, label: str) -> str:
    if type(value) is not str or _CONTRACT_VERSION_RE.fullmatch(value) is None:
        raise fixed_validation_error(field, f'{label} is invalid.')
    return value


def validate_semver(value: object, *, field: str = 'semantic_version') -> str:
    if type(value) is not str or len(value) > 64 or _SEMVER_RE.fullmatch(value) is None:
        raise fixed_validation_error(field, 'Semantic version must be strict SemVer 2.0.0.')
    return value


def validate_safe_provider_id(value: object, *, field: str) -> str:
    if type(value) is not str or _SAFE_PROVIDER_ID_RE.fullmatch(value) is None:
        raise fixed_validation_error(field, 'Provider request ID is not a safe identifier.')
    return value


def canonical_hash(payload: object, *, field: str = 'identity_hash') -> str:
    try:
        return canonical_sha256(payload)
    except (AIContractValidationError, TypeError, ValueError):
        raise fixed_validation_error(field, 'Canonical identity is invalid.') from None


def normalize_decimal(value: Decimal | int | str | None) -> str | None:
    if value is None:
        return None
    decimal_value = Decimal(value)
    if decimal_value == 0:
        return '0'
    return format(decimal_value.normalize(), 'f')


def _artifact_value(value: object, *, field: str) -> ArtifactManifest:
    try:
        if isinstance(value, ArtifactManifest):
            return value
        if type(value) is not dict:
            raise TypeError
        return ArtifactManifest.model_validate(value)
    except (PydanticValidationError, TypeError, ValueError):
        raise fixed_validation_error(field, 'Artifact manifest is invalid.') from None


def validate_artifact(
    value: object,
    *,
    field: str,
    project_uid: uuid.UUID | None,
    allowed_types: Iterable[ArtifactType],
) -> dict[str, object]:
    manifest = _artifact_value(value, field=field)
    if project_uid is not None and manifest.project_uid != project_uid:
        raise fixed_validation_error(field, 'Artifact project does not match the governed record.')
    if manifest.artifact_type not in frozenset(allowed_types):
        raise fixed_validation_error(field, 'Artifact type is not allowed for this governed record.')
    return manifest.model_dump(mode='json')


def optional_artifact(
    value: object | None,
    *,
    field: str,
    project_uid: uuid.UUID | None,
    allowed_types: Iterable[ArtifactType],
) -> dict[str, object] | None:
    if value is None:
        return None
    return validate_artifact(
        value,
        field=field,
        project_uid=project_uid,
        allowed_types=allowed_types,
    )


def artifact_sha256(value: Mapping[str, object], *, field: str) -> str:
    digest = value.get('sha256')
    return validate_digest(digest, field=field, label='Artifact hash')


def related_project_uid(instance: object, relation_name: str, *, field: str) -> uuid.UUID:
    try:
        relation = getattr(instance, relation_name)
        project = relation.project
        return parse_uuid7(project.uid)
    except (AttributeError, ObjectDoesNotExist, TypeError, UUID7ValidationError, ValueError):
        raise fixed_validation_error(field, 'Related project is unavailable.') from None


def direct_project_uid(instance: object, *, field: str = 'project') -> uuid.UUID:
    try:
        project = getattr(instance, 'project')
        return parse_uuid7(project.uid)
    except (AttributeError, ObjectDoesNotExist, TypeError, UUID7ValidationError, ValueError):
        raise fixed_validation_error(field, 'Project is unavailable.') from None


def _scan_reference_keys(value: object) -> None:
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                raise ValueError
            normalized = key.strip().lower().replace('-', '_')
            if normalized in _FORBIDDEN_REFERENCE_KEYS:
                raise ValueError
            _scan_reference_keys(child)
    elif type(value) is list:
        for child in value:
            _scan_reference_keys(child)


def _validate_uuid7_text(value: object) -> None:
    if type(value) is not str:
        raise ValueError
    parsed = parse_uuid7(value)
    if str(parsed) != value:
        raise ValueError


def _validate_identifier_list(value: object) -> None:
    if type(value) is not list:
        raise ValueError
    for item in value:
        if type(item) is not str or _IDENTIFIER_RE.fullmatch(item) is None:
            raise ValueError


def _validate_uuid7_list(value: object) -> None:
    if type(value) is not list:
        raise ValueError
    for item in value:
        _validate_uuid7_text(item)


def _validate_stage_hashes(value: object) -> None:
    if type(value) is not dict:
        raise ValueError
    for stage_key, digest in value.items():
        if type(stage_key) is not str or _IDENTIFIER_RE.fullmatch(stage_key) is None:
            raise ValueError
        if type(digest) is not str or _SHA256_RE.fullmatch(digest) is None:
            raise ValueError


def _validate_digest_text(value: object) -> None:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise ValueError


def _validate_reference(value: object) -> None:
    if type(value) is not dict:
        raise ValueError
    if set(value) == {'uid', 'version', 'hash'}:
        uid = value['uid']
        version = value['version']
        digest = value['hash']
    elif set(value) == {'artifact_uid', 'schema_version', 'sha256'}:
        uid = value['artifact_uid']
        version = value['schema_version']
        digest = value['sha256']
    else:
        raise ValueError
    _validate_uuid7_text(uid)
    if type(version) is not str or _CONTRACT_VERSION_RE.fullmatch(version) is None:
        raise ValueError
    if type(digest) is not str or _SHA256_RE.fullmatch(digest) is None:
        raise ValueError


def _validate_stage_output_refs(value: object) -> None:
    if type(value) is not dict:
        raise ValueError
    for stage_key, reference in value.items():
        if type(stage_key) is not str or _IDENTIFIER_RE.fullmatch(stage_key) is None:
            raise ValueError
        _validate_reference(reference)


def _validate_reference_list(value: object) -> None:
    if type(value) is not list:
        raise ValueError
    for reference in value:
        _validate_reference(reference)


def _validate_utc_timestamp(value: object) -> None:
    if type(value) is not str or _UTC_TIMESTAMP_RE.fullmatch(value) is None:
        raise ValueError
    parsed = datetime.fromisoformat(value[:-1] + '+00:00')
    if parsed.tzinfo != timezone.utc:
        raise ValueError


def _validate_checkpoint_fields(value: dict[str, object]) -> None:
    validators = {
        'run_uid': _validate_uuid7_text,
        'workflow_hash': _validate_digest_text,
        'completed_stage_keys': _validate_identifier_list,
        'stage_input_hashes': _validate_stage_hashes,
        'stage_output_refs': _validate_stage_output_refs,
        'context_bundle_uids': _validate_uuid7_list,
        'retrieval_trace_uids': _validate_uuid7_list,
        'prompt_version_uids': _validate_uuid7_list,
        'invocation_uids': _validate_uuid7_list,
        'safe_decision_codes': _validate_identifier_list,
        'open_question_refs': _validate_reference_list,
        'updated_at': _validate_utc_timestamp,
    }
    current_stage_key = value.get('current_stage_key')
    if 'current_stage_key' in value and (
        current_stage_key is not None
        and (
            type(current_stage_key) is not str
            or _IDENTIFIER_RE.fullmatch(current_stage_key) is None
        )
    ):
        raise ValueError
    for field_name, validator in validators.items():
        if field_name in value:
            validator(value[field_name])


def validate_checkpoint(value: object, *, field: str = 'checkpoint') -> dict[str, object]:
    if type(value) is not dict or any(key not in _CHECKPOINT_FIELDS for key in value):
        raise fixed_validation_error(field, 'AIRun checkpoint shape is invalid.')
    try:
        _scan_reference_keys(value)
        _validate_checkpoint_fields(value)
        encoded = canonical_json_bytes(value)
    except (AIContractValidationError, TypeError, UUID7ValidationError, ValueError):
        raise fixed_validation_error(field, 'AIRun checkpoint shape is invalid.') from None
    if len(encoded) > MAX_CHECKPOINT_BYTES:
        raise fixed_validation_error(field, 'AIRun checkpoint exceeds the size limit.')
    return value


def checkpoint_hash(value: object, *, field: str = 'checkpoint') -> str:
    validated = validate_checkpoint(value, field=field)
    return canonical_hash(validated, field='checkpoint_hash')


def default_truncation_report() -> dict[str, object]:
    return {
        'schema_version': TRUNCATION_SCHEMA_VERSION,
        'omitted_refs': [],
        'omitted_count': 0,
        'reason_codes': [],
        'budget': 0,
    }


def validate_truncation_report(value: object) -> dict[str, object]:
    required = {
        'schema_version',
        'omitted_refs',
        'omitted_count',
        'reason_codes',
        'budget',
    }
    if type(value) is not dict or set(value) != required:
        raise fixed_validation_error('truncation_report', 'Truncation report shape is invalid.')
    if value['schema_version'] != TRUNCATION_SCHEMA_VERSION:
        raise fixed_validation_error('truncation_report', 'Truncation report version is invalid.')
    omitted_refs = value['omitted_refs']
    reason_codes = value['reason_codes']
    if type(omitted_refs) is not list or not all(
        type(item) is str and _SAFE_REFERENCE_RE.fullmatch(item) is not None
        for item in omitted_refs
    ):
        raise fixed_validation_error('truncation_report', 'Truncation report references are invalid.')
    if type(reason_codes) is not list or not all(
        type(item) is str and _IDENTIFIER_RE.fullmatch(item) is not None
        for item in reason_codes
    ):
        raise fixed_validation_error('truncation_report', 'Truncation reason codes are invalid.')
    omitted_count = value['omitted_count']
    budget = value['budget']
    if type(omitted_count) is not int or omitted_count < len(omitted_refs):
        raise fixed_validation_error('truncation_report', 'Truncation count is invalid.')
    if type(budget) is not int or budget < 0:
        raise fixed_validation_error('truncation_report', 'Truncation budget is invalid.')
    try:
        _scan_reference_keys(value)
        encoded = canonical_json_bytes(value)
    except (AIContractValidationError, TypeError, ValueError):
        raise fixed_validation_error('truncation_report', 'Truncation report shape is invalid.') from None
    if len(encoded) > MAX_SUMMARY_JSON_BYTES:
        raise fixed_validation_error('truncation_report', 'Truncation report exceeds the size limit.')
    return value


def include_update_fields(kwargs: dict[str, object], *field_names: str) -> None:
    update_fields = kwargs.get('update_fields')
    if update_fields is None:
        return
    kwargs['update_fields'] = tuple(dict.fromkeys([*update_fields, *field_names]))


def _model_protected_names(model: type[models.Model]) -> frozenset[str]:
    protected = set(getattr(model, '_IMMUTABLE_IDENTITY_FIELDS', ()))
    protected.update(getattr(model, '_BULK_PROTECTED_FIELDS', ()))
    protected.add(model._meta.pk.name)
    protected.add(model._meta.pk.attname)
    for field in model._meta.concrete_fields:
        if field.name in protected or field.attname in protected:
            protected.add(field.name)
            protected.add(field.attname)
    return frozenset(protected)


class ImmutableIdentityQuerySet(models.QuerySet):
    """Allow state updates while blocking code-owned identity bypasses."""

    def _reject_identity_fields(self, fields: Iterable[str]) -> None:
        if _model_protected_names(self.model).intersection(fields):
            raise fixed_validation_error(
                getattr(self.model, '_IMMUTABLE_ERROR_FIELD', 'uid'),
                'Governance identity cannot be changed by bulk operation.',
                code='immutable',
            )

    def update(self, **kwargs):
        self._reject_identity_fields(kwargs)
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        self._reject_identity_fields(fields)
        return super().bulk_update(objs, fields, batch_size=batch_size)


class AppendOnlyQuerySet(ImmutableIdentityQuerySet):
    def update(self, **kwargs):
        raise fixed_validation_error('sequence', 'Transition evidence is append-only.', 'immutable')

    def bulk_update(self, objs, fields, batch_size=None):
        raise fixed_validation_error('sequence', 'Transition evidence is append-only.', 'immutable')

    def delete(self):
        raise fixed_validation_error('sequence', 'Transition evidence is append-only.', 'immutable')


class ImmutableIdentityManager(models.Manager.from_queryset(ImmutableIdentityQuerySet)):
    pass


class AppendOnlyManager(models.Manager.from_queryset(AppendOnlyQuerySet)):
    pass


class ImmutableIdentityMixin(models.Model):
    """Model mixin for ordinary-save identity protection."""

    _IMMUTABLE_IDENTITY_FIELDS: Sequence[str] = ()
    _BULK_PROTECTED_FIELDS: Sequence[str] = ()
    _STRICT_INTEGER_FIELDS: Sequence[str] = ()
    _STRICT_DECIMAL_FIELDS: Sequence[str] = ()
    _STRICT_BOOLEAN_FIELDS: Sequence[str] = ()
    _IMMUTABLE_ERROR_FIELD = 'uid'

    class Meta:
        abstract = True

    def clean_fields(self, exclude=None):
        excluded = frozenset(exclude or ())
        for field_name in self._STRICT_INTEGER_FIELDS:
            if field_name in excluded:
                continue
            value = getattr(self, field_name)
            if value is not None and type(value) is not int:
                raise fixed_validation_error(field_name, 'Governance integer value is invalid.')
        for field_name in self._STRICT_DECIMAL_FIELDS:
            if field_name in excluded:
                continue
            value = getattr(self, field_name)
            if value is None:
                continue
            if type(value) is bool or isinstance(value, float):
                raise fixed_validation_error(field_name, 'Governance decimal value is invalid.')
            try:
                decimal_value = Decimal(value)
            except (ArithmeticError, TypeError, ValueError):
                raise fixed_validation_error(field_name, 'Governance decimal value is invalid.') from None
            if not decimal_value.is_finite():
                raise fixed_validation_error(field_name, 'Governance decimal value is invalid.')
        for field_name in self._STRICT_BOOLEAN_FIELDS:
            if field_name in excluded:
                continue
            value = getattr(self, field_name)
            if value is not None and type(value) is not bool:
                raise fixed_validation_error(field_name, 'Governance boolean value is invalid.')
        return super().clean_fields(exclude=exclude)

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._persisted_pk = instance.pk
        return instance

    def validate_persisted_identity(self, *, using: str | None = None) -> None:
        if self._state.adding:
            return
        database = using or self._state.db
        persisted_pk = getattr(self, '_persisted_pk', self.pk)
        fields = tuple(dict.fromkeys([self._meta.pk.attname, *self._IMMUTABLE_IDENTITY_FIELDS]))
        persisted = (
            type(self).objects.using(database)
            .filter(pk=persisted_pk)
            .values(*fields)
            .first()
        )
        if persisted is None:
            return
        if self.pk != persisted[self._meta.pk.attname] or any(
            getattr(self, field_name) != persisted[field_name]
            for field_name in self._IMMUTABLE_IDENTITY_FIELDS
        ):
            raise fixed_validation_error(
                self._IMMUTABLE_ERROR_FIELD,
                'Governance identity is immutable.',
                code='immutable',
            )

    def remember_persisted_identity(self) -> None:
        self._persisted_pk = self.pk


__all__ = [
    'AIRUN_CHECKPOINT_SCHEMA_VERSION',
    'AppendOnlyManager',
    'CONTEXT_BUNDLE_SCHEMA_VERSION',
    'ImmutableIdentityManager',
    'ImmutableIdentityMixin',
    'MAX_CHECKPOINT_BYTES',
    'RETRIEVAL_TRACE_SCHEMA_VERSION',
    'SAFE_CODE_PATTERN',
    'SAFE_PROVIDER_ID_PATTERN',
    'SEMVER_PATTERN',
    'TRUNCATION_SCHEMA_VERSION',
    'artifact_sha256',
    'canonical_hash',
    'checkpoint_hash',
    'default_truncation_report',
    'direct_project_uid',
    'enum_choices',
    'fixed_validation_error',
    'include_update_fields',
    'normalize_decimal',
    'optional_artifact',
    'related_project_uid',
    'validate_artifact',
    'validate_checkpoint',
    'validate_contract_version',
    'validate_digest',
    'validate_identifier',
    'validate_safe_provider_id',
    'validate_semver',
    'validate_truncation_report',
    'validated_uuid4',
    'validated_uuid7',
]
