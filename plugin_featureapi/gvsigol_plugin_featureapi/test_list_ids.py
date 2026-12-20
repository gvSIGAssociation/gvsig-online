# -*- coding: utf-8 -*-
'''
Listado de solo claves (onlyids=true) de la API de entidades: lo usa la tabla de datos de la SPA para
«seleccionar todos los resultados».

Sin base de datos: lectura del parámetro y conversión de las claves a JSON. Que list_ids() cuente lo
mismo que list() (mismo WHERE) hay que comprobarlo contra capas PostGIS reales, que la base de datos
de test no tiene: compararlos con los mismos filtros y búsquedas al tocar el WHERE de cualquiera de los dos.

    python manage.py test gvsigol_plugin_featureapi.test_list_ids
'''
import decimal
import uuid

from django.test import RequestFactory, SimpleTestCase

from gvsigol_plugin_baseapi.validation import HttpException
from gvsigol_plugin_featureapi.api_feature import _get_onlyids_param
from gvsigol_plugin_featureapi.serializers import ONLY_IDS_LIMIT, _json_pk_value


class OnlyIdsParamTest(SimpleTestCase):

    def setUp(self):
        self.factory = RequestFactory()

    def _param(self, query):
        return _get_onlyids_param(self.factory.get('/api/v1/layers/1/features/' + query))

    def test_sin_parametro_es_el_listado_de_siempre(self):
        self.assertFalse(self._param(''))
        self.assertFalse(self._param('?max=10&page=0'))

    def test_true_y_false(self):
        self.assertTrue(self._param('?onlyids=true'))
        self.assertFalse(self._param('?onlyids=false'))

    def test_otro_valor_es_un_error(self):
        with self.assertRaises(HttpException):
            self._param('?onlyids=1')


class JsonPkValueTest(SimpleTestCase):

    def test_numeros_y_textos_tal_cual(self):
        self.assertEqual(_json_pk_value(12), 12)
        self.assertEqual(_json_pk_value('00123'), '00123')
        self.assertIsNone(_json_pk_value(None))

    def test_otros_tipos_como_texto(self):
        value = uuid.UUID('12345678-1234-5678-1234-567812345678')
        self.assertEqual(_json_pk_value(value), str(value))
        self.assertEqual(_json_pk_value(decimal.Decimal('7')), '7')

    def test_tope_igual_que_priority_ids(self):
        self.assertEqual(ONLY_IDS_LIMIT, 5000)
