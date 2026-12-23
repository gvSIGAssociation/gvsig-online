# -*- coding: utf-8 -*-
"""Nodo de entrada ArcGIS (etl_arcgis) con un servicio simulado: sin red ni base de datos."""
import json
import re
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pandas as pd
import requests
from django.test import RequestFactory, SimpleTestCase

from gvsigol_plugin_geoetl import etl_arcgis, etl_json
from gvsigol_plugin_geoetl.etl_security import HostNotFound, UnsafeUrl

SERVICE = 'https://gis.example.org/arcgis/rest/services/Vector/Salud/MapServer'
FIELDS = [
    {'name': 'OBJECTID', 'type': 'esriFieldTypeOID'},
    {'name': 'BD.ESQ.ZBS.AREA', 'type': 'esriFieldTypeDouble'},
    {'name': 'Area', 'type': 'esriFieldTypeSmallInteger'},
    {'name': 'NOMBRE', 'type': 'esriFieldTypeString'},
    {'name': 'ALTA', 'type': 'esriFieldTypeDate'},
    {'name': 'Shape', 'type': 'esriFieldTypeGeometry'},
    {'name': 'Shape.STArea()', 'type': 'esriFieldTypeDouble'},
]


class FakeService:
    """Servicio con `total` elementos que nunca entrega más de `limit` por consulta."""

    def __init__(self, total=25, limit=10, **info):
        self.ids = list(range(1, total + 1))
        self.limit = limit
        self.hidden = set()
        self.queries = []
        self.info = dict({'name': 'Zonas', 'maxRecordCount': 10, 'geometryType': 'esriGeometryPoint',
                          'fields': FIELDS, 'capabilities': 'Map,Query,Data',
                          'extent': {'spatialReference': {'wkid': 102100, 'latestWkid': 3857}}}, **info)

    def __call__(self, url, **kwargs):
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if parsed.path.endswith('/MapServer'):
            return json.dumps({'layers': [{'id': 0, 'name': 'Grupo', 'subLayerIds': [1]},
                                          {'id': 1, 'name': 'Zonas', 'subLayerIds': None},
                                          {'id': 2, 'name': 'Foto', 'type': 'Raster Layer'}],
                               'tables': [{'id': 3, 'name': 'Tabla'}]})
        if not parsed.path.endswith('/query'):
            return json.dumps(self.info)
        if 'returnCountOnly' in query:
            return json.dumps({'count': len(self.ids)})
        if 'returnIdsOnly' in query:
            return json.dumps({'objectIds': self.ids[::-1]})
        self.queries.append(query)
        limits = re.search(r'OBJECTID >= (\d+) AND OBJECTID <= (\d+)$', query['where'])
        low, high = map(int, limits.groups()) if limits else (0, 10 ** 9)
        found = [i for i in self.ids if low <= i <= high and i not in self.hidden]
        features = [{'attributes': {'OBJECTID': i, 'BD.ESQ.ZBS.AREA': 1.5, 'Area': None, 'NOMBRE': ' Añover ',
                                    'ALTA': 1609459200000 if i % 2 else None, 'Shape.STArea()': 3},
                     'geometry': {'x': i, 'y': 40}} for i in found[:self.limit]]
        return json.dumps({'features': features, 'exceededTransferLimit': len(found) > self.limit})


def use(service):
    return mock.patch.object(etl_arcgis, 'fetch_public_url', service)


def read(service, **params):
    with use(service):
        layer = etl_arcgis.Layer(dict({'url': SERVICE, 'layer': '1'}, **params))
        frames = [layer.frame(page) for page in layer.pages()]
    return layer, pd.concat(frames, ignore_index=True)


