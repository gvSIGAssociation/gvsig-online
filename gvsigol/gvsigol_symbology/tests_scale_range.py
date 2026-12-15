# -*- coding: utf-8 -*-
from django.test import SimpleTestCase

from gvsigol_symbology.scale_range import style_scale_range


class StyleScaleRangeTest(SimpleTestCase):

    def test_rules_without_limits_give_none(self):
        self.assertIsNone(style_scale_range('US', [(-1, -1)]))
        self.assertIsNone(style_scale_range('UV', [(0, 0), (None, None)]))

    def test_no_rules_gives_none(self):
        self.assertIsNone(style_scale_range('US', []))

    def test_single_rule_with_both_limits(self):
        self.assertEqual(style_scale_range('US', [(1000, 50000)]), {'min': 1000.0, 'max': 50000.0})

    def test_union_of_rules(self):
        # Geometría hasta 1:50.000 y etiqueta (regla _text) hasta 1:10.000: manda la más amplia
        self.assertEqual(
            style_scale_range('UV', [(-1, 50000), (-1, 10000), (-1, 25000)]),
            {'min': None, 'max': 50000.0})

    def test_one_unlimited_rule_removes_that_side(self):
        self.assertEqual(style_scale_range('IN', [(500, 50000), (-1, 20000)]),
                         {'min': None, 'max': 50000.0})
        self.assertEqual(style_scale_range('IN', [(500, 50000), (1000, -1)]),
                         {'min': 500.0, 'max': None})

    def test_only_minimum(self):
        self.assertEqual(style_scale_range('EX', [(2000, -1)]), {'min': 2000.0, 'max': None})

    def test_types_not_built_from_rules_give_none(self):
        for style_type in ('CS', 'MC', 'CP', 'AG', 'MS', 'CH', None, ''):
            self.assertIsNone(style_scale_range(style_type, [(-1, 50000)]), style_type)

    def test_impossible_range_gives_none(self):
        self.assertIsNone(style_scale_range('US', [(50000, 1000)]))

    def test_garbage_values_are_unlimited(self):
        self.assertIsNone(style_scale_range('US', [('abc', None)]))
        self.assertEqual(style_scale_range('US', [('abc', '25000')]), {'min': None, 'max': 25000.0})
