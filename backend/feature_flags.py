"""Type-safe, fail-closed feature flags for the AI testing platform.

The module contains no secret values and performs no external I/O.  All new AI
platform capabilities default to disabled so installing the app skeletons does
not change existing TestHub behavior.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from django.conf import settings as django_settings
from django.core.checks import Error, Tags, register
from django.core.exceptions import ImproperlyConfigured

from apps.ai_orchestration.contracts import (
    AIContractValidationError,
    LegacyCallerID,
)


@dataclass(frozen=True)
class FeatureFlagDefinition:
    name: str
    env_name: str
    description: str


@dataclass(frozen=True)
class InvalidFeatureFlagValue:
    """Marker used to defer invalid environment literals to system checks.

    The raw value is intentionally not retained so it cannot be echoed by an
    exception, a Django check, or an accidental settings dump.
    """

    setting_name: str


@dataclass(frozen=True)
class InvalidAIWorkflowSetting:
    """Value-free marker for invalid secondary/caller environment input."""

    setting_name: str


@dataclass(frozen=True)
class InvalidKnowledgeIngestionSetting:
    """Value-free marker for invalid knowledge read/write secondary input."""

    setting_name: str


@dataclass(frozen=True)
class InvalidQdrantRetrievalSetting:
    """Value-free marker for invalid Qdrant read/write secondary input."""

    setting_name: str


EXPECTED_FEATURE_FLAG_COUNT = 12
FEATURE_FLAG_DEFINITIONS = (
    FeatureFlagDefinition('knowledge_api', 'TESTHUB_AI_KNOWLEDGE_API_ENABLED', 'Knowledge APIs and ingestion control plane'),
    FeatureFlagDefinition('ai_orchestration', 'TESTHUB_AI_ORCHESTRATION_ENABLED', 'AIRun and model orchestration'),
    FeatureFlagDefinition('upload_ingestion', 'TESTHUB_AI_UPLOAD_INGESTION_ENABLED', 'Manual upload ingestion'),
    FeatureFlagDefinition('confluence_ingestion', 'TESTHUB_AI_CONFLUENCE_INGESTION_ENABLED', 'Confluence ingestion'),
    FeatureFlagDefinition('jira_ingestion', 'TESTHUB_AI_JIRA_INGESTION_ENABLED', 'Jira core ingestion'),
    FeatureFlagDefinition('synapsert_ingestion', 'TESTHUB_AI_SYNAPSERT_INGESTION_ENABLED', 'SynapseRT ingestion'),
    FeatureFlagDefinition('qdrant_retrieval', 'TESTHUB_AI_QDRANT_RETRIEVAL_ENABLED', 'Qdrant hybrid retrieval'),
    FeatureFlagDefinition('neo4j_knowledge_graph', 'TESTHUB_AI_NEO4J_KNOWLEDGE_GRAPH_ENABLED', 'Neo4j knowledge graph'),
    FeatureFlagDefinition('requirement_analysis_v2', 'TESTHUB_AI_REQUIREMENT_ANALYSIS_V2_ENABLED', 'Requirement analysis v2'),
    FeatureFlagDefinition('ui_graph_v2', 'TESTHUB_AI_UI_GRAPH_V2_ENABLED', 'Neo4j UI graph v2'),
    FeatureFlagDefinition('test_compiler', 'TESTHUB_AI_TEST_COMPILER_ENABLED', 'Test intent compiler and deterministic plans'),
    FeatureFlagDefinition('exploration', 'TESTHUB_AI_EXPLORATION_ENABLED', 'Risk-driven exploratory testing'),
)
FEATURE_FLAG_NAMES = frozenset(definition.name for definition in FEATURE_FLAG_DEFINITIONS)
FEATURE_FLAG_ENV_NAMES = MappingProxyType(
    {definition.name: definition.env_name for definition in FEATURE_FLAG_DEFINITIONS}
)
DEFAULT_FEATURE_FLAGS = MappingProxyType({definition.name: False for definition in FEATURE_FLAG_DEFINITIONS})

TRUE_VALUES = frozenset({'true'})
FALSE_VALUES = frozenset({'false'})
AI_WORKFLOW_V2_ENV = 'TESTHUB_AI_WORKFLOW_V2_ENABLED'
AI_WORKFLOW_V2_CALLERS_ENV = 'TESTHUB_AI_WORKFLOW_V2_CALLERS'
KNOWLEDGE_INGESTION_V2_WRITE_ENV = (
    'TESTHUB_AI_KNOWLEDGE_INGESTION_V2_WRITE_ENABLED'
)
KNOWLEDGE_INGESTION_V2_READ_ENV = (
    'TESTHUB_AI_KNOWLEDGE_INGESTION_V2_READ_ENABLED'
)
QDRANT_PROJECTION_V1_WRITE_ENV = (
    'TESTHUB_AI_QDRANT_PROJECTION_V1_WRITE_ENABLED'
)
HYBRID_RETRIEVAL_V2_READ_ENV = (
    'TESTHUB_AI_HYBRID_RETRIEVAL_V2_READ_ENABLED'
)
LEGACY_CALLER_NAMES = frozenset(item.value for item in LegacyCallerID)


def parse_feature_flag(value: Any, *, setting_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in TRUE_VALUES:
            return True
        if normalized in FALSE_VALUES:
            return False
    raise ImproperlyConfigured(
        f'{setting_name} must be a boolean or the literal "true" or "false"; '
        'the configured value is invalid.'
    )


def load_feature_flags(
    get_value: Callable[[str], Any] | None = None,
) -> dict[str, bool | InvalidFeatureFlagValue]:
    """Load known flags while preserving invalid entries for Django checks.

    Missing values default off.  Invalid values become a marker containing
    only the setting name; runtime access still fails closed, while
    ``manage.py check`` can report a stable error instead of crashing during
    settings import.
    """

    getter = os.environ.get if get_value is None else get_value
    loaded: dict[str, bool | InvalidFeatureFlagValue] = {}
    for definition in FEATURE_FLAG_DEFINITIONS:
        try:
            loaded[definition.name] = parse_feature_flag(
                getter(definition.env_name),
                setting_name=definition.env_name,
            )
        except ImproperlyConfigured:
            loaded[definition.name] = InvalidFeatureFlagValue(definition.env_name)
    return loaded


def load_ai_workflow_v2(
    get_value: Callable[[str], Any] | None = None,
) -> bool | InvalidAIWorkflowSetting:
    """Load the strict secondary latch without retaining invalid input."""

    getter = os.environ.get if get_value is None else get_value
    try:
        return parse_feature_flag(
            getter(AI_WORKFLOW_V2_ENV),
            setting_name=AI_WORKFLOW_V2_ENV,
        )
    except ImproperlyConfigured:
        return InvalidAIWorkflowSetting(AI_WORKFLOW_V2_ENV)


def parse_ai_workflow_callers(value: Any) -> frozenset[str]:
    """Parse the closed comma-separated legacy caller allowlist.

    Missing or whitespace-only input is the empty allowlist. Once at least
    one token is present, empty, duplicate, and unknown tokens fail closed.
    Error messages never contain the supplied value.
    """

    if value is None:
        return frozenset()
    if not isinstance(value, str):
        raise ImproperlyConfigured(
            f'{AI_WORKFLOW_V2_CALLERS_ENV} must be a comma-separated caller list.'
        )
    if not value.strip():
        return frozenset()

    tokens = [token.strip() for token in value.split(',')]
    if any(not token for token in tokens) or len(tokens) != len(set(tokens)):
        raise ImproperlyConfigured(
            f'{AI_WORKFLOW_V2_CALLERS_ENV} contains invalid caller tokens.'
        )
    if any(token not in LEGACY_CALLER_NAMES for token in tokens):
        raise ImproperlyConfigured(
            f'{AI_WORKFLOW_V2_CALLERS_ENV} contains unknown callers.'
        )
    return frozenset(tokens)


def load_ai_workflow_callers(
    get_value: Callable[[str], Any] | None = None,
) -> frozenset[str] | InvalidAIWorkflowSetting:
    """Load the caller allowlist while discarding invalid raw input."""

    getter = os.environ.get if get_value is None else get_value
    try:
        return parse_ai_workflow_callers(getter(AI_WORKFLOW_V2_CALLERS_ENV))
    except ImproperlyConfigured:
        return InvalidAIWorkflowSetting(AI_WORKFLOW_V2_CALLERS_ENV)


def load_knowledge_ingestion_v2(
    get_value: Callable[[str], Any] | None = None,
) -> tuple[
    bool | InvalidKnowledgeIngestionSetting,
    bool | InvalidKnowledgeIngestionSetting,
]:
    """Load independent strict knowledge write/read latches without raw values."""

    getter = os.environ.get if get_value is None else get_value
    loaded: list[bool | InvalidKnowledgeIngestionSetting] = []
    for env_name in (
        KNOWLEDGE_INGESTION_V2_WRITE_ENV,
        KNOWLEDGE_INGESTION_V2_READ_ENV,
    ):
        try:
            loaded.append(parse_feature_flag(getter(env_name), setting_name=env_name))
        except ImproperlyConfigured:
            loaded.append(InvalidKnowledgeIngestionSetting(env_name))
    return loaded[0], loaded[1]


def validate_knowledge_ingestion_v2_configuration(
    write: Any,
    read: Any,
) -> list[tuple[str, str]]:
    """Return fixed checks for the two independent knowledge latches."""

    errors: list[tuple[str, str]] = []
    if not isinstance(write, bool):
        errors.append((
            'ai_platform.E008',
            'KNOWLEDGE_INGESTION_V2_WRITE must be a strict boolean value.',
        ))
    if not isinstance(read, bool):
        errors.append((
            'ai_platform.E009',
            'KNOWLEDGE_INGESTION_V2_READ must be a strict boolean value.',
        ))
    return errors


def configured_knowledge_ingestion_v2(settings_obj=None) -> tuple[bool, bool]:
    """Return validated write/read latches or fail closed."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    write = getattr(settings_obj, 'KNOWLEDGE_INGESTION_V2_WRITE', False)
    read = getattr(settings_obj, 'KNOWLEDGE_INGESTION_V2_READ', False)
    errors = validate_knowledge_ingestion_v2_configuration(write, read)
    if errors:
        raise ImproperlyConfigured('; '.join(message for _, message in errors))
    return write, read


