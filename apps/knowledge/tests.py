from django.test import SimpleTestCase, override_settings
from django.urls import Resolver404, resolve, reverse


class KnowledgeHealthTests(SimpleTestCase):
    def test_health_is_disabled_by_default(self):
        response = self.client.get(reverse('knowledge:health'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            'schema_version': 'testhub.ai-component-health.v1',
            'component': 'knowledge',
            'status': 'disabled',
            'enabled': False,
            'checks': {'configuration': 'ok', 'external_dependencies': 'not_checked'},
            'secondary_latches': {
                'qdrant_projection_v1_write': 'disabled',
                'hybrid_retrieval_v2_read': 'disabled',
            },
        })
        self.assertEqual(response['Cache-Control'], 'no-store')

    @override_settings(AI_PLATFORM_FEATURE_FLAGS={'knowledge_api': True})
    def test_health_reports_enabled_when_explicitly_enabled(self):
        response = self.client.get(reverse('knowledge:health'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'enabled')
        self.assertIs(response.json()['enabled'], True)

    def test_disabled_skeleton_exposes_no_source_business_api(self):
        with self.assertRaises(Resolver404):
            resolve('/api/knowledge/sources/')
