from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('ui_automation', '0025_testcasestep_maximize_window'),
    ]

    operations = [
        migrations.CreateModel(
            name='ExternalMCPServer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=160, verbose_name='Server Name')),
                ('description', models.TextField(blank=True, verbose_name='Description')),
                ('transport', models.CharField(choices=[('streamable_http', 'Streamable HTTP'), ('sse', 'SSE'), ('stdio', 'STDIO'), ('http_jsonrpc', 'HTTP JSON-RPC')], default='streamable_http', max_length=30, verbose_name='Transport')),
                ('endpoint_url', models.URLField(blank=True, max_length=1000, verbose_name='Endpoint URL')),
                ('command', models.CharField(blank=True, max_length=500, verbose_name='STDIO Command')),
                ('args', models.JSONField(blank=True, default=list, verbose_name='STDIO Arguments')),
                ('env', models.JSONField(blank=True, default=dict, verbose_name='STDIO Environment')),
                ('headers', models.JSONField(blank=True, default=dict, verbose_name='HTTP Headers')),
                ('search_tool_name', models.CharField(default='search', max_length=160, verbose_name='Search Tool Name')),
                ('tool_arguments_template', models.JSONField(blank=True, default=dict, verbose_name='Tool Arguments Template')),
                ('result_limit', models.IntegerField(default=5, verbose_name='Result Limit')),
                ('timeout_seconds', models.IntegerField(default=30, verbose_name='Timeout Seconds')),
                ('max_context_chars', models.IntegerField(default=6000, verbose_name='Max Context Chars')),
                ('include_in_ui_generation', models.BooleanField(default=True, verbose_name='Use In UI Generation')),
                ('is_active', models.BooleanField(default=True, verbose_name='Active')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='Created At')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='Updated At')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='created_external_mcp_servers', to=settings.AUTH_USER_MODEL, verbose_name='Created By')),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='external_mcp_servers', to='ui_automation.uiproject', verbose_name='Project')),
            ],
            options={
                'verbose_name': 'External MCP Server',
                'verbose_name_plural': 'External MCP Servers',
                'db_table': 'ui_external_mcp_servers',
                'ordering': ['project', 'name'],
            },
        ),
        migrations.AddIndex(
            model_name='externalmcpserver',
            index=models.Index(fields=['project', 'is_active'], name='ui_ext_mcp_project_active_idx'),
        ),
        migrations.AddIndex(
            model_name='externalmcpserver',
            index=models.Index(fields=['include_in_ui_generation'], name='ui_ext_mcp_generation_idx'),
        ),
    ]
