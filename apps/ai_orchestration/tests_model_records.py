"""WP-103 action 4 runtime model, immutability, and DB constraint tests."""

from __future__ import annotations

import hashlib
import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.utils import timezone

from apps.ai_orchestration.contracts import (
    ConfigurationScope,
    ContextBundleType,
    DataClassification,
    DispatchCertainty,
    InvocationKind,
    InvocationStatus,
    LLMRole,
    ModelRouteStatus,
    PromptVersionStatus,
    ProviderName,
    RetrievalTraceStatus,
    RunStatus,
    RunType,
    StageStatus,
    compute_invocation_idempotency_key,
    compute_stage_idempotency_key,
)
from apps.ai_orchestration.models import (
    AIRun,
    AIRunStage,
    AIRunTransition,
    ContextBundle,
    LLMInvocation,
    LLMModelRoute,
    PromptVersion,
    RetrievalTrace,
)
from apps.ai_orchestration.run_models import TransitionTargetKind
from apps.core.identifiers import generate_uuid7
from apps.core.models import (
    SecretProvider,
    SecretPurpose,
    SecretRef,
    SecretScope,
    SecretStatus,
)
from apps.knowledge.artifacts.manifest import (
    ArtifactManifest,
    ArtifactType,
    derive_storage_key,
)
from apps.projects.models import Project
from apps.users.models import User


def digest(label: str) -> str:
    return hashlib.sha256(label.encode('utf-8')).hexdigest()


class GovernanceRecordTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username=f'{cls.__name__.lower()}-owner')
        cls.project = Project.objects.create(name=f'{cls.__name__} Project', owner=cls.owner)
        cls.other_project = Project.objects.create(
            name=f'{cls.__name__} Other Project',
            owner=cls.owner,
        )

    def setUp(self):
        self.sequence = 0

    def next_label(self, prefix: str) -> str:
        self.sequence += 1
        return f'{prefix}_{self.sequence}'

    def artifact(
        self,
        artifact_type: ArtifactType,
        *,
        project: Project | None = None,
        label: str | None = None,
    ) -> dict[str, object]:
        project = project or self.project
        label = label or self.next_label(artifact_type.value)
        artifact_uid = generate_uuid7()
        sha256 = digest(label)
        return ArtifactManifest(
            artifact_uid=artifact_uid,
            project_uid=project.uid,
            artifact_type=artifact_type,
            storage_alias='default',
            storage_key=derive_storage_key(
                project_uid=project.uid,
                artifact_type=artifact_type,
                artifact_uid=artifact_uid,
                sha256=sha256,
            ),
            sha256=sha256,
            size_bytes=len(label.encode('utf-8')),
            content_type='application/json',
            created_at=timezone.now(),
        ).model_dump(mode='json')

    def run_values(self, **overrides) -> dict[str, object]:
        project = overrides.get('project', self.project)
        input_artifact = overrides.get(
            'input_artifact',
            self.artifact(ArtifactType.CONTEXT_BUNDLE, project=project),
        )
        values: dict[str, object] = {
            'project': project,
            'actor': self.owner,
            'run_type': RunType.TESTCASE_GENERATION.value,
            'objective': 'Generate governed test cases.',
            'workflow_name': 'testcase_generation',
            'workflow_version': 'testcase_generation/1.0',
            'workflow_hash': digest('workflow'),
            'status': RunStatus.CREATED.value,
            'input_artifact': input_artifact,
            'input_hash': input_artifact['sha256'],
            'idempotency_key': digest(self.next_label('run_idempotency')),
            'client_idempotency_key_digest': digest(
                self.next_label('client_idempotency')
            ),
        }
        values.update(overrides)
        return values

    def create_run(self, **overrides) -> AIRun:
        return AIRun.objects.create(**self.run_values(**overrides))

    def stage_values(self, **overrides) -> dict[str, object]:
        run = overrides.get('run') or self.create_run()
        stage_key = overrides.get('stage_key', self.next_label('stage'))
        values: dict[str, object] = {
            'run': run,
            'stage_key': stage_key,
            'ordinal': overrides.get('ordinal', 1),
            'definition_hash': digest(f'definition:{stage_key}'),
            'status': StageStatus.PENDING.value,
            'input_hash': digest(f'input:{stage_key}'),
            'contract_hash': digest(f'contract:{stage_key}'),
        }
        values.update(overrides)
        return values

    def create_stage(self, **overrides) -> AIRunStage:
        return AIRunStage.objects.create(**self.stage_values(**overrides))

    def trace_values(self, **overrides) -> dict[str, object]:
        stage = overrides.get('stage') or self.create_stage()
        run = overrides.get('run', stage.run)
        query_artifact = overrides.get(
            'query_artifact',
            self.artifact(ArtifactType.REPORT, project=run.project),
        )
        trace_artifact = overrides.get(
            'trace_artifact',
            self.artifact(ArtifactType.REPORT, project=run.project),
        )
        values: dict[str, object] = {
            'run': run,
            'stage': stage,
            'query_artifact': query_artifact,
            'query_hash': query_artifact['sha256'],
            'filters_hash': digest('filters'),
            'trace_artifact': trace_artifact,
            'trace_hash': trace_artifact['sha256'],
            'candidate_count': 10,
            'selected_count': 4,
            'latency_ms': 25,
            'status': RetrievalTraceStatus.SUCCEEDED.value,
        }
        values.update(overrides)
        return values

    def create_trace(self, **overrides) -> RetrievalTrace:
        return RetrievalTrace.objects.create(**self.trace_values(**overrides))

    def context_values(self, **overrides) -> dict[str, object]:
        stage = overrides.get('stage') or self.create_stage()
        run = overrides.get('run', stage.run)
        content_artifact = overrides.get(
            'content_artifact',
            self.artifact(ArtifactType.CONTEXT_BUNDLE, project=run.project),
        )
        values: dict[str, object] = {
            'run': run,
            'stage': stage,
            'retrieval_trace': overrides.get('retrieval_trace'),
            'bundle_type': ContextBundleType.DIRECT_INPUT.value,
            'objective_hash': digest('objective'),
            'snapshot_hash': digest('snapshot'),
            'content_artifact': content_artifact,
            'content_hash': content_artifact['sha256'],
            'token_count': 128,
            'data_classification': DataClassification.INTERNAL.value,
            'dlp_policy_version': 'dlp/1.0',
            'dlp_report_hash': digest('dlp-report'),
        }
        values.update(overrides)
        return values

    def create_context(self, **overrides) -> ContextBundle:
        return ContextBundle.objects.create(**self.context_values(**overrides))

    def prompt_values(self, **overrides) -> dict[str, object]:
        project = overrides.get('project', self.project)
        role = overrides.get('role', LLMRole.TESTCASE_DESIGNER.value)
        name = overrides.get('name', self.next_label('prompt'))
        semantic_version = overrides.get('semantic_version', '1.0.0')
        values: dict[str, object] = {
            'scope': ConfigurationScope.PROJECT.value,
            'project': project,
            'role': role,
            'name': name,
            'semantic_version': semantic_version,
            'template_path': f'prompts/{role}/{name}/{semantic_version}.j2',
            'template_hash': digest(f'template:{name}:{semantic_version}'),
            'output_schema_version': 'testcase/1.0',
            'output_schema_hash': digest('output-schema'),
            'tool_policy_version': 'tool-policy/1.0',
            'tool_policy_hash': digest('tool-policy'),
            'status': PromptVersionStatus.DRAFT.value,
            'created_by': self.owner,
        }
        values.update(overrides)
        return values

    def create_prompt(self, **overrides) -> PromptVersion:
        return PromptVersion.objects.create(**self.prompt_values(**overrides))

    def create_secret_ref(self, **overrides) -> SecretRef:
        project = overrides.get('project', self.project)
        scope = overrides.get('scope', SecretScope.PROJECT)
        values: dict[str, object] = {
            'scope': scope,
            'project': project,
            'name': 'LLM route reference',
            'purpose': SecretPurpose.LLM,
            'provider': SecretProvider.ENVIRONMENT,
            'locator': self.next_label('TESTHUB_WP103_ROUTE').upper(),
            'version': '',
            'status': SecretStatus.ACTIVE,
            'created_by': self.owner,
        }
        values.update(overrides)
        return SecretRef.objects.create(**values)

    def route_values(self, **overrides) -> dict[str, object]:
        project = overrides.get('project', self.project)
        role = overrides.get('role', LLMRole.TESTCASE_DESIGNER.value)
        values: dict[str, object] = {
            'scope': ConfigurationScope.PROJECT.value,
            'project': project,
            'role': role,
            'name': overrides.get('name', self.next_label('route')),
            'semantic_version': overrides.get('semantic_version', '1.0.0'),
            'provider': ProviderName.INTERNAL_GPT.value,
            'endpoint_alias': 'internal_gpt',
            'model_id': 'gpt-governed',
            'secret_ref': overrides.get('secret_ref') or self.create_secret_ref(project=project),
            'supports_structured_output': True,
            'supports_tools': False,
            'supports_vision': False,
            'supports_provider_idempotency': True,
            'supports_result_lookup': True,
            'max_context_tokens': 32768,
            'max_output_tokens': 4096,
            'default_temperature': Decimal('0.2'),
            'default_top_p': Decimal('1'),
            'max_data_classification': DataClassification.RESTRICTED.value,
            'data_residency_policy': 'cn_internal',
            'capability_version': 'capability/1.0',
            'capability_hash': digest('capability'),
            'status': ModelRouteStatus.CANDIDATE.value,
            'created_by': self.owner,
        }
        values.update(overrides)
        return values

    def create_route(self, **overrides) -> LLMModelRoute:
        return LLMModelRoute.objects.create(**self.route_values(**overrides))

    def invocation_values(self, **overrides) -> dict[str, object]:
        stage = overrides.get('stage') or self.create_stage()
        run = overrides.get('run', stage.run)
        role = overrides.get('role', LLMRole.TESTCASE_DESIGNER.value)
        prompt = overrides.get('prompt_version') or self.create_prompt(project=run.project, role=role)
        route = overrides.get('model_route') or self.create_route(project=run.project, role=role)
        request_artifact = overrides.get(
            'request_artifact',
            self.artifact(ArtifactType.CONTEXT_BUNDLE, project=run.project),
        )
        values: dict[str, object] = {
            'run': run,
            'stage': stage,
            'request_group_uid': overrides.get('request_group_uid', generate_uuid7()),
            'invocation_kind': InvocationKind.PRIMARY.value,
            'attempt': 1,
            'role': role,
            'prompt_version': prompt,
            'model_route': route,
            'context_bundle': overrides.get('context_bundle'),
            'status': InvocationStatus.PREPARED.value,
            'request_artifact': request_artifact,
            'request_hash': request_artifact['sha256'],
            'messages_hash': digest('messages'),
            'output_schema_version': 'testcase/1.0',
            'output_schema_hash': digest('output-schema'),
            'tool_policy_version': 'tool-policy/1.0',
            'tool_policy_hash': digest('tool-policy'),
            'parameter_hash': digest('parameters'),
        }
        values.update(overrides)
        return values

    def create_invocation(self, **overrides) -> LLMInvocation:
        return LLMInvocation.objects.create(**self.invocation_values(**overrides))

    def assert_db_update_rejected(self, instance: models.Model, **updates) -> None:
        raw_queryset = models.QuerySet(model=type(instance), using='default')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                raw_queryset.filter(pk=instance.pk).update(**updates)


