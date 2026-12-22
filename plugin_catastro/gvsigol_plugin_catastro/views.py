# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2017 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    You should have received a copy of the GNU Affero General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''

'''
@author: jrodrigo <jrodrigo@scolab.es>
'''

from django.shortcuts import HttpResponse
from django.http import JsonResponse
from . import settings
import xmltodict, json
import requests
from django.views.decorators.csrf import csrf_exempt
from xml.etree import ElementTree

from django.contrib.gis.geos import Polygon, Point, MultiPoint, GeometryCollection
import re
import logging
import time
from gvsigol_core.public_api.throttling import public_api_throttle

logger = logging.getLogger('gvsigol')

# Letras mínimas del nombre de vía para buscar en el callejero (get_vias)
MIN_STREET_CHARS = 3
CATASTRO_ATTEMPTS = 2
CATASTRO_RETRY_DELAY = 1  # segundos entre intentos


class CatastroResponseError(Exception):
    """Catastro respondió 200 pero con un bloque de error funcional (<lerr>)."""
    pass


def _catastro_get(url, params=None):
    """GET a Catastro con reintento ante errores de red o 5xx.

    Lanza requests.RequestException si falla tras los intentos o si el
    error es un 4xx (no tiene sentido reintentarlo).
    """
    last_error = None
    for attempt in range(CATASTRO_ATTEMPTS):
        try:
            r = requests.get(url=url, params=params or {}, verify=False, timeout=10)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            last_error = e
            status = getattr(e.response, 'status_code', None)
            if status is not None and status < 500:
                raise
            logger.warning('Catastro GET failed (attempt %s/%s) %s: %s',
                           attempt + 1, CATASTRO_ATTEMPTS, url, e)
            if attempt < CATASTRO_ATTEMPTS - 1:
                time.sleep(CATASTRO_RETRY_DELAY)
    raise last_error


def _local_name(tag):
    return tag.rsplit('}', 1)[-1]


def _parse_catastro_xml(content):
    """Parsea la respuesta y detecta los errores que Catastro devuelve con HTTP 200."""
    root = ElementTree.fromstring(content)
    for el in root.iter():
        if _local_name(el.tag) == 'lerr':
            des = next((d.text for d in root.iter() if _local_name(d.tag) == 'des'), None)
            raise CatastroResponseError(des or 'error en la respuesta de Catastro')
    return root


# Código de Catastro para «NO HAY COINCIDENCIAS EN LA BÚSQUEDA DE VÍAS»: al buscar mientras se
# escribe no es un error, es una lista vacía
CATASTRO_NO_STREET_MATCHES = '10'
EMPTY_CALLEJERO_XML = ('<?xml version="1.0" encoding="utf-8"?>'
                       '<consulta_callejero xmlns="http://www.catastro.meh.es/">'
                       '<control><cuca>0</cuca></control></consulta_callejero>')


def _catastro_error_code(content):
    """Código del primer error (lerr/err/cod) de una respuesta de Catastro, o None."""
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return None
    for el in root.iter():
        if _local_name(el.tag) == 'lerr':
            return next((c.text for c in el.iter() if _local_name(c.tag) == 'cod'), None)
    return None


# Errores que las vistas de Catastro capturan y convierten en respuesta JSON
CATASTRO_ERRORS = (requests.RequestException, ElementTree.ParseError, CatastroResponseError)


def _is_placeholder(value):
    """True si el valor es la opción 'sin selección' del desplegable del visor."""
    return value is None or str(value).strip() in ('', '---')

@csrf_exempt    
@public_api_throttle()
def get_conf(request):
    if request.method == 'POST':
        response = {
            'url_catastro': settings.URL_CATASTRO
        }
        return JsonResponse(response)


@csrf_exempt
@public_api_throttle()
def get_provincias(request):
    if request.method == 'POST':
        provincias_url = settings.URL_API_CATASTRO + '/COVCCallejero.svc/rest/ObtenerProvincias';
        try:
            r = _catastro_get(provincias_url)
            _parse_catastro_xml(r.content)
        except CATASTRO_ERRORS as e:
            logger.exception('get_provincias failed')
            return _catastro_error_response(e)
        return HttpResponse(r.content, content_type='text/xml', charset=r.encoding or 'utf-8')


