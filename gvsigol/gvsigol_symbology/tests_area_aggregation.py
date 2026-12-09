# -*- coding: utf-8 -*-
'''
Tests sin BD de la agrupación por áreas (area_aggregation.py y services_area_aggregation.py).

    python manage.py test gvsigol_symbology.tests_area_aggregation
'''
import json

from django.test import SimpleTestCase

from . import area_aggregation as ag
from .services_area_aggregation import all_rules


def level(**kw):
    base = {'zone_layer_id': 1, 'zone_key': 'cod'}
    base.update(kw)
    return base


class NormalizeTests(SimpleTestCase):

    def test_defaults(self):
        c = ag.normalize({'levels': [level()]})
        self.assertEqual(c['version'], 1)
        self.assertEqual(c['operation'], 'count')
        self.assertIsNone(c['value_field'])
        self.assertEqual(c['classification']['breaks_mode'], 'fixed')
        self.assertEqual(c['classification']['classes'], 5)
        self.assertEqual(len(c['classification']['colors']), 5)
        self.assertEqual(c['levels'][0]['spatial_relation'], 'intersects')
        self.assertIsNone(c['levels'][0]['min_scale'])

    def test_field_join_drops_spatial_relation(self):
        c = ag.normalize({'levels': [level(point_key='cd_mun', spatial_relation='within')]})
        self.assertIsNone(c['levels'][0]['spatial_relation'])

    def test_accepts_json_text_and_normalizes_values(self):
        raw = json.dumps({'operation': 'sum', 'value_field': 'pop', 'fill_opacity': '0.5',
                          'classification': {'classes': 3, 'colors': ['#AABBCC', '#000000', '#ffffff']},
                          'levels': [level(min_scale='250000', max_scale=-1)]})
        c = ag.normalize(raw)
        self.assertEqual(c['value_field'], 'pop')
        self.assertEqual(c['fill_opacity'], 0.5)
        self.assertEqual(c['classification']['colors'][0], '#aabbcc')
        self.assertEqual(c['levels'][0]['min_scale'], 250000)
        self.assertIsNone(c['levels'][0]['max_scale'])

    def test_count_ignores_value_field(self):
        c = ag.normalize({'operation': 'count', 'value_field': 'pop', 'levels': [level()]})
        self.assertIsNone(c['value_field'])

    def test_errors(self):
        bad = [
            None, 'x', {'levels': []},
            {'operation': 'median', 'levels': [level()]},
            {'operation': 'sum', 'levels': [level()]},
            {'levels': [level(zone_key='cod; drop table x')]},
            {'levels': [level(point_key='a b')]},
            {'levels': [level(zone_layer_id='abc')]},
            {'levels': [level(min_scale=5000, max_scale=1000)]},
            {'levels': [level(spatial_relation='touches')]},
            {'classification': {'classes': 12}, 'levels': [level()]},
            {'classification': {'classes': 3, 'colors': ['#000000']}, 'levels': [level()]},
            {'classification': {'colors': ['red'] * 5}, 'levels': [level()]},
            {'classification': {'method': 'random'}, 'levels': [level()]},
            {'levels': [level()] * (ag.MAX_LEVELS + 1)},
        ]
        for raw in bad:
            with self.assertRaises(ag.AggregationError, msg=repr(raw)):
                ag.normalize(raw)


class ScaleTests(SimpleTestCase):

    def setUp(self):
        self.config = ag.normalize({'levels': [
            level(min_scale=2000000),
            level(min_scale=250000, max_scale=2000000),
        ]})

    def test_level_for_scale(self):
        self.assertEqual(ag.level_for_scale(self.config, 5000000), 0)
        self.assertEqual(ag.level_for_scale(self.config, 2000000), 0)
        self.assertEqual(ag.level_for_scale(self.config, 1999999), 1)
        self.assertEqual(ag.level_for_scale(self.config, 250000), 1)
        self.assertIsNone(ag.level_for_scale(self.config, 100000))

    def test_points_only_closer_than_every_level(self):
        self.assertEqual(ag.points_max_scale(self.config), 250000)
        unbounded = ag.normalize({'levels': [level(max_scale=100000)]})
        self.assertEqual(ag.points_max_scale(unbounded), ag.NEVER_SCALE)

    def test_service_forces_rule_scales(self):
        data = {'name': 's', 'rules': [{'rule': {'name': 'r', 'minscale': 5, 'maxscale': 9}, 'symbolizers': []}]}
        out = all_rules(data, self.config)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['rule']['minscale'], -1)
        self.assertEqual(out[0]['rule']['maxscale'], 250000)
        self.assertEqual(data['rules'][0]['rule']['maxscale'], 9)  # no modifica la entrada
        preview = all_rules(data, None)
        self.assertEqual(preview[0]['rule']['maxscale'], -1)


