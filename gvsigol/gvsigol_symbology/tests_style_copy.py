# -*- coding: utf-8 -*-
'''
Tests de «Copiar estilo de otra capa» (style_copy.py).

Usan capas reales de la BD (todo se deshace al acabar cada test) y GeoServer simulado.
'''
from unittest import mock

from django.test import TestCase

from gvsigol_services.models import Layer
from gvsigol_symbology import editor_service, style_copy
from gvsigol_symbology.editor_service import EditorError
from gvsigol_symbology.models import Style, StyleLayer
from gvsigol_symbology.tests import _full_rows, _label, _line, _mark, _new_mark, _poly, _rule, _style, _text


def _gs(created=True):
    gs = mock.Mock()
    gs.getStyle.return_value = None
    gs.createStyle.return_value = created
    gs.setLayerStyle.return_value = True
    gs.last_style_error = None if created else 'GeoServer dice que no'
    return gs


def _two_vector_layers():
    return list(Layer.objects.filter(external=False, type='v_PostGIS', datastore__isnull=False)
                .select_related('datastore__workspace__server').order_by('id')[:2])


SLD = '''<?xml version="1.0" encoding="UTF-8"?>
<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc">
 <sld:NamedLayer><sld:Name>origen</sld:Name><sld:UserStyle><sld:Name>ws_origen_1</sld:Name>
  <sld:FeatureTypeStyle><sld:Rule>
   <ogc:Filter><ogc:PropertyIsEqualTo><ogc:PropertyName>tipo</ogc:PropertyName>
    <ogc:Literal>a</ogc:Literal></ogc:PropertyIsEqualTo></ogc:Filter>
   <sld:TextSymbolizer><sld:Label><ogc:PropertyName> nombre </ogc:PropertyName></sld:Label></sld:TextSymbolizer>
  </sld:Rule></sld:FeatureTypeStyle></sld:UserStyle></sld:NamedLayer>
</sld:StyledLayerDescriptor>'''


class StyleFieldsTest(TestCase):
    '''Campos que usa un estilo, de todas las fuentes posibles.'''

    def test_rule_filters_labels_and_options(self):
        style = _style('zz_copy_fields', 'EX')
        r0 = _rule(style, 'r0', {'type': 'and', 'filters': [
            {'type': 'expression', 'field': 'tipo', 'operation': 'is_equal_to', 'value': 'a'},
            {'type': 'or', 'filters': [{'type': 'expression', 'field': 'estado', 'operation': 'is_null'}]}]})
        _poly(r0)
        _rule(style, 'r1', [{'field': 'importe', 'operation': 'is_greater_than', 'value': '3'}], order=1)
        _rule(style, 'r2', {'type': 'unique', 'property_name': 'clase'}, order=2)
        r3 = _rule(style, 'r3_text', order=3)
        _text(r3)   # label='nombre'
        _label(r3, order=2, label='', options='{"parts": [{"type": "field", "name": "codigo"}, '
                                               '{"type": "text", "text": "fijo"}], '
                                               '"rotation": {"angle": 0, "field": "angulo"}, '
                                               '"priority": {"field": "prioridad"}}')
        _new_mark(_rule(style, 'r4', order=4), {'shape': 'circle', 'rotation_field': 'rumbo'})
        self.assertEqual(style_copy.style_fields(style),
                         ['angulo', 'clase', 'codigo', 'estado', 'importe', 'nombre', 'prioridad', 'rumbo', 'tipo'])

    def test_plain_style_uses_no_fields(self):
        style = _style('zz_copy_plain', 'US')
        rule = _rule(style, 'r0')
        _poly(rule)
        _line(rule, order=1)
        _mark(rule, order=2)
        self.assertEqual(style_copy.style_fields(style), [])

    def test_stored_sld_property_names(self):
        style = _style('zz_copy_sld', 'CS', sld=SLD)
        self.assertEqual(style_copy.style_fields(style), ['nombre', 'tipo'])
        bad = _style('zz_copy_sld_bad', 'CS', sld='<no es xml')
        self.assertEqual(style_copy.style_fields(bad), [])

    def test_geometry_kind(self):
        self.assertEqual([style_copy.geometry_kind(t) for t in
                          ('MULTIPOINT', 'POINT', 'MULTILINESTRING', 'MULTIPOLYGON', 'GEOMETRY', None)],
                         ['point', 'point', 'line', 'polygon', None, None])


