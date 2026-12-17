# -*- coding: utf-8 -*-
"""
Plantilla «Datos en tiempo real» (etl_templates), protección de URLs (etl_security) y sus vistas.

Sin red ni BD, salvo TemplateIntegrationTest, que crea tablas y un proceso de verdad. Se activa con:
    GEOETL_INTEGRATION=1 GEOETL_TEMPLATE_DATASTORE=<almacén PostGIS> GEOETL_TEMPLATE_USER=<usuario staff>
y lo borra todo al terminar (tablas zzit_tpl_*, proceso zzit_tpl).
"""
import json
import os
import socket
import unittest
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory, SimpleTestCase

from gvsigol_plugin_geoetl import etl_json, etl_security, etl_templates, views_templates

GEOJSON = {
    'type': 'FeatureCollection',
    'features': [
        {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.37, 39.47]},
         'properties': {'number': 1, 'address': 'Colón', 'available': 5, 'ogc_fid': 9}},
        {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.38, 39.48]},
         'properties': {'number': 2, 'address': 'Xàtiva', 'available': None, 'ogc_fid': 9}},
    ],
}
ARCGIS = {
    'fields': [{'name': 'id'}], 'spatialReference': {'wkid': 25830},
    'features': [{'attributes': {'id': 1}, 'geometry': {'x': 725000, 'y': 4370000}}],
}


REAL_GETADDRINFO = socket.getaddrinfo


def public_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]


class CanvasTest(SimpleTestCase):

    def setUp(self):
        self.canvas = etl_templates.realtime_canvas('https://example.com/q', 'conexion', 'esquema',
                                                    ['number', 'address'], 'number', 'b_actual', 'b_historico', 30)
        self.nodes = {n['type'] + ':' + n['name']: n for n in self.canvas if n['type'] != 'draw2d.Connection'}
        self.links = [c for c in self.canvas if c['type'] == 'draw2d.Connection']

    def params(self, key):
        return self.nodes[key]['entities'][0]['parameters'][0]

    def test_nodes_and_parameters(self):
        self.assertEqual(len(self.nodes), 5)
        self.assertEqual(len(self.links), 4)
        self.assertEqual(self.params('input_Json:Fuente'),
                         {'api-rest': 'true', 'url': 'https://example.com/q', 'json-file': '', 'geometry': True})
        self.assertEqual(self.params('trans_KeepAttr:Mantener campos')['attr'], ['number', 'address'])
        current = self.params('output_Postgis:Actual: b_actual')
        self.assertEqual((current['operation'], current['match'], current['tablename']), ('UPSERT', 'number', 'b_actual'))
        history = self.params('output_Postgis:Histórico: b_historico')
        self.assertEqual((history['operation'], history['renumber'], history['retention-days'],
                          history['retention-field']), ('APPEND', True, '30', 'fecha_lectura'))

    def test_outputs_keep_schema_and_table_options(self):
        # Sin las listas get_*, el editor abre el diálogo con el esquema y la tabla vacíos
        for key, table in (('output_Postgis:Actual: b_actual', 'b_actual'),
                           ('output_Postgis:Histórico: b_historico', 'b_historico')):
            params = self.params(key)
            self.assertEqual(params['get_schema-name-option'], ['esquema'])
            self.assertEqual(params['get_tablename'], [table])

    def test_date_node_feeds_both_outputs(self):
        date_id = self.nodes['trans_CurrentDate:Fecha de lectura']['id']
        targets = {c['target']['node'] for c in self.links if c['source']['node'] == date_id}
        self.assertEqual(targets, {self.nodes['output_Postgis:Actual: b_actual']['id'],
                                   self.nodes['output_Postgis:Histórico: b_historico']['id']})

    def test_canvas_is_serializable(self):
        self.assertEqual(json.loads(json.dumps(self.canvas)), self.canvas)


