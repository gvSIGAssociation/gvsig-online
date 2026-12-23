# -*- coding: utf-8 -*-
"""
Integración (BD de DESARROLLO): guardado por lotes de la edición (POST features/batch/).

- Todo o nada: si falla una operación no se guarda ninguna.
- Con el histórico activo, el lote es UNA operación (mismo txid y etiqueta) y deshacerla
  lo revierte entero, también los adjuntos movidos al unir.
- Orden fijo borrados -> modificaciones -> altas.
- Las ediciones sueltas devuelven X-History-Txid si la capa tiene histórico.

Crea su tabla y su capa de prueba (make_test_layer) y las borra al terminar.

    python manage.py test gvsigol_plugin_featureapi.test.it_feature_batch
    (IT_LAYER_HISTORY_DATASTORE=<almacén> para usar otro almacén que ds_carles)
"""
import json
import os
import unittest

from django.contrib.auth.models import User
from rest_framework.test import APIClient
from django.urls import reverse

from gvsigol_services import layer_history as lh
# Módulo, no las clases: una clase de tests importada aquí se volvería a ejecutar
from gvsigol_services.tests import it_layer_history as _it
from gvsigol_services.tests.it_layer_history import LayerHistoryBase, make_test_layer, use_temp_media_root


FEATURES = 'get_feature_list,create_feature,update_feature'
BATCH = 'save_feature_batch'
_it.DATASTORE_NAME = os.environ.get('IT_LAYER_HISTORY_DATASTORE') or _it.DATASTORE_NAME
UNIQUE_NOMBRE = 'CREATE UNIQUE INDEX ON "{schema}"."{table}" (nombre)'


class BatchClientMixin(object):

    def login(self):
        self.admin = User.objects.filter(is_superuser=True, is_active=True).first()
        if self.admin is None:
            raise unittest.SkipTest('Sin superusuario')
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)
        self.allow_writes(True)

    def allow_writes(self, allowed):
        """
        Permisos de escritura de la capa de prueba (no tiene roles): aquí se prueba el guardado,
        no el servidor de autorización. Los dos tests de permisos lo ponen a False.
        """
        from unittest import mock
        from gvsigol_services import utils as services_utils
        for name in ('can_create_feature', 'can_write_feature', 'can_write_layer'):
            patcher = mock.patch.object(services_utils, name, return_value=allowed)
            patcher.start()
            self.addCleanup(patcher.stop)

    def url(self, name, *args):
        return reverse(name, args=[self.layer.id] + list(args))

    def create(self, nombre, valor=1, x=-0.37):
        r = self.client.post(self.url(FEATURES), data=json.dumps({
            'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [x, 39.47]},
            'properties': {'nombre': nombre, 'valor': valor},
        }), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        return r

    def feature(self, fid, nombre, valor, version, x=-0.37):
        props = {'nombre': nombre, 'valor': valor, 'feat_version_gvol': version}
        if fid is not None:
            props['ogc_fid'] = fid
        return {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [x, 39.47]}, 'properties': props}

    def put(self, feature):
        return self.client.put(self.url(FEATURES), data=json.dumps(feature), content_type='application/json')

    def batch(self, **content):
        return self.client.post(self.url(BATCH), data=json.dumps(content), content_type='application/json')

    def rows(self):
        return self.run_sql('SELECT ogc_fid, nombre, valor FROM {t} ORDER BY ogc_fid', fetch=True)

    @staticmethod
    def fid(response):
        return response.json()['properties']['ogc_fid']


