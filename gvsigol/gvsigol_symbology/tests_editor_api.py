# -*- coding: utf-8 -*-
'''
Tests del editor de simbología del visor (editor_service.py / editor_api.py).

- Permisos: can_edit_style debe dar exactamente lo mismo que los decoradores de las vistas
  (staff_required + layer_manager_required) para cada perfil de usuario.
- Detalle de estilos: mismos datos que las vistas *_update (goldens en test_golden/editor_*).
- API: autenticación, 403/404 y forma de las respuestas.
'''
import json
from unittest import mock

from django.contrib.auth.models import AnonymousUser, User
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient

from gvsigol_services.models import Layer, LayerManageRole
from gvsigol_symbology import editor_service as svc
from gvsigol_symbology.models import (Style, StyleLayer, ColorMap, ColorMapEntry, RasterSymbolizer,
                                      Library, LibraryRule)
from gvsigol_symbology.tests import GoldenMixin, _style, _rule, _poly, _mark, _text

API = '/gvsigonline/symbology/api/v1/'
ROLE = 'zz_symb_editor_role'


def _vector_layer():
    return (Layer.objects.filter(external=False, type='v_PostGIS')
            .select_related('datastore__workspace__server').first())


def _user(name, staff=False, superuser=False):
    return User.objects.create(username=name, is_staff=staff, is_superuser=superuser)


class _Profiles(object):
    '''Perfiles de la matriz de permisos sobre una capa real (todo se deshace al acabar el test).'''

    def make_profiles(self, layer):
        creator_staff = _user('zz_symb_creator_staff', staff=True)
        creator_nostaff = _user('zz_symb_creator_nostaff')
        LayerManageRole.objects.create(layer=layer, role=ROLE)
        return {
            'anonymous': (AnonymousUser(), [], None),
            'superuser': (_user('zz_symb_super', staff=True, superuser=True), [], None),
            'superuser_not_staff': (_user('zz_symb_super_ns', superuser=True), [], None),
            'staff_creator': (creator_staff, [], creator_staff.username),
            'creator_not_staff': (creator_nostaff, [], creator_nostaff.username),
            'staff_manager_role': (_user('zz_symb_mgr', staff=True), [ROLE], None),
            'staff_without_role': (_user('zz_symb_norole', staff=True), ['zz_other_role'], None),
            'not_staff_with_role': (_user('zz_symb_nostaff_role'), [ROLE], None),
        }


class CanEditStyleMatchesViewsTest(_Profiles, TestCase):
    '''can_edit_style == staff_required + layer_manager_required para cada perfil.'''

    EXPECTED = {
        'anonymous': False, 'superuser': True, 'superuser_not_staff': False, 'staff_creator': True,
        'creator_not_staff': False, 'staff_manager_role': True, 'staff_without_role': False,
        'not_staff_with_role': False,
    }

    def setUp(self):
        self.layer = _vector_layer()
        if self.layer is None:
            self.skipTest('No hay capas vectoriales en la BD')
        self.rf = RequestFactory()

    def _legacy_allows(self, request, layer_id):
        from gvsigol_auth.utils import staff_required
        from gvsigol_symbology.views import layer_manager_required

        @staff_required
        @layer_manager_required
        def view(request, layer_id=None):
            return HttpResponse('ok')
        resp = view(request, layer_id=layer_id)
        return resp.status_code == 200 and resp.content == b'ok'

    def test_matrix(self):
        profiles = self.make_profiles(self.layer)
        original_creator = self.layer.created_by
        for name, (user, roles, created_by) in profiles.items():
            with self.subTest(name):
                Layer.objects.filter(id=self.layer.id).update(created_by=created_by or original_creator)
                layer = Layer.objects.get(id=self.layer.id)
                request = self.rf.get('/')
                request.user = user
                with mock.patch('gvsigol_services.utils.auth_backend.get_roles', return_value=roles), \
                        mock.patch('gvsigol_auth.utils.render', return_value=HttpResponse('denied', status=200)):
                    legacy = self._legacy_allows(request, layer.id)
                    new = svc.can_edit_style(request, layer)
                self.assertEqual(new, legacy, 'Distinto de las vistas para %s' % name)
                self.assertEqual(new, self.EXPECTED[name])

    def test_external_layer_never_editable(self):
        superuser = _user('zz_symb_super_ext', staff=True, superuser=True)
        self.layer.external = True
        self.assertFalse(svc.can_edit_style(superuser, self.layer))


def _detail_fixtures():
    '''Un estilo de cada tipo con los casos que tratan las vistas *_update.'''
    us = _style('zz_editor_us', 'US', minscale=-1, maxscale=50000)
    r = _rule(us, 'us_rule', {'type': 'is_equal_to', 'field': 'nombre', 'value': 'x'}, order=0)
    _poly(r, order=0)
    _text(r, order=1)

    uv = _style('zz_editor_uv', 'UV', minscale=1000, maxscale=-1)
    _poly(_rule(uv, 'uv_a', {'type': 'is_equal_to', 'property_name': 'tipo', 'value': 'a'}, order=0))
    _poly(_rule(uv, 'uv_b', {'type': 'is_equal_to', 'property_name': 'tipo', 'value': 'b'}, order=1), fill='#00ff00')

    inn = _style('zz_editor_in', 'IN')
    _poly(_rule(inn, 'in_0', [{'type': 'is_between', 'field': 'poblacion', 'value1': 0, 'value2': 10}], order=0))
    _poly(_rule(inn, 'in_1', [{'type': 'is_between', 'field': 'poblacion', 'value1': 10, 'value2': 20}], order=1))
    _text(_rule(inn, 'in_1_text', '', order=2))

    ex = _style('zz_editor_ex', 'EX')
    _poly(_rule(ex, 'ex_0', {'type': 'is_greater_than', 'field': 'superficie', 'value': 5}, order=0))

    # Reglas insertadas en el orden de «order»: sld_builder no ordena (lee en orden físico) y al
    # guardar, como con el editor clásico, quedan insertadas por «order».
    cp = _style('zz_editor_cp', 'CP')
    _mark(_rule(cp, 'cp_a', '', order=0), wkn='square')
    _mark(_rule(cp, 'cp_b', '', order=1))

    ct = _style('zz_editor_ct', 'CT')
    cm = ColorMap.objects.create(type='ramp', extended=False)
    ColorMapEntry.objects.create(color_map=cm, order=1, color='#ffffff', quantity=100, label='max', opacity=1)
    ColorMapEntry.objects.create(color_map=cm, order=0, color='#000000', quantity=0, label='min', opacity=0.5)
    RasterSymbolizer.objects.create(rule=_rule(ct, 'ct_rule', ''), order=0, opacity=1, color_map=cm)

    cs = _style('zz_editor_cs', 'CS', sld='<StyledLayerDescriptor/>')
    mc = _style('zz_editor_mc', 'MC', sld='<StyledLayerDescriptor>heat</StyledLayerDescriptor>')
    return [us, uv, inn, ex, cp, ct, cs, mc]


