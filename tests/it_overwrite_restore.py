# -*- coding: utf-8 -*-
"""
Integración (BD de DESARROLLO): sobrescribir conservando la tabla con shp2postgis.

Crea su propia tabla de prueba en el almacén de la primera capa PostGIS, la sobrescribe con un
shapefile válido y con uno que falla a mitad (un valor que incumple un CHECK de la tabla), y comprueba
que en el fallo los datos originales se conservan, que la tabla nunca se borra y que no quedan
copias _gvsigol_bkp_*. Limpia la tabla al terminar.

    python manage.py test gvsigol_services.tests -p "it_*.py"

No se ejecuta con el patrón por defecto (test*.py). Si el usuario de BD no puede crear la BD de
test, usar un runner que no la cree (cada TestCase va en una transacción que se deshace).
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import uuid

import psycopg2

from gvsigol_services import geographic_servers
from gvsigol_services import rest_geoserver
from gvsigol_services.models import Datastore
from gvsigol_services.shp2postgis import MODE_OVERWRITE, do_export_to_postgis, get_fields_from_shape


def points(values):
    return {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.37 + i * 0.001, 39.47]},
         'properties': {'nombre': 'P{}'.format(i), 'valor': v}} for i, v in enumerate(values)]}


class OverwriteRestoreTest(unittest.TestCase):

    def setUp(self):
        self.ogr2ogr = shutil.which('ogr2ogr')
        if not self.ogr2ogr:
            self.skipTest('Sin ogr2ogr')
        self.datastore = Datastore.objects.filter(type='v_PostGIS').order_by('id').first()
        if self.datastore is None:
            self.skipTest('Sin almacén PostGIS')
        p = json.loads(self.datastore.connection_params)
        self.conn_params = dict(host=p['host'], port=p['port'], dbname=p['database'], user=p['user'],
                                password=p.get('passwd'))
        self.schema = p.get('schema', 'public')
        self.table = 'gvsigol_test_ow_' + uuid.uuid4().hex[:8]
        self.tmp = tempfile.mkdtemp(prefix='ow_test_')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(self._drop)
        self.gs = geographic_servers.get_instance().get_server_by_id(self.datastore.workspace.server.id)
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute('CREATE TABLE "{}"."{}" (ogc_fid serial PRIMARY KEY, nombre varchar, valor integer NOT NULL CHECK (valor < 100), '
                        'wkb_geometry geometry(MultiPoint, 4326))'.format(self.schema, self.table))
            cur.execute('INSERT INTO "{}"."{}" (nombre, valor, wkb_geometry) VALUES '
                        "('original1', 1, ST_Multi(ST_SetSRID(ST_MakePoint(-0.3, 39.4), 4326))), "
                        "('original2', 2, ST_Multi(ST_SetSRID(ST_MakePoint(-0.31, 39.4), 4326)))".format(
                            self.schema, self.table))

    def _conn(self):
        return psycopg2.connect(**self.conn_params)

    def _drop(self):
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute('DROP TABLE IF EXISTS "{}"."{}"'.format(self.schema, self.table))

    def _rows(self):
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute('SELECT nombre, valor FROM "{}"."{}" ORDER BY ogc_fid'.format(self.schema, self.table))
            return cur.fetchall()

    def _backups(self):
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM information_schema.tables WHERE table_name LIKE '\\_gvsigol\\_bkp\\_%%'")
            return cur.fetchone()[0]

    def _shp(self, values):
        src = os.path.join(self.tmp, uuid.uuid4().hex + '.geojson')
        with open(src, 'w') as fh:
            json.dump(points(values), fh)
        shp = os.path.join(self.tmp, uuid.uuid4().hex + '.shp')
        subprocess.run([self.ogr2ogr, '-f', 'ESRI Shapefile', shp, src], check=True, capture_output=True)
        return shp

    def _overwrite(self, shp):
        return do_export_to_postgis(self.gs, self.table, self.datastore, MODE_OVERWRITE, shp,
                                    get_fields_from_shape(shp), 'EPSG:4326', 'UTF-8', None, False, True)

    def test_success_replaces_and_leaves_no_backup(self):
        before = self._backups()
        self._overwrite(self._shp([10, 20, 30]))
        self.assertEqual([r[1] for r in self._rows()], [10, 20, 30])
        self.assertEqual(self._backups(), before)

    def test_failure_keeps_original_data_and_table(self):
        before = self._backups()
        original = self._rows()
        with self.assertRaises(rest_geoserver.RequestError) as ctx:
            self._overwrite(self._shp([5, 500, 7]))
        self.assertIn('original', str(ctx.exception.server_message) + str(ctx.exception))
        self.assertEqual(self._rows(), original)
        self.assertEqual(self._backups(), before)
        # La estructura sigue (la columna NOT NULL y la clave)
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute('SELECT is_nullable FROM information_schema.columns WHERE table_schema = %s AND '
                        "table_name = %s AND column_name = 'valor'", (self.schema, self.table))
            self.assertEqual(cur.fetchone()[0], 'NO')
            # La secuencia sigue funcionando tras la restauración
            cur.execute('INSERT INTO "{}"."{}" (nombre, valor) VALUES (%s, %s) RETURNING ogc_fid'.format(
                self.schema, self.table), ('nuevo', 3))
            self.assertGreater(cur.fetchone()[0], 2)
