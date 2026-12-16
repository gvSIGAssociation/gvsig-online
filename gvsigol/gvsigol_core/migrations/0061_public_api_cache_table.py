# -*- coding: utf-8 -*-
"""
Tabla de la caché compartida de los endpoints públicos (límites de peticiones
por IP: gvsigol_core/public_api/throttling.py, alias 'public_api').

Los límites tienen que verse desde todos los procesos de uWSGI; la caché por
defecto (LocMemCache) es local a cada proceso. Usa el mismo código que
'manage.py createcachetable' y no hace nada si la tabla ya existe.
"""

from django.db import migrations

CACHE_TABLE = 'public_api_cache'


def create_cache_table(apps, schema_editor):
    from django.core.management.commands.createcachetable import Command

    command = Command()
    command.verbosity = 0
    command.create_table(
        database=schema_editor.connection.alias,
        tablename=CACHE_TABLE,
        dry_run=False,
    )


def drop_cache_table(apps, schema_editor):
    schema_editor.execute(
        'DROP TABLE IF EXISTS {}'.format(schema_editor.quote_name(CACHE_TABLE))
    )


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_core', '0060_remove_docs_web_edits'),
    ]

    operations = [
        migrations.RunPython(create_cache_table, drop_cache_table),
    ]