class FeatureBatchWithHistoryTest(BatchClientMixin, LayerHistoryBase):

    def setUp(self):
        super().setUp()
        use_temp_media_root(self)
        self.login()
        self.lct = self.assign()

    def test_split_is_one_history_operation(self):
        a = self.fid(self.create('a'))
        r = self.batch(kind='split', operations=[
            {'op': 'create', 'ref': 'f2', 'feature': self.feature(None, 'a2', 2, 1, x=-0.36)},
            {'op': 'update', 'feature': self.feature(a, 'a1', 1, 1)},
            {'op': 'create', 'ref': 'f3', 'feature': self.feature(None, 'a3', 3, 1, x=-0.35)},
        ])
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body['label'], 'Partir elemento %s' % a)
        self.assertEqual([x['index'] for x in body['results']], [0, 1, 2])
        self.assertEqual(body['results'][1]['id'], a)
        self.assertEqual({x['ref'] for x in body['results'] if x.get('ref')}, {'f2', 'f3'})
        self.assertEqual(r['X-History-Txid'], str(body['txid']))

        batch_rows = [h for h in self.history(self.lct) if h[5] == body['txid']]
        self.assertEqual(sorted(h[1] for h in batch_rows), ['I', 'I', 'U'])
        self.assertEqual({h[3] for h in batch_rows}, {body['label']})
        self.assertEqual(len(self.rows()), 3)

    def test_failed_operation_rolls_back_everything(self):
        a = self.fid(self.create('a', 1))
        before = len(self.history(self.lct))
        r = self.batch(kind='split', operations=[
            {'op': 'update', 'feature': self.feature(a, 'cambiado', 9, 1)},
            {'op': 'create', 'feature': self.feature(None, 'nuevo', 2, 1)},
            {'op': 'delete', 'id': 999999},
        ])
        self.assertEqual(r.status_code, 404, r.content)
        self.assertEqual(r.json()['index'], 2)
        self.assertEqual(self.rows(), [(a, 'a', 1)])
        self.assertEqual(len(self.history(self.lct)), before)

    def test_version_conflict_has_index(self):
        a = self.fid(self.create('a'))
        r = self.batch(kind='split', operations=[
            {'op': 'create', 'feature': self.feature(None, 'b', 2, 1)},
            {'op': 'update', 'feature': self.feature(a, 'a', 1, 7)},
        ])
        self.assertEqual(r.status_code, 409, r.content)
        self.assertEqual(r.json()['index'], 1)
        self.assertEqual(len(self.rows()), 1)

    def test_join_moves_resources_and_undo_brings_them_back(self):
        a = self.fid(self.create('a'))
        b = self.fid(self.create('b', x=-0.36))
        _it.ResourceHistoryTest.add_resource(self, b, title='foto_b', bump=False)
        self.addCleanup(_it.ResourceHistoryTest.cleanup_resources, self)
        r = self.batch(kind='join', operations=[
            {'op': 'update', 'feature': self.feature(a, 'a', 1, 1)},
            {'op': 'delete', 'id': b, 'version': 1},
        ], resources={'keep': a, 'move_from': [b]})
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body['label'], 'Unir elementos %s+%s' % (a, b))
        self.assertEqual(body['resources'], {'moved': 1, 'errors': []})
        moved = _it.ResourceHistoryTest.resources(self, a)
        self.assertEqual(len(moved), 1)
        self.assertEqual(_it.ResourceHistoryTest.resources(self, b), [])
        self.assertTrue(_it.ResourceHistoryTest.file_exists(self, moved[0]))

        lh.undo_operation(self.layer, body['txid'], username=self.admin.username)
        self.assertEqual([row[0] for row in self.rows()], [a, b])
        self.assertEqual(_it.ResourceHistoryTest.resources(self, a), [])
        back = _it.ResourceHistoryTest.resources(self, b)
        self.assertEqual(len(back), 1)
        self.assertEqual(_it.ResourceHistoryTest.content(self, back[0]), b'imagen')

    def test_resources_only_between_features_of_the_batch(self):
        a = self.fid(self.create('a'))
        b = self.fid(self.create('b', x=-0.36))
        r = self.batch(kind='join', operations=[
            {'op': 'update', 'feature': self.feature(a, 'a', 1, 1)},
        ], resources={'keep': a, 'move_from': [b]})
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(len(self.rows()), 2)

    def test_simple_edits_return_history_txid(self):
        r = self.create('a')
        txid = r['X-History-Txid']
        self.assertEqual(str(r.json()['history_txid']), txid)
        self.assertEqual(str(self.history(self.lct)[-1][5]), txid)
        a = self.fid(r)
        r = self.put(self.feature(a, 'b', 2, 1))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['properties']['nombre'], 'b')
        self.assertEqual(r['X-History-Txid'], str(self.history(self.lct)[-1][5]))
        self.assertEqual(self.put(self.feature(a, 'c', 3, 1)).status_code, 409)  # versión antigua
        self.assertEqual(self.rows(), [(a, 'b', 2)])
        r = self.client.delete(self.url('get_feature,delete_feature', a))
        self.assertIn(r.status_code, (200, 204), r.content)
        self.assertEqual(r['X-History-Txid'], str(self.history(self.lct)[-1][5]))


    # ------------------------------------------------------------------ atributos en lote (F5g)

    def geometries(self):
        return self.run_sql('SELECT ogc_fid, ST_AsText(wkb_geometry) FROM {t} ORDER BY ogc_fid', fetch=True)

    def test_attributes_batch_is_one_operation_and_keeps_geometry(self):
        a = self.fid(self.create('a', 1))
        b = self.fid(self.create('b', 2, x=-0.36))
        c = self.fid(self.create('c', 3, x=-0.35))
        geoms = self.geometries()
        r = self.batch(kind='attributes', ids=[a, c], properties={'valor': 9})
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body['label'], 'Atributos en lote: %s+%s' % (a, c))
        self.assertEqual([x['id'] for x in body['results']], [a, c])
        # Solo cambia el campo enviado; la geometría queda tal cual (sin ida y vuelta a 4326)
        self.assertEqual(self.rows(), [(a, 'a', 9), (b, 'b', 2), (c, 'c', 9)])
        self.assertEqual(self.geometries(), geoms)
        versions = self.run_sql('SELECT ogc_fid, feat_version_gvol FROM {t} ORDER BY ogc_fid', fetch=True)
        self.assertEqual(versions, [(a, 2), (b, 1), (c, 2)])

        batch_rows = [h for h in self.history(self.lct) if h[5] == body['txid']]
        self.assertEqual(sorted(h[1] for h in batch_rows), ['U', 'U'])
        lh.undo_operation(self.layer, body['txid'], username=self.admin.username)
        self.assertEqual(self.rows(), [(a, 'a', 1), (b, 'b', 2), (c, 'c', 3)])

    def test_attributes_batch_missing_feature_saves_nothing(self):
        a = self.fid(self.create('a', 1))
        r = self.batch(kind='attributes', ids=[a, 999999], properties={'valor': 9})
        self.assertEqual(r.status_code, 404, r.content)
        self.assertEqual(r.json()['index'], 1)
        self.assertEqual(self.rows(), [(a, 'a', 1)])

    def test_attributes_batch_rejects_unknown_and_protected_fields(self):
        a = self.fid(self.create('a', 1))
        for props in ({'no_existe': 1}, {'ogc_fid': 5}, {'wkb_geometry': None}, {'feat_version_gvol': 9}):
            r = self.batch(kind='attributes', ids=[a], properties=props)
            self.assertEqual(r.status_code, 400, (props, r.content))
        self.assertEqual(self.rows(), [(a, 'a', 1)])

    def test_attributes_batch_permissions(self):
        a = self.fid(self.create('a', 1))
        self.allow_writes(False)
        r = self.batch(kind='attributes', ids=[a], properties={'valor': 9})
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(self.rows(), [(a, 'a', 1)])

    def test_copy_is_one_operation_and_undo_removes_it(self):
        a = self.fid(self.create('a', 1))
        r = self.batch(kind='copy', source='Otra capa', operations=[
            {'op': 'create', 'feature': self.feature(None, 'c1', 5, 1, x=-0.36)},
            {'op': 'create', 'feature': self.feature(None, 'c2', 6, 1, x=-0.35)},
        ])
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body['label'], 'Copiar elementos de Otra capa')
        new_ids = [x['id'] for x in body['results']]
        self.assertEqual(len(new_ids), 2)
        self.assertEqual(sorted(row[1:] for row in self.rows()), [('a', 1), ('c1', 5), ('c2', 6)])
        batch_rows = [h for h in self.history(self.lct) if h[5] == body['txid']]
        self.assertEqual(sorted(h[1] for h in batch_rows), ['I', 'I'])
        self.assertEqual({h[3] for h in batch_rows}, {body['label']})
        lh.undo_operation(self.layer, body['txid'], username=self.admin.username)
        self.assertEqual(self.rows(), [(a, 'a', 1)])

    def test_copy_rejects_other_operations_and_checks_permissions(self):
        a = self.fid(self.create('a', 1))
        r = self.batch(kind='copy', source='X', operations=[{'op': 'delete', 'id': a}])
        self.assertEqual(r.status_code, 400, r.content)
        self.allow_writes(False)
        r = self.batch(kind='copy', source='X', operations=[{'op': 'create', 'feature': self.feature(None, 'c', 1, 1)}])
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(self.rows(), [(a, 'a', 1)])