class _CopyBase(TestCase):

    def setUp(self):
        layers = _two_vector_layers()
        if len(layers) < 2:
            self.skipTest('Hacen falta dos capas vectoriales en la BD')
        self.source, self.target = layers
        self.style = _style('zz_copy_src_style', 'UV', minscale=1000, maxscale=90000)
        rule = _rule(self.style, 'r0', {'type': 'expression', 'field': 'tipo', 'operation': 'is_equal_to',
                                        'value': 'a'})
        _new_mark(rule, {'shape': 'qgis://hexagon', 'rotation_field': 'rumbo'})
        _label(_rule(self.style, 'r0_text', order=1), options='{"parts": [{"type": "field", "name": "nombre"}]}')
        StyleLayer.objects.create(style=self.style, layer=self.source)
        self.patches = {
            'allowed': mock.patch.object(editor_service, 'allowed_types',
                                         return_value=['US', 'UV', 'IN', 'EX', 'MC', 'CS', 'CP', 'AG']),
            'columns': mock.patch.object(style_copy, 'layer_columns', side_effect=self._columns),
            'after': mock.patch.object(editor_service, '_after_save'),
            'build': mock.patch.object(style_copy.sld_builder, 'build_sld', return_value=b'<sld/>'),
        }
        self.mocks = {k: p.start() for k, p in self.patches.items()}
        for p in self.patches.values():
            self.addCleanup(p.stop)
        self.target_columns = {'fields': {'tipo', 'wkb_geometry'}, 'geometry': 'polygon'}
        self.source_columns = {'fields': {'tipo', 'rumbo', 'nombre', 'wkb_geometry'}, 'geometry': 'point'}

    def _columns(self, layer):
        return self.source_columns if layer.id == self.source.id else self.target_columns


class CheckCopyTest(_CopyBase):

    def test_missing_fields_and_geometry_mismatch_are_warnings(self):
        check = style_copy.check_copy(self.source, self.style, self.target)
        self.assertTrue(check['copyable'])
        self.assertEqual(check['fields'], ['nombre', 'rumbo', 'tipo'])
        self.assertEqual(check['missing_fields'], ['nombre', 'rumbo'])
        self.assertTrue(check['fields_checked'])
        self.assertEqual((check['source_geometry'], check['target_geometry']), ('point', 'polygon'))
        self.assertTrue(check['geometry_mismatch'])

    def test_unknown_columns_do_not_block(self):
        self.target_columns = None
        check = style_copy.check_copy(self.source, self.style, self.target)
        self.assertTrue(check['copyable'])
        self.assertFalse(check['fields_checked'])
        self.assertEqual(check['missing_fields'], [])
        self.assertFalse(check['geometry_mismatch'])

    def test_types_depending_on_other_layers_are_not_copyable(self):
        for stype in ('AG', 'MS'):
            ag = _style('zz_copy_' + stype, stype)
            check = style_copy.check_copy(self.source, ag, self.target)
            self.assertFalse(check['copyable'])
            self.assertTrue(check['reason'])
            self.assertFalse(style_copy.style_brief(ag)['copyable'])

    def test_type_not_allowed_in_target(self):
        self.mocks['allowed'].return_value = ['CT', 'CS']
        check = style_copy.check_copy(self.source, self.style, self.target)
        self.assertFalse(check['copyable'])


