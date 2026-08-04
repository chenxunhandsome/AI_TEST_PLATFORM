from django.test import SimpleTestCase, override_settings
from django.urls import Resolver404, resolve, reverse


class AIOrchestrationHealthTests(SimpleTestCase):
    def test_health_is_disabled_by_default(self):
        response = self.client.get(reverse('ai_orchestration:health'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['component'], 'ai_orchestration')
        self.assertEqual(response.json()['status'], 'disabled')
        self.assertIs(response.json()['enabled'], False)
        self.assertNotIn('provider', response.json())
        self.assertNotIn('flags', response.json())
        self.assertEqual(response['Cache-Control'], 'no-store')

    @override_settings(AI_PLATFORM_FEATURE_FLAGS={'ai_orchestration': True})
    def test_health_reports_enabled_when_explicitly_enabled(self):
        response = self.client.get(reverse('ai_orchestration:health'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'enabled')
        self.assertIs(response.json()['enabled'], True)

    def test_disabled_skeleton_exposes_no_run_business_api(self):
        with self.assertRaises(Resolver404):
            resolve('/api/ai-orchestration/runs/')
