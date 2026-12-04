# -*- coding: utf-8 -*-
'''Opciones del mapa guía del proyecto (Project.overview_options): normalización y formulario.'''
import json

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from gvsigol_core.models import Project
from gvsigol_core.views import _overview_options_from_post


class OverviewOptionsNormalizeTests(SimpleTestCase):

    def test_vacio_da_valores_por_defecto(self):
        for raw in (None, '', '   ', '{}', 'no es json', '[1, 2]', 42):
            self.assertEqual(Project.normalize_overview_options(raw), Project.OVERVIEW_DEFAULTS)

    def test_valores_validos_se_conservan(self):
        raw = {'enabled': False, 'initial': 'closed', 'source': 'active_base', 'size': 'l'}
        self.assertEqual(Project.normalize_overview_options(json.dumps(raw)), raw)
        self.assertEqual(Project.normalize_overview_options(raw), raw)

    def test_valores_desconocidos_toman_el_por_defecto(self):
        raw = {'enabled': 'no', 'initial': 'medio', 'source': 'google', 'size': 'xl', 'extra': 1}
        self.assertEqual(Project.normalize_overview_options(raw), Project.OVERVIEW_DEFAULTS)

    def test_proyecto_sin_opciones(self):
        self.assertEqual(Project(overview_options=None).get_overview_options(), Project.OVERVIEW_DEFAULTS)


class OverviewOptionsFormTests(SimpleTestCase):

    def setUp(self):
        self.factory = RequestFactory()

    def test_formulario_sin_bloque_no_toca_las_opciones(self):
        request = self.factory.post('/', {'name': 'x'})
        self.assertIsNone(_overview_options_from_post(request))

    def test_interruptor_apagado(self):
        request = self.factory.post('/', {
            'overview_options_form': '1',
            'overview_initial': 'closed',
            'overview_source': 'osm',
            'overview_size': 's',
        })
        self.assertEqual(json.loads(_overview_options_from_post(request)),
                         {'enabled': False, 'initial': 'closed', 'source': 'osm', 'size': 's'})

    def test_valores_manipulados_se_normalizan(self):
        request = self.factory.post('/', {
            'overview_options_form': '1',
            'overview_enabled': 'on',
            'overview_source': '<script>',
            'overview_size': 'xxl',
        })
        self.assertEqual(json.loads(_overview_options_from_post(request)), Project.OVERVIEW_DEFAULTS)

    def test_plantilla_marca_las_opciones_guardadas(self):
        ov = {'enabled': False, 'initial': 'closed', 'source': 'active_base', 'size': 'l'}
        html = render_to_string('project_overview_options.html', {'ov': ov})
        self.assertIn('name="overview_options_form" value="1"', html)
        self.assertNotIn('id="overview_enabled" checked', html)
        self.assertIn('value="active_base" selected', html)
        self.assertIn('value="closed" selected', html)
        self.assertIn('value="l" selected', html)

    def test_plantilla_sin_opciones_muestra_los_valores_por_defecto(self):
        html = render_to_string('project_overview_options.html', {})
        self.assertIn('id="overview_enabled" checked', html)
        self.assertIn('value="layer" selected', html)
        self.assertIn('value="open" selected', html)
        self.assertIn('value="m" selected', html)
