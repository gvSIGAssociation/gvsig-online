# -*- coding: utf-8 -*-
"""
Histórico de cambios: también la estructura de las tablas.

- El disparador de histórico pasa a ser de solo lectura y su código anota las columnas de
  la tabla (gvsigol_history.columns_log) cuando cambian, para que restaurar a una fecha
  deje también las columnas como estaban.
- En las capas que ya tenían histórico se recrea la función con el código nuevo y se
  reconstruyen las anotaciones de estructura a partir del propio histórico.

Si una base de datos no está accesible se registra y se sigue: la función se vuelve a
crear al instalar el histórico en cualquier capa de esa conexión.
"""
import logging

from django.db import migrations

logger = logging.getLogger('gvsigol')


def forwards(apps, schema_editor):
    ConnectionTrigger = apps.get_model('gvsigol_services', 'ConnectionTrigger')
    try:
        from gvsigol_services import layer_history as lh
        code = lh.default_function_code()
    except Exception:
        logger.exception('Layer history: cannot load the new trigger code')
        return
    ConnectionTrigger.objects.filter(kind='history').update(sql_code=code)

    # Con los modelos reales: las capas y conexiones usan métodos que no tiene el modelo histórico
    try:
        from gvsigol_services.models import ConnectionTrigger as RealTrigger, LayerConnectionTrigger
        lcts = LayerConnectionTrigger.objects.filter(
            trigger__kind=RealTrigger.KIND_HISTORY, is_installed=True,
            history_table__isnull=False).select_related('layer', 'layer__datastore', 'trigger')
        lcts = list(lcts)
    except Exception:
        logger.exception('Layer history: cannot list the layers with history')
        return
    for lct in lcts:
        try:
            with lh._Tx(lct.layer) as tx:
                lh.ensure_infrastructure(tx.con.cursor, lct.trigger)
            lh.backfill_columns_log(lct)
        except Exception:
            logger.exception('Layer history: cannot update layer %s', lct.layer_id)


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0114_history_trigger_code'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
