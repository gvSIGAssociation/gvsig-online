# -*- coding: utf-8 -*-
'''Herramientas del proyecto: plugins ocultos (APIs...) fuera de la lista y siempre activos.'''
import json
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from gvsigol import settings as gol_settings
from gvsigol_core import utils


def _app(name, verbose_name=None, **extra):
    label = name.split('.')[-1]
    return SimpleNamespace(name=name, label=label, verbose_name=verbose_name or label.title(), **extra)


APPS = [
    _app('gvsigol_core'),
    _app('gvsigol_plugin_projectapi', 'API Rest de gvsig Online'),
    _app('gvsigol_plugin_print', 'Imprimir'),
    _app('gvsigol_plugin_dashboard', 'Plugin Dashboard'),
    _app('gvsigol_plugin_importvector', 'Plugin for importing vector files'),
    _app('gvsigol_plugin_sin_nombre'),
    _app('gvsigol_plugin_declarado', 'Declarado', project_tool=False),
]


class ProjectToolsTests(SimpleTestCase):

    def setUp(self):
        patches = [
            mock.patch.object(utils.apps.apps, 'get_app_configs', return_value=APPS),
            mock.patch.object(gol_settings, 'HIDDEN_PROJECT_TOOLS',
                              ['gvsigol_plugin_projectapi', 'gvsigol_plugin_no_instalado'], create=True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_ocultos(self):
        self.assertEqual(sorted(utils.get_hidden_plugin_names()),
                         ['gvsigol_plugin_declarado', 'gvsigol_plugin_projectapi'])

    def test_lista_sin_ocultos_con_titulos_legibles_y_ordenada(self):
        tools = utils.get_plugin_tools(False)
        self.assertEqual([t['title'] for t in tools],
                         ['Dashboard', 'Imprimir', 'Plugin for importing vector files', 'Sin nombre'])
        self.assertEqual(tools[1]['description'], 'gvsigol_plugin_print')
        self.assertFalse(any(t['checked'] for t in tools))
        json.dumps(tools)

    def test_normalizar_fuerza_y_anade_ocultos(self):
        stored = [
            {'name': 'gvsigol_tool_zoom', 'checked': True},
            {'name': 'gvsigol_plugin_projectapi', 'checked': False, 'title': 'x', 'description': 'y'},
            {'name': 'gvsigol_plugin_print', 'checked': False},
        ]
        result = utils.normalize_project_tools(stored)
        by_name = {t['name']: t for t in result}
        self.assertTrue(by_name['gvsigol_plugin_projectapi']['checked'])
        self.assertEqual(by_name['gvsigol_plugin_projectapi']['title'], 'x')
        self.assertTrue(by_name['gvsigol_plugin_declarado']['checked'])
        self.assertFalse(by_name['gvsigol_plugin_print']['checked'])
        self.assertNotIn('gvsigol_plugin_no_instalado', by_name)
        # No modifica la lista recibida
        self.assertFalse(stored[1]['checked'])

    def test_normalizar_json(self):
        raw = json.dumps([{'name': 'gvsigol_plugin_print', 'checked': True}])
        names = [t['name'] for t in json.loads(utils.normalize_project_tools_json(raw)) if t['checked']]
        self.assertEqual(sorted(names), ['gvsigol_plugin_declarado', 'gvsigol_plugin_print',
                                         'gvsigol_plugin_projectapi'])
        for raw in ('no es json', '{"a": 1}'):
            self.assertEqual(utils.normalize_project_tools_json(raw), raw)

    def test_plugins_activos_del_proyecto(self):
        project = SimpleNamespace(tools=json.dumps([
            {'name': 'gvsigol_tool_zoom', 'checked': True},
            {'name': 'gvsigol_plugin_print', 'checked': False},
        ]))
        self.assertEqual(utils.get_project_tool_names(project),
                         ['gvsigol_tool_zoom', 'gvsigol_plugin_projectapi', 'gvsigol_plugin_declarado'])
        self.assertEqual(sorted(utils.get_enabled_plugins(project)),
                         ['gvsigol_plugin_declarado', 'gvsigol_plugin_projectapi'])
        self.assertEqual(utils.get_project_tool_names(SimpleNamespace(tools='roto')),
                         ['gvsigol_plugin_projectapi', 'gvsigol_plugin_declarado'])

    def test_proyecto_sin_herramientas_guardadas(self):
        # Proyectos antiguos (tools vacío): todas las herramientas del core activas, como el visor clásico
        core = [t['name'] for t in utils.get_core_tools(True)]
        for tools in (None, ''):
            self.assertEqual(utils.get_project_tool_names(SimpleNamespace(tools=tools)),
                             core + ['gvsigol_plugin_projectapi', 'gvsigol_plugin_declarado'])
        # Con todas las del core desmarcadas no se activa ninguna
        project = SimpleNamespace(tools=json.dumps([{'name': n, 'checked': False} for n in core]))
        self.assertEqual(utils.get_project_tool_names(project),
                         ['gvsigol_plugin_projectapi', 'gvsigol_plugin_declarado'])
