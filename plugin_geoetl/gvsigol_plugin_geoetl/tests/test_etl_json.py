# -*- coding: utf-8 -*-
"""Entrada JSON de geoetl: JSON tabular, GeoJSON y JSON de consulta de ArcGIS (sin BD ni red)."""
import io
import json
import os
import tempfile
from unittest import mock

import pandas as pd
from django.test import SimpleTestCase

from gvsigol_plugin_geoetl import etl_json


GEOJSON = {
    'type': 'FeatureCollection',
    'features': [
        {'type': 'Feature', 'geometry': None, 'properties': {'idtramo': 335, 'estado': None, 'nombre': ' Colón'}},
        {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [0, 0]},
         'properties': {'idtramo': 336, 'estado': 0, 'nombre': 'Xàtiva', 'extra': {'a': 1}}},
    ],
}

ARCGIS = {
    'displayFieldName': 'denominacion',
    'fields': [{'name': 'idtramo', 'type': 'esriFieldTypeInteger'},
               {'name': 'estado', 'type': 'esriFieldTypeInteger'}],
    'features': [{'attributes': {'idtramo': 1, 'estado': 2}},
                 {'attributes': {'idtramo': 2, 'estado': None}}],
}


class FakeResponse:
    def __init__(self, payload, encoding='utf-8'):
        texto = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        self.content = texto.encode('utf-8')
        # lo que haría requests con la cabecera: ISO-8859-1 si es text/* sin charset
        self.encoding = encoding
        self.text = self.content.decode(encoding)

    def raise_for_status(self):
        pass


def from_url(payload):
    with mock.patch.object(etl_json.requests, 'get', return_value=FakeResponse(payload)) as get:
        df = etl_json.read_json_input({'api-rest': 'true', 'url': 'https://example.com/q'})
    get.assert_called_once()
    return df


class ReadJsonTests(SimpleTestCase):

    def test_geojson_da_una_fila_por_elemento_con_sus_propiedades(self):
        df = from_url(GEOJSON)
        self.assertEqual(list(df.columns), ['idtramo', 'estado', 'nombre', 'extra'])
        self.assertEqual(df['idtramo'].tolist(), [335, 336])
        self.assertEqual(df['nombre'].tolist(), [' Colón', 'Xàtiva'])
        # objetos anidados como texto JSON (escribibles en PostgreSQL)
        self.assertEqual(json.loads(df['extra'][1]), {'a': 1})

    def test_enteros_con_nulos_siguen_siendo_enteros(self):
        df = from_url(GEOJSON)
        self.assertEqual(str(df['estado'].dtype), 'Int64')
        self.assertTrue(pd.isna(df['estado'][0]))
        self.assertEqual(int(df['estado'][1]), 0)

    def test_feature_suelto(self):
        df = from_url(GEOJSON['features'][1])
        self.assertEqual(df['idtramo'].tolist(), [336])

    def test_geojson_vacio(self):
        df = from_url({'type': 'FeatureCollection', 'features': []})
        self.assertEqual(len(df), 0)

    def test_arcgis_usa_attributes_en_el_orden_de_fields(self):
        df = from_url(ARCGIS)
        self.assertEqual(list(df.columns), ['idtramo', 'estado'])
        self.assertEqual(df['idtramo'].tolist(), [1, 2])
        self.assertEqual(str(df['estado'].dtype), 'Int64')

    def test_arcgis_vacio_conserva_las_columnas(self):
        df = from_url({**ARCGIS, 'features': []})
        self.assertEqual(list(df.columns), ['idtramo', 'estado'])
        self.assertEqual(len(df), 0)

    def test_error_de_arcgis_con_http_200(self):
        with self.assertRaisesRegex(Exception, '400 Invalid'):
            from_url({'error': {'code': 400, 'message': 'Invalid query'}})

    def test_json_tabular_se_lee_como_antes(self):
        registros = [{'a': 1, 'b': 'x'}, {'a': 2, 'b': 'y'}]
        df = from_url(registros)
        pd.testing.assert_frame_equal(df, pd.read_json(io.StringIO(json.dumps(registros))))

    def test_fichero_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, 'datos.geojson')
            with open(ruta, 'w', encoding='utf-8') as f:
                json.dump(GEOJSON, f)
            df = etl_json.read_json_input({'json-file': ruta})
        self.assertEqual(df['idtramo'].tolist(), [335, 336])

    def test_get_schema_json_usa_el_mismo_lector(self):
        from gvsigol_plugin_geoetl import etl_schema
        with mock.patch.object(etl_json.requests, 'get', return_value=FakeResponse(ARCGIS)):
            columnas = etl_schema.get_schema_json({'api-rest': 'true', 'url': 'https://example.com/q'})
        self.assertEqual(columnas, ['idtramo', 'estado'])

    def test_utf8_aunque_el_servidor_no_indique_charset(self):
        # text/plain sin charset: requests decodificaría en ISO-8859-1 («ColÃ³n»)
        respuesta = FakeResponse(GEOJSON, encoding='ISO-8859-1')
        with mock.patch.object(etl_json.requests, 'get', return_value=respuesta):
            df = etl_json.read_json_input({'api-rest': 'true', 'url': 'https://example.com/q'})
        self.assertEqual(df['nombre'].tolist(), [' Colón', 'Xàtiva'])


