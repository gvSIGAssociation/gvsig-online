# -*- coding: utf-8 -*-
'''
Tests de los fallos de los editores clásicos (fase 4 de la revisión de 12/2026): «Contiene»,
intervalos sin solape, escala 0, condiciones incompletas, tabla de color (ColorMap huérfanos y
escala), escala propia de las reglas y geometría del mapa de calor. GeoServer simulado.
'''
import json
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