@csrf_exempt
@public_api_throttle()
def get_municipios(request):
    if request.method == 'POST':
        provincia = request.POST.get('provincia')
        if _is_placeholder(provincia):
            return JsonResponse({'error': 'Provincia no seleccionada'}, status=400)

        municipio_url = settings.URL_API_CATASTRO + '/COVCCallejero.svc/rest/ObtenerMunicipios';

        try:
            r = _catastro_get(municipio_url, params={'Provincia': provincia, 'Municipio': ''})
            _parse_catastro_xml(r.content)
        except CATASTRO_ERRORS as e:
            logger.exception('get_municipios failed')
            return _catastro_error_response(e)
        return HttpResponse(r.content, content_type='text/xml', charset=r.encoding or 'utf-8')



@csrf_exempt
@public_api_throttle()
def get_vias(request):
    if request.method == 'POST':
        provincia = request.POST.get('provincia')
        municipio = request.POST.get('municipio')
        if _is_placeholder(provincia) or _is_placeholder(municipio):
            return JsonResponse({'error': 'Provincia o municipio no seleccionados'}, status=400)

        # address_url = settings.URL_API_CATASTRO + '/OVCCallejero.asmx/ConsultaVia?Provincia='+provincia+'&Municipio='+municipio+"&TipoVia="+"&NombreVia=";
        address_url = settings.URL_API_CATASTRO + '/COVCCallejero.svc/rest/ObtenerCallejero';

        # El visor busca la vía mientras se escribe: Catastro filtra por nombre parcial (NomVia) y
        # responde enseguida. Sin filtro devuelve el callejero entero y en los municipios grandes
        # tarda más que el timeout (Cartagena ~17 s hasta el primer byte, Murcia ~30 s) (#8122).
        nombre_via = ' '.join((request.POST.get('nombrevia') or '').split())
        if nombre_via and len(nombre_via) < MIN_STREET_CHARS:
            return JsonResponse({'error': 'Nombre de vía demasiado corto'}, status=400)
        params = {'Provincia': provincia, 'Municipio': municipio}
        if nombre_via:
            params['NomVia'] = nombre_via

        try:
            r = _catastro_get(address_url, params=params)
            if nombre_via and _catastro_error_code(r.content) == CATASTRO_NO_STREET_MATCHES:
                return HttpResponse(EMPTY_CALLEJERO_XML, content_type='text/xml', charset='utf-8')
            _parse_catastro_xml(r.content)
        except CATASTRO_ERRORS as e:
            logger.exception('get_vias failed')
            return _catastro_error_response(e)
        return HttpResponse(r.content, content_type='text/xml', charset=r.encoding or 'utf-8')



def _catastro_error_response(exc):
    if isinstance(exc, requests.Timeout):
        return JsonResponse({'error': 'Catastro timeout'}, status=503)
    if isinstance(exc, (requests.ConnectionError, requests.RequestException)):
        return JsonResponse({'error': 'Catastro unavailable'}, status=502)
    if isinstance(exc, CatastroResponseError):
        # Mensaje funcional de Catastro (p. ej. "EL MUNICIPIO NO EXISTE.")
        return JsonResponse({'error': 'Catastro response error', 'message': str(exc)}, status=502)
    return JsonResponse({'error': 'Catastro response error'}, status=502)


