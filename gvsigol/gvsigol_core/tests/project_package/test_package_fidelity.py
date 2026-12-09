# -*- coding: utf-8 -*-
"""F4: fidelidad de datos (tipos, geometría, vistas, rásteres, TOC, credenciales)."""
import json

from django.test import SimpleTestCase

from gvsigol_core.project_package.gdal_io import ogr_geometry_type_to_nlt
from gvsigol_core.project_package.raster_sidecars import is_sidecar_name, renamed_sidecar
from gvsigol_core.project_package.safety import strip_masked_credentials
from gvsigol_core.project_package.scrub import scrub_json_tree
from gvsigol_core.project_package.table_ddl import default_allowed, type_allowed
from gvsigol_core.project_package.view_sql import referenced_relations, rewrite_relations


class TableDdlWhitelistTests(SimpleTestCase):
    def test_types(self):
        for t in ('integer', 'numeric(10,2)', 'text[]', 'integer[]', 'jsonb', 'character varying(50)',
                  'timestamp(3) with time zone', 'timestamp without time zone', 'double precision', 'uuid'):
            self.assertTrue(type_allowed(t), t)
        for t in ('integer; drop table x', 'text) using 1; --', 'geometry(Point,25830)', 'mytype',
                  'regclass', 'integer[] ; select 1', ''):
            self.assertFalse(type_allowed(t), t)

    def test_defaults(self):
        for d in ("'x'::character varying", '0', '-1.5', 'true', 'now()', 'CURRENT_TIMESTAMP',
                  "'{}'::text[]", "'it''s'::text", 'gen_random_uuid()'):
            self.assertTrue(default_allowed(d), d)
        for d in ("nextval('t_seq'::regclass)", "'x'); drop table t; --", 'pg_sleep(10)',
                  "'x'::text; select 1", "lower('x')", "'a\\'::text"):
            self.assertFalse(default_allowed(d), d)


class GeometryTypeTests(SimpleTestCase):
    def test_nlt(self):
        self.assertEqual(ogr_geometry_type_to_nlt('Point'), 'POINT')
        self.assertEqual(ogr_geometry_type_to_nlt('Multi Polygon'), 'MULTIPOLYGON')
        self.assertEqual(ogr_geometry_type_to_nlt('3D Multi Line String'), 'MULTILINESTRINGZ')
        self.assertEqual(ogr_geometry_type_to_nlt('3D Measured Point'), 'POINTZM')
        self.assertEqual(ogr_geometry_type_to_nlt('Unknown (any)'), 'GEOMETRY')
        self.assertEqual(ogr_geometry_type_to_nlt('None'), 'NONE')
        self.assertIsNone(ogr_geometry_type_to_nlt('Something odd'))
        self.assertIsNone(ogr_geometry_type_to_nlt(''))


class ViewSqlTests(SimpleTestCase):
    MAP = {
        ('ds_x', 'parcelas'): ('ds_y', 'parcelas_1'),
        ('ds_x', 'duenos'): ('ds_y', 'duenos'),
        ('public', 'zonas'): ('ds_y', 'zonas_2'),
    }

    def _res(self, schema, name):
        return self.MAP.get((schema or 'public', name))

    def test_references(self):
        sql = ('SELECT p.id FROM ds_x.parcelas p JOIN ds_x.duenos d ON p.d = d.id, '
               '(SELECT * FROM zonas WHERE id IN (1,2)) z CROSS JOIN LATERAL generate_series(1, 2) g')
        self.assertEqual(
            referenced_relations(sql),
            [('ds_x', 'parcelas'), ('ds_x', 'duenos'), (None, 'zonas')],
        )

    def test_rewrite_keeps_aliases(self):
        sql = 'SELECT parcelas.id, z.n FROM ds_x.parcelas JOIN zonas z ON true WHERE parcelas.id > 1'
        new, changes = rewrite_relations(sql, self._res)
        self.assertEqual(
            new,
            'SELECT parcelas.id, z.n FROM "ds_y"."parcelas_1" AS "parcelas" '
            'JOIN "ds_y"."zonas_2" z ON true WHERE parcelas.id > 1',
        )
        self.assertEqual(len(changes), 2)

    def test_cte_and_unchanged(self):
        sql = 'WITH zonas AS (SELECT 1 AS id) SELECT * FROM zonas, ds_x.otra'
        self.assertEqual(rewrite_relations(sql, self._res), (sql, []))
        # Mismo nombre, otro esquema: se cambia el esquema y no hace falta alias.
        new, _changes = rewrite_relations('SELECT duenos.id FROM ds_x.duenos', self._res)
        self.assertEqual(new, 'SELECT duenos.id FROM "ds_y"."duenos"')

    def test_order_deferred_views(self):
        from gvsigol_core.project_package.import_service import _order_deferred_views

        def entry(name, sql):
            return ({'view_sql_definition': {'schema': 'ds_x', 'view_name': name, 'sql': sql},
                     'layer': {}}, None, None)

        a = entry('v_a', 'SELECT * FROM ds_x.v_b')
        b = entry('v_b', 'SELECT * FROM ds_x.parcelas')
        c = entry('v_c', 'SELECT * FROM ds_x.v_c2')
        ordered = _order_deferred_views([a, b, c])
        self.assertEqual(
            [e[0]['view_sql_definition']['view_name'] for e in ordered], ['v_b', 'v_a', 'v_c'],
        )