class UrlTests(SimpleTestCase):

    def test_service_layer_and_query_urls(self):
        for url, expected in (
            (SERVICE, (SERVICE, None)), (SERVICE + '/', (SERVICE, None)), (SERVICE + '/4', (SERVICE, 4)),
            (SERVICE + '/4/query?where=1%3D1&f=json', (SERVICE, 4)), (' ' + SERVICE + '?f=json', (SERVICE, None)),
            ('https://h/a/rest/services/Hist%C3%B3rico/FeatureServer/0', ('https://h/a/rest/services/Hist%C3%B3rico/FeatureServer', 0)),
        ):
            self.assertEqual(etl_arcgis.split_url(url), expected, url)

    def test_viewer_and_other_urls_are_explained(self):
        with self.assertRaisesRegex(etl_arcgis.ArcgisError, 'visor'):
            etl_arcgis.split_url('https://clm.maps.arcgis.com/apps/webappviewer/index.html?id=c7278')
        for url in ('', 'https://h/geoserver/wfs', 'file:///x/MapServer'):
            with self.assertRaises(etl_arcgis.ArcgisError):
                etl_arcgis.split_url(url)

    def test_layers_without_groups_or_rasters(self):
        with use(FakeService()):
            self.assertEqual(etl_arcgis.list_layers(SERVICE + '/1'), {
                'layers': [{'id': 1, 'name': 'Zonas'}, {'id': 3, 'name': 'Tabla'}], 'layer': 1})


