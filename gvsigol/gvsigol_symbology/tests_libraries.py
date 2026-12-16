# -*- coding: utf-8 -*-
'''
Tests de las bibliotecas de símbolos y de rampas (fase 5 de la revisión de 12/2026): nombres
repetidos, borrado de bibliotecas con gráficos en uso, fichero del símbolo al borrarlo, alta y
edición atómicas, importaciones atómicas con limpieza del temporal y nombres que chocan.
GeoServer simulado; MEDIA_ROOT en una carpeta temporal; la BD, en transacción.
'''
import io
import json
import os
import shutil
import tempfile
import zipfile
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from gvsigol import settings
from gvsigol_symbology import external_graphics, services_library, utils
from gvsigol_symbology.models import (ColorRamp, ColorRampFolder, ColorRampLibrary, ExternalGraphicSymbolizer,
                                      Library, LibraryRule, Rule, Style)

PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15'
       b'\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')

SYMBOL_SLD = '''<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc"
    xmlns:xlink="http://www.w3.org/1999/xlink" version="1.0.0">
  <NamedLayer><Name>{name}</Name>
    <UserStyle><Title>{name}</Title>
      <FeatureTypeStyle>
        <Rule><Name>{name}</Name><Title>{name}</Title>
          <PolygonSymbolizer>
            <Fill><CssParameter name="fill">#ff0000</CssParameter><CssParameter name="fill-opacity">1</CssParameter></Fill>
            <Stroke><CssParameter name="stroke">#000000</CssParameter></Stroke>
          </PolygonSymbolizer>
        </Rule>
      </FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>'''

RAMP_RMF = '''<?xml version="1.0" encoding="UTF-8"?>
<ColorRamp><Color value="0" rgb="255,0,0"/><Color value="100" rgb="0,0,255"/>
<Alpha value="0" alpha="128"/></ColorRamp>'''


def _gs(create=True, update=True):
    gs = mock.Mock()
    gs.createStyle.return_value = create
    gs.updateStyle.return_value = update
    gs.deleteStyle.return_value = True
    gs.getStyle.return_value = None
    gs.last_style_error = None
    return gs


def _client():
    user = User.objects.create(username='f5_test_admin', is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(user, backend='django.contrib.auth.backends.ModelBackend')
    return client


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    buf.seek(0)
    return buf


class _Media(TestCase):
    '''MEDIA_ROOT y temporales en carpetas propias del test.'''

    def setUp(self):
        self.media = tempfile.mkdtemp(prefix='f5-media-')
        os.makedirs(os.path.join(self.media, 'symbol_libraries'))   # existe siempre en una instalación
        self.tmp = tempfile.mkdtemp(prefix='f5-tmp-')
        self.addCleanup(shutil.rmtree, self.media, True)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for patcher in (mock.patch.object(settings, 'MEDIA_ROOT', self.media),
                        mock.patch.object(tempfile, 'tempdir', self.tmp)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def leftovers(self):
        return os.listdir(self.tmp)

    def _library_symbol(self, library, name, graphic=None):
        style = Style.objects.create(name=library.name + '_lib_' + name, title=name, type='US')
        rule = Rule.objects.create(style=style, name=style.name, title=name, filter='', order=0)
        LibraryRule.objects.create(library=library, rule=rule)
        if graphic:
            ExternalGraphicSymbolizer.objects.create(rule=rule, order=0, online_resource=graphic,
                                                     format='image/png')
        return rule

    def _graphic(self, library, file_name):
        folder = os.path.join(self.media, 'symbol_libraries', library.name)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, file_name), 'wb') as f:
            f.write(PNG)
        return utils.get_online_resource(library, file_name)