class HelpersTest(SimpleTestCase):

    def test_column_types_match_to_sql(self):
        for dtype, kind in (('Int64', 'bigint'), ('int64', 'bigint'), ('float64', 'double precision'),
                            ('bool', 'boolean'), ('datetime64[ns]', 'timestamp'), ('object', 'text')):
            self.assertEqual(etl_templates._column_type(dtype), kind, dtype)

    def test_geometry_kind(self):
        self.assertEqual(etl_templates._geometry_kind(['POINT (1 2)', None, 'POINT (3 4)']), 'POINT')
        self.assertIsNone(etl_templates._geometry_kind([None]))
        with self.assertRaisesRegex(etl_templates.TemplateError, 'mezcla'):
            etl_templates._geometry_kind(['POINT (1 2)', 'MULTIPOINT ((1 2))'])

    def test_identifiers(self):
        self.assertEqual(etl_templates._check_identifier(' valenbisi_actual ', 'Tabla'), 'valenbisi_actual')
        for bad in ('', 'Valenbisi', '1tabla', 'a-b', 'a b', 'x' * 64, 'a;drop'):
            with self.assertRaises(etl_templates.TemplateError, msg=bad):
                etl_templates._check_identifier(bad, 'Tabla')


class UrlSafetyTest(SimpleTestCase):

    def test_only_http(self):
        for url in ('file:///etc/passwd', 'ftp://example.com/x', 'gopher://x', '', 'example.com'):
            with self.assertRaisesRegex(etl_security.UnsafeUrl, 'http', msg=url):
                etl_security.check_public_url(url)

    def test_internal_addresses_are_rejected(self):
        for url in ('http://localhost/x', 'http://127.0.0.1:8000/', 'http://10.0.0.5/', 'http://192.168.1.1/',
                    'http://172.16.0.2/', 'http://169.254.169.254/latest/meta-data/', 'http://[::1]/',
                    'http://gvsigol-back:8000/'):
            with self.assertRaises(etl_security.UnsafeUrl, msg=url):
                etl_security.check_public_url(url)

    def test_public_address_is_accepted(self):
        with mock.patch.object(etl_security.socket, 'getaddrinfo', side_effect=public_dns):
            self.assertEqual(etl_security.check_public_url('https://example.com/q').hostname, 'example.com')

    def test_redirect_to_internal_address_is_rejected(self):
        redirect = mock.Mock(status_code=302, headers={'Location': 'http://127.0.0.1/admin'})
        with mock.patch.object(etl_security.socket, 'getaddrinfo', side_effect=lambda h, *a, **k: (
                public_dns() if h == 'example.com' else REAL_GETADDRINFO(h, *a, **k))), \
                mock.patch('requests.get', return_value=redirect):
            with self.assertRaisesRegex(etl_security.UnsafeUrl, 'red interna'):
                etl_security.fetch_public_url('https://example.com/q')

    def test_size_limit(self):
        big = mock.Mock(status_code=200, encoding='utf-8')
        big.iter_content.return_value = [b'x' * 1024] * 3
        with mock.patch.object(etl_security.socket, 'getaddrinfo', side_effect=public_dns), \
                mock.patch('requests.get', return_value=big):
            with self.assertRaisesRegex(etl_security.UnsafeUrl, 'tamaño'):
                etl_security.fetch_public_url('https://example.com/q', max_bytes=2048)


def probe_with(payload):
    with mock.patch.object(etl_templates, 'fetch_public_url', return_value=json.dumps(payload)):
        return etl_templates.probe_source('https://example.com/q')


