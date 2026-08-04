from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('assistant', '0002_initial'),
        ('core', '0004_secret_ref'),
        ('projects', '0005_project_uid_constraints'),
    ]

    operations = [
        migrations.AddField(
            model_name='difyconfig',
            name='project',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='dify_configs', to='projects.project'),
        ),
        migrations.AddField(
            model_name='difyconfig',
            name='secret_ref',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='dify_configs', to='core.secretref'),
        ),
        migrations.AddIndex(
            model_name='difyconfig',
            index=models.Index(fields=['project', 'is_active'], name='dify_secret_lookup_idx'),
        ),
        migrations.AddConstraint(
            model_name='difyconfig',
            constraint=models.CheckConstraint(check=models.Q(models.Q(('project__isnull', True), ('secret_ref__isnull', True)), models.Q(('project__isnull', False), ('secret_ref__isnull', False)), _connector='OR'), name='dify_secret_fields_ck'),
        ),
    ]
