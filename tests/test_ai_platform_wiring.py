from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import Resolver404, resolve, reverse

from apps.ai_orchestration import urls as orchestration_urls
from apps.knowledge import urls as knowledge_urls
from backend.feature_flags import (
    AI_WORKFLOW_V2_CALLERS_ENV,
    AI_WORKFLOW_V2_ENV,
    DEFAULT_FEATURE_FLAGS,
    FEATURE_FLAG_ENV_NAMES,
    HYBRID_RETRIEVAL_V2_READ_ENV,
    KNOWLEDGE_INGESTION_V2_READ_ENV,
    KNOWLEDGE_INGESTION_V2_WRITE_ENV,
    QDRANT_PROJECTION_V1_WRITE_ENV,
    configured_feature_flags,
)


HEALTH_ENDPOINTS = (
    ('knowledge:health', '/api/knowledge/health/', 'knowledge', 'knowledge_api'),
    (
        'ai_orchestration:health',
        '/api/ai-orchestration/health/',
        'ai_orchestration',
        'ai_orchestration',
    ),
)

BUSINESS_API_PATHS = (
    '/api/knowledge/sources/',
    '/api/knowledge/graph/query/',
    '/api/knowledge/review-items/',
    '/api/ai-orchestration/runs/',
    '/api/ai-orchestration/prompts/',
    '/api/ai-orchestration/workflows/',
)

KNOWLEDGE_BUSINESS_ENDPOINTS = (
    ('knowledge:upload', '/api/knowledge/uploads/'),
    ('knowledge:artifact-list', '/api/knowledge/artifacts/'),
    ('knowledge:vector-search', '/api/knowledge/search/'),
)

FORBIDDEN_HEALTH_FIELDS = frozenset({
    'api_key',
    'client_secret',
    'cookie',
    'credential',
    'flags',
    'host',
    'password',
    'port',
    'provider',
    'secret',
    'token',
    'uri',
    'url',
    'username',
})


def expected_health_payload(component, enabled):
    payload = {
        'schema_version': 'testhub.ai-component-health.v1',
        'component': component,
        'status': 'enabled' if enabled else 'disabled',
        'enabled': enabled,
        'checks': {
            'configuration': 'ok',
            'external_dependencies': 'not_checked',
        },
    }
    if component == 'knowledge':
        payload['secondary_latches'] = {
            'qdrant_projection_v1_write': 'disabled',
            'hybrid_retrieval_v2_read': 'disabled',
        }
    return payload


def nested_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from nested_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from nested_keys(child)