class ViewSourceRewriteTests(SimpleTestCase):
    def test_blocks_missing_and_rewrites_loaded(self):
        from gvsigol_core.project_package import import_service as svc

        token = svc._RELATIONS.set({
            'packaged': {('ds_x', 'parcelas'), ('ds_x', 'caminos')},
            'loaded': {('ds_x', 'parcelas'): ('ds_y', 'parcelas_1')},
        })
        try:
            report = []
            self.assertIsNone(svc._rewrite_view_sources(
                'SELECT * FROM ds_x.caminos', 'v', report, 'e1'))
            self.assertEqual(report[0]['view_layer_skipped']['reason'], 'source_table_not_imported')
            report = []
            new = svc._rewrite_view_sources('SELECT * FROM ds_x.parcelas p, otra.t', 'v', report, 'e1')
            self.assertEqual(new, 'SELECT * FROM "ds_y"."parcelas_1" p, otra.t')
            self.assertIn('view_sql_rewritten', report[0])
        finally:
            svc._RELATIONS.reset(token)


class RasterSidecarTests(SimpleTestCase):
    def test_sidecar_detection(self):
        for n in ('mdt.tfw', 'mdt.prj', 'MDT.ovr', 'mdt.tif.aux.xml', 'mdt.tif.ovr', 'mdt.tif.msk'):
            self.assertTrue(is_sidecar_name(n, 'mdt.tif'), n)
        for n in ('mdt.tif', 'mdt2.tif', 'mdt_b.tfw', 'otro.tif.aux.xml'):
            self.assertFalse(is_sidecar_name(n, 'mdt.tif'), n)

    def test_rename(self):
        self.assertEqual(renamed_sidecar('mdt.tif', 'mdt.tif', 'mdt_1.tif'), 'mdt_1.tif')
        self.assertEqual(renamed_sidecar('mdt.tfw', 'mdt.tif', 'mdt_1.tif'), 'mdt_1.tfw')
        self.assertEqual(renamed_sidecar('mdt.tif.aux.xml', 'mdt.tif', 'mdt_1.tif'), 'mdt_1.tif.aux.xml')
        self.assertEqual(renamed_sidecar('leeme.txt', 'mdt.tif', 'mdt_1.tif'), 'leeme.txt')


class TocTests(SimpleTestCase):
    def test_renamed_layers_keep_source_order(self):
        from gvsigol_core.project_package.import_service import build_imported_toc

        old = {
            'grupo': {'name': 'grupo', 'title': 'G', 'order': 2000, 'layers': {
                'a': {'name': 'a', 'title': 'A', 'order': 2002},
                'b': {'name': 'b', 'title': 'B', 'order': 2001},
            }},
            'base': {'name': 'base', 'title': 'Base', 'order': 500, 'layers': {}},
        }
        groups = [
            {'old_name': 'grupo', 'name': 'grupo_1', 'title': 'G',
             'layers': [{'old_name': 'a', 'name': 'a_1', 'title': 'A'},
                        {'old_name': 'b', 'name': 'b', 'title': 'B'}],
             'extra_layers': [{'name': 'ajena', 'title': 'Ajena'}]},
            {'old_name': 'base', 'name': 'base', 'title': 'Base', 'layers': [], 'extra_layers': []},
        ]
        toc = build_imported_toc(old, groups)
        self.assertEqual(set(toc), {'grupo_1', 'base'})
        self.assertEqual(toc['grupo_1']['order'], 2000)
        layers = toc['grupo_1']['layers']
        self.assertEqual(layers['a_1']['order'], 2002)
        self.assertEqual(layers['b']['order'], 2001)
        self.assertEqual(layers['ajena']['order'], 2003)
        self.assertNotIn('a', layers)
        self.assertEqual(toc['base']['order'], 500)


class CredentialTests(SimpleTestCase):
    def test_datastore_connection_params_scrubbed(self):
        d = scrub_json_tree({'datastore_connection_params': json.dumps({'host': 'h', 'passwd': 'secreto'})})
        self.assertNotIn('secreto', json.dumps(d))

    def test_strip_masked(self):
        params, removed = strip_masked_credentials(json.dumps({
            'url': 'https://u:****@wms.example.com/wms?SERVICE=WMS&token=****&x=1',
            'username': 'u', 'password': '****',
        }))
        data = json.loads(params)
        self.assertTrue(removed)
        self.assertEqual(data['url'], 'https://wms.example.com/wms?SERVICE=WMS&x=1')
        self.assertEqual((data['username'], data['password']), ('', ''))
        self.assertEqual(strip_masked_credentials('{"url": "https://a/wms"}')[1], False)
