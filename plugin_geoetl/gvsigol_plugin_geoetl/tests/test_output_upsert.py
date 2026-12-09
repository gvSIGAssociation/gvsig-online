# -*- coding: utf-8 -*-
"""
Operación UPSERT («Actualizar o insertar») de la salida PgSQL/PostGIS (etl_tasks._upsert_postgis).

- OutputPostgisDispatchTest: sin base de datos; output_Postgis deriva UPSERT a _upsert_postgis.
- UpsertIntegrationTest: con la BD real del ETL. No se ejecuta por defecto: escribe tablas con el
  prefijo "zzit_" (las borra al terminar). Para lanzarlas, dentro del contenedor del backend:
      GEOETL_INTEGRATION=1 python manage.py test gvsigol_plugin_geoetl.tests.test_output_upsert
"""
import json
import os
import unittest
from unittest import mock

from django.test import SimpleTestCase

from gvsigol_plugin_geoetl import etl_tasks
from gvsigol_plugin_geoetl.settings import GEOETL_DB as DB

try:
    import psycopg2
    DEPS = True
except ImportError:  # pragma: no cover
    DEPS = False

ENABLED = bool(os.environ.get('GEOETL_INTEGRATION'))
SRC = 'zzit_upsert_origen'
DST = 'zzit_upsert_destino'
PARAMS = {'user': DB['user'], 'passwd': DB['password'], 'host': DB['host'], 'port': DB['port'],
          'database': DB['database']}


class OutputPostgisDispatchTest(SimpleTestCase):
    """output_Postgis con operation=UPSERT llama a _upsert_postgis y no a las demás ramas."""

    def test_upsert_is_dispatched(self):
        cursor = mock.MagicMock()
        cursor.__iter__.return_value = iter([(3,)])          # SELECT COUNT(*) de la tabla temporal
        conn = mock.MagicMock()
        conn.cursor.return_value = cursor
        connection = mock.Mock(connection_params=json.dumps(PARAMS))
        dicc = {'data': ['tmp_x'], 'db-option': 'conexion', 'schema-name-option': 'esq', 'tablename': 'tabla',
                'operation': 'UPSERT', 'match': 'id'}
        with mock.patch.object(etl_tasks.Connection.objects, 'get', return_value=connection), \
                mock.patch.object(etl_tasks, 'isInSamedb', return_value=True), \
                mock.patch.object(etl_tasks.psycopg2, 'connect', return_value=conn), \
                mock.patch.object(etl_tasks, '_upsert_postgis') as upsert:
            etl_tasks.output_Postgis(dicc)
        upsert.assert_called_once_with(dicc, 'tmp_x', PARAMS)

    def test_empty_input_does_nothing(self):
        cursor = mock.MagicMock()
        cursor.__iter__.return_value = iter([(0,)])
        conn = mock.MagicMock()
        conn.cursor.return_value = cursor
        connection = mock.Mock(connection_params=json.dumps(PARAMS))
        dicc = {'data': ['tmp_x'], 'db-option': 'c', 'schema-name-option': 'e', 'tablename': 't',
                'operation': 'UPSERT', 'match': 'id'}
        with mock.patch.object(etl_tasks.Connection.objects, 'get', return_value=connection), \
                mock.patch.object(etl_tasks, 'isInSamedb', return_value=True), \
                mock.patch.object(etl_tasks.psycopg2, 'connect', return_value=conn), \
                mock.patch.object(etl_tasks, '_upsert_postgis') as upsert:
            etl_tasks.output_Postgis(dicc)
        upsert.assert_not_called()

    def test_match_is_required(self):
        with self.assertRaisesRegex(Exception, 'columna de cruce'):
            etl_tasks._upsert_postgis({'schema-name-option': 'e', 'tablename': 't', 'match': ''}, 'tmp', PARAMS)