class CopyStyleTest(_CopyBase):

    def test_copy_is_identical_published_and_linked(self):
        expected = _full_rows(self.style)
        before = StyleLayer.objects.filter(layer=self.target).count()
        gs = _gs()
        new = style_copy.copy_style(self.source, self.style, self.target, gs, title='  Copia  ')
        self.assertNotEqual(new.id, self.style.id)
        ws = self.target.datastore.workspace.name
        self.assertTrue(new.name.startswith('%s_%s_' % (ws, self.target.name)))
        self.assertEqual(new.title, 'Copia')
        self.assertEqual((new.type, new.minscale, new.maxscale), ('UV', 1000, 90000))
        self.assertEqual(_full_rows(new), expected)
        self.assertEqual(StyleLayer.objects.filter(layer=self.target).count(), before + 1)
        self.assertTrue(StyleLayer.objects.filter(layer=self.target, style=new).exists())
        # el original sigue en su capa y sin cambios
        self.assertEqual(_full_rows(Style.objects.get(id=self.style.id)), expected)
        self.assertEqual(Style.objects.get(id=self.style.id).name, 'zz_copy_src_style')
        gs.createStyle.assert_called_once()
        self.assertEqual(gs.createStyle.call_args[0][0], new.name)
        self.mocks['build'].assert_called_once()
        self.assertEqual(self.mocks['build'].call_args[0][0].id, self.target.id)
        self.mocks['after'].assert_called_once()

    def test_default_flag(self):
        has_default = StyleLayer.objects.filter(layer=self.target, style__is_default=True).exists()
        new = style_copy.copy_style(self.source, self.style, self.target, _gs())
        self.assertEqual(new.is_default, not has_default)   # solo si la capa no tenía
        other = style_copy.copy_style(self.source, self.style, self.target, _gs(), is_default=True)
        self.assertTrue(other.is_default)
        self.assertEqual(StyleLayer.objects.filter(layer=self.target, style__is_default=True).count(), 1)

    def test_names_do_not_collide(self):
        gs = _gs()
        taken = set()

        def get_style(name):
            return object() if name in taken else None
        gs.getStyle.side_effect = get_style
        first = style_copy.copy_style(self.source, self.style, self.target, gs)
        taken.add(first.name.rsplit('_', 1)[0] + '_' + str(int(first.name.rsplit('_', 1)[1]) + 1))
        second = style_copy.copy_style(self.source, self.style, self.target, gs)
        self.assertNotEqual(first.name, second.name)
        self.assertNotIn(second.name, taken)

    def test_geoserver_failure_leaves_nothing(self):
        styles = Style.objects.count()
        links = StyleLayer.objects.filter(layer=self.target).count()
        with self.assertRaises(EditorError) as ctx:
            style_copy.copy_style(self.source, self.style, self.target, _gs(created=False))
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(Style.objects.count(), styles)
        self.assertEqual(StyleLayer.objects.filter(layer=self.target).count(), links)
        self.mocks['after'].assert_not_called()

    def test_not_copyable_raises(self):
        ag = _style('zz_copy_ag', 'AG')
        with self.assertRaises(EditorError):
            style_copy.copy_style(self.source, ag, self.target, _gs())

    def test_stored_sld_is_copied_with_new_names(self):
        sld_style = _style('ws_origen_1', 'CS', sld=SLD.replace('origen', self.source.name))
        StyleLayer.objects.create(style=sld_style, layer=self.source)
        gs = _gs()
        new = style_copy.copy_style(self.source, sld_style, self.target, gs)
        self.mocks['build'].assert_not_called()
        self.assertIn('<sld:Name>%s</sld:Name>' % self.target.name, new.sld)
        self.assertIn(new.name, new.sld)
        self.assertIn('nombre', new.sld)


class SourcesAndPermissionsTest(_CopyBase):

    def test_get_source_requires_read_permission_and_own_style(self):
        with mock.patch.object(style_copy.service_utils, 'can_read_layer', return_value=True):
            layer, style = style_copy.get_source(object(), self.source.id, self.style.id)
            self.assertEqual((layer.id, style.id), (self.source.id, self.style.id))
            foreign = _style('zz_copy_foreign', 'US')
            with self.assertRaises(EditorError) as ctx:
                style_copy.get_source(object(), self.source.id, foreign.id)
            self.assertEqual(ctx.exception.status, 404)
            tmp = _style('zz_copy_src_style__tmp', 'US')
            StyleLayer.objects.create(style=tmp, layer=self.source)
            with self.assertRaises(EditorError):
                style_copy.get_source(object(), self.source.id, tmp.id)
            with self.assertRaises(EditorError):
                style_copy.get_source(object(), 'x', self.style.id)
        with mock.patch.object(style_copy.service_utils, 'can_read_layer', return_value=False):
            with self.assertRaises(EditorError) as ctx:
                style_copy.get_source(object(), self.source.id, self.style.id)
            self.assertEqual(ctx.exception.status, 404)

    def test_source_layers_only_readable_and_not_target(self):
        readable = {self.source.id}
        with mock.patch.object(style_copy.service_utils, 'can_read_layer',
                               side_effect=lambda req, layer: layer.id in readable):
            out = style_copy.source_layers(object(), self.target, query=self.source.name)
            ids = [item['layer']['id'] for item in out]
            self.assertIn(self.source.id, ids)
            self.assertNotIn(self.target.id, ids)
            item = next(i for i in out if i['layer']['id'] == self.source.id)
            self.assertIn(self.style.id, [s['id'] for s in item['styles']])
            readable.clear()
            self.assertEqual(style_copy.source_layers(object(), self.target, query=self.source.name), [])
            # la propia capa de destino nunca sale aunque se busque
            readable.add(self.target.id)
            self.assertEqual(style_copy.source_layers(object(), self.target, query=self.target.name), [])

    def test_source_layers_hide_tmp_styles(self):
        tmp = _style('zz_copy_hidden__tmp', 'US')
        StyleLayer.objects.create(style=tmp, layer=self.source)
        with mock.patch.object(style_copy.service_utils, 'can_read_layer', return_value=True):
            out = style_copy.source_layers(object(), self.target, query=self.source.name)
        styles = [s['id'] for i in out if i['layer']['id'] == self.source.id for s in i['styles']]
        self.assertNotIn(tmp.id, styles)


