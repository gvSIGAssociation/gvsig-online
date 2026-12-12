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
"""
@author: Francisco José Peñarrubia <fjp@scolab.es>

«Simple geocoder»: busca en una tabla PostGIS de un almacén de datos.
"""
import copy
import json
import logging
import math
from collections import deque
from time import monotonic

import psycopg2
from psycopg2 import sql

from gvsigol_services.models import Datastore
from . import settings
from .limits import DB_CONNECT_TIMEOUT, DB_MAX_IDLE, DB_STATEMENT_TIMEOUT

logger = logging.getLogger('gvsigol')


def datastore_params(datastore):
    """Datos de conexión del almacén, también si usa una conexión centralizada (su JSON no tiene entonces la contraseña)."""
    if hasattr(datastore, 'get_connection_params_dict'):
        params = dict(datastore.get_connection_params_dict())
    else:
        params = json.loads(datastore.connection_params)  # núcleos anteriores
    params.setdefault('passwd', params.get('password', ''))
    params['schema'] = params.get('schema') or 'public'
    return params


def datastore_connection(params, **kwargs):
    """Conexión psycopg2 (autocommit) a partir de datastore_params()."""
    connection = psycopg2.connect(
        host=params['host'], port=params['port'], dbname=params['database'],
        user=params['user'], password=params['passwd'], connect_timeout=DB_CONNECT_TIMEOUT, **kwargs)
    connection.autocommit = True
    return connection


class ConnectionPool():
    """Conexiones que se reutilizan entre búsquedas.

    Cada consulta tiene su conexión en exclusiva mientras dura, así que varios hilos pueden usar el
    mismo geocodificador. Se cierran solas cuando se descarta el geocodificador.
    """
    MAX_IDLE_CONNECTIONS = 2

    def __init__(self):
        self._idle = {}

    def fetchall(self, params, query, args):
        key = tuple(str(params[k]) for k in ('host', 'port', 'database', 'user', 'passwd'))
        idle = self._idle.setdefault(key, deque())
        while True:
            connection = self._take(idle)
            reused = connection is not None
            if not reused:
                connection = datastore_connection(params, keepalives_idle=30, keepalives_interval=5, keepalives_count=3)
            try:
                with connection.cursor() as cursor:
                    if not reused:
                        cursor.execute('SET statement_timeout = %s', (DB_STATEMENT_TIMEOUT * 1000,))
                    cursor.execute(query, args)
                    rows = cursor.fetchall()
            except psycopg2.Error:
                if reused and connection.closed:
                    continue  # la cerró el servidor mientras estaba parada: se prueba con otra
                self._give_back(idle, connection)
                raise
            self._give_back(idle, connection)
            return rows

    def _take(self, idle):
        while True:
            try:
                connection, last_used = idle.pop()
            except IndexError:
                return None
            if monotonic() - last_used < DB_MAX_IDLE:
                return connection
            connection.close()

    def _give_back(self, idle, connection):
        if connection.closed:
            return
        if len(idle) < self.MAX_IDLE_CONNECTIONS:
            idle.append((connection, monotonic()))
        else:
            connection.close()


