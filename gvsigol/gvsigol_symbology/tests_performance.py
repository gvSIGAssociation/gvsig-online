# -*- coding: utf-8 -*-
'''
Tests de la fase 7 de la revisión de simbología (12/2026): consultas repetidas (N+1) al generar el
SLD y en los editores, predeterminado en una consulta, vista previa clásica, caché de «es de puntos»
y zonas candidatas de la agrupación por áreas. Mismo resultado que antes, menos consultas.
'''
from types import SimpleNamespace
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from gvsigol_services.models import Layer
from gvsigol_symbology import area_aggregation, editor_service as svc, sld_builder, utils, views
from gvsigol_symbology.models import Style, StyleLayer, Symbolizer, symbolizers_with_children
from gvsigol_symbology.tests import POLYGON_GEOM, _layer, _mark, _poly, _rule, _style


def _layer_in_db():
    return (Layer.objects.filter(external=False, type='v_PostGIS', datastore__isnull=False)
            .order_by('id').first())


class SldQueriesTest(TestCase):

    def _style_with(self, name, rules):
        style = _style(name, 'UV')
        for i in range(rules):
            r = _rule(style, 'r%d' % i, {'type': 'is_equal_to', 'field': 'f', 'operation': 'is_equal_to',
                                         'value': str(i)}, order=i)
            _poly(r)
        return style

    def _queries(self, style):
        with mock.patch.object(utils, 'get_geometry_field', return_value=POLYGON_GEOM), \
                CaptureQueriesContext(connection) as ctx:
            sld_builder.build_sld(_layer(), style)
        return len(ctx.captured_queries)

    def test_queries_grow_by_one_per_rule(self):
        few = self._queries(self._style_with('f7_few', 2))
        many = self._queries(self._style_with('f7_many', 12))
        # Una consulta de simbolizadores por regla (antes, además, una por cada hasattr de tipo)
        self.assertLessEqual(many - few, 10)

    def test_children_loaded_with_the_symbolizer(self):
        style = _style('f7_children', 'US')
        r = _rule(style, 'r')
        _poly(r)
        _mark(r, order=1)
        symbolizers = list(symbolizers_with_children(Symbolizer.objects.filter(rule=r)))
        with CaptureQueriesContext(connection) as ctx:
            kinds = sorted(a for s in symbolizers
                           for a in ('marksymbolizer', 'polygonsymbolizer', 'linesymbolizer') if hasattr(s, a))
        self.assertEqual(kinds, ['marksymbolizer', 'polygonsymbolizer'])
        self.assertEqual(len(ctx.captured_queries), 0)


class DefaultStyleQueriesTest(TestCase):

    def setUp(self):
        self.layer = _layer_in_db()
        if self.layer is None:
            self.skipTest('No hay capas PostGIS en la BD')
        StyleLayer.objects.filter(layer=self.layer).delete()   # se deshace al acabar
        self.styles = []
        for i in range(5):
            s = _style('f7_def_%d' % i, 'US', is_default=(i == 2))
            StyleLayer.objects.create(style=s, layer=self.layer)
            self.styles.append(s)

    def test_has_default_style(self):
        self.assertTrue(utils.has_default_style(self.layer))
        self.assertTrue(utils.has_default_style(self.layer, self.styles[0]))
        self.assertFalse(utils.has_default_style(self.layer, self.styles[2]))
        with CaptureQueriesContext(connection) as ctx:
            utils.has_default_style(self.layer, self.styles[0])
        self.assertEqual(len(ctx.captured_queries), 1)

    def test_set_not_default_styles(self):
        utils.set_not_default_styles(self.layer)
        self.assertFalse(Style.objects.filter(id__in=[s.id for s in self.styles], is_default=True).exists())

    def test_preview_style_lookup(self):
        tmp = _style('f7_def_1__tmp', 'US')
        StyleLayer.objects.create(style=tmp, layer=self.layer)
        self.assertEqual(views._layer_preview_style(self.layer, 'f7_def_1'), tmp)
        self.assertIsNone(views._layer_preview_style(self.layer, 'f7_def_3'))
        self.assertIsNone(views._layer_preview_style(self.layer, None))


class IsPointsCacheTest(TestCase):

    def test_second_call_uses_the_cache(self):
        layer = SimpleNamespace(id=987654321, name='x')
        from django.core.cache import cache
        cache.delete('symbology:is_points:987654321')
        self.addCleanup(cache.delete, 'symbology:is_points:987654321')
        with mock.patch.object(svc, '_points_info', return_value=True) as info:
            self.assertTrue(svc._is_points(layer))
            self.assertTrue(svc._is_points(layer))
        if cache.get('symbology:is_points:987654321') is not None:   # sin caché (DummyCache) no aplica
            self.assertEqual(info.call_count, 1)

    def test_errors_are_not_cached(self):
        layer = SimpleNamespace(id=987654322, name='x')
        from django.core.cache import cache
        self.addCleanup(cache.delete, 'symbology:is_points:987654322')
        with mock.patch.object(svc, '_points_info', side_effect=[None, True]) as info:
            self.assertFalse(svc._is_points(layer))
            self.assertTrue(svc._is_points(layer))
        self.assertEqual(info.call_count, 2)


