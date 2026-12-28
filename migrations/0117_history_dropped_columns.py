# -*- coding: utf-8 -*-
"""
Histórico de cambios: los valores de una columna se guardan antes de borrarla
(cambios 'C' en la tabla de histórico) para poder recuperarlos al restaurar.

- Crea la función gvsigol_history.save_column_values en cada base de datos con histórico.
- Admite la operación 'C' en las tablas de histórico existentes.

Si una base de datos no está accesible se registra y se sigue (se completa al instalar).
"""
import logging

from django.db import migrations

logger = logging.getLogger('gvsigol')


def forwards(apps, schema_editor):
    try:
        from gvsigol_services import layer_history as lh
        from gvsigol_services.models import ConnectionTrigger, LayerConnectionTrigger
        lcts = list(LayerConnectionTrigger.objects.filter(
            trigger__kind=ConnectionTrigger.KIND_HISTORY, is_installed=True,
            history_table__isnull=False).select_related('layer', 'layer__datastore', 'trigger'))
    except Exception:
        logger.exception('Layer history: cannot list the layers with history')
        return
    done = set()
    for lct in lcts:
        try:
            with lh._Tx(lct.layer) as tx:
                cur = tx.con.cursor
                key = (lct.layer.datastore.connection_id, lct.trigger_id)
                if key not in done:
                    lh.ensure_infrastructure(cur, lct.trigger)
                    done.add(key)
                lh.ensure_history_ops(cur, lct.history_table)
        except Exception:
            logger.exception('Layer history: cannot update the history of layer %s', lct.layer_id)


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0116_history_columns_log_meta'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
