# -*- coding: utf-8 -*-
'''
Tests sin BD de las coropletas multiescala (multiscale.py y services_multiscale.py).

    python manage.py test gvsigol_symbology.tests_multiscale
'''
import json

from django.test import SimpleTestCase

from . import area_aggregation as ag
from . import multiscale as ms
from .services_multiscale import all_rules


def own(**kw):
    base = {'type': 'self', 'value_field': 'pop', 'min_scale': None, 'max_scale': 2000000}
    base.update(kw)
    return base


def other(**kw):
    base = {'type': 'layer', 'layer_id': 7, 'value_field': 'pop', 'min_scale': 2000000}
    base.update(kw)
    return base


class NormalizeTests(SimpleTestCase):

    def test_defaults(self):
        c = ms.normalize({'levels': [other(label_field='nome'), own()]})
        self.assertEqual(c['kind'], 'multiscale')
        self.assertEqual(c['classification']['classes'], 5)
        self.assertEqual(c['classification']['breaks_mode'], 'fixed')
        self.assertEqual(c['levels'][0], {'type': 'layer', 'title': '', 'value_field': 'pop', 'label_field': 'nome',
                                          'min_scale': 2000000, 'max_scale': None, 'layer_id': 7})
        self.assertEqual(c['levels'][1]['breaks'], [])
        self.assertIs(ms.self_level(c), c['levels'][1])
        self.assertEqual(ms.level_for_scale(c, 5000000), 0)
        self.assertEqual(ms.level_for_scale(c, 10000), 1)

    def test_json_text_and_breaks(self):
        c = ms.normalize(json.dumps({'levels': [own(breaks=[1, 2.5, 10])]}))
        self.assertEqual(c['levels'][0]['breaks'], [1, 2.5, 10])
        self.assertEqual(ms.normalize({'levels': [own(breaks=[3, 1])]})['levels'][0]['breaks'], [])

    def test_errors(self):
        bad = [
            None, 'x', {'levels': []},
            {'levels': [other()]},                          # sin la propia capa
            {'levels': [own(), own(min_scale=5000000, max_scale=None)]},  # dos veces la propia capa
            {'levels': [own(value_field=None)]},
            {'levels': [own(value_field='a b')]},
            {'levels': [own(), other(layer_id='x')]},
            {'levels': [own(), other(min_scale=1000000)]},  # se solapa con la propia capa
            {'levels': [own(type='zones')]},
            {'levels': [own(min_scale=5000, max_scale=1000)]},
            {'classification': {'classes': 12}, 'levels': [own()]},
            {'levels': [own()] + [other(min_scale=3000000 + i) for i in range(ms.MAX_LEVELS)]},
        ]
        for raw in bad:
            with self.assertRaises(ag.AggregationError, msg=repr(raw)):
                ms.normalize(raw)


class RulesTests(SimpleTestCase):

    def config(self, breaks, **kw):
        return ms.normalize(dict({'classification': {'classes': 3, 'colors': ['#ffffcc', '#41b6c4', '#253494']},
                                  'levels': [other(), own(breaks=breaks, label_field='nome')]}, **kw))

    def test_class_rules(self):
        out = all_rules(self.config([0, 10, 100, 1000]))
        self.assertEqual([r['rule']['name'] for r in out], ['ms_c0', 'ms_c1', 'ms_c2', 'ms_nodata', 'ms_labels_text'])
        for r in out:
            self.assertEqual((r['rule']['minscale'], r['rule']['maxscale']), (-1, 2000000))
        # La primera clase se lleva también lo que quede por debajo; la última, todo lo de arriba
        self.assertEqual(out[0]['rule']['filter'], [{'type': 'expression', 'field': 'pop',
                                                     'operation': 'is_less_than', 'value': '10'}])
        self.assertEqual([f.get('operation') for f in out[1]['rule']['filter']],
                         ['is_greater_than_or_equal_to', None, 'is_less_than'])
        self.assertEqual(out[2]['rule']['filter'], [{'type': 'expression', 'field': 'pop',
                                                     'operation': 'is_greater_than_or_equal_to', 'value': '100'}])
        self.assertEqual([r['rule']['title'] for r in out[:3]], ['0 – 10', '10 – 100', '≥ 100'])
        fills = [json.loads(r['symbolizers'][0]['json'])['fill'] for r in out[:4]]
        self.assertEqual(fills, ['#ffffcc', '#41b6c4', '#253494', '#d9d9d9'])
        self.assertEqual(out[3]['rule']['filter'], [{'type': 'expression', 'field': 'pop', 'operation': 'is_null'}])
        self.assertEqual(json.loads(out[4]['symbolizers'][0]['json'])['label'], 'nome')

    def test_fewer_classes_and_no_labels(self):
        out = all_rules(self.config([5, 5], show_labels=False))
        self.assertEqual([r['rule']['name'] for r in out], ['ms_c0', 'ms_nodata'])
        self.assertEqual(out[0]['rule']['filter'], [{'type': 'expression', 'field': 'pop', 'operation': 'is_not_null'}])
        self.assertEqual(json.loads(out[0]['symbolizers'][0]['json'])['fill'], '#ffffcc')
        self.assertEqual(all_rules(self.config([]))[0]['rule']['name'], 'ms_nodata')

    def test_sld_round_trip_marker(self):
        config = self.config([0, 10])
        sld = ag.embed_in_sld('<?xml version="1.0"?><sld:StyledLayerDescriptor/>', config)
        self.assertEqual(ag.config_from_sld(sld)['kind'], 'multiscale')