class ClusterTests(SimpleTestCase):
    '''Nivel de agrupación de puntos cercanos (type cluster).'''

    def levels(self, **kw):
        cluster = {'type': 'cluster', 'min_scale': 50000, 'max_scale': 250000}
        cluster.update(kw)
        return [level(min_scale=2000000), level(min_scale=250000, max_scale=2000000), cluster]

    def test_zone_levels_by_default(self):
        c = ag.normalize({'levels': [level()]})
        self.assertEqual(c['levels'][0]['type'], ag.LEVEL_ZONES)
        self.assertIsNone(ag.cluster_level(c))

    def test_normalize(self):
        c = ag.normalize({'levels': self.levels(cell_size='60', zone_layer_id=4, breaks=[2, 5, 9])})
        self.assertEqual(c['levels'][2], {'type': 'cluster', 'title': '', 'cell_size': 60, 'min_scale': 50000,
                                          'max_scale': 250000, 'breaks': [2, 5, 9]})
        self.assertIs(ag.cluster_level(c), c['levels'][2])
        self.assertEqual(ag.points_max_scale(c), 50000)
        self.assertEqual(ag.level_for_scale(c, 100000), 2)
        bad = ag.normalize({'levels': self.levels(breaks=[1, 'x'])})
        self.assertEqual(bad['levels'][2]['breaks'], [])

    def test_errors(self):
        for kw in ({'min_scale': None}, {'min_scale': 0}, {'cell_size': 1},
                   {'max_scale': 300000},  # se solapa con el nivel 2
                   {'min_scale': 300000, 'max_scale': 400000}):
            with self.assertRaises(ag.AggregationError, msg=repr(kw)):
                ag.normalize({'levels': self.levels(**kw)})
        with self.assertRaises(ag.AggregationError):  # solo una agrupación
            ag.normalize({'levels': self.levels() + [{'type': 'cluster', 'min_scale': 1000, 'max_scale': 5000}]})

    def test_classes_use_classification_colors(self):
        c = ag.normalize({'classification': {'classes': 3, 'colors': ['#ffffcc', '#41b6c4', '#253494']},
                          'levels': self.levels(breaks=[2, 4, 10, 30])})
        self.assertEqual(ag.cluster_classes(c, c['levels'][2]),
                         [(2, 4, '#ffffcc'), (4, 10, '#41b6c4'), (10, None, '#253494')])
        # Menos clases que colores: se reparten a lo largo de la rampa
        few = ag.cluster_classes(c, dict(c['levels'][2], breaks=[2, 7, 7]))
        self.assertEqual(few, [(2, 7, '#ffffcc'), (7, None, '#253494')])
        self.assertEqual(ag.cluster_classes(c, dict(c['levels'][2], breaks=[])), [(2, None, '#ffffcc')])

    def test_rules(self):
        config = ag.normalize({'classification': {'classes': 3, 'colors': ['#ffffcc', '#41b6c4', '#253494']},
                               'levels': self.levels(breaks=[2, 4, 10, 30])})
        mark = {'type': 'MarkSymbolizer', 'order': 0, 'json': '{}'}
        text = {'type': 'TextSymbolizer', 'order': 1, 'json': '{}'}
        data = {'name': 's', 'title': 'Localidades', 'rules': [
            {'rule': {'name': 'rule_0'}, 'symbolizers': [mark, text]},
            {'rule': {'name': 'agcluster_group'}, 'symbolizers': []},  # una vieja generada: se ignora
        ]}
        out = all_rules(data, config)
        self.assertEqual([r['rule']['name'] for r in out],
                         ['rule_0', 'agcluster_single', 'agcluster_c0', 'agcluster_c1', 'agcluster_c2'])
        self.assertEqual(out[0]['rule']['maxscale'], 50000)
        for r in out[1:]:
            self.assertEqual((r['rule']['minscale'], r['rule']['maxscale']), (50000, 250000))
        self.assertEqual([s['type'] for s in out[1]['symbolizers']], ['MarkSymbolizer'])
        self.assertEqual([r['rule']['title'] for r in out[2:]], ['2 - 3', '4 - 9', '>= 10'])
        self.assertEqual(out[4]['rule']['filter'], [{'type': 'expression', 'field': 'count',
                                                     'operation': 'is_greater_than_or_equal_to', 'value': '10'}])
        fills = [json.loads(r['symbolizers'][1]['json'])['fill'] for r in out[2:]]
        self.assertEqual(fills, ['#ffffcc', '#41b6c4', '#253494'])
        # Número oscuro sobre el color claro, blanco sobre el oscuro
        self.assertEqual(json.loads(out[2]['symbolizers'][0]['json'])['fill'], '#222222')
        self.assertEqual(json.loads(out[4]['symbolizers'][0]['json'])['fill'], '#ffffff')


