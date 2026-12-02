from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_core', '0057_projectlayergroup_selectable'),
    ]

    operations = [
        migrations.AddField(
            model_name='project',
            name='overview_options',
            field=models.TextField(blank=True, default=None, null=True),
        ),
    ]
