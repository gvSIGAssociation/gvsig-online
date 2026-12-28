# -*- coding: utf-8 -*-
"""
Integración (BD de DESARROLLO): histórico de cambios de las capas (trigger de sistema).

Crea una tabla de prueba en el almacén ds_carles de la conexión PostGIS del sistema y una capa
Django que apunta a ella, le asigna el trigger "Histórico de cambios" y comprueba lo que se
guarda en gvsigol_history. Limpia la tabla, la tabla de histórico y la capa al terminar.

    python manage.py test gvsigol_services.tests.it_layer_history

No se ejecuta con el patrón por defecto (test*.py). Usa unittest.TestCase para no crear BD de test.
"""
import json
import unittest
import uuid

from django.contrib.auth.models import User
from django.test import Client
from django.utils import translation
from psycopg2 import sql as sqlbuilder

from gvsigol_services import layer_history as lh
from gvsigol_services.models import (ConnectionTrigger, Datastore, Layer, LayerConnectionTrigger,
                                     LayerFieldEnumeration,
                                     LayerGroup)

DATASTORE_NAME = 'ds_carles'


def make_test_layer(testcase, with_pk=True, extra_sql=None, pk_sql=None):
    """Crea tabla + capa de prueba en ds_carles y registra su limpieza."""
    ds = Datastore.objects.filter(name=DATASTORE_NAME).exclude(connection=None).first()
    if ds is None:
        raise unittest.SkipTest('No existe el almacén %s con conexión' % DATASTORE_NAME)
    schema = ds.get_schema_name()
    table = 'zz_hist_' + uuid.uuid4().hex[:8]
    con, _params = ds.get_db_connection()
    pk = pk_sql or ('ogc_fid serial PRIMARY KEY' if with_pk else 'ogc_fid serial')
    con.cursor.execute(sqlbuilder.SQL(
        'CREATE TABLE {t} (' + pk + ', nombre text, valor integer, '
        'feat_version_gvol integer DEFAULT 1, feat_date_gvol timestamp, modified_by text, '
        'wkb_geometry geometry(Point, 4326))').format(t=sqlbuilder.Identifier(schema, table)))
    if extra_sql:
        con.cursor.execute(extra_sql.format(schema=schema, table=table))
    con.close()
    layer = Layer.objects.create(
        datastore=ds, layer_group=LayerGroup.objects.first(), name=table, title=table,
        type='v_PostGIS', source_name=table, created_by='it_layer_history')

    def cleanup():
        hist = lh.history_table_name(schema, table)
        c, _p = ds.get_db_connection()
        c.cursor.execute(sqlbuilder.SQL('DROP TABLE IF EXISTS {t}').format(
            t=sqlbuilder.Identifier(schema, table)))
        c.cursor.execute(sqlbuilder.SQL('DROP TABLE IF EXISTS {t}').format(
            t=sqlbuilder.Identifier(lh.HISTORY_SCHEMA, hist)))
        c.cursor.execute("SELECT to_regclass('gvsigol_history.columns_log') IS NOT NULL")
        if c.cursor.fetchone()[0]:
            c.cursor.execute('DELETE FROM gvsigol_history.columns_log WHERE hist_table = %s', [hist])
        c.cursor.execute("SELECT to_regclass('gvsigol_history.dropped_fields') IS NOT NULL")
        if c.cursor.fetchone()[0]:
            c.cursor.execute('DELETE FROM gvsigol_history.dropped_fields WHERE hist_table = %s', [hist])
        c.cursor.execute("SELECT to_regclass('gvsigol_history.history_gaps') IS NOT NULL")
        if c.cursor.fetchone()[0]:
            c.cursor.execute('DELETE FROM gvsigol_history.history_gaps WHERE hist_table = %s', [hist])
        c.close()
        Layer.objects.filter(pk=layer.pk).delete()
    testcase.addCleanup(cleanup)
    return layer, schema, table


def use_temp_media_root(testcase):
    """MEDIA_ROOT temporal (gvsigol lo lee de django.conf, de gvsigol.settings y de utils)."""
    import shutil
    import tempfile
    from unittest import mock
    from django.test import override_settings
    from gvsigol import settings as gvsigol_settings
    from gvsigol_services import utils as services_utils
    tmp = tempfile.mkdtemp(prefix='it_lh_media_')
    for patcher in (override_settings(MEDIA_ROOT=tmp),
                    mock.patch.object(gvsigol_settings, 'MEDIA_ROOT', tmp),
                    mock.patch.object(services_utils, 'MEDIA_ROOT', tmp)):
        patcher.enable() if hasattr(patcher, 'enable') else patcher.start()
        testcase.addCleanup(patcher.disable if hasattr(patcher, 'disable') else patcher.stop)
    testcase.addCleanup(shutil.rmtree, tmp, True)
    return tmp


class LayerHistoryBase(unittest.TestCase):

    def setUp(self):
        self.layer, self.schema, self.table = make_test_layer(self)
        self.trigger = ConnectionTrigger.ensure_history_trigger(self.layer.datastore.connection)

    def assign(self):
        lct = LayerConnectionTrigger.objects.create(
            layer=self.layer, trigger=self.trigger, created_by='it')
        ok, msg = lct.install()
        self.assertTrue(ok, msg)
        lct.refresh_from_db()
        return lct

    def run_sql(self, query, params=None, user=None, label=None, fetch=False):
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.conn.autocommit = False
            if user:
                con.cursor.execute("SELECT set_config('gvsigol.user', %s, false)", [user])
            if label:
                lh.set_operation_label(con.cursor, label)
            con.cursor.execute(query.format(t='"%s"."%s"' % (self.schema, self.table)), params)
            rows = con.cursor.fetchall() if fetch else None
            con.conn.commit()
            return rows
        finally:
            con.close()

    def gvsigol_ddl(self, ddl, then=None, label=None, user='admin'):
        """
        Cambio de columnas como lo hace gvSIG Online (backend_postgis): anota antes lo
        hecho por fuera y después la nueva estructura, en la misma transacción. ``then``:
        SQL a ejecutar después en la misma transacción (p. ej. la calculadora rellena).
        """
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.conn.autocommit = False
            if user:
                con.cursor.execute("SELECT set_config('gvsigol.user', %s, true)", [user])
            if label:
                lh.set_operation_label(con.cursor, label)
            lh.before_columns_change(con.cursor, self.schema, self.table)
            con.cursor.execute(ddl.format(t='"%s"."%s"' % (self.schema, self.table)))
            lh.after_columns_change(con.cursor, self.schema, self.table)
            if then:
                con.cursor.execute(then.format(t='"%s"."%s"' % (self.schema, self.table)))
            con.conn.commit()
        finally:
            con.close()

    def history(self, lct):
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.cursor.execute(sqlbuilder.SQL(
                'SELECT pk, op, usr, label, old_row, txid FROM {t} ORDER BY id').format(
                    t=sqlbuilder.Identifier(lh.HISTORY_SCHEMA, lct.history_table)))
            return con.cursor.fetchall()
        finally:
            con.close()

    def triggers(self):
        con, _t, _s = self.layer.get_db_connection()
        try:
            return lh.installed_triggers(con.cursor, self.schema, self.table)
        finally:
            con.close()


class HistoryTriggerSystemTest(LayerHistoryBase):

    def test_history_trigger_is_unique_per_connection(self):
        again = ConnectionTrigger.ensure_history_trigger(self.layer.datastore.connection)
        self.assertEqual(again.pk, self.trigger.pk)
        self.assertTrue(self.trigger.is_history)
        self.assertIn('new_rows', self.trigger.sql_code)
        self.assertEqual(ConnectionTrigger.objects.filter(
            connection=self.layer.datastore.connection, kind=ConnectionTrigger.KIND_HISTORY).count(), 1)

    def test_install_creates_table_and_three_statement_triggers(self):
        lct = self.assign()
        self.assertTrue(lct.is_installed)
        self.assertEqual(lct.history_table, lh.history_table_name(self.schema, self.table))
        self.assertEqual(set(self.triggers()), set(lh.trigger_names()))
        self.assertTrue(all(self.triggers().values()))
        self.assertTrue(lh.is_history_active(self.layer))

    def test_records_previous_version(self):
        lct = self.assign()
        self.run_sql("INSERT INTO {t} (nombre, valor, wkb_geometry) "
                     "SELECT 'n' || g, g, ST_SetSRID(ST_MakePoint(g * 0.123456789, 39.5), 4326) "
                     "FROM generate_series(1, 3) g", user='ana')
        self.run_sql("UPDATE {t} SET valor = 100, modified_by = 'luis' WHERE ogc_fid = 1", user='luis')
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 2", user='eva', label='borrado de prueba')
        rows = self.history(lct)
        self.assertEqual([(r[0], r[1]) for r in rows],
                         [('1', 'I'), ('2', 'I'), ('3', 'I'), ('1', 'U'), ('2', 'D')])
        self.assertTrue(all(r[4] is None for r in rows[:3]))  # INSERT: solo la clave
        upd = rows[3]
        self.assertEqual(upd[2], 'luis')
        self.assertEqual(upd[4]['valor'], 1)                   # versión ANTERIOR
        self.assertEqual(upd[4]['nombre'], 'n1')
        dele = rows[4]
        self.assertEqual((dele[2], dele[3]), ('eva', 'borrado de prueba'))
        self.assertEqual(dele[4]['valor'], 2)

    def test_geometry_round_trip_is_exact(self):
        lct = self.assign()
        self.run_sql("INSERT INTO {t} (nombre, wkb_geometry) "
                     "VALUES ('g', ST_SetSRID(ST_MakePoint(-0.376543219876, 39.469871234567), 4326))")
        self.run_sql("UPDATE {t} SET wkb_geometry = ST_SetSRID(ST_MakePoint(0, 0), 4326)")
        rows = self.run_sql(
            sqlbuilder.SQL(
                "SELECT ST_Equals(r.wkb_geometry, ST_SetSRID(ST_MakePoint(-0.376543219876, 39.469871234567), 4326)), "
                "ST_SRID(r.wkb_geometry) "
                "FROM {h} h, jsonb_populate_record(NULL::{{t}}, h.old_row) r WHERE h.op = 'U'").format(
                    h=sqlbuilder.Identifier(lh.HISTORY_SCHEMA, lct.history_table)).as_string(
                        self.layer.get_db_connection()[0].conn),
            fetch=True)
        self.assertEqual(rows, [(True, 4326)])

    def test_noop_and_control_only_updates_are_skipped(self):
        lct = self.assign()
        self.run_sql("INSERT INTO {t} (nombre, valor) VALUES ('a', 1), ('b', 2)")
        self.run_sql("UPDATE {t} SET valor = valor")
        self.run_sql("UPDATE {t} SET feat_version_gvol = feat_version_gvol + 1, "
                     "feat_date_gvol = now(), modified_by = 'x'")
        self.assertEqual([r[1] for r in self.history(lct)], ['I', 'I'])

    def test_mass_update_is_one_transaction(self):
        lct = self.assign()
        self.run_sql("INSERT INTO {t} (nombre, valor) SELECT 'n', g FROM generate_series(1, 2000) g")
        self.run_sql("UPDATE {t} SET valor = valor + 1", label='Calculadora: campo valor')
        upd = [r for r in self.history(lct) if r[1] == 'U']
        self.assertEqual(len(upd), 2000)
        self.assertEqual(len({r[5] for r in upd}), 1)  # mismo txid
        self.assertEqual({r[3] for r in upd}, {'Calculadora: campo valor'})

    def test_primary_key_change_is_delete_plus_insert(self):
        lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre) VALUES (7, 'x')")
        self.run_sql("UPDATE {t} SET ogc_fid = 70 WHERE ogc_fid = 7")
        self.assertEqual([(r[0], r[1]) for r in self.history(lct)][1:], [('7', 'D'), ('70', 'I')])

    def test_disable_enable_and_uninstall_keep_history_table(self):
        lct = self.assign()
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('a')")
        ok, msg = lct.disable()
        self.assertTrue(ok, msg)
        self.assertFalse(any(self.triggers().values()))
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('no se registra')")
        ok, msg = lct.enable()
        self.assertTrue(ok, msg)
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('b')")
        self.assertEqual(len(self.history(lct)), 2)
        ok, msg = lct.uninstall()
        self.assertTrue(ok, msg)
        self.assertEqual(self.triggers(), {})
        self.assertEqual(len(self.history(lct)), 2)  # la tabla de histórico se conserva
        ok, msg = lct.install()                       # reinstalar reutiliza la tabla
        self.assertTrue(ok, msg)
        self.assertEqual(len(self.history(lct)), 2)

    def test_force_uninstall(self):
        lct = self.assign()
        LayerConnectionTrigger.objects.filter(pk=lct.pk).update(is_installed=False)
        lct.refresh_from_db()
        ok, msg = lct.force_uninstall()
        self.assertTrue(ok, msg)
        self.assertEqual(self.triggers(), {})

    def test_other_triggers_still_run(self):
        """El histórico convive con los triggers de usuario (p. ej. calc_area_native)."""
        lct = self.assign()
        custom = ConnectionTrigger.objects.create(
            connection=self.layer.datastore.connection, name='zz_it_upper_' + uuid.uuid4().hex[:6],
            event='INSERT,UPDATE', timing='BEFORE', created_by='it',
            sql_code="BEGIN NEW.nombre := upper(NEW.nombre); RETURN NEW; END;")
        self.addCleanup(custom.delete)
        clct = LayerConnectionTrigger.objects.create(layer=self.layer, trigger=custom, created_by='it')
        ok, msg = clct.install()
        self.assertTrue(ok, msg)
        self.addCleanup(clct.uninstall)
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('abc')")
        self.run_sql("UPDATE {t} SET nombre = 'def'")
        self.assertEqual(self.history(lct)[-1][4]['nombre'], 'ABC')