class GovernanceRecordCreationTests(GovernanceRecordTestCase):
    def test_all_eight_models_persist_uuidv7_and_server_derived_hashes(self):
        run = self.create_run()
        stage = self.create_stage(run=run, stage_key='generate', ordinal=1)
        trace = self.create_trace(run=run, stage=stage)
        context = self.create_context(
            run=run,
            stage=stage,
            retrieval_trace=trace,
            bundle_type=ContextBundleType.RETRIEVAL.value,
        )
        prompt = self.create_prompt()
        route = self.create_route()
        invocation = self.create_invocation(
            run=run,
            stage=stage,
            context_bundle=context,
            prompt_version=prompt,
            model_route=route,
        )
        transition = AIRunTransition.objects.create(
            run=run,
            sequence=1,
            target_kind=TransitionTargetKind.RUN,
            from_status=RunStatus.CREATED.value,
            to_status=RunStatus.QUEUED.value,
            run_version_before=1,
            run_version_after=2,
            reason_code='enqueued',
            checkpoint_hash=run.checkpoint_hash,
            actor=self.owner,
        )

        records = (run, stage, transition, trace, context, prompt, route, invocation)
        self.assertTrue(all(record.uid.version == 7 for record in records))
        self.assertEqual(
            stage.idempotency_key,
            compute_stage_idempotency_key(
                run_uid=run.uid,
                stage_key=stage.stage_key,
                definition_hash=stage.definition_hash,
                input_hash=stage.input_hash,
                contract_hash=stage.contract_hash,
            ),
        )
        self.assertEqual(
            invocation.idempotency_key,
            compute_invocation_idempotency_key(
                stage_idempotency_key=stage.idempotency_key,
                request_group_uid=invocation.request_group_uid,
                invocation_kind=invocation.invocation_kind,
                attempt=invocation.attempt,
                role=invocation.role,
                prompt_version_uid=prompt.uid,
                model_route_uid=route.uid,
                context_bundle_uid_or_null=context.uid,
                messages_hash=invocation.messages_hash,
                output_schema_version=invocation.output_schema_version,
                output_schema_hash=invocation.output_schema_hash,
                tool_policy_hash=invocation.tool_policy_hash,
                parameter_hash=invocation.parameter_hash,
            ),
        )
        self.assertTrue(all(len(value) == 64 for value in (
            run.checkpoint_hash,
            trace.identity_hash,
            context.identity_hash,
            prompt.identity_hash,
            route.route_hash,
            route.identity_hash,
        )))

    def test_run_revalidates_artifact_project_type_hash_parent_and_terminal_time(self):
        wrong_project_artifact = self.artifact(
            ArtifactType.CONTEXT_BUNDLE,
            project=self.other_project,
        )
        report = self.artifact(ArtifactType.REPORT)
        parent = self.create_run()
        other_parent = self.create_run(project=self.other_project)
        cases = [
            {'input_artifact': wrong_project_artifact, 'input_hash': wrong_project_artifact['sha256']},
            {
                'input_artifact': self.artifact(ArtifactType.MODEL_RESPONSE),
                'input_hash': digest('unrelated'),
            },
            {'input_artifact': report, 'input_hash': digest('wrong-hash')},
            {'parent_run': other_parent},
            {'status': RunStatus.SUCCEEDED.value, 'completed_at': None},
            {'status': RunStatus.CREATED.value, 'completed_at': timezone.now()},
            {'parent_run': parent, 'project': self.other_project},
            {'last_error_retryable': '1'},
        ]
        for overrides in cases:
            with self.subTest(fields=tuple(sorted(overrides))):
                instance = AIRun(**self.run_values(**overrides))
                with self.assertRaises(ValidationError):
                    instance.save()

    def test_stage_lease_is_complete_processing_and_uuidv4(self):
        run = self.create_run()
        now = timezone.now()
        valid = self.create_stage(
            run=run,
            status=StageStatus.PROCESSING.value,
            lease_owner='worker-1',
            lease_token=uuid.uuid4(),
            lease_expires_at=now,
        )
        self.assertEqual(valid.lease_token.version, 4)

        invalid_cases = [
            {'status': StageStatus.PROCESSING.value},
            {'lease_owner': 'worker-1'},
            {
                'status': StageStatus.READY.value,
                'lease_owner': 'worker-1',
                'lease_token': uuid.uuid4(),
                'lease_expires_at': now,
            },
            {
                'status': StageStatus.PROCESSING.value,
                'lease_owner': 'worker-1',
                'lease_token': generate_uuid7(),
                'lease_expires_at': now,
            },
            {'attempts': 2, 'max_attempts': 1},
            {'attempts': True},
            {'last_error_retryable': '1'},
        ]
        for index, overrides in enumerate(invalid_cases, start=2):
            with self.subTest(case=index):
                instance = AIRunStage(
                    **self.stage_values(run=run, stage_key=f'invalid_{index}', ordinal=index, **overrides)
                )
                with self.assertRaises(ValidationError):
                    instance.save()

    def test_stage_success_requires_matching_artifact_and_non_success_forbids_output(self):
        run = self.create_run()
        output = self.artifact(ArtifactType.REPORT)
        stage = self.create_stage(
            run=run,
            status=StageStatus.SUCCEEDED.value,
            output_schema_version='report/1.0',
            output_artifact=output,
            output_hash=output['sha256'],
            completed_at=timezone.now(),
        )
        self.assertEqual(stage.output_hash, output['sha256'])

        invalid_cases = [
            {
                'status': StageStatus.SUCCEEDED.value,
                'output_schema_version': 'report/1.0',
                'output_artifact': output,
                'output_hash': digest('wrong'),
                'completed_at': timezone.now(),
            },
            {
                'status': StageStatus.READY.value,
                'output_schema_version': 'report/1.0',
                'output_artifact': output,
                'output_hash': output['sha256'],
            },
        ]
        for index, overrides in enumerate(invalid_cases, start=2):
            with self.subTest(case=index):
                invalid = AIRunStage(
                    **self.stage_values(run=run, stage_key=f'output_{index}', ordinal=index, **overrides)
                )
                with self.assertRaises(ValidationError):
                    invalid.save()

    def test_run_and_stage_checkpoint_identity_must_match_the_governed_records(self):
        run_uid = generate_uuid7()
        workflow_hash = digest('checkpoint-workflow')
        checkpoint = {
            'run_uid': str(run_uid),
            'workflow_hash': workflow_hash,
            'current_stage_key': 'generate',
        }
        run = self.create_run(
            uid=run_uid,
            workflow_hash=workflow_hash,
            current_stage_key='generate',
            checkpoint=checkpoint,
        )
        stage = self.create_stage(
            run=run,
            stage_key='generate',
            checkpoint=checkpoint,
        )
        self.assertEqual(run.checkpoint_hash, stage.checkpoint_hash)

        for invalid_checkpoint in (
            {**checkpoint, 'run_uid': str(generate_uuid7())},
            {**checkpoint, 'workflow_hash': digest('other-workflow')},
            {**checkpoint, 'current_stage_key': 'other_stage'},
        ):
            with self.subTest(field_values=tuple(sorted(invalid_checkpoint))):
                invalid_run = AIRun(
                    **self.run_values(
                        uid=run_uid,
                        workflow_hash=workflow_hash,
                        current_stage_key='generate',
                        checkpoint=invalid_checkpoint,
                    )
                )
                with self.assertRaises(ValidationError):
                    invalid_run.save()

    def test_transition_validates_target_stage_and_versions(self):
        run = self.create_run()
        stage = self.create_stage(run=run)
        other_stage = self.create_stage()
        values = {
            'run': run,
            'sequence': 1,
            'target_kind': TransitionTargetKind.STAGE,
            'stage': stage,
            'from_status': StageStatus.PENDING.value,
            'to_status': StageStatus.READY.value,
            'run_version_before': 1,
            'run_version_after': 2,
            'stage_version_before': 1,
            'stage_version_after': 2,
            'reason_code': 'ready',
            'checkpoint_hash': run.checkpoint_hash,
        }
        transition = AIRunTransition.objects.create(**values)
        self.assertEqual(transition.stage, stage)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AIRunTransition.objects.create(**{**values, 'uid': generate_uuid7()})
        for change in (
            {'stage': other_stage},
            {'stage_version_after': 3},
            {'run_version_after': 3},
            {'to_status': StageStatus.PENDING.value},
            {'target_kind': TransitionTargetKind.RUN, 'stage': stage},
        ):
            with self.subTest(change=tuple(change)):
                invalid = AIRunTransition(**{**values, 'uid': generate_uuid7(), **change})
                with self.assertRaises(ValidationError):
                    invalid.save()

    def test_retrieval_and_context_reject_cross_run_and_artifact_mismatch(self):
        run = self.create_run()
        stage = self.create_stage(run=run)
        other_stage = self.create_stage()
        trace = self.create_trace(run=run, stage=stage)
        cross_trace = self.create_trace()

        invalid_trace_values = self.trace_values(run=run, stage=other_stage)
        with self.assertRaises(ValidationError):
            RetrievalTrace(**invalid_trace_values).save()
        invalid_counts = self.trace_values(run=run, stage=stage, candidate_count=1, selected_count=2)
        with self.assertRaises(ValidationError):
            RetrievalTrace(**invalid_counts).save()

        wrong_artifact = self.artifact(ArtifactType.CONTEXT_BUNDLE, project=self.other_project)
        invalid_contexts = [
            self.context_values(run=run, stage=other_stage),
            self.context_values(run=run, stage=stage, retrieval_trace=cross_trace),
            self.context_values(
                run=run,
                stage=stage,
                retrieval_trace=trace,
                content_artifact=wrong_artifact,
                content_hash=wrong_artifact['sha256'],
            ),
            self.context_values(run=run, stage=stage, token_count=True),
        ]
        for values in invalid_contexts:
            with self.subTest(fields=tuple(sorted(values))):
                with self.assertRaises(ValidationError):
                    ContextBundle(**values).save()

    def test_prompt_scope_semver_path_evaluation_and_active_slot(self):
        evaluation = self.artifact(ArtifactType.REPORT)
        active = self.create_prompt(
            name='governed_prompt',
            status=PromptVersionStatus.ACTIVE.value,
            evaluation_artifact=evaluation,
            evaluation_hash=evaluation['sha256'],
            activated_at=timezone.now(),
        )
        self.assertEqual(len(active.active_slot), 64)

        invalid_cases = [
            {'scope': ConfigurationScope.PLATFORM.value, 'project': self.project},
            {'scope': ConfigurationScope.PROJECT.value, 'project': None},
            {'semantic_version': '1.0.0-01'},
            {'template_path': 'prompts/wrong/path.j2'},
            {'status': PromptVersionStatus.ACTIVE.value, 'activated_at': timezone.now()},
            {'evaluation_artifact': evaluation, 'evaluation_hash': digest('wrong')},
        ]
        for overrides in invalid_cases:
            with self.subTest(fields=tuple(sorted(overrides))):
                instance = PromptVersion(**self.prompt_values(**overrides))
                with self.assertRaises(ValidationError):
                    instance.save()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                second_evaluation = self.artifact(ArtifactType.REPORT)
                self.create_prompt(
                    name=active.name,
                    semantic_version='1.0.1',
                    status=PromptVersionStatus.ACTIVE.value,
                    evaluation_artifact=second_evaluation,
                    evaluation_hash=second_evaluation['sha256'],
                    activated_at=timezone.now(),
                )

    def test_route_enforces_secret_scope_purpose_status_and_strict_parameters(self):
        valid = self.create_route(
            input_price_microunits_per_million=100,
            output_price_microunits_per_million=200,
            currency='cny',
        )
        self.assertEqual(valid.currency, 'CNY')

        wrong_scope = self.create_secret_ref(
            scope=SecretScope.PLATFORM,
            project=None,
            locator='TESTHUB_WP103_PLATFORM_ROUTE',
        )
        wrong_purpose = self.create_secret_ref(purpose=SecretPurpose.SOURCE)
        revoked = self.create_secret_ref(status=SecretStatus.REVOKED)
        invalid_cases = [
            {'secret_ref': wrong_scope},
            {'secret_ref': wrong_purpose},
            {'secret_ref': revoked},
            {'model_id': 'https://untrusted.invalid/model'},
            {'default_temperature': True},
            {'default_top_p': Decimal('NaN')},
            {'read_timeout_seconds': Decimal('301')},
            {'max_context_tokens': True},
            {'input_price_microunits_per_million': 1, 'currency': None},
            {'currency': 'CNY'},
        ]
        for overrides in invalid_cases:
            with self.subTest(fields=tuple(sorted(overrides))):
                instance = LLMModelRoute(**self.route_values(**overrides))
                with self.assertRaises(ValidationError):
                    instance.save()

    def test_route_fallback_is_single_hop_and_not_less_capable(self):
        fallback = self.create_route(
            name='fallback',
            max_context_tokens=65536,
            max_output_tokens=8192,
            supports_structured_output=True,
            supports_tools=True,
            supports_vision=True,
            supports_provider_idempotency=True,
            supports_result_lookup=True,
            max_data_classification=DataClassification.RESTRICTED.value,
        )
        route = self.create_route(name='primary', fallback_route=fallback)
        self.assertEqual(route.fallback_route, fallback)

        insufficient = self.create_route(
            name='insufficient',
            max_context_tokens=1024,
            max_output_tokens=512,
            supports_structured_output=False,
            supports_provider_idempotency=False,
            supports_result_lookup=False,
            max_data_classification=DataClassification.INTERNAL.value,
        )
        invalid = LLMModelRoute(**self.route_values(name='invalid_fallback', fallback_route=insufficient))
        with self.assertRaises(ValidationError):
            invalid.save()

        wrong_residency = self.create_route(
            name='wrong_residency',
            max_context_tokens=65536,
            max_output_tokens=8192,
            data_residency_policy='different_region',
        )
        invalid_residency = LLMModelRoute(
            **self.route_values(name='invalid_residency', fallback_route=wrong_residency)
        )
        with self.assertRaises(ValidationError):
            invalid_residency.save()

        chained = self.create_route(name='chained', fallback_route=fallback)
        invalid_chain = LLMModelRoute(**self.route_values(name='invalid_chain', fallback_route=chained))
        with self.assertRaises(ValidationError):
            invalid_chain.save()

    def test_route_active_slot_is_unique_per_scope_project_role(self):
        first = self.create_route(
            name='active_one',
            status=ModelRouteStatus.ACTIVE.value,
            activated_at=timezone.now(),
        )
        self.assertEqual(len(first.active_slot), 64)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_route(
                    name='active_two',
                    status=ModelRouteStatus.ACTIVE.value,
                    activated_at=timezone.now(),
                )

    def test_invocation_revalidates_run_stage_role_project_context_and_classification(self):
        run = self.create_run()
        stage = self.create_stage(run=run)
        other_stage = self.create_stage()
        other_prompt = self.create_prompt(project=self.other_project)
        designer_prompt = self.create_prompt(project=run.project)
        designer_route = self.create_route(project=run.project)
        internal_route = self.create_route(
            project=run.project,
            max_data_classification=DataClassification.INTERNAL.value,
        )
        restricted_context = self.create_context(
            run=run,
            stage=stage,
            data_classification=DataClassification.RESTRICTED.value,
        )
        invalid_cases = [
            self.invocation_values(run=run, stage=other_stage),
            self.invocation_values(run=run, stage=stage, prompt_version=other_prompt),
            self.invocation_values(
                run=run,
                stage=stage,
                model_route=internal_route,
                context_bundle=restricted_context,
            ),
            self.invocation_values(
                run=run,
                stage=stage,
                role=LLMRole.QUERY_PLANNER.value,
                prompt_version=designer_prompt,
                model_route=designer_route,
            ),
        ]
        for values in invalid_cases:
            with self.subTest(stage_id=values['stage'].pk):
                with self.assertRaises(ValidationError):
                    LLMInvocation(**values).save()

    def test_invocation_provider_request_id_retains_safe_or_hashes_invalid_only(self):
        safe_value = 'request-123._/'
        safe = self.create_invocation(provider_request_id=safe_value)
        self.assertEqual(safe.provider_request_id, safe_value)
        self.assertEqual(
            safe.provider_request_id_hash,
            hashlib.sha256(safe_value.encode('ascii')).hexdigest(),
        )

        invalid_value = 'unsafe\n' + ('x' * 240)
        invalid = self.create_invocation(provider_request_id=invalid_value)
        self.assertIsNone(invalid.provider_request_id)
        self.assertEqual(
            invalid.provider_request_id_hash,
            hashlib.sha256(invalid_value.encode('utf-8')).hexdigest(),
        )
        self.assertNotIn(invalid_value, str(invalid))
        self.assertNotIn(invalid_value, repr(invalid))

    def test_invocation_success_usage_cost_and_artifact_pairs(self):
        stage = self.create_stage()
        response = self.artifact(ArtifactType.MODEL_RESPONSE, project=stage.run.project)
        parsed = self.artifact(ArtifactType.MODEL_RESPONSE, project=stage.run.project)
        succeeded = self.create_invocation(
            run=stage.run,
            stage=stage,
            status=InvocationStatus.SUCCEEDED.value,
            dispatch_certainty=DispatchCertainty.ACCEPTED.value,
            response_artifact=response,
            response_hash=response['sha256'],
            parsed_output_artifact=parsed,
            parsed_output_hash=parsed['sha256'],
            finish_reason='stop',
            input_tokens=10,
            output_tokens=5,
            total_tokens=15,
            usage_complete=True,
            cost_microunits=123,
            currency='cny',
            cost_complete=True,
            completed_at=timezone.now(),
        )
        self.assertEqual(succeeded.currency, 'CNY')

        invalid_cases = [
            {'status': InvocationStatus.SUCCEEDED.value},
            {'response_artifact': response, 'response_hash': digest('wrong')},
            {'parsed_output_hash': parsed['sha256']},
            {'usage_complete': True, 'input_tokens': 1, 'output_tokens': 1},
            {'cost_complete': True, 'cost_microunits': 1},
            {'cost_complete': False, 'cost_microunits': 1, 'currency': 'CNY'},
            {'retry_after_ms': 120001},
            {'input_tokens': True},
        ]
        for overrides in invalid_cases:
            with self.subTest(fields=tuple(sorted(overrides))):
                invalid = LLMInvocation(**self.invocation_values(**overrides))
                with self.assertRaises(ValidationError):
                    invalid.save()

    def test_schema_repair_must_link_same_run_stage_and_group(self):
        original = self.create_invocation()
        repair = self.create_invocation(
            run=original.run,
            stage=original.stage,
            prompt_version=original.prompt_version,
            model_route=original.model_route,
            request_group_uid=original.request_group_uid,
            invocation_kind=InvocationKind.SCHEMA_REPAIR.value,
            repair_of=original,
        )
        self.assertEqual(repair.repair_of, original)

        other = self.create_invocation()
        invalid_cases = [
            {'invocation_kind': InvocationKind.SCHEMA_REPAIR.value, 'repair_of': None},
            {
                'invocation_kind': InvocationKind.SCHEMA_REPAIR.value,
                'repair_of': other,
                'request_group_uid': original.request_group_uid,
            },
            {'invocation_kind': InvocationKind.PRIMARY.value, 'repair_of': original},
        ]
        for overrides in invalid_cases:
            common = {
                'run': original.run,
                'stage': original.stage,
                'prompt_version': original.prompt_version,
                'model_route': original.model_route,
                'request_group_uid': original.request_group_uid,
            }
            common.update(overrides)
            values = self.invocation_values(
                **common,
            )
            with self.subTest(kind=values['invocation_kind']):
                with self.assertRaises(ValidationError):
                    LLMInvocation(**values).save()