class FeatureBatchWithoutHistoryTest(BatchClientMixin, unittest.TestCase):

    def setUp(self):
        self.layer, self.schema, self.table = make_test_layer(self, extra_sql=UNIQUE_NOMBRE)
        self.login()

    run_sql = LayerHistoryBase.run_sql

    def test_deletes_go_first(self):
        # Con el índice único en nombre, solo funciona si el borrado va antes que la modificación
        a = self.fid(self.create('a'))
        b = self.fid(self.create('x', x=-0.36))
        r = self.batch(kind='join', operations=[
            {'op': 'update', 'feature': self.feature(a, 'x', 1, 1)},
            {'op': 'delete', 'id': b},
        ])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()['txid'])
        self.assertFalse(r.has_header('X-History-Txid'))
        self.assertEqual(self.rows(), [(a, 'x', 1)])

    def test_rollback_without_history(self):
        a = self.fid(self.create('a'))
        r = self.batch(kind='split', operations=[
            {'op': 'update', 'feature': self.feature(a, 'b', 1, 1)},
            {'op': 'create', 'feature': self.feature(None, 'b', 2, 1)},  # nombre repetido
        ])
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()['index'], 1)
        self.assertEqual(self.rows(), [(a, 'a', 1)])

    def test_permissions_of_every_operation(self):
        a = self.fid(self.create('a'))
        self.allow_writes(False)
        r = self.batch(kind='split', operations=[
            {'op': 'update', 'feature': self.feature(a, 'b', 1, 1)},
            {'op': 'create', 'feature': self.feature(None, 'c', 2, 1)},
        ])
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(r.json()['index'], 0)
        self.assertEqual(self.rows(), [(a, 'a', 1)])

    def test_attributes_batch_without_history(self):
        a = self.fid(self.create('a', 1))
        b = self.fid(self.create('b', 2, x=-0.36))
        r = self.batch(kind='attributes', ids=[a, b], properties={'valor': 7})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()['txid'])
        self.assertEqual(self.rows(), [(a, 'a', 7), (b, 'b', 7)])
        # Índice único en nombre: si un elemento falla, no se guarda ninguno
        r = self.batch(kind='attributes', ids=[a, b], properties={'nombre': 'mismo'})
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(self.rows(), [(a, 'a', 7), (b, 'b', 7)])

    def test_simple_edit_without_history_has_no_txid(self):
        r = self.create('a')
        self.assertFalse(r.has_header('X-History-Txid'))
        self.assertNotIn('history_txid', r.json())
        a = self.fid(r)
        r = self.put(self.feature(a, 'b', 2, 1))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.has_header('X-History-Txid'))
        self.assertEqual(self.put(self.feature(a, 'c', 3, 1)).status_code, 409)
        r = self.client.delete(self.url('get_feature,delete_feature', a))
        self.assertIn(r.status_code, (200, 204), r.content)
        self.assertFalse(r.has_header('X-History-Txid'))
        self.assertEqual(self.rows(), [])
