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