class BreaksTests(SimpleTestCase):

    def test_equal(self):
        self.assertEqual(ag.compute_breaks(range(1, 11), 'equal', 5), [1, 2.8, 4.6, 6.4, 8.2, 10])

    def test_quantile(self):
        self.assertEqual(ag.compute_breaks(range(1, 11), 'quantile', 5), [1, 3, 5, 7, 9, 10])

    def test_jenks_finds_natural_groups(self):
        values = [1, 1, 2, 2, 3, 10, 11, 12, 30, 31, 33, 50, 51, 52, 90, 95]
        self.assertEqual(ag.compute_breaks(values, 'jenks', 5), [1, 10, 30, 50, 90, 95])
        self.assertEqual(ag.compute_breaks(values, 'jenks', 3), [1, 30, 90, 95])

    def test_jenks_many_values_is_fast(self):
        import random
        import time
        rnd = random.Random(1)
        values = [rnd.choice((2, 2, 2, 3, 3, 4, 5, 8, 13, 30)) for _ in range(20000)] + [500]
        start = time.time()
        breaks = ag.compute_breaks(values, 'jenks', 5)
        self.assertLess(time.time() - start, 5)
        self.assertEqual((breaks[0], breaks[-1]), (2, 500))
        self.assertEqual(breaks, sorted(breaks))

    def test_single_value_top_class_is_kept(self):
        breaks = ag.compute_breaks([1, 2, 3, 4, 5, 6, 194], 'jenks', 3)
        self.assertEqual(breaks[-1], 194)
        self.assertEqual(breaks[-2], 194)
        self.assertEqual(ag.class_index(194, breaks), len(breaks) - 2)

    def test_degenerate(self):
        self.assertEqual(ag.compute_breaks([], 'quantile', 5), [])
        self.assertEqual(ag.compute_breaks([None, None], 'quantile', 5), [])
        self.assertEqual(ag.compute_breaks([4, 4, 4], 'jenks', 5), [4, 4])
        self.assertEqual(ag.compute_breaks([0, 0, 0, 5], 'quantile', 5), [0, 5])

    def test_breaks_are_increasing(self):
        values = [0, 0, 0, 1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 0.5, 7.25]
        for method in ag.METHODS:
            for classes in range(2, 10):
                breaks = ag.compute_breaks(values, method, classes)
                self.assertEqual(breaks[0], 0)
                self.assertEqual(breaks[-1], 233)
                self.assertTrue(all(a < b for a, b in zip(breaks[:-2], breaks[1:-1])), (method, classes, breaks))
                self.assertLessEqual(len(breaks) - 1, classes)

    def test_class_index(self):
        breaks = [0, 10, 20, 30]
        self.assertEqual(ag.class_index(0, breaks), 0)
        self.assertEqual(ag.class_index(9.99, breaks), 0)
        self.assertEqual(ag.class_index(10, breaks), 1)
        self.assertEqual(ag.class_index(30, breaks), 2)
        self.assertEqual(ag.class_index(-5, breaks), 0)
        self.assertIsNone(ag.class_index(None, breaks))
        self.assertIsNone(ag.class_index(3, [3]))


