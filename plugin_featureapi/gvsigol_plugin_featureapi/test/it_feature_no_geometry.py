# -*- coding: utf-8 -*-
"""
Integración (BD de DESARROLLO): edición de capas SIN geometría (F5i, solo atributos).

La tabla de prueba de make_test_layer sin su columna de geometría: alta, lectura, cambio,
borrado y atributos en lote, con y sin histórico de capa. Con geometría no cambia nada
(lo cubren it_feature_batch y el resto de tests de featureapi).

    python manage.py test gvsigol_plugin_featureapi.test.it_feature_no_geometry
    (IT_LAYER_HISTORY_DATASTORE=<almacén> para usar otro almacén que ds_carles)

Compatible con Python 3.6 / Django 2.2.
"""
import json
import os
import unittest

from gvsigol_services import layer_history as lh
from gvsigol_services.tests import it_layer_history as _it
from gvsigol_services.tests.it_layer_history import LayerHistoryBase, make_test_layer, use_temp_media_root
from gvsigol_plugin_featureapi.test.it_feature_batch import BatchClientMixin, FEATURES

_it.DATASTORE_NAME = os.environ.get('IT_LAYER_HISTORY_DATASTORE') or _it.DATASTORE_NAME
NO_GEOMETRY = 'ALTER TABLE "{schema}"."{table}" DROP COLUMN wkb_geometry'
ONE = 'get_feature,delete_feature'


class NoGeometryMixin(BatchClientMixin):

    def create(self, nombre, valor=1, x=None):
        r = self.client.post(self.url(FEATURES), data=json.dumps({
            'type': 'Feature', 'geometry': None, 'properties': {'nombre': nombre, 'valor': valor},
        }), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        return r

    def feature(self, fid, nombre, valor, version, x=None):
        props = {'nombre': nombre, 'valor': valor, 'feat_version_gvol': version}
        if fid is not None:
            props['ogc_fid'] = fid
        return {'type': 'Feature', 'geometry': None, 'properties': props}

    def check_edits(self):
        """Alta, lectura, cambio (con control de versión), lista y borrado."""
        a = self.fid(self.create('a', 1))
        r = self.client.get(self.url(ONE, a))
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        content = body.get('content', body)
        self.assertEqual(content['properties']['nombre'], 'a')
        self.assertIn(content['geometry'], (None, 'null'))

        r = self.put(self.feature(a, 'b', 2, 1))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['properties']['nombre'], 'b')
        self.assertEqual(self.put(self.feature(a, 'c', 3, 1)).status_code, 409)  # versión antigua
        self.assertEqual(self.rows(), [(a, 'b', 2)])

        # La lista de una tabla sin geometría va con onlyprops (como la tabla del visor)
        r = self.client.get(self.url(FEATURES) + '?onlyprops=true')
        self.assertEqual(r.status_code, 200, r.content)

        r = self.client.delete(self.url(ONE, a))
        self.assertIn(r.status_code, (200, 204), r.content)
        self.assertEqual(self.rows(), [])
        return a

    def check_rejects_geometry(self):
        r = self.client.post(self.url(FEATURES), data=json.dumps({
            'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.37, 39.47]},
            'properties': {'nombre': 'x'},
        }), content_type='application/json')
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(self.rows(), [])


class FeatureNoGeometryWithHistoryTest(NoGeometryMixin, LayerHistoryBase):

    def setUp(self):
        self.layer, self.schema, self.table = make_test_layer(self, extra_sql=NO_GEOMETRY)
        self.trigger = _it.ConnectionTrigger.ensure_history_trigger(self.layer.datastore.connection)
        use_temp_media_root(self)
        self.login()
        self.lct = self.assign()

    def test_edits_are_recorded_in_the_history(self):
        self.check_edits()
        ops = [h[1] for h in self.history(self.lct)]
        self.assertEqual(ops, ['I', 'U', 'D'])

    def test_attributes_batch_and_undo(self):
        a = self.fid(self.create('a', 1))
        b = self.fid(self.create('b', 2))
        r = self.batch(kind='attributes', ids=[a, b], properties={'valor': 9})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.rows(), [(a, 'a', 9), (b, 'b', 9)])
        lh.undo_operation(self.layer, r.json()['txid'], username=self.admin.username)
        self.assertEqual(self.rows(), [(a, 'a', 1), (b, 'b', 2)])

    def test_rejects_a_geometry(self):
        self.check_rejects_geometry()


class FeatureNoGeometryWithoutHistoryTest(NoGeometryMixin, unittest.TestCase):

    def setUp(self):
        self.layer, self.schema, self.table = make_test_layer(self, extra_sql=NO_GEOMETRY)
        self.login()

    run_sql = LayerHistoryBase.run_sql

    def test_edits_without_history(self):
        # Sin histórico de capa, featureapi guarda FeatureVersions (con geometría vacía)
        self.check_edits()

    def test_rejects_a_geometry(self):
        self.check_rejects_geometry()


NUMERIC_MODIFIED_BY = NO_GEOMETRY + '; ALTER TABLE "{schema}"."{table}" ALTER COLUMN modified_by TYPE integer USING NULL'


class FeatureNumericModifiedByTest(NoGeometryMixin, unittest.TestCase):
    """Tabla cargada por el usuario con su propio modified_by numérico: no se escribe el usuario."""

    def setUp(self):
        self.layer, self.schema, self.table = make_test_layer(self, extra_sql=NUMERIC_MODIFIED_BY)
        self.login()

    run_sql = LayerHistoryBase.run_sql

    def test_insert_and_update_keep_the_numeric_column(self):
        a = self.fid(self.create('a', 1))
        r = self.put(self.feature(a, 'b', 2, 1))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.rows(), [(a, 'b', 2)])
        self.assertEqual(self.run_sql('SELECT modified_by FROM {t}', fetch=True), [(None,)])
