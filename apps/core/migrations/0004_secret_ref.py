import apps.core.identifiers
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        (
            'core',
            '0003_rename_unified_not_config__idx_unified_not_config__ff7bfc_idx_and_more',
        ),
        ('projects', '0005_project_uid_constraints'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='SecretRef',
            fields=[
                (
                    'uid',
                    models.UUIDField(
                        default=apps.core.identifiers.generate_uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    'scope',
                    models.CharField(
                        choices=[
                            ('platform', 'Platform'),
                            ('project', 'Project'),
                        ],
                        max_length=16,
                    ),
                ),
                ('name', models.CharField(max_length=128)),
                (
                    'purpose',
                    models.CharField(
                        choices=[
                            ('llm', 'LLM'),
                            ('source', 'Source'),
                            ('object_storage', 'Object storage'),
                            ('browser', 'Browser'),
                            ('mcp', 'MCP'),
                            ('webhook', 'Webhook'),
                            ('other', 'Other'),
                        ],
                        max_length=32,
                    ),
                ),
                (
                    'provider',
                    models.CharField(
                        choices=[
                            ('environment', 'Environment'),
                            ('vault', 'Vault'),
                        ],
                        max_length=32,
                    ),
                ),
                ('locator', models.CharField(max_length=512)),
                (
                    'version',
                    models.CharField(blank=True, default='', max_length=128),
                ),
                (
                    'status',
                    models.CharField(
                        choices=[
                            ('active', 'Active'),
                            ('revoked', 'Revoked'),
                        ],
                        default='active',
                        max_length=16,
                    ),
                ),
                (
                    'identity_hash',
                    models.CharField(
                        blank=True,
                        editable=False,
                        max_length=64,
                        unique=True,
                    ),
                ),
                ('last_rotated_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                (
                    'created_by',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='created_secret_refs',
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    'project',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name='secret_refs',
                        to='projects.project',
                    ),
                ),
            ],
            options={
                'db_table': 'secret_refs',
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='secretref',
            index=models.Index(
                fields=['project', 'purpose', 'status'],
                name='secret_ref_project_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='secretref',
            index=models.Index(
                fields=['scope', 'purpose', 'status'],
                name='secret_ref_scope_idx',
            ),
        ),
        migrations.AddConstraint(
            model_name='secretref',
            constraint=models.CheckConstraint(
                check=(
                    models.Q(('project__isnull', False), ('scope', 'project'))
                    | models.Q(('project__isnull', True), ('scope', 'platform'))
                ),
                name='secret_ref_scope_project_ck',
            ),
        ),
        migrations.AddConstraint(
            model_name='secretref',
            constraint=models.CheckConstraint(
                check=~models.Q(('name', '')),
                name='secret_ref_name_nonempty_ck',
            ),
        ),
        migrations.AddConstraint(
            model_name='secretref',
            constraint=models.CheckConstraint(
                check=models.Q(
                    (
                        'purpose__in',
                        [
                            'llm',
                            'source',
                            'object_storage',
                            'browser',
                            'mcp',
                            'webhook',
                            'other',
                        ],
                    ),
                ),
                name='secret_ref_purpose_ck',
            ),
        ),
        migrations.AddConstraint(
            model_name='secretref',
            constraint=models.CheckConstraint(
                check=models.Q(('status__in', ['active', 'revoked'])),
                name='secret_ref_status_ck',
            ),
        ),
        migrations.AddConstraint(
            model_name='secretref',
            constraint=models.CheckConstraint(
                check=(
                    models.Q(
                        ('locator__regex', '^[A-Z][A-Z0-9_]{0,127}$'),
                        ('provider', 'environment'),
                        ('version', ''),
                    )
                    | (
                        models.Q(('provider', 'vault'))
                        & ~models.Q(('locator', ''))
                        & (
                            models.Q(('version', ''))
                            | models.Q(('version__regex', '^[0-9]+$'))
                        )
                    )
                ),
                name='secret_ref_provider_format_ck',
            ),
        ),
        migrations.AddConstraint(
            model_name='secretref',
            constraint=models.CheckConstraint(
                check=models.Q(('identity_hash__regex', '^[0-9a-f]{64}$')),
                name='secret_ref_identity_hash_ck',
            ),
        ),
    ]