class ColorTests(SimpleTestCase):

    def test_interpolate(self):
        self.assertEqual(ag.interpolate_colors(['#000000', '#ffffff'], 3), ['#000000', '#808080', '#ffffff'])
        self.assertEqual(ag.interpolate_colors(ag.DEFAULT_COLORS, 5), ag.DEFAULT_COLORS)
        self.assertEqual(len(ag.interpolate_colors(ag.DEFAULT_COLORS, 9)), 9)


class SldRoundTripTests(SimpleTestCase):
    '''La configuración viaja dentro del SLD descargado (comentario) y vuelve al importarlo.'''

    SLD = ('<?xml version="1.0" encoding="UTF-8"?><sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld">'
           '<sld:NamedLayer><sld:UserStyle>'
           '<sld:FeatureTypeStyle><sld:Transformation/><sld:Rule><sld:Name>agcluster_c0</sld:Name></sld:Rule></sld:FeatureTypeStyle>'
           '<sld:FeatureTypeStyle><sld:Rule><sld:Name>rule_0</sld:Name></sld:Rule></sld:FeatureTypeStyle>'
           '</sld:UserStyle></sld:NamedLayer></sld:StyledLayerDescriptor>')

    def test_embed_and_read(self):
        config = ag.normalize({'levels': [level(title='Municípios -- «x»')]})
        out = ag.embed_in_sld(self.SLD.encode('utf-8'), config)
        self.assertTrue(out.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!-- gvsigol:area-aggregation:v1 '))
        self.assertEqual(ag.config_from_sld(out), config)
        # Volver a incrustar no duplica el comentario
        self.assertEqual(ag.embed_in_sld(out, config).count('gvsigol:area-aggregation'), 1)
        self.assertIsNone(ag.config_from_sld(self.SLD))
        self.assertIsNone(ag.config_from_sld('<!-- gvsigol:area-aggregation:v1 !!! -->'))
        self.assertEqual(ag.embed_in_sld(self.SLD, None), self.SLD)

    def test_strip_transformations(self):
        out = ag.strip_transformations(self.SLD)
        self.assertNotIn('agcluster_c0', out)
        self.assertIn('rule_0', out)
        self.assertEqual(out.count('FeatureTypeStyle>'), 2)
        self.assertEqual(ag.strip_transformations('<no xml'), '<no xml')


class LayerRefTests(SimpleTestCase):
    '''Exportar / importar proyectos: ids de las capas de zonas (AG) y de los otros niveles (MS).'''

    CONFIG = {
        'levels': [
            {'type': 'cluster'},
            {'type': 'zones', 'zone_layer_id': 77, 'layer_ref': 'ws:municipios'},
            {'type': 'layer', 'layer_id': 221, 'layer_ref': 'ws:regiones'},
            {'type': 'zones', 'zone_layer_id': 5},
        ],
    }

    def test_references(self):
        refs = ag.layer_references(self.CONFIG)
        self.assertEqual([(lvl.get('type'), key) for lvl, key in refs],
                         [('zones', 'zone_layer_id'), ('layer', 'layer_id'), ('zones', 'zone_layer_id')])

    def test_remap(self):
        seen = []

        def resolve(old_id, ref):
            seen.append((old_id, ref))
            return {77: 1077, 221: 1221}.get(old_id)

        config, missing = ag.remap_layer_ids(self.CONFIG, resolve)
        self.assertEqual(seen, [(77, 'ws:municipios'), (221, 'ws:regiones'), (5, None)])
        self.assertEqual(config['levels'][1]['zone_layer_id'], 1077)
        self.assertEqual(config['levels'][2]['layer_id'], 1221)
        # Sin resolver: 0, nunca el id original (aquí podría ser otra capa)
        self.assertEqual(config['levels'][3]['zone_layer_id'], 0)
        self.assertEqual(missing, ['5'])
        # No modifica la original
        self.assertEqual(self.CONFIG['levels'][1]['zone_layer_id'], 77)

    def test_layer_ref_not_saved(self):
        raw = {
            'operation': 'count',
            'classification': {'method': 'quantile', 'classes': 3, 'colors': ['#ffffcc', '#41b6c4', '#253494']},
            'levels': [{'zone_layer_id': 7, 'zone_key': 'cod', 'layer_ref': 'ws:x'}],
        }
        self.assertNotIn('layer_ref', ag.normalize(raw)['levels'][0])