def _normalized(detail):
    '''Quita los id (dependen de la secuencia de la BD) para comparar con el golden.'''
    text = json.dumps(detail, indent=1, sort_keys=True, default=str)
    data = json.loads(text)

    def strip(o):
        if isinstance(o, dict):
            return {k: ('ID' if k == 'id' else strip(v)) for k, v in o.items() if k != 'fingerprint'}
        if isinstance(o, list):
            return [strip(v) for v in o]
        return o
    return json.dumps(strip(data), indent=1, sort_keys=True)


class StyleDetailCharacterizationTest(GoldenMixin, TestCase):
    '''El detalle de cada tipo de estilo (lo que recibe el editor del visor).'''

    def test_detail_per_type(self):
        for style in _detail_fixtures():
            with self.subTest(style.type):
                self.assertGolden('editor_detail_%s.json' % style.type, _normalized(svc.style_detail(style)))

    def test_rules_identical_to_update_views(self):
        from gvsigol_symbology.views import _rule_to_dict
        from gvsigol_symbology.models import Rule
        for style in _detail_fixtures():
            if style.type not in svc.RULE_TYPES:
                continue
            with self.subTest(style.type):
                qs = Rule.objects.filter(style=style).order_by('order', 'id')
                expected = []
                for r in qs:
                    rule = _rule_to_dict(r)
                    rule['symbolizers'] = [svc.plain_symbolizer(sym) for sym in rule['symbolizers']]
                    rule['filter'] = json.loads(rule['filter']) if rule['filter'] else ''
                    expected.append(rule)
                self.assertEqual(svc.style_detail(style)['rules'], expected)

    def test_plain_symbolizer_keeps_every_field(self):
        from gvsigol_symbology import utils
        from gvsigol_symbology.models import Symbolizer
        style = _style('zz_editor_plain', 'US')
        rule = _rule(style, 'r', '')
        poly = _poly(rule, order=0)
        poly.options = json.dumps({'v': 1, 'fill': {'pattern': 'slash'}})
        poly.save()
        _text(rule, order=1)
        for sym in Symbolizer.objects.filter(rule=rule).order_by('order'):
            raw = utils.symbolizer_to_json(sym)
            fields = json.loads(raw['json'])[0]['fields']
            plain = svc.plain_symbolizer(raw)
            self.assertEqual(plain['type'], raw['type'])
            self.assertEqual(plain['order'], raw['order'])
            self.assertEqual(set(plain) - {'type', 'order'}, set(fields))
        plain_poly = svc.plain_symbolizer(utils.symbolizer_to_json(Symbolizer.objects.get(id=poly.id)))
        self.assertEqual(plain_poly['options'], {'v': 1, 'fill': {'pattern': 'slash'}})

    def test_fingerprint_changes_with_content(self):
        style = _style('zz_editor_fp', 'US')
        rule = _rule(style, 'r', '')
        sym = _poly(rule)
        before = svc.style_detail(style)['fingerprint']
        self.assertEqual(before, svc.style_detail(style)['fingerprint'])
        sym.fill = '#123456'
        sym.save()
        self.assertNotEqual(before, svc.style_detail(style)['fingerprint'])


class EditorConfTest(TestCase):
    '''editor-conf: lo mismo que get_conf pero en JSON plano y sin datos de sesión.'''

    FIELDS = [
        {'name': 'nombre', 'binding': 'java.lang.String'},
        {'name': 'poblacion', 'binding': 'java.lang.Integer'},
        {'name': 'geom', 'binding': 'org.locationtech.jts.geom.MultiPolygon'},
    ]

    def setUp(self):
        self.layer = _vector_layer()
        if self.layer is None:
            self.skipTest('No hay capas vectoriales en la BD')

    def _conf(self, style_type):
        import copy
        from gvsigol_symbology import utils
        gs = mock.Mock()
        gs.getResourceInfo.return_value = ('featureType', {})
        gs.getSupportedFonts.return_value = json.dumps({'fonts': ['Verdana', 'Arial']})
        req = RequestFactory().get('/')
        req.session = {}
        req.user = AnonymousUser()
        with mock.patch('gvsigol_services.geographic_servers.get_instance') as inst, \
                mock.patch.object(utils, 'get_fields', side_effect=lambda r: copy.deepcopy(self.FIELDS)), \
                mock.patch.object(svc, '_is_points', return_value=True):
            inst.return_value.get_server_by_id.return_value = gs
            return svc.editor_conf(req, self.layer, style_type)

    def test_vector_types_are_plain_json(self):
        for style_type in ('US', 'UV', 'IN', 'EX', 'CP', 'MC', 'CS'):
            with self.subTest(style_type):
                conf = self._conf(style_type)
                json.dumps(conf)  # sin QuerySet ni objetos
                self.assertEqual(conf['type'], style_type)
                self.assertNotIn('username', conf)
                self.assertNotIn('gs_proxy', conf)
                self.assertTrue(conf['style_name'])
                if style_type != 'CS':
                    self.assertEqual(conf['feature_type'], 'PolygonSymbolizer')
                    self.assertEqual(conf['fonts'], ['Arial', 'Verdana'])
                if style_type in ('US', 'UV', 'IN', 'EX', 'CP'):
                    self.assertEqual([f['name'] for f in conf['fields']], ['nombre', 'poblacion'])
                    self.assertIsInstance(conf['libraries'], list)
                if style_type in ('IN', 'MC'):
                    self.assertEqual([f['name'] for f in conf['numeric_fields']], ['poblacion'])
                if style_type in ('UV', 'IN', 'MC'):
                    self.assertIsInstance(conf['ramp_libraries'], list)

    def test_raster_type_rejected_on_vector_layer(self):
        with self.assertRaises(svc.EditorError) as ctx:
            self._conf('CT')
        self.assertEqual(ctx.exception.status, 400)


