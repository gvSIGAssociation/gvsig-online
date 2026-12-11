from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_core', '0058_project_overview_options'),
    ]

    operations = [
        migrations.AddField(
            model_name='project',
            name='hidden_drawer_tabs',
            field=models.TextField(blank=True, default=None, null=True),
        ),
    ]