@unittest.skipUnless(ENABLED and DEPS, 'Define GEOETL_INTEGRATION=1 para las pruebas con la BD')
class UpsertIntegrationTest(SimpleTestCase):

    def setUp(self):
        self.conn = psycopg2.connect(user=DB['user'], password=DB['password'], host=DB['host'], port=DB['port'],
                                     database=DB['database'])
        self.conn.autocommit = True
        self.cur = self.conn.cursor()
        self.schema = DB['schema']
        self.addCleanup(self._cleanup)
        self._cleanup(close=False)
        # Destino como lo deja CREATE: ogc_fid con secuencia y clave primaria
        self.q('CREATE TABLE {d} (ogc_fid serial PRIMARY KEY, id_est integer, nombre text, bicis integer, '
               'wkb_geometry geometry(Point, 25830))')
        self.q("INSERT INTO {d} (id_est, nombre, bicis, wkb_geometry) VALUES "
               "(1, 'uno', 10, ST_SetSRID(ST_MakePoint(725000, 4370000), 25830)), "
               "(2, 'dos', 20, ST_SetSRID(ST_MakePoint(726000, 4371000), 25830))")
        # Tabla temporal como la de un nodo: su ogc_fid empieza en 1 y choca con el destino
        self.q('CREATE TABLE {s} (ogc_fid integer, id_est integer, nombre text, bicis integer, solo_origen text, '
               'wkb_geometry geometry(Point, 25830))')

    def _cleanup(self, close=True):
        self.cur.execute('DROP TABLE IF EXISTS "%s"."%s", "%s"."%s"' % (self.schema, SRC, self.schema, DST))
        if close:
            self.conn.close()

    def q(self, text, args=None):
        self.cur.execute(text.format(s='"%s"."%s"' % (self.schema, SRC), d='"%s"."%s"' % (self.schema, DST)), args)
        try:
            return self.cur.fetchall()
        except psycopg2.ProgrammingError:
            return None

    def fill_source(self, rows):
        for ogc_fid, id_est, nombre, bicis, x in rows:
            self.q('INSERT INTO {s} VALUES (%s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, 4372000), 25830))',
                   [ogc_fid, id_est, nombre, bicis, 'x', x])

    def run_upsert(self, match='id_est'):
        dicc = {'schema-name-option': self.schema, 'tablename': DST, 'match': match}
        return etl_tasks._upsert_postgis(dicc, SRC, PARAMS)

    def rows(self):
        return {r[0]: r[1:] for r in self.q('SELECT id_est, nombre, bicis, ST_X(wkb_geometry), ogc_fid FROM {d} '
                                            'ORDER BY id_est')}

    def test_updates_existing_and_inserts_new(self):
        self.fill_source([(1, 2, 'dos bis', 25, 727000), (2, 3, 'tres', 30, 728000)])
        result = self.run_upsert()
        self.assertEqual((result['updated'], result['inserted']), (1, 1))
        self.assertEqual(result['ignored'], ['solo_origen'])
        rows = self.rows()
        self.assertEqual(rows[1][:3], ('uno', 10, 725000))            # intacta
        self.assertEqual(rows[2][:3], ('dos bis', 25, 727000))        # actualizada, también la geometría
        self.assertEqual(rows[3][:3], ('tres', 30, 728000))           # nueva
        self.assertEqual(rows[2][3], 2)                               # no copia ogc_fid de la temporal
        self.assertEqual(rows[3][3], 3)                               # la numera la tabla (sin choque con 1 y 2)

    def test_running_twice_is_idempotent(self):
        self.fill_source([(1, 2, 'dos', 21, 726000), (2, 3, 'tres', 30, 728000)])
        self.run_upsert()
        result = self.run_upsert()
        self.assertEqual((result['updated'], result['inserted']), (2, 0))
        self.assertEqual(self.q('SELECT count(*) FROM {d}')[0][0], 3)

    def test_rows_without_key_are_skipped(self):
        self.fill_source([(1, None, 'sin clave', 5, 729000), (2, 3, 'tres', 30, 728000)])
        result = self.run_upsert()
        self.assertEqual((result['updated'], result['inserted'], result['without_key']), (0, 1, 1))
        self.assertEqual(self.q('SELECT count(*) FROM {d} WHERE id_est IS NULL')[0][0], 0)

    def test_failure_leaves_target_unchanged(self):
        self.q('ALTER TABLE {s} ALTER COLUMN bicis TYPE text')
        self.fill_source([(1, 2, 'dos bis', 25, 727000), (2, 3, 'tres', 30, 728000)])
        self.q("UPDATE {s} SET bicis = 'no es un número' WHERE id_est = 3")
        before = self.rows()
        with self.assertRaises(Exception):
            self.run_upsert()
        self.assertEqual(self.rows(), before)                         # ni la fila 2 se ha actualizado

    def test_match_only_column(self):
        self.q('ALTER TABLE {s} DROP COLUMN nombre, DROP COLUMN bicis, DROP COLUMN solo_origen, '
               'DROP COLUMN wkb_geometry, DROP COLUMN ogc_fid')
        self.q('INSERT INTO {s} (id_est) VALUES (1), (4)')
        result = self.run_upsert()
        self.assertEqual((result['updated'], result['inserted']), (1, 1))
        self.assertIn(4, self.rows())

    def test_clear_errors(self):
        self.fill_source([(1, 2, 'dos', 20, 726000)])
        with self.assertRaisesRegex(Exception, 'no está en los datos de entrada'):
            self.run_upsert(match='no_existe')
        self.q('ALTER TABLE {d} RENAME COLUMN id_est TO otro')
        with self.assertRaisesRegex(Exception, 'no está en la tabla'):
            self.run_upsert()
        self.q('DROP TABLE {d}')
        with self.assertRaisesRegex(Exception, 'no existe la tabla de destino'):
            self.run_upsert()