class EditorApiTest(TestCase):
    '''Endpoints: autenticación, permisos, 404 de estilos ajenos y forma de la respuesta.'''

    def setUp(self):
        self.layer = _vector_layer()
        if self.layer is None:
            self.skipTest('No hay capas vectoriales en la BD')
        self.style = _style('zz_editor_api_style', 'US')
        _poly(_rule(self.style, 'r', ''))
        StyleLayer.objects.create(style=self.style, layer=self.layer)
        self.tmp = _style('zz_editor_api_style__tmp', 'US')
        StyleLayer.objects.create(style=self.tmp, layer=self.layer)
        self.foreign = _style('zz_editor_api_foreign', 'US')
        self.superuser = _user('zz_symb_api_super', staff=True, superuser=True)
        self.staff = _user('zz_symb_api_staff', staff=True)
        self.plain = _user('zz_symb_api_plain')
        self.client = APIClient()
        patcher = mock.patch.object(svc, '_is_points', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _get(self, url, user=None, roles=()):
        self.client.force_authenticate(user=user)
        with mock.patch('gvsigol_services.utils.auth_backend.get_roles', return_value=list(roles)):
            return self.client.get(API + url)

    def test_anonymous_is_rejected(self):
        self.assertIn(self._get('layers/%d/styles/' % self.layer.id).status_code, (401, 403))

    def test_staff_without_role_forbidden(self):
        resp = self._get('layers/%d/styles/' % self.layer.id, self.staff)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['ok'], False)

    def test_staff_with_manager_role_allowed(self):
        LayerManageRole.objects.create(layer=self.layer, role=ROLE)
        resp = self._get('layers/%d/styles/' % self.layer.id, self.staff, [ROLE])
        self.assertEqual(resp.status_code, 200)

    def test_superuser_lists_styles_without_tmp(self):
        resp = self._get('layers/%d/styles/' % self.layer.id, self.superuser)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        names = [s['name'] for s in data['styles']]
        self.assertIn(self.style.name, names)
        self.assertNotIn(self.tmp.name, names)
        self.assertEqual(data['allowed_types'], ['US', 'UV', 'IN', 'EX', 'MC', 'CS'])
        self.assertEqual(data['layer']['id'], self.layer.id)

    def test_style_detail(self):
        resp = self._get('layers/%d/styles/%d/' % (self.layer.id, self.style.id), self.superuser)
        self.assertEqual(resp.status_code, 200)
        style = resp.json()['style']
        self.assertEqual(style['type'], 'US')
        self.assertEqual(len(style['rules']), 1)
        self.assertTrue(style['fingerprint'])

    def test_foreign_and_tmp_styles_not_found(self):
        for style in (self.foreign, self.tmp):
            with self.subTest(style.name):
                resp = self._get('layers/%d/styles/%d/' % (self.layer.id, style.id), self.superuser)
                self.assertEqual(resp.status_code, 404)

    def test_missing_layer_not_found(self):
        self.assertEqual(self._get('layers/999999999/styles/', self.superuser).status_code, 404)

    def test_unique_values_requires_field(self):
        resp = self._get('layers/%d/unique-values/' % self.layer.id, self.superuser)
        self.assertEqual(resp.status_code, 400)

    def test_libraries_staff_only(self):
        lib = Library.objects.create(name='zz_editor_lib')
        style = _style('zz_editor_lib_style', 'US')
        rule = _rule(style, 'lib_rule', '')
        _poly(rule)
        LibraryRule.objects.create(library=lib, rule=rule)
        self.assertEqual(self._get('libraries/', self.plain).status_code, 403)
        resp = self._get('libraries/', self.staff)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('zz_editor_lib', [l['name'] for l in resp.json()['libraries']])
        rules = self._get('libraries/%d/symbols/' % lib.id, self.staff).json()['rules']
        self.assertEqual([r['name'] for r in rules], ['lib_rule'])
        self.assertEqual(rules[0]['symbolizers'][0]['type'], 'PolygonSymbolizer')
        self.assertEqual(self._get('ramp-libraries/', self.staff).status_code, 200)


    def test_presets(self):
        '''Catálogo de predefinidos: cualquier usuario autenticado, filtro por tipo y traducido con ?lang=.'''
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get(API + 'presets/').status_code, (401, 403))
        resp = self._get('presets/', self.plain)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(sorted(resp.json()['catalog']), ['LineSymbolizer', 'PointSymbolizer', 'PolygonSymbolizer'])
        resp = self._get('presets/?feature_type=LineSymbolizer&lang=es', self.plain)
        catalog = resp.json()['catalog']
        self.assertEqual(list(catalog), ['LineSymbolizer'])
        road = next(p for p in catalog['LineSymbolizer']['presets'] if p['id'] == 'main_road')
        self.assertEqual(road['name'], 'Carretera principal')
        self.assertEqual([s['order'] for s in road['symbolizers']], [0, 1])
        self.assertEqual(self._get('presets/?feature_type=Nope', self.plain).status_code, 400)

# --- F2: escritura ------------------------------------------------------------------------------

from gvsigol_symbology import sld_builder, utils as sym_utils  # noqa: E402
from gvsigol_symbology.models import Rule, Symbolizer  # noqa: E402
from gvsigol_symbology.tests import POLYGON_GEOM, POINT_GEOM, GOLDEN_DIR  # noqa: E402


def _gs():
    gs = mock.Mock()
    gs.createStyle.return_value = True
    gs.createOverwrittenStyle.return_value = True
    gs.updateStyle.return_value = True
    gs.setLayerStyle.return_value = True
    gs.deleteStyle.return_value = True
    gs.getStyle.return_value = None  # GeoServer sin estilos ajenos con esos nombres
    gs.last_style_error = None
    return gs


def _attach(style, layer):
    StyleLayer.objects.create(style=style, layer=layer)
    return style


def _rows(style):
    '''Contenido guardado del estilo sin ids (para comparar antes y después).'''
    return _normalized(svc.style_detail(style))


