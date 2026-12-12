# -*- coding: utf-8 -*-
"""Clase base de los proveedores de geocodificación.

Cada tipo de proveedor implementa tres operaciones con los datos tal y como los da su servicio:

- `geocode(query)`: lista de sugerencias.
- `find_fields(fields)`: detalle de una sugerencia (un dict o, si hay varios resultados, una lista).
- `lookup(lon, lat)`: dirección de un punto (dict, lista o None si no hay nada).

La base añade lo que comparten: los formatos que leen los clientes de siempre (`find` y `reverse`) y el
formato único de service.py (`to_result`).
"""
import copy
import json
import logging
import re

import requests
from django.contrib.gis.geos import GEOSGeometry
from django.utils.translation import gettext as _

from .limits import HTTP_TIMEOUT

logger = logging.getLogger('gvsigol')

# Datos de funcionamiento que no se muestran como atributos de una dirección
INTERNAL_KEYS = {'source', 'image', 'category', 'token', 'provider_id', 'resource', 'address', 'lat', 'lng', 'srs', 'geom'}


def read_address(address):
    """Campos de una sugerencia enviada por un cliente.

    El visor los envía como «address[campo]» (y «address[data][description]» si están anidados); otros
    plugins, como la propia sugerencia. Acepta el JSON o el dict.
    """
    data = json.loads(address) if isinstance(address, str) else address
    if not any(key.startswith('address[') for key in data):
        return dict(data)
    fields = {}
    for key, value in data.items():
        path = re.findall(r'\[([^\[\]]*)\]', key) if key.startswith('address[') else [key]
        target = fields
        for name in path[:-1]:
            target = target.setdefault(name, {})
            if not isinstance(target, dict):
                break
        if path and isinstance(target, dict):
            target[path[-1]] = value
    return fields


def text(value):
    """Texto de un campo opcional: los clientes envían '' donde el servicio dio null."""
    return '' if value is None else str(value)


def to_geojson(geometry):
    """Geometría GeoJSON a partir de lo que dan los servicios (WKT o GeoJSON), o None."""
    if not geometry:
        return None
    try:
        if isinstance(geometry, dict):
            return geometry
        if geometry.lstrip().startswith('{'):
            return json.loads(geometry)
        return json.loads(GEOSGeometry(geometry).geojson)
    except Exception:
        logger.warning('geocoding: geometría no válida: %.60s', geometry)
        return None


class BaseGeocoder():
    type = None
    srs = 'EPSG:4326'

    def __init__(self, provider):
        self.providers = []
        self.append(provider)

    def append(self, provider):
        self.providers.append(provider)

    def get_type(self):
        return self.type

    def subset(self, provider_ids, types=None):
        """Copia limitada a esos proveedores, o None si no queda ninguno. Comparte con el original la
        configuración y las conexiones."""
        providers = [p for p in self.providers if p.pk in provider_ids and (types is None or p.type in types)]
        if not providers:
            return None
        other = copy.copy(self)
        other.providers = providers
        return other

    # ---- operaciones de cada tipo

    def geocode(self, query, exactly_one=False):
        raise NotImplementedError

    def find_fields(self, fields):
        raise NotImplementedError

    def lookup(self, lon, lat, temas=None):
        raise NotImplementedError

    # ---- formatos de siempre

    def find(self, address, exactly_one=True):
        return self.find_fields(read_address(address))

    def reverse(self, coordinate, exactly_one=True, language='es', temas=None):
        found = self.lookup(coordinate[0], coordinate[1], temas=temas)
        return found if found else self.not_found(coordinate)

    def not_found(self, coordinate):
        return {'address': _('Not found'), 'lat': coordinate[1], 'lng': coordinate[0], 'srs': self.srs}

    # ---- formato único

    def provider_of(self, raw):
        """Proveedor del que procede una respuesta."""
        return self.providers[0]

    def reverse_label(self, raw):
        return text(raw.get('address'))

    def to_result(self, raw, reverse=False):
        """Respuesta del servicio en el formato único. `lon` y `lat` son None si no se conocen: algunos
        servicios dan 0,0 hasta que se pide el detalle."""
        try:
            lon, lat = float(raw.get('lng')), float(raw.get('lat'))
        except (TypeError, ValueError):
            lon = lat = None
        if (lon, lat) == (0, 0):
            lon = lat = None
        return {
            'provider_id': self.provider_of(raw).pk,
            'label': self.reverse_label(raw) if reverse else text(raw.get('address')),
            'lon': lon,
            'lat': lat,
            'geometry': to_geojson(raw.get('geom')),
            'properties': {k: v for k, v in raw.items() if k not in INTERNAL_KEYS and v not in (None, '')},
        }

    # ---- peticiones

    def get_json_from_url(self, url, params):
        """JSON del servicio, también si viene envuelto en «callback(…)». [] si no responde con un 200."""
        response = requests.get(url=url, params=params, timeout=HTTP_TIMEOUT)
        if response.status_code != 200:
            if response.status_code != 204:
                logger.warning('geocoding: %s responde %s', url, response.status_code)
            return []
        body = response.content.decode('utf-8')
        if body.startswith('callback('):
            body = body[len('callback('):].rstrip().rstrip(';')[:-1]
        return json.loads(body) or []
