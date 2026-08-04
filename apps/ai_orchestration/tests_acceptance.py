"""WP-103 action 10 activation, rollback, and real-MySQL acceptance tests."""

from __future__ import annotations

import hashlib
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.db import close_old_connections, connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.ai_orchestration.activation import (
    GovernanceActivationError,
    PromptActivationEvidence,
    RouteActivationEvidence,
    activate_model_route,
    activate_prompt_version,
    resolve_active_model_route,
    resolve_active_prompt_version,
)
from apps.ai_orchestration.contracts import (
    ConfigurationScope,
    DataClassification,
    LLMRole,
    ModelRouteStatus,
    PromptVersionStatus,
    ProviderName,
    RunType,
    StageStatus,
)
from apps.ai_orchestration.gateway import build_provider_registry
from apps.ai_orchestration.legacy_facade import (
    LegacyFacadeError,
    dify_v2_enabled,
    ensure_legacy_direct_allowed,
    gateway_v2_enabled,
)
from apps.ai_orchestration.models import (
    AIRunStage,
    AIRunTransition,
    LLMModelRoute,
    PromptVersion,
)
from apps.ai_orchestration.state_machine import (
    RunVersionConflictError,
    StageLeaseRejectedError,
    StageVersionConflictError,
    WorkflowLeaseConfig,
    WorkflowTransitionError,
    claim_stage,
    create_workflow_run,
    enqueue_run,
    heartbeat_stage,
    make_stage_ready,
    reap_expired_stage_leases,
)
from apps.ai_orchestration.workflows.registry import (
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStageDefinition,
)
from apps.core.identifiers import generate_uuid7
from apps.core.models import (
    SecretProvider,
    SecretPurpose,
    SecretRef,
    SecretScope,
    SecretStatus,
)
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType, derive_storage_key
from apps.projects.models import Project
from apps.users.models import User


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class GovernanceAcceptanceFactory:
    def set_up_governance(self) -> None:
        self.sequence = 0
        self.owner = User.objects.create_user(username=f"{type(self).__name__.lower()}-owner")
        self.project = Project.objects.create(name="WP-103 action 10", owner=self.owner)
        self.other_project = Project.objects.create(name="WP-103 action 10 other", owner=self.owner)

    def next_label(self, prefix: str) -> str:
        self.sequence += 1
        return f"{prefix}_{self.sequence}"

    def artifact(
        self,
        artifact_type: ArtifactType,
        label: str,
        *,
        project: Project | None = None,
    ) -> dict[str, object]:
        project = project or self.project
        artifact_uid = generate_uuid7()
        content_hash = digest(label)
        return ArtifactManifest(
            artifact_uid=artifact_uid,
            project_uid=project.uid,
            artifact_type=artifact_type,
            storage_alias="default",
            storage_key=derive_storage_key(
                project_uid=project.uid,
                artifact_type=artifact_type,
                artifact_uid=artifact_uid,
                sha256=content_hash,
            ),
            sha256=content_hash,
            size_bytes=len(label.encode("utf-8")),
            content_type="application/json",
            created_at=timezone.now(),
        ).model_dump(mode="json")

    def create_prompt(
        self,
        *,
        scope: ConfigurationScope = ConfigurationScope.PROJECT,
        project: Project | None = None,
        name: str = "governed_prompt",
        semantic_version: str = "1.0.0",
    ) -> PromptVersion:
        if scope == ConfigurationScope.PROJECT:
            project = project or self.project
        else:
            project = None
        role = LLMRole.TESTCASE_DESIGNER.value
        evaluation = self.artifact(
            ArtifactType.REPORT,
            self.next_label("prompt_evaluation"),
        )
        return PromptVersion.objects.create(
            scope=scope.value,
            project=project,
            role=role,
            name=name,
            semantic_version=semantic_version,
            template_path=f"prompts/{role}/{name}/{semantic_version}.j2",
            template_hash=digest(f"template:{name}:{semantic_version}"),
            output_schema_version="testcase/1.0",
            output_schema_hash=digest("output-schema"),
            tool_policy_version="tool-policy/1.0",
            tool_policy_hash=digest("tool-policy"),
            status=PromptVersionStatus.CANDIDATE.value,
            evaluation_artifact=evaluation,
            evaluation_hash=evaluation["sha256"],
            created_by=self.owner,
        )

    def prompt_evidence(self, prompt: PromptVersion) -> PromptActivationEvidence:
        return PromptActivationEvidence(
            template_hash=prompt.template_hash,
            output_schema_hash=prompt.output_schema_hash,
            tool_policy_hash=prompt.tool_policy_hash,
            evaluation_hash=prompt.evaluation_hash,
        )

    def create_secret_ref(
        self,
        *,
        scope: ConfigurationScope,
        project: Project | None,
    ) -> SecretRef:
        return SecretRef.objects.create(
            scope=(SecretScope.PROJECT if scope == ConfigurationScope.PROJECT else SecretScope.PLATFORM),
            project=project,
            name="WP-103 action 10 route reference",
            purpose=SecretPurpose.LLM,
            provider=SecretProvider.ENVIRONMENT,
            locator=self.next_label("TESTHUB_WP103_ACCEPTANCE_ROUTE").upper(),
            version="",
            status=SecretStatus.ACTIVE,
            created_by=self.owner,
        )

    def create_route(
        self,
        *,
        scope: ConfigurationScope = ConfigurationScope.PROJECT,
        project: Project | None = None,
        name: str | None = None,
        semantic_version: str = "1.0.0",
    ) -> LLMModelRoute:
        if scope == ConfigurationScope.PROJECT:
            project = project or self.project
        else:
            project = None
        return LLMModelRoute.objects.create(
            scope=scope.value,
            project=project,
            role=LLMRole.TESTCASE_DESIGNER.value,
            name=name or self.next_label("route"),
            semantic_version=semantic_version,
            provider=ProviderName.INTERNAL_GPT.value,
            endpoint_alias="internal_gpt",
            model_id="gpt-governed",
            secret_ref=self.create_secret_ref(scope=scope, project=project),
            supports_structured_output=True,
            supports_tools=False,
            supports_vision=False,
            supports_provider_idempotency=True,
            supports_result_lookup=True,
            max_context_tokens=32768,
            max_output_tokens=4096,
            default_temperature=Decimal("0.2"),
            default_top_p=Decimal("1"),
            max_data_classification=DataClassification.RESTRICTED.value,
            data_residency_policy="cn_internal",
            capability_version="capability/1.0",
            capability_hash=digest("capability"),
            status=ModelRouteStatus.CANDIDATE.value,
            created_by=self.owner,
        )

    def route_evidence(
        self,
        route: LLMModelRoute,
        *,
        smoke_passed: bool = True,
    ) -> RouteActivationEvidence:
        return RouteActivationEvidence(
            endpoint_alias=route.endpoint_alias,
            capability_version=route.capability_version,
            capability_hash=route.capability_hash,
            registered_provider=ProviderName.INTERNAL_GPT,
            production_smoke_passed=smoke_passed,
        )

    def workflow_registry(self) -> WorkflowRegistry:
        registry = WorkflowRegistry()
        registry.register(
            WorkflowDefinition(
                workflow_name="acceptance_workflow",
                workflow_version="acceptance_workflow/1.0",
                run_type=RunType.TESTCASE_GENERATION,
                stages=(WorkflowStageDefinition("validate", 1),),
            )
        )
        return registry

    def create_enqueued_workflow(self, registry: WorkflowRegistry):
        creation = create_workflow_run(
            registry=registry,
            project=self.project,
            run_type=RunType.TESTCASE_GENERATION,
            workflow_name="acceptance_workflow",
            workflow_version="acceptance_workflow/1.0",
            objective="Verify transactional acceptance behavior.",
            input_artifact=self.artifact(ArtifactType.CONTEXT_BUNDLE, "workflow-input"),
            client_idempotency_key=self.next_label("acceptance-client-key"),
        )
        run = enqueue_run(
            registry=registry,
            run_uid=creation.run.uid,
            expected_run_version=creation.run.version,
            now=datetime(2026, 7, 22, 1, 0, tzinfo=datetime_timezone.utc),
        )
        return run, AIRunStage.objects.get(run=run, ordinal=1)