class HistoryInstallErrorsTest(unittest.TestCase):

    def test_requires_primary_key(self):
        layer, _s, _t = make_test_layer(self, with_pk=False)
        trigger = ConnectionTrigger.ensure_history_trigger(layer.datastore.connection)
        lct = LayerConnectionTrigger.objects.create(layer=layer, trigger=trigger, created_by='it')
        with translation.override('en'):
            ok, msg = lct.install()
        self.assertFalse(ok)
        self.assertIn('primary key', msg)
        lct.refresh_from_db()
        self.assertFalse(lct.is_installed)

    def test_rejects_views(self):
        layer, schema, table = make_test_layer(self)
        view = table + '_v'
        con, _p = layer.datastore.get_db_connection()
        con.cursor.execute(sqlbuilder.SQL('CREATE VIEW {v} AS SELECT * FROM {t}').format(
            v=sqlbuilder.Identifier(schema, view), t=sqlbuilder.Identifier(schema, table)))
        con.close()
        vlayer = Layer.objects.create(
            datastore=layer.datastore, layer_group=layer.layer_group, name=view, title=view,
            type='v_PostGIS', source_name=view, created_by='it_layer_history')

        def drop_view():
            c, _p2 = layer.datastore.get_db_connection()
            c.cursor.execute(sqlbuilder.SQL('DROP VIEW IF EXISTS {v}').format(
                v=sqlbuilder.Identifier(schema, view)))
            c.close()
            vlayer.delete()
        self.addCleanup(drop_view)
        trigger = ConnectionTrigger.ensure_history_trigger(layer.datastore.connection)
        lct = LayerConnectionTrigger.objects.create(layer=vlayer, trigger=trigger, created_by='it')
        with translation.override('en'):
            ok, msg = lct.install()
        self.assertFalse(ok)
        self.assertIn('view', msg)


