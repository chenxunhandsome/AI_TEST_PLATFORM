from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0002_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='project',
            name='uid',
            field=models.UUIDField(editable=False, null=True, unique=True),
        ),
    ]