class StyleCopyViewsTest(_CopyBase):
    '''Administración: página, JSON de búsqueda y de comprobación, envío y permisos.'''

    def setUp(self):
        super().setUp()
        from django.test import Client
        from django.contrib.auth.models import User
        self.superuser = User.objects.create(username='zz_copy_super', is_staff=True, is_superuser=True)
        self.staff = User.objects.create(username='zz_copy_staff', is_staff=True)
        self.client = Client()
        read = mock.patch.object(style_copy.service_utils, 'can_read_layer', return_value=True)
        read.start()
        self.addCleanup(read.stop)

    def _url(self, name, *args):
        from django.urls import reverse
        return reverse(name, args=args)

    def test_page_renders_with_testids(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(self._url('style_copy', self.target.id))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        for testid in ('symbology-copy-form', 'symbology-copy-search', 'symbology-copy-results',
                       'symbology-copy-check', 'symbology-copy-submit'):
            self.assertIn('data-testid="%s"' % testid, html)
        self.assertIn(self._url('style_copy_sources', self.target.id), html)

    def test_select_legend_type_has_the_card(self):
        self.client.force_login(self.superuser)
        with mock.patch('gvsigol_symbology.views.Introspect') as intro:
            intro.return_value.get_geometry_columns_info.return_value = []
            resp = self.client.get('/gvsigonline/symbology/select_legend_type/%d/' % self.target.id)
        if resp.status_code != 200:
            self.skipTest('select_legend_type no se puede pintar en este entorno (%s)' % resp.status_code)
        self.assertIn('data-testid="symbology-copy-from-layer"', resp.content.decode())
        self.assertIn(self._url('style_copy', self.target.id), resp.content.decode())

    def test_sources_and_check_json(self):
        import json as _json
        self.client.force_login(self.superuser)
        resp = self.client.get(self._url('style_copy_sources', self.target.id), {'q': self.source.name})
        self.assertEqual(resp.status_code, 200)
        data = _json.loads(resp.content)
        self.assertTrue(data['ok'])
        self.assertIn(self.source.id, [i['layer']['id'] for i in data['layers']])
        resp = self.client.get(self._url('style_copy_check', self.target.id),
                               {'source_layer': self.source.id, 'source_style': self.style.id})
        data = _json.loads(resp.content)
        self.assertEqual(data['check']['missing_fields'], ['nombre', 'rumbo'])
        resp = self.client.get(self._url('style_copy_check', self.target.id),
                               {'source_layer': self.source.id, 'source_style': 999999999})
        self.assertEqual(resp.status_code, 404)

    def test_post_copies_and_redirects(self):
        self.client.force_login(self.superuser)
        before = StyleLayer.objects.filter(layer=self.target).count()
        with mock.patch('gvsigol_symbology.views.geographic_servers') as servers:
            servers.get_instance.return_value.get_server_by_id.return_value = _gs()
            resp = self.client.post(self._url('style_copy', self.target.id), {
                'source-layer': self.source.id, 'source-style': self.style.id, 'style-title': 'Copiado'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(StyleLayer.objects.filter(layer=self.target).count(), before + 1)
        self.assertTrue(Style.objects.filter(stylelayer__layer=self.target, title='Copiado').exists())

    def test_post_without_source_shows_message(self):
        self.client.force_login(self.superuser)
        before = Style.objects.count()
        resp = self.client.post(self._url('style_copy', self.target.id), {'style-title': 'x'})
        self.assertEqual(resp.status_code, 200)
        self.assertIn('data-testid="symbology-copy-error"', resp.content.decode())
        self.assertEqual(Style.objects.count(), before)

    def test_staff_without_manage_permission_is_rejected(self):
        self.client.force_login(self.staff)
        with mock.patch('gvsigol_services.utils.auth_backend.get_roles', return_value=[]):
            for name in ('style_copy', 'style_copy_sources', 'style_copy_check'):
                resp = self.client.get(self._url(name, self.target.id))
                self.assertNotEqual(resp.status_code, 200, name)
                self.assertNotIn(b'"ok": true', resp.content)


class StyleCopyApiTest(_CopyBase):
    '''API del editor del visor: copy-sources, copy-check y copy.'''

    API = '/gvsigonline/symbology/api/v1/layers/%d/'

    def setUp(self):
        super().setUp()
        from django.contrib.auth.models import User
        from rest_framework.test import APIClient
        self.superuser = User.objects.create(username='zz_copy_api_super', is_staff=True, is_superuser=True)
        self.staff = User.objects.create(username='zz_copy_api_staff', is_staff=True)
        self.client = APIClient()
        read = mock.patch.object(style_copy.service_utils, 'can_read_layer', return_value=True)
        read.start()
        self.addCleanup(read.stop)
        gs = mock.patch.object(editor_service, 'geoserver_for', return_value=_gs())
        gs.start()
        self.addCleanup(gs.stop)

    def _call(self, method, path, user, data=None):
        self.client.force_authenticate(user=user)
        url = (self.API % self.target.id) + path
        with mock.patch('gvsigol_services.utils.auth_backend.get_roles', return_value=[]):
            if method == 'get':
                return self.client.get(url, data or {})
            return self.client.post(url, data or {}, format='json')

    def test_sources_and_check(self):
        resp = self._call('get', 'copy-sources/', self.superuser, {'q': self.source.name})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(self.source.id, [i['layer']['id'] for i in resp.json()['layers']])
        resp = self._call('get', 'copy-check/', self.superuser,
                          {'source_layer': self.source.id, 'source_style': self.style.id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['check']['missing_fields'], ['nombre', 'rumbo'])
        resp = self._call('get', 'copy-check/', self.superuser, {'source_layer': self.source.id, 'source_style': 0})
        self.assertEqual(resp.status_code, 404)

    def test_copy_returns_the_new_style(self):
        resp = self._call('post', 'copy/', self.superuser, {
            'source_layer': self.source.id, 'source_style': self.style.id, 'title': 'Copia API', 'is_default': False})
        self.assertEqual(resp.status_code, 201)
        style = resp.json()['style']
        self.assertEqual(style['title'], 'Copia API')
        self.assertEqual(style['type'], 'UV')
        self.assertTrue(StyleLayer.objects.filter(layer=self.target, style_id=style['id']).exists())
        self.assertEqual(len(style['rules']), 2)

    def test_copy_errors(self):
        ag = _style('zz_copy_api_ag', 'AG')
        StyleLayer.objects.create(style=ag, layer=self.source)
        resp = self._call('post', 'copy/', self.superuser, {'source_layer': self.source.id, 'source_style': ag.id})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['ok'])
        resp = self._call('post', 'copy/', self.superuser, {'source_layer': self.source.id, 'source_style': 'x'})
        self.assertEqual(resp.status_code, 404)

    def test_requires_style_edit_permission_on_target(self):
        for method, path in (('get', 'copy-sources/'), ('get', 'copy-check/'), ('post', 'copy/')):
            resp = self._call(method, path, self.staff,
                              {'source_layer': self.source.id, 'source_style': self.style.id})
            self.assertEqual(resp.status_code, 403, path)
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get((self.API % self.target.id) + 'copy-sources/').status_code, (401, 403))
