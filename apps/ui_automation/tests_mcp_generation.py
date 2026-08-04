import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.ui_automation.ai_case_generator import call_openai_compatible_model
from apps.ui_automation.mcp_service import retrieve_mcp_generation_context
from apps.ui_automation.models import ExternalMCPServer, UiProject


User = get_user_model()


class MCPGenerationContextTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='mcp_generation_tester',
            email='mcp_generation_tester@example.com',
            password='password123',
        )
        self.project = UiProject.objects.create(
            name='MCP UI Project',
            description='',
            status='IN_PROGRESS',
            base_url='https://example.com',
            owner=self.user,
        )

    def test_http_jsonrpc_mcp_retrieval_builds_generation_context(self):
        server = ExternalMCPServer.objects.create(
            project=self.project,
            name='KB MCP',
            transport='http_jsonrpc',
            endpoint_url='https://kb.example.com/mcp',
            search_tool_name='knowledge_search',
            tool_arguments_template={'query': '{query}', 'top_k': '{limit}', 'keywords': '{keywords_csv}'},
            result_limit=3,
            created_by=self.user,
        )

        class FakeResponse:
            status_code = 200
            text = ''

            def json(self):
                return {
                    'jsonrpc': '2.0',
                    'id': 'ui-generation-search',
                    'result': {
                        'content': [
                            {
                                'type': 'text',
                                'text': '创建项目需要填写项目名称和负责人，保存成功后出现创建成功提示。',
                            }
                        ]
                    },
                }

        with patch('apps.ui_automation.mcp_service.requests.post', return_value=FakeResponse()) as mock_post:
            result = retrieve_mcp_generation_context(
                self.project,
                '用例：创建项目。步骤：进入项目管理，点击新增，填写项目名称和负责人，点击保存。',
                server_ids=[server.id],
            )

        self.assertFalse(result['warnings'])
        self.assertIn('创建项目', result['context'])
        self.assertIn('项目名称', result['context'])
        self.assertEqual(result['results'][0]['server_name'], 'KB MCP')
        payload = mock_post.call_args.kwargs['json']
        self.assertEqual(payload['method'], 'tools/call')
        self.assertEqual(payload['params']['name'], 'knowledge_search')
        self.assertIn('创建项目', payload['params']['arguments']['query'])

    def test_call_openai_model_includes_mcp_context_in_prompt(self):
        class FakeResponse:
            status_code = 200
            text = ''

            def json(self):
                return {
                    'choices': [
                        {
                            'message': {
                                'content': json.dumps({
                                    'format': 'ui_automation_test_cases',
                                    'version': 1,
                                    'test_cases': [],
                                })
                            },
                            'finish_reason': 'stop',
                        }
                    ]
                }

        model_config = SimpleNamespace(
            base_url='https://example.com/v1',
            api_key='key',
            model_name='model',
            max_tokens=4096,
            temperature=0.8,
            top_p=0.9,
            model_type='other',
        )
        mcp_context = 'MCP says: 保存成功后必须断言创建成功 toast。'

        with patch('apps.ui_automation.ai_case_generator.requests.post', return_value=FakeResponse()) as mock_post:
            call_openai_compatible_model(
                self.project,
                '用例：创建项目',
                '',
                model_config,
                page_graph_context='graph context',
                page_graph_route_context='route context',
                mcp_context=mcp_context,
            )

        payload = mock_post.call_args.kwargs['json']
        user_prompt = payload['messages'][1]['content']
        self.assertIn(mcp_context, user_prompt)
        self.assertIn('MCP usage rules', user_prompt)
        self.assertIn('route context', user_prompt)
