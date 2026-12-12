# -*- coding: utf-8 -*-
"""Contrato con los clientes: qué pide cada proveedor a su servicio y qué devuelve.

`test_contract.json` se ha comparado con la r10475, la última anterior a la revisión del plugin. Solo cambia
lo que entonces daba error: el inverso sin resultados («no encontrado» ahora) y los proveedores de Solr. El
visor, el móvil, libraautopro, GeoETL y chatreports leen estos formatos: si una prueba falla, o se ha roto un
cliente o el cambio es intencionado y hay que regenerar el fichero con `write_contract()`.

Sin red: las respuestas de los servicios son simuladas (CartoCiudad e ICV, copiadas de las reales).
"""
import copy
import json
import logging
import os
from unittest import mock

import requests
from django.test import SimpleTestCase
from django.utils import translation

from .geocoder import Geocoder
from .models import Provider

CONTRACT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'test_contract.json')

CARTOCIUDAD_STREET = {
    'id': '462500000579', 'province': 'València/Valencia', 'muni': 'València', 'muniCode': '46250', 'type': 'callejero',
    'address': 'CALLE COLÓN, València', 'postalCode': '46004', 'geom': None, 'tip_via': 'CALLE', 'lat': 0.0, 'lng': 0.0,
    'portalNumber': None, 'noNumber': None, 'stateMsg': '', 'state': 0, 'refCatastral': None}
CARTOCIUDAD_PORTAL = dict(CARTOCIUDAD_STREET, id='11.06.G06_1', type='portal', address='CALLE COLON 5, Valencia',
                          lat=38.404, lng=-6.003, portalNumber=5, noNumber=False, refCatastral='1851012QC6515S')
CARTOCIUDAD_FOUND = dict(CARTOCIUDAD_STREET, address='COLÓN', lat=39.4697, lng=-0.3711,
                         geom='LINESTRING(-0.3686 39.4718,-0.3736 39.4679)')
CARTOCIUDAD_REVERSE = dict(CARTOCIUDAD_PORTAL, address='AJUNTAMENT', tip_via='PLAZA', portalNumber=23,
                           geom='POINT(-0.3757 39.4699)', lat=39.4699, lng=-0.3757)

ICV_SEARCH = {'response': {'results': [
    {'id': 'c1', 'nombre': 'Carrer COLÓN (València)', 'bbox': '725900,4372100,726300,4372500', 'municipio': 'València',
     'cod_ine': '46250', 'cod_postal': '46004', 'clasificacion': 'Vial', 'score': 12.5},
    {'id': 'c2', 'nombre': 'Sin bbox'}]}}
ICV_REVERSE = {'success': True, 'results': [
    {'tema': 'municipios', 'success': True, 'results': [
        {'municipio': {'codigoIne': '46250', 'codigoCatastro': '46900', 'nombre': 'València'}, 'comarca': 'València',
         'provincia': 'València/Valencia', 'lineaLimiteMasCercana': {'nombre': 'Mislata#València', 'distanciaMetros': 2650.986}}]},
    {'tema': 'callejero', 'success': True, 'results': [
        {'direccion': {'clasificacion': 'Portal', 'tipoVial': 'Plaça', 'nombreVia': 'MARIÀ BENLLIURE', 'numero': '8',
                       'nombreCompleto': 'Plaça MARIÀ BENLLIURE, 8 (València)'},
         'municipio': {'codigoIne': '46250', 'nombre': 'València', 'codigoPostal': '46002'}, 'distanciaMetros': 2.826,
         'coordenadasPortalPk': {'x': 725697.89, 'y': 4372498.12, 'epsg': 25830}}]}]}

