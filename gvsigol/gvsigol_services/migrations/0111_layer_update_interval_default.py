# -*- coding: utf-8 -*-
"""
«Intervalo de actualización» de «Ver en tiempo real»: valor por defecto de 1000 ms (una petición por
segundo y por usuario al servidor de mapas) a 60000 ms. Las capas que conservan el antiguo valor por
defecto (1000) pasan a 60000; las que tienen otro valor no se tocan.
"""
from django.db import migrations, models

OLD_DEFAULT = 1000
NEW_DEFAULT = 60000


def forwards(apps, schema_editor):
    Layer = apps.get_model('gvsigol_services', 'Layer')
    Layer.objects.filter(update_interval=OLD_DEFAULT).update(update_interval=NEW_DEFAULT)


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0110_downloadcliplayer_filter_fields'),
    ]

    operations = [
        migrations.AlterField(
            model_name='layer',
            name='update_interval',
            field=models.IntegerField(default=NEW_DEFAULT, null=True),
        ),
        # Al deshacer no se restauran los 1000: no se sabe qué capas lo tenían
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
