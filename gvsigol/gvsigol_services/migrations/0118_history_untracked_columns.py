# -*- coding: utf-8 -*-
"""
Histórico de cambios: cambios de columnas hechos fuera de gvSIG Online.

- gvsigol_history.columns_log tiene la columna ``tracked``: false si el cambio de
  columnas se hizo fuera de gvSIG Online (pgAdmin, QGIS...) y se detectó después. Esos
  cambios no se revierten al restaurar; el visor avisa de ellos.
- El código del disparador de histórico anota como no controladas las diferencias de
  estructura que encuentra (gvSIG Online anota él mismo los cambios que hace).
- Se quitan las funciones de los event triggers de ALTER TABLE (necesitaban un
  superusuario y no se usan).

Las anotaciones que ya existían quedan como controladas: no se puede saber de dónde
vinieron. Si una base de datos no está accesible se registra y se sigue.
"""
import logging

from django.db import migrations

logger = logging.getLogger('gvsigol')

OBSOLETE_FUNCTIONS = ('on_alter_table_start()', 'on_alter_table_end()', 'dropped_columns_in(text)')


def forwards(apps, schema_editor):
    ConnectionTrigger = apps.get_model('gvsigol_services', 'ConnectionTrigger')
    try:
        from gvsigol_services import layer_history as lh
        code = lh.default_function_code()
    except Exception:
        logger.exception('Layer history: cannot load the new trigger code')
        return
    ConnectionTrigger.objects.filter(kind='history').update(sql_code=code)

    try:
        from gvsigol_services.models import ConnectionTrigger as RealTrigger, LayerConnectionTrigger
        lcts = list(LayerConnectionTrigger.objects.filter(
            trigger__kind=RealTrigger.KIND_HISTORY, is_installed=True,
            history_table__isnull=False).select_related('layer', 'layer__datastore', 'trigger'))
    except Exception:
        logger.exception('Layer history: cannot list the layers with history')
        return
    done = set()
    for lct in lcts:
        key = (lct.layer.datastore.connection_id, lct.trigger_id)
        if key in done:
            continue
        try:
            with lh._Tx(lct.layer) as tx:
                cur = tx.con.cursor
                lh.ensure_infrastructure(cur, lct.trigger)
                for func in OBSOLETE_FUNCTIONS:
                    cur.execute('DROP FUNCTION IF EXISTS {}.{}'.format(lh.HISTORY_SCHEMA, func))
            done.add(key)
        except Exception:
            logger.exception('Layer history: cannot update layer %s', lct.layer_id)


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0117_history_dropped_columns'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