API_ROWS = [
    {'id': 7, 'type': 'CALLEyPORTAL', 'address': 'YAGUARON 1200, MONTEVIDEO', 'nomVia': 'YAGUARON', 'idCalle': 70, 'idCalleEsq': 0,
     'localidad': 'MONTEVIDEO', 'departamento': 'MONTEVIDEO', 'municipio': 'M', 'provincia': 'P', 'inmueble': None,
     'portalNumber': 1200, 'letra': None, 'manzana': None, 'solar': None, 'km': 0, 'lat': -34.9, 'lng': -56.18,
     'via_circulacion_id': 70, 'idViaEsq': 0, 'geom': 'POINT(-56.18 -34.9)'},
    {'id': 8, 'type': 'CALLE', 'address': None, 'nomVia': None, 'idCalle': 71, 'idCalleEsq': 0, 'localidad': 'L',
     'departamento': 'D', 'municipio': 'M', 'provincia': 'P', 'inmueble': 'HOSPITAL', 'portalNumber': 0, 'letra': 'B',
     'manzana': 'A', 'solar': '3', 'km': 12, 'lat': 0, 'lng': 0, 'via_circulacion_id': 71, 'idViaEsq': 0},
    {'id': 9, 'type': 'CALLE', 'address': 'SIN NUMERO', 'nomVia': 'SIN NUMERO', 'idCalle': 72, 'idCalleEsq': 0,
     'localidad': 'L', 'departamento': 'D', 'municipio': 'M', 'provincia': 'P', 'inmueble': None, 'portalNumber': None,
     'letra': None, 'manzana': None, 'solar': None, 'km': None, 'lat': 0, 'lng': 0, 'via_circulacion_id': 72, 'idViaEsq': 0}]

GOOGLE_PREDICTION = {'description': 'Carrer de Colón, València', 'place_id': 'abc', 'types': ['route', 'geocode', 'x']}
GOOGLE_RESULTS = {'status': 'OK', 'results': [
    {'formatted_address': 'Carrer de Colón, València', 'geometry': {'location': {'lat': 39.46, 'lng': -0.37}}}]}

SOLR_ROWS = [
    {'id': '1', 'source': 'cartociudad', 'resource': 'cartociudad-1', 'type': 'callejero', 'address': 'Colón', 'tip_via': 'CALLE',
     'portalNumber': None, 'lat': 0, 'lng': 0},
    {'id': '2', 'source': 'user', 'resource': 'user-2', 'type': 'user-2', 'address': 'Colegio', 'lat': 39.4, 'lng': -0.3}]

API_PARAMS = {'candidates_url': 'http://api/candidates', 'find_url': 'http://api/find', 'reverse_url': 'http://api/reverse',
              'max_results': 10, 'filter': ''}


def api_answers(source):
    rows = [dict(row, source=source) for row in API_ROWS]
    return {'candidates': rows, 'find': rows[:1], 'reverse': rows[:1]}


# tipo -> (parámetros, respuestas por operación)
CASES = {
    'new_cartociudad': ({'max_results': 10, 'municipio_filter': 'València'},
                        {'candidates': [CARTOCIUDAD_STREET, CARTOCIUDAD_PORTAL], 'find': CARTOCIUDAD_FOUND, 'reverse': CARTOCIUDAD_REVERSE}),
    'icv': ({}, {'candidates': ICV_SEARCH, 'reverse': ICV_REVERSE}),
    'generic': (API_PARAMS, api_answers('generic')),
    'ide_uy': (API_PARAMS, api_answers('ide_uy')),
    'uy_sudir': (API_PARAMS, api_answers('uy_sudir')),
    'googlemaps': (dict(API_PARAMS, key='k'), {'candidates': {'predictions': [GOOGLE_PREDICTION]}, 'find': GOOGLE_RESULTS, 'reverse': GOOGLE_RESULTS}),
    'cartociudad': ({'datastore_id': 1}, {'candidates': SOLR_ROWS, 'find': dict(SOLR_ROWS[0], lat=39.4, lng=-0.3),
                                          'reverse': dict(SOLR_ROWS[0], lat=39.4, lng=-0.3)}),
    'nominatim': ({'url': 'https://nominatim.openstreetmap.org', 'country_codes': 'es'}, {}),
}


class FakeResponse():
    def __init__(self, data, callback=False, status_code=200):
        self.status_code = status_code
        self.text = json.dumps(data, ensure_ascii=False)
        if callback:
            self.text = 'callback(%s)' % self.text
        self.content = self.text.encode('utf-8')

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class FakeLocation():
    def __init__(self, address):
        self.address = address
        self.raw = self._raw = {'lat': '39.46', 'lon': '-0.37', 'display_name': address}