class LstripTextColumnsTests(SimpleTestCase):

    def test_solo_recorta_textos(self):
        df = pd.DataFrame({'activo': [True, None, False], 'mixta': [1.5, ' a', None], 'texto': [' x', 'y ', None]})
        df = etl_json.lstrip_text_columns(df)
        self.assertEqual(df['activo'].tolist(), [True, None, False])
        self.assertEqual(df['mixta'].tolist()[:2], [1.5, 'a'])
        self.assertIsNone(df['mixta'][2])
        self.assertEqual(df['texto'].tolist(), ['x', 'y ', None])

    def test_geojson_con_booleanos_y_nulos(self):
        datos = {'type': 'FeatureCollection', 'features': [
            {'type': 'Feature', 'geometry': None, 'properties': {'activo': True, 'nombre': ' A'}},
            {'type': 'Feature', 'geometry': None, 'properties': {'activo': None, 'nombre': 'B'}},
        ]}
        df = etl_json.lstrip_text_columns(from_url(datos))
        self.assertEqual(df['activo'].tolist(), [True, None])
        self.assertEqual(df['nombre'].tolist(), ['A', 'B'])


# --- Opción «Leer también la geometría» (parámetro geometry) -----------------------------------

GEOJSON_GEOM = {
    'type': 'FeatureCollection',
    'features': [
        {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-0.37, 39.47]}, 'properties': {'id': 1}},
        {'type': 'Feature', 'geometry': {'type': 'LineString', 'coordinates': [[0, 0], [1, 1]]}, 'properties': {'id': 2}},
        {'type': 'Feature', 'geometry': {'type': 'Polygon', 'coordinates': [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
         'properties': {'id': 3}},
        {'type': 'Feature', 'geometry': None, 'properties': {'id': 4}},
    ],
}


def from_url_geom(payload, geometry=True):
    with mock.patch.object(etl_json.requests, 'get', return_value=FakeResponse(payload)):
        return etl_json.read_json_input({'api-rest': 'true', 'url': 'https://example.com/q', 'geometry': geometry})