class _WriteBase(TestCase):
    def setUp(self):
        self.layer = _vector_layer()
        if self.layer is None:
            self.skipTest('No hay capas vectoriales en la BD')
        self.gs = _gs()
        for target, value in ((svc, 'geoserver_for'), ):
            patcher = mock.patch.object(target, value, return_value=self.gs)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(svc, '_is_points', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.request = RequestFactory().post('/')
        self.request.user = _user('zz_symb_writer', staff=True, superuser=True)
        self.request.session = {}

    def build(self, style, geom=POLYGON_GEOM):
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=geom):
            return sld_builder.build_sld(self.layer, style)


class WriteRoundTripTest(_WriteBase):
    '''Leer con la API y guardar sin cambios deja el mismo SLD y el mismo contenido.'''

    def test_rule_types(self):
        for style in _detail_fixtures():
            if style.type not in svc.RULE_TYPES + ('CT',):
                continue
            with self.subTest(style.type):
                _attach(style, self.layer)
                geom = POINT_GEOM if style.type == 'CP' else POLYGON_GEOM
                sld_before = self.build(style, geom)
                rows_before = _rows(style)
                payload = json.loads(json.dumps(svc.style_detail(style)))  # como lo recibe el visor
                with mock.patch.object(sym_utils, 'get_geometry_field', return_value=geom):
                    svc.update_style(self.request, self.layer, style, payload)
                style = Style.objects.get(id=style.id)
                self.assertEqual(self.build(style, geom), sld_before)
                rows_after = _rows(style)
                if style.type in ('US', 'IN'):
                    # is_actived de TextSymbolizer nunca se guarda desde el editor (también en el clásico)
                    rows_before = rows_before.replace('"is_actived": true', '"is_actived": false')
                self.assertEqual(rows_after, rows_before)

    def test_sld_types(self):
        for style in _detail_fixtures():
            if style.type not in svc.SLD_TYPES:
                continue
            with self.subTest(style.type):
                _attach(style, self.layer)
                payload = dict(svc.style_detail(style), sld='<StyledLayerDescriptor>new</StyledLayerDescriptor>',
                               title='nuevo')
                detail = svc.update_style(self.request, self.layer, style, payload)
                self.assertEqual(detail['sld'], '<StyledLayerDescriptor>new</StyledLayerDescriptor>')
                self.assertEqual(detail['title'], 'nuevo')

    def test_classic_editor_symbolizers_reach_factory_unchanged(self):
        '''Lo que manda el editor clásico (toJSON) y lo que manda el visor (plano) da el mismo JSON.'''
        import os
        with open(os.path.join(GOLDEN_DIR, 'symbol_editor_output.json'), encoding='utf-8') as f:
            payloads = json.load(f)
        for name, payload in payloads.items():
            with self.subTest(name):
                classic = {k: v for k, v in payload['json'].items() if k not in ('id', 'type', 'order')}
                if classic.get('options') is None:
                    classic.pop('options', None)
                plain = dict(classic, type=payload['type'], order=0)
                sent = svc._symbolizer_in(plain)
                self.assertEqual(json.loads(sent['json']), classic)
                self.assertEqual(sent['type'], payload['type'])


