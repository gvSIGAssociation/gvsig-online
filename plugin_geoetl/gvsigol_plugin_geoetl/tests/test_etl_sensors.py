# -*- coding: utf-8 -*-
"""
Lectores de sensores (etl_sensors) y descarga segura con credenciales (etl_security), sin red.

Las respuestas son copias recortadas de servicios reales (SensorThings de iot.hamburg.de, 10/12/2026) o de
los ejemplos de la documentación oficial (Orion NGSI v2, NGSI-LD y Sentilo).
"""
import json
import socket
from datetime import datetime
from unittest import mock

from django.test import SimpleTestCase

from gvsigol_plugin_geoetl import etl_json, etl_security, etl_sensors

WKT = etl_json.GEOMETRY_WKT


def public_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]


class FakeSource:
    """Sustituye fetch_public_url: responde según el inicio de la URL y guarda las peticiones."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, headers=None, secret_headers=None, **kwargs):
        self.calls.append({'url': url, 'headers': headers or {}, 'secret': secret_headers or {}})
        for prefix, payload in self.routes:
            if url.startswith(prefix):
                if isinstance(payload, Exception):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return json.dumps(payload)
        raise AssertionError('URL no prevista: %s' % url)


def http_error(status, body=None):
    import requests
    response = mock.Mock(status_code=status)
    response.json.return_value = body or {}
    return requests.HTTPError('%s Error' % status, response=response)


# ------------------------------------------------------------------ respuestas grabadas
STA_PAGE_1 = {
    '@iot.nextLink': 'https://iot.hamburg.de/v1.1/Things?$top=2&$skip=2',
    'value': [
        {'@iot.id': 3, 'name': 'StadtRad-Station 4afa5a3f',
         'Locations': [{'location': {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [10.0199, 53.5572]}}}],
         'Datastreams': [{'@iot.id': 25642, 'name': 'Fahrräder an StadtRad-Station 4afa5a3f',
                          'unitOfMeasurement': {'name': None, 'symbol': None, 'definition': None},
                          'ObservedProperty': {'name': 'Anzahl verfügbarer Fahrräder'},
                          'Observations': [{'result': 4, 'phenomenonTime': '2026-12-10T12:50:01.599587Z'}]}]},
        {'@iot.id': 4, 'name': 'StadtRad-Station e65bb29e',
         'Locations': [{'location': {'type': 'Point', 'coordinates': [9.954934, 53.549501]}}],
         'Datastreams': [{'@iot.id': 25813, 'name': 'Fahrräder an StadtRad-Station e65bb29e',
                          'unitOfMeasurement': {'symbol': None},
                          'ObservedProperty': {'name': 'Anzahl verfügbarer Fahrräder'},
                          'Observations': [{'result': 7, 'phenomenonTime': '2026-12-10T12:20:00Z'}]}]},
    ],
}
STA_PAGE_2 = {
    'value': [
        {'@iot.id': 9, 'name': 'Luftmessnetz 17SM',
         'Locations': [],
         'Datastreams': [
             {'@iot.id': 1, 'name': 'NO2 17SM', 'unitOfMeasurement': {'symbol': 'µg/m³'},
              'ObservedProperty': {'name': 'NO2'},
              'Observations': [{'result': 41.5,
                                'phenomenonTime': '2026-12-10T12:00:00+01:00/2026-12-10T13:00:00+01:00'}]},
             {'@iot.id': 2, 'name': 'NO2 17SM (2)', 'unitOfMeasurement': {'symbol': 'µg/m³'},
              'ObservedProperty': {'name': 'NO2'}, 'Observations': []}]},
    ],
}

NGSI_V2 = [
    {'id': 'urn:ngsi:AirQualityObserved:A01', 'type': 'AirQualityObserved', 'NO2': 41,
     'dateObserved': '2026-12-10T12:00:00.000Z', 'address': {'streetAddress': 'Avda. Francia'},
     'location': {'type': 'Point', 'coordinates': [-0.3428, 39.4578]}},
    {'id': 'urn:ngsi:AirQualityObserved:A02', 'type': 'AirQualityObserved', 'NO2': 28,
     'dateObserved': '2026-12-10T12:00:00.000Z', 'location': '39.4699, -0.3763'},
]
NGSI_LD = [
    {'id': 'urn:ngsi-ld:TemperatureSensor:001', 'type': 'TemperatureSensor', 'temperature': 25,
     'location': {'type': 'Point', 'coordinates': [-3.68666, 40.48108]}},
]
NGSI_LD_NORMALIZED = [
    {'id': 'urn:ngsi-ld:TemperatureSensor:002', 'type': 'TemperatureSensor',
     'temperature': {'type': 'Property', 'value': 21.7, 'observedAt': '2026-01-01T10:00:00Z'},
     'controlledAsset': {'type': 'Relationship', 'object': 'urn:ngsi-ld:Building:barn002'},
     'location': {'type': 'GeoProperty', 'value': {'type': 'Point', 'coordinates': [-3.7, 40.4]}}},
]

# Connecta (DIVAL, pasarela WSO2 con NGSI v2 en …/apidata/ngsi/v4/entities, 11/12/2026): un sensor por
# entidad, agrupados por «component»; ubicación {lat, lng} y fecha en «timestamp». Recortado.
def _connecta(sensor, magnitude, value, when, component='AirQualityObservedCUACTMC02', lat=39.15968, lng=-0.259723):
    entity = {'id': 'AirQualityObserved%s' % sensor, 'type': 'AirQualityObserved', magnitude: value,
              'description': magnitude, 'uom': 'ug/m3', 'timestamp': when, 'manufacturer': 'cellnextelecom',
              'council_data': {'municipality': 'cullera'}, 'location': {'lat': lat, 'lng': lng}}
    if component:
        entity['component'] = component
    return entity


CONNECTA = [
    _connecta('CUACTMC02S05', 'PM1_0', 2.51, '2024-04-04T08:22:02.000Z'),
    _connecta('CUACTMC02S01', 'NO2', 23, '2025-12-28T13:52:02.000Z'),
    _connecta('CUACTMC02S04', 'PM10', 5.5, '2025-12-28T13:52:03.000Z'),
    _connecta('CUACTMC03S01', 'NO2', 222, '2026-12-11T09:30:46.000Z', 'AirQualityObservedCUACTMC03', 39.163997, -0.25844),
    _connecta('CUACTMC03S02', 'O3', 172.1, '2026-12-11T09:30:46.000Z', 'AirQualityObservedCUACTMC03', 39.163997, -0.25844),
    _connecta('CUACTMC03S05', 'PM1_0', 12.2, '2024-01-23T18:01:38.000Z', None, 39.172757, -0.260127),
]

SENTILO_CATALOG = {'providers': [
    {'provider': 'otro', 'permission': 'READ', 'sensors': [
        {'sensor': 'X1', 'dataType': 'NUMBER', 'type': 'noise', 'component': 'c', 'componentType': 'generic',
         'location': '41.0 2.0'}]},
    {'provider': 'ruido', 'permission': 'READ', 'sensors': [
        {'sensor': 'MAR_01_SN001', 'dataType': 'NUMBER', 'type': 'noise', 'unit': 'dBA', 'state': 'online',
         'component': 'estacion_1', 'componentType': 'sonometro', 'location': '41.39479 2.148768'},
        {'sensor': 'MAR_01_TMP001', 'dataType': 'NUMBER', 'type': 'temperature', 'unit': 'ºC',
         'component': 'estacion_1', 'componentType': 'sonometro', 'location': '41.39479 2.148768'},
        {'sensor': 'BUS_01_SPEED', 'dataType': 'NUMBER', 'type': 'speed', 'unit': 'km/h',
         'component': 'bus_01', 'componentType': 'vehiculo'},
        {'sensor': 'MAR_02_STATE', 'dataType': 'TEXT', 'type': 'status', 'component': 'estacion_2',
         'componentType': 'sonometro', 'location': '41.40 2.15,41.41 2.16'},
    ]},
]}
SENTILO_DATA = {'sensors': [
    {'sensor': 'MAR_01_SN001', 'observations': [
        {'value': '64.2', 'timestamp': '10/12/2026T12:01:00', 'time': 1796904060000}]},
    {'sensor': 'MAR_01_TMP001', 'observations': [{'value': '12', 'timestamp': '10/12/2026T12:05:00'}]},
    {'sensor': 'BUS_01_SPEED', 'observations': [
        {'value': '31.5', 'timestamp': '10/12/2026T12:03:00', 'location': '39.4699 -0.3763'}]},
    {'sensor': 'MAR_02_STATE', 'observations': [{'value': '0012', 'timestamp': '10/12/2026T11:00:00'}]},
]}


# ------------------------------------------------------------------ utilidades
def _blank(value):
    """None si la celda está vacía (None, NaN o pd.NA); si no, el valor."""
    import pandas as pd
    return None if value is None or pd.isna(value) else value


class HelpersTest(SimpleTestCase):

    def test_column_names(self):
        cases = {'dateObserved': 'date_observed', 'NO2': 'no2', 'Anzahl verfügbarer Fahrräder':
                 'anzahl_verfugbarer_fahrrader', 'PM2,5 (µg/m³)': 'pm2_5_g_m3', '2h': 'c_2h', '¿?': 'campo',
                 'x' * 80: 'x' * 63}
        for text, expected in cases.items():
            self.assertEqual(etl_sensors.column_name(text), expected, text)

    def test_geometries(self):
        point = 'POINT (-0.3763 39.4699)'
        for value in ({'type': 'Point', 'coordinates': [-0.3763, 39.4699]},
                      {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.3763, 39.4699]}},
                      {'type': 'geo:json', 'value': {'type': 'Point', 'coordinates': [-0.3763, 39.4699]}},
                      '39.4699 -0.3763', '39.4699, -0.3763', '39.4699 -0.3763,39.5 -0.4',
                      '{"type": "Point", "coordinates": [-0.3763, 39.4699]}',
                      {'lat': 39.4699, 'lng': -0.3763}, {'lng': '-0.3763', 'lat': '39.4699'},
                      {'latitude': 39.4699, 'longitude': -0.3763},
                      {'type': 'StructuredValue', 'value': {'lat': 39.4699, 'lon': -0.3763}}):
            self.assertEqual(etl_sensors.geometry_wkt(value), point, value)
        for value in (None, '', 'calle Colón', '200 10', {'foo': 1}, 7, {'lat': 100, 'lng': 0},
                      {'lat': 'norte', 'lng': 1}):
            self.assertIsNone(etl_sensors.geometry_wkt(value), value)

    def test_times_are_utc_without_zone(self):
        expected = datetime(2026, 12, 10, 12, 0, 0)
        for value in ('2026-12-10T12:00:00Z', '2026-12-10T13:00:00+01:00', '10/12/2026T12:00:00',
                      '2026-12-10T11:00:00Z/2026-12-10T12:00:00Z', 1796904000000):
            self.assertEqual(etl_sensors.parse_time(value), expected, value)
        for value in (None, '', 'ayer', '99/99/2026T12:00:00'):
            self.assertIsNone(etl_sensors.parse_time(value), value)

    def test_query_keeps_sensorthings_syntax(self):
        url = etl_sensors.sta_url('https://x/v1.1', "properties/tipo eq 'aforo'")
        self.assertIn('$expand=Locations($select=location;$top=1),Datastreams(', url)
        self.assertIn('$orderby=phenomenonTime%20desc;$top=1', url)
        self.assertIn("$filter=properties/tipo%20eq%20'aforo'", url)


# ------------------------------------------------------------------ SensorThings
class SensorThingsTest(SimpleTestCase):

    def read(self, routes, **kwargs):
        fake = FakeSource(routes)
        with mock.patch.object(etl_sensors, 'fetch_public_url', fake):
            return etl_sensors.read_sensorthings('https://iot.hamburg.de/v1.1/', **kwargs), fake

    def test_pages_columns_and_geometry(self):
        df, fake = self.read([('https://iot.hamburg.de/v1.1/Things?$top=2&$skip=2', STA_PAGE_2),
                              ('https://iot.hamburg.de/v1.1/Things?', STA_PAGE_1)])
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(list(df['thing_id']), [3, 4, 9])
        # Una columna por magnitud, no por Datastream; la segunda de la misma magnitud va aparte
        self.assertEqual(list(df['anzahl_verfugbarer_fahrrader'][:2]), [4, 7])
        self.assertEqual(df['no2'][2], 41.5)
        self.assertIn('no2_2', df.columns)
        self.assertEqual(df[WKT][0], 'POINT (10.0199 53.5572)')
        self.assertIsNone(df[WKT][2])
        self.assertEqual(df.attrs['srid'], 4326)
        self.assertEqual(df.attrs['units'], {'no2': 'µg/m³', 'no2_2': 'µg/m³'})
        self.assertEqual(df[etl_sensors.FECHA_OBS][2].to_pydatetime(), datetime(2026, 12, 10, 12, 0))
        self.assertFalse(df.attrs['truncated'])

    def test_max_items_truncates(self):
        df, fake = self.read([('https://iot.hamburg.de/v1.1/Things?', STA_PAGE_1)], max_items=2)
        self.assertEqual(len(df), 2)
        self.assertEqual(len(fake.calls), 1)
        self.assertTrue(df.attrs['truncated'])

    def test_next_link_to_another_server_is_not_followed(self):
        page = dict(STA_PAGE_1, **{'@iot.nextLink': 'https://otro.example/v1.1/Things?$skip=2'})
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'otro servidor'):
            self.read([('https://iot.hamburg.de/v1.1/Things?', page)])

    def test_url_must_end_in_version(self):
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'versión'):
            etl_sensors.read_sensorthings('https://iot.hamburg.de/')

    def test_not_sensorthings(self):
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'value'):
            self.read([('https://iot.hamburg.de/', {'hola': 1})])


# ------------------------------------------------------------------ FIWARE
class FiwareTest(SimpleTestCase):

    def read(self, routes, url='https://broker.example', **kwargs):
        fake = FakeSource(routes)
        kwargs.setdefault('entity_type', 'AirQualityObserved')
        with mock.patch.object(etl_sensors, 'fetch_public_url', fake):
            return etl_sensors.read_fiware(url, **kwargs), fake

    def test_ngsi_v2_key_values(self):
        df, fake = self.read([('https://broker.example/v2/entities?', NGSI_V2)], service='valencia',
                             service_path='/aire', secret_headers={'X-Auth-Token': 't'})
        call = fake.calls[0]
        self.assertIn('type=AirQualityObserved', call['url'])
        self.assertIn('options=keyValues', call['url'])
        self.assertEqual(call['headers']['Fiware-Service'], 'valencia')
        self.assertEqual(call['headers']['Fiware-ServicePath'], '/aire')
        self.assertEqual(call['secret'], {'X-Auth-Token': 't'})
        self.assertEqual(list(df['no2']), [41, 28])
        self.assertEqual(df[WKT][0], 'POINT (-0.3428 39.4578)')
        self.assertEqual(df[WKT][1], 'POINT (-0.3763 39.4699)')   # geo:point «lat, lon»
        self.assertEqual(df[etl_sensors.FECHA_OBS][0].to_pydatetime(), datetime(2026, 12, 10, 12, 0))
        self.assertIn('"streetAddress"', df['address'][0])          # anidado → texto JSON
        self.assertEqual(df.attrs['version'], 'v2')

    def test_auto_falls_back_to_ngsi_ld(self):
        df, fake = self.read([('https://broker.example/v2/', http_error(404)),
                              ('https://broker.example/ngsi-ld/v1/entities?', NGSI_LD)],
                             entity_type='TemperatureSensor', context='https://ctx.example/ctx.jsonld')
        self.assertEqual(df.attrs['version'], 'ld')
        self.assertIn('format=simplified', fake.calls[1]['url'])
        self.assertIn('<https://ctx.example/ctx.jsonld>', fake.calls[1]['headers']['Link'])
        self.assertEqual(df['temperature'][0], 25)

    def test_version_from_url_and_normalized_values(self):
        df, fake = self.read([('https://broker.example/ngsi-ld/v1/entities?', NGSI_LD_NORMALIZED)],
                             url='https://broker.example/ngsi-ld/v1/', entity_type='TemperatureSensor')
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(df['temperature'][0], 21.7)
        self.assertEqual(df['controlled_asset'][0], 'urn:ngsi-ld:Building:barn002')
        self.assertEqual(df[WKT][0], 'POINT (-3.7 40.4)')

    def test_paging(self):
        def page(url):
            offset = int(url.split('offset=')[1].split('&')[0])
            n = 1000 if offset < 2000 else 5
            return [{'id': 'e%d' % (offset + i), 'type': 'T', 'v': i} for i in range(n)]
        df, fake = self.read([('https://broker.example/v2/entities?', page)], entity_type='T', version='v2')
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual(len(df), 2005)
        self.assertFalse(df.attrs['truncated'])
        df, fake = self.read([('https://broker.example/v2/entities?', page)], entity_type='T', version='v2',
                             max_items=1500)
        self.assertEqual((len(df), len(fake.calls), df.attrs['truncated']), (1500, 2, True))

    def test_gateway_path_ending_in_entities(self):
        url = 'https://connecta.example/apidata/ngsi/v4/entities'
        df, fake = self.read([(url + '?', CONNECTA)], url=url + '/', date_attr='timestamp')
        self.assertEqual(len(fake.calls), 1)
        self.assertTrue(fake.calls[0]['url'].startswith(url + '?type=AirQualityObserved&'))
        self.assertIn('options=keyValues', fake.calls[0]['url'])
        self.assertEqual(df.attrs['version'], 'v2')
        self.assertEqual(len(df), 6)                                  # sin agrupar: una fila por sensor
        self.assertEqual(df[WKT][0], 'POINT (-0.259723 39.15968)')     # ubicación {lat, lng}
        self.assertEqual(df[etl_sensors.FECHA_OBS][1].to_pydatetime(), datetime(2025, 12, 28, 13, 52, 2))

    def test_gateway_ld_fallback_keeps_the_path(self):
        url = 'https://gw.example/api/ngsi/entities'
        df, fake = self.read([(url + '?', lambda u: NGSI_LD if 'format=simplified' in u else (_ for _ in ()).throw(
            http_error(400)))], url=url, entity_type='TemperatureSensor')
        self.assertEqual(df.attrs['version'], 'ld')
        self.assertTrue(all(c['url'].startswith(url + '?') for c in fake.calls))

    def test_group_by_component(self):
        url = 'https://connecta.example/apidata/ngsi/v4/entities'
        df, _ = self.read([(url + '?', CONNECTA)], url=url, date_attr='timestamp', group_attr=' component ')
        self.assertEqual(list(df['id']), ['AirQualityObservedCUACTMC02', 'AirQualityObservedCUACTMC03',
                                          'AirQualityObservedCUACTMC03S05'])
        station = df.iloc[0]
        # Cada magnitud en su columna de la misma fila; la fecha, la de la lectura más reciente
        self.assertEqual((station['no2'], station['pm10'], station['pm1_0']), (23, 5.5, 2.51))
        self.assertEqual(station[etl_sensors.FECHA_OBS].to_pydatetime(), datetime(2025, 12, 28, 13, 52, 3))
        self.assertEqual(station[WKT], 'POINT (-0.259723 39.15968)')
        self.assertEqual(station['component'], 'AirQualityObservedCUACTMC02')
        self.assertEqual(station['manufacturer'], 'cellnextelecom')   # igual en todo el grupo: se conserva
        self.assertIsNone(_blank(station['description']))             # distinta en cada sensor: se quita
        self.assertEqual((df.iloc[1]['no2'], df.iloc[1]['o3']), (222, 172.1))
        self.assertTrue(_blank(df.iloc[1]['pm1_0']) is None)
        # El sensor sin «component» queda solo, con su id y sus datos
        alone = df.iloc[2]
        self.assertEqual((alone['pm1_0'], alone['description']), (12.2, 'PM1_0'))
        self.assertEqual(alone[WKT], 'POINT (-0.260127 39.172757)')

    def test_group_numbers_take_the_latest_reading(self):
        entities = [{'id': 'a', 'type': 'T', 'st': 'E1', 'v': 1, 'f': '2026-12-10T10:00:00Z', 'location': None},
                    {'id': 'b', 'type': 'T', 'st': 'E1', 'v': 2, 'f': '2026-12-10T11:00:00Z',
                     'location': {'lat': 39.0, 'lng': -0.5}},
                    {'id': 'c', 'type': 'T', 'st': 'E1', 'v': 3, 'f': None}]
        df, _ = self.read([('https://broker.example/v2/entities?', entities)], entity_type='T', version='v2',
                          date_attr='f', group_attr='st')
        self.assertEqual(len(df), 1)
        self.assertEqual(df['v'][0], 2)
        self.assertEqual(df[WKT][0], 'POINT (-0.5 39)')

    def test_errors_for_the_user(self):
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'tipo de entidad'):
            etl_sensors.read_fiware('https://broker.example', '')
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'credenciales.*401'):
            self.read([('https://broker.example/v2/', http_error(401))], version='v2')
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'credenciales'):
            # En «auto» un 401 no se confunde con «no es NGSI v2»
            self.read([('https://broker.example/v2/', http_error(401))])
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'red interna'):
            self.read([('https://broker.example/', etl_security.UnsafeUrl('apunta a una red interna'))])


# ------------------------------------------------------------------ Sentilo
class SentiloTest(SimpleTestCase):

    ROUTES = [('https://sentilo.example/catalog', SENTILO_CATALOG),
              ('https://sentilo.example/data/ruido', SENTILO_DATA)]

    def read(self, routes=None, **kwargs):
        fake = FakeSource(routes or self.ROUTES)
        with mock.patch.object(etl_sensors, 'fetch_public_url', fake):
            return etl_sensors.read_sentilo('https://sentilo.example/', 'ruido',
                                            secret_headers={'IDENTITY_KEY': 'k'}, **kwargs), fake

    def test_one_row_per_component(self):
        df, fake = self.read()
        self.assertTrue(all(c['secret'] == {'IDENTITY_KEY': 'k'} for c in fake.calls))
        self.assertEqual(list(df['componente']), ['estacion_1', 'bus_01', 'estacion_2'])
        first = df.iloc[0]
        self.assertEqual((first['noise'], first['temperature']), (64.2, 12))
        self.assertEqual(first[etl_sensors.FECHA_OBS].to_pydatetime(), datetime(2026, 12, 10, 12, 5))
        self.assertEqual(first[WKT], 'POINT (2.148768 41.39479)')        # «lat lon» del catálogo
        self.assertEqual(df.iloc[1][WKT], 'POINT (-0.3763 39.4699)')      # móvil: ubicación de la lectura
        self.assertEqual(df.iloc[2]['status'], '0012')                    # TEXT no se convierte
        self.assertEqual(df.iloc[2][WKT], 'POINT (2.15 41.4)')            # varias ubicaciones: la primera
        self.assertEqual(df.attrs['units']['noise'], 'dBA')

    def test_one_row_per_sensor_and_type_filter(self):
        df, fake = self.read(per='sensor', sensor_type='noise')
        self.assertIn('/catalog?type=noise', fake.calls[0]['url'])
        self.assertEqual(len(df), 4)   # el filtro lo aplica Sentilo; aquí la respuesta grabada no cambia
        self.assertEqual(df.iloc[0]['valor'], 64.2)
        self.assertEqual(df.iloc[0]['unidad'], 'dBA')

    def test_unknown_provider_and_bad_key(self):
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, '«nadie»'):
            fake = FakeSource(self.ROUTES)
            with mock.patch.object(etl_sensors, 'fetch_public_url', fake):
                etl_sensors.read_sentilo('https://sentilo.example', 'nadie')
        error = http_error(401, {'code': 401, 'message': 'Invalid credential null'})
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'Invalid credential null'):
            self.read([('https://sentilo.example/catalog', error)])
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, '429'):
            self.read([('https://sentilo.example/catalog', SENTILO_CATALOG),
                       ('https://sentilo.example/data/', http_error(429))])


class ReadSensorsTest(SimpleTestCase):

    def test_dispatch(self):
        with mock.patch.object(etl_sensors, 'read_sentilo', return_value='ok') as reader:
            self.assertEqual(etl_sensors.read_sensors('sentilo', {'url': 'u', 'provider': 'p'}, {'K': 'v'}), 'ok')
        reader.assert_called_once_with(url='u', provider='p', secret_headers={'K': 'v'})
        with self.assertRaises(etl_sensors.SensorSourceError):
            etl_sensors.read_sensors('mqtt', {})


# ------------------------------------------------------------------ descarga con credenciales
class SecretHeadersTest(SimpleTestCase):

    def response(self, status=200, location=None, body=b'{}'):
        r = mock.Mock(status_code=status, headers={'Location': location} if location else {}, encoding='utf-8')
        r.iter_content.return_value = [body]
        return r

    def test_secret_not_forwarded_to_another_server(self):
        responses = [self.response(302, 'https://otro.example/x'), self.response()]
        with mock.patch.object(etl_security.socket, 'getaddrinfo', side_effect=public_dns), \
                mock.patch('requests.get', side_effect=responses) as get:
            etl_security.fetch_public_url('https://api.example/catalog', headers={'Accept': 'application/json'},
                                          secret_headers={'IDENTITY_KEY': 'k'})
        first, second = (c.kwargs['headers'] for c in get.call_args_list)
        self.assertEqual(first['IDENTITY_KEY'], 'k')
        self.assertNotIn('IDENTITY_KEY', second)
        self.assertEqual(second['Accept'], 'application/json')

    def test_secret_kept_on_same_server_redirect(self):
        responses = [self.response(301, '/catalog/'), self.response()]
        with mock.patch.object(etl_security.socket, 'getaddrinfo', side_effect=public_dns), \
                mock.patch('requests.get', side_effect=responses) as get:
            etl_security.fetch_public_url('https://api.example/catalog', secret_headers={'IDENTITY_KEY': 'k'})
        self.assertEqual(get.call_args_list[1].kwargs['headers']['IDENTITY_KEY'], 'k')

    def test_allowed_internal_hosts(self):
        with mock.patch.object(etl_security, 'allowed_internal_hosts', return_value={'broker.ayto.local', '10.0.0.5'}):
            self.assertEqual(etl_security.check_public_url('http://broker.ayto.local:1026/v2').hostname,
                             'broker.ayto.local')
            self.assertEqual(etl_security.check_public_url('http://10.0.0.5/').hostname, '10.0.0.5')
            with self.assertRaisesRegex(etl_security.UnsafeUrl, 'ETL_ALLOWED_INTERNAL_HOSTS'):
                etl_security.check_public_url('http://127.0.0.1/')


class ConnectionSecretTest(SimpleTestCase):

    def conn(self, type_='api-key', params=None):
        params = params if params is not None else {'url': 'https://api.sentilo.example', 'header': 'IDENTITY_KEY',
                                                    'key': 'k'}
        return mock.Mock(type=type_, connection_params=json.dumps(params))

    def secret(self, url, conn):
        from gvsigol_services.models import Connection
        with mock.patch.object(Connection.objects, 'get', return_value=conn):
            return etl_sensors.connection_secret('sentilo', url)

    def test_same_server_gets_the_key(self):
        self.assertEqual(self.secret('https://api.sentilo.example/catalog', self.conn()), {'IDENTITY_KEY': 'k'})
        self.assertEqual(self.secret('https://API.sentilo.example:443/data/x', self.conn()), {'IDENTITY_KEY': 'k'})
        self.assertEqual(etl_sensors.connection_secret('', 'https://x'), {})

    def test_other_server_or_type_is_refused(self):
        for url in ('https://evil.example/catalog', 'http://api.sentilo.example/catalog',
                    'https://api.sentilo.example:8443/catalog'):
            with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'otro servidor', msg=url):
                self.secret(url, self.conn())
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'API con clave'):
            self.secret('https://api.sentilo.example', self.conn('gestiona'))
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'falta'):
            self.secret('https://api.sentilo.example', self.conn(params={'url': 'https://api.sentilo.example'}))


# ------------------------------------------------------------------ nodos del editor (F2)
class SensorNodesTest(SimpleTestCase):

    def test_reader_params(self):
        from gvsigol_plugin_geoetl import etl_sensor_nodes as nodes
        kind, params = nodes.reader_params('input_Fiware', {
            'url': ' https://b ', 'entity-type': 'T', 'ngsi-version': '', 'fiware-service': 's',
            'geometry-attr': '', 'date-attr': 'fecha', 'max-items': '50', 'group-by': ' component '})
        self.assertEqual(kind, 'fiware')
        self.assertEqual(params['group_attr'], 'component')
        self.assertEqual((params['url'], params['version'], params['geometry_attr'], params['date_attr'],
                          params['max_items']), ('https://b', 'auto', 'location', 'fecha', 50))
        kind, params = nodes.reader_params('input_SensorThings', {'url': 'u', 'sta-filter': 'f', 'max-items': 'x'})
        self.assertEqual((kind, params['filter_text'], params['max_items']),
                         ('sensorthings', 'f', etl_sensors.max_items_default()))
        kind, params = nodes.reader_params('input_Sentilo', {'url': 'u', 'provider': 'p', 'per': ''}, cap=10)
        self.assertEqual((kind, params['per'], params['max_items']), ('sentilo', 'component', 10))
        # Nunca por encima del máximo del servidor
        _, params = nodes.reader_params('input_SensorThings', {'url': 'u', 'max-items': '99999999'})
        self.assertEqual(params['max_items'], etl_sensors.max_items_default())

    def test_sentilo_needs_connection(self):
        from gvsigol_plugin_geoetl import etl_sensor_nodes as nodes
        with self.assertRaisesRegex(etl_sensors.SensorSourceError, 'API con clave'):
            nodes.read_node('input_Sentilo', {'url': 'https://s', 'provider': 'p'})

    def test_schema_columns_replace_wkt(self):
        from gvsigol_plugin_geoetl import etl_sensor_nodes as nodes
        fake = FakeSource([('https://iot.hamburg.de/v1.1/Things?', dict(STA_PAGE_1, **{'@iot.nextLink': None}))])
        with mock.patch.object(etl_sensors, 'fetch_public_url', fake):
            columns = nodes.schema_columns('input_SensorThings', {'url': 'https://iot.hamburg.de/v1.1'})
        self.assertEqual(columns, ['thing_id', 'nombre', 'anzahl_verfugbarer_fahrrader', 'fecha_observacion',
                                   'wkb_geometry'])

    def test_engine_resolves_the_nodes(self):
        from gvsigol_plugin_geoetl import etl_tasks
        for name in ('input_Fiware', 'input_SensorThings', 'input_Sentilo'):
            self.assertTrue(callable(getattr(etl_tasks, name)), name)


class SensorSchemaViewTest(SimpleTestCase):

    def request(self, payload):
        from django.test import RequestFactory
        from types import SimpleNamespace
        request = RequestFactory().post('/x/', data={'jsonParamsSensors': json.dumps(payload)})
        request.user = SimpleNamespace(is_authenticated=True, is_staff=True, is_superuser=False, username='u')
        return request

    def call(self, payload, allowed=True, columns=None, error=None):
        from gvsigol_plugin_geoetl import etl_sensor_nodes, views
        qs = mock.Mock()
        qs.filter.return_value.exists.return_value = allowed
        side = etl_sensors.SensorSourceError(error) if error else None
        with mock.patch.object(views, 'get_etl_connections', return_value=qs), \
                mock.patch.object(etl_sensor_nodes, 'schema_columns', return_value=columns, side_effect=side) as sc:
            response = views.etl_schema_sensors(self.request(payload))
        return response, json.loads(response.content), sc

    def test_ok(self):
        response, body, sc = self.call({'type': 'input_Sentilo', 'parameters': [{'api': 'c', 'url': 'u'}]},
                                       columns=['a', 'wkb_geometry'])
        self.assertEqual((response.status_code, body), (200, {'schema': ['a', 'wkb_geometry']}))
        sc.assert_called_once_with('input_Sentilo', {'api': 'c', 'url': 'u'})

    def test_connection_not_allowed(self):
        response, body, sc = self.call({'type': 'input_Sentilo', 'parameters': [{'api': 'ajena'}]}, allowed=False)
        self.assertEqual(response.status_code, 403)
        sc.assert_not_called()

    def test_source_error_and_bad_type(self):
        response, body, _ = self.call({'type': 'input_Fiware', 'parameters': [{}]}, error='Falta la URL')
        self.assertEqual((response.status_code, body['error']), (400, 'Falta la URL'))
        response, body, sc = self.call({'type': 'input_Json', 'parameters': [{}]})
        self.assertEqual(response.status_code, 400)
        sc.assert_not_called()
