# -*- coding: utf-8 -*-
'''
Tests de las protecciones de seguridad de la simbología (fase 1 de la revisión de 12/2026):
nombres de estilo, rutas de los gráficos, rampas de color, simbolizadores con gráfico externo y
niveles de AG/MS aceptados por las APIs del visor. GeoServer simulado; las capas, de la BD.
'''
import json
import os
import tempfile
from unittest import mock

from django.test import SimpleTestCase, TestCase

from gvsigol_services.models import Layer
from gvsigol_symbology import area_aggregation, multiscale, symbolizer_factory, utils
from gvsigol_symbology.models import Style, StyleLayer
from gvsigol_symbology.templatetags.symbology_json import script_json


def _gs(existing=()):
    gs = mock.Mock()
    gs.getStyle.side_effect = lambda name: object() if name in existing else None
    gs.last_style_error = None
    return gs


def _layer():
    return (Layer.objects.filter(external=False, type='v_PostGIS', datastore__isnull=False)
            .select_related('datastore__workspace').order_by('id').first())


class NewStyleNameTest(TestCase):

    def setUp(self):
        self.layer = _layer()
        if self.layer is None:
            self.skipTest('No hay capas PostGIS en la BD')
        self.prefix = utils.style_name_prefix(self.layer)

    def test_generated_and_dollar_names_are_valid(self):
        gs = _gs()
        self.assertIsNone(utils.new_style_name_error(gs, self.prefix + '3', self.layer))
        self.assertIsNone(utils.new_style_name_error(gs, 'sigpac2026_t$recinto_1', self.layer))
        self.assertIsNone(utils.new_style_name_error(gs, 'mi-estilo.v2', self.layer))

    def test_unsafe_characters_are_rejected(self):
        gs = _gs()
        for name in ('../../x', 'a/b', 'a b', 'a"b', '<x>', '.oculto', 'a\\b', 'a:b', 'x' * 101, ''):
            self.assertIsNotNone(utils.new_style_name_error(gs, name, self.layer), name)

    def test_foreign_geoserver_style_is_not_overwritten(self):
        gs = _gs(existing=('polygon', self.prefix + '7', 'otro__tmp'))
        self.assertIsNotNone(utils.new_style_name_error(gs, 'polygon', self.layer))
        # Huérfano de la propia capa (alta que falló a medias) y vistas previas: se pueden pisar
        self.assertIsNone(utils.new_style_name_error(gs, self.prefix + '7', self.layer))
        self.assertIsNone(utils.new_style_name_error(gs, 'otro__tmp', self.layer))

    def test_begin_style_creation_refuses_foreign_style(self):
        gs = _gs(existing=('polygon',))
        self.assertIs(utils.begin_style_creation(gs, 'polygon', self.layer), False)
        self.assertTrue(gs.last_style_error)
        self.assertIsNone(utils.begin_style_creation(_gs(), self.prefix + '99', self.layer))

    def test_begin_style_creation_reuses_own_row(self):
        style = Style.objects.create(name=self.prefix + 'zz_sec', title='t', is_default=False, type='US')
        StyleLayer.objects.create(style=style, layer=self.layer)
        self.assertEqual(utils.begin_style_creation(_gs(), style.name, self.layer), style)