def knowledge_ingestion_write_enabled(settings_obj=None) -> bool:
    """Evaluate knowledge_api + upload_ingestion + write secondary."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    write, _read = configured_knowledge_ingestion_v2(settings_obj)
    return (
        feature_enabled('knowledge_api', settings_obj)
        and feature_enabled('upload_ingestion', settings_obj)
        and write
    )


def knowledge_ingestion_read_enabled(settings_obj=None) -> bool:
    """Evaluate knowledge_api + read secondary independently of writes."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    _write, read = configured_knowledge_ingestion_v2(settings_obj)
    return feature_enabled('knowledge_api', settings_obj) and read


def load_qdrant_retrieval_v2(
    get_value: Callable[[str], Any] | None = None,
) -> tuple[
    bool | InvalidQdrantRetrievalSetting,
    bool | InvalidQdrantRetrievalSetting,
]:
    """Load independent Qdrant write/read latches without retaining input."""

    getter = os.environ.get if get_value is None else get_value
    loaded: list[bool | InvalidQdrantRetrievalSetting] = []
    for env_name in (
        QDRANT_PROJECTION_V1_WRITE_ENV,
        HYBRID_RETRIEVAL_V2_READ_ENV,
    ):
        try:
            loaded.append(parse_feature_flag(getter(env_name), setting_name=env_name))
        except ImproperlyConfigured:
            loaded.append(InvalidQdrantRetrievalSetting(env_name))
    return loaded[0], loaded[1]