class PromptRouteActivationAcceptanceTests(GovernanceAcceptanceFactory, TransactionTestCase):
    def setUp(self):
        self.set_up_governance()

    def test_prompt_activation_retires_old_and_resolves_project_then_platform(self):
        platform = self.create_prompt(scope=ConfigurationScope.PLATFORM)
        project_first = self.create_prompt(semantic_version="1.0.0")
        project_second = self.create_prompt(semantic_version="2.0.0")

        with patch("socket.getaddrinfo") as getaddrinfo, patch("socket.create_connection") as connect:
            activate_prompt_version(platform.uid, actor=self.owner, evidence=self.prompt_evidence(platform))
            activate_prompt_version(
                project_first.uid,
                actor=self.owner,
                evidence=self.prompt_evidence(project_first),
            )
            activate_prompt_version(
                project_second.uid,
                actor=self.owner,
                evidence=self.prompt_evidence(project_second),
            )
        getaddrinfo.assert_not_called()
        connect.assert_not_called()

        project_first.refresh_from_db()
        project_second.refresh_from_db()
        self.assertEqual(project_first.status, PromptVersionStatus.RETIRED.value)
        self.assertEqual(project_second.status, PromptVersionStatus.ACTIVE.value)
        self.assertEqual(
            resolve_active_prompt_version(
                project=self.project,
                role=LLMRole.TESTCASE_DESIGNER,
                name="governed_prompt",
            ).uid,
            project_second.uid,
        )
        self.assertEqual(
            resolve_active_prompt_version(
                project=self.other_project,
                role=LLMRole.TESTCASE_DESIGNER,
                name="governed_prompt",
            ).uid,
            platform.uid,
        )
        self.assertEqual(PromptVersion.objects.filter(status="active").count(), 2)

    def test_prompt_activation_rejects_mismatch_with_fixed_input_free_error(self):
        prompt = self.create_prompt()
        evidence = self.prompt_evidence(prompt)
        invalid = PromptActivationEvidence(
            template_hash=digest("wrong-template"),
            output_schema_hash=evidence.output_schema_hash,
            tool_policy_hash=evidence.tool_policy_hash,
            evaluation_hash=evidence.evaluation_hash,
        )
        with self.assertRaises(GovernanceActivationError) as raised:
            activate_prompt_version(prompt.uid, actor=self.owner, evidence=invalid)
        prompt.refresh_from_db()
        self.assertEqual(str(raised.exception), "configuration_invalid")
        self.assertNotIn(str(prompt.uid), repr(raised.exception))
        self.assertEqual(prompt.status, PromptVersionStatus.CANDIDATE.value)

    def test_route_activation_requires_explicit_smoke_and_resolves_override(self):
        platform = self.create_route(scope=ConfigurationScope.PLATFORM)
        project_route = self.create_route()
        with self.assertRaises(GovernanceActivationError):
            activate_model_route(
                project_route.uid,
                actor=self.owner,
                evidence=self.route_evidence(project_route, smoke_passed=False),
            )
        project_route.refresh_from_db()
        self.assertEqual(project_route.status, ModelRouteStatus.CANDIDATE.value)

        with patch("socket.getaddrinfo") as getaddrinfo, patch("socket.create_connection") as connect:
            activate_model_route(platform.uid, actor=self.owner, evidence=self.route_evidence(platform))
            activate_model_route(
                project_route.uid,
                actor=self.owner,
                evidence=self.route_evidence(project_route),
            )
        getaddrinfo.assert_not_called()
        connect.assert_not_called()
        self.assertEqual(
            resolve_active_model_route(
                project=self.project,
                role=LLMRole.TESTCASE_DESIGNER,
            ).uid,
            project_route.uid,
        )
        self.assertEqual(
            resolve_active_model_route(
                project=self.other_project,
                role=LLMRole.TESTCASE_DESIGNER,
            ).uid,
            platform.uid,
        )

    def test_resolution_missing_unknown_or_unpersisted_scope_fails_closed(self):
        with self.assertRaises(GovernanceActivationError):
            resolve_active_prompt_version(
                project=self.project,
                role="unknown-role",
                name="governed_prompt",
            )
        with self.assertRaises(GovernanceActivationError):
            resolve_active_model_route(
                project=SimpleNamespace(pk=None),
                role=LLMRole.TESTCASE_DESIGNER,
            )
        with self.assertRaises(GovernanceActivationError):
            resolve_active_model_route(
                project=self.project,
                role=LLMRole.TESTCASE_DESIGNER,
            )