class ProbeTest(SimpleTestCase):

    def test_geojson(self):
        result = probe_with(GEOJSON)
        self.assertEqual((result['format'], result['count'], result['geometry'], result['srid']),
                         ('geojson', 2, 'POINT', 4326))
        fields = {f['name']: f for f in result['fields']}
        self.assertEqual(fields['number']['type'], 'bigint')
        self.assertTrue(fields['ogc_fid']['reserved'])
        self.assertEqual(result['id_candidates'], ['number', 'address'])   # available tiene nulos
        self.assertEqual(result['extent'], [-0.38, 39.47, -0.37, 39.48])
        self.assertEqual(len(result['rows']), 2)

    def test_arcgis(self):
        result = probe_with(ARCGIS)
        self.assertEqual((result['format'], result['srid'], result['geometry']), ('arcgis', 25830, 'POINT'))

    def test_nullable_columns_with_empty_values(self):
        # Columnas enteras con vacíos llegan como pd.NA («v == v» fallaba: «boolean value of NA is ambiguous»)
        import pandas as pd
        df = pd.DataFrame({'gid': pd.array([1, 2], dtype='Int64'), 'estado': pd.array([pd.NA, 3], dtype='Int64'),
                           'vacio': pd.array([pd.NA, pd.NA], dtype='Int64'),
                           etl_json.GEOMETRY_WKT: ['POINT (1 2)', None]})
        df.attrs['srid'] = 4326
        with mock.patch.object(etl_templates, 'read_source', return_value=(df, 'geojson')):
            result = etl_templates.probe_source('https://example.com/q')
        fields = {f['name']: f for f in result['fields']}
        self.assertEqual((fields['estado']['sample'], fields['vacio']['sample']), ('3', None))
        self.assertEqual(result['id_candidates'], ['gid'])
        self.assertEqual(result['without_geometry'], 1)

    def test_plain_json_has_no_geometry(self):
        with self.assertRaisesRegex(etl_templates.TemplateError, 'no trae geometría'):
            probe_with([{'a': 1}])

    def test_unsafe_url_message(self):
        with mock.patch.object(etl_templates, 'fetch_public_url', side_effect=etl_security.UnsafeUrl('red interna')):
            with self.assertRaisesRegex(etl_templates.TemplateError, 'red interna'):
                etl_templates.probe_source('http://10.0.0.1/')


class ViewsTest(SimpleTestCase):

    def request(self, data, staff=True):
        request = RequestFactory().post('/x/', data=json.dumps(data), content_type='application/json')
        request.user = SimpleNamespace(is_authenticated=True, is_staff=staff, is_superuser=False, username='u')
        return request

    def test_probe_ok_and_error(self):
        with mock.patch.object(etl_templates, 'probe_source', return_value={'count': 2}):
            response = views_templates.etl_template_realtime_probe(self.request({'url': 'https://x'}))
        self.assertEqual((response.status_code, json.loads(response.content)), (200, {'count': 2, 'ok': True}))
        with mock.patch.object(etl_templates, 'probe_source', side_effect=etl_templates.TemplateError('mal')):
            response = views_templates.etl_template_realtime_probe(self.request({'url': 'https://x'}))
        self.assertEqual((response.status_code, json.loads(response.content)['error']), (400, 'mal'))

    def test_probe_requires_url(self):
        response = views_templates.etl_template_realtime_probe(self.request({}))
        self.assertEqual(response.status_code, 400)

    def test_create_passes_user_and_params(self):
        with mock.patch.object(etl_templates, 'create_realtime_process', return_value={'workspace_id': 7}) as create:
            response = views_templates.etl_template_realtime_create(self.request({'name': 'p'}))
        self.assertEqual(json.loads(response.content), {'workspace_id': 7, 'ok': True})
        self.assertEqual(create.call_args[0][1], {'name': 'p'})

    def test_get_is_not_allowed(self):
        request = RequestFactory().get('/x/')
        request.user = SimpleNamespace(is_authenticated=True, is_staff=True, is_superuser=False, username='u')
        self.assertEqual(views_templates.etl_template_realtime_probe(request).status_code, 405)


def sensor_frame():
    """DataFrame como el de etl_sensors: atributos, fecha de observación y la columna WKT."""
    import pandas as pd
    df = pd.DataFrame({'thing_id': [1, 2], 'nombre': ['A', 'B'], 'no2': [41.0, 28.0],
                       'fecha_observacion': pd.to_datetime(['2026-12-10 12:00', '2026-12-10 12:05'])})
    df[etl_json.GEOMETRY_WKT] = ['POINT (-0.37 39.47)', None]
    df.attrs.update(srid=4326, truncated=True)
    return df