class DuplicateNamesTest(TestCase):

    def test_library_add_rejects_existing_name(self):
        Library.objects.create(name='f5_dup', description='')
        resp = _client().post(reverse('library_add'), {'library-name': 'f5_dup', 'library-description': ''})
        self.assertEqual(resp.status_code, 200)   # vuelve al formulario con el aviso
        self.assertEqual(Library.objects.filter(name='f5_dup').count(), 1)

    def test_color_ramp_library_add_rejects_existing_name(self):
        ColorRampLibrary.objects.create(name='f5_dup', description='')
        _client().post(reverse('color_ramp_library_add'), {'library-name': 'f5_dup', 'library-description': ''})
        self.assertEqual(ColorRampLibrary.objects.filter(name='f5_dup').count(), 1)

    def test_folder_name_unique_inside_its_library_only(self):
        lib1 = ColorRampLibrary.objects.create(name='f5_l1', description='')
        lib2 = ColorRampLibrary.objects.create(name='f5_l2', description='')
        ColorRampFolder.objects.create(name='f5_f', description='', color_ramp_library=lib1)
        client = _client()
        client.post(reverse('color_ramp_folder_add', args=[lib1.id]), {'library-name': 'f5_f', 'library-description': ''})
        client.post(reverse('color_ramp_folder_add', args=[lib2.id]), {'library-name': 'f5_f', 'library-description': ''})
        self.assertEqual(ColorRampFolder.objects.filter(name='f5_f', color_ramp_library=lib1).count(), 1)
        self.assertEqual(ColorRampFolder.objects.filter(name='f5_f', color_ramp_library=lib2).count(), 1)

    def test_color_ramp_import_rejects_existing_name(self):
        ColorRampLibrary.objects.create(name='f5_dup', description='')
        with self.assertRaises(Exception):
            services_library.upload_color_ramp_library('f5_dup', '', _zip({'a/r.rmf': RAMP_RMF}))

    def test_folder_delete_redirects_to_library(self):
        lib = ColorRampLibrary.objects.create(name='f5_l1', description='')
        folder = ColorRampFolder.objects.create(name='f5_f', description='', color_ramp_library=lib)
        resp = _client().post(reverse('color_ramp_folder_delete', args=[folder.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], reverse('color_ramp_library_update', args=[lib.id]))


class LibraryDeleteTest(_Media):

    def setUp(self):
        super().setUp()
        self.lib = Library.objects.create(name='f5_lib', description='')
        self.graphic = self._graphic(self.lib, 'f5_lib_icono.png')
        self._library_symbol(self.lib, 'icono', self.graphic)
        self.folder = os.path.join(self.media, 'symbol_libraries', 'f5_lib')

    def _delete(self):
        with mock.patch('gvsigol_symbology.views.geographic_servers') as gsrv:
            gsrv.get_instance.return_value.get_default_server.return_value = _gs()
            return _client().post(reverse('library_delete', args=[self.lib.id]),
                                  HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def test_unused_library_is_deleted_with_its_folder(self):
        resp = self._delete()
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Library.objects.filter(id=self.lib.id).exists())
        self.assertFalse(os.path.exists(self.folder))

    def test_graphic_used_by_a_layer_style_blocks_the_delete(self):
        other = Style.objects.create(name='f5_capa_estilo', title='x', type='US')
        rule = Rule.objects.create(style=other, name='r', title='r', order=0)
        ExternalGraphicSymbolizer.objects.create(rule=rule, order=0, online_resource=self.graphic, format='image/png')
        resp = self._delete()
        self.assertEqual(resp.status_code, 409)
        self.assertIn('f5_capa_estilo', json.loads(resp.content)['message'])
        self.assertTrue(Library.objects.filter(id=self.lib.id).exists())
        self.assertTrue(os.path.exists(self.folder))

    def test_graphic_in_a_custom_sld_blocks_the_delete(self):
        Style.objects.create(name='f5_cs', title='x', type='CS',
                             sld='<OnlineResource xlink:href="%s"/>' % self.graphic)
        self.assertEqual(self._delete().status_code, 409)

    def test_other_library_with_longer_name_does_not_count(self):
        other = Library.objects.create(name='f5_lib_2', description='')
        self._library_symbol(other, 'x', utils.get_online_resource(other, 'x.png'))
        self.assertEqual(self._delete().status_code, 302)


class SymbolTest(_Media):

    def setUp(self):
        super().setUp()
        self.lib = Library.objects.create(name='f5_lib', description='')

    def test_delete_symbol_removes_unused_svg_file(self):
        graphic = self._graphic(self.lib, 'f5_lib_a.svg')
        rule = self._library_symbol(self.lib, 'a', graphic)
        services_library.delete_symbol(rule, LibraryRule.objects.get(rule=rule), _gs())
        self.assertFalse(os.path.exists(os.path.join(self.media, 'symbol_libraries', 'f5_lib', 'f5_lib_a.svg')))
        self.assertFalse(Rule.objects.filter(id=rule.id).exists())

    def test_delete_symbol_keeps_file_used_elsewhere(self):
        graphic = self._graphic(self.lib, 'f5_lib_a.png')
        rule = self._library_symbol(self.lib, 'a', graphic)
        layer_style = Style.objects.create(name='f5_capa', title='x', type='US')
        r2 = Rule.objects.create(style=layer_style, name='r', title='r', order=0)
        ExternalGraphicSymbolizer.objects.create(rule=r2, order=0, online_resource=graphic, format='image/png')
        services_library.delete_symbol(rule, LibraryRule.objects.get(rule=rule), _gs())
        self.assertTrue(os.path.exists(os.path.join(self.media, 'symbol_libraries', 'f5_lib', 'f5_lib_a.png')))

    def _request(self, json_rule, upload=None):
        files = {'eg-file': SimpleUploadedFile('i.png', upload)} if upload else {}
        return mock.Mock(FILES=files)

    def _eg_rule(self, name, **extra):
        sym = {'type': 'ExternalGraphicSymbolizer', 'opacity': 1, 'size': 16, 'rotation': 0, 'order': 0}
        rule = {'name': name, 'title': name, 'order': 0, 'minscale': -1, 'maxscale': -1,
                'symbolizers': [{'json': json.dumps(sym)}]}
        rule.update(extra)
        return rule

    def test_add_symbol_graphic_save_failure_leaves_nothing(self):
        with mock.patch.object(utils, 'save_external_graphic', return_value=False):
            with self.assertRaises(Exception):
                services_library.add_symbol(self._request(None, PNG), self._eg_rule('b'), self.lib.id,
                                            'ExternalGraphicSymbolizer', _gs())
        self.assertFalse(Style.objects.filter(name='f5_lib_lib_b').exists())
        self.assertFalse(LibraryRule.objects.filter(library=self.lib).exists())

    def test_add_symbol_saves_real_format(self):
        gs = _gs()
        self.assertTrue(services_library.add_symbol(self._request(None, PNG), self._eg_rule('b'), self.lib.id,
                                                    'ExternalGraphicSymbolizer', gs))
        eg = ExternalGraphicSymbolizer.objects.get(rule__style__name='f5_lib_lib_b')
        self.assertEqual(eg.format, 'image/png')
        self.assertTrue(eg.online_resource.endswith('/symbol_libraries/f5_lib/f5_lib_lib_b.png'))

    def test_update_symbol_geoserver_failure_rolls_back_without_deleting(self):
        graphic = self._graphic(self.lib, 'f5_lib_c.png')
        rule = self._library_symbol(self.lib, 'c', graphic)
        gs = _gs(create=False, update=False)
        gs.getStyle.return_value = object()   # el estilo existe: no se intenta crear
        gs.last_style_error = 'Bad SLD'
        with self.assertRaises(Exception) as ctx:
            services_library.update_symbol(self._request(None), self._eg_rule(rule.name, title='Nuevo'), rule,
                                           LibraryRule.objects.get(rule=rule), gs)
        self.assertIn('Bad SLD', str(ctx.exception))
        gs.deleteStyle.assert_not_called()
        self.assertEqual(Rule.objects.get(id=rule.id).title, 'c')
        self.assertEqual(ExternalGraphicSymbolizer.objects.get(rule=rule).online_resource, graphic)

    def test_update_symbol_uses_update_not_delete(self):
        rule = self._library_symbol(self.lib, 'd', self._graphic(self.lib, 'f5_lib_d.png'))
        gs = _gs()
        self.assertTrue(services_library.update_symbol(self._request(None), self._eg_rule(rule.name), rule,
                                                       LibraryRule.objects.get(rule=rule), gs))
        gs.updateStyle.assert_called_once()
        gs.deleteStyle.assert_not_called()

    def test_symbol_update_view_returns_json_error(self):
        rule = self._library_symbol(self.lib, 'e', self._graphic(self.lib, 'f5_lib_e.png'))
        with mock.patch('gvsigol_symbology.views.geographic_servers'), \
                mock.patch('gvsigol_symbology.views.services_library.update_symbol', return_value=False):
            resp = _client().post(reverse('symbol_update', args=[rule.id]),
                                  {'rule': json.dumps(self._eg_rule(rule.name))})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(json.loads(resp.content)['success'])


class LibraryImportTest(_Media):

    def _upload(self, files, gs=None):
        gs = gs or _gs()
        with mock.patch.object(services_library.geographic_servers, 'get_instance') as inst:
            inst.return_value.get_default_server.return_value = gs
            services_library.upload_library('f5_imp', '', _zip(files))
        return gs

    def test_import_skips_other_files_and_cleans_temp(self):
        gs = self._upload({'symbol-a-0.sld': SYMBOL_SLD.format(name='lib1_lib_punto'),
                           'README.txt': 'hola', '.DS_Store': '\x00',
                           'resources/f5.png': PNG})
        style = Style.objects.get(name='f5_imp_lib_punto')   # sin el prefijo de la otra biblioteca
        self.assertTrue(LibraryRule.objects.filter(rule__style=style).exists())
        gs.createStyle.assert_called_once()
        self.assertEqual(self.leftovers(), [])

    def test_names_that_collide_are_numbered(self):
        self._upload({'symbol-a-0.sld': SYMBOL_SLD.format(name='arbol'),
                      'symbol-b-1.sld': SYMBOL_SLD.format(name='x_lib_arbol')})
        names = set(Style.objects.filter(name__startswith='f5_imp_lib_').values_list('name', flat=True))
        self.assertEqual(names, {'f5_imp_lib_arbol', 'f5_imp_lib_arbol_2'})

    def test_failure_rolls_back_everything(self):
        gs = _gs()
        gs.createStyle.side_effect = [True, False]
        with self.assertRaises(Exception):
            self._upload({'symbol-a-0.sld': SYMBOL_SLD.format(name='a'),
                          'symbol-b-1.sld': SYMBOL_SLD.format(name='b'),
                          'resources/f5.png': PNG}, gs)
        self.assertFalse(Library.objects.filter(name='f5_imp').exists())
        self.assertFalse(Style.objects.filter(name__startswith='f5_imp_lib_').exists())
        self.assertEqual(gs.deleteStyle.call_count, 1)   # el que sí se creó en GeoServer
        self.assertFalse(os.path.exists(os.path.join(self.media, 'symbol_libraries', 'f5_imp')))
        self.assertEqual(self.leftovers(), [])

    def test_import_view_shows_duplicate_message(self):
        Library.objects.create(name='f5_imp', description='')
        with mock.patch.object(services_library.geographic_servers, 'get_instance'):
            resp = _client().post(reverse('library_import'), {
                'library-name': 'f5_imp', 'library-description': '',
                'library-file': SimpleUploadedFile('l.zip', _zip({'a.sld': 'x'}).getvalue())})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Library.objects.filter(name='f5_imp').count(), 1)


