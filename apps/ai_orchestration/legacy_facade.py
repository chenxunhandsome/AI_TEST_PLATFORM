"""Fail-closed facade for migrating legacy AI callers.

The boundary deliberately receives only governed references and JSON-native
business input.  It never receives a legacy configuration row, endpoint, model
name, or credential value.  Concrete Gateway/Dify adapters are injected
explicitly; no provider or network client is registered at import time.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Protocol
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings as django_settings

from apps.ai_orchestration.compatibility import (
    BindingReadinessCode,
    dify_binding_readiness,
    gateway_binding_readiness,
)
from apps.ai_orchestration.contracts import (
    AIErrorCode,
    LLMRole,
    LegacyCallerID,
    RunType,
    canonical_json_bytes,
)
from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.projects.models import Project
from backend.feature_flags import (
    ai_workflow_v2_enabled_for,
    configured_ai_workflow_v2,
    feature_enabled,
)


MAX_FACADE_PAYLOAD_BYTES: Final = 64 * 1024
GATEWAY_FACADE_SETTING: Final = 'AI_LEGACY_GATEWAY_FACADE'
DIFY_FACADE_SETTING: Final = 'AI_DIFY_SAFE_FACADE'


@dataclass(frozen=True, slots=True)
class CallerContract:
    caller: LegacyCallerID
    role: LLMRole
    run_type: RunType
    config_role: str


CALLER_CONTRACTS: Final = MappingProxyType({
    (LegacyCallerID.REQUIREMENT_GENERATION.value, 'writer'): CallerContract(
        LegacyCallerID.REQUIREMENT_GENERATION,
        LLMRole.TESTCASE_DESIGNER,
        RunType.TESTCASE_GENERATION,
        'writer',
    ),
    (LegacyCallerID.REQUIREMENT_GENERATION.value, 'reviewer'): CallerContract(
        LegacyCallerID.REQUIREMENT_GENERATION,
        LLMRole.TESTCASE_REVIEWER,
        RunType.TESTCASE_GENERATION,
        'reviewer',
    ),
    (LegacyCallerID.UI_CASE_GENERATION.value, 'writer'): CallerContract(
        LegacyCallerID.UI_CASE_GENERATION,
        LLMRole.TESTCASE_DESIGNER,
        RunType.LEGACY_COMPATIBILITY,
        'writer',
    ),
    (LegacyCallerID.UI_SKILL_OPTIMIZATION.value, 'writer'): CallerContract(
        LegacyCallerID.UI_SKILL_OPTIMIZATION,
        LLMRole.TESTCASE_DESIGNER,
        RunType.LEGACY_COMPATIBILITY,
        'writer',
    ),
    (LegacyCallerID.API_DOCUMENT_EXTRACTOR.value, 'doc_extractor'): CallerContract(
        LegacyCallerID.API_DOCUMENT_EXTRACTOR,
        LLMRole.API_DOCUMENT_EXTRACTOR,
        RunType.LEGACY_COMPATIBILITY,
        'doc_extractor',
    ),
    (LegacyCallerID.API_NAMING.value, 'naming'): CallerContract(
        LegacyCallerID.API_NAMING,
        LLMRole.API_NAMING,
        RunType.LEGACY_COMPATIBILITY,
        'naming',
    ),
    (LegacyCallerID.API_MOCK_DATA.value, 'mock_data'): CallerContract(
        LegacyCallerID.API_MOCK_DATA,
        LLMRole.API_MOCK_DATA,
        RunType.LEGACY_COMPATIBILITY,
        'mock_data',
    ),
    (LegacyCallerID.API_DESCRIPTION.value, 'description'): CallerContract(
        LegacyCallerID.API_DESCRIPTION,
        LLMRole.API_DESCRIPTION,
        RunType.LEGACY_COMPATIBILITY,
        'description',
    ),
})


class LegacyFacadeError(RuntimeError):
    """Value-free facade error safe for ordinary API and log surfaces."""

    def __init__(self, code: AIErrorCode | str):
        try:
            self.code = AIErrorCode.parse(code)
        except ValueError:
            self.code = AIErrorCode.INTERNAL_ERROR
        super().__init__('AI workflow is unavailable.')

    def __repr__(self) -> str:
        return f'<LegacyFacadeError code={self.code.value}>'


@dataclass(frozen=True, slots=True)
class GatewayFacadeRequest:
    caller: LegacyCallerID
    operation: str
    role: LLMRole
    run_type: RunType
    project: Project
    model_route: object
    secret_ref: object
    run_actor: None
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class DifyFacadeRequest:
    operation: str
    project: Project
    secret_ref: object
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class LegacyFacadeResult:
    run_uid: uuid.UUID | None = None
    invocation_uid: uuid.UUID | None = None
    trace_uid: uuid.UUID | None = None
    output: object = None
    status: str = 'accepted'
    code: str = 'accepted'

    def __post_init__(self) -> None:
        for field_name in ('run_uid', 'invocation_uid', 'trace_uid'):
            value = getattr(self, field_name)
            if value is None:
                continue
            try:
                canonical = parse_uuid7(value)
            except (TypeError, UUID7ValidationError):
                raise LegacyFacadeError(AIErrorCode.INTERNAL_ERROR) from None
            object.__setattr__(self, field_name, canonical)
        if type(self.status) is not str or type(self.code) is not str:
            raise LegacyFacadeError(AIErrorCode.INTERNAL_ERROR)
        _validated_payload({'output': self.output})


@dataclass(frozen=True, slots=True)
class LegacyDispatch:
    use_legacy: bool
    result: LegacyFacadeResult | None = None


@dataclass(frozen=True, slots=True)
class ValidatedGatewayBinding:
    contract: CallerContract
    project: Project
    model_route: object
    secret_ref: object


class GatewayLegacyFacade(Protocol):
    def invoke(self, request: GatewayFacadeRequest) -> LegacyFacadeResult:
        """Create/advance the governed AIRun and invoke the Gateway."""


class DifySafeFacade(Protocol):
    def invoke(self, request: DifyFacadeRequest) -> LegacyFacadeResult:
        """Invoke an approved Dify endpoint using invocation-scoped SecretRef resolution."""


def _validated_payload(payload: object) -> Mapping[str, object]:
    if type(payload) is not dict:
        raise LegacyFacadeError(AIErrorCode.INVALID_REQUEST)
    try:
        encoded = canonical_json_bytes(payload)
    except (TypeError, ValueError):
        raise LegacyFacadeError(AIErrorCode.INVALID_REQUEST) from None
    if len(encoded) > MAX_FACADE_PAYLOAD_BYTES:
        raise LegacyFacadeError(AIErrorCode.CONTEXT_LIMIT_EXCEEDED)
    return MappingProxyType(dict(payload))


def _project_allowed(project: object, actor: object) -> bool:
    if not isinstance(project, Project) or actor is None:
        return False
    if not bool(getattr(actor, 'is_authenticated', False)):
        return False
    if bool(getattr(actor, 'is_superuser', False)):
        return True
    actor_pk = getattr(actor, 'pk', None)
    if actor_pk is None:
        return False
    if project.owner_id == actor_pk:
        return True
    return project.members.filter(pk=actor_pk).exists()


def _facade(setting_name: str, explicit: object | None, settings_obj: object) -> object:
    candidate = explicit if explicit is not None else getattr(settings_obj, setting_name, None)
    if candidate is None or not callable(getattr(candidate, 'invoke', None)):
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID)
    return candidate


def _safe_invoke(facade: object, request: object) -> LegacyFacadeResult:
    try:
        result = facade.invoke(request)
    except LegacyFacadeError:
        raise
    except Exception:
        raise LegacyFacadeError(AIErrorCode.INTERNAL_ERROR) from None
    if type(result) is not LegacyFacadeResult:
        raise LegacyFacadeError(AIErrorCode.INTERNAL_ERROR)
    return result


def gateway_v2_enabled(caller: LegacyCallerID | str, settings_obj=None) -> bool:
    """Evaluate the strict double latch without accepting an unknown caller."""

    try:
        parsed = LegacyCallerID.parse(caller)
    except ValueError:
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID) from None
    settings_obj = django_settings if settings_obj is None else settings_obj
    return ai_workflow_v2_enabled_for(parsed, settings_obj)


def dify_v2_enabled(settings_obj=None) -> bool:
    """Dify uses the root/secondary latch but is not a Gateway caller ID."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    secondary, _ = configured_ai_workflow_v2(settings_obj)
    return feature_enabled('ai_orchestration', settings_obj) and secondary


