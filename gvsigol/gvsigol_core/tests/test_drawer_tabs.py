# -*- coding: utf-8 -*-
"""Pestañas del panel lateral del visor que se pueden ocultar por proyecto (Project.hidden_drawer_tabs)."""
import json
from types import SimpleNamespace

from django.http import QueryDict
from django.test import SimpleTestCase

from gvsigol_core import utils


class DrawerTabsTests(SimpleTestCase):

    def test_proyecto_sin_valor_muestra_todas(self):
        for raw in (None, '', 'roto', '{"a": 1}', '[]'):
            self.assertEqual(utils.get_hidden_drawer_tabs(SimpleNamespace(hidden_drawer_tabs=raw)), [])
        # Objetos sin el atributo (p. ej. un core antiguo)
        self.assertEqual(utils.get_hidden_drawer_tabs(SimpleNamespace()), [])

    def test_lectura_normalizada(self):
        project = SimpleNamespace(hidden_drawer_tabs=json.dumps(['markers', 'desconocida', 'layers']))
        self.assertEqual(utils.get_hidden_drawer_tabs(project), ['layers', 'markers'])
        self.assertEqual(utils.parse_hidden_drawer_tabs(['details']), ['details'])

    def test_normalizar_json(self):
        self.assertIsNone(utils.normalize_hidden_drawer_tabs_json(None))
        self.assertIsNone(utils.normalize_hidden_drawer_tabs_json(['otra']))
        self.assertEqual(json.loads(utils.normalize_hidden_drawer_tabs_json('["legend", "details"]')),
                         ['legend', 'details'])

    def test_desde_el_formulario(self):
        todas = QueryDict('drawer_tab_layers=on&drawer_tab_legend=on&drawer_tab_details=on&drawer_tab_markers=on')
        self.assertIsNone(utils.hidden_drawer_tabs_from_post(todas))
        algunas = QueryDict('drawer_tab_layers=on&drawer_tab_legend=on')
        self.assertEqual(json.loads(utils.hidden_drawer_tabs_from_post(algunas)), ['details', 'markers'])
        self.assertEqual(json.loads(utils.hidden_drawer_tabs_from_post(QueryDict(''))), list(utils.DRAWER_TABS))
