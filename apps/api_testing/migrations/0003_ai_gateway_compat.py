from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('ai_orchestration', '0001_initial'),
        ('api_testing', '0002_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='aiserviceconfig',
            name='model_route',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='api_ai_service_configs', to='ai_orchestration.llmmodelroute'),
        ),
        migrations.AddField(
            model_name='aiserviceconfig',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='api_ai_service_configs', to='projects.project'),
        ),
        migrations.AddField(
            model_name='aiserviceconfig',
            name='secret_ref',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='api_ai_service_configs', to='core.secretref'),
        ),
        migrations.AddIndex(
            model_name='aiserviceconfig',
            index=models.Index(fields=['project', 'role', 'is_active'], name='api_ai_gateway_lookup_idx'),
        ),
        migrations.AddConstraint(
            model_name='aiserviceconfig',
            constraint=models.CheckConstraint(check=models.Q(models.Q(('model_route__isnull', True), ('project__isnull', True), ('secret_ref__isnull', True)), models.Q(('model_route__isnull', False), ('project__isnull', False), ('secret_ref__isnull', False)), _connector='OR'), name='api_ai_gateway_fields_ck'),
        ),
    ]
