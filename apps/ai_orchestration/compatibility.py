"""Reference-only legacy configuration binding and readiness checks.

This module never reads legacy credential or endpoint fields. Binding accepts
only canonical reference UIDs, and readiness returns fixed codes without
exposing any reference metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from collections.abc import Callable
from typing import Final

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from apps.ai_orchestration.contracts import ConfigurationScope, LLMRole, ModelRouteStatus
from apps.ai_orchestration.llm_models import LLMModelRoute
from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.core.models import SecretPurpose, SecretRef, SecretScope, SecretStatus
from apps.core.secrets import resolve_secret
from apps.projects.models import Project


class BindingReadinessCode(str, Enum):
    READY = 'ready'
    LEGACY_UNBOUND = 'legacy_unbound'
    INCOMPLETE = 'binding_incomplete'
    UNSUPPORTED_CONFIG = 'unsupported_config'
    REFERENCE_UNAVAILABLE = 'reference_unavailable'
    ROLE_MISMATCH = 'role_mismatch'
    PROJECT_MISMATCH = 'project_mismatch'
    SECRET_MISMATCH = 'secret_mismatch'
    ROUTE_INACTIVE = 'route_inactive'


@dataclass(frozen=True)
class BindingReadiness:
    ready: bool
    code: BindingReadinessCode


class LegacyBindingError(RuntimeError):
    """Safe binding failure whose representation contains no input values."""

    def __init__(self, code: BindingReadinessCode):
        self.code = code
        super().__init__('Legacy AI binding is unavailable.')

    def __repr__(self) -> str:
        return f'<LegacyBindingError code={self.code.value}>'


GATEWAY_ROLE_BY_CONFIG: Final = MappingProxyType({
    ('requirement_analysis.aimodelconfig', 'writer'): LLMRole.TESTCASE_DESIGNER.value,
    ('requirement_analysis.aimodelconfig', 'reviewer'): LLMRole.TESTCASE_REVIEWER.value,
    ('requirement_analysis.aimodelconfig', 'browser_use_text'): LLMRole.BROWSER_AGENT_TEXT.value,
    ('api_testing.aiserviceconfig', 'doc_extractor'): LLMRole.API_DOCUMENT_EXTRACTOR.value,
    ('api_testing.aiserviceconfig', 'naming'): LLMRole.API_NAMING.value,
    ('api_testing.aiserviceconfig', 'mock_data'): LLMRole.API_MOCK_DATA.value,
    ('api_testing.aiserviceconfig', 'description'): LLMRole.API_DESCRIPTION.value,
})
GATEWAY_CONFIG_LABELS: Final = frozenset(label for label, _ in GATEWAY_ROLE_BY_CONFIG)
DIFY_CONFIG_LABEL: Final = 'assistant.difyconfig'


def _fixed(code: BindingReadinessCode) -> BindingReadiness:
    return BindingReadiness(ready=code is BindingReadinessCode.READY, code=code)


def _model_label(config: object) -> str | None:
    meta = getattr(config, '_meta', None)
    label = getattr(meta, 'label_lower', None)
    return label if type(label) is str else None


def _related(config: object, name: str) -> object | None:
    try:
        return getattr(config, name)
    except (AttributeError, ObjectDoesNotExist):
        return None


def gateway_binding_readiness(config: object) -> BindingReadiness:
    """Assess one requirement/API compatibility row without resolving a secret."""

    label = _model_label(config)
    role = getattr(config, 'role', None)
    expected_role = GATEWAY_ROLE_BY_CONFIG.get((label, role))
    if label not in GATEWAY_CONFIG_LABELS or expected_role is None:
        return _fixed(BindingReadinessCode.UNSUPPORTED_CONFIG)

    binding_ids = (
        getattr(config, 'project_id', None),
        getattr(config, 'secret_ref_id', None),
        getattr(config, 'model_route_id', None),
    )
    if all(value is None for value in binding_ids):
        return _fixed(BindingReadinessCode.LEGACY_UNBOUND)
    if any(value is None for value in binding_ids):
        return _fixed(BindingReadinessCode.INCOMPLETE)

    secret_ref = _related(config, 'secret_ref')
    route = _related(config, 'model_route')
    if not isinstance(secret_ref, SecretRef) or not isinstance(route, LLMModelRoute):
        return _fixed(BindingReadinessCode.REFERENCE_UNAVAILABLE)
    if route.role != expected_role:
        return _fixed(BindingReadinessCode.ROLE_MISMATCH)
    if route.status != ModelRouteStatus.ACTIVE.value:
        return _fixed(BindingReadinessCode.ROUTE_INACTIVE)
    if route.secret_ref_id != config.secret_ref_id:
        return _fixed(BindingReadinessCode.SECRET_MISMATCH)
    if secret_ref.purpose != SecretPurpose.LLM or secret_ref.status != SecretStatus.ACTIVE:
        return _fixed(BindingReadinessCode.SECRET_MISMATCH)

    if route.scope == ConfigurationScope.PROJECT.value:
        if route.project_id != config.project_id:
            return _fixed(BindingReadinessCode.PROJECT_MISMATCH)
        if secret_ref.scope != SecretScope.PROJECT or secret_ref.project_id != config.project_id:
            return _fixed(BindingReadinessCode.SECRET_MISMATCH)
    elif route.scope == ConfigurationScope.PLATFORM.value:
        if route.project_id is not None:
            return _fixed(BindingReadinessCode.PROJECT_MISMATCH)
        if secret_ref.scope != SecretScope.PLATFORM or secret_ref.project_id is not None:
            return _fixed(BindingReadinessCode.SECRET_MISMATCH)
    else:
        return _fixed(BindingReadinessCode.PROJECT_MISMATCH)
    return _fixed(BindingReadinessCode.READY)


def dify_binding_readiness(config: object) -> BindingReadiness:
    """Assess only the Dify Project/SecretRef link; endpoint policy is separate."""

    if _model_label(config) != DIFY_CONFIG_LABEL:
        return _fixed(BindingReadinessCode.UNSUPPORTED_CONFIG)
    binding_ids = (
        getattr(config, 'project_id', None),
        getattr(config, 'secret_ref_id', None),
    )
    if all(value is None for value in binding_ids):
        return _fixed(BindingReadinessCode.LEGACY_UNBOUND)
    if any(value is None for value in binding_ids):
        return _fixed(BindingReadinessCode.INCOMPLETE)
    secret_ref = _related(config, 'secret_ref')
    if not isinstance(secret_ref, SecretRef):
        return _fixed(BindingReadinessCode.REFERENCE_UNAVAILABLE)
    if (
        secret_ref.scope != SecretScope.PROJECT
        or secret_ref.project_id != config.project_id
        or secret_ref.purpose != SecretPurpose.OTHER
        or secret_ref.status != SecretStatus.ACTIVE
    ):
        return _fixed(BindingReadinessCode.SECRET_MISMATCH)
    return _fixed(BindingReadinessCode.READY)


def _canonical_uid(value: object):
    try:
        return parse_uuid7(value)
    except (TypeError, UUID7ValidationError):
        raise LegacyBindingError(BindingReadinessCode.REFERENCE_UNAVAILABLE) from None


def _load_reference(model, uid: object):
    try:
        return model.objects.get(uid=_canonical_uid(uid))
    except model.DoesNotExist:
        raise LegacyBindingError(BindingReadinessCode.REFERENCE_UNAVAILABLE) from None


def bind_gateway_config(
    config: object,
    *,
    project_uid: object,
    secret_ref_uid: object,
    model_route_uid: object,
):
    """Atomically bind an approved legacy row using reference UIDs only."""

    if _model_label(config) not in GATEWAY_CONFIG_LABELS or getattr(config, 'pk', None) is None:
        raise LegacyBindingError(BindingReadinessCode.UNSUPPORTED_CONFIG)
    with transaction.atomic():
        try:
            locked = type(config).objects.select_for_update().get(pk=config.pk)
        except type(config).DoesNotExist:
            raise LegacyBindingError(BindingReadinessCode.REFERENCE_UNAVAILABLE) from None
        locked.project = _load_reference(Project, project_uid)
        locked.secret_ref = _load_reference(SecretRef, secret_ref_uid)
        locked.model_route = _load_reference(LLMModelRoute, model_route_uid)
        readiness = gateway_binding_readiness(locked)
        if not readiness.ready:
            raise LegacyBindingError(readiness.code)
        locked.save(update_fields=['project', 'secret_ref', 'model_route'])
        return locked


def bind_dify_config(
    config: object,
    *,
    project_uid: object,
    secret_ref_uid: object,
):
    """Atomically bind a Dify row without inspecting its legacy key or URL."""

    if _model_label(config) != DIFY_CONFIG_LABEL or getattr(config, 'pk', None) is None:
        raise LegacyBindingError(BindingReadinessCode.UNSUPPORTED_CONFIG)
    with transaction.atomic():
        try:
            locked = type(config).objects.select_for_update().get(pk=config.pk)
        except type(config).DoesNotExist:
            raise LegacyBindingError(BindingReadinessCode.REFERENCE_UNAVAILABLE) from None
        locked.project = _load_reference(Project, project_uid)
        locked.secret_ref = _load_reference(SecretRef, secret_ref_uid)
        readiness = dify_binding_readiness(locked)
        if not readiness.ready:
            raise LegacyBindingError(readiness.code)
        locked.save(update_fields=['project', 'secret_ref'])
        return locked


def build_route_credential_source(
    route: object,
    *,
    resolver: Callable[..., object] = resolve_secret,
) -> Callable[[], object]:
    """Bind one route to invocation-scoped SecretRef resolution without caching."""

    if not isinstance(route, LLMModelRoute) or not callable(resolver):
        raise LegacyBindingError(BindingReadinessCode.REFERENCE_UNAVAILABLE)
    secret_ref = _related(route, 'secret_ref')
    if (
        not isinstance(secret_ref, SecretRef)
        or secret_ref.purpose != SecretPurpose.LLM
        or secret_ref.status != SecretStatus.ACTIVE
    ):
        raise LegacyBindingError(BindingReadinessCode.SECRET_MISMATCH)
    if route.scope == ConfigurationScope.PLATFORM.value:
        if (
            route.project_id is not None
            or secret_ref.scope != SecretScope.PLATFORM
            or secret_ref.project_id is not None
        ):
            raise LegacyBindingError(BindingReadinessCode.SECRET_MISMATCH)
        expected_project_uid = None
    elif route.scope == ConfigurationScope.PROJECT.value:
        project = _related(route, 'project')
        if (
            not isinstance(project, Project)
            or secret_ref.scope != SecretScope.PROJECT
            or secret_ref.project_id != route.project_id
        ):
            raise LegacyBindingError(BindingReadinessCode.SECRET_MISMATCH)
        expected_project_uid = project.uid
    else:
        raise LegacyBindingError(BindingReadinessCode.PROJECT_MISMATCH)
    secret_ref_uid = secret_ref.uid

    def invocation_source():
        return resolver(
            secret_ref_uid,
            expected_project_uid=expected_project_uid,
            expected_purpose=SecretPurpose.LLM,
        )

    return invocation_source


__all__ = [
    'BindingReadiness',
    'BindingReadinessCode',
    'GATEWAY_ROLE_BY_CONFIG',
    'LegacyBindingError',
    'bind_dify_config',
    'bind_gateway_config',
    'build_route_credential_source',
    'dify_binding_readiness',
    'gateway_binding_readiness',
]