class ColorRampImportTest(_Media):

    def test_import_tolerates_missing_alpha_and_hidden_files(self):
        services_library.upload_color_ramp_library('f5_ramps', '', _zip({
            'carpeta/color_ramp-roja-0.rmf': RAMP_RMF, 'carpeta/.DS_Store': '\x00', '.hidden/x.rmf': 'x'}))
        ramp = ColorRamp.objects.get(color_ramp_folder__color_ramp_library__name='f5_ramps')
        self.assertEqual(ramp.name, 'roja')
        alphas = {d['quantity']: d['alpha'] for d in json.loads(ramp.definition)['definition']}
        self.assertEqual(alphas, {'0': '128', '100': '255'})
        self.assertEqual(self.leftovers(), [])

    def test_bad_file_rolls_back_and_cleans_temp(self):
        with self.assertRaises(Exception):
            services_library.upload_color_ramp_library('f5_ramps', '', _zip({
                'carpeta/a.rmf': RAMP_RMF, 'carpeta/b.rmf': 'no es xml'}))
        self.assertFalse(ColorRampLibrary.objects.filter(name='f5_ramps').exists())
        self.assertEqual(self.leftovers(), [])


class HelpersTest(SimpleTestCase):

    def test_raster_format_by_signature(self):
        self.assertEqual(external_graphics.raster_format(PNG), 'image/png')
        self.assertEqual(external_graphics.raster_format(b'GIF89a...'), 'image/gif')
        self.assertEqual(external_graphics.raster_format(b'\xff\xd8\xff\xe0'), 'image/jpeg')
        self.assertIsNone(external_graphics.raster_format(b'hola'))

    def test_library_prefix_is_stripped(self):
        strip = services_library._LIB_PREFIX_RE.sub
        self.assertEqual(strip('', 'lib2_lib_lib1_lib_n'), 'n')
        self.assertEqual(strip('', 'mi_simbolo'), 'mi_simbolo')


class FreeStyleNameTest(TestCase):

    def test_numbering_has_a_limit(self):
        gs = _gs()
        gs.getStyle.return_value = object()   # GeoServer dice que todo existe: no debe colgarse
        with self.assertRaises(Exception):
            services_library._free_style_name(gs, 'f5_x')