class GovernanceImmutabilityTests(GovernanceRecordTestCase):
    def governed_records(self):
        run = self.create_run()
        stage = self.create_stage(run=run)
        trace = self.create_trace(run=run, stage=stage)
        context = self.create_context(run=run, stage=stage, retrieval_trace=trace)
        prompt = self.create_prompt()
        route = self.create_route()
        invocation = self.create_invocation(
            run=run,
            stage=stage,
            context_bundle=context,
            prompt_version=prompt,
            model_route=route,
        )
        return [
            (run, 'objective', 'Changed but still protected objective.'),
            (run, 'client_idempotency_key_digest', digest('changed-client-idempotency')),
            (stage, 'stage_key', 'changed_stage'),
            (trace, 'latency_ms', trace.latency_ms + 1),
            (context, 'token_count', context.token_count + 1),
            (prompt, 'template_hash', digest('changed-template')),
            (route, 'model_id', 'changed-model'),
            (invocation, 'messages_hash', digest('changed-messages')),
        ]

    def test_ordinary_save_rejects_identity_changes(self):
        for record, field_name, changed_value in self.governed_records():
            with self.subTest(model=type(record).__name__, field=field_name):
                setattr(record, field_name, changed_value)
                with self.assertRaises(ValidationError):
                    record.save()
                record.refresh_from_db()

    def test_queryset_update_rejects_identity_and_active_slot_changes(self):
        for record, field_name, changed_value in self.governed_records():
            with self.subTest(model=type(record).__name__, field=field_name):
                with self.assertRaises(ValidationError):
                    type(record).objects.filter(pk=record.pk).update(**{field_name: changed_value})

        prompt = self.create_prompt()
        route = self.create_route()
        for record in (prompt, route):
            with self.subTest(model=type(record).__name__, field='active_slot'):
                with self.assertRaises(ValidationError):
                    type(record).objects.filter(pk=record.pk).update(active_slot=digest('fake-slot'))

    def test_bulk_update_rejects_identity_changes(self):
        for record, field_name, changed_value in self.governed_records():
            with self.subTest(model=type(record).__name__, field=field_name):
                setattr(record, field_name, changed_value)
                with self.assertRaises(ValidationError):
                    type(record).objects.bulk_update([record], [field_name])

    def test_server_derived_hashes_override_caller_values_before_field_validation(self):
        trace_values = self.trace_values(identity_hash='caller-value-' * 20)
        trace = RetrievalTrace.objects.create(**trace_values)
        self.assertEqual(len(trace.identity_hash), 64)

        context_values = self.context_values(identity_hash='x' * 500)
        context = ContextBundle.objects.create(**context_values)
        self.assertEqual(len(context.identity_hash), 64)

        prompt = self.create_prompt(identity_hash='x' * 500, active_slot='x' * 500)
        route = self.create_route(route_hash='x' * 500, identity_hash='x' * 500, active_slot='x' * 500)
        invocation = self.create_invocation(idempotency_key='x' * 500)
        self.assertEqual(len(prompt.identity_hash), 64)
        self.assertIsNone(prompt.active_slot)
        self.assertEqual(len(route.route_hash), 64)
        self.assertEqual(len(route.identity_hash), 64)
        self.assertIsNone(route.active_slot)
        self.assertEqual(len(invocation.idempotency_key), 64)

    def test_lifecycle_fields_remain_mutable_by_validated_ordinary_save(self):
        run = self.create_run()
        run.status = RunStatus.QUEUED.value
        run.version += 1
        run.save(update_fields=['status', 'version'])
        self.assertEqual(run.status, RunStatus.QUEUED.value)

        prompt = self.create_prompt()
        prompt.status = PromptVersionStatus.CANDIDATE.value
        prompt.save(update_fields=['status'])
        self.assertEqual(prompt.status, PromptVersionStatus.CANDIDATE.value)

        route = self.create_route()
        route.status = ModelRouteStatus.DISABLED.value
        route.save(update_fields=['status'])
        self.assertEqual(route.status, ModelRouteStatus.DISABLED.value)

    def test_route_hashes_remain_stable_after_decimal_database_round_trip(self):
        route = self.create_route()
        original_hashes = (route.route_hash, route.identity_hash)

        route.refresh_from_db()
        route.status = ModelRouteStatus.DISABLED.value
        route.save(update_fields=['status'])

        self.assertEqual((route.route_hash, route.identity_hash), original_hashes)

    def test_transition_is_append_only_for_instance_queryset_and_bulk_paths(self):
        run = self.create_run()
        transition = AIRunTransition.objects.create(
            run=run,
            sequence=1,
            target_kind=TransitionTargetKind.RUN,
            from_status=RunStatus.CREATED.value,
            to_status=RunStatus.QUEUED.value,
            run_version_before=1,
            run_version_after=2,
            reason_code='queued',
            checkpoint_hash=run.checkpoint_hash,
        )
        transition.reason_code = 'changed'
        with self.assertRaises(ValidationError):
            transition.save()
        with self.assertRaises(ValidationError):
            transition.delete()
        with self.assertRaises(ValidationError):
            AIRunTransition.objects.filter(pk=transition.pk).update(reason_code='changed')
        with self.assertRaises(ValidationError):
            AIRunTransition.objects.bulk_update([transition], ['reason_code'])
        with self.assertRaises(ValidationError):
            AIRunTransition.objects.filter(pk=transition.pk).delete()

    def test_protected_foreign_keys_prevent_governance_evidence_deletion(self):
        run = self.create_run()
        self.create_stage(run=run)
        with self.assertRaises(ProtectedError):
            run.delete()

    def test_string_representations_do_not_expose_governed_text_or_artifact_keys(self):
        objective_marker = 'WP103_OBJECTIVE_MARKER'
        run = self.create_run(objective=objective_marker)
        stage = self.create_stage(run=run)
        trace = self.create_trace(run=run, stage=stage)
        context = self.create_context(run=run, stage=stage, retrieval_trace=trace)
        records = (run, stage, trace, context)
        sensitive_markers = {
            objective_marker,
            run.input_artifact['storage_key'],
            trace.query_artifact['storage_key'],
            trace.trace_artifact['storage_key'],
            context.content_artifact['storage_key'],
        }
        for record in records:
            rendered = f'{record!s} {record!r}'
            with self.subTest(model=type(record).__name__):
                for marker in sensitive_markers:
                    self.assertNotIn(marker, rendered)


