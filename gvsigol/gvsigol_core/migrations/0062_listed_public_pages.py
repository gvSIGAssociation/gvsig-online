# -*- coding: utf-8 -*-
"""
«Mostrar en las páginas públicas» en proyectos y aplicaciones.

Con listed=False un proyecto o aplicación público sigue siendo accesible por
su enlace, pero no aparece en las páginas públicas (portada sin sesión,
catálogo de capas públicas, lista pública de la API). Por defecto True: todo
lo que ya era público se sigue mostrando.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_core', '0061_public_api_cache_table'),
    ]

    operations = [
        migrations.AddField(
            model_name='project',
            name='listed',
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name='application',
            name='listed',
            field=models.BooleanField(default=True),
        ),
    ]
