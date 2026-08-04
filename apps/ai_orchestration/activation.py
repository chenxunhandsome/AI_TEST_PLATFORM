"""Transactional PromptVersion/LLMModelRoute activation and resolution.

Activation is an explicit management/use-case operation.  It never probes an
endpoint, resolves a credential, imports a provider SDK, or registers a
production facade.  The caller must supply hashes from already-approved
evaluation/capability evidence; route activation additionally requires an
explicit record that the operator-controlled production smoke gate passed.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime

from django.db import router, transaction
from django.utils import timezone

from apps.ai_orchestration.contracts import (
    AIErrorCode,
    LLMRole,
    ModelRouteStatus,
    PromptVersionStatus,
    ProviderName,
)
from apps.ai_orchestration.llm_models import LLMModelRoute, PromptVersion
from apps.core.identifiers import UUID7ValidationError, parse_uuid7


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_CONTRACT_VERSION_RE = re.compile(r"^[a-z][a-z0-9_.-]*/[0-9]+\.[0-9]+$")


class GovernanceActivationError(RuntimeError):
    """Input-free activation/resolution failure safe for an API adapter."""

    code = AIErrorCode.CONFIGURATION_INVALID.value

    def __init__(self) -> None:
        super().__init__(self.code)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r})"


@dataclass(frozen=True, slots=True)
class PromptActivationEvidence:
    """Exact repository/evaluation hashes approved before activation."""

    template_hash: str
    output_schema_hash: str
    tool_policy_hash: str
    evaluation_hash: str


@dataclass(frozen=True, slots=True)
class RouteActivationEvidence:
    """Exact capability identity and the explicit production smoke gate."""

    endpoint_alias: str
    capability_version: str
    capability_hash: str
    registered_provider: ProviderName | str
    production_smoke_passed: bool


def _database_alias(model, using: str | None) -> str:
    if using is not None:
        if type(using) is not str or not using:
            raise GovernanceActivationError
        return using
    return router.db_for_write(model)


def _uid(value: object) -> uuid.UUID:
    try:
        return parse_uuid7(value)
    except (TypeError, ValueError, UUID7ValidationError):
        raise GovernanceActivationError from None


def _actor(value: object, *, database: str) -> object:
    if value is None or getattr(value, "pk", None) is None:
        raise GovernanceActivationError
    actor_database = getattr(getattr(value, "_state", None), "db", None)
    if actor_database not in (None, database):
        raise GovernanceActivationError
    return value


def _at(value: datetime | None) -> datetime:
    current = timezone.now() if value is None else value
    if not isinstance(current, datetime) or timezone.is_naive(current):
        raise GovernanceActivationError
    return current


def _digest(value: object) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise GovernanceActivationError
    return value


def _identifier(value: object) -> str:
    if type(value) is not str or _IDENTIFIER_RE.fullmatch(value) is None:
        raise GovernanceActivationError
    return value


def _contract_version(value: object) -> str:
    if type(value) is not str or _CONTRACT_VERSION_RE.fullmatch(value) is None:
        raise GovernanceActivationError
    return value


def _role(value: object) -> str:
    try:
        return LLMRole.parse(value).value
    except (TypeError, ValueError):
        raise GovernanceActivationError from None


def _provider(value: object) -> str:
    try:
        return ProviderName.parse(value).value
    except (TypeError, ValueError):
        raise GovernanceActivationError from None


def _project_pk(project: object | None) -> object | None:
    if project is None:
        return None
    primary_key = getattr(project, "pk", None)
    if primary_key is None:
        raise GovernanceActivationError
    return primary_key


def _prompt_evidence_matches(
    prompt: PromptVersion,
    evidence: PromptActivationEvidence,
) -> bool:
    if not isinstance(evidence, PromptActivationEvidence):
        raise GovernanceActivationError
    expected = (
        _digest(evidence.template_hash),
        _digest(evidence.output_schema_hash),
        _digest(evidence.tool_policy_hash),
        _digest(evidence.evaluation_hash),
    )
    actual = (
        prompt.template_hash,
        prompt.output_schema_hash,
        prompt.tool_policy_hash,
        prompt.evaluation_hash,
    )
    return prompt.evaluation_artifact is not None and actual == expected


def _route_evidence_matches(
    route: LLMModelRoute,
    evidence: RouteActivationEvidence,
) -> bool:
    if not isinstance(evidence, RouteActivationEvidence):
        raise GovernanceActivationError
    if type(evidence.production_smoke_passed) is not bool or not evidence.production_smoke_passed:
        return False
    expected = (
        _identifier(evidence.endpoint_alias),
        _contract_version(evidence.capability_version),
        _digest(evidence.capability_hash),
        _provider(evidence.registered_provider),
    )
    actual = (
        route.endpoint_alias,
        route.capability_version,
        route.capability_hash,
        route.provider,
    )
    return actual == expected


def activate_prompt_version(
    prompt_uid: uuid.UUID | str,
    *,
    actor: object,
    evidence: PromptActivationEvidence,
    now: datetime | None = None,
    using: str | None = None,
) -> PromptVersion:
    """Atomically replace one prompt active slot after exact evidence checks."""

    canonical_uid = _uid(prompt_uid)
    database = _database_alias(PromptVersion, using)
    activation_actor = _actor(actor, database=database)
    current = _at(now)
    try:
        identity = PromptVersion.objects.using(database).get(pk=canonical_uid)
    except PromptVersion.DoesNotExist:
        raise GovernanceActivationError from None
    if not _prompt_evidence_matches(identity, evidence):
        raise GovernanceActivationError
    with transaction.atomic(using=database):
        slot = list(
            PromptVersion.objects.using(database)
            .select_for_update()
            .filter(
                scope=identity.scope,
                project_id=identity.project_id,
                role=identity.role,
                name=identity.name,
            )
            .order_by("uid")
        )
        candidate = next((item for item in slot if item.pk == canonical_uid), None)
        if candidate is None or not _prompt_evidence_matches(candidate, evidence):
            raise GovernanceActivationError
        if candidate.status == PromptVersionStatus.ACTIVE.value:
            return candidate
        if candidate.status != PromptVersionStatus.CANDIDATE.value:
            raise GovernanceActivationError
        for prompt in slot:
            if prompt.pk == canonical_uid or prompt.status != PromptVersionStatus.ACTIVE.value:
                continue
            prompt.status = PromptVersionStatus.RETIRED.value
            prompt.retired_at = current
            prompt.save(using=database, update_fields=("status", "retired_at"))
        candidate.status = PromptVersionStatus.ACTIVE.value
        candidate.activated_by = activation_actor
        candidate.activated_at = current
        candidate.retired_at = None
        candidate.save(
            using=database,
            update_fields=("status", "activated_by", "activated_at", "retired_at"),
        )
        return candidate


def activate_model_route(
    route_uid: uuid.UUID | str,
    *,
    actor: object,
    evidence: RouteActivationEvidence,
    now: datetime | None = None,
    using: str | None = None,
) -> LLMModelRoute:
    """Atomically replace a route slot; never performs the required smoke."""

    canonical_uid = _uid(route_uid)
    database = _database_alias(LLMModelRoute, using)
    activation_actor = _actor(actor, database=database)
    current = _at(now)
    try:
        identity = (
            LLMModelRoute.objects.using(database)
            .select_related("secret_ref")
            .get(pk=canonical_uid)
        )
    except LLMModelRoute.DoesNotExist:
        raise GovernanceActivationError from None
    if not _route_evidence_matches(identity, evidence):
        raise GovernanceActivationError
    with transaction.atomic(using=database):
        slot = list(
            LLMModelRoute.objects.using(database)
            .select_for_update()
            .filter(
                scope=identity.scope,
                project_id=identity.project_id,
                role=identity.role,
            )
            .order_by("uid")
        )
        candidate = next((item for item in slot if item.pk == canonical_uid), None)
        if candidate is None or not _route_evidence_matches(candidate, evidence):
            raise GovernanceActivationError
        if candidate.status == ModelRouteStatus.ACTIVE.value:
            return candidate
        if candidate.status != ModelRouteStatus.CANDIDATE.value:
            raise GovernanceActivationError
        for route in slot:
            if route.pk == canonical_uid or route.status != ModelRouteStatus.ACTIVE.value:
                continue
            route.status = ModelRouteStatus.RETIRED.value
            route.retired_at = current
            route.save(using=database, update_fields=("status", "retired_at"))
        candidate.status = ModelRouteStatus.ACTIVE.value
        candidate.activated_by = activation_actor
        candidate.activated_at = current
        candidate.retired_at = None
        candidate.save(
            using=database,
            update_fields=("status", "activated_by", "activated_at", "retired_at"),
        )
        return candidate


def resolve_active_prompt_version(
    *,
    project: object | None,
    role: LLMRole | str,
    name: str,
    using: str | None = None,
) -> PromptVersion:
    """Resolve exact project override, then exact platform prompt."""

    database = _database_alias(PromptVersion, using)
    canonical_role = _role(role)
    canonical_name = _identifier(name)
    project_id = _project_pk(project)
    if project_id is not None:
        project_rows = list(
            PromptVersion.objects.using(database)
            .filter(
                scope="project",
                project_id=project_id,
                role=canonical_role,
                name=canonical_name,
                status=PromptVersionStatus.ACTIVE.value,
            )[:2]
        )
        if len(project_rows) == 1:
            return project_rows[0]
        if len(project_rows) > 1:
            raise GovernanceActivationError
    platform_rows = list(
        PromptVersion.objects.using(database)
        .filter(
            scope="platform",
            project_id__isnull=True,
            role=canonical_role,
            name=canonical_name,
            status=PromptVersionStatus.ACTIVE.value,
        )[:2]
    )
    if len(platform_rows) != 1:
        raise GovernanceActivationError
    return platform_rows[0]


def resolve_active_model_route(
    *,
    project: object | None,
    role: LLMRole | str,
    using: str | None = None,
) -> LLMModelRoute:
    """Resolve exact project override, then exact platform model route."""

    database = _database_alias(LLMModelRoute, using)
    canonical_role = _role(role)
    project_id = _project_pk(project)
    if project_id is not None:
        project_rows = list(
            LLMModelRoute.objects.using(database)
            .filter(
                scope="project",
                project_id=project_id,
                role=canonical_role,
                status=ModelRouteStatus.ACTIVE.value,
            )[:2]
        )
        if len(project_rows) == 1:
            return project_rows[0]
        if len(project_rows) > 1:
            raise GovernanceActivationError
    platform_rows = list(
        LLMModelRoute.objects.using(database)
        .filter(
            scope="platform",
            project_id__isnull=True,
            role=canonical_role,
            status=ModelRouteStatus.ACTIVE.value,
        )[:2]
    )
    if len(platform_rows) != 1:
        raise GovernanceActivationError
    return platform_rows[0]


__all__ = [
    "GovernanceActivationError",
    "PromptActivationEvidence",
    "RouteActivationEvidence",
    "activate_model_route",
    "activate_prompt_version",
    "resolve_active_model_route",
    "resolve_active_prompt_version",
]
