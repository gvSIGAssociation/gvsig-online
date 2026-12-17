# -*- coding: utf-8 -*-
"""
Histórico de cambios: recursos multimedia.

Los recursos (imágenes, PDF...) de los registros se guardan en gvSIG Online y en
ficheros, no en la tabla de la capa: ahora se anotan en gvsigol_history.resource_log y
al restaurar o deshacer se quitan o se recuperan. Los que ya se habían añadido o quitado
desde que se activó el historial se anotan a partir de FeatureVersions.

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
            lh.backfill_resource_events(lct)
        except Exception:
            logger.exception('Layer history: cannot backfill the resources of layer %s', lct.layer_id)


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0120_history_gaps'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
