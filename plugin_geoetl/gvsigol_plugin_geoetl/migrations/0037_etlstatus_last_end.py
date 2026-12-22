from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_plugin_geoetl', '0036_sendendpoint_clean_method'),
    ]

    operations = [
        migrations.AddField(
            model_name='etlstatus',
            name='last_end',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
