# -*- coding: utf-8 -*-
"""Reglas topológicas: las tablas de referencia (covered_by_layer y
overlap_layers) se interpolan en el SQL del trigger, así que solo se admite
«esquema.tabla» con identificadores simples y se entrecomillan."""
import json
from unittest import mock

from django.test import SimpleTestCase

from gvsigol_services import views

MALICIOUS = [
    'a.b; DROP TABLE x --',
    'a.b) t; select 1 --',
    'public.t"; drop table y; --',
    "public.t' || pg_sleep(5) || '",
    'public.t\n-- comentario',
    'public.t WHERE false UNION SELECT 1',
    'sin_esquema',
    'a.b.c',
    '',
    None,
    5,
]


class _FakeConn(object):
    """Conexión mínima: la capa es public.parcelas (gid, wkb_geometry, 25830)."""

    def __init__(self):
        self.cursor = mock.Mock()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_pk_columns(self, table, schema):
        return ['gid']

    def get_geometry_columns(self, table, schema):
        return ['wkb_geometry']

    def get_geometry_columns_info(self, table, schema):
        return [(schema, table, 'wkb_geometry', 'MULTIPOLYGON', 25830)]


def _layer(conn):
    layer = mock.Mock(id=1)
    layer.name = 'parcelas'
    layer.get_db_connection.return_value = (conn, 'parcelas', 'public')
    return layer


class RelationValidationTests(SimpleTestCase):
    def test_valid(self):
        self.assertEqual(views._topology_relation_parts('ds_x.zonas_1'), ('ds_x', 'zonas_1'))
        self.assertEqual(views._topology_relation_parts(' Esq.Tabla '), ('Esq', 'Tabla'))
        self.assertEqual(views._topology_quoted_relation('ds_x.zonas'), '"ds_x"."zonas"')

    def test_invalid(self):
        for value in MALICIOUS:
            self.assertIsNone(views._topology_relation_parts(value), value)
            self.assertIsNone(views._topology_quoted_relation(value), value)

    def test_quote_ident(self):
        self.assertEqual(views._topology_quote_ident('geo"m'), '"geo""m"')


class TriggerSqlTests(SimpleTestCase):
    def setUp(self):
        self.layer = _layer(_FakeConn())

    def test_covered_by_valid(self):
        info = views._generate_topology_trigger_sql(
            'must_be_covered_by', self.layer, covered_by_layer='ds_x.zonas',
            covered_geom_field='geom', covered_srid=25830)
        self.assertIn('FROM "ds_x"."zonas"', info['function_sql'])
        self.assertIn('ST_Union("geom")', info['function_sql'])

    def test_covered_by_transform(self):
        info = views._generate_topology_trigger_sql(
            'must_be_covered_by', self.layer, covered_by_layer='ds_x.zonas',
            covered_geom_field='geom', covered_srid=4326)
        self.assertIn('ST_Transform("geom", 25830)', info['function_sql'])

    def test_covered_by_rejected(self):
        for value in MALICIOUS:
            if not value:
                continue
            self.assertIsNone(views._generate_topology_trigger_sql(
                'must_be_covered_by', self.layer, covered_by_layer=value,
                covered_geom_field='geom', covered_srid=25830), value)

    def test_overlap_valid(self):
        info = views._generate_topology_trigger_sql(
            'must_not_overlap_with', self.layer,
            overlap_geom_fields={'ds_x.zonas': 'geom', 'otra.t': 'the_geom'},
            overlap_srids={'ds_x.zonas': 25830, 'otra.t': 4326})
        sql = info['function_sql']
        self.assertEqual(sql.count('FROM "ds_x"."zonas"'), 2)
        self.assertEqual(sql.count('FROM "otra"."t"'), 2)
        self.assertIn('ST_Transform("the_geom", 25830)', sql)
        self.assertIn("'ds_x-zonas'", sql)

    def test_overlap_rejected(self):
        for value in MALICIOUS:
            if not isinstance(value, str):
                continue
            self.assertIsNone(views._generate_topology_trigger_sql(
                'must_not_overlap_with', self.layer,
                overlap_geom_fields={'ds_x.zonas': 'geom', value: 'geom'},
                overlap_srids={}), value)


class ApplyTriggerTests(SimpleTestCase):
    """Con un valor guardado no válido no se ejecuta ningún SQL."""

    def test_covered_by_rejected(self):
        conn = _FakeConn()
        for value in MALICIOUS:
            self.assertFalse(views._apply_topology_trigger(_layer(conn), 'must_be_covered_by',
                                                           covered_by_layer=value))
        conn.cursor.execute.assert_not_called()

    def test_overlap_rejected(self):
        conn = _FakeConn()
        self.assertFalse(views._apply_topology_trigger(
            _layer(conn), 'must_not_overlap_with', overlap_layers=['ds_x.zonas', 'a.b; drop table c']))
        conn.cursor.execute.assert_not_called()

    def test_valid_executes_quoted_sql(self):
        conn = _FakeConn()
        self.assertTrue(views._apply_topology_trigger(_layer(conn), 'must_be_covered_by',
                                                      covered_by_layer='ds_x.zonas'))
        executed = ' '.join(c.args[0] for c in conn.cursor.execute.call_args_list)
        self.assertIn('FROM "ds_x"."zonas"', executed)


class SaveRulesInputTests(SimpleTestCase):
    def _request(self, body=None, post=None):
        request = mock.Mock()
        request.user.is_superuser = True
        request.POST = post or {}
        request.body = json.dumps(body).encode('utf-8') if body is not None else b''
        return request

    def test_api_rejects_invalid_covered_by(self):
        body = {'no_overlap': False, 'no_gaps': False, 'must_be_covered_by': True,
                'covered_by_layer': 'a.b; drop table c', 'must_not_overlap_with': False,
                'must_be_contiguous': False}
        with mock.patch.object(views.LayerTopologyConfiguration.objects, 'get_or_create') as goc:
            with self.assertRaises(ValueError):
                views._save_layer_topology_rules(self._request(body), mock.Mock(id=1))
        goc.assert_not_called()

    def test_api_rejects_invalid_overlap(self):
        body = {'no_overlap': False, 'no_gaps': False, 'must_be_covered_by': False,
                'must_not_overlap_with': True, 'overlap_layers': ['ds_x.zonas', 'x.t) --'],
                'must_be_contiguous': False}
        with mock.patch.object(views.LayerTopologyConfiguration.objects, 'get_or_create') as goc:
            with self.assertRaises(ValueError):
                views._save_layer_topology_rules(self._request(body), mock.Mock(id=1))
        goc.assert_not_called()

    def test_form_drops_invalid_values(self):
        post = {
            'topology_no_overlap': 'false', 'topology_no_gaps': 'false',
            'topology_must_be_covered_by': 'true', 'topology_covered_by_layer': 'a.b; drop table c',
            'topology_must_not_overlap_with': 'true',
            'topology_overlap_layers': json.dumps(['ds_x.zonas', 'x.t) --']),
            'topology_must_be_contiguous': 'false', 'topology_contiguous_tolerance': '1.0',
        }
        config = mock.Mock()
        with mock.patch.object(views.LayerTopologyConfiguration.objects, 'get_or_create',
                               return_value=(config, True)) as goc, \
                mock.patch.object(views, '_apply_topology_triggers_for_layer'):
            views._save_layer_topology_rules(self._request(post=post), mock.Mock(id=1))
        defaults = goc.call_args.kwargs['defaults']
        self.assertEqual(defaults['covered_by_layer'], '')
        self.assertEqual(defaults['overlap_layers'], ['ds_x.zonas'])