class PolygonTablesTest(TestCase):

    def test_only_polygon_tables(self):
        con = mock.Mock()
        con.cursor.fetchall.return_value = [('public', 'zonas', 'MULTIPOLYGON'), ('public', 'puntos', 'POINT'),
                                             ('otro', 'parcelas', 'POLYGON')]
        self.assertEqual(area_aggregation._polygon_tables(con), {('public', 'zonas'), ('otro', 'parcelas')})

    def test_failure_returns_none_and_rolls_back(self):
        con = mock.Mock()
        con.cursor.execute.side_effect = Exception('sin geometry_columns')
        self.assertIsNone(area_aggregation._polygon_tables(con))
        con.conn.rollback.assert_called_once()


class _FakeIntrospect(object):
    '''Introspect de mentira: devuelve los primeros `limit` valores de una lista.'''

    def __init__(self, values):
        self.values = values
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_unique_values(self, schema, table, field, where=None, limit=None):
        self.calls.append(limit)
        return self.values if limit is None else self.values[:limit]


class UniqueValuesLimitTest(TestCase):
    '''Tope de valores distintos: se lee una fila de más para saber si se ha recortado.'''

    def test_not_truncated(self):
        fake = _FakeIntrospect(['a', 'b', 'c'])
        result = utils.limited_unique_values(fake, 's', 't', 'f', limit=3)
        self.assertEqual(result, {'values': ['a', 'b', 'c'], 'truncated': False, 'limit': 3})
        self.assertEqual(fake.calls, [4])

    def test_truncated(self):
        fake = _FakeIntrospect([str(i) for i in range(10)])
        result = utils.limited_unique_values(fake, 's', 't', 'f', limit=3)
        self.assertEqual(result, {'values': ['0', '1', '2'], 'truncated': True, 'limit': 3})

    def test_default_limit(self):
        fake = _FakeIntrospect([])
        self.assertEqual(utils.limited_unique_values(fake, 's', 't', 'f')['limit'], utils.UNIQUE_VALUES_LIMIT)
        self.assertEqual(fake.calls, [utils.UNIQUE_VALUES_LIMIT + 1])

    def test_viewer_service_returns_info(self):
        fake = _FakeIntrospect([str(i) for i in range(utils.UNIQUE_VALUES_LIMIT + 5)])
        layer = SimpleNamespace(type='v_PostGIS', get_db_connection=lambda: (fake, 't', 's'))
        result = svc.unique_values(layer, 'f')
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['values']), utils.UNIQUE_VALUES_LIMIT)

    def test_sql_limit_on_real_table(self):
        '''Con limit, los mismos primeros valores que sin él (mismo orden, sin nulos).'''
        layer = _layer_in_db()
        if layer is None:
            self.skipTest('sin capas PostGIS en la BD')
        i, table, schema = layer.get_db_connection()
        with i as c:
            fields = [f for f in c.get_fields_info(table, schema) if f.get('type', '').startswith(('character', 'text', 'integer'))]
            if not fields:
                self.skipTest('la capa no tiene campos de texto o enteros')
            field = fields[0]['name']
            full = c.get_unique_values(schema, table, field)
            limited = c.get_unique_values(schema, table, field, limit=3)
        self.assertEqual(limited, full[:3])


class ServicesUniqueValuesLimitTest(TestCase):
    '''El endpoint de servicios solo recorta si se le pide limit (lo usan también widgets del core).'''

    def _post(self, values, data):
        from django.test import RequestFactory
        from gvsigol_services import views as services_views
        fake = _FakeIntrospect(values)
        layer = mock.Mock()
        layer.get_db_connection.return_value = (fake, 't', 's')
        body = dict({'layer_name': 'l', 'layer_ws': 'w', 'field': 'f'}, **data)
        request = RequestFactory().post('/gvsigonline/services/get_unique_values/', body)
        with mock.patch.object(services_views.Workspace.objects, 'get', return_value=SimpleNamespace(name='w')), \
                mock.patch.object(services_views.Layer.objects, 'get', return_value=layer), \
                mock.patch.object(services_views.utils, 'can_read_layer', return_value=True):
            resp = services_views.get_unique_values(request)
        import json
        return json.loads(resp.content), fake.calls

    def test_without_limit_unchanged(self):
        body, calls = self._post([str(i) for i in range(20)], {})
        self.assertEqual(body, {'values': [str(i) for i in range(20)]})
        self.assertEqual(calls, [None])

    def test_with_limit(self):
        body, calls = self._post([str(i) for i in range(20)], {'limit': '5'})
        self.assertEqual(body, {'values': ['0', '1', '2', '3', '4'], 'truncated': True, 'limit': 5})
        self.assertEqual(calls, [6])

    def test_bad_limit_ignored(self):
        body, calls = self._post(['a'], {'limit': 'x'})
        self.assertEqual(body, {'values': ['a']})
