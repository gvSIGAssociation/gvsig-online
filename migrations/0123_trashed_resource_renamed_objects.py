from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0122_trashed_resource'),
    ]

    operations = [
        migrations.AddField(
            model_name='trashedresource',
            name='renamed_objects',
            field=models.TextField(blank=True, null=True),
        ),
    ]
