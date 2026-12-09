# -*- coding: utf-8 -*-
"""
Lightweight unit checks for feature stats helpers (no DB).

Run from a configured gvsigol environment:
  python -m gvsigol_plugin_featureapi.test.test_api_stats_helpers
"""

from __future__ import unicode_literals

import unittest

from gvsigol_plugin_baseapi.validation import HttpException
from gvsigol_plugin_featureapi import api_stats


class FeatureStatsHelpersTest(unittest.TestCase):

    def test_validate_ident_accepts_safe_names(self):
        self.assertEqual(api_stats._validate_ident('superficie'), 'superficie')
        self.assertEqual(api_stats._validate_ident('tipo_cultivo'), 'tipo_cultivo')

    def test_validate_ident_rejects_injection(self):
        with self.assertRaises(HttpException):
            api_stats._validate_ident('superficie; drop table')
        with self.assertRaises(HttpException):
            api_stats._validate_ident('a b')
        with self.assertRaises(HttpException):
            api_stats._validate_ident('')

    def test_assert_numeric_types(self):
        field_map = {
            'superficie': 'double precision',
            'tipo': 'character varying',
            'habitantes': 'integer',
        }
        self.assertEqual(api_stats._assert_numeric(field_map, 'superficie'), 'superficie')
        self.assertEqual(api_stats._assert_numeric(field_map, 'habitantes'), 'habitantes')
        with self.assertRaises(HttpException):
            api_stats._assert_numeric(field_map, 'tipo')
        with self.assertRaises(HttpException):
            api_stats._assert_numeric(field_map, 'missing')

    def test_join_modes_and_spatial_relations(self):
        self.assertIn('join_attr', api_stats.VALID_MODES)
        self.assertIn('join_spatial', api_stats.VALID_MODES)
        self.assertEqual(api_stats.VALID_SPATIAL_RELATIONS, ('within', 'intersects'))

    def test_agg_sql_qualified_count(self):
        sql = api_stats._agg_sql_qualified('count', None, 'r')
        self.assertEqual(str(sql), 'COUNT(*)')


if __name__ == '__main__':
    unittest.main()
