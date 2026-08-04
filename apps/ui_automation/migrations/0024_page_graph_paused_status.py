from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_automation', '0023_page_graph_background_progress'),
    ]

    operations = [
        migrations.AlterField(
            model_name='uipagegraph',
            name='status',
            field=models.CharField(
                choices=[
                    ('pending', 'Pending'),
                    ('running', 'Running'),
                    ('completed', 'Completed'),
                    ('failed', 'Failed'),
                    ('timeout', 'Timeout'),
                    ('paused', 'Paused'),
                    ('cancelled', 'Cancelled'),
                ],
                db_index=True,
                default='pending',
                max_length=20,
                verbose_name='Status',
            ),
        ),
    ]
