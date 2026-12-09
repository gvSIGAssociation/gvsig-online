# -*- coding: utf-8 -*-
"""
Opciones de APPEND de la salida PgSQL/PostGIS: «Numerar las filas en destino» (renumber) y
«Conservar solo los últimos N días» (retention-days / retention-field).

Se prueban a través de output_Postgis con la BD real del ETL (origen y destino en la misma BD).
No se ejecutan por defecto: escriben tablas con el prefijo "zzit_" (las borran al terminar).
    GEOETL_INTEGRATION=1 python manage.py test gvsigol_plugin_geoetl.tests.test_output_append_options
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
SRC = 'zzit_append_origen'
DST = 'zzit_append_destino'
PARAMS = {'user': DB['user'], 'passwd': DB['password'], 'host': DB['host'], 'port': DB['port'],
          'database': DB['database']}


class ParamTrueTest(SimpleTestCase):
    def test_values(self):
        for value, expected in ((True, True), ('true', True), ('True', True), (False, False), ('false', False),
                                ('', False), (None, False)):
            self.assertEqual(etl_tasks._param_true(value), expected, value)

    def test_no_days_means_no_retention(self):
        # Sin días no se abre ninguna conexión
        with mock.patch.object(etl_tasks.psycopg2, 'connect') as connect:
            self.assertIsNone(etl_tasks._apply_retention({'retention-days': ''}, PARAMS))
            self.assertIsNone(etl_tasks._apply_retention({}, PARAMS))
        connect.assert_not_called()

    def test_invalid_days_or_missing_field(self):
        for days in ('0', '-3', 'abc'):
            with self.assertRaisesRegex(Exception, 'entero mayor que 0'):
                etl_tasks._apply_retention({'retention-days': days, 'retention-field': 'f'}, PARAMS)
        with self.assertRaisesRegex(Exception, 'campo de fecha'):
            etl_tasks._apply_retention({'retention-days': '30', 'retention-field': ''}, PARAMS)


@unittest.skipUnless(ENABLED and DEPS, 'Define GEOETL_INTEGRATION=1 para las pruebas con la BD')
class AppendOptionsIntegrationTest(SimpleTestCase):

    def setUp(self):
        self.conn = psycopg2.connect(user=DB['user'], password=DB['password'], host=DB['host'], port=DB['port'],
                                     database=DB['database'])
        self.conn.autocommit = True
        self.cur = self.conn.cursor()
        self.schema = DB['schema']
        self.addCleanup(self._cleanup)
        self._cleanup(close=False)
        # Destino como lo deja CREATE: ogc_fid con secuencia y clave primaria; dos lecturas antiguas
        self.q('CREATE TABLE {d} (ogc_fid serial PRIMARY KEY, id_est integer, bicis integer, fecha timestamp, '
               'texto text)')
        self.q("INSERT INTO {d} (id_est, bicis, fecha, texto) VALUES "
               "(1, 10, now() - interval '40 days', 'a'), (2, 20, now() - interval '10 days', 'b')")
        # Tabla temporal de un nodo: su ogc_fid empieza en 1 (choca con el destino)
        self.q('CREATE TABLE {s} (ogc_fid integer, id_est integer, bicis integer, fecha timestamp, texto text)')
        self.q("INSERT INTO {s} VALUES (1, 1, 11, now(), 'c'), (2, 2, 21, now(), 'd')")
        connection = mock.Mock(connection_params=json.dumps(PARAMS))
        patcher = mock.patch.object(etl_tasks.Connection.objects, 'get', return_value=connection)
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def append(self, **extra):
        dicc = {'data': [SRC], 'db-option': 'x', 'schema-name-option': self.schema, 'tablename': DST,
                'operation': 'APPEND', 'match': '', 'preserve-fid': False, 'create-gvsigol-fields': False}
        dicc.update(extra)
        etl_tasks.output_Postgis(dicc)

    def count(self, where='TRUE'):
        return self.q('SELECT count(*) FROM {d} WHERE ' + where)[0][0]

    def test_append_without_options_is_unchanged(self):
        # Comportamiento de siempre: copia ogc_fid de la entrada y choca con la clave del destino
        with self.assertRaises(Exception):
            self.append()
        self.assertEqual(self.count(), 2)

    def test_renumber_lets_the_target_number_rows(self):
        self.append(renumber=True)
        self.append(renumber='true')                                   # una segunda lectura tampoco choca
        self.assertEqual(self.count(), 6)
        ids = [r[0] for r in self.q('SELECT ogc_fid FROM {d} ORDER BY ogc_fid')]
        self.assertEqual(ids, [1, 2, 3, 4, 5, 6])

    def test_renumber_ignores_preserve_fid(self):
        self.append(renumber=True, **{'preserve-fid': True})
        self.assertEqual(self.count(), 4)

    def test_renumber_without_sequence_copies_ogc_fid(self):
        self.q('DROP TABLE {d}')
        self.q('CREATE TABLE {d} (ogc_fid integer, id_est integer, bicis integer, fecha timestamp, texto text)')
        self.append(renumber=True)
        self.assertEqual(sorted(r[0] for r in self.q('SELECT ogc_fid FROM {d}')), [1, 2])

    def test_retention_deletes_only_old_rows(self):
        self.append(renumber=True, **{'retention-days': '30', 'retention-field': 'fecha'})
        self.assertEqual(self.count(), 3)                              # 2 nuevas + la de hace 10 días
        self.assertEqual(self.count("texto = 'a'"), 0)                 # la de hace 40 días, borrada

    def test_retention_with_date_column(self):
        self.q('ALTER TABLE {d} ALTER COLUMN fecha TYPE date')
        self.q('ALTER TABLE {s} ALTER COLUMN fecha TYPE date')
        self.append(renumber=True, **{'retention-days': 30, 'retention-field': 'fecha'})
        self.assertEqual(self.count("texto = 'a'"), 0)

    def test_retention_rejects_bad_fields(self):
        with self.assertRaisesRegex(Exception, 'no existe'):
            self.append(renumber=True, **{'retention-days': '30', 'retention-field': 'no_existe'})
        with self.assertRaisesRegex(Exception, 'no es de fecha'):
            self.append(renumber=True, **{'retention-days': '30', 'retention-field': 'texto'})

    def test_no_days_keeps_everything(self):
        self.append(renumber=True, **{'retention-days': '', 'retention-field': 'fecha'})
        self.assertEqual(self.count(), 4)