def ensure_legacy_direct_allowed(caller: LegacyCallerID | str, settings_obj=None) -> None:
    """Prevent an enabled caller from bypassing its facade and reading legacy fields."""

    if gateway_v2_enabled(caller, settings_obj):
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID)


def dispatch_gateway_caller(
    *,
    caller: LegacyCallerID | str,
    operation: str,
    config: object,
    actor: object,
    payload: dict[str, object],
    expected_project_uid: object = None,
    facade: GatewayLegacyFacade | None = None,
    settings_obj=None,
) -> LegacyDispatch:
    """Route one legacy caller before any legacy endpoint/credential access."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    if not gateway_v2_enabled(caller, settings_obj):
        return LegacyDispatch(use_legacy=True)
    binding = validate_gateway_binding(caller=caller, config=config, actor=actor)
    if expected_project_uid is None:
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID)
    try:
        expected_project_uid = parse_uuid7(expected_project_uid)
    except (TypeError, UUID7ValidationError):
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID) from None
    if binding.project.uid != expected_project_uid:
        raise LegacyFacadeError(AIErrorCode.PERMISSION_DENIED)
    contract = binding.contract
    request = GatewayFacadeRequest(
        caller=contract.caller,
        operation=_operation(operation),
        role=contract.role,
        run_type=contract.run_type,
        project=binding.project,
        model_route=binding.model_route,
        secret_ref=binding.secret_ref,
        # Legacy integer-PK users do not satisfy the canonical UUIDv7 AIRun
        # identity contract. Authorization is checked above, but the facade
        # must create the run with actor=None until that identity migration.
        run_actor=None,
        payload=_validated_payload(payload),
    )
    selected = _facade(GATEWAY_FACADE_SETTING, facade, settings_obj)
    return LegacyDispatch(use_legacy=False, result=_safe_invoke(selected, request))


def validate_gateway_binding(
    *,
    caller: LegacyCallerID | str,
    config: object,
    actor: object,
) -> ValidatedGatewayBinding:
    """Validate one governed config without reading any legacy value field."""

    try:
        parsed_caller = LegacyCallerID.parse(caller)
    except ValueError:
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID) from None
    if parsed_caller is LegacyCallerID.BROWSER_AGENT_TEXT:
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID)
    config_role = getattr(config, 'role', None)
    contract = CALLER_CONTRACTS.get((parsed_caller.value, config_role))
    if contract is None:
        raise LegacyFacadeError(AIErrorCode.CONFIGURATION_INVALID)
    readiness = gateway_binding_readiness(config)
    if not readiness.ready:
        error_code = (
            AIErrorCode.CREDENTIAL_UNAVAILABLE
            if readiness.code in {
                BindingReadinessCode.REFERENCE_UNAVAILABLE,
                BindingReadinessCode.SECRET_MISMATCH,
            }
            else AIErrorCode.CONFIGURATION_INVALID
        )
        raise LegacyFacadeError(error_code)
    project = getattr(config, 'project', None)
    if not _project_allowed(project, actor):
        raise LegacyFacadeError(AIErrorCode.PERMISSION_DENIED)
    return ValidatedGatewayBinding(
        contract=contract,
        project=project,
        model_route=getattr(config, 'model_route'),
        secret_ref=getattr(config, 'secret_ref'),
    )


def dispatch_dify(
    *,
    operation: str,
    config: object,
    actor: object,
    payload: dict[str, object],
    facade: DifySafeFacade | None = None,
    settings_obj=None,
) -> LegacyDispatch:
    """Route Dify through its safe external adapter, never the LLM Gateway."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    if not dify_v2_enabled(settings_obj):
        return LegacyDispatch(use_legacy=True)
    readiness = dify_binding_readiness(config)
    if not readiness.ready:
        error_code = (
            AIErrorCode.CREDENTIAL_UNAVAILABLE
            if readiness.code in {
                BindingReadinessCode.REFERENCE_UNAVAILABLE,
                BindingReadinessCode.SECRET_MISMATCH,
            }
            else AIErrorCode.CONFIGURATION_INVALID
        )
        raise LegacyFacadeError(error_code)
    project = getattr(config, 'project', None)
    if not _project_allowed(project, actor):
        raise LegacyFacadeError(AIErrorCode.PERMISSION_DENIED)
    request = DifyFacadeRequest(
        operation=_operation(operation),
        project=project,
        secret_ref=getattr(config, 'secret_ref'),
        payload=_validated_payload(payload),
    )
    selected = _facade(DIFY_FACADE_SETTING, facade, settings_obj)
    return LegacyDispatch(use_legacy=False, result=_safe_invoke(selected, request))