class RolloutRollbackGateAcceptanceTests(SimpleTestCase):
    def test_production_seams_and_provider_registry_are_inert_by_default(self):
        root_flags = dict(settings.AI_PLATFORM_FEATURE_FLAGS)
        root_flags["ai_orchestration"] = False
        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS=root_flags,
            AI_WORKFLOW_V2=False,
            AI_WORKFLOW_V2_CALLERS=frozenset(),
        ):
            self.assertEqual(dict(build_provider_registry()), {})
            self.assertFalse(gateway_v2_enabled("requirement_generation"))
            self.assertFalse(dify_v2_enabled())
            self.assertIsNone(getattr(settings, "AI_WORKFLOW_GATEWAY_FACADE", None))
            self.assertIsNone(getattr(settings, "AI_WORKFLOW_DIFY_FACADE", None))

    def test_pre_deletion_rollback_removes_caller_without_touching_legacy_data(self):
        enabled = SimpleNamespace(
            AI_PLATFORM_FEATURE_FLAGS={"ai_orchestration": True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset(("requirement_generation",)),
        )
        rolled_back = SimpleNamespace(
            AI_PLATFORM_FEATURE_FLAGS={"ai_orchestration": True},
            AI_WORKFLOW_V2=False,
            AI_WORKFLOW_V2_CALLERS=frozenset(),
        )
        with self.assertRaises(LegacyFacadeError):
            ensure_legacy_direct_allowed("requirement_generation", enabled)
        self.assertIsNone(ensure_legacy_direct_allowed("requirement_generation", rolled_back))


@unittest.skipUnless(connection.vendor == "mysql", "requires the real MySQL test database")
class MySQLConcurrencyAcceptanceTests(GovernanceAcceptanceFactory, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.set_up_governance()
        self.now = datetime(2026, 7, 22, 1, 30, tzinfo=datetime_timezone.utc)

    def run_concurrently(self, first, second):
        barrier = threading.Barrier(2)

        def invoke(callback):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return callback()
            except Exception as exc:  # Returned for exact assertion in the owner thread.
                return exc
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = (executor.submit(invoke, first), executor.submit(invoke, second))
            return tuple(future.result(timeout=30) for future in futures)

    def test_two_worker_claim_has_one_winner_and_contiguous_append_only_sequence(self):
        self.assertTrue(connection.features.has_select_for_update)
        registry = self.workflow_registry()
        run, stage = self.create_enqueued_workflow(registry)

        def claim(worker_id):
            return claim_stage(
                registry=registry,
                run_uid=run.uid,
                stage_uid=stage.uid,
                expected_run_version=run.version,
                expected_stage_version=stage.version,
                worker_id=worker_id,
                now=self.now,
            )

        results = self.run_concurrently(lambda: claim("mysql-worker-a"), lambda: claim("mysql-worker-b"))
        winners = [result for result in results if not isinstance(result, Exception)]
        losers = [result for result in results if isinstance(result, Exception)]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(losers), 1)
        self.assertIsInstance(
            losers[0],
            (RunVersionConflictError, StageVersionConflictError, WorkflowTransitionError),
        )
        stage.refresh_from_db()
        self.assertEqual(stage.status, StageStatus.PROCESSING.value)
        self.assertEqual(stage.attempts, 1)
        sequences = list(
            AIRunTransition.objects.filter(run=run).order_by("sequence").values_list("sequence", flat=True)
        )
        self.assertEqual(sequences, list(range(1, len(sequences) + 1)))

    def test_active_slot_races_leave_exactly_one_prompt_and_route_active(self):
        prompts = (
            self.create_prompt(semantic_version="1.0.0"),
            self.create_prompt(semantic_version="2.0.0"),
        )
        prompt_results = self.run_concurrently(
            lambda: activate_prompt_version(
                prompts[0].uid,
                actor=self.owner,
                evidence=self.prompt_evidence(prompts[0]),
            ),
            lambda: activate_prompt_version(
                prompts[1].uid,
                actor=self.owner,
                evidence=self.prompt_evidence(prompts[1]),
            ),
        )
        self.assertTrue(all(not isinstance(result, Exception) for result in prompt_results))
        self.assertEqual(
            PromptVersion.objects.filter(
                project=self.project,
                role=LLMRole.TESTCASE_DESIGNER.value,
                name="governed_prompt",
                status=PromptVersionStatus.ACTIVE.value,
            ).count(),
            1,
        )

        routes = (self.create_route(), self.create_route())
        route_results = self.run_concurrently(
            lambda: activate_model_route(
                routes[0].uid,
                actor=self.owner,
                evidence=self.route_evidence(routes[0]),
            ),
            lambda: activate_model_route(
                routes[1].uid,
                actor=self.owner,
                evidence=self.route_evidence(routes[1]),
            ),
        )
        self.assertTrue(all(not isinstance(result, Exception) for result in route_results))
        self.assertEqual(
            LLMModelRoute.objects.filter(
                project=self.project,
                role=LLMRole.TESTCASE_DESIGNER.value,
                status=ModelRouteStatus.ACTIVE.value,
            ).count(),
            1,
        )

    def test_expired_lease_rejects_stale_worker_after_mysql_reclaim(self):
        registry = self.workflow_registry()
        run, stage = self.create_enqueued_workflow(registry)
        first = claim_stage(
            registry=registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id="mysql-stale-worker",
            config=WorkflowLeaseConfig(lease_seconds=5),
            now=self.now,
        )
        reap_expired_stage_leases(
            registry=registry,
            config=WorkflowLeaseConfig(lease_seconds=5),
            now=self.now + timedelta(seconds=6),
        )
        stage.refresh_from_db()
        run.refresh_from_db()
        stage = make_stage_ready(
            registry=registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            now=self.now + timedelta(seconds=6),
        )
        run.refresh_from_db()
        second = claim_stage(
            registry=registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id="mysql-current-worker",
            config=WorkflowLeaseConfig(lease_seconds=5),
            now=self.now + timedelta(seconds=6),
        )
        before_version = second.stage_version
        with self.assertRaises(StageLeaseRejectedError):
            heartbeat_stage(
                run_uid=second.run_uid,
                stage_uid=second.stage_uid,
                expected_run_version=second.run_version,
                expected_stage_version=second.stage_version,
                worker_id="mysql-stale-worker",
                lease_token=first.lease_token,
                config=WorkflowLeaseConfig(lease_seconds=5),
                now=self.now + timedelta(seconds=7),
            )
        stage.refresh_from_db()
        self.assertEqual(stage.version, before_version)
        self.assertEqual(stage.lease_token, second.lease_token)