class FakeServices():
    """Responde a requests.get y a geopy, y anota lo que se ha pedido."""

    def __init__(self, answers, mode='ok'):
        self.answers, self.mode, self.calls = answers, mode, []

    def get(self, url, params=None, timeout=None, **kwargs):
        assert timeout, 'petición sin tiempo máximo: %s' % url
        self.calls.append([url, {k: (round(v, 2) if isinstance(v, float) else v) for k, v in (params or {}).items()}])
        if self.mode == 'down':
            raise requests.ConnectionError('down')
        if self.mode == 'error':
            return FakeResponse({}, status_code=500)
        operation = next((name for name, keys in (('reverse', ('everse', 'inverso', 'latlng')), ('find', ('find', 'geocode/json')))
                          if any(k in url or k in (params or {}) for k in keys)), 'candidates')
        data = [] if self.mode == 'empty' else copy.deepcopy(self.answers.get(operation, []))
        return FakeResponse(data, callback='Jsonp' in url)

    def nominatim(self, operation):
        def call(geocoder, query, **kwargs):
            self.calls.append(['nominatim ' + operation, dict(kwargs, query=query, domain=geocoder.domain)])
            if self.mode in ('down', 'error'):
                raise ValueError('down')
            location = None if self.mode == 'empty' else FakeLocation('Carrer de Colón, València')
            return location if operation == 'reverse' else [location] if location else []
        return call


def as_form(suggestion):
    """La sugerencia tal y como la reenvía el visor: «address[clave]» y todo como texto."""
    form = {}
    for key, value in suggestion.items():
        if key == 'data':
            form['address[data][description]'] = value['description']
        else:
            form['address[%s]' % key] = '' if value is None else str(value).lower() if isinstance(value, bool) else str(value)
    return form


def record(provider_type, mode='ok'):
    """Peticiones y respuestas del proveedor al buscar, elegir cada sugerencia y buscar a la inversa."""
    params, answers = CASES[provider_type]
    services = FakeServices(answers, mode)
    result = {}

    def step(name, function):
        services.calls = []
        try:
            value = function()
        except Exception as e:
            value = 'EXCEPCIÓN ' + type(e).__name__
        result[name] = {'peticiones': services.calls, 'respuesta': value}
        return value

    datastore = mock.Mock(connection_params=json.dumps({'schema': 's'}))
    nominatim = 'gvsigol_plugin_geocoding.nominatim.Nominatim_geocoder.'
    with mock.patch('requests.get', services.get), translation.override('en'), \
            mock.patch(nominatim + 'geocode', services.nominatim('search'), create=True), \
            mock.patch(nominatim + 'reverse', services.nominatim('reverse'), create=True), \
            mock.patch('gvsigol_plugin_geocoding.nominatim.Nominatim._respect_rate_limit'), \
            mock.patch('gvsigol_plugin_geocoding.nominatim.cached', lambda key, load: load()), \
            mock.patch('gvsigol_plugin_geocoding.cartociudad.Datastore.objects.get', return_value=datastore):
        geocoder = Geocoder()
        geocoder.add_provider(Provider(id=1, type=provider_type, category='Cat', params=json.dumps(params), image='i.png'))
        if provider_type == 'cartociudad':
            geocoder.add_provider(Provider(id=2, type='user', category='Cat2', params=json.dumps(params), image='j.png'))
        found = step('buscar', lambda: geocoder.search_candidates('calle colon'))
        for i, suggestion in enumerate(found['suggestions']):
            step('elegir %s' % i, lambda: geocoder.find_candidate(json.dumps(as_form(suggestion))))
        step('inverso', lambda: geocoder.get_location_address('-0.3763,39.4699', provider_type))
    return json.loads(json.dumps(result))


def record_all():
    return {'%s %s' % (provider_type, mode): record(provider_type, mode)
            for provider_type in CASES for mode in ('ok', 'empty', 'error', 'down')}


def write_contract(path=CONTRACT_FILE):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(record_all(), f, ensure_ascii=False, indent=1, sort_keys=True)


class ContractTest(SimpleTestCase):
    maxDiff = None

    def setUp(self):
        logging.disable(logging.CRITICAL)  # los servicios caídos son parte de la prueba
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_answers_do_not_change(self):
        with open(CONTRACT_FILE, encoding='utf-8') as f:
            expected = json.load(f)
        self.assertEqual(sorted(expected), sorted('%s %s' % (t, m) for t in CASES for m in ('ok', 'empty', 'error', 'down')))
        for name, steps in expected.items():
            with self.subTest(name):
                self.assertEqual(record(*name.split(' ')), steps)