def _operation(value: object) -> str:
    if type(value) is not str or not value or len(value) > 64:
        raise LegacyFacadeError(AIErrorCode.INVALID_REQUEST)
    if not all(character.isascii() and (character.isalnum() or character == '_') for character in value):
        raise LegacyFacadeError(AIErrorCode.INVALID_REQUEST)
    return value


_SENSITIVE_FIELD_NAMES: Final = frozenset({
    'authorization',
    'cookie',
    'set-cookie',
    'token',
    'access_token',
    'refresh_token',
    'api_key',
    'apikey',
    'secret',
    'password',
})


def _sensitive_field_name(value: object) -> bool:
    text = str(value).strip().lower()
    if text in _SENSITIVE_FIELD_NAMES:
        return True
    compact = ''.join(character for character in text if character.isalnum())
    return any(fragment in compact for fragment in (
        'authorization',
        'cookie',
        'apikey',
        'accesstoken',
        'refreshtoken',
        'password',
        'clientsecret',
    )) or compact.endswith('token') or compact.endswith('secret')


def sanitize_api_context(
    *,
    headers: object = None,
    params: object = None,
    body: object = None,
) -> dict[str, object]:
    """Return bounded API context without forwarding any header values or secret fields."""

    header_names = []
    if isinstance(headers, Mapping):
        header_names = sorted(
            str(name)[:128]
            for name in headers
            if not _sensitive_field_name(name)
        )[:128]
    sanitized = {
        'header_names': header_names,
        'params': _strip_sensitive_fields(params),
        'body': _strip_sensitive_fields(body),
    }
    return dict(_validated_payload(sanitized))