class ReadTests(SimpleTestCase):

    def test_reads_everything_beyond_the_service_maximum(self):
        service = FakeService(total=25)
        _, df = read(service)
        self.assertEqual(df['OBJECTID'].tolist(), list(range(1, 26)))
        self.assertEqual(len(service.queries), 3)

    def test_splits_when_the_page_does_not_fit(self):
        # El servicio dice que da 10 por consulta, pero solo entrega 3
        _, df = read(FakeService(total=25, limit=3))
        self.assertEqual(sorted(df['OBJECTID']), list(range(1, 26)))

    def test_splits_when_the_response_is_too_big(self):
        service = FakeService(total=8)

        def limited(url, **kwargs):
            text = service(url)
            if text.count('"attributes"') > 3:
                raise UnsafeUrl('La respuesta supera el tamaño máximo (20 MB).')
            return text
        _, df = read(limited)
        self.assertEqual(sorted(df['OBJECTID']), list(range(1, 9)))

    def flaky(self, failures, error, retry=True):
        """Lee 25 elementos con un servicio cuya segunda consulta de datos falla `failures` veces."""
        service, failed, asked = FakeService(total=25), [], []

        def fetch(url, **kwargs):
            if 'OBJECTID+%3E%3D+11+' in url:
                asked.append(url)
                if len(failed) < failures:
                    failed.append(1)
                    raise error
            return service(url)
        with use(fetch), mock.patch.object(etl_arcgis, 'RETRY_WAITS', (0, 0, 0)):
            layer = etl_arcgis.Layer({'url': SERVICE, 'layer': '1'}, retry=retry)
            try:
                return [i for page in layer.pages() for i in layer.frame(page)['OBJECTID']], asked
            except etl_arcgis.ArcgisError as exc:
                return exc, asked

    def test_network_failures_are_retried_without_splitting(self):
        response = mock.Mock(status_code=503)
        for error in (requests.ConnectionError('Temporary failure in name resolution'),
                      requests.ConnectTimeout('timed out'), HostNotFound('No se encuentra el servidor'),
                      requests.HTTPError('503', response=response)):
            ids, asked = self.flaky(3, error)
            self.assertEqual(ids, list(range(1, 26)))
            self.assertEqual((len(asked), len(set(asked))), (4, 1))

    def test_a_lasting_network_failure_ends_the_node(self):
        error, asked = self.flaky(99, requests.ConnectionError('sin red'))
        self.assertIsInstance(error, etl_arcgis.ArcgisUnavailable)
        self.assertEqual((len(asked), len(set(asked))), (4, 1))
        self.assertEqual(len(self.flaky(99, requests.ConnectionError('sin red'), retry=False)[1]), 1)

    def test_slow_responses_are_split(self):
        ids, asked = self.flaky(1, requests.ReadTimeout('Read timed out.'))
        self.assertEqual((ids, len(set(asked))), (list(range(1, 26)), 2))

    def test_stop_interrupts_the_wait_between_retries(self):
        import time
        from gvsigol_plugin_geoetl import etl_cancel
        service = FakeService(total=25)

        def fetch(url, **kwargs):
            if 'OBJECTID' in url:
                raise requests.ConnectionError('sin red')
            return service(url)
        start = time.time()
        with use(fetch), mock.patch.object(etl_arcgis, 'RETRY_WAITS', (60,)), \
                mock.patch.object(etl_cancel, 'check', side_effect=etl_cancel.EtlCancelled()):
            with self.assertRaises(etl_cancel.EtlCancelled):
                list(etl_arcgis.Layer({'url': SERVICE, 'layer': '1'}, retry=True).pages())
        self.assertLess(time.time() - start, 10)

    def test_missing_elements_fail(self):
        service = FakeService(total=25)
        service.hidden = {7}
        with self.assertRaisesRegex(etl_arcgis.ArcgisError, '24 de 25'):
            read(service)

    def test_without_identifier_one_query_must_be_enough(self):
        fields = [f for f in FIELDS if f['name'] != 'OBJECTID']
        _, df = read(FakeService(total=5, fields=fields))
        self.assertEqual(len(df), 5)
        with self.assertRaisesRegex(etl_arcgis.ArcgisError, 'no se puede leer entera'):
            read(FakeService(total=25, fields=fields))

    def test_columns_types_and_geometry(self):
        layer, df = read(FakeService(total=2))
        # Sin prefijo de tabla, sin medidas de la geometría y sin nombres repetidos
        self.assertEqual(layer.columns, ['OBJECTID', 'AREA', 'Area_2', 'NOMBRE', 'ALTA', 'wkb_geometry'])
        self.assertEqual(layer.srid, 3857)
        self.assertEqual(df['NOMBRE'].tolist(), ['Añover', 'Añover'])
        self.assertEqual(df['ALTA'][0], pd.Timestamp('2021-01-01'))
        self.assertTrue(pd.isna(df['ALTA'][1]) and pd.isna(df['Area_2'][0]))
        self.assertEqual(df[etl_json.GEOMETRY_WKT][0], 'POINT (1 40)')

    def test_empty_layer_keeps_its_columns(self):
        with use(FakeService(total=0)):
            layer = etl_arcgis.Layer({'url': SERVICE + '/1'})
            self.assertEqual(list(layer.pages()), [])
            self.assertEqual(list(layer.frame({}).columns), layer.columns[:-1] + [etl_json.GEOMETRY_WKT])

    def test_fields_filter_epsg_and_no_geometry(self):
        service = FakeService(total=2)
        layer, df = read(service, fields=['nombre'], where="A = 1 OR B = 2", epsg='EPSG:25830')
        self.assertEqual(layer.columns, ['NOMBRE', 'wkb_geometry'])
        query = service.queries[0]
        self.assertEqual((query['outFields'], query['outSR']), ('NOMBRE', '25830'))
        # El filtro va entre paréntesis: con OR, el tramo de identificadores no valdría para todo
        self.assertEqual(query['where'], '(A = 1 OR B = 2) AND OBJECTID >= 1 AND OBJECTID <= 2')
        layer, df = read(service, geometry='false', fields='NOMBRE, ALTA')
        self.assertEqual(layer.columns, ['NOMBRE', 'ALTA'])
        self.assertEqual(list(df.columns), ['NOMBRE', 'ALTA'])

    def test_copy_rows(self):
        layer, df = read(FakeService(total=2), geometry='false', fields=['OBJECTID', 'NOMBRE', 'ALTA'])
        df.loc[0, 'NOMBRE'] = 'a "b", c'
        df.loc[1, 'NOMBRE'] = ''
        # Texto vacío entre comillas y nulo sin ellas: COPY los distingue
        self.assertEqual(layer.copy_rows(df).read(), '"1","a ""b"", c","2021-01-01T00:00:00"\n"2","",\n')
        self.assertEqual(layer.column_types(), [('OBJECTID', 'bigint'), ('NOMBRE', 'text'), ('ALTA', 'timestamp')])

    def test_simple_geometries_become_multiple(self):
        for wkt, multi, expected in (
            ('LINESTRING (0 0, 1 1)', True, 'SRID=25830;MULTILINESTRING ((0 0, 1 1))'),
            ('MULTILINESTRING ((0 0, 1 1))', True, 'SRID=25830;MULTILINESTRING ((0 0, 1 1))'),
            ('POLYGON ((0 0, 0 1, 1 1, 0 0))', True, 'SRID=25830;MULTIPOLYGON (((0 0, 0 1, 1 1, 0 0)))'),
            ('POINT (1 2)', False, 'SRID=25830;POINT (1 2)'), (None, True, None),
        ):
            self.assertEqual(etl_arcgis._ewkt(wkt, 25830, multi), expected)

    def test_progress_is_reported_and_checks_the_stop(self):
        from gvsigol_plugin_geoetl import etl_cancel
        seen = []
        with mock.patch.object(etl_cancel, 'check') as check:
            etl_cancel.set_reporter(lambda done, total: seen.append((done, total)))
            etl_cancel.report(10, 40)
            etl_cancel.report(20, 40)       # demasiado seguido: no se repite
            etl_cancel.set_reporter(None)
            etl_cancel.report(30, 40)
        self.assertEqual((seen, check.call_count), ([(10, 40)], 3))

    def test_wrong_parameters(self):
        for params, message in (({'fields': ['NO_ESTA']}, 'NO_ESTA'), ({'epsg': 'abc'}, 'EPSG'), ({'layer': ''}, 'capa')):
            with self.assertRaisesRegex(etl_arcgis.ArcgisError, message):
                read(FakeService(), **params)

    def test_esri_only_reference_is_read_in_4326(self):
        info = {'extent': {'spatialReference': {'wkid': 102014}}}
        self.assertEqual(read(FakeService(total=1, **info))[0].srid, 4326)

    def test_service_errors(self):
        for error, message in (({'code': 499, 'message': 'Token Required'}, 'no es público'),
                               ({'code': 400, 'message': 'Mal', 'details': ['Campo x']}, 'Mal Campo x')):
            with use(lambda url, **k: json.dumps({'error': error})):
                with self.assertRaisesRegex(etl_arcgis.ArcgisError, message):
                    etl_arcgis.list_layers(SERVICE)
        with use(lambda url, **k: '<html>'):
            with self.assertRaisesRegex(etl_arcgis.ArcgisError, 'no responde como'):
                etl_arcgis.list_layers(SERVICE)

    def test_internal_network_is_blocked(self):
        with self.assertRaisesRegex(etl_arcgis.ArcgisError, 'red interna'):
            etl_arcgis.list_layers('http://127.0.0.1/arcgis/rest/services/X/MapServer')
        with self.assertRaisesRegex(etl_arcgis.ArcgisError, 'red interna'):
            etl_arcgis.schema({'url': 'http://127.0.0.1/arcgis/rest/services/X/MapServer', 'layer': '0'})

    def test_engine_resolves_the_node(self):
        from gvsigol_plugin_geoetl import etl_tasks
        from gvsigol_plugin_geoetl.etl_security import resolve_node_function
        self.assertIs(resolve_node_function(etl_tasks, 'input_Arcgis'), etl_arcgis.input_Arcgis)