class SensorSourceTest(SimpleTestCase):
    """Tipo de fuente de sensores en la plantilla: parámetros, lectura, lienzo y permisos de la conexión."""

    def test_source_spec(self):
        self.assertEqual(etl_templates.source_spec({'url': 'https://x'}), ('json', None))
        kind, dicc = etl_templates.source_spec({
            'url': ' https://sta.example/v1.1 ', 'source': 'sensorthings',
            'source_params': {'api': ' conn ', 'sta-filter': "name eq 'A'", 'otra': 'fuera', 'url': 'https://otra'}})
        self.assertEqual(kind, 'sensorthings')
        self.assertEqual(dicc, {'api': 'conn', 'sta-filter': "name eq 'A'", 'url': 'https://sta.example/v1.1',
                                'max-items': ''})
        for bad in ({'source': 'mqtt'}, {'source': 'fiware', 'source_params': 'x'}):
            with self.assertRaises(etl_templates.TemplateError, msg=bad):
                etl_templates.source_spec(bad)

    def test_probe_sensors(self):
        with mock.patch.object(etl_templates.etl_sensor_nodes, 'read_node', return_value=sensor_frame()) as read:
            result = etl_templates.probe_source('https://sta.example/v1.1', 'sensorthings',
                                                {'api': '', 'sta-filter': ''})
        self.assertEqual(read.call_args[0][0], 'input_SensorThings')
        self.assertEqual(read.call_args[0][1]['url'], 'https://sta.example/v1.1')
        self.assertEqual((result['format'], result['count'], result['geometry'], result['srid']),
                         ('sensorthings', 2, 'POINT', 4326))
        self.assertEqual((result['without_geometry'], result['truncated']), (1, True))
        types = {f['name']: f['type'] for f in result['fields']}
        self.assertEqual(types['fecha_observacion'], 'timestamp')
        self.assertIn('thing_id', result['id_candidates'])

    def test_probe_sensor_errors_are_shown(self):
        from gvsigol_plugin_geoetl import etl_sensors
        with mock.patch.object(etl_templates.etl_sensor_nodes, 'read_node',
                               side_effect=etl_sensors.SensorSourceError('Credenciales no válidas')):
            with self.assertRaisesRegex(etl_templates.TemplateError, 'Credenciales'):
                etl_templates.probe_source('https://x', 'sentilo', {'api': 'c'})
        empty = sensor_frame()
        empty[etl_json.GEOMETRY_WKT] = None
        with mock.patch.object(etl_templates.etl_sensor_nodes, 'read_node', return_value=empty):
            with self.assertRaisesRegex(etl_templates.TemplateError, 'ubicación'):
                etl_templates.probe_source('https://x', 'fiware', {})

    def test_canvas_with_sensor_node(self):
        dicc = {'api': 'conn', 'entity-type': 'AirQualityObserved', 'url': 'https://b', 'max-items': ''}
        canvas = etl_templates.realtime_canvas('https://broker.example', 'conexion', 'esquema', ['id', 'no2'], 'id',
                                               'a_actual', 'a_historico', 7, 'fiware', dicc)
        source = canvas[0]
        self.assertEqual((source['type'], source['name']), ('input_Fiware', 'FIWARE (NGSI)'))
        params = source['entities'][0]['parameters'][0]
        self.assertEqual(params['url'], 'https://broker.example')
        self.assertEqual((params['api'], params['entity-type']), ('conn', 'AirQualityObserved'))
        self.assertEqual([p['name'][:6] for p in source['ports']], ['output'])
        self.assertEqual(sum(1 for n in canvas if n['type'] == 'draw2d.Connection'), 4)

    def request(self, data):
        request = RequestFactory().post('/x/', data=json.dumps(data), content_type='application/json')
        request.user = SimpleNamespace(is_authenticated=True, is_staff=True, is_superuser=False, username='u')
        return request

    def allowed(self, names):
        qs = mock.Mock()
        qs.filter.side_effect = lambda name: mock.Mock(exists=lambda: name in names)
        return mock.patch('gvsigol_plugin_geoetl.views.get_etl_connections', return_value=qs)

    def test_views_check_the_connection(self):
        payload = {'url': 'https://s', 'source': 'sentilo', 'source_params': {'api': 'ajena', 'provider': 'p'}}
        with self.allowed({'mia'}), mock.patch.object(etl_templates, 'probe_source') as probe,                 mock.patch.object(etl_templates, 'create_realtime_process') as create:
            self.assertEqual(views_templates.etl_template_realtime_probe(self.request(payload)).status_code, 403)
            self.assertEqual(views_templates.etl_template_realtime_create(self.request(payload)).status_code, 403)
        probe.assert_not_called()
        create.assert_not_called()

    def test_views_pass_the_source(self):
        payload = {'url': 'https://s', 'source': 'sentilo', 'source_params': {'api': 'mia', 'provider': 'p'}}
        with self.allowed({'mia'}), mock.patch.object(etl_templates, 'probe_source', return_value={'count': 1}) as probe:
            response = views_templates.etl_template_realtime_probe(self.request(payload))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(probe.call_args[0][:2], ('https://s', 'sentilo'))
        self.assertEqual(probe.call_args[0][2]['provider'], 'p')