class GovernanceDatabaseConstraintTests(GovernanceRecordTestCase):
    def test_run_constraints_reject_invalid_status_completion_requeue_and_duplicate_key(self):
        run = self.create_run()
        self.assert_db_update_rejected(run, status='unsupported')
        self.assert_db_update_rejected(
            run,
            status=RunStatus.SUCCEEDED.value,
            completed_at=None,
        )
        self.assert_db_update_rejected(
            run,
            requeue_count=0,
            last_requeued_at=timezone.now(),
        )
        self.assert_db_update_rejected(
            run,
            client_idempotency_key_digest='A' * 64,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_run(idempotency_key=run.idempotency_key)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_run(
                    client_idempotency_key_digest=run.client_idempotency_key_digest
                )

    def test_stage_constraints_reject_duplicate_identity_lease_and_output_bypass(self):
        run = self.create_run()
        stage = self.create_stage(run=run, stage_key='only', ordinal=1)
        self.assert_db_update_rejected(stage, status='unsupported')
        self.assert_db_update_rejected(
            stage,
            status=StageStatus.PROCESSING.value,
            lease_owner=None,
            lease_token=None,
            lease_expires_at=None,
        )
        self.assert_db_update_rejected(
            stage,
            status=StageStatus.READY.value,
            lease_owner='worker',
            lease_token=uuid.uuid4(),
            lease_expires_at=timezone.now(),
        )
        self.assert_db_update_rejected(
            stage,
            status=StageStatus.SUCCEEDED.value,
            completed_at=timezone.now(),
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                raw_queryset = models.QuerySet(model=AIRunStage, using='default')
                raw_queryset.filter(pk=stage.pk).update(idempotency_key='A' * 64)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AIRunStage.objects.create(
                    run=run,
                    stage_key=stage.stage_key,
                    ordinal=2,
                    definition_hash=stage.definition_hash,
                    input_hash=stage.input_hash,
                    contract_hash=stage.contract_hash,
                )

    def test_context_and_retrieval_constraints_reject_counts_closed_values_and_hashes(self):
        trace = self.create_trace()
        context = self.create_context(run=trace.run, stage=trace.stage, retrieval_trace=trace)
        self.assert_db_update_rejected(trace, selected_count=trace.candidate_count + 1)
        self.assert_db_update_rejected(trace, status='unsupported')
        self.assert_db_update_rejected(context, data_classification='public')
        self.assert_db_update_rejected(context, dlp_report_hash='A' * 64)

    def test_context_retrieval_prompt_and_route_identity_hashes_are_unique(self):
        run = self.create_run()
        stage = self.create_stage(run=run)
        trace_values = self.trace_values(run=run, stage=stage)
        trace = RetrievalTrace.objects.create(**trace_values)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                RetrievalTrace.objects.create(**trace_values)

        context_values = self.context_values(run=run, stage=stage, retrieval_trace=trace)
        ContextBundle.objects.create(**context_values)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ContextBundle.objects.create(**context_values)

        prompt_values = self.prompt_values(name='unique_prompt')
        PromptVersion.objects.create(**prompt_values)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PromptVersion.objects.create(**prompt_values)

        route_values = self.route_values(name='unique_route')
        LLMModelRoute.objects.create(**route_values)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                LLMModelRoute.objects.create(**route_values)

    def test_prompt_and_route_constraints_reject_scope_slot_parameter_and_price_bypass(self):
        prompt = self.create_prompt()
        route = self.create_route()
        self.assert_db_update_rejected(prompt, project_id=None)
        self.assert_db_update_rejected(prompt, semantic_version='1.0.0-01')
        self.assert_db_update_rejected(
            prompt,
            status=PromptVersionStatus.ACTIVE.value,
            active_slot=None,
        )
        self.assert_db_update_rejected(route, max_data_classification='public')
        self.assert_db_update_rejected(route, default_temperature=Decimal('2.001'))
        self.assert_db_update_rejected(
            route,
            input_price_microunits_per_million=1,
            currency=None,
        )

    def test_invocation_constraints_reject_group_repair_result_usage_cost_and_closed_values(self):
        invocation = self.create_invocation()
        self.assert_db_update_rejected(invocation, invocation_kind='unsupported')
        self.assert_db_update_rejected(invocation, finish_reason='unsupported')
        self.assert_db_update_rejected(invocation, last_error_code='unsupported')
        self.assert_db_update_rejected(
            invocation,
            response_artifact={'bounded': True},
            response_hash=None,
        )
        self.assert_db_update_rejected(
            invocation,
            provider_request_id='safe-id',
            provider_request_id_hash=None,
        )
        self.assert_db_update_rejected(
            invocation,
            usage_complete=True,
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
        )
        self.assert_db_update_rejected(
            invocation,
            cost_complete=False,
            cost_microunits=1,
            currency='CNY',
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_invocation(
                    stage=invocation.stage,
                    run=invocation.run,
                    prompt_version=invocation.prompt_version,
                    model_route=invocation.model_route,
                    request_group_uid=invocation.request_group_uid,
                    invocation_kind=invocation.invocation_kind,
                    attempt=invocation.attempt,
                )