class AIPlatformWiringContractTests(SimpleTestCase):
    def assert_health(self, url_name, component, enabled):
        response = self.client.get(reverse(url_name))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected_health_payload(component, enabled))
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertFalse(response.cookies)
        self.assertTrue(FORBIDDEN_HEALTH_FIELDS.isdisjoint(nested_keys(response.json())))
        return response

    def test_settings_register_apps_and_typed_twelve_flag_mapping(self):
        self.assertIn(
            'apps.knowledge.apps.KnowledgeConfig',
            settings.INSTALLED_APPS,
        )
        self.assertIn(
            'apps.ai_orchestration.apps.AIOrchestrationConfig',
            settings.INSTALLED_APPS,
        )
        self.assertEqual(
            set(settings.AI_PLATFORM_FEATURE_FLAGS),
            set(FEATURE_FLAG_ENV_NAMES),
        )
        self.assertEqual(len(settings.AI_PLATFORM_FEATURE_FLAGS), 12)
        self.assertTrue(
            all(
                isinstance(value, bool)
                for value in settings.AI_PLATFORM_FEATURE_FLAGS.values()
            )
        )
        self.assertIs(settings.AI_WORKFLOW_V2, False)
        self.assertEqual(settings.AI_WORKFLOW_V2_CALLERS, frozenset())
        self.assertIs(settings.KNOWLEDGE_INGESTION_V2_WRITE, False)
        self.assertIs(settings.KNOWLEDGE_INGESTION_V2_READ, False)
        self.assertIs(settings.QDRANT_PROJECTION_V1_WRITE, False)
        self.assertIs(settings.HYBRID_RETRIEVAL_V2_READ, False)

    def test_env_example_matches_exact_flag_contract_and_defaults_off(self):
        lines = (Path(settings.BASE_DIR) / '.env.example').read_text(
            encoding='utf-8'
        ).splitlines()
        root_names = list(FEATURE_FLAG_ENV_NAMES.values())
        samples = [
            line for line in lines
            if line.split('=', 1)[0] in root_names
        ]
        names = [line.split('=', 1)[0] for line in samples]
        values = [line.split('=', 1)[1] for line in samples]

        self.assertEqual(names, root_names)
        self.assertEqual(len(samples), 12)
        self.assertEqual(values, ['false'] * 12)
        secondary_samples = {
            line.split('=', 1)[0]: line.split('=', 1)[1]
            for line in lines
            if line.split('=', 1)[0] in {
                AI_WORKFLOW_V2_ENV,
                AI_WORKFLOW_V2_CALLERS_ENV,
                KNOWLEDGE_INGESTION_V2_WRITE_ENV,
                KNOWLEDGE_INGESTION_V2_READ_ENV,
                QDRANT_PROJECTION_V1_WRITE_ENV,
                HYBRID_RETRIEVAL_V2_READ_ENV,
            }
        }
        self.assertEqual(
            secondary_samples,
            {
                AI_WORKFLOW_V2_ENV: 'false',
                AI_WORKFLOW_V2_CALLERS_ENV: '',
                KNOWLEDGE_INGESTION_V2_WRITE_ENV: 'false',
                KNOWLEDGE_INGESTION_V2_READ_ENV: 'false',
                QDRANT_PROJECTION_V1_WRITE_ENV: 'false',
                HYBRID_RETRIEVAL_V2_READ_ENV: 'false',
            },
        )

    def test_named_urls_are_exact_and_knowledge_business_routes_are_explicit(self):
        self.assertEqual(len(knowledge_urls.urlpatterns), 8)
        self.assertEqual(len(orchestration_urls.urlpatterns), 1)

        for url_name, expected_path, _component, _flag_name in HEALTH_ENDPOINTS:
            with self.subTest(url_name=url_name):
                self.assertEqual(reverse(url_name), expected_path)
                self.assertEqual(resolve(expected_path).view_name, url_name)

        for url_name, expected_path in KNOWLEDGE_BUSINESS_ENDPOINTS:
            with self.subTest(url_name=url_name):
                self.assertEqual(reverse(url_name), expected_path)
                self.assertEqual(resolve(expected_path).view_name, url_name)

    @override_settings(AI_PLATFORM_FEATURE_FLAGS={})
    def test_missing_configuration_keeps_both_health_endpoints_disabled(self):
        self.assertEqual(configured_feature_flags(), DEFAULT_FEATURE_FLAGS)

        for url_name, _path, component, _flag_name in HEALTH_ENDPOINTS:
            with self.subTest(component=component):
                self.assert_health(url_name, component, False)

    def test_all_twelve_flags_enable_independently_and_default_others_off(self):
        for enabled_name in DEFAULT_FEATURE_FLAGS:
            with self.subTest(enabled_name=enabled_name):
                with override_settings(
                    AI_PLATFORM_FEATURE_FLAGS={enabled_name: True}
                ):
                    flags = configured_feature_flags()
                    enabled = {name for name, value in flags.items() if value}
                    self.assertEqual(enabled, {enabled_name})

    def test_health_flags_enable_only_their_own_component(self):
        for (
            enabled_url,
            enabled_path,
            _enabled_component,
            enabled_flag,
        ) in HEALTH_ENDPOINTS:
            with self.subTest(enabled_flag=enabled_flag):
                with override_settings(
                    AI_PLATFORM_FEATURE_FLAGS={enabled_flag: True}
                ):
                    for (
                        url_name,
                        _component_path,
                        component,
                        flag_name,
                    ) in HEALTH_ENDPOINTS:
                        self.assert_health(
                            url_name,
                            component,
                            flag_name == enabled_flag,
                        )
                    self.assertEqual(reverse(enabled_url), enabled_path)

    @override_settings(
        AI_PLATFORM_FEATURE_FLAGS={
            'knowledge_api': True,
            'ai_orchestration': True,
        }
    )
    def test_health_never_attempts_external_network_access(self):
        network_error = AssertionError('health endpoint attempted network access')
        with (
            patch('socket.getaddrinfo', side_effect=network_error) as getaddrinfo,
            patch(
                'socket.create_connection',
                side_effect=network_error,
            ) as create_connection,
        ):
            for url_name, _path, component, _flag_name in HEALTH_ENDPOINTS:
                self.assert_health(url_name, component, True)

        getaddrinfo.assert_not_called()
        create_connection.assert_not_called()

    def test_unimplemented_business_apis_remain_absent_when_roots_change(self):
        configurations = (
            {},
            {'knowledge_api': True, 'ai_orchestration': True},
        )

        for configured in configurations:
            with self.subTest(configured=bool(configured)):
                with override_settings(AI_PLATFORM_FEATURE_FLAGS=configured):
                    for path in BUSINESS_API_PATHS:
                        with self.subTest(path=path):
                            with self.assertRaises(Resolver404):
                                resolve(path)

    def test_registered_knowledge_business_routes_default_to_http_404(self):
        for url_name, path in KNOWLEDGE_BUSINESS_ENDPOINTS:
            with self.subTest(url_name=url_name):
                self.assertEqual(resolve(path).view_name, url_name)
                self.assertEqual(self.client.get(path).status_code, 404)