class JsonGeometryTests(SimpleTestCase):

    def test_sin_la_opcion_no_cambia_nada(self):
        for value in (None, False, 'false', ''):
            df = from_url_geom(GEOJSON_GEOM, value)
            self.assertNotIn(etl_json.GEOMETRY_WKT, df.columns)
            self.assertEqual(list(df.columns), ['id'])
            self.assertNotIn('srid', df.attrs)

    def test_geojson_puntos_lineas_poligonos_y_sin_geometria(self):
        df = from_url_geom(GEOJSON_GEOM, True)
        wkts = df[etl_json.GEOMETRY_WKT].tolist()
        self.assertTrue(wkts[0].startswith('POINT'))
        self.assertTrue(wkts[1].startswith('LINESTRING'))
        self.assertTrue(wkts[2].startswith('POLYGON'))
        self.assertIsNone(wkts[3])
        self.assertEqual(df.attrs['srid'], 4326)
        self.assertEqual(df['id'].tolist(), [1, 2, 3, 4])   # los atributos, igual que siempre

    def test_geojson_con_crs_antiguo(self):
        obj = dict(GEOJSON_GEOM, crs={'type': 'name', 'properties': {'name': 'urn:ogc:def:crs:EPSG::25830'}})
        self.assertEqual(from_url_geom(obj, 'true').attrs['srid'], 25830)
        obj = dict(GEOJSON_GEOM, crs={'type': 'name', 'properties': {'name': 'EPSG:3857'}})
        self.assertEqual(etl_json.geojson_srid(obj), 3857)

    def test_arcgis_puntos_lineas_y_poligono_con_hueco(self):
        shell = [[0, 0], [0, 10], [10, 10], [10, 0], [0, 0]]          # horario: exterior en ArcGIS
        hole = [[2, 2], [4, 2], [4, 4], [2, 4], [2, 2]]               # antihorario: hueco
        obj = {
            'fields': [{'name': 'id'}],
            'spatialReference': {'wkid': 102100, 'latestWkid': 3857},
            'features': [
                {'attributes': {'id': 1}, 'geometry': {'x': 1.5, 'y': 2.5}},
                {'attributes': {'id': 2}, 'geometry': {'paths': [[[0, 0], [1, 1]], [[2, 2], [3, 3]]]}},
                {'attributes': {'id': 3}, 'geometry': {'rings': [shell, hole]}},
                {'attributes': {'id': 4}, 'geometry': {'x': None, 'y': None}},
                {'attributes': {'id': 5}},
            ],
        }
        df = from_url_geom(obj)
        wkts = df[etl_json.GEOMETRY_WKT].tolist()
        self.assertEqual(wkts[0], 'POINT (1.5 2.5)')
        self.assertTrue(wkts[1].startswith('MULTILINESTRING'))
        from shapely import wkt as shapely_wkt
        polygon = shapely_wkt.loads(wkts[2])
        self.assertEqual(polygon.geom_type, 'Polygon')
        self.assertEqual(len(polygon.interiors), 1)
        self.assertEqual(polygon.area, 100 - 4)
        self.assertEqual(wkts[3:], [None, None])
        self.assertEqual(df.attrs['srid'], 3857)

    def test_arcgis_srid(self):
        self.assertEqual(etl_json.arcgis_srid({'spatialReference': {'wkid': 25830}}), 25830)
        self.assertIsNone(etl_json.arcgis_srid({}))

    def test_json_tabular_no_tiene_geometria(self):
        df = from_url_geom([{'a': 1}, {'a': 2}])
        self.assertNotIn(etl_json.GEOMETRY_WKT, df.columns)


import unittest  # noqa: E402

try:
    import psycopg2
    _DEPS = True
except ImportError:  # pragma: no cover
    _DEPS = False


@unittest.skipUnless(os.environ.get('GEOETL_INTEGRATION') and _DEPS, 'Define GEOETL_INTEGRATION=1 para las pruebas con la BD')
class InputJsonGeometryIntegrationTest(SimpleTestCase):
    """input_Json con la opción: la tabla temporal sale con wkb_geometry y su SRID (BD real del ETL)."""

    NODE = 'zzit_json_geom'

    def setUp(self):
        from gvsigol_plugin_geoetl.settings import GEOETL_DB as DB
        self.DB = DB
        self.conn = psycopg2.connect(user=DB['user'], password=DB['password'], host=DB['host'], port=DB['port'],
                                     database=DB['database'])
        self.conn.autocommit = True
        self.cur = self.conn.cursor()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.cur.execute('DROP TABLE IF EXISTS "%s"."%s"' % (self.DB['schema'], self.NODE))
        self.conn.close()

    def run_input(self, payload, geometry):
        from gvsigol_plugin_geoetl import etl_tasks
        with mock.patch.object(etl_json.requests, 'get', return_value=FakeResponse(payload)):
            return etl_tasks.input_Json({'id': self.NODE, 'api-rest': 'true', 'url': 'https://example.com/q',
                                         'geometry': geometry})

    def columns(self):
        self.cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
                         (self.DB['schema'], self.NODE))
        return {r[0] for r in self.cur.fetchall()}

    def test_con_geometria(self):
        self.assertEqual(self.run_input(GEOJSON_GEOM, True), [self.NODE])
        self.assertEqual(self.columns(), {'id', 'wkb_geometry'})
        self.cur.execute('SELECT id, ST_GeometryType(wkb_geometry), ST_SRID(wkb_geometry) FROM "%s"."%s" ORDER BY id'
                         % (self.DB['schema'], self.NODE))
        rows = self.cur.fetchall()
        self.assertEqual([r[1] for r in rows], ['ST_Point', 'ST_LineString', 'ST_Polygon', None])
        self.assertEqual({r[2] for r in rows if r[2] is not None}, {4326})

    def test_sin_geometria_como_siempre(self):
        self.run_input(GEOJSON_GEOM, False)
        self.assertEqual(self.columns(), {'id'})
