# -*- coding: utf-8 -*-
"""Efectos de presentación de capas externas (gvsigol_services.layer_effects). Sin BD ni red."""
from django.http import QueryDict
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from gvsigol_services import layer_effects as fx


def _post(**data):
    q = QueryDict('', mutable=True)
    for k, v in data.items():
        q[k] = v
    return q


class NormalizeTest(SimpleTestCase):

    def test_defaults_give_empty(self):
        self.assertEqual(fx.normalize(dict(fx.DEFAULTS)), {})
        self.assertEqual(fx.normalize(None), {})
        self.assertEqual(fx.normalize('x'), {})

    def test_keeps_only_changes_and_clamps(self):
        out = fx.normalize({'grayscale': '100', 'brightness': 500, 'contrast': 'abc', 'opacity': 0,
                            'blend': 'multiply', 'night': 'on'})
        self.assertEqual(out, {'grayscale': 100, 'brightness': 170, 'opacity': 10,
                               'blend': 'multiply', 'night': True})

    def test_unknown_blend_ignored(self):
        self.assertEqual(fx.normalize({'blend': 'color-dodge;background:red'}), {})


class FromPostTest(SimpleTestCase):

    def test_form_with_section(self):
        post = _post(effects_form='1', effect_grayscale='60', effect_brightness='100', effect_blend='normal')
        self.assertEqual(fx.effects_from_post(post), {'grayscale': 60})

    def test_section_back_to_defaults_clears(self):
        post = _post(effects_form='1', effect_grayscale='0')
        prev = {fx.EFFECTS_KEY: {'grayscale': 80}}
        self.assertEqual(fx.effects_from_post(post, prev), {})

    def test_form_without_section_keeps_previous(self):
        prev = {fx.EFFECTS_KEY: {'grayscale': 80, 'night': True}}
        self.assertEqual(fx.effects_from_post(_post(title='x'), prev), {'grayscale': 80, 'night': True})
        self.assertEqual(fx.effects_from_post(_post(title='x')), {})

    def test_apply_to_params(self):
        params = {'url': 'https://x', fx.EFFECTS_KEY: {'grayscale': 10}}
        self.assertNotIn(fx.EFFECTS_KEY, fx.apply_to_params(dict(params), {}))
        self.assertEqual(fx.apply_to_params({}, {'night': True}), {fx.EFFECTS_KEY: {'night': True}})


class FormTest(SimpleTestCase):

    def test_form_values_fill_defaults(self):
        values = fx.form_values({fx.EFFECTS_KEY: {'grayscale': 40}})
        self.assertEqual(values['grayscale'], 40)
        self.assertEqual(values['brightness'], 100)
        self.assertFalse(values['night'])

    def test_template_renders(self):
        html = render_to_string('layer_effects_fields.html', {
            'layer_effects': fx.form_values({fx.EFFECTS_KEY: {'night': True, 'blend': 'multiply'}}),
            'layer_effects_preview': fx.preview_image()})
        self.assertIn('name="effects_form"', html)
        self.assertIn('id="effect_night" value="1" checked', html)
        self.assertIn('value="multiply" selected', html)

    def test_preview_uses_catalog_thumbnail(self):
        self.assertTrue(fx.preview_image({'catalog_id': 'ign_pnoa'}).endswith('ign_pnoa.png'))
        self.assertTrue(fx.preview_image().endswith('ign_base_todo.png'))
