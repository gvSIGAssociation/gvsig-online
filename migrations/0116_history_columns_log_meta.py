# -*- coding: utf-8 -*-
"""
Histórico de cambios: la tabla de estructura (gvsigol_history.columns_log) guarda también
el usuario y la etiqueta de la operación, para que las operaciones que solo cambian
columnas (p. ej. una restauración que quita un campo) salgan en la lista de operaciones.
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
            history_table__isnull=False).select_related('layer', 'layer__datastore'))
    except Exception:
        logger.exception('Layer history: cannot list the layers with history')
        return
    done = set()
    for lct in lcts:
        key = lct.layer.datastore.connection_id
        if key in done:
            continue
        try:
            with lh._Tx(lct.layer) as tx:
                lh.ensure_columns_log(tx.con.cursor)
            done.add(key)
        except Exception:
            logger.exception('Layer history: cannot update columns_log for layer %s', lct.layer_id)


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0115_history_columns_log'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