def validate_qdrant_retrieval_v2_configuration(
    write: Any,
    read: Any,
) -> list[tuple[str, str]]:
    """Return fixed checks for the independent Qdrant projection/read latches."""

    errors: list[tuple[str, str]] = []
    if not isinstance(write, bool):
        errors.append((
            'ai_platform.E010',
            'QDRANT_PROJECTION_V1_WRITE must be a strict boolean value.',
        ))
    if not isinstance(read, bool):
        errors.append((
            'ai_platform.E011',
            'HYBRID_RETRIEVAL_V2_READ must be a strict boolean value.',
        ))
    return errors


def configured_qdrant_retrieval_v2(settings_obj=None) -> tuple[bool, bool]:
    """Return validated Qdrant write/read latches or fail closed."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    write = getattr(settings_obj, 'QDRANT_PROJECTION_V1_WRITE', False)
    read = getattr(settings_obj, 'HYBRID_RETRIEVAL_V2_READ', False)
    errors = validate_qdrant_retrieval_v2_configuration(write, read)
    if errors:
        raise ImproperlyConfigured('; '.join(message for _, message in errors))
    return write, read


def qdrant_projection_write_enabled(settings_obj=None) -> bool:
    """Evaluate qdrant_retrieval root + projection-write secondary."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    write, _read = configured_qdrant_retrieval_v2(settings_obj)
    return feature_enabled('qdrant_retrieval', settings_obj) and write