class ViewTests(SimpleTestCase):

    def call(self, payload, service=None):
        from gvsigol_plugin_geoetl import views
        request = RequestFactory().post('/x/', data={'jsonParamsArcgis': json.dumps(payload)})
        request.user = SimpleNamespace(is_authenticated=True, is_staff=True, is_superuser=False, username='u')
        with use(service or FakeService()):
            response = views.etl_arcgis_service(request)
        return response.status_code, json.loads(response.content)

    def test_actions(self):
        params = [{'url': SERVICE, 'layer': '1'}]
        self.assertEqual(self.call({'action': 'layers', 'parameters': params})[1]['layers'][0]['name'], 'Zonas')
        status, body = self.call({'action': 'layer', 'parameters': params})
        self.assertEqual((status, body['count'], body['srid'], body['geometry']), (200, 25, 3857, True))
        self.assertNotIn('Shape.STArea()', body['fields'])
        status, body = self.call({'action': 'schema', 'parameters': [dict(params[0], fields=['NOMBRE'])]})
        self.assertEqual((status, body), (200, {'schema': ['NOMBRE', 'wkb_geometry'], 'count': 25}))

    def test_errors(self):
        self.assertEqual(self.call({'action': 'borrar'})[0], 400)
        status, body = self.call({'action': 'layers', 'parameters': [{'url': ''}]})
        self.assertEqual((status, body['error']), (400, 'Falta la URL del servicio ArcGIS.'))
