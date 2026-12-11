# -*- coding: utf-8 -*-
"""
Disparador "Histórico de cambios":
- su código pasa a ser el PL/pgSQL real (visible y editable) en lugar del comentario provisional;
- solo se crea automáticamente en la conexión del sistema: se borran los que se habían creado
  en conexiones externas y no están asignados a ninguna capa.
"""
from django.db import migrations

LEGACY_SQL_CODE = '-- Generado por gvSIG Online (gvsigol_services.layer_history)'


def forwards(apps, schema_editor):
    ConnectionTrigger = apps.get_model('gvsigol_services', 'ConnectionTrigger')
    LayerConnectionTrigger = apps.get_model('gvsigol_services', 'LayerConnectionTrigger')
    try:
        from gvsigol_services.layer_history import default_function_code
        code = default_function_code()
    except Exception:
        code = None
    try:
        from gvsigol_services.utils import get_system_connection
        system_id = get_system_connection().pk
    except Exception:
        system_id = None
    for trigger in ConnectionTrigger.objects.filter(kind='history'):
        in_use = LayerConnectionTrigger.objects.filter(trigger_id=trigger.pk).exists()
        if system_id is not None and trigger.connection_id != system_id and not in_use:
            trigger.delete()
            continue
        if code and (trigger.sql_code or '').strip() in ('', LEGACY_SQL_CODE):
            trigger.sql_code = code
            trigger.save(update_fields=['sql_code'])


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0113_connectiontrigger_history'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