class WriteOperationsTest(_WriteBase):

    def _payload(self, **kw):
        data = {'type': 'US', 'title': 'Nuevo', 'is_default': False, 'minscale': None, 'maxscale': None,
                'rules': [{'name': 'r1', 'title': 'Regla', 'filter': '', 'order': 0, 'symbolizers': [
                    {'type': 'PolygonSymbolizer', 'order': 0, 'fill': '#336699', 'fill_opacity': 0.6,
                     'stroke': '#000000', 'stroke_width': 1, 'stroke_opacity': 1, 'stroke_dash_array': 'none'}]}]}
        data.update(kw)
        return data

    def _create(self, **kw):
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            return svc.create_style(self.request, self.layer, self._payload(**kw))

    def test_create_unique_symbol(self):
        detail = self._create(name='zz_editor_new_style')
        style = Style.objects.get(id=detail['id'])
        self.assertTrue(StyleLayer.objects.filter(style=style, layer=self.layer).exists())
        self.assertEqual(style.type, 'US')
        self.assertEqual(detail['rules'][0]['symbolizers'][0]['fill'], '#336699')
        self.gs.createStyle.assert_called_once()
        self.gs.reload_nodes.assert_called()

    def test_create_default_name(self):
        detail = self._create()
        ws = self.layer.datastore.workspace
        self.assertTrue(detail['name'].startswith(ws.name + '_' + self.layer.name + '_'))

    def test_create_rejects_bad_input(self):
        _style('zz_editor_taken', 'US')
        cases = {
            'existing name': dict(name='zz_editor_taken'),
            'invalid name': dict(name='bad name/..'),
            'tmp name': dict(name='x__tmp'),
            'raster type on vector': dict(type='CT'),
            'no rules': dict(rules=[]),
            'bad symbolizer': dict(rules=[{'name': 'r', 'symbolizers': [{'type': 'Evil'}]}]),
            'bad filter': dict(rules=[{'name': 'r', 'filter': '{roto', 'symbolizers': []}]),
        }
        for label, kw in cases.items():
            with self.subTest(label):
                with self.assertRaises(svc.EditorError) as ctx:
                    self._create(**kw)
                self.assertEqual(ctx.exception.status, 400)

    def test_geoserver_failure_leaves_nothing(self):
        self.gs.createStyle.return_value = False
        with self.assertRaises(svc.EditorError):
            self._create(name='zz_editor_gs_fail')
        self.assertFalse(Style.objects.filter(name='zz_editor_gs_fail').exists())

    def test_update_requires_current_fingerprint(self):
        style = _attach(_style('zz_editor_fp_upd', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        with self.assertRaises(svc.EditorError) as ctx:
            svc.update_style(self.request, self.layer, style, self._payload())
        self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(svc.EditorConflict) as ctx:
            svc.update_style(self.request, self.layer, style, self._payload(fingerprint='otra'))
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.current['id'], style.id)

    def test_update_changes_rules(self):
        style = _attach(_style('zz_editor_upd', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        fp = svc.style_detail(style)['fingerprint']
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            detail = svc.update_style(self.request, self.layer, style, self._payload(fingerprint=fp, title='Cambiado'))
        self.assertEqual(detail['title'], 'Cambiado')
        self.assertEqual(detail['rules'][0]['symbolizers'][0]['fill'], '#336699')
        self.assertNotEqual(detail['fingerprint'], fp)

    def test_update_cannot_change_type(self):
        style = _attach(_style('zz_editor_type', 'US'), self.layer)
        with self.assertRaises(svc.EditorError):
            svc.update_style(self.request, self.layer, style, self._payload(type='UV'))

    def test_default_style_stays_default(self):
        from gvsigol_symbology.models import StyleLayer as SL
        style = _attach(_style('zz_editor_def', 'US', is_default=True), self.layer)
        _poly(_rule(style, 'r', ''))
        fp = svc.style_detail(style)['fingerprint']
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            detail = svc.update_style(self.request, self.layer, style,
                                      self._payload(fingerprint=fp, is_default=False))
        self.assertTrue(detail['is_default'])
        self.assertTrue(SL.objects.filter(layer=self.layer, style__is_default=True).exists())

    def test_delete_rules(self):
        only = Layer.objects.filter(external=False, type='v_PostGIS').exclude(id=self.layer.id).first()
        default = _attach(_style('zz_editor_del_def', 'US', is_default=True), self.layer)
        other = _attach(_style('zz_editor_del_other', 'US'), self.layer)
        with self.assertRaises(svc.EditorError):
            svc.delete_style(self.layer, other, {})  # sin huella
        with self.assertRaises(svc.EditorError) as ctx:
            svc.delete_style(self.layer, default, {'fingerprint': svc.style_detail(default)['fingerprint']})
        self.assertEqual(ctx.exception.status, 400)
        svc.delete_style(self.layer, other, {'fingerprint': svc.style_detail(other)['fingerprint']})
        self.assertFalse(Style.objects.filter(id=other.id).exists())
        self.gs.deleteStyle.assert_called_with('zz_editor_del_other')
        if only is not None:
            StyleLayer.objects.filter(layer=only).delete()
            last = _attach(_style('zz_editor_del_last', 'US'), only)
            with self.assertRaises(svc.EditorError):
                svc.delete_style(only, last, {'fingerprint': svc.style_detail(last)['fingerprint']})

    def test_set_default(self):
        old = _attach(_style('zz_editor_old_def', 'US'), self.layer)
        Style.objects.filter(stylelayer__layer=self.layer).update(is_default=False)
        Style.objects.filter(id=old.id).update(is_default=True)
        new = _attach(_style('zz_editor_new_def', 'US'), self.layer)
        detail = svc.set_default(self.layer, new)
        self.assertTrue(detail['is_default'])
        self.assertFalse(Style.objects.get(id=old.id).is_default)
        self.gs.setLayerStyle.assert_called_with(self.layer, 'zz_editor_new_def', True)

    def test_set_default_rolls_back_if_geoserver_fails(self):
        old = _attach(_style('zz_editor_rb_old', 'US'), self.layer)
        Style.objects.filter(stylelayer__layer=self.layer).update(is_default=False)
        Style.objects.filter(id=old.id).update(is_default=True)
        new = _attach(_style('zz_editor_rb_new', 'US'), self.layer)
        self.gs.setLayerStyle.return_value = False
        with self.assertRaises(svc.EditorError) as ctx:
            svc.set_default(self.layer, new)
        self.assertEqual(ctx.exception.status, 502)
        self.assertTrue(Style.objects.get(id=old.id).is_default)
        self.assertFalse(Style.objects.get(id=new.id).is_default)

    def test_preview_create_update_delete(self):
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            first = svc.save_preview(self.request, self.layer, self._payload(name='zz_editor_prev', is_default=True))
            second = svc.save_preview(self.request, self.layer, self._payload(name='zz_editor_prev'))
        own = 'zz_editor_prev__u%d__tmp' % self.request.user.id
        self.assertEqual(first['style_name'], own)
        self.assertEqual(first['base_name'], 'zz_editor_prev')
        self.assertEqual(first['style_id'], second['style_id'])
        tmp = Style.objects.get(id=first['style_id'])
        self.assertFalse(tmp.is_default)
        self.assertNotIn(own, [s['name'] for s in svc.list_styles(self.layer)])
        self.assertTrue(svc.delete_preview(self.layer, 'zz_editor_prev', request=self.request))
        self.assertFalse(Style.objects.filter(id=tmp.id).exists())
        self.assertFalse(svc.delete_preview(self.layer, 'zz_editor_prev', request=self.request))

    def test_preview_of_existing_style_uses_its_name(self):
        style = _attach(_style('zz_editor_prev_ex', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            prev = svc.save_preview(self.request, self.layer, self._payload(style_id=style.id, type='UV'))
        self.assertEqual(prev['style_name'], 'zz_editor_prev_ex__u%d__tmp' % self.request.user.id)
        self.assertEqual(Style.objects.get(id=prev['style_id']).type, 'US')

    def test_saving_removes_preview(self):
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            svc.save_preview(self.request, self.layer, self._payload(name='zz_editor_prev_save'))
            self._create(name='zz_editor_prev_save')
        self.assertFalse(Style.objects.filter(name='zz_editor_prev_save__u%d__tmp' % self.request.user.id).exists())
        self.assertTrue(Style.objects.filter(name='zz_editor_prev_save').exists())

    def _other_request(self):
        other = RequestFactory().post('/')
        other.user = _user('zz_symb_writer_2', staff=True, superuser=True)
        other.session = {}
        return other

    def test_each_user_has_own_preview(self):
        '''8.4 (9): dos personas con el mismo estilo no comparten ni se borran la vista previa.'''
        style = _attach(_style('zz_editor_prev_two', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        other = self._other_request()
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            mine = svc.save_preview(self.request, self.layer, self._payload(style_id=style.id, type='US'))
            theirs = svc.save_preview(other, self.layer, self._payload(style_id=style.id, type='US'))
        self.assertNotEqual(mine['style_id'], theirs['style_id'])
        self.assertTrue(svc.delete_preview(self.layer, 'zz_editor_prev_two', request=self.request))
        self.assertFalse(Style.objects.filter(id=mine['style_id']).exists())
        self.assertTrue(Style.objects.filter(id=theirs['style_id']).exists())

    def test_saving_keeps_other_users_preview(self):
        other = self._other_request()
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            theirs = svc.save_preview(other, self.layer, self._payload(name='zz_editor_prev_keep'))
            svc.save_preview(self.request, self.layer, self._payload(name='zz_editor_prev_keep'))
            self._create(name='zz_editor_prev_keep')
        self.assertFalse(Style.objects.filter(name='zz_editor_prev_keep__u%d__tmp' % self.request.user.id).exists())
        self.assertTrue(Style.objects.filter(id=theirs['style_id']).exists())

    def test_long_names_fall_back_to_shared_preview(self):
        base = 'z' * 94
        self.assertEqual(svc.user_preview_base(self.request, base), base)
        self.assertEqual(svc.user_preview_base(self.request, 'abc'), 'abc__u%d' % self.request.user.id)
        self.assertEqual(svc.user_preview_base(None, 'abc'), 'abc')


class WriteApiPermissionsTest(_WriteBase):
    '''Las operaciones de escritura piden el mismo permiso que la lectura.'''

    def test_staff_without_role_cannot_write(self):
        style = _attach(_style('zz_editor_api_w', 'US'), self.layer)
        staff = _user('zz_symb_api_w_staff', staff=True)
        client = APIClient()
        client.force_authenticate(user=staff)
        base = API + 'layers/%d/' % self.layer.id
        calls = [
            ('post', base + 'styles/', {'type': 'US'}),
            ('put', base + 'styles/%d/' % style.id, {}),
            ('delete', base + 'styles/%d/?fingerprint=x' % style.id, None),
            ('post', base + 'styles/%d/default/' % style.id, {}),
            ('post', base + 'preview/', {'type': 'US'}),
            ('delete', base + 'preview/?name=x', None),
        ]
        with mock.patch('gvsigol_services.utils.auth_backend.get_roles', return_value=[]):
            for method, url, body in calls:
                with self.subTest(method + ' ' + url):
                    resp = getattr(client, method)(url, body, format='json') if body is not None \
                        else getattr(client, method)(url)
                    self.assertEqual(resp.status_code, 403)
        self.assertTrue(Style.objects.filter(id=style.id).exists())

    def test_conflict_response_carries_current_state(self):
        style = _attach(_style('zz_editor_api_409', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        client = APIClient()
        client.force_authenticate(user=self.request.user)
        resp = client.put(API + 'layers/%d/styles/%d/' % (self.layer.id, style.id),
                          {'fingerprint': 'vieja', 'rules': []}, format='json')
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['current']['id'], style.id)


# --- F3: can_edit_style en la configuración del proyecto ------------------------------------------

class CanEditStyleCachedTest(_Profiles, TestCase):
    '''La versión para muchas capas da lo mismo que can_edit_style y pide los roles una sola vez.'''

    def setUp(self):
        self.layers = list(Layer.objects.filter(external=False, type='v_PostGIS')
                           .select_related('datastore__workspace__server')[:3])
        if not self.layers:
            self.skipTest('No hay capas vectoriales en la BD')
        self.rf = RequestFactory()

    def test_matrix_and_single_roles_call(self):
        layer = self.layers[0]
        profiles = self.make_profiles(layer)
        original_creator = layer.created_by
        for name, (user, roles, created_by) in profiles.items():
            with self.subTest(name):
                Layer.objects.filter(id=layer.id).update(created_by=created_by or original_creator)
                fresh = [Layer.objects.get(id=l.id) for l in self.layers]
                request = self.rf.get('/')
                request.user = user
                with mock.patch('gvsigol_services.utils.auth_backend.get_roles', return_value=roles):
                    expected = [svc.can_edit_style(request, l) for l in fresh]
                with mock.patch('gvsigol_auth.auth_backend.get_roles', return_value=roles) as get_roles:
                    got = [svc.can_edit_style_cached(request, l) for l in fresh]
                self.assertEqual(got, expected)
                self.assertLessEqual(get_roles.call_count, 1)

    def test_projectapi_field(self):
        try:
            from gvsigol_plugin_projectapi.infoserializer import LayerSerializer
        except ImportError:
            self.skipTest('plugin_projectapi no instalado')
        layer = self.layers[0]
        superuser = _user('zz_symb_proj_super', staff=True, superuser=True)
        plain = _user('zz_symb_proj_plain')
        for user, expected in ((superuser, True), (plain, False)):
            request = self.rf.get('/')
            request.user = user
            serializer = LayerSerializer(context={'request': request})
            self.assertEqual(serializer.can_edit_style_(layer), expected)
        self.assertFalse(LayerSerializer(context={}).can_edit_style_(layer))
        self.assertIn('can_edit_style', LayerSerializer.Meta.fields)


class PreviewVectorTileStyleTest(_WriteBase):
    '''Vista previa en capas de teselas vectoriales: estilo Mapbox preparado como en la lista.'''

    def test_only_for_vector_tile_layers(self):
        style = _attach(_style('zz_editor_vt_no', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        self.layer.vector_tile = False
        self.assertIsNone(svc.preview_vector_tile_style(self.layer, style, 'src'))

    def test_prepared_like_layer_list(self):
        try:
            from gvsigol_plugin_featureapi import mapbox_style_converter  # noqa: F401
        except ImportError:
            self.skipTest('plugin_featureapi no instalado')
        style = _attach(_style('zz_editor_vt_yes', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        self.layer.vector_tile = True
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            out = svc.preview_vector_tile_style(self.layer, style, 'fuente_mvt')
        self.assertIsNotNone(out)
        self.assertEqual(out['style_id'], style.id)
        self.assertEqual(out['style_name'], 'zz_editor_vt_yes')
        self.assertFalse(out['default'])
        self.assertIn('icons', out)
        layers = out['mapbox_style']['layers']
        self.assertTrue(layers)
        self.assertTrue(all(l.get('source-layer') == 'fuente_mvt' for l in layers if l.get('type') != 'background'))


class LabelRuleFilterTest(_WriteBase):
    '''La regla de la etiqueta con filtro (lista de expresiones, como TextSymbolizer.filterCode).'''

    def test_label_filter_round_trip(self):
        style = _attach(_style('zz_editor_lbl_filter', 'US'), self.layer)
        _poly(_rule(style, 'main', ''))
        expr = [{'field': 'poblacion', 'operation': 'is_greater_than', 'value': '100'}]
        _text(_rule(style, 'rule_1_text', expr, order=1), order=0)
        sld_before = self.build(style)
        detail = json.loads(json.dumps(svc.style_detail(style)))
        label = [r for r in detail['rules'] if r['name'] == 'rule_1_text'][0]
        self.assertEqual(label['filter'], expr)
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            svc.update_style(self.request, self.layer, style, detail)
        style = Style.objects.get(id=style.id)
        self.assertEqual(self.build(style), sld_before)
        self.assertEqual(json.loads(Rule.objects.get(style=style, name='rule_1_text').filter), expr)


class MinMaxNormalizeTest(TestCase):
    '''minmax_values devuelve {min, max} o None, con la tabla real de la capa (source_name).'''

    def setUp(self):
        self.layer = _vector_layer()
        if self.layer is None:
            self.skipTest('No hay capas vectoriales en la BD')

    def _run(self, row, source_name='tabla_real', exc=None):
        cursor = mock.Mock()
        cursor.fetchone.return_value = row
        if exc:
            cursor.execute.side_effect = exc
        conn = mock.MagicMock()
        conn.__enter__.return_value = mock.Mock(cursor=cursor)
        with mock.patch.object(Layer, 'get_db_connection', return_value=(conn, source_name, 'esquema')):
            return svc.minmax_values(self.layer, 'poblacion'), cursor

    def test_shapes(self):
        self.assertEqual(self._run((3, 12433))[0], {'min': 3.0, 'max': 12433.0})
        self.assertIsNone(self._run((None, None))[0])          # campo todo nulo (antes, 500)
        self.assertIsNone(self._run(('a', 'b'))[0])            # no numérico
        self.assertIsNone(self._run(None, exc=Exception('x'))[0])

    def test_uses_source_name_and_quotes_identifiers(self):
        from django.db import connection
        _result, cursor = self._run((1, 2), source_name='Tabla Real')
        query = cursor.execute.call_args[0][0]
        with connection.cursor() as c:
            text = query.as_string(c.connection)
        self.assertIn('"esquema"."Tabla Real"', text)
        self.assertIn('"poblacion"', text)


# --- F7: importar/descargar SLD, estadísticas ráster ----------------------------------------------

SIMPLE_SLD = b"""<?xml version="1.0" encoding="UTF-8"?>
<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" version="1.0.0">
  <sld:NamedLayer><sld:Name>capa</sld:Name>
    <sld:UserStyle><sld:Name>importado</sld:Name><sld:Title>Importado</sld:Title>
      <sld:FeatureTypeStyle><sld:Rule><sld:Name>r1</sld:Name><sld:Title>Uno</sld:Title>
        <sld:PolygonSymbolizer><sld:Fill><sld:CssParameter name="fill">#ff0000</sld:CssParameter>
        <sld:CssParameter name="fill-opacity">0.5</sld:CssParameter></sld:Fill></sld:PolygonSymbolizer>
      </sld:Rule></sld:FeatureTypeStyle>
    </sld:UserStyle></sld:NamedLayer>
</sld:StyledLayerDescriptor>"""


class SldImportExportTest(_WriteBase):

    def _upload(self, content=SIMPLE_SLD):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile('estilo.sld', content, content_type='application/xml')

    def test_import_custom_sld_kept_verbatim(self):
        detail = svc.import_sld(self.layer, self._upload(), name='zz_editor_imp_cs', title='Mío', style_type='CS')
        self.assertEqual(detail['type'], 'CS')
        self.assertEqual(detail['title'], 'Mío')
        self.assertIn('#ff0000', detail['sld'])
        self.gs.createStyle.assert_called()

    def test_import_rules_as_expressions(self):
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            detail = svc.import_sld(self.layer, self._upload(), name='zz_editor_imp_ex')
        self.assertEqual(detail['type'], 'EX')
        self.assertEqual(len(detail['rules']), 1)
        self.assertEqual(detail['rules'][0]['symbolizers'][0]['fill'], '#ff0000')

    def test_import_as_default_leaves_a_single_default(self):
        '''Importar como predeterminado le quita la marca al anterior (antes quedaban dos).'''
        for label, style_type in (('reglas', None), ('tal cual', 'CS')):
            with self.subTest(label):
                previo = _attach(_style('zz_editor_imp_prev_%s' % (style_type or 'ex'), 'US'), self.layer)
                Style.objects.filter(stylelayer__layer=self.layer).update(is_default=False)
                Style.objects.filter(id=previo.id).update(is_default=True)
                nombre = 'zz_editor_imp_def_%s' % (style_type or 'ex')
                with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
                    svc.import_sld(self.layer, self._upload(), name=nombre, is_default=True, style_type=style_type)
                defaults = list(Style.objects.filter(stylelayer__layer=self.layer, is_default=True)
                                .values_list('name', flat=True))
                self.assertEqual(defaults, [nombre])

    def test_import_invalid_sld_keeps_previous_default(self):
        previo = _attach(_style('zz_editor_imp_keep', 'US'), self.layer)
        Style.objects.filter(stylelayer__layer=self.layer).update(is_default=False)
        Style.objects.filter(id=previo.id).update(is_default=True)
        with self.assertRaises(svc.EditorError):
            svc.import_sld(self.layer, self._upload(b'<no-es-un-sld/>'), name='zz_editor_imp_bad', is_default=True)
        previo.refresh_from_db()
        self.assertTrue(previo.is_default)

    def test_import_rejects(self):
        _style('zz_editor_imp_taken', 'US')
        for label, kw in {'sin fichero': dict(upload=None), 'nombre ocupado': dict(name='zz_editor_imp_taken'),
                          'tipo no admitido': dict(style_type='US'), 'ráster en vectorial': dict(style_type='CT')}.items():
            with self.subTest(label):
                upload = kw.pop('upload', self._upload())
                with self.assertRaises(svc.EditorError):
                    svc.import_sld(self.layer, upload, **kw)

    def test_download_sld(self):
        style = _attach(_style('zz_editor_dl', 'US'), self.layer)
        self.gs.getStyle.return_value = mock.Mock(sld_body=b'<sld/>')
        self.assertEqual(svc.style_sld(self.layer, style), '<sld/>')
        self.gs.getStyle.return_value = None
        with self.assertRaises(svc.EditorError):
            svc.style_sld(self.layer, style)

    def test_raster_stats(self):
        with self.assertRaises(svc.EditorError):
            svc.raster_stats(self.layer)  # capa vectorial
        from types import SimpleNamespace
        raster = SimpleNamespace(name='r', type='c_GeoTIFF', datastore=SimpleNamespace(connection_params='{"url": "file:///x.tif"}'))
        with mock.patch.object(sym_utils, 'get_raster_stats', return_value=[(0, 255, 100.5, 20)]):
            self.assertEqual(svc.raster_stats(raster), [{'min': 0, 'max': 255, 'mean': 100.5, 'stdev': 20}])
        raster.datastore.connection_params = '{}'
        self.assertIsNone(svc.raster_stats(raster))

    def test_new_endpoints_need_permission(self):
        style = _attach(_style('zz_editor_api_f7', 'US'), self.layer)
        staff = _user('zz_symb_api_f7_staff', staff=True)
        client = APIClient()
        client.force_authenticate(user=staff)
        base = API + 'layers/%d/' % self.layer.id
        with mock.patch('gvsigol_services.utils.auth_backend.get_roles', return_value=[]):
            self.assertEqual(client.get(base + 'styles/%d/sld/' % style.id).status_code, 403)
            self.assertEqual(client.get(base + 'raster-stats/').status_code, 403)
            self.assertEqual(client.post(base + 'sld-import/', {'file': self._upload()}, format='multipart').status_code, 403)


class LegacySldImportViewTest(TestCase):
    '''La vista clásica sld_import llama al servicio con el servidor de mapas en su sitio.'''

    def test_arguments(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        layer = _vector_layer()
        if layer is None:
            self.skipTest('No hay capas vectoriales en la BD')
        superuser = _user('zz_symb_legacy_imp', staff=True, superuser=True)
        self.client.force_login(superuser, backend='django.contrib.auth.backends.ModelBackend')
        gs = mock.Mock()
        gs.getStyle.return_value = None  # GeoServer sin un estilo ajeno con ese nombre
        upload = SimpleUploadedFile('x.sld', SIMPLE_SLD, content_type='application/xml')
        with mock.patch('gvsigol_services.geographic_servers.get_instance') as inst, \
                mock.patch('gvsigol_symbology.views.services.sld_import', return_value=True) as imp:
            inst.return_value.get_server_by_id.return_value = gs
            resp = self.client.post('/gvsigonline/symbology/sld_import/%d/' % layer.id,
                                    {'sld-name': 'zz_legacy_imp', 'sld-file': upload})
        self.assertEqual(resp.status_code, 302)
        args = imp.call_args[0]
        self.assertEqual(args[0], 'zz_legacy_imp')
        self.assertIs(args[4], gs)
        self.assertEqual(len(args), 5)


class ScalesFromViewerTest(_WriteBase):
    '''Las escalas del estilo y de la regla, como las manda el visor, llegan al SLD.'''

    def test_rule_scales_in_sld(self):
        style = _attach(_style('zz_editor_scales', 'US'), self.layer)
        _poly(_rule(style, 'r', ''))
        payload = json.loads(json.dumps(svc.style_detail(style)))
        payload.update(minscale=1000, maxscale=25000)
        payload['rules'][0].update(minscale=1000, maxscale=25000)
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            detail = svc.update_style(self.request, self.layer, style, payload)
        self.assertEqual((detail['minscale'], detail['maxscale']), (1000, 25000))
        sld = self.build(Style.objects.get(id=style.id)).decode()
        self.assertIn('<sld:MinScaleDenominator>1000', sld)
        self.assertIn('<sld:MaxScaleDenominator>25000', sld)
        # Sin límite (null) vuelve a -1 y desaparece del SLD
        payload = json.loads(json.dumps(detail))
        payload.update(minscale=None, maxscale=None)
        payload['rules'][0].update(minscale=-1, maxscale=-1)
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM):
            detail = svc.update_style(self.request, self.layer, Style.objects.get(id=style.id), payload)
        self.assertEqual((detail['minscale'], detail['maxscale']), (None, None))
        self.assertNotIn('ScaleDenominator', self.build(Style.objects.get(id=style.id)).decode())


class AiStyleAvailabilityTest(_WriteBase):
    '''El asistente de IA solo se ofrece si un plugin lo registra (gvsigol_core.ai_assist).'''

    def test_without_and_with_provider(self):
        from gvsigol_core import ai_assist
        saved = dict(ai_assist._providers)
        try:
            ai_assist._providers.clear()
            self.assertIsNone(svc.ai_style(self.request, self.layer))
            ai_assist.register(ai_assist.STYLE_SUGGESTION, lambda req, layer: {'url': '/x/%d/' % layer.id, 'extra': 1})
            self.assertEqual(svc.ai_style(self.request, self.layer), {'url': '/x/%d/' % self.layer.id})
            # Con asistente conversacional (v2): su URL también llega al visor
            ai_assist.register(ai_assist.STYLE_SUGGESTION,
                               lambda req, layer: {'url': '/x/', 'assistant_url': '/y/', 'extra': 1})
            self.assertEqual(svc.ai_style(self.request, self.layer), {'url': '/x/', 'assistant_url': '/y/'})
            # 8.4: la ruta de los trabajos en segundo plano se reenvía tal cual (antes el visor la reconstruía)
            ai_assist.register(ai_assist.STYLE_SUGGESTION,
                               lambda req, layer: {'url': '/x/', 'assistant_url': '/y/', 'assistant_jobs_url': '/z/'})
            self.assertEqual(svc.ai_style(self.request, self.layer),
                             {'url': '/x/', 'assistant_url': '/y/', 'assistant_jobs_url': '/z/'})
            ai_assist.register(ai_assist.STYLE_SUGGESTION, lambda req, layer: None)  # no disponible para esta capa
            self.assertIsNone(svc.ai_style(self.request, self.layer))
        finally:
            ai_assist._providers.clear()
            ai_assist._providers.update(saved)
