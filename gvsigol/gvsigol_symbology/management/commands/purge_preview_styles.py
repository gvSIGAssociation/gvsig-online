# -*- coding: utf-8 -*-
'''
Borra los estilos de vista previa (<nombre>__tmp) que se han quedado huérfanos. Incluye los del
editor del visor, que desde 12/2026 son de cada usuario (<nombre>__u<id>__tmp).

Los editores de estilos crean <nombre>__tmp al pulsar «Actualizar vista previa» y lo borran al
guardar o al salir de la página. Antes de la revisión de 12/2026 el borrado al salir fallaba a
menudo (nombre vacío en las altas, petición cancelada al cerrar la pestaña), así que se acumulan
en la BD y en GeoServer.

    python manage.py purge_preview_styles                 # solo lista (dry-run)
    python manage.py purge_preview_styles --apply         # borra
    python manage.py purge_preview_styles --layer-id 12   # solo los de esa capa
    python manage.py purge_preview_styles --geoserver     # también los __tmp de GeoServer sin fila en la BD

Los __tmp no tienen fecha de creación: si alguien está editando un estilo justo entonces, su mapa de
vista previa se queda en blanco hasta que vuelva a pulsar «Actualizar vista previa» (que lo recrea).
Mejor lanzarlo fuera del horario de trabajo. Nunca toca estilos que no acaben en __tmp.
'''
import logging

from django.core.management.base import BaseCommand

from gvsigol_services import geographic_servers
from gvsigol_symbology import services
from gvsigol_symbology.models import Style, StyleLayer
from gvsigol_symbology.utils import PREVIEW_SUFFIX

logger = logging.getLogger('gvsigol')


class Command(BaseCommand):
    help = 'Borra los estilos de vista previa (<nombre>__tmp) huérfanos (sin --apply solo los lista).'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Borrar (sin esta opción solo se listan).')
        parser.add_argument('--layer-id', type=int, action='append', dest='layer_ids',
                            help='Solo los de esta capa (repetible).')
        parser.add_argument('--geoserver', action='store_true',
                            help='Incluir los __tmp globales de GeoServer que no tienen fila en la BD.')

    def handle(self, *args, **options):
        apply_ = options['apply']
        layer_ids = options.get('layer_ids') or []
        servers = geographic_servers.get_instance()
        verb = 'borrado' if apply_ else 'se borraría'

        styles = Style.objects.filter(name__endswith=PREVIEW_SUFFIX).order_by('id')
        if layer_ids:
            styles = styles.filter(stylelayer__layer_id__in=layer_ids).distinct()

        done = failed = 0
        for style in styles:
            link = (StyleLayer.objects.filter(style=style)
                    .select_related('layer__datastore__workspace__server').first())
            layer = link.layer if link else None
            try:
                gs = (servers.get_server_by_id(layer.datastore.workspace.server.id)
                      if layer is not None and layer.datastore_id else servers.get_default_server())
            except Exception:
                gs = servers.get_default_server()
            where = layer.name if layer is not None else 'sin capa'
            if not apply_:
                self.stdout.write('@@ %s: %s (%s)' % (verb, style.name, where))
                done += 1
                continue
            try:
                services.delete_style(style.id, gs)
                self.stdout.write('@@ %s: %s (%s)' % (verb, style.name, where))
                done += 1
            except Exception as exc:
                logger.exception('purge_preview_styles: %s', style.name)
                self.stdout.write('@@ ERROR %s: %s' % (style.name, exc))
                failed += 1

        gs_done = 0
        if options['geoserver'] and not layer_ids:
            db_names = set(Style.objects.filter(name__endswith=PREVIEW_SUFFIX).values_list('name', flat=True))
            for gs in servers.get_servers():
                try:
                    gs_styles = gs.getGsconfig().get_styles()
                except Exception as exc:
                    self.stdout.write('@@ ERROR GeoServer %s: %s' % (gs.name, exc))
                    failed += 1
                    continue
                for gs_style in gs_styles:
                    name = getattr(gs_style, 'name', '') or ''
                    if getattr(gs_style, 'workspace', None) or not name.endswith(PREVIEW_SUFFIX) or name in db_names:
                        continue
                    if apply_:
                        try:
                            gs.deleteStyle(name)
                        except Exception as exc:
                            self.stdout.write('@@ ERROR GeoServer %s: %s' % (name, exc))
                            failed += 1
                            continue
                    self.stdout.write('@@ %s en GeoServer %s: %s' % (verb, gs.name, name))
                    gs_done += 1

        if apply_ and (done or gs_done):
            for gs in servers.get_servers():
                try:
                    gs.reload_nodes()
                except Exception:
                    pass

        self.stdout.write('@@ Resumen: %d de la BD y %d solo de GeoServer %s; %d errores%s'
                          % (done, gs_done, 'borrados' if apply_ else 'por borrar', failed,
                             '' if apply_ else ' (sin --apply no se ha borrado nada)'))
