# -*- coding: utf-8 -*-
'''
Tests de los fallos de los editores clásicos (fase 4 de la revisión de 12/2026): «Contiene»,
intervalos sin solape, escala 0, condiciones incompletas, tabla de color (ColorMap huérfanos y
escala), escala propia de las reglas y geometría del mapa de calor. GeoServer simulado.
'''
import json
import os
import re
from unittest import mock

from django.test import SimpleTestCase, TestCase

from gvsigol_services.models import Layer
from gvsigol_symbology import services_color_table, services_map_heat, sld_builder, utils
from gvsigol_symbology.models import ColorMap, ColorMapEntry, Rule, Style, StyleLayer
from gvsigol_symbology.sld import like_pattern
from gvsigol_symbology.tests import POLYGON_GEOM, _layer, _poly, _rule, _style


class LikePatternTest(SimpleTestCase):

    def test_contains_wraps_and_escapes(self):
        self.assertEqual(like_pattern('abc'), '%abc%')
        self.assertEqual(like_pattern('C.Val!x'), '%C!.Val!!x%')
        self.assertEqual(like_pattern(5), '%5%')
        self.assertEqual(like_pattern(None), '%%')

    def test_manual_pattern_kept(self):
        self.assertEqual(like_pattern('ab%'), 'ab%')