class HistoryViewsTest(LayerHistoryBase):
    """Activación desde la configuración de la capa (API de triggers existente)."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.filter(is_superuser=True, is_active=True).first()
        if self.admin is None:
            raise unittest.SkipTest('Sin superusuario')
        self.client = Client()
        self.client.force_login(self.admin)

    def test_assign_toggle_remove(self):
        r = self.client.post('/gvsigonline/services/api/layer_trigger/assign/',
                             {'layer_id': self.layer.id, 'trigger_id': self.trigger.id})
        self.assertEqual(r.status_code, 200, r.content)
        lct = LayerConnectionTrigger.objects.get(id=r.json()['id'])
        self.assertTrue(lct.is_installed)
        self.assertEqual(len(self.triggers()), 3)

        r = self.client.post('/gvsigonline/services/api/layer_trigger/toggle/',
                             {'id': lct.id, 'enabled': 'false'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(any(self.triggers().values()))
        self.assertFalse(lh.is_history_active(self.layer))

        r = self.client.post('/gvsigonline/services/api/layer_trigger/toggle/',
                             {'id': lct.id, 'enabled': 'true'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(all(self.triggers().values()))

        r = self.client.post('/gvsigonline/services/api/layer_trigger/remove/', {'id': lct.id})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.triggers(), {})

    def test_history_trigger_is_read_only_but_can_be_duplicated(self):
        """Se ve el código y se duplica; no se puede editar ni borrar (ni por la vista ni por la API)."""
        conn = self.layer.datastore.connection
        url = '/gvsigonline/services/connection_config/%d/trigger/%d/' % (conn.id, self.trigger.id)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('new_rows', html)                  # el código PL/pgSQL se muestra
        self.assertIn('var READ_ONLY = true', html)      # editor y campos en solo lectura
        self.assertNotIn('btn-pf-save', html)            # sin botón de guardar
        listing = self.client.get('/gvsigonline/services/connection_config/%d/' % conn.id).content.decode()
        row = listing[listing.index('data-id="%d"' % self.trigger.id):]
        row = row[:row.index('</tr>')]
        self.assertIn('btn-duplicate-trigger', row)
        self.assertNotIn('btn-delete-trigger', row)
        self.assertIn('fa-eye', row)

        code_before = self.trigger.sql_code
        r = self.client.post(url, {'name': 'otro', 'description': 'x', 'timing': 'AFTER',
                                   'events': ['INSERT', 'UPDATE', 'DELETE'], 'sql_code': 'BEGIN END;',
                                   'scope': 'global', 'allow_all': '1'})
        self.assertEqual(r.status_code, 302)
        self.trigger.refresh_from_db()
        self.assertEqual((self.trigger.name, self.trigger.sql_code), (ConnectionTrigger.HISTORY_TRIGGER_NAME, code_before))
        api = '/gvsigonline/services/api/connections/%d/triggers/%d/' % (conn.id, self.trigger.id)
        r = self.client.put(api, data=json.dumps({'name': 'otro', 'sql_code': 'BEGIN END;',
                                                  'event': 'INSERT', 'timing': 'AFTER'}),
                            content_type='application/json')
        self.assertEqual(r.status_code, 403)
        r = self.client.delete(api)
        self.assertEqual(r.status_code, 403)
        self.assertTrue(ConnectionTrigger.objects.filter(pk=self.trigger.pk).exists())
        self.trigger.refresh_from_db()
        self.assertEqual(self.trigger.sql_code, code_before)

        r = self.client.post('/gvsigonline/services/api/connection_trigger/duplicate/',
                             {'trigger_id': self.trigger.id, 'target_connection_id': conn.id})
        self.assertEqual(r.status_code, 200, r.content)
        copy = ConnectionTrigger.objects.filter(connection=conn, kind=ConnectionTrigger.KIND_HISTORY) \
            .exclude(pk=self.trigger.pk).get()
        self.addCleanup(copy.delete)
        self.assertEqual(copy.sql_code, self.trigger.sql_code)
        lct = LayerConnectionTrigger.objects.create(layer=self.layer, trigger=copy, created_by='it')
        ok, msg = lct.install()
        self.assertTrue(ok, msg)
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('a')", label='etiqueta')
        self.assertEqual(self.history(lct)[-1][3], 'etiqueta')
        # La función es propia de la copia; no puede haber dos históricos en la misma capa
        self.assertNotEqual(lh.function_name(copy), lh.function_name(self.trigger))
        second = LayerConnectionTrigger.objects.create(layer=self.layer, trigger=self.trigger, created_by='it')
        ok, msg = second.install()
        self.assertFalse(ok)
        second.delete()

    def test_copy_on_external_connection_can_be_deleted_by_superuser(self):
        """La copia en otra base de datos la puede borrar un superusuario; la del sistema, nadie."""
        from gvsigol_services.models import Connection
        system = self.layer.datastore.connection
        external = Connection.objects.get(pk=system.pk)
        external.pk = None
        external.name = 'zz_it_ext_' + uuid.uuid4().hex[:6]
        external.save()
        self.addCleanup(lambda: Connection.objects.filter(pk=external.pk).delete())
        r = self.client.post('/gvsigonline/services/api/connection_trigger/duplicate/',
                             {'trigger_id': self.trigger.id, 'target_connection_id': external.id})
        self.assertEqual(r.status_code, 200, r.content)
        copy = ConnectionTrigger.objects.get(connection=external, kind=ConnectionTrigger.KIND_HISTORY)
        admin = User.objects.get(pk=self.client.session['_auth_user_id'])
        self.assertTrue(copy.can_be_deleted_by(admin))
        self.assertFalse(self.trigger.can_be_deleted_by(admin))
        staff = User(username='zz_staff', is_staff=True, is_superuser=False)
        self.assertFalse(copy.can_be_deleted_by(staff))
        listing = self.client.get('/gvsigonline/services/connection_config/%d/' % external.id).content.decode()
        row = listing[listing.index('data-id="%d"' % copy.id):]
        self.assertIn('btn-delete-trigger', row[:row.index('</tr>')])
        r = self.client.delete('/gvsigonline/services/api/connections/%d/triggers/%d/' % (external.id, copy.id))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(ConnectionTrigger.objects.filter(pk=copy.pk).exists())
        r = self.client.delete('/gvsigonline/services/api/connections/%d/triggers/%d/' % (system.id, self.trigger.id))
        self.assertEqual(r.status_code, 403)

    def test_only_system_connection_gets_it_automatically(self):
        from gvsigol_services.models import Connection
        system = self.layer.datastore.connection
        self.assertTrue(ConnectionTrigger.is_system_connection(system))
        for other in Connection.objects.filter(type='PostGIS').exclude(pk=system.pk):
            had = ConnectionTrigger.objects.filter(connection=other, kind=ConnectionTrigger.KIND_HISTORY).exists()
            result = ConnectionTrigger.ensure_history_trigger(other)
            if not had:
                self.assertIsNone(result)
                self.assertFalse(ConnectionTrigger.objects.filter(
                    connection=other, kind=ConnectionTrigger.KIND_HISTORY).exists())

    def test_layer_properties_checkbox(self):
        """Activar/desactivar desde las propiedades de la capa = asignar/quitar el disparador."""
        ok, msg = lh.set_layer_history(self.layer, True, 'admin')
        self.assertTrue(ok, msg)
        self.assertTrue(lh.is_history_active(self.layer))
        self.assertEqual(len(self.triggers()), 3)
        lct = lh.get_layer_history(self.layer)
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('a')")
        ok, msg = lh.set_layer_history(self.layer, False, 'admin')
        self.assertTrue(ok, msg)
        self.assertFalse(lh.is_history_configured(self.layer))
        self.assertEqual(self.triggers(), {})
        self.assertEqual(len(self.history(lct)), 1)  # la tabla de histórico se conserva
        ok, msg = lh.set_layer_history(self.layer, True, 'admin')  # reactivar: sigue con su historial
        self.assertTrue(ok, msg)
        self.assertEqual(len(self.history(lh.get_layer_history(self.layer))), 1)
        ctx = __import__('gvsigol_services.views', fromlist=['x'])._layer_history_context(self.layer)
        self.assertEqual((ctx['enabled'], ctx['configured'], ctx['available']), (True, True, True))

    def test_layer_delete_cleanup_keeps_history_table(self):
        """Al quitar la capa del sistema se quitan los triggers pero la tabla de histórico se queda."""
        lct = self.assign()
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('a')")
        from gvsigol_services.views import _cleanup_layer_triggers
        _cleanup_layer_triggers(self.layer)
        self.assertEqual(self.triggers(), {})
        self.assertEqual(len(self.history(lct)), 1)

    def test_layer_config_and_connection_config_render(self):
        r = self.client.get('/gvsigonline/services/layer_config/%d/' % self.layer.id)
        self.assertEqual(r.status_code, 200)
        self.assertIn(self.trigger.name, r.content.decode())
        r = self.client.get('/gvsigonline/services/connection_config/%d/' % self.layer.datastore.connection.id)
        self.assertEqual(r.status_code, 200)
        self.assertIn('fa-history', r.content.decode())


class RestoreTest(LayerHistoryBase):
    """Restaurar a una fecha, un registro, deshacer operaciones."""

    def setUp(self):
        super().setUp()
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor, wkb_geometry) VALUES "
                     "(1, 'uno', 1, ST_SetSRID(ST_MakePoint(1.123456789, 39), 4326)), "
                     "(2, 'dos', 2, ST_SetSRID(ST_MakePoint(2, 39), 4326)), "
                     "(3, 'tres', 3, NULL)", user='ana')

    def now(self):
        return self.run_sql("SELECT now()", fetch=True)[0][0]

    def snapshot(self):
        """Estado de la tabla sin campos de control: {pk: (nombre, valor, geom ewkt)}."""
        rows = self.run_sql("SELECT ogc_fid, nombre, valor, ST_AsEWKT(wkb_geometry) FROM {t} ORDER BY 1",
                            fetch=True)
        return {r[0]: r[1:] for r in rows}

    def versions(self):
        return dict(self.run_sql("SELECT ogc_fid, feat_version_gvol FROM {t}", fetch=True))

    def test_restore_whole_table_to_date(self):
        at_t = self.snapshot()
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 100, wkb_geometry = ST_SetSRID(ST_MakePoint(0, 0), 4326) "
                     "WHERE ogc_fid = 1", user='luis')
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 2", user='luis')
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (4, 'cuatro', 4)", user='luis')
        self.run_sql("UPDATE {t} SET nombre = 'TRES' WHERE ogc_fid = 3", user='eva')
        self.run_sql("UPDATE {t} SET nombre = 'TRES!' WHERE ogc_fid = 3", user='eva')
        self.assertNotEqual(self.snapshot(), at_t)

        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual({k: preview[k] for k in ('deleted', 'updated', 'inserted', 'dry_run')},
                         {'deleted': 1, 'updated': 2, 'inserted': 1, 'dry_run': True})
        self.assertNotEqual(self.snapshot(), at_t)  # la vista previa no cambia nada

        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual({k: result[k] for k in ('deleted', 'updated', 'inserted', 'dry_run')},
                         {'deleted': 1, 'updated': 2, 'inserted': 1, 'dry_run': False})
        self.assertEqual(self.snapshot(), at_t)

        # La restauración queda en el histórico, etiquetada y con el usuario
        rows = self.history(self.lct)
        last_tx = rows[-1][5]
        restore_rows = [r for r in rows if r[5] == last_tx]
        self.assertEqual(len(restore_rows), 4)
        self.assertEqual({r[2] for r in restore_rows}, {'admin'})
        self.assertTrue(all(r[3].startswith('Restauración a ') for r in restore_rows))

    def test_restore_is_undoable(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 50 WHERE ogc_fid = 2")
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 3")
        before_restore = self.snapshot()
        lh.restore_to_date(self.layer, t, username='admin')
        restore_tx = self.history(self.lct)[-1][5]
        result = lh.undo_operation(self.layer, restore_tx, username='admin')
        self.assertEqual(result['dry_run'], False)
        self.assertEqual(self.snapshot(), before_restore)

    def test_restore_single_feature(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = valor * 10")
        result = lh.restore_to_date(self.layer, t, pks=[2], username='admin')
        self.assertEqual(result['updated'], 1)
        snap = self.snapshot()
        self.assertEqual([snap[1][1], snap[2][1], snap[3][1]], [10, 2, 30])

    def test_recover_deleted_feature(self):
        t = self.now()
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 1")
        deleted = lh.deleted_features(self.layer)
        self.assertEqual([d['pk'] for d in deleted], ['1'])
        self.assertEqual(deleted[0]['before']['nombre'], 'uno')
        self.assertTrue(deleted[0]['before_geometry'].startswith('SRID=4326;POINT'))
        lh.restore_to_date(self.layer, t, pks=['1'], username='admin')
        self.assertEqual(self.snapshot()[1][0], 'uno')
        self.assertEqual(lh.deleted_features(self.layer), [])

    def test_version_advances_and_control_fields(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 7, feat_version_gvol = feat_version_gvol + 1 WHERE ogc_fid = 1")
        v_before = self.versions()[1]
        lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(self.versions()[1], v_before + 1)  # no vuelve al número antiguo
        mb = self.run_sql("SELECT modified_by FROM {t} WHERE ogc_fid = 1", fetch=True)[0][0]
        self.assertEqual(mb, 'admin')

    def test_restore_sets_control_fields(self):
        """modified_by, last_modification, feat_date_gvol y la versión de lo restaurado; el resto no se toca."""
        import datetime
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN last_modification date")
        self.run_sql("UPDATE {t} SET modified_by = 'ana', last_modification = '2020-01-01', "
                     "feat_date_gvol = '2020-01-01', feat_version_gvol = 3")
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 100, feat_version_gvol = 4, modified_by = 'luis' WHERE ogc_fid = 1")
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 2")
        lh.restore_to_date(self.layer, t, username='admin')
        rows = {r[0]: r[1:] for r in self.run_sql(
            "SELECT ogc_fid, valor, modified_by, last_modification, feat_date_gvol::date, feat_version_gvol FROM {t}",
            fetch=True)}
        today = self.now().date()
        self.assertEqual(rows[1], (1, 'admin', today, today, 5))      # modificado: versión + 1
        self.assertEqual(rows[2], (2, 'admin', today, today, 4))      # recuperado: versión borrada + 1
        self.assertEqual(rows[3], (3, 'ana', datetime.date(2020, 1, 1), datetime.date(2020, 1, 1), 3))  # sin tocar
        # Cambiar solo campos de control no cuenta como cambio en el histórico
        before = len(self.history(self.lct))
        self.run_sql("UPDATE {t} SET modified_by = 'otro', last_modification = now() WHERE ogc_fid = 3")
        self.assertEqual(len(self.history(self.lct)), before)

    def columns(self):
        return [r[0] for r in self.run_sql(
            "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 "
            "AND NOT attisdropped ORDER BY attnum", ['"%s"."%s"' % (self.schema, self.table)], fetch=True)]

    def test_restore_drops_columns_created_after_the_date(self):
        # Caso real: se edita, la calculadora crea un campo y lo rellena (misma transacción)
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 99")
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN nueva text",
                         then="UPDATE {t} SET nueva = 'x' WHERE ogc_fid IN (1, 2)", label='Calculadora: campo nueva')
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN sin_ediciones text DEFAULT 'd'")  # sin ediciones después
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual((preview['updated'], preview['inserted'], preview['deleted']), (3, 0, 0))
        self.assertEqual(preview['columns']['dropped'], ['nueva', 'sin_ediciones'])
        self.assertEqual(preview['warnings'], [])
        self.assertIn('nueva', self.columns())  # la vista previa no cambia nada
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['columns']['dropped'], ['nueva', 'sin_ediciones'])
        self.assertNotIn('nueva', self.columns())
        self.assertNotIn('sin_ediciones', self.columns())
        self.assertEqual(dict(self.run_sql("SELECT ogc_fid, valor FROM {t}", fetch=True)), {1: 1, 2: 2, 3: 3})
        # Se puede deshacer: vuelven las columnas con sus valores
        restore_tx = self.history(self.lct)[-1][5]
        undo = lh.undo_operation(self.layer, restore_tx, username='admin')
        self.assertEqual(undo['columns']['added'], ['nueva', 'sin_ediciones'])
        rows = {r[0]: r[1:] for r in self.run_sql("SELECT ogc_fid, valor, nueva, sin_ediciones FROM {t}",
                                                  fetch=True)}
        # También vuelven los valores de la columna que nadie había editado
        self.assertEqual(rows, {1: (99, 'x', 'd'), 2: (99, 'x', 'd'), 3: (99, None, 'd')})

    def test_restore_recreates_dropped_column(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET nombre = 'UNO' WHERE ogc_fid = 1")
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.delete_column(self.schema, self.table, 'valor', username='admin')  # como gvSIG Online
        finally:
            con.close()
        self.run_sql("UPDATE {t} SET nombre = 'DOS' WHERE ogc_fid = 2")
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual(preview['columns']['added'], ['valor'])
        lh.restore_to_date(self.layer, t, username='admin')
        self.assertIn('valor', self.columns())
        rows = {r[0]: r[1:] for r in self.run_sql("SELECT ogc_fid, nombre, valor FROM {t}", fetch=True)}
        self.assertEqual(rows, {1: ('uno', 1), 2: ('dos', 2), 3: ('tres', 3)})

    def test_restore_undoes_column_rename(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid = 1")
        self.gvsigol_ddl("ALTER TABLE {t} RENAME COLUMN valor TO importe")
        self.run_sql("UPDATE {t} SET importe = 20 WHERE ogc_fid = 2")
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['columns']['renamed'], [['importe', 'valor']])
        self.assertIn('valor', self.columns())
        self.assertNotIn('importe', self.columns())
        self.assertEqual(dict(self.run_sql("SELECT ogc_fid, valor FROM {t}", fetch=True)), {1: 1, 2: 2, 3: 3})

    def test_single_feature_restore_does_not_touch_columns(self):
        t = self.now()
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN nueva text", then="UPDATE {t} SET nueva = 'x'")
        result = lh.restore_to_date(self.layer, t, pks=[1], username='admin')
        self.assertEqual(result['columns']['dropped'], [])
        self.assertIn('nueva', self.columns())

    def test_undo_calculator_operation_drops_its_column(self):
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN area double precision", then="UPDATE {t} SET area = 5",
                         label='Calculadora: campo area')
        calc_tx = self.history(self.lct)[-1][5]
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN otra text")
        result = lh.undo_operation(self.layer, calc_tx, username='admin')
        self.assertEqual(result['columns']['dropped'], ['area'])
        cols = self.columns()
        self.assertNotIn('area', cols)
        self.assertIn('otra', cols)  # lo que hicieron otras operaciones no se toca

    def test_undo_simple_edit_keeps_later_columns(self):
        self.run_sql("UPDATE {t} SET valor = 7 WHERE ogc_fid = 1")
        tx = self.history(self.lct)[-1][5]
        self.run_sql("ALTER TABLE {t} ADD COLUMN otra text; UPDATE {t} SET otra = 'o' WHERE ogc_fid = 3")
        result = lh.undo_operation(self.layer, tx, username='admin')
        self.assertEqual(result['columns']['dropped'], [])
        self.assertIn('otra', self.columns())
        self.assertEqual(self.run_sql("SELECT valor FROM {t} WHERE ogc_fid = 1", fetch=True)[0][0], 1)

    def test_date_before_history_start_goes_to_the_start(self):
        import datetime
        self.run_sql("UPDATE {t} SET valor = 50 WHERE ogc_fid = 2")
        yesterday = self.now() - datetime.timedelta(days=1)
        preview = lh.restore_to_date(self.layer, yesterday, dry_run=True, username='admin')
        self.lct.refresh_from_db()
        since = lh.history_since(self.lct)
        self.assertEqual(preview['date'], since)
        self.assertLessEqual(since, self.lct.installed_at)
        # Igual que restaurar justo al inicio: los 3 registros se crearon después de activarlo
        same = lh.restore_to_date(self.layer, since, dry_run=True, username='admin')
        self.assertEqual((preview['deleted'], preview['updated']), (same['deleted'], same['updated']))
        self.assertEqual(preview['deleted'], 3)
        result = lh.restore_to_date(self.layer, yesterday, username='admin')
        self.assertEqual(self.run_sql("SELECT count(*) FROM {t}", fetch=True)[0][0], 0)
        label = self.history(self.lct)[-1][3]
        self.assertTrue(label.startswith('Restauración a '))

    def test_columns_only_restore_is_listed_as_operation(self):
        # Caso real: los datos ya estaban como en la fecha y solo cambia la estructura
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN nueva text", then="UPDATE {t} SET nueva = NULL",
                         label='Calculadora: campo nueva')
        t = self.now()
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN otra text", then="UPDATE {t} SET otra = 'x'")
        self.run_sql("UPDATE {t} SET otra = NULL")  # los datos vuelven a estar igual
        before_total, _ops = lh.list_operations(self.layer)
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual((result['updated'], result['inserted'], result['deleted']), (0, 0, 0))
        self.assertEqual(result['columns']['dropped'], ['otra'])
        total, ops = lh.list_operations(self.layer)
        self.assertEqual(total, before_total + 1)
        last = ops[0]
        self.assertTrue(last['label'].startswith('Restauración a '))
        self.assertEqual(last['usr'], 'admin')
        self.assertTrue(last['columns_changed'])
        self.assertEqual((last['inserted'], last['updated'], last['deleted']), (0, 0, 0))
        self.assertEqual(lh.operation_columns(self.layer, last['txid']),
                         {'created': [], 'removed': ['otra'], 'renamed': []})
        # La calculadora también se marca como cambio de columnas; una edición normal, no
        calc = [o for o in ops if o['label'] == 'Calculadora: campo nueva'][0]
        self.assertTrue(calc['columns_changed'])
        self.assertEqual(lh.operation_columns(self.layer, calc['txid'])['created'], ['nueva'])
        plain = [o for o in ops if o['label'] is None and not o['columns_changed']]
        self.assertTrue(plain)
        self.assertIsNone(lh.operation_columns(self.layer, plain[0]['txid']))
        # Y se puede deshacer: vuelve la columna
        lh.undo_operation(self.layer, last['txid'], username='admin')
        self.assertIn('otra', self.columns())
        # La activación (primera anotación) no sale como operación
        self.assertFalse(any(o['txid'] == self.first_columns_txid() for o in ops
                             if not o['inserted'] and not o['updated'] and not o['deleted']))

    def first_columns_txid(self):
        return self.run_sql("SELECT txid FROM gvsigol_history.columns_log WHERE hist_table = %s "
                            "ORDER BY id LIMIT 1", [self.lct.history_table], fetch=True)[0][0]

    def test_backfill_columns_log_from_history(self):
        # Simula una capa con histórico anterior a columns_log
        self.run_sql("UPDATE {t} SET valor = 5 WHERE ogc_fid = 1")
        self.run_sql("ALTER TABLE {t} ADD COLUMN nueva text; UPDATE {t} SET nueva = 'x' WHERE ogc_fid = 2")
        self.run_sql("DELETE FROM gvsigol_history.columns_log WHERE hist_table = %s", [self.lct.history_table])
        self.assertGreater(lh.backfill_columns_log(self.lct), 0)
        self.assertEqual(lh.backfill_columns_log(self.lct), 0)  # idempotente
        snaps = self.run_sql("SELECT columns FROM gvsigol_history.columns_log WHERE hist_table = %s ORDER BY id",
                             [self.lct.history_table], fetch=True)
        names = [[c[1] for c in s[0]] for s in snaps]
        self.assertNotIn('nueva', names[0])
        self.assertIn('nueva', names[-1])

    def test_undo_operation_and_conflicts(self):
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid IN (1, 2)", label='Calculadora: campo valor')
        tx_a = self.history(self.lct)[-1][5]
        self.run_sql("UPDATE {t} SET valor = 20 WHERE ogc_fid = 2")
        with self.assertRaises(lh.RestoreConflict) as cm:
            lh.undo_operation(self.layer, tx_a, username='admin')
        self.assertEqual(cm.exception.pks, ['2'])
        self.assertEqual(self.snapshot()[1][1], 10)  # no se ha tocado nada
        lh.undo_operation(self.layer, tx_a, username='admin', force=True)
        snap = self.snapshot()
        self.assertEqual((snap[1][1], snap[2][1]), (1, 2))

    def test_undo_insert_deletes_feature(self):
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre) VALUES (10, 'nuevo')")
        tx = self.history(self.lct)[-1][5]
        self.assertEqual(lh.undo_operation(self.layer, tx, dry_run=True)['deleted'], 1)
        lh.undo_operation(self.layer, tx, username='admin')
        self.assertNotIn(10, self.snapshot())

    def test_list_operations_and_changes(self):
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid IN (1, 2)", user='luis', label='Calculadora: campo valor')
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 3", user='eva')
        total, ops = lh.list_operations(self.layer)
        self.assertEqual(total, 3)
        self.assertEqual([(o['usr'], o['inserted'], o['updated'], o['deleted']) for o in ops],
                         [('eva', 0, 0, 1), ('luis', 0, 2, 0), ('ana', 3, 0, 0)])
        self.assertEqual(ops[1]['label'], 'Calculadora: campo valor')
        total, only_eva = lh.list_operations(self.layer, user='eva')
        self.assertEqual(total, 1)
        changes = lh.operation_changes(self.layer, ops[1]['txid'])
        self.assertEqual(sorted(c['pk'] for c in changes), ['1', '2'])
        c1 = [c for c in changes if c['pk'] == '1'][0]
        self.assertEqual((c1['before']['valor'], c1['after']['valor']), (1, 10))
        self.assertEqual(c1['changed_fields'], ['valor'])
        hist = lh.feature_history(self.layer, 1)
        self.assertEqual([h['operation'] for h in hist], ['U', 'I'])
        self.assertIsNone(hist[1]['before'])
        self.assertEqual(hist[1]['after']['valor'], 1)


class DroppedColumnTest(LayerHistoryBase):
    """Los valores de una columna se guardan antes de borrarla y se recuperan al restaurar."""

    now = RestoreTest.now
    columns = RestoreTest.columns

    def setUp(self):
        super().setUp()
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (1, 'uno', 1), (2, 'dos', 2), (3, 'tres', 3)",
                     user='ana')

    def delete_column(self, column, username='admin', label='Borrar campo: valor'):
        """Borra la columna como lo hace gvSIG Online (Introspect.delete_column)."""
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.delete_column(self.schema, self.table, column, username=username, history_label=label)
        finally:
            con.close()
        return self.history(self.lct)[-1][5]

    def values(self, column='valor'):
        return dict(self.run_sql("SELECT ogc_fid, %s FROM {t}" % column, fetch=True))

    def test_gvsigol_delete_column_saves_values(self):
        t = self.now()
        tx = self.delete_column('valor')
        saved = [h for h in self.history(self.lct) if h[1] == 'C']
        self.assertEqual(sorted((h[0], h[4]['valor']) for h in saved), [('1', 1), ('2', 2), ('3', 3)])
        self.assertTrue(all(h[5] == tx and h[2] == 'admin' and h[3] == 'Borrar campo: valor' for h in saved))
        # La estructura queda anotada en la misma transacción: es una sola operación
        self.assertEqual(lh.operation_columns(self.layer, tx), {'created': [], 'removed': ['valor'], 'renamed': []})
        _total, ops = lh.list_operations(self.layer)
        self.assertEqual((ops[0]['txid'], ops[0]['saved_values'], ops[0]['features'], ops[0]['columns_changed']),
                         (tx, 3, 0, True))
        changes = lh.operation_changes(self.layer, tx)
        self.assertEqual({c['operation'] for c in changes}, {'C'})
        self.assertEqual(sorted(c['before']['valor'] for c in changes), [1, 2, 3])
        self.assertTrue(all(c['after'] is None for c in changes))
        # Sale en las versiones del registro, pero no en la compatibilidad con FeatureVersions
        self.assertEqual([h['operation'] for h in lh.feature_history(self.layer, 1)], ['C', 'I'])
        self.assertEqual([v['operation'] for v in lh.legacy_feature_changes(self.layer, 1)], [1])
        # Restaurar a antes del borrado: vuelve la columna con todos sus valores
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual((preview['columns']['added'], preview['updated']), (['valor'], 3))
        lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(self.values(), {1: 1, 2: 2, 3: 3})

    def test_undo_column_delete_recovers_values_despite_later_edits(self):
        tx = self.delete_column('valor')
        self.run_sql("UPDATE {t} SET nombre = 'UNO' WHERE ogc_fid = 1")
        result = lh.undo_operation(self.layer, tx, username='admin')  # sin conflicto
        self.assertEqual(result['columns']['added'], ['valor'])
        self.assertEqual(self.values(), {1: 1, 2: 2, 3: 3})
        self.assertEqual(self.values('nombre')[1], 'UNO')  # la edición posterior se conserva

    def test_undo_column_delete_does_not_recreate_deleted_features(self):
        tx = self.delete_column('valor')
        self.run_sql("DELETE FROM {t} WHERE ogc_fid = 2")
        result = lh.undo_operation(self.layer, tx, username='admin')
        self.assertEqual(result['inserted'], 0)
        self.assertEqual(self.values(), {1: 1, 3: 3})

    def test_undo_restore_recovers_values_of_dropped_column(self):
        # Una columna con valores que nadie ha editado (no hay nada de ella en el histórico)
        t = self.now()
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN otra text DEFAULT 'd'")
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['columns']['dropped'], ['otra'])
        restore_tx = self.history(self.lct)[-1][5]
        lh.undo_operation(self.layer, restore_tx, username='admin')
        self.assertEqual(self.values('otra'), {1: 'd', 2: 'd', 3: 'd'})

    def test_saved_values_do_not_break_previous_change(self):
        self.run_sql("UPDATE {t} SET valor = 5 WHERE ogc_fid = 1")
        upd_tx = self.history(self.lct)[-1][5]
        self.delete_column('valor')
        change = lh.operation_changes(self.layer, upd_tx)[0]
        # El "después" de la modificación no es el cambio C (que solo tiene la columna)
        self.assertEqual(change['before']['nombre'], 'uno')
        self.assertEqual(change['after']['nombre'], 'uno')
        self.assertNotIn('nombre', change['changed_fields'])

    def test_null_values_are_not_saved(self):
        self.run_sql("UPDATE {t} SET valor = NULL WHERE ogc_fid = 2")
        self.delete_column('valor')
        saved = [h[0] for h in self.history(self.lct) if h[1] == 'C']
        self.assertEqual(sorted(saved), ['1', '3'])

    def test_without_history_delete_column_works(self):
        lh.uninstall(self.lct, force=True)
        self.delete_column('valor')
        self.assertNotIn('valor', self.columns())
        self.assertFalse([h for h in self.history(self.lct) if h[1] == 'C'])

    def test_old_history_tables_accept_saved_values(self):
        hist = '"%s"."%s"' % (lh.HISTORY_SCHEMA, self.lct.history_table)
        # Restricción como la de las tablas creadas antes de existir 'C'
        rows = self.run_sql("SELECT conname FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'c'",
                            [hist], fetch=True)
        for (name,) in rows:
            self.run_sql('ALTER TABLE %s DROP CONSTRAINT "%s"' % (hist, name))
        self.run_sql("ALTER TABLE %s ADD CONSTRAINT old_op_check CHECK (op IN ('I', 'U', 'D'))" % hist)
        con, _t, _s = self.layer.get_db_connection()
        try:
            lh.ensure_history_ops(con.cursor, self.lct.history_table)
            lh.ensure_history_ops(con.cursor, self.lct.history_table)  # idempotente
        finally:
            con.close()
        defs = [r[0] for r in self.run_sql(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'c'",
            [hist], fetch=True)]
        self.assertEqual(len(defs), 1)
        self.assertIn("'C'", defs[0])
        self.delete_column('valor')
        self.assertEqual(len([h for h in self.history(self.lct) if h[1] == 'C']), 3)




class FieldDefinitionTest(LayerHistoryBase):
    """
    Un campo borrado por gvSIG Online se recupera como era: NOT NULL, valor por defecto,
    configuración en la capa (obligatorio, visible, editable, GetFeatureInfo, títulos) y
    enumeración. Si el NOT NULL no se puede poner (registros sin valor), se avisa.
    """

    now = RestoreTest.now
    values = DroppedColumnTest.values

    FIELD_CONF = {'name': 'valor', 'title-es': 'Valor (€)', 'visible': False, 'infovisible': False,
                  'editable': False, 'editableactive': True, 'mandatory': True, 'nullable': False,
                  'field_format': {'decimals': 2}}

    def setUp(self):
        super().setUp()
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (1, 'uno', 1), (2, 'dos', 2), (3, 'tres', 3)",
                     user='ana')
        self.gvsigol_ddl("ALTER TABLE {t} ALTER COLUMN valor SET NOT NULL, ALTER COLUMN valor SET DEFAULT 7")
        self.layer.conf = {'fields': [{'name': 'nombre', 'visible': True}, dict(self.FIELD_CONF)]}
        self.layer.save()
        from gvsigol_services.models import Enumeration
        self.enum = Enumeration.objects.create(name='it_lh_enum', title='IT')
        self.addCleanup(self.enum.delete)
        LayerFieldEnumeration.objects.create(layer=self.layer, field='valor', enumeration=self.enum)

    def delete_field(self, column='valor'):
        """Borra el campo como db_field_delete: guarda su configuración y la quita de la capa."""
        field_conf, enum = lh.layer_field_meta(self.layer, column)
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.delete_column(self.schema, self.table, column, username='admin', history_label='Borrar campo',
                              field_conf=field_conf, enumeration=enum)
        finally:
            con.close()
        self.layer.conf = {'fields': [f for f in self.layer.conf['fields'] if f['name'] != column]}
        self.layer.save()
        LayerFieldEnumeration.objects.filter(layer=self.layer, field=column).delete()
        return self.history(self.lct)[-1][5]

    def definition(self, column='valor'):
        rows = self.run_sql("""
            SELECT a.attnotnull, pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = %s::regclass AND a.attname = %s AND NOT a.attisdropped""",
            ['"%s"."%s"' % (self.schema, self.table), column], fetch=True)
        return rows[0] if rows else None

    def field_conf(self, column='valor'):
        self.layer.refresh_from_db()
        conf = lh._layer_conf(self.layer)
        return next((f for f in conf.get('fields', []) if f['name'] == column), None)

    def warning(self, result, wtype):
        return next((w for w in result['warnings'] if w['type'] == wtype), None)

    def assert_conf_restored(self, nullable):
        conf = self.field_conf()
        self.assertIsNotNone(conf)
        for key in ('title-es', 'visible', 'infovisible', 'editable', 'field_format'):
            self.assertEqual(conf[key], self.FIELD_CONF[key], key)
        self.assertTrue(conf['mandatory'])  # obligatorio al editar, en los dos casos
        self.assertEqual(conf['nullable'], nullable)
        lfe = LayerFieldEnumeration.objects.filter(layer=self.layer, field='valor').first()
        self.assertIsNotNone(lfe)
        self.assertEqual(lfe.enumeration_id, self.enum.id)

    def test_restore_to_date_recovers_field_as_it_was(self):
        t = self.now()
        self.delete_field()
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual(preview['columns']['added'], ['valor'])
        self.assertIsNone(self.warning(preview, 'restored_nullable'))
        self.assertIsNone(self.definition())  # la vista previa no cambia nada
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertIsNone(self.warning(result, 'restored_nullable'))
        self.assertEqual(self.definition(), (True, '7'))
        self.assertEqual(self.values(), {1: 1, 2: 2, 3: 3})
        self.assert_conf_restored(nullable=False)

    def test_undo_field_delete_recovers_field_as_it_was(self):
        tx = self.delete_field()
        result = lh.undo_operation(self.layer, tx, username='admin')
        self.assertEqual(result['warnings'], [])
        self.assertEqual(self.definition(), (True, '7'))
        self.assert_conf_restored(nullable=False)

    def test_restore_to_date_removes_new_records_and_keeps_not_null(self):
        t = self.now()
        self.delete_field()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre) VALUES (4, 'cuatro'), (5, 'cinco')")
        # Restaurar a la fecha quita los registros creados después: sí se puede poner el NOT NULL
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual(preview['deleted'], 2)
        self.assertIsNone(self.warning(preview, 'restored_nullable'))
        self.assertIsNone(self.definition())
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertIsNone(self.warning(result, 'restored_nullable'))
        self.assertEqual(self.definition(), (True, '7'))

    def test_undo_with_new_records_restores_it_nullable_and_warns(self):
        tx = self.delete_field()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre) VALUES (4, 'cuatro')")
        preview = lh.undo_operation(self.layer, tx, dry_run=True, username='admin')
        self.assertEqual(self.warning(preview, 'restored_nullable')['count'], 1)
        result = lh.undo_operation(self.layer, tx, username='admin')
        self.assertEqual(self.warning(result, 'restored_nullable'),
                         {'type': 'restored_nullable', 'columns': ['valor'], 'count': 1})
        self.assertEqual(self.definition(), (False, '7'))
        self.assertEqual(self.values(), {1: 1, 2: 2, 3: 3, 4: None})
        self.assert_conf_restored(nullable=True)

    def test_field_dropped_by_a_restore_comes_back_as_it_was(self):
        t = self.now()
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN otra integer NOT NULL DEFAULT 3")
        self.layer.conf = {'fields': self.layer.conf['fields'] + [
            {'name': 'otra', 'visible': False, 'infovisible': True, 'editable': True, 'mandatory': True}]}
        self.layer.save()
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['columns']['dropped'], ['otra'])
        restore_tx = self.history(self.lct)[-1][5]
        result = lh.undo_operation(self.layer, restore_tx, username='admin')
        self.assertEqual(result['warnings'], [])
        self.assertEqual(self.definition('otra'), (True, '3'))
        self.assertEqual(self.values('otra'), {1: 3, 2: 3, 3: 3})
        conf = self.field_conf('otra')
        self.assertEqual((conf['visible'], conf['infovisible'], conf['editable'], conf['mandatory'],
                          conf['nullable']), (False, True, True, True, False))

    def test_default_that_cannot_be_restored_is_warned(self):
        t = self.now()
        seq = '"%s"."%s_seq_it"' % (self.schema, self.table)
        self.run_sql('CREATE SEQUENCE %s' % seq)
        self.gvsigol_ddl("ALTER TABLE {t} ALTER COLUMN valor SET DEFAULT nextval('%s')" % seq.replace("'", "''"))
        self.delete_field()
        self.run_sql('DROP SEQUENCE %s' % seq)
        result = lh.restore_to_date(self.layer, t, username='admin')
        w = self.warning(result, 'default_not_restored')
        self.assertEqual(w['columns'], ['valor'])
        self.assertEqual(self.definition(), (True, None))  # el NOT NULL sí

    def test_purge_removes_old_definitions(self):
        self.delete_field()
        self.run_sql("UPDATE gvsigol_history.dropped_fields SET changed_at = now() - interval '40 days' "
                     "WHERE hist_table = %s", [self.lct.history_table])
        lh.purge(self.lct, retention_days=30)
        rows = self.run_sql("SELECT count(*) FROM gvsigol_history.dropped_fields WHERE hist_table = %s",
                            [self.lct.history_table], fetch=True)
        self.assertEqual(rows[0][0], 0)


class UntrackedChangesTest(LayerHistoryBase):
    """
    Cambios hechos fuera de gvSIG Online (pgAdmin, QGIS...): no se revierten al restaurar,
    se avisa de ellos.
    """

    now = RestoreTest.now
    columns = RestoreTest.columns
    values = DroppedColumnTest.values

    def setUp(self):
        super().setUp()
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (1, 'uno', 1), (2, 'dos', 2), (3, 'tres', 3)",
                     user='ana')

    def warning(self, result, wtype):
        found = [w for w in result['warnings'] if w['type'] == wtype]
        return found[0] if found else None

    def test_column_added_outside_is_kept_and_warned(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 50 WHERE ogc_fid = 1")
        self.run_sql("ALTER TABLE {t} ADD COLUMN extra text")       # pgAdmin
        self.run_sql("UPDATE {t} SET extra = 'e'")                  # rellenada por SQL
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual(preview['columns']['dropped'], [])
        self.assertEqual(self.warning(preview, 'outside_added')['columns'], ['extra'])
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertIn('extra', self.columns())
        self.assertEqual(self.values('extra'), {1: 'e', 2: 'e', 3: 'e'})  # sus datos no se tocan
        self.assertEqual(self.values(), {1: 1, 2: 2, 3: 3})               # el resto sí se restaura
        self.assertEqual(self.warning(result, 'outside_added')['columns'], ['extra'])

    def test_column_dropped_outside_cannot_be_recovered(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 50 WHERE ogc_fid = 1")
        self.run_sql("ALTER TABLE {t} DROP COLUMN valor")
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['columns']['added'], [])
        self.assertNotIn('valor', self.columns())
        self.assertEqual(self.warning(result, 'outside_removed')['columns'], ['valor'])
        self.assertEqual(self.warning(result, 'values_not_restorable')['columns'], ['valor'])

    def test_column_renamed_outside_keeps_name_and_gets_its_values(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 50 WHERE ogc_fid = 1")
        self.run_sql("ALTER TABLE {t} RENAME COLUMN valor TO importe")
        self.run_sql("UPDATE {t} SET importe = 60 WHERE ogc_fid = 2")
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['columns']['renamed'], [])
        self.assertEqual(self.warning(result, 'outside_renamed')['columns'], [['valor', 'importe']])
        self.assertIsNone(self.warning(result, 'values_not_restorable'))
        self.assertEqual(self.values('importe'), {1: 1, 2: 2, 3: 3})

    def test_single_feature_restore_warns_values_of_missing_columns(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 50, nombre = 'X' WHERE ogc_fid = 1")
        self.run_sql("ALTER TABLE {t} DROP COLUMN valor")
        result = lh.restore_to_date(self.layer, t, pks=[1], username='admin')
        self.assertEqual(result['updated'], 1)
        self.assertEqual(self.values('nombre')[1], 'uno')
        self.assertEqual(self.warning(result, 'values_not_restorable')['columns'], ['valor'])
        self.assertEqual(self.warning(result, 'outside_removed')['columns'], ['valor'])

    def test_single_feature_restore_follows_renames(self):
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 50 WHERE ogc_fid = 1")
        self.gvsigol_ddl("ALTER TABLE {t} RENAME COLUMN valor TO importe")  # renombrado de gvSIG Online
        lh.restore_to_date(self.layer, t, pks=[1], username='admin')
        self.assertEqual(self.values('importe')[1], 1)

    def test_undo_warns_and_keeps_outside_columns(self):
        self.run_sql("UPDATE {t} SET valor = 50 WHERE ogc_fid = 1", user='ana')
        tx = self.history(self.lct)[-1][5]
        self.run_sql("ALTER TABLE {t} ADD COLUMN extra text")
        self.run_sql("UPDATE {t} SET extra = 'e' WHERE ogc_fid = 1")
        result = lh.undo_operation(self.layer, tx, username='admin', force=True)
        self.assertEqual(result['columns']['dropped'], [])
        self.assertEqual(self.warning(result, 'outside_added')['columns'], ['extra'])
        self.assertEqual(self.values()[1], 1)
        self.assertEqual(self.values('extra')[1], 'e')

    def test_gvsigol_change_after_outside_change_is_not_mixed(self):
        self.run_sql("ALTER TABLE {t} ADD COLUMN extra text")  # sin detectar todavía
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.add_column(self.schema, self.table, 'mia', 'character varying')  # como gvSIG Online
        finally:
            con.close()
        _total, ops = lh.list_operations(self.layer)
        mine = ops[0]
        self.assertTrue(mine['columns_changed'])
        self.assertEqual(lh.operation_columns(self.layer, mine['txid'])['created'], ['mia'])
        self.assertEqual(lh.operation_columns(self.layer, mine['txid'])['outside'][0]['columns'], ['extra'])
        result = lh.undo_operation(self.layer, mine['txid'], username='admin')
        self.assertEqual(result['columns']['dropped'], ['mia'])
        self.assertIn('extra', self.columns())

    def test_outside_column_with_the_name_of_an_old_gvsigol_column_is_kept(self):
        # gvSIG Online creó y quitó 'nueva'; después alguien la crea por fuera con el mismo nombre
        t = self.now()
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN nueva text", then="UPDATE {t} SET nueva = 'calc'")
        self.gvsigol_ddl("ALTER TABLE {t} DROP COLUMN nueva")
        self.run_sql("ALTER TABLE {t} ADD COLUMN nueva integer")
        self.run_sql("UPDATE {t} SET nueva = 9")
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual(preview['columns']['dropped'], [])
        self.assertEqual(self.warning(preview, 'outside_added')['columns'], ['nueva'])
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['columns'], {'dropped': [], 'added': [], 'renamed': [], 'skipped': []})
        self.assertEqual(self.values('nueva'), {1: 9, 2: 9, 3: 9})

    def test_status_forgets_outside_columns_that_no_longer_exist(self):
        self.run_sql("ALTER TABLE {t} ADD COLUMN extra text")
        self.assertEqual([w['type'] for w in lh.untracked_changes(self.layer)['columns']], ['outside_added'])
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.delete_column(self.schema, self.table, 'extra', username='admin')  # la quita gvSIG Online
        finally:
            con.close()
        self.assertEqual(lh.untracked_changes(self.layer)['columns'], [])
        # Una borrada por fuera se sigue avisando: sus datos no se pueden recuperar
        self.run_sql("ALTER TABLE {t} DROP COLUMN valor")
        self.assertEqual([w['type'] for w in lh.untracked_changes(self.layer)['columns']], ['outside_removed'])

    def test_operations_and_status_show_outside_changes(self):
        self.run_sql("ALTER TABLE {t} ADD COLUMN extra text")
        self.run_sql("UPDATE {t} SET nombre = 'X' WHERE ogc_fid = 1")  # el trigger lo detecta aquí
        _total, ops = lh.list_operations(self.layer)
        self.assertTrue(ops[0]['outside_columns'])
        self.assertFalse(ops[0]['columns_changed'])
        cols = lh.operation_columns(self.layer, ops[0]['txid'])
        self.assertEqual((cols['created'], cols['outside'][0]['type']), ([], 'outside_added'))
        status = lh.untracked_changes(self.layer)
        self.assertEqual([(w['type'], w['columns']) for w in status['columns']], [('outside_added', ['extra'])])
        self.assertEqual((status['missing_features'], status['triggers_off']), (0, False))
        # Un cambio sin ediciones después se detecta al consultar el estado
        self.run_sql("ALTER TABLE {t} DROP COLUMN extra")
        total_before, _ops = lh.list_operations(self.layer)
        status = lh.untracked_changes(self.layer)
        # 'extra' ya no existe: solo queda el aviso de que se borró
        self.assertEqual([(w['type'], w['columns']) for w in status['columns']], [('outside_removed', ['extra'])])
        # Un cambio hecho por fuera no es una operación: no sale en la lista
        total_after, ops = lh.list_operations(self.layer)
        self.assertEqual(total_after, total_before)
        self.assertNotEqual(ops[0]['label'], lh.external_columns_label())

    def test_no_warning_for_columns_that_did_not_exist_at_the_date(self):
        t = self.now()
        self.gvsigol_ddl("ALTER TABLE {t} ADD COLUMN temporal text", then="UPDATE {t} SET temporal = 'x'")
        self.run_sql("UPDATE {t} SET temporal = 'y', valor = 9 WHERE ogc_fid = 1")
        con, _t, _s = self.layer.get_db_connection()
        try:
            con.delete_column(self.schema, self.table, 'temporal', username='admin')
        finally:
            con.close()
        result = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual(result['warnings'], [])
        self.assertEqual(result['columns']['added'], [])  # en la fecha no existía

    def test_truncate_and_disabled_triggers_are_warned(self):
        self.run_sql("TRUNCATE {t}")
        status = lh.untracked_changes(self.layer)
        self.assertEqual(status['missing_features'], 3)
        result = lh.restore_to_date(self.layer, self.now(), dry_run=True, username='admin')
        self.assertEqual(self.warning(result, 'features_deleted_outside')['count'], 3)
        self.run_sql('ALTER TABLE {t} DISABLE TRIGGER "%supd"' % lh.TRIGGER_PREFIX)
        self.assertTrue(lh.untracked_changes(self.layer)['triggers_off'])


class HistoryGapsTest(LayerHistoryBase):
    """
    Historial desactivado y vuelto a activar: se puede restaurar desde la primera
    activación y se avisa de los periodos sin historial.
    """

    now = RestoreTest.now
    columns = RestoreTest.columns
    values = DroppedColumnTest.values

    def setUp(self):
        super().setUp()
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (1, 'uno', 1), (2, 'dos', 2), (3, 'tres', 3)",
                     user='ana')

    def current_lct(self):
        return lh.get_layer_history(self.layer)

    def gaps(self, hist_table=None):
        con, _t, _s = self.layer.get_db_connection()
        try:
            return lh.history_gaps(con.cursor, hist_table or self.lct.history_table)
        finally:
            con.close()

    def warning(self, result, wtype='history_gap'):
        return [w for w in result['warnings'] if w['type'] == wtype]

    def disable_and_enable(self, during=None):
        """Quita la casilla del historial, hace ``during`` (sin historial) y la vuelve a marcar."""
        ok, msg = lh.set_layer_history(self.layer, False)
        self.assertTrue(ok, msg)
        self.assertEqual(self.triggers(), {})
        for sql in during or []:
            self.run_sql(sql)
        ok, msg = lh.set_layer_history(self.layer, True)
        self.assertTrue(ok, msg)
        lct = self.current_lct()
        self.assertEqual(lct.history_table, self.lct.history_table)  # la misma tabla
        return lct

    def test_restore_from_before_reactivation(self):
        t1 = self.now()
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid = 1")  # primer periodo
        lct = self.disable_and_enable(during=[
            "UPDATE {t} SET valor = 20 WHERE ogc_fid = 2",
            "INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (4, 'cuatro', 4)",
            "DELETE FROM {t} WHERE ogc_fid = 3",
        ])
        t_back = self.now()
        self.run_sql("UPDATE {t} SET nombre = 'DOS' WHERE ogc_fid = 2")  # segundo periodo
        # El inicio es la primera activación, no la segunda
        since = lh.history_since(lct)
        self.assertLess(since, t1)
        self.assertGreater(lct.installed_at, t1)
        preview = lh.restore_to_date(self.layer, t1, dry_run=True, username='admin')
        self.assertEqual(preview['date'], t1)  # no se lleva a la segunda activación
        gaps = self.warning(preview)
        self.assertEqual(len(gaps), 1)
        self.assertFalse(gaps[0]['approx'])
        self.assertTrue(t1 < gaps[0]['date_from'] < gaps[0]['date_to'] <= t_back)
        result = lh.restore_to_date(self.layer, t1, username='admin')
        self.assertEqual(len(self.warning(result)), 1)
        vals = dict(self.run_sql("SELECT ogc_fid, valor FROM {t}", fetch=True))
        names = dict(self.run_sql("SELECT ogc_fid, nombre FROM {t}", fetch=True))
        self.assertEqual(vals[1], 1)          # el cambio del primer periodo se deshace
        self.assertEqual(names[2], 'dos')     # y el del segundo
        # Lo hecho sin historial no se puede deshacer (de eso avisa el hueco)
        self.assertEqual(vals[2], 20)
        self.assertIn(4, vals)
        self.assertNotIn(3, vals)

    def test_restore_after_reactivation_has_no_gap_warning(self):
        self.disable_and_enable(during=["UPDATE {t} SET valor = 20 WHERE ogc_fid = 2"])
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 30 WHERE ogc_fid = 2")
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(self.warning(result), [])
        self.assertEqual(self.values()[2], 20)

    def test_undo_operation_before_a_gap_warns(self):
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid = 1")
        tx = self.history(self.lct)[-1][5]
        self.disable_and_enable(during=["UPDATE {t} SET valor = 20 WHERE ogc_fid = 2"])
        result = lh.undo_operation(self.layer, tx, username='admin')
        self.assertEqual(len(self.warning(result)), 1)
        self.assertEqual(self.values()[1], 1)
        # Una operación posterior al hueco, no
        self.run_sql("UPDATE {t} SET valor = 40 WHERE ogc_fid = 3")
        tx2 = self.history(self.lct)[-1][5]
        self.assertEqual(self.warning(lh.undo_operation(self.layer, tx2, dry_run=True, username='admin')), [])

    def test_status_lists_the_gaps(self):
        self.disable_and_enable()
        self.disable_and_enable()
        status = lh.untracked_changes(self.layer)
        self.assertEqual(len(status['gaps']), 2)
        self.assertTrue(all(g['date_to'] for g in status['gaps']))
        self.assertFalse(status['triggers_off'])

    def test_disabling_the_trigger_is_a_gap(self):
        ok, _m = lh.set_enabled(self.lct, False)
        self.assertTrue(ok)
        t = self.now()
        self.run_sql("UPDATE {t} SET valor = 20 WHERE ogc_fid = 2")
        open_gaps = self.gaps()
        self.assertEqual(len(open_gaps), 1)
        self.assertIsNone(open_gaps[0]['date_to'])
        # Mientras sigue desactivado no se avisa como hueco (ya se avisa de los triggers)
        self.assertEqual(lh.untracked_changes(self.layer)['gaps'], [])
        ok, _m = lh.set_enabled(self.lct, True)
        self.assertTrue(ok)
        gaps = self.gaps()
        self.assertEqual(len(gaps), 1)
        self.assertIsNotNone(gaps[0]['date_to'])
        self.assertLess(gaps[0]['date_from'], t)
        # Desactivar dos veces no abre dos huecos
        lh.set_enabled(self.lct, False)
        lh.set_enabled(self.lct, False)
        lh.set_enabled(self.lct, True)
        self.assertEqual(len(self.gaps()), 2)

    def test_reinstall_while_active_is_not_a_gap(self):
        ok, msg = lh.install(self.lct)  # p. ej. al actualizar el código del disparador
        self.assertTrue(ok, msg)
        self.assertEqual(self.gaps(), [])

    def test_old_reactivation_without_gap_is_approximate(self):
        # Desactivado antes de que se anotaran los huecos: se quitaron los triggers sin más
        self.run_sql("UPDATE {t} SET valor = 10 WHERE ogc_fid = 1")
        last_change = self.run_sql('SELECT max(changed_at) FROM "%s"."%s"' % (lh.HISTORY_SCHEMA,
                                                                           self.lct.history_table), fetch=True)[0][0]
        con, _t, _s = self.layer.get_db_connection()
        try:
            lh.drop_triggers(con.cursor, self.schema, self.table)
        finally:
            con.close()
        self.lct.is_installed = False
        self.lct.save()
        self.run_sql("UPDATE {t} SET valor = 20 WHERE ogc_fid = 2")
        ok, msg = lh.install(self.lct)
        self.assertTrue(ok, msg)
        gaps = self.gaps()
        self.assertEqual(len(gaps), 1)
        self.assertTrue(gaps[0]['approx'])
        self.assertGreaterEqual(gaps[0]['date_from'], last_change)
        self.assertIsNotNone(gaps[0]['date_to'])

    def test_columns_changed_without_history_are_outside_changes(self):
        t = self.now()
        self.disable_and_enable(during=["ALTER TABLE {t} ADD COLUMN extra text", "UPDATE {t} SET extra = 'e'"])
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertIn('extra', self.columns())  # no la creó gvSIG Online con el historial activo
        self.assertEqual(self.warning(result, 'outside_added')[0]['columns'], ['extra'])
        self.assertEqual(self.values('extra'), {1: 'e', 2: 'e', 3: 'e'})

    def test_backfill_of_layers_reactivated_before_gaps_were_logged(self):
        # Recién activada, sin cambios anteriores: no hay hueco
        self.assertEqual(lh.backfill_gaps(self.lct), 0)
        # Como la capa del ticket: cambios de una activación anterior (hace una hora)
        hist = '"%s"."%s"' % (lh.HISTORY_SCHEMA, self.lct.history_table)
        self.run_sql("UPDATE %s SET changed_at = changed_at - interval '1 hour'" % hist)
        self.run_sql("UPDATE gvsigol_history.columns_log SET changed_at = changed_at - interval '1 hour' "
                     "WHERE hist_table = %s", [self.lct.history_table])
        last = self.run_sql('SELECT max(changed_at) FROM %s' % hist, fetch=True)[0][0]
        self.assertEqual(lh.backfill_gaps(self.lct), 1)
        self.assertEqual(lh.backfill_gaps(self.lct), 0)  # idempotente
        gaps = self.gaps()
        self.assertEqual(len(gaps), 1)
        self.assertTrue(gaps[0]['approx'])
        self.assertEqual(gaps[0]['date_from'], last)
        self.assertEqual(gaps[0]['date_to'], self.lct.installed_at)
        # Y se puede restaurar desde la primera activación, avisando
        self.assertLess(lh.history_since(self.lct), last)
        result = lh.restore_to_date(self.layer, last, dry_run=True, username='admin')
        self.assertEqual(result['date'], last)
        self.assertEqual(len(self.warning(result)), 1)

    def test_backfill_of_installed_but_disabled_layer_opens_a_gap(self):
        ok, _m = lh.set_enabled(self.lct, False)
        self.run_sql("DELETE FROM gvsigol_history.history_gaps WHERE hist_table = %s", [self.lct.history_table])
        self.lct.is_enabled = False
        self.assertEqual(lh.backfill_gaps(self.lct), 1)
        gaps = self.gaps()
        self.assertIsNone(gaps[0]['date_to'])

    def test_purge_removes_old_gaps(self):
        self.disable_and_enable()
        self.run_sql("UPDATE gvsigol_history.history_gaps SET started_at = now() - interval '41 days', "
                     "ended_at = now() - interval '40 days' WHERE hist_table = %s", [self.lct.history_table])
        lh.purge(self.current_lct(), retention_days=30)
        self.assertEqual(self.gaps(), [])


class ResourceHistoryTest(LayerHistoryBase):
    """
    Recursos multimedia (LayerResource): al restaurar o deshacer se quitan los añadidos
    después y se recuperan los quitados, con su fichero.
    """

    now = RestoreTest.now

    def setUp(self):
        super().setUp()
        use_temp_media_root(self)
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (ogc_fid, nombre, valor) VALUES (1, 'uno', 1), (2, 'dos', 2)", user='ana')
        self.addCleanup(self.cleanup_resources)

    def cleanup_resources(self):
        import os
        import shutil
        from django.conf import settings
        from gvsigol_services.models import LayerResource
        lh._local.suppress = True
        try:
            for res in LayerResource.objects.filter(layer=self.layer):
                path = os.path.join(settings.MEDIA_ROOT, res.path)
                res.delete()
                if os.path.isfile(path):
                    os.remove(path)
        finally:
            lh._local.suppress = False
        shutil.rmtree(os.path.join(settings.MEDIA_ROOT, lh.RESOURCE_COPIES_DIR, str(self.layer.id)), ignore_errors=True)
        if self.run_sql("SELECT to_regclass('gvsigol_history.resource_log') IS NOT NULL", fetch=True)[0][0]:
            self.run_sql("DELETE FROM gvsigol_history.resource_log WHERE hist_table = %s", [self.lct.history_table])

    def add_resource(self, feature, title='foto', content=b'imagen', bump=True):
        """Como upload_resources: guarda el fichero, crea el LayerResource y sube la versión."""
        import os
        import tempfile
        from django.conf import settings
        from gvsigol_services import utils as services_utils
        from gvsigol_services.models import LayerResource
        target_dir = services_utils.get_resources_dir(self.layer.id, LayerResource.EXTERNAL_IMAGE)
        fd, path = tempfile.mkstemp(suffix='.jpg', prefix=title + '_', dir=target_dir)
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
        res = LayerResource.objects.create(layer=self.layer, feature=feature, type=LayerResource.EXTERNAL_IMAGE,
                                           path=os.path.relpath(path, settings.MEDIA_ROOT), title=title)
        if bump:
            services_utils.update_feat_version(self.layer, feature)
        return res

    def delete_resource(self, res, bump=True):
        """Como delete_resource de la vista: borra el LayerResource, mueve el fichero y sube la versión."""
        from gvsigol_services import utils as services_utils
        from gvsigol_services.backend_resources import resource_manager
        res.delete()
        resource_manager.delete_resource(res)
        if bump:
            services_utils.update_feat_version(self.layer, res.feature)

    def resources(self, feature=None):
        from gvsigol_services.models import LayerResource
        qs = LayerResource.objects.filter(layer=self.layer)
        if feature is not None:
            qs = qs.filter(feature=feature)
        return list(qs.order_by('id'))

    def content(self, res):
        import os
        from django.conf import settings
        with open(os.path.join(settings.MEDIA_ROOT, res.path), 'rb') as f:
            return f.read()

    def file_exists(self, res):
        import os
        from django.conf import settings
        return os.path.isfile(os.path.join(settings.MEDIA_ROOT, res.path))

    def test_added_resource_is_an_operation(self):
        self.add_resource(1, 'imagen edicion 2')
        total, ops = lh.list_operations(self.layer)
        self.assertEqual(total, 2)  # el alta de los registros y el recurso (subir la versión no cuenta)
        op = ops[0]
        self.assertEqual((op['resources'], op['updated']), (1, 0))
        self.assertEqual(op['label'], 'Recurso multimedia añadido: imagen edicion 2')
        res = lh.operation_resources(self.layer, op['txid'])
        self.assertEqual([(r['action'], r['pk'], r['title']) for r in res], [('add', '1', 'imagen edicion 2')])

    def test_undo_added_resource_removes_it_and_its_file(self):
        res = self.add_resource(1, 'imagen')
        tx = lh.list_operations(self.layer)[1][0]['txid']
        preview = lh.undo_operation(self.layer, tx, dry_run=True, username='admin')
        self.assertEqual((preview['resources_removed'], preview['resources_restored']), (1, 0))
        self.assertEqual(len(self.resources()), 1)  # la vista previa no cambia nada
        result = lh.undo_operation(self.layer, tx, username='admin')
        self.assertEqual(result['resources_removed'], 1)
        self.assertEqual(self.resources(), [])
        self.assertFalse(self.file_exists(res))
        # Deshacer la deshecha lo vuelve a poner, con el mismo contenido
        _total, ops = lh.list_operations(self.layer)
        self.assertEqual(ops[0]['resources'], 1)
        lh.undo_operation(self.layer, ops[0]['txid'], username='admin')
        back = self.resources()
        self.assertEqual(len(back), 1)
        self.assertEqual((back[0].feature, back[0].title, self.content(back[0])), (1, 'imagen', b'imagen'))

    def test_restore_to_date_removes_added_and_recovers_deleted(self):
        old = self.add_resource(2, 'antigua', b'contenido antiguo')
        t = self.now()
        self.add_resource(1, 'nueva')
        self.delete_resource(old)
        self.assertEqual([r.title for r in self.resources()], ['nueva'])
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual((preview['resources_removed'], preview['resources_restored']), (1, 1))
        lh.restore_to_date(self.layer, t, username='admin')
        now = self.resources()
        self.assertEqual([(r.feature, r.title) for r in now], [(2, 'antigua')])
        self.assertEqual(self.content(now[0]), b'contenido antiguo')

    def test_restore_single_feature_only_touches_its_resources(self):
        t = self.now()
        self.add_resource(1, 'uno')
        self.add_resource(2, 'dos')
        lh.restore_to_date(self.layer, t, pks=[1], username='admin')
        self.assertEqual([r.title for r in self.resources()], ['dos'])

    def test_resource_without_version_bump_is_undone_too(self):
        self.add_resource(1, 'suelta', bump=False)
        _total, ops = lh.list_operations(self.layer)
        self.assertEqual((ops[0]['resources'], ops[0]['updated']), (1, 0))
        lh.undo_operation(self.layer, ops[0]['txid'], username='admin')
        self.assertEqual(self.resources(), [])

    def test_resource_added_and_removed_after_the_date_stays_removed(self):
        t = self.now()
        res = self.add_resource(1, 'efimera')
        self.delete_resource(res)
        preview = lh.restore_to_date(self.layer, t, dry_run=True, username='admin')
        self.assertEqual((preview['resources_removed'], preview['resources_restored']), (0, 0))

    def test_missing_copy_is_warned(self):
        import os
        from django.conf import settings
        old = self.add_resource(1, 'perdida')
        t = self.now()
        self.delete_resource(old)
        copy = self.run_sql("SELECT resource->>'copy' FROM gvsigol_history.resource_log WHERE hist_table = %s "
                            "AND action = 'delete'", [self.lct.history_table], fetch=True)[0][0]
        os.remove(os.path.join(settings.MEDIA_ROOT, copy))
        result = lh.restore_to_date(self.layer, t, username='admin')
        w = [w for w in result['warnings'] if w['type'] == 'resources_not_restorable']
        self.assertEqual((w[0]['count'], w[0]['columns']), (1, ['perdida']))
        self.assertEqual(self.resources(), [])

    def test_without_active_history_nothing_is_logged(self):
        lh.set_enabled(self.lct, False)
        self.lct.is_enabled = False
        self.lct.save()
        self.add_resource(1, 'sin historial')
        rows = self.run_sql("SELECT count(*) FROM gvsigol_history.resource_log WHERE hist_table = %s",
                            [self.lct.history_table], fetch=True) \
            if self.run_sql("SELECT to_regclass('gvsigol_history.resource_log') IS NOT NULL", fetch=True)[0][0] else [(0,)]
        self.assertEqual(rows[0][0], 0)

    def test_backfill_of_resources_logged_only_in_feature_versions(self):
        import os
        from django.conf import settings
        from django.contrib.gis.geos import GEOSGeometry
        from django.utils import timezone
        try:
            from gvsigol_plugin_featureapi.models import FeatureVersions
        except ImportError:
            self.skipTest('Sin featureapi')
        t = self.now()
        # Como antes de este cambio: sin anotar en resource_log, solo en FeatureVersions
        lh._local.suppress = True
        try:
            added = self.add_resource(1, 'anadida', bump=False)
            gone = self.add_resource(2, 'quitada', b'vieja', bump=False)
        finally:
            lh._local.suppress = False
        hist_dir = os.path.join(settings.MEDIA_ROOT, 'historic_resources', str(self.layer.id))
        os.makedirs(hist_dir, exist_ok=True)
        copy = os.path.join(hist_dir, 'quitada_hist.jpg')
        with open(copy, 'wb') as f:
            f.write(b'vieja')
        lh._local.suppress = True
        try:
            gone.delete()
        finally:
            lh._local.suppress = False
        geom = GEOSGeometry('POINT(0 0)', srid=4326)
        common = dict(layer=self.layer, wkb_geometry=geom, fields='{}', usr='luis', date=timezone.now())
        FeatureVersions.objects.create(feat_id=1, operation=4, resource=settings.MEDIA_URL + added.path, **common)
        FeatureVersions.objects.create(feat_id=2, operation=5, resource=os.path.relpath(copy, settings.MEDIA_ROOT), **common)
        self.addCleanup(FeatureVersions.objects.filter(layer=self.layer).delete)
        self.assertEqual(lh.backfill_resource_events(self.lct), 2)
        self.assertEqual(lh.backfill_resource_events(self.lct), 0)  # idempotente
        _total, ops = lh.list_operations(self.layer)
        self.assertEqual(sorted(o['label'] for o in ops if o['resources']),
                         ['Recurso multimedia añadido: anadida', 'Recurso multimedia eliminado: quitada_hist.jpg'])
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual((result['resources_removed'], result['resources_restored']), (1, 1))
        now = self.resources()
        self.assertEqual([r.feature for r in now], [2])
        self.assertEqual(self.content(now[0]), b'vieja')

    def test_purge_removes_events_and_copies(self):
        import os
        from django.conf import settings
        res = self.add_resource(1, 'vieja')
        self.delete_resource(res)
        copy = self.run_sql("SELECT resource->>'copy' FROM gvsigol_history.resource_log WHERE hist_table = %s "
                            "AND action = 'delete'", [self.lct.history_table], fetch=True)[0][0]
        self.assertTrue(os.path.isfile(os.path.join(settings.MEDIA_ROOT, copy)))
        self.run_sql("UPDATE gvsigol_history.resource_log SET changed_at = now() - interval '40 days' "
                     "WHERE hist_table = %s", [self.lct.history_table])
        lh.purge(self.lct, retention_days=30)
        self.assertFalse(os.path.isfile(os.path.join(settings.MEDIA_ROOT, copy)))
        rows = self.run_sql("SELECT count(*) FROM gvsigol_history.resource_log WHERE hist_table = %s",
                            [self.lct.history_table], fetch=True)
        self.assertEqual(rows[0][0], 0)


class RestoreIdentityPkTest(LayerHistoryBase):
    """Clave GENERATED ALWAYS AS IDENTITY: hay que reinsertar con OVERRIDING SYSTEM VALUE."""

    def setUp(self):
        self.layer, self.schema, self.table = make_test_layer(
            self, pk_sql='ogc_fid integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY')
        self.trigger = ConnectionTrigger.ensure_history_trigger(self.layer.datastore.connection)

    def test_reinsert_identity_pk(self):
        self.assign()
        self.run_sql("INSERT INTO {t} (nombre) VALUES ('a'), ('b')")
        t = self.run_sql("SELECT now()", fetch=True)[0][0]
        self.run_sql("DELETE FROM {t}")
        result = lh.restore_to_date(self.layer, t, username='admin')
        self.assertEqual(result['inserted'], 2)
        rows = self.run_sql("SELECT ogc_fid, nombre FROM {t} ORDER BY 1", fetch=True)
        self.assertEqual(rows, [(1, 'a'), (2, 'b')])


class RetentionTest(LayerHistoryBase):
    """Retención del histórico (purga), estadísticas, configuración y flag del visor."""

    def setUp(self):
        super().setUp()
        self.lct = self.assign()
        self.run_sql("INSERT INTO {t} (nombre, valor) SELECT 'n', g FROM generate_series(1, 5) g")
        self.run_sql("UPDATE {t} SET valor = valor + 1")
        # Las 5 altas pasan a tener 40 días
        con, _t, _s = self.layer.get_db_connection()
        con.cursor.execute(sqlbuilder.SQL(
            "UPDATE {h} SET changed_at = now() - interval '40 days' WHERE op = 'I'").format(
                h=sqlbuilder.Identifier(lh.HISTORY_SCHEMA, self.lct.history_table)))
        con.close()

    def test_purge_respects_retention(self):
        self.assertEqual(lh.purge(self.lct), 0)                 # sin retención no borra
        self.assertEqual(lh.purge(self.lct, retention_days=60), 0)
        self.assertEqual(lh.purge(self.lct, retention_days=30), 5)
        self.assertEqual([r[1] for r in self.history(self.lct)], ['U'] * 5)

    def test_purge_all_and_celery_task(self):
        self.lct.retention_days = 30
        self.lct.save()
        from gvsigol_services.tasks import purge_layer_history
        result = purge_layer_history.apply().get()
        self.assertEqual(result.get(self.layer.id), 5)

    def test_stats(self):
        stats = lh.history_stats(self.lct)
        self.assertEqual(stats['rows'], 10)
        self.assertGreater(stats['size'], 0)
        self.assertIsNotNone(stats['oldest'])

    def test_history_config_view(self):
        admin = User.objects.filter(is_superuser=True, is_active=True).first()
        client = Client()
        client.force_login(admin)
        url = '/gvsigonline/services/api/layer_trigger/history_config/'
        r = client.post(url, {'id': self.lct.id, 'retention_days': '0'})
        self.assertEqual(r.status_code, 400)
        r = client.post(url, {'id': self.lct.id, 'retention_days': '30', 'purge': 'true'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['purged'], r.json()['rows']), (5, 5))
        self.lct.refresh_from_db()
        self.assertEqual(self.lct.retention_days, 30)
        r = client.post(url, {'id': self.lct.id, 'retention_days': ''})
        self.assertIsNone(r.json()['retention_days'])
        r = client.get('/gvsigonline/services/layer_config/%d/' % self.layer.id)
        self.assertIn('history-retention-%d' % self.lct.id, r.content.decode())

    def test_viewer_flag(self):
        try:
            from gvsigol_plugin_projectapi.infoserializer import LayerSerializer
        except ImportError:
            raise unittest.SkipTest('Sin projectapi')
        self.assertTrue(LayerSerializer().get_has_history(self.layer))
        self.lct.disable()
        self.lct.is_enabled = False
        self.lct.save()
        self.assertFalse(LayerSerializer().get_has_history(self.layer))
