# -*- coding: utf-8 -*-
"""
Integración (BD de DESARROLLO): la featureapi con el histórico de capa activo.

- Las altas, modificaciones y borrados por la API quedan en gvsigol_history con el usuario
  de la petición y NO se duplican en FeatureVersions.
- Los endpoints antiguos (/versions/, /createdfeatures/, /updatedfeatures/,
  /deletedfeatures/) leen del histórico nuevo con el formato de FeatureVersions.
- La calculadora etiqueta sus cambios.

    python manage.py test gvsigol_plugin_featureapi.test.it_layer_history_api
"""
import json
import unittest

from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from gvsigol_plugin_featureapi.models import FeatureVersions
from gvsigol_services import layer_history as lh
from gvsigol_services.calculated_fields import _PostgisTransaction
from gvsigol_services.tests.it_layer_history import LayerHistoryBase


class FeatureApiWithHistoryTest(LayerHistoryBase):

    def setUp(self):
        super().setUp()
        self.admin = User.objects.filter(is_superuser=True, is_active=True).first()
        if self.admin is None:
            raise unittest.SkipTest('Sin superusuario')
        self.client = Client()
        self.client.force_login(self.admin)
        self.lct = self.assign()

    def url(self, name, *args):
        return reverse(name, args=[self.layer.id] + list(args))

    def create(self, nombre, valor, x=-0.37):
        r = self.client.post(self.url('get_feature_list,create_feature,update_feature'), data=json.dumps({
            'type': 'Feature',
            'geometry': {'type': 'Point', 'coordinates': [x, 39.47]},
            'properties': {'nombre': nombre, 'valor': valor},
        }), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_api_edits_go_to_layer_history_only(self):
        before = FeatureVersions.objects.filter(layer=self.layer).count()
        feat = self.create('a', 1)
        fid = feat['properties']['ogc_fid'] if 'ogc_fid' in feat['properties'] else feat['id']
        version = feat['properties']['feat_version_gvol']
        r = self.client.put(self.url('get_feature_list,create_feature,update_feature'), data=json.dumps({
            'type': 'Feature',
            'geometry': {'type': 'Point', 'coordinates': [-0.38, 39.47]},
            'properties': {'ogc_fid': fid, 'nombre': 'b', 'valor': 2, 'feat_version_gvol': version},
        }), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        r = self.client.delete(self.url('get_feature,delete_feature', fid))
        self.assertIn(r.status_code, (200, 204), r.content)

        rows = self.history(self.lct)
        self.assertEqual([(r_[0], r_[1]) for r_ in rows], [(str(fid), 'I'), (str(fid), 'U'), (str(fid), 'D')])
        self.assertEqual({r_[2] for r_ in rows}, {self.admin.username})
        self.assertEqual(rows[1][4]['nombre'], 'a')   # anterior a la modificación
        self.assertEqual(rows[2][4]['nombre'], 'b')   # anterior al borrado
        self.assertEqual(FeatureVersions.objects.filter(layer=self.layer).count(), before)

    def test_legacy_endpoints_read_layer_history(self):
        f1 = self.create('uno', 1)
        f2 = self.create('dos', 2, x=-0.36)
        id1 = f1['properties'].get('ogc_fid', f1.get('id'))
        id2 = f2['properties'].get('ogc_fid', f2.get('id'))
        self.run_sql("UPDATE {t} SET valor = 10, feat_version_gvol = feat_version_gvol + 1 "
                     "WHERE ogc_fid = %s", [id1], user='calc')
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = %s", [id2], user='eva')

        created = self.client.get(self.url('get_created_features')).json()['content']
        self.assertEqual(sorted(c['feat_id'] for c in created), sorted([id1, id2]))
        c1 = [c for c in created if c['feat_id'] == id1][0]
        self.assertEqual(c1['operation'], 1)
        self.assertIn("'valor': 1", c1['fields'])          # estado tras el alta
        self.assertTrue(c1['wkb_geometry'].startswith('SRID=4326;POINT'))

        updated = self.client.get(self.url('get_updated_features')).json()['content']
        self.assertEqual([(u['feat_id'], u['operation'], u['usr']) for u in updated], [(id1, 2, 'calc')])
        self.assertIn("'valor': 1,", updated[0]['fields'])  # estado ANTERIOR a la modificación
        self.assertEqual(updated[0]['version'], 1)

        deleted = self.client.get(self.url('get_deleted_features')).json()['content']
        self.assertEqual([(d['feat_id'], d['usr']) for d in deleted], [(id2, 'eva')])
        self.assertIn("'nombre': 'dos'", deleted[0]['fields'])

        future = self.client.get(self.url('get_deleted_features') + '?date=01/01/2100 00:00').json()['content']
        self.assertEqual(future, [])
        past = self.client.get(self.url('get_deleted_features') + '?date=01/01/2000 00:00').json()['content']
        self.assertEqual(len(past), 1)
        # Fecha local de hace un minuto (formato d/m/Y H:M): incluye el borrado recién hecho
        from django.utils import timezone
        import datetime
        recent = (timezone.localtime() - datetime.timedelta(minutes=1)).strftime('%d/%m/%Y %H:%M')
        self.assertEqual(len(self.client.get(self.url('get_deleted_features'), {'date': recent}).json()['content']), 1)

        versions = self.client.get(self.url('get_feature_versions', id1)).json()['content']
        self.assertEqual([v['operation'] for v in versions], [1, 2])

    def test_calculator_transaction_labels_history(self):
        self.run_sql("INSERT INTO {t} (nombre, valor) VALUES ('a', 1), ('b', 2)")
        con, table, schema = self.layer.get_db_connection()
        with con, _PostgisTransaction(con, 'Calculadora: campo valor') as tx:
            con.cursor.execute('UPDATE "%s"."%s" SET valor = valor * 3' % (schema, table))
            tx.commit()
        upd = [r for r in self.history(self.lct) if r[1] == 'U']
        self.assertEqual(len(upd), 2)
        self.assertEqual({r[3] for r in upd}, {'Calculadora: campo valor'})
        # La etiqueta es local a la transacción: lo siguiente ya no la lleva
        self.run_sql("UPDATE {t} SET valor = 0")
        self.assertIsNone(self.history(self.lct)[-1][3])


class FeatureApiWithoutHistoryTest(LayerHistoryBase):
    """Sin histórico activo, todo sigue como antes (FeatureVersions)."""

    def test_feature_versions_store_the_previous_state_on_update(self):
        admin = User.objects.filter(is_superuser=True, is_active=True).first()
        if admin is None:
            raise unittest.SkipTest('Sin superusuario')
        client = Client()
        client.force_login(admin)
        url = reverse('get_feature_list,create_feature,update_feature', args=[self.layer.id])
        r = client.post(url, data=json.dumps({
            'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.37, 39.47]},
            'properties': {'nombre': 'antes', 'valor': 1}}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        feat = r.json()
        fid = feat['properties'].get('ogc_fid', feat.get('id'))
        for nombre, valor in (('medio', 2), ('despues', 3)):
            version = self.run_sql("SELECT feat_version_gvol FROM {t} WHERE ogc_fid = %s", [fid], fetch=True)[0][0]
            r = client.put(url, data=json.dumps({
                'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.38, 39.47]},
                'properties': {'ogc_fid': fid, 'nombre': nombre, 'valor': valor, 'feat_version_gvol': version}}),
                content_type='application/json')
            self.assertEqual(r.status_code, 200, r.content)
        changes = list(FeatureVersions.objects.filter(layer=self.layer, feat_id=fid).order_by('id'))
        self.assertEqual([c.operation for c in changes], [1, 2, 2])
        # Alta: el registro creado. Modificaciones: el estado de antes de cada una.
        self.assertEqual([str(c.fields).count("'nombre': 'antes'") + str(c.fields).count('"nombre": "antes"')
                          for c in changes], [1, 1, 0])
        self.assertIn('medio', str(changes[2].fields))
        self.assertEqual([c.version for c in changes], [1, 1, 2])
        self.assertTrue(changes[1].wkb_geometry.equals_exact(changes[0].wkb_geometry, 1e-9))

    def test_disabled_history_falls_back_to_feature_versions(self):
        lct = self.assign()
        ok, msg = lct.disable()
        self.assertTrue(ok, msg)
        lct.is_enabled = False
        lct.save()
        from gvsigol_plugin_featureapi import util
        self.assertFalse(util.handled_by_layer_history(self.layer.id, 2))
        lct.is_enabled = True
        lct.save()
        self.assertTrue(util.handled_by_layer_history(self.layer.id, 2))
        self.assertFalse(util.handled_by_layer_history(self.layer.id, 4))  # adjuntos


class LayerHistoryApiTest(LayerHistoryBase):
    """Endpoints /history/ (consulta, restaurar, deshacer) y permisos."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.filter(is_superuser=True, is_active=True).first()
        if self.admin is None:
            raise unittest.SkipTest('Sin superusuario')
        self.client = Client()
        self.client.force_login(self.admin)
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (1, 'uno', 1), (2, 'dos', 2)", user='ana')

    def url(self, name, *args):
        return reverse(name, args=[self.layer.id] + list(args))

    def post(self, name, body, client=None):
        return (client or self.client).post(self.url(name), data=json.dumps(body), content_type='application/json')

    def values(self):
        return dict(self.run_sql("SELECT ogc_fid, valor FROM {t}", fetch=True))

    def test_status(self):
        r = self.client.get(self.url('layer_history_status'))
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data['available'] and data['active'] and data['can_restore'])

    def test_attached_file_is_removed_when_undone_and_recovered_when_redone(self):
        import os
        from django.conf import settings
        from django.core.files.uploadedfile import SimpleUploadedFile
        from gvsigol_services.models import LayerResource
        from gvsigol_services.tests.it_layer_history import use_temp_media_root
        use_temp_media_root(self)
        fid = 1
        upload_url = reverse('get_list_attached_files,uploaded_attached_file', args=[self.layer.id, fid])
        r = self.client.post(upload_url, {'title': 'imagen edicion 2',
                                          'image': SimpleUploadedFile('foto.jpg', b'JPEGDATA', content_type='image/jpeg')})
        self.assertEqual(r.status_code, 201, r.content)
        res = LayerResource.objects.get(id=r.json()['id'])
        path = os.path.join(settings.MEDIA_ROOT, res.path)
        self.assertTrue(os.path.isfile(path))
        ops = self.client.get(self.url('layer_history')).json()['operations']
        op = ops[0]
        self.assertEqual(op['resources'], 1)
        self.assertEqual(op['label'], 'Recurso multimedia añadido: imagen edicion 2')
        detail = self.client.get(self.url('layer_history_operation', op['txid'])).json()
        self.assertEqual([(x['action'], x['title']) for x in detail['resources']], [('add', 'imagen edicion 2')])
        # Deshacer la operación del fichero: desaparece el recurso y su fichero
        r = self.post('layer_history_undo', {'txid': op['txid'], 'dry_run': True})
        self.assertEqual(r.json()['resources_removed'], 1, r.content)
        r = self.post('layer_history_undo', {'txid': op['txid']})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(LayerResource.objects.filter(layer=self.layer, feature=fid).exists())
        self.assertFalse(os.path.isfile(path))
        # Deshacer la deshecha: vuelve con el mismo contenido
        ops = self.client.get(self.url('layer_history')).json()['operations']
        r = self.post('layer_history_undo', {'txid': ops[0]['txid']})
        self.assertEqual(r.status_code, 200, r.content)
        back = LayerResource.objects.get(layer=self.layer, feature=fid)
        with open(os.path.join(settings.MEDIA_ROOT, back.path), 'rb') as f:
            self.assertEqual(f.read(), b'JPEGDATA')
        # Borrar el fichero por la API y restaurar a antes del borrado lo recupera
        t = timezone.now()
        r = self.client.delete(reverse('delete_attached_file', args=[self.layer.id, fid, back.id]))
        self.assertEqual(r.status_code, 204, r.content)
        self.assertFalse(LayerResource.objects.filter(layer=self.layer, feature=fid).exists())
        r = self.post('layer_history_restore', {'date': timezone.localtime(t).isoformat()})
        self.assertEqual((r.status_code, r.json().get('resources_restored')), (200, 1), r.content)
        self.assertTrue(LayerResource.objects.filter(layer=self.layer, feature=fid, title='imagen edicion 2').exists())
        LayerResource.objects.filter(layer=self.layer).delete()

    def test_status_and_restore_show_history_gaps(self):
        t = self.run_sql("SELECT now()", fetch=True)[0][0]
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid = 1")
        self.assertTrue(lh.set_layer_history(self.layer, False)[0])
        self.run_sql("UPDATE {t} SET valor = 20 WHERE ogc_fid = 2")
        self.assertTrue(lh.set_layer_history(self.layer, True)[0])
        data = self.client.get(self.url('layer_history_status')).json()
        gaps = data['untracked']['gaps']
        self.assertEqual(len(gaps), 1)
        self.assertIsInstance(gaps[0]['date_from'], str)
        self.assertIsInstance(gaps[0]['date_to'], str)
        self.assertFalse(gaps[0]['approx'])
        # El inicio es la primera activación, anterior a la fecha a restaurar
        self.assertLess(data['since'], timezone.localtime(t).isoformat())
        r = self.post('layer_history_restore', {'date': timezone.localtime(t).isoformat(), 'dry_run': True})
        self.assertEqual(r.status_code, 200, r.content)
        warns = [w for w in r.json()['warnings'] if w['type'] == 'history_gap']
        self.assertEqual(len(warns), 1)
        self.assertIsInstance(warns[0]['date_to'], str)

    def test_list_operations_and_details(self):
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid = 1", user='luis', label='Calculadora: campo valor')
        r = self.client.get(self.url('layer_history'))
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data['total'], 2)
        op = data['operations'][0]
        self.assertEqual((op['usr'], op['label'], op['updated']), ('luis', 'Calculadora: campo valor', 1))
        r = self.client.get(self.url('layer_history_operation', op['txid']))
        change = r.json()['changes'][0]
        self.assertEqual((change['before']['valor'], change['after']['valor']), (1, 10))
        r = self.client.get(self.url('layer_history_feature', 1))
        self.assertEqual([v['operation'] for v in r.json()['versions']], ['U', 'I'])
        r = self.client.get(self.url('layer_history'), {'user': 'nadie'})
        self.assertEqual(r.json()['total'], 0)
        r = self.client.get(self.url('layer_history'), {'from': 'mañana'})
        self.assertEqual(r.status_code, 400)

    def test_restore_with_preview(self):
        t = self.run_sql("SELECT now()", fetch=True)[0][0]
        self.run_sql("UPDATE {t} SET valor = valor * 100")
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 2")
        date = timezone.localtime(t).isoformat()
        r = self.post('layer_history_restore', {'date': date, 'dry_run': True})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['updated'], r.json()['inserted'], r.json()['deleted']), (1, 1, 0))
        self.assertEqual(self.values(), {1: 100})
        r = self.post('layer_history_restore', {'date': date})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.values(), {1: 1, 2: 2})
        deleted = self.client.get(self.url('layer_history_deleted')).json()['features']
        self.assertEqual(deleted, [])

    def test_restore_single_feature_and_validation(self):
        t = self.run_sql("SELECT now()", fetch=True)[0][0]
        self.run_sql("UPDATE {t} SET valor = 0")
        r = self.post('layer_history_restore', {'date': timezone.localtime(t).isoformat(), 'pks': [2]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.values(), {1: 0, 2: 2})
        self.assertEqual(self.post('layer_history_restore', {}).status_code, 400)
        self.assertEqual(self.post('layer_history_restore', {'date': '01/01/2100 00:00'}).status_code, 400)

    def test_undo_with_conflict(self):
        self.run_sql("UPDATE {t} SET valor = 5")
        txid = self.client.get(self.url('layer_history')).json()['operations'][0]['txid']
        self.run_sql("UPDATE {t} SET valor = 6 WHERE ogc_fid = 1")
        r = self.post('layer_history_undo', {'txid': txid})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['conflicts'], ['1'])
        r = self.post('layer_history_undo', {'txid': txid, 'force': True})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.values(), {1: 1, 2: 2})

    def test_permissions(self):
        username = 'zz_it_hist_' + self.table[-8:]
        user = User.objects.create_user(username, password='x')
        self.addCleanup(user.delete)
        other = Client()
        other.force_login(user)
        self.assertEqual(other.get(self.url('layer_history')).status_code, 403)
        self.assertEqual(self.post('layer_history_restore', {'date': '01/01/2020 00:00'}, other).status_code, 403)
        self.assertEqual(self.post('layer_history_undo', {'txid': 1}, other).status_code, 403)
        self.assertIn(Client().get(self.url('layer_history')).status_code, (401, 403))
        self.assertEqual(self.values(), {1: 1, 2: 2})

    def test_layer_without_history(self):
        self.lct.uninstall()
        self.assertEqual(self.client.get(self.url('layer_history')).status_code, 404)
        self.assertFalse(self.client.get(self.url('layer_history_status')).json()['available'])
        self.assertEqual(self.client.get(reverse('layer_history', args=[999999999])).status_code, 404)