DATASTORE = os.environ.get('GEOETL_TEMPLATE_DATASTORE')
USER = os.environ.get('GEOETL_TEMPLATE_USER')


class RealtimeStreamHookTest(SimpleTestCase):
    """Alta del flujo en gvsigol_plugin_realtime: solo si está instalado y sin romper la creación."""

    USER = SimpleNamespace(username='ana')

    def call(self, interval=5):
        return etl_templates.register_realtime_stream(self.USER, 'actual', 'historico', 'number', 'Bicis', 7,
                                                      interval)

    def test_without_the_plugin_nothing_happens(self):
        with mock.patch('django.apps.apps.is_installed', return_value=False):
            self.assertIsNone(self.call())

    @unittest.skipUnless(__import__('django.apps').apps.apps.is_installed('gvsigol_plugin_realtime'),
                         'gvsigol_plugin_realtime no está instalado')
    def test_registers_the_stream(self):
        stream = mock.Mock(pk=3, created_by='')
        with mock.patch('gvsigol_plugin_realtime.services.register_stream', return_value=stream) as register:
            self.assertEqual(self.call(interval=15), 3)
        register.assert_called_once_with('actual', 'historico', 'number', 'fecha_lectura', 15, name='Bicis',
                                         etl_workspace_id=7, user=None)
        self.assertEqual(stream.created_by, 'ana')

    def test_expected_interval_is_validated_before_creating_anything(self):
        params = {'name': 'x', 'table_current': 'a', 'table_history': 'b'}
        with mock.patch('gvsigol_plugin_geoetl.views.name_user_exists', return_value=False), \
                mock.patch.object(etl_templates, 'read_source') as read_source:
            for bad in ('0', '1441', 'cinco'):
                with self.assertRaisesRegex(etl_templates.TemplateError, 'minutos entre lecturas'):
                    etl_templates.create_realtime_process(self.USER, dict(params, expected_interval=bad))
            read_source.assert_not_called()

    @unittest.skipUnless(__import__('django.apps').apps.apps.is_installed('gvsigol_plugin_realtime'),
                         'gvsigol_plugin_realtime no está instalado')
    def test_failure_does_not_break_the_process(self):
        with mock.patch('gvsigol_plugin_realtime.services.register_stream', side_effect=RuntimeError('x')), \
                self.assertLogs('gvsigol', 'ERROR'):
            self.assertIsNone(self.call())


@unittest.skipUnless(os.environ.get('GEOETL_INTEGRATION') and DATASTORE and USER,
                     'Define GEOETL_INTEGRATION, GEOETL_TEMPLATE_DATASTORE y GEOETL_TEMPLATE_USER')