class MediaPathsTest(SimpleTestCase):
    # utils lee gvsigol.settings directamente (override_settings no le llega)

    def setUp(self):
        patcher = mock.patch.object(utils.settings, 'MEDIA_URL', '/media/')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_media_file_path_stays_inside_media_root(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(utils.settings, 'MEDIA_ROOT', root):
            inside = os.path.join(root, 'symbol_libraries', 'lib', 'a.png')
            self.assertEqual(utils.media_file_path('/media/symbol_libraries/lib/a.png'), inside)
            for bad in ('/etc/passwd', '/media/../../etc/passwd', '/media/symbol_libraries/../../x',
                        'http://interno/x.png', 'file:///etc/passwd', '', None, '/media/'):
                self.assertIsNone(utils.media_file_path(bad), bad)

    def test_is_library_resource(self):
        library = mock.Mock()
        library.name = 'lib'
        self.assertTrue(utils.is_library_resource(library, '/media/symbol_libraries/lib/a.png'))
        for bad in ('/media/symbol_libraries/otra/a.png', '/media/symbol_libraries/lib/sub/a.png',
                    '/media/symbol_libraries/lib/', '/etc/passwd', None):
            self.assertFalse(utils.is_library_resource(library, bad), bad)

    def test_copy_library_resources_only_flat_images(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            for name in ('icono.png', 'Señal.SVG', 'evil.html', 'x.js'):
                with open(os.path.join(src, name), 'w') as fh:
                    fh.write('x')
            os.makedirs(os.path.join(src, 'sub'))
            with open(os.path.join(src, 'sub', 'b.svg'), 'w') as fh:
                fh.write('x')
            with mock.patch.object(utils, 'set_default_permissions'):
                utils.copy_library_resources(src, dst)
            self.assertEqual(sorted(os.listdir(dst)), ['icono.png', utils.remove_accents('Señal.SVG')])


class ColorRampAndGraphicTest(SimpleTestCase):

    def test_clean_color_ramp_definition(self):
        good = '{"definition": [{"quantity": "0", "color": "#ff0000", "alpha": "1"}]}'
        self.assertEqual(json.loads(utils.clean_color_ramp_definition(good)), json.loads(good))
        for bad in ('no es json', '[]', '{"definition": "x"}', '{"definition": [1]}', None):
            self.assertIsNone(utils.clean_color_ramp_definition(bad), bad)

    def test_script_json_filter(self):
        out = script_json('{"definition": [{"color": "</script><script>alert(1)</script>"}]}')
        self.assertNotIn('</script>', out)
        self.assertEqual(json.loads(out)['definition'][0]['color'], '</script><script>alert(1)</script>')
        self.assertEqual(script_json('roto'), '{}')

    def test_safe_graphic_href(self):
        for ok in ('/media/symbol_libraries/lib/a.png', 'https://example.org/a.svg', 'data:image/png;base64,AA=='):
            self.assertEqual(symbolizer_factory.safe_graphic_href(ok), ok)
        for bad in ('/a.png" onerror="alert(1)', 'javascript:alert(1)', ' JavaScript:x', 'a<b', 'a b'):
            self.assertEqual(symbolizer_factory.safe_graphic_href(bad), '', bad)
        self.assertIsNone(symbolizer_factory.safe_graphic_href(None))


class SavedLevelTest(TestCase):
    '''Las APIs del visor solo aceptan, a quien no gestiona la capa, niveles de estilos guardados.'''

    AG = {'operation': 'sum', 'value_field': 'importe', 'classification': {'classes': 4},
          'levels': [{'zone_layer_id': 11, 'zone_key': 'codigo', 'label_field': 'nombre', 'max_scale': 500000}]}
    MS = {'kind': 'multiscale', 'levels': [
        {'type': 'layer', 'layer_id': 12, 'value_field': 'pob', 'min_scale': 500000},
        {'type': 'self', 'value_field': 'pob', 'max_scale': 500000}]}

    def setUp(self):
        self.layer = _layer()
        if self.layer is None:
            self.skipTest('No hay capas PostGIS en la BD')

    def _save(self, name, kind, config):
        style = Style.objects.create(name=name, title=name, is_default=False, type=kind, options=json.dumps(config))
        StyleLayer.objects.create(style=style, layer=self.layer)

    def test_area_aggregation_levels(self):
        self._save('zz_sec_ag', 'AG', area_aggregation.normalize(self.AG))
        same = area_aggregation.normalize(dict(self.AG, classification={'classes': 7}))
        self.assertTrue(area_aggregation.is_saved_level(self.layer, same, 0))
        other = area_aggregation.normalize(dict(self.AG, value_field='otro'))
        self.assertFalse(area_aggregation.is_saved_level(self.layer, other, 0))
        other_zone = json.loads(json.dumps(self.AG))
        other_zone['levels'][0]['zone_layer_id'] = 99
        self.assertFalse(area_aggregation.is_saved_level(self.layer, area_aggregation.normalize(other_zone), 0))

    def test_preview_styles_do_not_count(self):
        self._save('zz_sec_ag__tmp', 'AG', area_aggregation.normalize(self.AG))
        self.assertFalse(area_aggregation.is_saved_level(self.layer, area_aggregation.normalize(self.AG), 0))

    def test_multiscale_levels(self):
        self._save('zz_sec_ms', 'MS', multiscale.normalize(self.MS))
        config = multiscale.normalize(self.MS)
        self.assertTrue(area_aggregation.is_saved_level(self.layer, config, 0, normalize_fn=multiscale.normalize))
        changed = json.loads(json.dumps(self.MS))
        changed['levels'][0]['value_field'] = 'otro'
        self.assertFalse(area_aggregation.is_saved_level(self.layer, multiscale.normalize(changed), 0,
                                                         normalize_fn=multiscale.normalize))
