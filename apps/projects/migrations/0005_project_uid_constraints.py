import apps.core.identifiers
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0004_backfill_project_uid'),
    ]

    operations = [
        migrations.AlterField(
            model_name='project',
            name='uid',
            field=models.UUIDField(
                default=apps.core.identifiers.generate_uuid7,
                editable=False,
                unique=True,
            ),
        ),
    ]