class GeocoderPostgres():

    def __init__(self, provider):
        self.urls = settings.GEOCODING_PROVIDER['postgres']
        self.providers = []
        self.pool = ConnectionPool()
        self.append(provider)

    def get_type(self):
        return 'postgres'

    def is_unique_instance(self):
        return False

    def subset(self, provider_ids, types=None):
        """Este geocodificador limitado a esos proveedores, o None si no queda ninguno."""
        providers = [p for p in self.providers if p.pk in provider_ids]
        if not providers:
            return None
        other = copy.copy(self)  # comparte las conexiones con el original
        other.providers = providers
        return other

    def append(self, provider):
        # Primero la configuración: si falla, el proveedor no entra en la lista y los demás siguen funcionando
        self.set_database_config(provider)
        self.providers.append(provider)

    def set_database_config(self, provider):
        params = json.loads(provider.params)
        datastore = Datastore.objects.get(id=params['datastore_id'])
        provider.connection_params = datastore_params(datastore)
        names = {
            'table': sql.Identifier(provider.connection_params['schema'], params['resource']),
            'text': sql.Identifier(params['text_field']),
            'id': sql.Identifier(params['id_field']),
            'geom': sql.Identifier(params['geom_field']),
            'limit': sql.Literal(int(self.urls.get('max_results') or 10)),
        }
        # Nombres parecidos y, desde 3 letras, los que contienen lo escrito: primero los que empiezan así,
        # luego los que tienen una palabra que empieza así. Las dos condiciones usan el índice de trigramas.
        # El límite interior evita ordenar toda la tabla con textos muy comunes («calle» en un callejero).
        similar = ('SELECT {text} AS t, {id} AS i FROM {table}'
                   ' WHERE immutable_unaccent({text}) %% immutable_unaccent(%(q)s)')
        by_similarity = 'similarity(immutable_unaccent(t), immutable_unaccent(%(q)s)) DESC, t LIMIT {limit}'
        provider.similar_query = sql.SQL(
            'SELECT t, i FROM (' + similar + ') s ORDER BY ' + by_similarity).format(**names)
        provider.search_query = sql.SQL(
            'SELECT t, i FROM ((' + similar + ') UNION (SELECT {text}, {id} FROM {table}'
            ' WHERE immutable_unaccent({text}) ILIKE immutable_unaccent(%(contains)s) LIMIT 1000)) s'
            ' ORDER BY immutable_unaccent(t) ILIKE immutable_unaccent(%(starts)s) DESC,'
            ' immutable_unaccent(t) ILIKE immutable_unaccent(%(word)s) DESC,'
            ' immutable_unaccent(t) ILIKE immutable_unaccent(%(contains)s) DESC, ' + by_similarity
        ).format(**names)
        located = ('SELECT t, i, ST_X(p), ST_Y(p), g FROM ('
                   'SELECT {text} AS t, {id} AS i, ST_Transform(ST_PointOnSurface({geom}), 4326) AS p, '
                   'ST_AsGeoJSON(ST_Transform({geom}, 4326)) AS g FROM {table} ')
        provider.find_query = sql.SQL(located + 'WHERE {id} = %s AND {text}::text = %s LIMIT 1) s').format(**names)
        provider.find_by_text_query = sql.SQL(located + 'WHERE {text}::text = %s LIMIT 1) s').format(**names)
        provider.reverse_query = sql.SQL(
            located + 'ORDER BY ST_Transform({geom}, 4326) <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326) LIMIT 1) s'
        ).format(**names)

    def _fetch(self, provider, query, args):
        """Filas de la consulta. Si un proveedor falla se anota y los demás siguen respondiendo."""
        try:
            return self.pool.fetchall(provider.connection_params, query, args)
        except Exception:
            logger.exception('geocoding: falla la consulta del proveedor %s', provider.pk)
            return []

    def _result(self, provider, row):
        result = {
            'address': row[0],
            'id': row[1] if isinstance(row[1], (int, str)) else str(row[1]),
            'source': 'postgres',
            'category': provider.category,
            'image': str(provider.image),
            'srs': 'EPSG:4326',
            'provider_id': provider.pk,
        }
        if len(row) > 2:
            result.update({'lng': row[2], 'lat': row[3], 'geom': row[4]})
        return result

    def geocode(self, query, exactly_one):
        query = (query or '').strip()
        if not query:
            return []
        escaped = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        args = {'q': query, 'starts': escaped + '%', 'word': '% ' + escaped + '%', 'contains': '%' + escaped + '%'}
        return [self._result(provider, row) for provider in self.providers
                for row in self._fetch(provider, provider.search_query if len(query) >= 3 else provider.similar_query, args)]

    def find(self, address_str, exactly_one):
        """Posición y geometría de la sugerencia elegida (claves «address[campo]», como las envía el visor)."""
        address = json.loads(address_str)
        text = address['address[address]']
        provider_id = address.get('address[provider_id]')
        row_id = address.get('address[id]')
        for provider in self.providers:
            # Los clientes que no reenvían el proveedor se siguen resolviendo por la categoría
            if provider_id:
                if str(provider_id) != str(provider.pk):
                    continue
            elif (address.get('address[category]') or '') != (provider.category or ''):
                continue
            if row_id in (None, '', 'null', 'undefined', 'None'):
                rows = self._fetch(provider, provider.find_by_text_query, (text,))
            else:
                # El id distingue los nombres repetidos; el texto es lo que garantiza la firma (access.py)
                rows = self._fetch(provider, provider.find_query, (str(row_id), text))
            if rows:
                return self._result(provider, rows[0])
        return {}

    def reverse(self, coordinate, exactly_one, language):
        # Las coordenadas llegan de la petición: siempre como números y como parámetros de la consulta
        lng, lat = float(coordinate[0]), float(coordinate[1])
        if not (math.isfinite(lat) and math.isfinite(lng)):
            raise ValueError('Invalid coordinates')
        return [self._result(provider, row) for provider in self.providers
                for row in self._fetch(provider, provider.reverse_query, (lng, lat))]
