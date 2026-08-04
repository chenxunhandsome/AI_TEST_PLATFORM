from django.db import migrations

from apps.core.identifiers import generate_uuid7


def backfill_project_uids(apps, schema_editor):
    Project = apps.get_model('projects', 'Project')
    database = schema_editor.connection.alias

    projects = (
        Project.objects.using(database)
        .filter(uid__isnull=True)
        .order_by('pk')
        .iterator(chunk_size=1000)
    )
    for project in projects:
        project.uid = generate_uuid7()
        project.save(update_fields=['uid'], using=database)


def clear_project_uids(apps, schema_editor):
    Project = apps.get_model('projects', 'Project')
    database = schema_editor.connection.alias
    Project.objects.using(database).update(uid=None)


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0003_project_uid_nullable'),
    ]

    operations = [
        migrations.RunPython(backfill_project_uids, clear_project_uids),
    ]