def hybrid_retrieval_read_enabled(settings_obj=None) -> bool:
    """Evaluate qdrant_retrieval root + retrieval-read secondary."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    _write, read = configured_qdrant_retrieval_v2(settings_obj)
    return feature_enabled('qdrant_retrieval', settings_obj) and read


def knowledge_vector_search_enabled(settings_obj=None) -> bool:
    """Evaluate knowledge API root + Qdrant root + retrieval-read secondary."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    return (
        feature_enabled('knowledge_api', settings_obj)
        and hybrid_retrieval_read_enabled(settings_obj)
    )


def qdrant_retrieval_latch_payload(settings_obj=None) -> dict[str, str]:
    """Return configuration-only latch states without probing dependencies."""

    write, read = configured_qdrant_retrieval_v2(settings_obj)
    return {
        'qdrant_projection_v1_write': 'enabled' if write else 'disabled',
        'hybrid_retrieval_v2_read': 'enabled' if read else 'disabled',
    }


def validate_ai_workflow_v2_configuration(
    *,
    root_flags: Any,
    secondary: Any,
    callers: Any,
) -> list[tuple[str, str]]:
    """Validate the two latches and caller mapping with stable safe errors."""

    errors: list[tuple[str, str]] = []
    secondary_valid = isinstance(secondary, bool)
    callers_valid = (
        isinstance(callers, (set, frozenset))
        and all(type(caller) is str and caller in LEGACY_CALLER_NAMES for caller in callers)
    )

    if not secondary_valid:
        errors.append((
            'ai_platform.E005',
            'AI_WORKFLOW_V2 must be a strict boolean value.',
        ))
    if not callers_valid:
        errors.append((
            'ai_platform.E007',
            'AI_WORKFLOW_V2_CALLERS must contain only known caller names.',
        ))

    root_enabled = None
    if isinstance(root_flags, Mapping):
        root_value = root_flags.get('ai_orchestration')
        if isinstance(root_value, bool):
            root_enabled = root_value

    if secondary_valid and secondary and root_enabled is False:
        errors.append((
            'ai_platform.E006',
            'AI_WORKFLOW_V2 requires the ai_orchestration root flag.',
        ))
    if secondary_valid and callers_valid and callers and not secondary:
        errors.append((
            'ai_platform.E007',
            'AI_WORKFLOW_V2_CALLERS requires AI_WORKFLOW_V2.',
        ))
    return errors


def configured_ai_workflow_v2(settings_obj=None) -> tuple[bool, frozenset[str]]:
    """Return a validated immutable latch snapshot or fail closed."""

    settings_obj = django_settings if settings_obj is None else settings_obj
    root_flags = getattr(settings_obj, 'AI_PLATFORM_FEATURE_FLAGS', {})
    secondary = getattr(settings_obj, 'AI_WORKFLOW_V2', False)
    callers = getattr(settings_obj, 'AI_WORKFLOW_V2_CALLERS', frozenset())
    errors = validate_ai_workflow_v2_configuration(
        root_flags=root_flags,
        secondary=secondary,
        callers=callers,
    )
    if errors:
        raise ImproperlyConfigured('; '.join(message for _, message in errors))
    return secondary, frozenset(callers)


def ai_workflow_v2_enabled_for(caller: object, settings_obj=None) -> bool:
    """Evaluate both latches for one code-owned caller ID."""

    try:
        caller_id = LegacyCallerID.parse(caller)
    except AIContractValidationError:
        raise KeyError('Unknown AI workflow v2 caller.') from None
    settings_obj = django_settings if settings_obj is None else settings_obj
    root_enabled = feature_enabled('ai_orchestration', settings_obj)
    secondary, callers = configured_ai_workflow_v2(settings_obj)
    return root_enabled and secondary and caller_id.value in callers


