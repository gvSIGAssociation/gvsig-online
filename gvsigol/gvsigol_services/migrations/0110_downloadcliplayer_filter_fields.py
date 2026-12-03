from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0109_downloadcliplayer'),
    ]

    operations = [
        migrations.AddField(
            model_name='downloadcliplayer',
            name='filter_fields',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