def sanitize_url_for_ai(value: object) -> str:
    """Remove user-info, query, and fragment before a URL enters model context."""

    if type(value) is not str or len(value) > 4096:
        return ''
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
            return ''
        host = parsed.hostname
        if ':' in host and not host.startswith('['):
            host = f'[{host}]'
        netloc = host
        if parsed.port is not None:
            netloc = f'{netloc}:{parsed.port}'
        return urlunsplit((parsed.scheme, netloc, parsed.path[:2048], '', ''))
    except (TypeError, ValueError):
        return ''


def _strip_sensitive_fields(value: object, *, depth: int = 0) -> object:
    if depth > 12:
        raise LegacyFacadeError(AIErrorCode.CONTEXT_LIMIT_EXCEEDED)
    if value is None or type(value) in {bool, int, float, str}:
        return value
    if type(value) is list:
        return [_strip_sensitive_fields(item, depth=depth + 1) for item in value[:512]]
    if isinstance(value, Mapping):
        sanitized = {}
        for key, item in list(value.items())[:512]:
            key_text = str(key)[:128]
            if _sensitive_field_name(key_text):
                continue
            sanitized[key_text] = _strip_sensitive_fields(item, depth=depth + 1)
        return sanitized
    return None


def safe_error_payload(error: LegacyFacadeError, *, trace_uid: object = None) -> dict[str, object]:
    """Build the only ordinary API representation of a facade failure."""

    payload: dict[str, object] = {
        'success': False,
        'status': 'unavailable',
        'code': error.code.value,
    }
    if trace_uid is not None:
        try:
            payload['trace_uid'] = str(parse_uuid7(trace_uid))
        except (TypeError, UUID7ValidationError):
            pass
    return payload


def safe_connection_payload(
    *,
    capability: str,
    status: str,
    code: str,
    trace_uid: object = None,
) -> dict[str, object]:
    """Return the fixed four-field connection-test representation."""

    payload: dict[str, object] = {
        'capability': _operation(capability),
        'status': _operation(status),
        'code': _operation(code),
        'trace_uid': None,
    }
    if trace_uid is not None:
        try:
            payload['trace_uid'] = str(parse_uuid7(trace_uid))
        except (TypeError, UUID7ValidationError):
            pass
    return payload


__all__ = [
    'CALLER_CONTRACTS',
    'DifyFacadeRequest',
    'DifySafeFacade',
    'GatewayFacadeRequest',
    'GatewayLegacyFacade',
    'LegacyDispatch',
    'LegacyFacadeError',
    'LegacyFacadeResult',
    'ValidatedGatewayBinding',
    'dify_v2_enabled',
    'dispatch_dify',
    'dispatch_gateway_caller',
    'ensure_legacy_direct_allowed',
    'gateway_v2_enabled',
    'safe_error_payload',
    'safe_connection_payload',
    'sanitize_api_context',
    'sanitize_url_for_ai',
    'validate_gateway_binding',
]