def validate_feature_flag_definitions(
    definitions: tuple[FeatureFlagDefinition, ...] = FEATURE_FLAG_DEFINITIONS,
) -> list[tuple[str, str]]:
    """Validate the versioned, code-owned 12-flag contract."""

    names = [definition.name for definition in definitions]
    env_names = [definition.env_name for definition in definitions]
    issues: list[str] = []
    if len(definitions) != EXPECTED_FEATURE_FLAG_COUNT:
        issues.append(f'expected {EXPECTED_FEATURE_FLAG_COUNT} definitions')
    if len(set(names)) != len(names):
        issues.append('logical names must be unique')
    if len(set(env_names)) != len(env_names):
        issues.append('environment names must be unique')
    if any(
        not env_name.startswith('TESTHUB_AI_') or not env_name.endswith('_ENABLED')
        for env_name in env_names
    ):
        issues.append('environment names must use TESTHUB_AI_*_ENABLED')

    if not issues:
        return []
    return [(
        'ai_platform.E004',
        f'AI platform feature flag definitions are invalid: {"; ".join(issues)}.',
    )]


def validate_feature_flag_mapping(value: Any) -> list[tuple[str, str]]:
    """Return stable error codes/messages for a Django settings mapping."""

    if not isinstance(value, Mapping):
        return [('ai_platform.E001', 'AI_PLATFORM_FEATURE_FLAGS must be a mapping.')]

    errors: list[tuple[str, str]] = []
    unknown_names = sorted(
        name for name in value
        if isinstance(name, str) and name not in FEATURE_FLAG_NAMES
    )
    unknown_key_types = sorted({
        type(name).__name__ for name in value
        if not isinstance(name, str)
    })
    if unknown_names or unknown_key_types:
        details: list[str] = []
        if unknown_names:
            details.append(f'names={unknown_names}')
        if unknown_key_types:
            details.append(f'non_string_key_types={unknown_key_types}')
        errors.append((
            'ai_platform.E002',
            f'Unknown AI platform feature flags: {", ".join(details)}.',
        ))
    invalid = sorted(
        name for name, enabled in value.items()
        if isinstance(name, str)
        and name in FEATURE_FLAG_NAMES
        and not isinstance(enabled, bool)
    )
    if invalid:
        errors.append((
            'ai_platform.E003',
            'AI platform feature flags must contain strict boolean values; '
            f'invalid flags: {invalid}.',
        ))
    return errors


def configured_feature_flags(settings_obj=None) -> Mapping[str, bool]:
    settings_obj = django_settings if settings_obj is None else settings_obj
    configured = getattr(settings_obj, 'AI_PLATFORM_FEATURE_FLAGS', {})
    errors = validate_feature_flag_mapping(configured)
    if errors:
        raise ImproperlyConfigured('; '.join(message for _, message in errors))
    merged = dict(DEFAULT_FEATURE_FLAGS)
    merged.update(configured)
    return MappingProxyType(merged)


def feature_enabled(name: str, settings_obj=None) -> bool:
    if name not in FEATURE_FLAG_NAMES:
        raise KeyError(f'Unknown AI platform feature flag: {name}')
    return configured_feature_flags(settings_obj)[name]


def component_health_payload(component: str, flag_name: str, settings_obj=None) -> dict[str, Any]:
    enabled = feature_enabled(flag_name, settings_obj)
    return {
        'schema_version': 'testhub.ai-component-health.v1',
        'component': component,
        'status': 'enabled' if enabled else 'disabled',
        'enabled': enabled,
        'checks': {
            'configuration': 'ok',
            'external_dependencies': 'not_checked',
        },
    }


@register(Tags.compatibility)
def check_ai_platform_feature_flags(app_configs, **kwargs):
    configured = getattr(django_settings, 'AI_PLATFORM_FEATURE_FLAGS', {})
    return [
        Error(message, id=error_id)
        for error_id, message in (
            validate_feature_flag_definitions()
            + validate_feature_flag_mapping(configured)
            + validate_ai_workflow_v2_configuration(
                root_flags=configured,
                secondary=getattr(django_settings, 'AI_WORKFLOW_V2', False),
                callers=getattr(
                    django_settings,
                    'AI_WORKFLOW_V2_CALLERS',
                    frozenset(),
                ),
            )
            + validate_knowledge_ingestion_v2_configuration(
                getattr(
                    django_settings,
                    'KNOWLEDGE_INGESTION_V2_WRITE',
                    False,
                ),
                getattr(
                    django_settings,
                    'KNOWLEDGE_INGESTION_V2_READ',
                    False,
                ),
            )
            + validate_qdrant_retrieval_v2_configuration(
                getattr(
                    django_settings,
                    'QDRANT_PROJECTION_V1_WRITE',
                    False,
                ),
                getattr(
                    django_settings,
                    'HYBRID_RETRIEVAL_V2_READ',
                    False,
                ),
            )
        )
    ]
