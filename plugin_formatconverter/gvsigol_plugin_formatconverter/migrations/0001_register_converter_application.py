# -*- coding: utf-8 -*-
"""
Registra la app de conversión de formatos en Aplicaciones del backend al
instalar el plugin. Privada: solo la ven los usuarios con sesión y los roles
que se le asignen desde su ficha. Si ya existe (creada a mano), no se toca.
"""
from django.db import migrations

APP_NAME = 'converter'


def register(apps, schema_editor):
    Application = apps.get_model('gvsigol_core', 'Application')
    Application.objects.get_or_create(
        name=APP_NAME,
        defaults={
            'title': 'Conversor de formatos',
            'description': 'Convierte datos geográficos entre formatos y sistemas de referencia',
            'url': '/spa/converter/',
            'conf': '{}',
            'is_public': False,
            'created_by': 'admin',
        },
    )


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_core', '0045_auto_20230711_1323'),
    ]

    operations = [
        migrations.RunPython(register, migrations.RunPython.noop),
    ]
