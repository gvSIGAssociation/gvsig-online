from django.db import migrations, models


class Migration(migrations.Migration):
    # Admite nulos a propósito: con la versión anterior del código se pueden seguir creando proveedores

    dependencies = [
        ('gvsigol_plugin_geocoding', '0004_populate_provider_projects'),
    ]

    operations = [
        migrations.AddField(
            model_name='provider',
            name='include_new_projects',
            field=models.BooleanField(blank=True, default=False, null=True),
        ),
    ]
