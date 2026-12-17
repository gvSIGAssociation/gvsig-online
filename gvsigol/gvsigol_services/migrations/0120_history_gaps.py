# -*- coding: utf-8 -*-
"""
Histórico de cambios: periodos en que el historial estuvo desactivado.

- Tabla gvsigol_history.history_gaps: cada vez que se quita la casilla del historial o
  se desactiva el disparador empieza un hueco, y termina al volver a activarlo. El visor
  deja restaurar desde la primera activación y avisa de los huecos.
- Las capas que ya se desactivaron y volvieron a activar antes de esto tienen un hueco
  sin anotar: se anota de forma aproximada, desde el último cambio guardado antes de la
  activación actual hasta esa activación.

Si una base de datos no está accesible se registra y se sigue.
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
    for lct in lcts:
        try:
            lh.backfill_gaps(lct)
        except Exception:
            logger.exception('Layer history: cannot backfill the gaps of layer %s', lct.layer_id)


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0119_layer_detailed_info'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
