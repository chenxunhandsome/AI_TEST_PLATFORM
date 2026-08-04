from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_automation', '0024_page_graph_paused_status'),
    ]

    operations = [
        migrations.AlterField(
            model_name='testcasestep',
            name='action_type',
            field=models.CharField(
                choices=[
                    ('click', '点击'),
                    ('doubleClick', '双击'),
                    ('fill', '输入文本'),
                    ('fillAndEnter', '输入并回车'),
                    ('getText', '获取文本'),
                    ('getAttribute', '获取元素属性'),
                    ('waitFor', '等待元素'),
                    ('hover', '悬停'),
                    ('scroll', '滚动'),
                    ('drag', '拖拽'),
                    ('screenshot', '截图'),
                    ('assert', '断言'),
                    ('wait', '等待'),
                    ('switchTab', '切换标签页'),
                    ('refreshCurrentPage', '刷新当前页'),
                    ('closeCurrentPage', '关闭当前页面'),
                    ('maximizeWindow', '最大化当前页面'),
                    ('canvasClick', '画布点击'),
                    ('canvasDrag', '画布拖拽'),
                ],
                max_length=20,
                verbose_name='操作类型',
            ),
        ),
    ]
