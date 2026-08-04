from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('ai_orchestration', '0001_initial'),
        ('requirement_analysis', '0002_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='aimodelconfig',
            name='model_route',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='requirement_ai_model_configs', to='ai_orchestration.llmmodelroute'),
        ),
        migrations.AddField(
            model_name='aimodelconfig',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='requirement_ai_model_configs', to='projects.project'),
        ),
        migrations.AddField(
            model_name='aimodelconfig',
            name='secret_ref',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='requirement_ai_model_configs', to='core.secretref'),
        ),
        migrations.AddIndex(
            model_name='aimodelconfig',
            index=models.Index(fields=['project', 'role', 'is_active'], name='req_ai_gateway_lookup_idx'),
        ),
        migrations.AddConstraint(
            model_name='aimodelconfig',
            constraint=models.CheckConstraint(check=models.Q(models.Q(('model_route__isnull', True), ('project__isnull', True), ('secret_ref__isnull', True)), models.Q(('model_route__isnull', False), ('project__isnull', False), ('secret_ref__isnull', False)), _connector='OR'), name='req_ai_gateway_fields_ck'),
        ),
    ]
