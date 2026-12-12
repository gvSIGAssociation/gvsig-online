# -*- coding: utf-8 -*-
"""Pasa los proveedores que dependen de Solr a los que no lo necesitan.

Sin --apply solo muestra lo que haría. No toca Solr ni las tablas del almacén, salvo para crear el
índice de búsqueda que usa «Simple geocoder».
"""
import json

from django.core.management.base import BaseCommand

from gvsigol_plugin_geocoding import settings
from gvsigol_plugin_geocoding.models import OBSOLETE_TYPES, Provider
from gvsigol_plugin_geocoding.postgres_index import create_search_index


class Command(BaseCommand):
    help = "Migra los proveedores de Solr: 'user' a 'postgres' y, con --cartociudad, 'cartociudad' a 'new_cartociudad'"

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Aplica los cambios (por defecto, solo los muestra)')
        parser.add_argument('--cartociudad', action='store_true',
                            help='Incluye los de CartoCiudad, que pasarán a usar el servicio web del IGN')

    def handle(self, *args, **options):
        providers = Provider.objects.filter(type__in=OBSOLETE_TYPES).order_by('order')
        if not providers:
            self.stdout.write('No hay proveedores de Solr.')
        for provider in providers:
            name = 'Proveedor %s (%s, «%s»)' % (provider.pk, provider.type, provider.category or '')
            if provider.type == 'user':
                self.migrate_user(provider, name, options['apply'])
            elif options['cartociudad']:
                self.migrate_cartociudad(provider, name, options['apply'])
            else:
                self.stdout.write('%s: sin cambios. Usa --cartociudad para pasarlo al servicio web del IGN.' % name)
        if providers and not options['apply']:
            self.stdout.write('Simulación: no se ha cambiado nada. Usa --apply para aplicarlo.')

    def migrate_user(self, provider, name, apply):
        if provider.is_broken:
            self.stderr.write('%s: su almacén de datos no existe; no se migra.' % name)
            return
        if apply:
            try:
                create_search_index(provider)
            except Exception as e:
                self.stderr.write('%s: no se migra, falla el índice de búsqueda: %s' % (name, e))
                return
            provider.type = 'postgres'
            provider.save()
        self.stdout.write('%s: pasa a «Simple geocoder» con la misma tabla y los mismos proyectos.' % name)

    def migrate_cartociudad(self, provider, name, apply):
        if Provider.objects.filter(type='new_cartociudad').exists():
            self.stderr.write('%s: ya hay un proveedor del servicio web de CartoCiudad; asígnale los proyectos '
                              'de este y bórralo desde la administración.' % name)
            return
        if apply:
            provider.type = 'new_cartociudad'
            provider.params = json.dumps(settings.GEOCODING_PROVIDER['new_cartociudad'])
            provider.save()
        self.stdout.write('%s: pasa al servicio web del IGN, que necesita salida a internet.' % name)
        if settings.CARTOCIUDAD_INE_MUN_FILTER:
            self.stdout.write('  El filtro por municipios (%s) no se traslada: indícalo en los parámetros.'
                              % settings.CARTOCIUDAD_INE_MUN_FILTER)