@csrf_exempt
@public_api_throttle()
def get_rc_by_coords(request):
    if request.method == 'POST':
        xcen = request.POST.get('xcen')
        ycen = request.POST.get('ycen')
        srs = request.POST.get('srs')

        response = {}
        response['xcen'] = xcen
        response['ycen'] = ycen
        response['srs'] = srs

        address_url = settings.URL_API_CATASTRO + '/COVCCoordenadas.svc/rest/Consulta_RCCOOR?SRS='+srs+'&CoorX='+xcen+'&CoorY='+ycen
        # payload = {
        #     'SRS': srs,
        #     'Coordenada_X': xcen,
        #     'Coordenada_Y': ycen
        # }
        # r = requests.get(url = address_url, params = payload, timeout=10)
        try:
            r = requests.get(url=address_url, timeout=10, verify=False)  # timeout a 10 segundos, el servidor de catastro a veces tarda
            tree = ElementTree.fromstring(r.content)

            for aux1 in tree.iter('{http://www.catastro.meh.es/}coordenadas'):
                for aux2 in aux1.iter('{http://www.catastro.meh.es/}coord'):
                    for aux3 in aux2.iter('{http://www.catastro.meh.es/}pc'):
                        for aux5 in aux3.iter('{http://www.catastro.meh.es/}pc1'):
                            response['rc'] = aux5.text
                            response['pc1'] = aux5.text
                        for aux5 in aux3.iter('{http://www.catastro.meh.es/}pc2'):
                            response['rc'] += aux5.text
                            response['pc2'] = aux5.text

                    for aux3 in aux2.iter('{http://www.catastro.meh.es/}ldt'):
                        response['address'] = aux3.text

            return JsonResponse(response)
        except (requests.Timeout, requests.ConnectionError, requests.RequestException,
                ElementTree.ParseError, ValueError) as e:
            logger.exception('get_rc_by_coords failed')
            return _catastro_error_response(e)

@csrf_exempt
@public_api_throttle()
def get_rc_public_data(request):
    if request.method == 'POST':
        ref_catastral = request.POST.get('RC')

        body = {}
        body['Provincia'] = ''
        body['Municipio'] = ''
        body['RC'] = ref_catastral

        address_url = settings.URL_API_CATASTRO + '/COVCCallejero.svc/rest/Consulta_DNPRC'
        # r = requests.post(address_url, data = body, verify = False)
        try:
            r = requests.get(
                address_url,
                params={"RefCat": ref_catastral},
                verify=False,
                timeout=10,
            )
            resp_obj = xmltodict.parse(r.content)
            return JsonResponse(resp_obj)
        except (requests.Timeout, requests.ConnectionError, requests.RequestException,
                ElementTree.ParseError, ValueError, Exception) as e:
            logger.exception('get_rc_public_data failed')
            return _catastro_error_response(e)

@csrf_exempt
@public_api_throttle()
def get_rc_parcel_public_data(request):
    if request.method == 'POST':
        ref_catastral = request.POST.get('RC')

        params = {}
        params['service'] = 'wfs'
        params['version'] = '2'
        params['request'] = 'getfeature'
        params['STOREDQUERIE_ID'] = 'GetParcel'
        params['refcat'] = ref_catastral
        params['srsname'] = 'EPSG::4326'

        address_url = settings.URL_CATASTRO_INSPIRE
        r = requests.get(address_url, params=params, verify = False)

        resp_obj = xmltodict.parse(r.content)
        return JsonResponse(resp_obj)