class TemplateIntegrationTest(SimpleTestCase):
    databases = {'default'}
    NAME = 'zzit_tpl'
    TABLES = ('zzit_tpl_actual', 'zzit_tpl_historico')

    def setUp(self):
        from django.contrib.auth.models import User
        from gvsigol_services.models import Datastore
        self.user = User.objects.get(username=USER)
        self.datastore = Datastore.objects.get(name=DATASTORE)
        self.schema = self.datastore.get_schema_name()
        self.addCleanup(self.cleanup)
        self.cleanup()

    def cleanup(self):
        from gvsigol_plugin_geoetl.models import ETLstatus, ETLworkspaces
        for ws in ETLworkspaces.objects.filter(name=self.NAME, username=USER):
            ETLstatus.objects.filter(id_ws=ws.id).delete()
            ws.delete()
        con = etl_templates._target_connection(self.datastore)
        try:
            with con, con.cursor() as cur:
                for t in self.TABLES:
                    cur.execute('DROP TABLE IF EXISTS "%s"."%s"' % (self.schema, t))
        finally:
            con.close()

    def params(self, **extra):
        params = {'name': self.NAME, 'url': 'https://example.com/q', 'id_field': 'number',
                  'fields': ['number', 'address', 'available'], 'datastore': self.datastore.id,
                  'table_current': self.TABLES[0], 'table_history': self.TABLES[1], 'retention_days': 30,
                  'publish': False}
        params.update(extra)
        return params

    def count(self, table):
        con = etl_templates._target_connection(self.datastore)
        try:
            with con, con.cursor() as cur:
                cur.execute('SELECT count(*), count(wkb_geometry), count(fecha_lectura) FROM "%s"."%s"' % (self.schema, table))
                return cur.fetchone()
        finally:
            con.close()

    def test_create_then_run_the_generated_process_twice(self):
        from gvsigol_plugin_geoetl import views  # noqa: F401  (views antes que tasks: import circular)
        from gvsigol_plugin_geoetl import etl_json, tasks
        from gvsigol_plugin_geoetl.models import ETLstatus, ETLworkspaces
        with mock.patch.object(etl_templates, 'fetch_public_url', return_value=json.dumps(GEOJSON)):
            result = etl_templates.create_realtime_process(self.user, self.params())
        self.assertEqual(result['rows'], 2)
        self.assertEqual(self.count(self.TABLES[0]), (2, 2, 2))
        self.assertEqual(self.count(self.TABLES[1]), (2, 2, 2))
        ws = ETLworkspaces.objects.get(id=result['workspace_id'])
        response = mock.Mock(content=json.dumps(GEOJSON).encode('utf-8'), encoding='utf-8')
        response.raise_for_status = lambda: None
        for _ in range(2):
            with mock.patch.object(etl_json.requests, 'get', return_value=response):
                tasks._run_canvas_background_impl({'jsonCanvas': json.loads(ws.workspace), 'id_ws': ws.id,
                                                   'username': USER, 'parameters': None, 'concat': False})
            self.assertEqual(ETLstatus.objects.get(id_ws=ws.id).status, 'Success')
        self.assertEqual(self.count(self.TABLES[0]), (2, 2, 2))     # actual: una fila por elemento
        self.assertEqual(self.count(self.TABLES[1]), (6, 6, 6))     # histórico: 1.ª lectura + 2 ejecuciones

    def test_rows_without_geometry_and_updated_values(self):
        """Un tramo sin geometría está en la 1.ª lectura igual que en las siguientes; «actual» se actualiza."""
        from gvsigol_plugin_geoetl import views  # noqa: F401  (views antes que tasks: import circular)
        from gvsigol_plugin_geoetl import etl_json, tasks
        from gvsigol_plugin_geoetl.models import ETLstatus, ETLworkspaces
        source = json.loads(json.dumps(GEOJSON))
        source['features'].append({'type': 'Feature', 'geometry': None,
                                   'properties': {'number': 3, 'address': 'Sin sitio', 'available': 1}})
        with mock.patch.object(etl_templates, 'fetch_public_url', return_value=json.dumps(source)):
            result = etl_templates.create_realtime_process(self.user, self.params())
        self.assertEqual(result['rows'], 3)
        self.assertEqual(self.count(self.TABLES[0]), (3, 2, 3))
        self.assertEqual(self.count(self.TABLES[1]), (3, 2, 3))
        source['features'][0]['properties']['available'] = 0
        ws = ETLworkspaces.objects.get(id=result['workspace_id'])
        response = mock.Mock(content=json.dumps(source).encode('utf-8'), encoding='utf-8')
        response.raise_for_status = lambda: None
        with mock.patch.object(etl_json.requests, 'get', return_value=response):
            tasks._run_canvas_background_impl({'jsonCanvas': json.loads(ws.workspace), 'id_ws': ws.id,
                                               'username': USER, 'parameters': None, 'concat': False})
        self.assertEqual(ETLstatus.objects.get(id_ws=ws.id).status, 'Success')
        self.assertEqual(self.count(self.TABLES[0]), (3, 2, 3))
        self.assertEqual(self.count(self.TABLES[1]), (6, 4, 6))
        con = etl_templates._target_connection(self.datastore)
        try:
            with con, con.cursor() as cur:
                cur.execute('SELECT available, fecha_lectura > (SELECT min(fecha_lectura) FROM "%s"."%s") '
                            'FROM "%s"."%s" WHERE number = 1' % (self.schema, self.TABLES[1], self.schema, self.TABLES[0]))
                self.assertEqual(cur.fetchone(), (0, True))            # el valor y la hora de la última lectura
        finally:
            con.close()

    def test_failure_rolls_everything_back(self):
        from gvsigol_plugin_geoetl.models import ETLworkspaces
        with mock.patch.object(etl_templates, 'fetch_public_url', return_value=json.dumps(GEOJSON)), \
                mock.patch.object(ETLworkspaces, 'save', side_effect=RuntimeError('fallo provocado')):
            with self.assertRaisesRegex(etl_templates.TemplateError, 'fallo provocado'):
                etl_templates.create_realtime_process(self.user, self.params())
        con = etl_templates._target_connection(self.datastore)
        try:
            with con, con.cursor() as cur:
                for t in self.TABLES:
                    self.assertFalse(etl_templates._table_exists(cur, self.schema, t))
        finally:
            con.close()
        self.assertFalse(ETLworkspaces.objects.filter(name=self.NAME, username=USER).exists())

    def test_existing_table_is_not_touched(self):
        con = etl_templates._target_connection(self.datastore)
        try:
            with con, con.cursor() as cur:
                cur.execute('CREATE TABLE "%s"."%s" (x integer)' % (self.schema, self.TABLES[1]))
        finally:
            con.close()
        with mock.patch.object(etl_templates, 'fetch_public_url', return_value=json.dumps(GEOJSON)):
            with self.assertRaisesRegex(etl_templates.TemplateError, 'Ya existe la tabla'):
                etl_templates.create_realtime_process(self.user, self.params())
        con = etl_templates._target_connection(self.datastore)
        try:
            with con, con.cursor() as cur:
                cur.execute('SELECT count(*) FROM information_schema.columns WHERE table_schema=%s AND table_name=%s',
                            [self.schema, self.TABLES[1]])
                self.assertEqual(cur.fetchone()[0], 1)              # la tabla de antes, intacta
                self.assertFalse(etl_templates._table_exists(cur, self.schema, self.TABLES[0]))
        finally:
            con.close()

    def test_reserved_field_is_rejected(self):
        with mock.patch.object(etl_templates, 'fetch_public_url', return_value=json.dumps(GEOJSON)):
            with self.assertRaisesRegex(etl_templates.TemplateError, 'ogc_fid'):
                etl_templates.create_realtime_process(self.user, self.params(fields=['number', 'ogc_fid']))
