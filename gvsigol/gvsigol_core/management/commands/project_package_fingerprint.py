# -*- coding: utf-8 -*-
"""Huella de un proyecto para comprobar una exportación/importación de ida y vuelta.

Uso (en el servidor de origen y en el de destino):

    python manage.py project_package_fingerprint <id_proyecto> -o origen.json
    python manage.py project_package_fingerprint <id_proyecto_importado> -o destino.json
    python manage.py project_package_fingerprint --compare origen.json destino.json

También se pueden comparar directamente dos proyectos del mismo servidor:

    python manage.py project_package_fingerprint <id_origen> --against <id_importado>

Sale con código 1 si hay diferencias. Solo lee: no modifica nada.
"""
import json
import sys

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Huella comparable de un proyecto (verificación de exportar/importar).'

    def add_arguments(self, parser):
        parser.add_argument('project_id', nargs='?', type=int)
        parser.add_argument('-o', '--output', help='Fichero JSON donde guardar la huella.')
        parser.add_argument('--against', type=int, help='Id de otro proyecto del mismo servidor con el que comparar.')
        parser.add_argument('--compare', nargs=2, metavar=('ORIGEN', 'DESTINO'),
                            help='Compara dos huellas JSON guardadas antes.')
        parser.add_argument('--no-counts', action='store_true',
                            help='No contar entidades (más rápido con tablas grandes).')

    def _report(self, diffs):
        if not diffs:
            self.stdout.write(self.style.SUCCESS('Sin diferencias.'))
            return
        self.stdout.write(self.style.WARNING('%d diferencias:' % len(diffs)))
        for d in diffs:
            self.stdout.write('  - %s' % d)
        sys.exit(1)

    def handle(self, *args, **opts):
        from gvsigol_core.models import Project
        from gvsigol_core.project_package.fingerprint import compare_fingerprints, project_fingerprint

        if opts['compare']:
            a_path, b_path = opts['compare']
            with open(a_path, 'r', encoding='utf-8') as fa, open(b_path, 'r', encoding='utf-8') as fb:
                self._report(compare_fingerprints(json.load(fa), json.load(fb)))
            return

        pid = opts['project_id']
        if not pid:
            raise CommandError('Indica el id del proyecto o --compare ORIGEN DESTINO.')
        with_counts = not opts['no_counts']
        try:
            source = project_fingerprint(Project.objects.get(id=pid), with_counts=with_counts)
        except Project.DoesNotExist:
            raise CommandError('No existe el proyecto %s' % pid)

        if opts['against']:
            try:
                target = project_fingerprint(Project.objects.get(id=opts['against']), with_counts=with_counts)
            except Project.DoesNotExist:
                raise CommandError('No existe el proyecto %s' % opts['against'])
            self._report(compare_fingerprints(source, target))
            return

        text = json.dumps(source, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        if opts['output']:
            with open(opts['output'], 'w', encoding='utf-8') as fh:
                fh.write(text)
            self.stdout.write('Huella guardada en %s' % opts['output'])
        else:
            self.stdout.write(text)