@csrf_exempt
@public_api_throttle()
def get_rc_info(request):
    if request.method == 'POST':
        xcen = request.POST.get('xcen')
        ycen = request.POST.get('ycen')
        srs = request.POST.get('srs')

        if srs:
            srs = srs.replace("EPSG:", "")

        if xcen and ycen and srs:
            address_url = 'https://www1.sedecatastro.gob.es/CYCBienInmueble/OVCListaBienes.aspx?origen=Carto&huso='+srs+'&x='+xcen+'&y='+ycen
            print(address_url)

            r = requests.get(url = address_url, params = {}, verify=False)
            
            response = r.text
            response = re.sub(r"""<a onclick="javascript:CargarBien\('(?P<del>[^']*)',\s*'(?P<mun>[^']*)',\s*'(?P<UrbRus>[^']*)',\s*'(?P<RefC>[^']*)'(,\s*('[^']*'|true|false)){11},\s*'(?P<from>[^']*)',\s*'(?P<ZV>[^']*)'[^>]*>[^<]*</a>""", '<a href="https://www1.sedecatastro.gob.es/CYCBienInmueble/OVCConCiud.aspx?del=\\g<del>&mun=\\g<mun>&UrbRus=\\g<UrbRus>&RefC=\\g<RefC>&Apenom=&esBice=&RCBice1=&RCBice2=&DenoBice=&from=\\g<from>&ZV=\\g<ZV>" target="_blank">\\g<RefC> </a>', response)
            response = response.replace('<script src="/MasterPage/js/jquery.min.js"></script>','')
            response = response.replace('<link href="../RecursosComunes/Estilos/jquery-ui.css" rel="stylesheet" type="text/css">','')
            response = response.replace('../Cartografia', 'https://www1.sedecatastro.gob.es/Cartografia')
            response = response.replace('/MasterPage', 'https://www1.sedecatastro.gob.es/MasterPage')
            response = response.replace('../RecursosComunes', 'https://www1.sedecatastro.gob.es/RecursosComunes')
            response = response.replace('../CYCBienInmueble', 'https://www1.sedecatastro.gob.es/CYCBienInmueble')

            response = response.replace('<link href="https://www1.sedecatastro.gob.es/MasterPage/css/noframes2.css"  type="text/css" rel="stylesheet" >','')
            response = response.replace('<link href="https://www1.sedecatastro.gob.es/RecursosComunes/Estilos/jquery-ui.css" rel="stylesheet" type="text/css" />','')
            response = response.replace('<link href="https://www1.sedecatastro.gob.es/MasterPage/css/bootstrap.min.css" rel="stylesheet">','')
            response = response.replace('<link href="https://www1.sedecatastro.gob.es/MasterPage/css/print.css" type="text/css" rel="stylesheet" media="print">','')
            response = response.replace('<script src="https://www1.sedecatastro.gob.es/MasterPage/js/bootstrap.min.js"  type="text/javascript"></script>','')
            response = re.sub('<script .*></script>', '', response)

        else:
            response = ''

        return HttpResponse(response, content_type='plain/html')


def get_rc_polygon(ref_catastral, srs='EPSG::4326'):

    catastral_url = 'http://ovc.catastro.meh.es/INSPIRE/wfsCP.aspx?service=wfs&version=2&request=getfeature&STOREDQUERIE_ID=GetParcel&refcat='+ref_catastral+'&srsname='+srs
    r = _catastro_get(catastral_url)
    tree = ElementTree.fromstring(r.content)
    features = []

    prefix3 = '{http://www.opengis.net/gml/3.2}'
    poslist = tree.findall(".//"+ prefix3 + "posList")

    features = []
    for points in poslist:
        dimension = points.attrib['srsDimension']
        count = points.attrib['srsDimension']

        feature = {
            'coords' : points.text,
            'srs': srs.replace('::', ':'),
            'dimension': dimension,
            'count': count
        }

        features.append(feature)

    return features



@csrf_exempt
@public_api_throttle()
def get_referencia_catastral_polygon(request):
    if request.method == 'POST':
        ref_catastral = request.POST.get('ref_catastral').lstrip()
        srs = 'EPSG::4326'
        try:
            features = get_rc_polygon(ref_catastral, srs)
            return JsonResponse({'featureCollection': features})
        except (requests.Timeout, requests.ConnectionError, requests.RequestException,
                ElementTree.ParseError, ValueError, TypeError) as e:
            logger.exception('get_referencia_catastral_polygon failed')
            return _catastro_error_response(e)


CATASTRO_NS = '{http://www.catastro.meh.es/}'


def _missing_search_params(typex, params):
    """Devuelve los parámetros obligatorios que faltan para el tipo de búsqueda."""
    if typex == 'ref_catastral':
        required = ['rc']
    else:  # location
        required = ['provincia', 'municipio']
        if 'urban_radio' not in params:
            required.append('urban_radio')
        elif params['urban_radio']:
            required += ['nombrevia', 'numerovia']
        else:
            required += ['poligonovia', 'parcelavia']
    return [key for key in required if key not in params or _is_placeholder(params[key])]


def _location_query(params):
    """Devuelve (url, query) para buscar la referencia catastral por localización."""
    def opt(key):
        value = params.get(key)
        return '' if value is None else str(value)

    if params['urban_radio']:
        url = settings.URL_API_CATASTRO + '/COVCCallejero.svc/rest/Consulta_DNPLOC'
        query = {
            'Provincia': params['provincia'],
            'Municipio': params['municipio'],
            'Sigla': opt('tipovia'),
            'Calle': params['nombrevia'],
            'Numero': params['numerovia'],
            'Bloque': opt('bloquevia'),
            'Escalera': opt('escaleravia'),
            'Planta': opt('plantavia'),
            'Puerta': opt('puertavia'),
        }
    else:
        url = settings.URL_API_CATASTRO + '/COVCCallejero.svc/rest/Consulta_DNPPP'
        query = {
            'Provincia': params['provincia'],
            'Municipio': params['municipio'],
            'Poligono': params['poligonovia'],
            'Parcela': params['parcelavia'],
        }
    return url, query


