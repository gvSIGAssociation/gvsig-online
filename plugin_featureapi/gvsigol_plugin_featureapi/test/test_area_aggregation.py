# -*- coding: utf-8 -*-
"""
Comprobaciones sin BD de la agrupación por áreas y del filtro IN.

Desde un entorno de gvsigol configurado:
  python manage.py test gvsigol_plugin_featureapi.test.test_area_aggregation
"""

import unittest

from rest_framework.test import APIRequestFactory

from gvsigol_plugin_baseapi.validation import HttpException
from gvsigol_plugin_featureapi import api_area_aggregation as api
from gvsigol_plugin_featureapi.serializers import _in_values_sql


def _render(composable):
    # Literales y listas se renderizan con adapt(), que no necesita conexión para str/int/float.
    from psycopg2 import sql
    from psycopg2.extensions import adapt
    parts = []
    for part in composable.seq:
        if isinstance(part, sql.Literal):
            parts.append(adapt(part.wrapped).getquoted().decode())
        else:
            parts.append(part.string)
    return ''.join(parts)


class InValuesTest(unittest.TestCase):

    def test_numbers_and_quoted_strings(self):
        self.assertEqual(_render(_in_values_sql('1, 2,3')), '1, 2, 3')
        self.assertEqual(_render(_in_values_sql("'a,b', 'o''k'")), "'a,b', 'o''k'")
        self.assertEqual(_render(_in_values_sql([1, 'x', 2.5])), "1, 'x', 2.5")

    def test_rejects_sql(self):
        for value in ['1); drop table x; --', "'a' or 1=1", '1 or 1=1', '', [], [None], [True], "(select 1)"]:
            with self.assertRaises(HttpException, msg=repr(value)):
                _in_values_sql(value)


class ParseBodyTest(unittest.TestCase):

    def _req(self, body):
        request = APIRequestFactory().post('/x', body, format='json')
        from rest_framework.request import Request
        from rest_framework.parsers import JSONParser
        return Request(request, parsers=[JSONParser()])

    def _body(self, **kw):
        body = {'aggregation': {'levels': [{'zone_layer_id': 1, 'zone_key': 'cod', 'point_key': 'cod'}]},
                'level': 0, 'srs': 'EPSG:3857', 'resolution': 152.8}
        body.update(kw)
        return body

    def test_ok(self):
        config, level, filter_obj, srid, resolution = api._parse_body(self._req(self._body()))
        self.assertEqual(level, 0)
        self.assertIsNone(filter_obj)
        self.assertEqual(srid, 3857)
        self.assertEqual(resolution, 152.8)
        self.assertEqual(config['levels'][0]['point_key'], 'cod')

    def test_empty_filter_is_none(self):
        for value in (None, '', {}, {'filterQueries': []}):
            self.assertIsNone(api._parse_body(self._req(self._body(filter=value)))[2])
        flt = {'filterQueries': [{'type': 'query', 'field': 'a', 'operator': '=', 'value': 1}]}
        self.assertEqual(api._parse_body(self._req(self._body(filter=flt)))[2], flt)

    def test_bad(self):
        for kw in ({'level': 1}, {'level': -1}, {'level': 'x'}, {'srs': 'EPSG:3857;drop'}, {'srs': 'CRS:84'},
                   {'resolution': 'x'}, {'aggregation': {'levels': []}}):
            with self.assertRaises(HttpException, msg=repr(kw)):
                api._parse_body(self._req(self._body(**kw)))

    def test_resolution_bucket(self):
        self.assertEqual(api._resolution_bucket(152.87), 128.0)
        self.assertEqual(api._resolution_bucket(128), 128.0)
        self.assertEqual(api._resolution_bucket(0.0013), 2.0 ** -10)
        self.assertIsNone(api._resolution_bucket(None))
        self.assertIsNone(api._resolution_bucket(0))


if __name__ == '__main__':
    unittest.main()
