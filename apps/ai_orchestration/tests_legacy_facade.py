"""WP-103 action 9 legacy facade, caller, serializer, and no-network tests."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.ai_orchestration.contracts import (
    AIErrorCode,
    ConfigurationScope,
    DataClassification,
    LLMRole,
    LegacyCallerID,
    ModelRouteStatus,
    ProviderName,
)
from apps.ai_orchestration.legacy_facade import (
    LegacyFacadeError,
    LegacyFacadeResult,
    dispatch_dify,
    dispatch_gateway_caller,
    safe_error_payload,
    sanitize_api_context,
    sanitize_url_for_ai,
)
from apps.ai_orchestration.llm_models import LLMInvocation, LLMModelRoute
from apps.api_testing.models import AIServiceConfig
from apps.api_testing.serializers import AIServiceConfigSerializer
from apps.api_testing.views import AIServiceConfigViewSet
from apps.assistant.models import DifyConfig
from apps.assistant.serializers import DifyConfigSerializer
from apps.assistant.views_config import DifyConfigViewSet
from apps.core.identifiers import generate_uuid7
from apps.core.models import (
    SecretProvider,
    SecretPurpose,
    SecretRef,
    SecretScope,
    SecretStatus,
)
from apps.projects.models import Project
from apps.requirement_analysis.models import AIModelConfig, PromptConfig, TestCaseGenerationTask
from apps.requirement_analysis.serializers import AIModelConfigSerializer
from apps.requirement_analysis.views import TestCaseGenerationTaskViewSet
from apps.ui_automation.ai_case_generator import (
    call_openai_compatible_model,
    generate_ui_test_case_manifest,
    optimize_skill_with_ai,
)
from apps.users.models import User


def digest(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def enabled_settings(*callers, gateway_facade=None, dify_facade=None):
    return SimpleNamespace(
        AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
        AI_WORKFLOW_V2=True,
        AI_WORKFLOW_V2_CALLERS=frozenset(
            caller.value if isinstance(caller, LegacyCallerID) else caller
            for caller in callers
        ),
        AI_LEGACY_GATEWAY_FACADE=gateway_facade,
        AI_DIFY_SAFE_FACADE=dify_facade,
    )


class RecordingFacade:
    def __init__(self, result=None, error=None):
        self.result = result or LegacyFacadeResult(
            run_uid=generate_uuid7(),
            invocation_uid=generate_uuid7(),
            trace_uid=generate_uuid7(),
            output={'accepted': True},
            status='success',
            code='completed',
        )
        self.error = error
        self.requests = []

    def invoke(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return self.result


class LegacyFacadeTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='wp103-action9-owner')
        cls.outsider = User.objects.create_user(username='wp103-action9-outsider')
        cls.project = Project.objects.create(name='WP-103 Action 9', owner=cls.owner)

    def setUp(self):
        self.sequence = 0

    def label(self, prefix):
        self.sequence += 1
        return f'{prefix}_{self.sequence}'

    def secret(self, *, purpose=SecretPurpose.LLM):
        return SecretRef.objects.create(
            scope=SecretScope.PROJECT,
            project=self.project,
            name='Action 9 reference',
            purpose=purpose,
            provider=SecretProvider.ENVIRONMENT,
            locator=self.label('TESTHUB_ACTION9_REFERENCE').upper(),
            version='',
            status=SecretStatus.ACTIVE,
            created_by=self.owner,
        )

    def route(self, role, secret_ref):
        return LLMModelRoute.objects.create(
            scope=ConfigurationScope.PROJECT.value,
            project=self.project,
            role=role,
            name=self.label('action9_route'),
            semantic_version='1.0.0',
            provider=ProviderName.INTERNAL_GPT.value,
            endpoint_alias='internal_gpt',
            model_id='governed-model',
            secret_ref=secret_ref,
            supports_structured_output=True,
            supports_tools=False,
            supports_vision=False,
            supports_provider_idempotency=True,
            supports_result_lookup=False,
            max_context_tokens=32768,
            max_output_tokens=4096,
            default_temperature=Decimal('0.2'),
            default_top_p=Decimal('1'),
            max_data_classification=DataClassification.RESTRICTED.value,
            data_residency_policy='cn_internal',
            capability_version='capability/1.0',
            capability_hash=digest(self.label('capability')),
            status=ModelRouteStatus.ACTIVE.value,
            activated_at=timezone.now(),
            created_by=self.owner,
        )

    def requirement_config(self, role='writer'):
        role_map = {
            'writer': LLMRole.TESTCASE_DESIGNER,
            'reviewer': LLMRole.TESTCASE_REVIEWER,
            'browser_use_text': LLMRole.BROWSER_AGENT_TEXT,
        }
        secret_ref = self.secret()
        route = self.route(role_map[role].value, secret_ref)
        return AIModelConfig.objects.create(
            name=self.label('requirement_config'),
            model_type='other',
            role=role,
            api_key='synthetic-fixture-only',
            base_url='https://legacy.invalid',
            model_name='legacy-model',
            project=self.project,
            secret_ref=secret_ref,
            model_route=route,
            created_by=self.owner,
        )

    def api_config(self, role):
        role_map = {
            'doc_extractor': LLMRole.API_DOCUMENT_EXTRACTOR,
            'naming': LLMRole.API_NAMING,
            'mock_data': LLMRole.API_MOCK_DATA,
            'description': LLMRole.API_DESCRIPTION,
        }
        secret_ref = self.secret()
        route = self.route(role_map[role].value, secret_ref)
        return AIServiceConfig.objects.create(
            name=self.label('api_config'),
            service_type='other',
            role=role,
            api_key='synthetic-fixture-only',
            base_url='https://legacy.invalid',
            model_name='legacy-model',
            project=self.project,
            secret_ref=secret_ref,
            model_route=route,
            created_by=self.owner,
        )


class LegacyGatewayFacadeTests(LegacyFacadeTestBase):
    def test_disabled_caller_returns_legacy_without_touching_facade(self):
        facade = RecordingFacade()
        dispatch = dispatch_gateway_caller(
            caller=LegacyCallerID.REQUIREMENT_GENERATION,
            operation='generate',
            config=object(),
            actor=self.owner,
            payload={'value': 'safe'},
            expected_project_uid=self.project.uid,
            facade=facade,
            settings_obj=SimpleNamespace(
                AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': False},
                AI_WORKFLOW_V2=False,
                AI_WORKFLOW_V2_CALLERS=frozenset(),
            ),
        )
        self.assertTrue(dispatch.use_legacy)
        self.assertEqual(facade.requests, [])

    def test_exact_requirement_and_api_role_mapping(self):
        writer = self.requirement_config('writer')
        reviewer = self.requirement_config('reviewer')
        cases = (
            (LegacyCallerID.REQUIREMENT_GENERATION, writer, LLMRole.TESTCASE_DESIGNER),
            (LegacyCallerID.REQUIREMENT_GENERATION, reviewer, LLMRole.TESTCASE_REVIEWER),
            (LegacyCallerID.UI_CASE_GENERATION, writer, LLMRole.TESTCASE_DESIGNER),
            (LegacyCallerID.UI_SKILL_OPTIMIZATION, writer, LLMRole.TESTCASE_DESIGNER),
            (LegacyCallerID.API_DOCUMENT_EXTRACTOR, self.api_config('doc_extractor'), LLMRole.API_DOCUMENT_EXTRACTOR),
            (LegacyCallerID.API_NAMING, self.api_config('naming'), LLMRole.API_NAMING),
            (LegacyCallerID.API_MOCK_DATA, self.api_config('mock_data'), LLMRole.API_MOCK_DATA),
            (LegacyCallerID.API_DESCRIPTION, self.api_config('description'), LLMRole.API_DESCRIPTION),
        )
        for caller, config, expected_role in cases:
            facade = RecordingFacade()
            with self.subTest(caller=caller.value, role=config.role):
                dispatch = dispatch_gateway_caller(
                    caller=caller,
                    operation='generate',
                    config=config,
                    actor=self.owner,
                    payload={'value': 'safe'},
                    expected_project_uid=self.project.uid,
                    facade=facade,
                    settings_obj=enabled_settings(caller),
                )
                self.assertFalse(dispatch.use_legacy)
                self.assertEqual(facade.requests[0].role, expected_role)
                self.assertEqual(facade.requests[0].project, self.project)
                self.assertIsNone(facade.requests[0].run_actor)

    def test_enabled_caller_never_loads_deferred_legacy_fields(self):
        config = self.requirement_config('writer')
        deferred = AIModelConfig.objects.defer('api_key', 'base_url', 'model_name').get(pk=config.pk)
        facade = RecordingFacade()
        dispatch_gateway_caller(
            caller=LegacyCallerID.REQUIREMENT_GENERATION,
            operation='generate',
            config=deferred,
            actor=self.owner,
            payload={'value': 'safe'},
            expected_project_uid=self.project.uid,
            facade=facade,
            settings_obj=enabled_settings(LegacyCallerID.REQUIREMENT_GENERATION),
        )
        self.assertEqual(
            deferred.get_deferred_fields(),
            {'api_key', 'base_url', 'model_name'},
        )

    def test_browser_production_caller_is_hard_disabled(self):
        config = self.requirement_config('browser_use_text')
        facade = RecordingFacade()
        with self.assertRaises(LegacyFacadeError) as raised:
            dispatch_gateway_caller(
                caller=LegacyCallerID.BROWSER_AGENT_TEXT,
                operation='chat',
                config=config,
                actor=self.owner,
                payload={'value': 'safe'},
                expected_project_uid=self.project.uid,
                facade=facade,
                settings_obj=enabled_settings(LegacyCallerID.BROWSER_AGENT_TEXT),
            )
        self.assertEqual(raised.exception.code, AIErrorCode.CONFIGURATION_INVALID)
        self.assertEqual(facade.requests, [])

    def test_missing_binding_permission_and_facade_failure_never_fallback(self):
        unbound = AIModelConfig.objects.create(
            name='unbound', model_type='other', role='writer', api_key='',
            base_url='https://legacy.invalid', model_name='legacy-model', created_by=self.owner,
        )
        settings_obj = enabled_settings(LegacyCallerID.REQUIREMENT_GENERATION)
        with self.assertRaises(LegacyFacadeError) as missing:
            dispatch_gateway_caller(
                caller=LegacyCallerID.REQUIREMENT_GENERATION,
                operation='generate', config=unbound, actor=self.owner,
                payload={}, expected_project_uid=self.project.uid, settings_obj=settings_obj,
            )
        self.assertEqual(missing.exception.code, AIErrorCode.CONFIGURATION_INVALID)

        config = self.requirement_config('writer')
        with self.assertRaises(LegacyFacadeError) as denied:
            dispatch_gateway_caller(
                caller=LegacyCallerID.REQUIREMENT_GENERATION,
                operation='generate', config=config, actor=self.outsider,
                payload={}, expected_project_uid=self.project.uid, settings_obj=settings_obj,
            )
        self.assertEqual(denied.exception.code, AIErrorCode.PERMISSION_DENIED)

        other_project = Project.objects.create(name='Action 9 other', owner=self.owner)
        with self.assertRaises(LegacyFacadeError) as project_denied:
            dispatch_gateway_caller(
                caller=LegacyCallerID.REQUIREMENT_GENERATION,
                operation='generate', config=config, actor=self.owner,
                payload={}, expected_project_uid=other_project.uid,
                settings_obj=settings_obj,
            )
        self.assertEqual(project_denied.exception.code, AIErrorCode.PERMISSION_DENIED)

        facade = RecordingFacade(error=RuntimeError('synthetic provider response marker'))
        with self.assertRaises(LegacyFacadeError) as failed:
            dispatch_gateway_caller(
                caller=LegacyCallerID.REQUIREMENT_GENERATION,
                operation='generate', config=config, actor=self.owner,
                payload={}, expected_project_uid=self.project.uid,
                facade=facade, settings_obj=settings_obj,
            )
        self.assertEqual(failed.exception.code, AIErrorCode.INTERNAL_ERROR)
        self.assertNotIn('synthetic provider response marker', str(failed.exception))
        self.assertEqual(safe_error_payload(failed.exception)['code'], 'internal_error')

    def test_api_context_removes_all_header_values_and_sensitive_fields(self):
        context = sanitize_api_context(
            headers={
                'Authorization': 'synthetic-auth-value',
                'Cookie': 'synthetic-cookie-value',
                'X-API-Key': 'synthetic-api-key-value',
                'X-Trace': 'synthetic-trace-value',
            },
            params={'token': 'synthetic-param-value', 'page': 2},
            body={
                'password': 'synthetic-body-value',
                'clientSecret': 'synthetic-client-secret-value',
                'profile': {'name': 'demo'},
            },
        )
        rendered = repr(context)
        self.assertEqual(context['header_names'], ['X-Trace'])
        self.assertEqual(context['params'], {'page': 2})
        self.assertEqual(context['body'], {'profile': {'name': 'demo'}})
        for marker in (
            'synthetic-auth-value', 'synthetic-cookie-value', 'synthetic-trace-value',
            'synthetic-api-key-value', 'synthetic-param-value', 'synthetic-body-value',
            'synthetic-client-secret-value',
        ):
            self.assertNotIn(marker, rendered)
        self.assertEqual(
            sanitize_url_for_ai('https://user:pass@example.invalid/v1/items?token=value#fragment'),
            'https://example.invalid/v1/items',
        )


class DifySafeFacadeTests(LegacyFacadeTestBase):
    def test_dify_uses_only_project_secret_ref_and_creates_no_gateway_records(self):
        secret_ref = self.secret(purpose=SecretPurpose.OTHER)
        config = DifyConfig.objects.create(
            api_url='https://legacy.invalid',
            api_key='synthetic-fixture-only',
            project=self.project,
            secret_ref=secret_ref,
        )
        facade = RecordingFacade(result=LegacyFacadeResult(
            trace_uid=generate_uuid7(),
            output={'answer': 'safe answer'},
            status='success',
            code='completed',
        ))
        before = (LLMModelRoute.objects.count(), LLMInvocation.objects.count())
        dispatch = dispatch_dify(
            operation='send_message',
            config=config,
            actor=self.owner,
            payload={'query': 'hello'},
            facade=facade,
            settings_obj=enabled_settings(dify_facade=facade),
        )
        after = (LLMModelRoute.objects.count(), LLMInvocation.objects.count())
        self.assertFalse(dispatch.use_legacy)
        self.assertEqual(before, after)
        request = facade.requests[0]
        self.assertEqual(request.project, self.project)
        self.assertEqual(request.secret_ref, secret_ref)
        self.assertFalse(hasattr(request, 'model_route'))

    def test_dify_connection_test_accepts_config_reference_and_returns_fixed_shape(self):
        secret_ref = self.secret(purpose=SecretPurpose.OTHER)
        config = DifyConfig.objects.create(
            api_url='https://legacy.invalid', api_key='synthetic-fixture-only',
            project=self.project, secret_ref=secret_ref,
        )
        facade = RecordingFacade(result=LegacyFacadeResult(
            trace_uid=generate_uuid7(), output={'capability': 'chat_messages'},
            status='success', code='connection_succeeded',
        ))
        request = APIRequestFactory().post('/assistant/config/test-connection/', {
            'config_id': config.pk,
            'api_url': 'https://ignored.invalid',
            'api_key': 'ignored-synthetic-value',
        }, format='json')
        force_authenticate(request, user=self.owner)
        view = DifyConfigViewSet.as_view({'post': 'test_connection'})
        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset(),
            AI_DIFY_SAFE_FACADE=facade,
        ), patch('apps.assistant.views_config.requests.post') as post:
            response = view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data), {'capability', 'status', 'code', 'trace_uid'})
        self.assertNotIn('ignored-synthetic-value', repr(response.data))
        post.assert_not_called()


class CallerIntegrationTests(LegacyFacadeTestBase):
    def test_serializers_never_return_key_or_original_value_mask(self):
        requirement = self.requirement_config('writer')
        api = self.api_config('naming')
        dify_ref = self.secret(purpose=SecretPurpose.OTHER)
        dify = DifyConfig.objects.create(
            api_url='https://legacy.invalid', api_key='synthetic-fixture-only',
            project=self.project, secret_ref=dify_ref,
        )
        for serializer in (
            AIModelConfigSerializer(requirement),
            AIServiceConfigSerializer(api),
            DifyConfigSerializer(dify),
        ):
            data = serializer.data
            self.assertNotIn('api_key', data)
            self.assertNotIn('api_key_masked', data)
            self.assertIn('project_uid', data)
            self.assertIn('secret_ref_uid', data)

        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset({
                LegacyCallerID.REQUIREMENT_GENERATION.value,
                LegacyCallerID.API_NAMING.value,
            }),
        ):
            requirement_data = AIModelConfigSerializer(requirement).data
            api_data = AIServiceConfigSerializer(api).data
            dify_data = DifyConfigSerializer(dify).data
        self.assertNotIn('base_url', requirement_data)
        self.assertNotIn('model_name', requirement_data)
        self.assertNotIn('base_url', api_data)
        self.assertNotIn('model_name', api_data)
        self.assertNotIn('api_url', dify_data)

    def test_ui_case_and_skill_use_facade_and_v2_failure_does_not_use_heuristic(self):
        config = self.requirement_config('writer')
        case_facade = RecordingFacade(result=LegacyFacadeResult(
            run_uid=generate_uuid7(), invocation_uid=generate_uuid7(),
            output={'format': 'ui_automation_test_cases', 'version': 1, 'test_cases': []},
            status='success', code='completed',
        ))
        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset({LegacyCallerID.UI_CASE_GENERATION.value}),
            AI_LEGACY_GATEWAY_FACADE=case_facade,
        ), patch('apps.ui_automation.ai_case_generator.requests.post') as post:
            raw = call_openai_compatible_model(
                SimpleNamespace(name='UI', base_url='https://ui.invalid'),
                'case text', '', config, actor=self.owner,
                canonical_project_uid=self.project.uid,
            )
        self.assertIn('ui_automation_test_cases', raw)
        post.assert_not_called()

        skill_facade = RecordingFacade(result=LegacyFacadeResult(
            run_uid=generate_uuid7(), invocation_uid=generate_uuid7(),
            output='optimized skill', status='success', code='completed',
        ))
        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset({LegacyCallerID.UI_SKILL_OPTIMIZATION.value}),
            AI_LEGACY_GATEWAY_FACADE=skill_facade,
        ), patch('apps.ui_automation.ai_case_generator.requests.post') as post:
            optimized, warnings = optimize_skill_with_ai(
                'current', 'improve', config, actor=self.owner,
                canonical_project_uid=self.project.uid,
            )
        self.assertEqual((optimized, warnings), ('optimized skill', []))
        post.assert_not_called()

        failure = LegacyFacadeError(AIErrorCode.PROVIDER_UNAVAILABLE)
        with patch(
            'apps.ui_automation.ai_case_generator.call_openai_compatible_model',
            side_effect=failure,
        ), patch(
            'apps.ui_automation.ai_case_generator.heuristic_manifest',
        ) as heuristic, patch(
            'apps.ui_automation.ai_case_generator.build_page_graph_generation_context',
            return_value='',
        ), patch(
            'apps.ui_automation.ai_case_generator.build_page_graph_route_generation_plan',
            return_value={},
        ):
            with self.assertRaises(LegacyFacadeError):
                generate_ui_test_case_manifest(
                    SimpleNamespace(), 'case text', model_config=config, actor=self.owner,
                    canonical_project_uid=self.project.uid,
                )
        heuristic.assert_not_called()

    def test_requirement_v2_returns_run_uid_without_starting_daemon_thread(self):
        self.requirement_config('writer')
        self.requirement_config('reviewer')
        PromptConfig.objects.create(
            name='Writer prompt', prompt_type='writer', content='writer', created_by=self.owner,
        )
        PromptConfig.objects.create(
            name='Reviewer prompt', prompt_type='reviewer', content='reviewer', created_by=self.owner,
        )
        facade = RecordingFacade(result=LegacyFacadeResult(
            run_uid=generate_uuid7(), output={'accepted': True},
            status='accepted', code='queued',
        ))
        request = APIRequestFactory().post('/requirements/tasks/generate/', {
            'title': 'Action 9 task',
            'requirement_text': 'Generate governed test cases.',
            'project': self.project.pk,
        }, format='json')
        force_authenticate(request, user=self.owner)
        view = TestCaseGenerationTaskViewSet.as_view({'post': 'generate'})
        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset({LegacyCallerID.REQUIREMENT_GENERATION.value}),
            AI_LEGACY_GATEWAY_FACADE=facade,
        ), patch('threading.Thread.start') as thread_start:
            response = view(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['run_uid'], str(facade.result.run_uid))
        self.assertEqual(TestCaseGenerationTask.objects.count(), 1)
        thread_start.assert_not_called()
        self.assertEqual(facade.requests[0].role, LLMRole.TESTCASE_DESIGNER)
        self.assertIn('reviewer_route_uid', facade.requests[0].payload)

    def test_api_naming_uses_exact_facade_and_removes_sensitive_parameter_values(self):
        self.api_config('naming')
        facade = RecordingFacade(result=LegacyFacadeResult(
            run_uid=generate_uuid7(), invocation_uid=generate_uuid7(),
            output=[{'original': 'userName', 'suggested': 'user_name'}],
            status='success', code='completed',
        ))
        request = APIRequestFactory().post('/api/ai/normalize/', {
            'project_uid': str(self.project.uid),
            'parameters': [
                {'key': 'userName', 'value': 'demo'},
                {'token': 'synthetic-parameter-value'},
            ],
        }, format='json')
        force_authenticate(request, user=self.owner)
        view = AIServiceConfigViewSet.as_view({'post': 'normalize_parameter_names'})
        with override_settings(
            AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True},
            AI_WORKFLOW_V2=True,
            AI_WORKFLOW_V2_CALLERS=frozenset({LegacyCallerID.API_NAMING.value}),
            AI_LEGACY_GATEWAY_FACADE=facade,
        ), patch('apps.api_testing.views.requests.post') as post:
            response = view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(facade.requests[0].role, LLMRole.API_NAMING)
        self.assertNotIn('synthetic-parameter-value', repr(facade.requests[0].payload))
        post.assert_not_called()

    def test_duplicate_requirement_module_has_deprecation_zero_import_contract(self):
        source_path = 'apps.requirement_analysis.ai_models'
        self.assertNotIn(source_path, __import__('sys').modules)
        source = Path('apps/requirement_analysis/ai_models.py').read_text(encoding='utf-8')
        self.assertIn('DEPRECATED_ZERO_IMPORT_CONTRACT = True', source)