def _rc_from_tree(tree):
    """Extrae la referencia catastral (pc1 + pc2) de la respuesta de Catastro."""
    rc = ''

    for aux1 in tree.iter(CATASTRO_NS + 'bico'):
        for aux2 in aux1.iter(CATASTRO_NS + 'bi'):
            for aux3 in aux2.iter(CATASTRO_NS + 'idbi'):
                for aux4 in aux3.iter(CATASTRO_NS + 'rc'):
                    for aux5 in aux4.iter(CATASTRO_NS + 'pc1'):
                        rc = aux5.text
                    for aux5 in aux4.iter(CATASTRO_NS + 'pc2'):
                        rc += aux5.text

    for aux1 in tree.iter(CATASTRO_NS + 'lrcdnp'):
        for aux2 in aux1.iter(CATASTRO_NS + 'rcdnp'):
            for aux4 in aux2.iter(CATASTRO_NS + 'rc'):
                for aux5 in aux4.iter(CATASTRO_NS + 'pc1'):
                    rc = aux5.text
                for aux5 in aux4.iter(CATASTRO_NS + 'pc2'):
                    rc += aux5.text

    return rc


@csrf_exempt
@public_api_throttle()
def get_referencia_catastral(request):
    if request.method == 'POST':
        srs = 'EPSG:4326'
        typex = request.POST.get('tipo')

        if typex not in ('ref_catastral', 'location'):
            return JsonResponse({'error': 'Tipo de búsqueda no soportado'}, status=400)

        try:
            params = json.loads(request.POST.get('params') or '{}')
        except ValueError:
            params = None
        if not isinstance(params, dict):
            return JsonResponse({'error': 'Parámetros no válidos'}, status=400)

        missing = _missing_search_params(typex, params)
        if missing:
            return JsonResponse({'error': 'Faltan parámetros obligatorios', 'missing': missing}, status=400)

        response = {}
        try:
            if typex == 'ref_catastral':
                rc = str(params['rc']).strip()
            else:
                url, query = _location_query(params)
                r = _catastro_get(url, params=query)
                rc = _rc_from_tree(_parse_catastro_xml(r.content))

            if rc:
                r = _catastro_get(
                    settings.URL_API_CATASTRO + '/COVCCoordenadas.svc/rest/Consulta_CPMRC',
                    params={'Provincia': '', 'Municipio': '', 'SRS': srs, 'RefCat': rc[0:14]})
                tree = _parse_catastro_xml(r.content)

                for aux1 in tree.iter(CATASTRO_NS + 'coordenadas'):
                    for aux2 in aux1.iter(CATASTRO_NS + 'coord'):
                        for aux3 in aux2.iter(CATASTRO_NS + 'geo'):
                            for aux5 in aux3.iter(CATASTRO_NS + 'xcen'):
                                response['xcen'] = aux5.text
                            for aux5 in aux3.iter(CATASTRO_NS + 'ycen'):
                                response['ycen'] = aux5.text
                            response['srs'] = srs
                            response['rc'] = rc[0:14]
                        for aux3 in aux2.iter(CATASTRO_NS + 'ldt'):
                            response['address'] = aux3.text
        except CatastroResponseError as e:
            logger.warning('get_referencia_catastral: Catastro rechazó la consulta: %s', e)
            return JsonResponse({'error': 'Referencia catastral no encontrada', 'message': str(e)}, status=404)
        except CATASTRO_ERRORS as e:
            logger.exception('get_referencia_catastral failed')
            return _catastro_error_response(e)

        if 'xcen' not in response or 'ycen' not in response:
            return JsonResponse({'error': 'Referencia catastral no encontrada'}, status=404)

        return JsonResponse(response)