class _Build(TestCase):
    def build(self, style):
        with mock.patch.object(utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            sld = sld_builder.build_sld(_layer(), style)
        return sld.decode('utf-8') if isinstance(sld, bytes) else sld


class SldFiltersTest(_Build):

    def test_like_has_wildcards(self):
        style = _style('f4_like', 'EX')
        _poly(_rule(style, 'r', [{'type': 'expression', 'field': 'nombre', 'operation': 'is_like',
                                  'value': 'Val'}]))
        sld = self.build(style)
        self.assertIn('PropertyIsLike wildCard="%" singleChar="." escape="!"', sld)
        self.assertIn('<ogc:Literal>%Val%</ogc:Literal>', sld)

    def test_intervals_do_not_overlap(self):
        style = _style('f4_in', 'IN')
        for i, (v1, v2) in enumerate([(0, 10), (10, 20)]):
            _poly(_rule(style, 'in_%d' % i, {'type': 'is_between', 'field': 'v', 'operation': 'is_between',
                                              'value1': v1, 'value2': v2}, order=i))
        sld = self.build(style)
        self.assertEqual(sld.count('<ogc:PropertyIsLessThan>'), 1)          # [0, 10)
        self.assertEqual(sld.count('<ogc:PropertyIsLessThanOrEqualTo>'), 1)  # [10, 20]

    def test_between_tops_per_field(self):
        rules = [mock.Mock(filter=json.dumps({'operation': 'is_between', 'field': 'a', 'value1': 0, 'value2': v}))
                 for v in (5, 9)] + [mock.Mock(filter='')]
        tops = sld_builder.between_tops(rules)
        self.assertEqual(tops, {'a': 9.0})
        self.assertFalse(sld_builder.between_upper_inclusive({'field': 'a', 'value2': 5}, tops))
        self.assertTrue(sld_builder.between_upper_inclusive({'field': 'a', 'value2': 9}, tops))
        self.assertTrue(sld_builder.between_upper_inclusive({'field': 'a', 'value2': 5}, None))

    def test_zero_maxscale_is_no_limit(self):
        style = _style('f4_scale', 'US')
        _poly(_rule(style, 'r', minscale=0, maxscale=0))
        sld = self.build(style)
        self.assertNotIn('MaxScaleDenominator', sld)
        self.assertNotIn('MinScaleDenominator', sld)

    def test_incomplete_condition_is_ignored(self):
        style = _style('f4_incomplete', 'EX')
        _poly(_rule(style, 'r', [{'type': 'expression', 'field': 'a', 'operation': 'is_equal_to', 'value': '1'},
                                 {'type': 'and'},
                                 {'type': 'expression', 'field': '', 'operation': '', 'value': ''}]))
        sld = self.build(style)  # antes TypeError ('ogc:' + None)
        self.assertIn('<ogc:PropertyName>a</ogc:PropertyName>', sld)


class RuleScaleTest(SimpleTestCase):

    def test_values(self):
        self.assertEqual(utils.rule_scale('5000'), 5000.0)
        self.assertEqual(utils.rule_scale(0), 0.0)
        for empty in ('', None, 'x', -1, '-3'):
            self.assertEqual(utils.rule_scale(empty), -1)


class ColorTableTest(TestCase):

    def setUp(self):
        self.layer = (Layer.objects.filter(external=False, datastore__isnull=False)
                      .select_related('datastore__workspace').order_by('id').first())
        if self.layer is None:
            self.skipTest('No hay capas en la BD')
        self.gs = mock.Mock()
        self.gs.getStyle.return_value = None
        for name in ('updateStyle', 'createStyle', 'createOverwrittenStyle', 'setLayerStyle'):
            getattr(self.gs, name).return_value = True
        self.gs.last_style_error = None

    def _data(self, scale='5000'):
        entries = [{'json': json.dumps({'order': i, 'color': c, 'quantity': q, 'label': str(q), 'opacity': 1}),
                    'order': i} for i, (c, q) in enumerate([('#000000', 0), ('#ffffff', 10)])]
        return {'name': utils.style_name_prefix(self.layer) + 'f4ct', 'title': 'CT', 'is_default': False,
                'minscale': '', 'maxscale': scale,
                'rule': {'name': 'r', 'title': 'r', 'filter': '', 'minscale': -1, 'maxscale': -1, 'order': 0},
                'entries': entries}

    def test_update_does_not_leave_color_maps_and_keeps_scale(self):
        with mock.patch.object(sld_builder, 'build_sld', return_value='SLD'):
            style = services_color_table.create_style(None, self._data(), self.layer, self.gs)
            self.assertIsNotNone(style)
            maps = ColorMap.objects.count()
            entries = ColorMapEntry.objects.count()
            for _ in range(3):
                self.assertIsNotNone(services_color_table.update_style(None, self._data('8000'), self.layer,
                                                                       self.gs, style))
        self.assertEqual(ColorMap.objects.count(), maps)          # antes, +1 por guardado
        self.assertEqual(ColorMapEntry.objects.count(), entries)
        style.refresh_from_db()
        self.assertEqual((style.minscale, style.maxscale), (-1, 8000))
        self.assertEqual(Rule.objects.get(style=style).maxscale, 8000)

    def test_create_saves_style_scale(self):
        with mock.patch.object(sld_builder, 'build_sld', return_value='SLD'):
            style = services_color_table.create_style(None, self._data(), self.layer, self.gs)
        style.refresh_from_db()
        self.assertEqual(style.maxscale, 5000)

    def test_missing_scale_keys_use_rule(self):
        data = self._data()
        del data['minscale'], data['maxscale']
        data['rule']['maxscale'] = 3000
        self.assertEqual(services_color_table._scales(data, data['rule']), (-1, 3000.0))


class MapHeatGeometryTest(SimpleTestCase):
    SLD = ('<RasterSymbolizer><Geometry>\n<ogc:PropertyName>wkb_geometry</ogc:PropertyName></Geometry>'
           '<ColorMap/></RasterSymbolizer>')

    def test_replaces_fixed_geometry(self):
        with mock.patch.object(utils, 'get_geometry_field', return_value={'field_name': 'geom', 'field_type': 'POINT'}):
            self.assertIn('<ogc:PropertyName>geom</ogc:PropertyName>',
                          services_map_heat._with_layer_geometry(self.SLD, mock.Mock()))

    def test_keeps_sld_when_unknown(self):
        with mock.patch.object(utils, 'get_geometry_field', side_effect=Exception('sin BD')):
            self.assertEqual(services_map_heat._with_layer_geometry(self.SLD, mock.Mock()), self.SLD)
        for found in ('', {'field_name': 'wkb_geometry', 'field_type': 'POINT'}):
            with mock.patch.object(utils, 'get_geometry_field', return_value=found):
                self.assertEqual(services_map_heat._with_layer_geometry(self.SLD, mock.Mock()), self.SLD)


class AdminErrorMessagesTest(SimpleTestCase):
    '''F8.1: los errores salen en el aviso del tema con el mensaje del servidor, no en alert().'''

    BASE = os.path.dirname(os.path.abspath(__file__))

    def _sources(self):
        for folder, ext in (('templates', '.html'), (os.path.join('static', 'js', 'lib', 'symbology'), '.js')):
            path = os.path.join(self.BASE, folder)
            for name in sorted(os.listdir(path)):
                if name.endswith(ext):
                    with open(os.path.join(path, name), encoding='utf-8') as f:
                        yield name, f.read()

    def test_no_alert_calls(self):
        offenders = []
        for name, src in self._sources():
            for line in src.splitlines():
                code = line.strip()
                if code.startswith('//'):
                    continue
                if re.search(r'(?<![\w.$])alert\(', code):
                    offenders.append('%s: %s' % (name, code))
        self.assertEqual(offenders, [])

    def test_helper_in_both_base_templates(self):
        for name in ('base_symbology.html', 'base_symbology_compress.html'):
            with open(os.path.join(self.BASE, 'templates', name), encoding='utf-8') as f:
                src = f.read()
            with self.subTest(name):
                self.assertIn('function symbologyShowError(source)', src)
                self.assertIn('function symbologyErrorMessage(source)', src)
                self.assertIn("messageBox.show('error', symbologyErrorMessage(source))", src)


class ThemeColorsTest(SimpleTestCase):
    '''F8.2: sin colores de interfaz fijos en línea en los editores clásicos ni el azul de un skin.'''

    BASE = os.path.dirname(os.path.abspath(__file__))
    JS = ('Rule.js', 'Expressions.js', 'TextSymbolizer.js', 'ClusteredPoints.js')

    def _read(self, *parts):
        with open(os.path.join(self.BASE, *parts), encoding='utf-8') as f:
            return f.read()

    def test_no_inline_interface_colors_in_rule_editors(self):
        for name in self.JS:
            src = self._read('static', 'js', 'lib', 'symbology', name)
            with self.subTest(name):
                self.assertEqual(re.findall(r'style="[^"]*color:\s*(?:red|#3c8dbc|#f56954|#bbb)', src), [])

    def test_icon_buttons_have_accessible_names(self):
        src = self._read('static', 'js', 'lib', 'symbology', 'Rule.js')
        for button in re.findall(r"<button[^>]*btn-box-tool[^>]*>", src):
            with self.subTest(button[:60]):
                self.assertIn('aria-label=', button)


class AdminWithoutAiStyleTest(SimpleTestCase):
    '''«Sugerir con IA» se quitó de la administración: solo lo ofrece el editor de simbología del visor
    (editor_service.ai_style, que sigue usando gvsigol_core.ai_assist).'''

    BASE = os.path.dirname(os.path.abspath(__file__))
    TEMPLATES = ('select_legend_type.html', 'unique_symbol_add.html', 'unique_values_add.html',
                 'intervals_add.html', 'unique_symbol_update.html', 'unique_values_update.html',
                 'intervals_update.html')
    GONE = (('templates', '_ai_style_modal.html'), ('templates', '_ai_style_scripts.html'),
            ('static', 'js', 'lib', 'symbology', 'AiStyleAssist.js'))

    def _read(self, *parts):
        with open(os.path.join(self.BASE, *parts), encoding='utf-8') as f:
            return f.read()

    def test_files_removed(self):
        for parts in self.GONE:
            with self.subTest(parts[-1]):
                self.assertFalse(os.path.exists(os.path.join(self.BASE, *parts)))

    def test_templates_without_assistant(self):
        for name in self.TEMPLATES:
            src = self._read('templates', name)
            with self.subTest(name):
                for token in ('ai_style', 'GolAiStyle', 'gol-ai-style', 'Suggest with AI'):
                    self.assertNotIn(token, src)

    def test_views_and_css_without_assistant(self):
        self.assertNotIn('ai_style', self._read('views.py'))
        self.assertNotIn('ai_assist', self._read('views.py'))
        self.assertNotIn('gol-ai-style', self._read('static', 'css', 'symbology.css'))

    def test_viewer_editor_keeps_assistant(self):
        from gvsigol_symbology import editor_service
        self.assertTrue(callable(editor_service.ai_style))


class IntervalsNullClassTest(_Build):
    '''F8.3: «Intervalos» genera también la clase «Sin valor» (is_null), como «Valores únicos».'''

    def _intervals_with_null(self, name):
        style = _style(name, 'IN')
        for i, (v1, v2) in enumerate([(0, 10), (10, 20)]):
            _poly(_rule(style, 'in_%d' % i, {'type': 'is_between', 'field': 'v', 'operation': 'is_between',
                                              'value1': v1, 'value2': v2}, order=i))
        _poly(_rule(style, 'no_value', {'operation': 'is_null', 'field': 'v'}, order=2))
        return style

    def test_sld_paints_nulls_and_keeps_ranges(self):
        sld = self.build(self._intervals_with_null('f8_in_null'))
        self.assertEqual(sld.count('<ogc:PropertyIsNull>'), 1)
        # La clase de nulos no cambia los extremos: [0, 10) y [10, 20] como sin ella
        self.assertEqual(sld.count('<ogc:PropertyIsLessThan>'), 1)
        self.assertEqual(sld.count('<ogc:PropertyIsLessThanOrEqualTo>'), 1)

    def test_null_rule_detection(self):
        rules = {r.name: r for r in Rule.objects.filter(style=self._intervals_with_null('f8_in_null2'))}
        self.assertTrue(utils.is_null_rule(rules['no_value']))
        self.assertFalse(utils.is_null_rule(rules['in_0']))
        self.assertTrue(utils.is_null_rule(mock.Mock(filter=json.dumps([{'operation': 'is_null', 'field': 'v'}]))))
        self.assertFalse(utils.is_null_rule(mock.Mock(filter='')))
        self.assertFalse(utils.is_null_rule(mock.Mock(filter='{no json')))
