# -*- coding: utf-8 -*-
'''
    gvSIG Online.
    Copyright (C) 2010-2026 SCOLAB.

    Agrupación por áreas (estilo 'AG' de gvsigol_symbology, ver area_aggregation.py):
    valor agregado de los puntos de una capa por cada zona (región, municipio...) de un nivel,
    con los filtros del visor y los permisos de lectura de las dos capas. Devuelve las zonas
    en GeoJSON, simplificadas para la resolución del mapa, y los cortes de clase.
'''

import hashlib
import json
import logging
import math
import re

from django.core.cache import cache
from django.http.response import JsonResponse
from psycopg2 import sql as sqlbuilder
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from gvsigol_plugin_baseapi.validation import Validation, HttpException
from gvsigol_plugin_featureapi import serializers as feature_serializers
from gvsigol_plugin_featureapi.api_stats import _build_where, _build_permission_where
from gvsigol_services.models import Layer
from gvsigol_symbology import area_aggregation as ag

LOGGER = logging.getLogger(__name__)

SRS_RE = re.compile(r'^EPSG:(\d{4,6})$', re.IGNORECASE)
GEOM_CACHE_SECONDS = 600
VALUES_CACHE_SECONDS = 60
STATEMENT_TIMEOUT_MS = 30000

AGG_SQL = {
    'count': 'COUNT(*)',
    'sum': 'SUM(p.{v})',
    'avg': 'AVG(p.{v})',
    'min': 'MIN(p.{v})',
    'max': 'MAX(p.{v})',
}


def _hash(*parts):
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:40]


def _number(value):
    if value is None:
        return None
    value = float(value)
    if math.isnan(value) or math.isinf(value):
        return None
    return int(value) if value == int(value) else value


def _resolution_bucket(resolution):
    '''Potencia de 2 inmediatamente inferior: varias resoluciones comparten geometrías.'''
    if resolution is None or resolution <= 0:
        return None
    return 2.0 ** math.floor(math.log2(resolution))


def _parse_body(request):
    data = request.data
    if not isinstance(data, dict):
        raise HttpException(400, "Invalid body")
    try:
        config = ag.normalize(data.get('aggregation'))
    except ag.AggregationError as e:
        raise HttpException(400, str(e))
    try:
        level = int(data.get('level', 0))
    except (TypeError, ValueError):
        raise HttpException(400, "Bad parameter level")
    if level < 0 or level >= len(config['levels']):
        raise HttpException(400, "Bad parameter level")
    if ag.is_cluster(config['levels'][level]):
        # La agrupación de puntos la pinta GeoServer, no tiene zonas
        raise HttpException(400, "Bad parameter level")
    filter_obj = data.get('filter')
    if isinstance(filter_obj, str) and filter_obj:
        try:
            filter_obj = json.loads(filter_obj)
        except ValueError:
            raise HttpException(400, "Bad parameter filter")
    if filter_obj in ('', {}):
        filter_obj = None
    if filter_obj is not None and (not isinstance(filter_obj, dict) or not filter_obj.get('filterQueries')):
        filter_obj = None
    match = SRS_RE.match(str(data.get('srs') or 'EPSG:3857'))
    if not match:
        raise HttpException(400, "Bad parameter srs")
    srid = int(match.group(1))
    resolution = data.get('resolution')
    try:
        resolution = float(resolution) if resolution not in (None, '') else None
    except (TypeError, ValueError):
        raise HttpException(400, "Bad parameter resolution")
    return config, level, filter_obj, srid, resolution


def check_config_allowed(request, layer, config, level_index, normalize_fn=None):
    """
    Quien puede gestionar la capa previsualiza cualquier configuración (editor de estilos); el resto
    solo la de los estilos guardados de la capa (ag.is_saved_level). Sin esa función (gvsigol sin
    actualizar) no se comprueba nada, como antes.
    """
    is_saved_level = getattr(ag, 'is_saved_level', None)
    if is_saved_level is None:
        return
    user = getattr(request, 'user', None)
    if user is not None and user.is_authenticated:
        from gvsigol_services import utils as services_utils
        if services_utils.can_manage_layer(request, layer):
            return
    if not is_saved_level(layer, config, level_index, normalize_fn=normalize_fn):
        raise HttpException(403, "The configuration is not one of the layer styles")


class AreaAggregationView(APIView):
    '''
    POST {aggregation, level, filter, srs, resolution} -> zonas del nivel con su valor y cortes.
    Mismos permisos que la API de estadísticas (lectura de la capa de puntos y de la de zonas,
    con sus restricciones CQL).
    '''
    permission_classes = [AllowAny]

    def post(self, request, lyr_id):
        validation = Validation(request)
        try:
            config, level_index, filter_obj, srid, resolution = _parse_body(request)
            restrictions = validation.check_read_restrictions(lyr_id)
            layer = Layer.objects.select_related('datastore').get(id=int(lyr_id))
            check_config_allowed(request, layer, config, level_index)
            level = config['levels'][level_index]
            zone_restrictions = validation.check_read_restrictions(level['zone_layer_id'])
            try:
                resolved = ag.resolve(request, layer, config, levels=[level_index])
            except ag.AggregationForbidden as e:
                raise HttpException(403, str(e))
            except ag.AggregationError as e:
                raise HttpException(400, str(e))
            query = _Query(layer, config, level, resolved, restrictions.get('cql_filter_read'),
                           zone_restrictions.get('cql_filter_read'))
            return JsonResponse(query.run(level_index, filter_obj, srid, resolution))
        except Layer.DoesNotExist:
            return JsonResponse({'error': "Layer NOT found"}, status=404)
        except HttpException as e:
            return JsonResponse({'error': e.msg}, status=e.code)
        except Exception:
            LOGGER.exception("Area aggregation error")
            return JsonResponse({'error': "Features cannot be aggregated"}, status=400)


class _Query(object):

    def __init__(self, layer, config, level, resolved, point_cql, zone_cql):
        self.layer = layer
        self.config = config
        self.level = level
        self.point = resolved['point']
        self.zone = resolved['levels'][config['levels'].index(level)]
        self.point_cql = point_cql
        self.zone_cql = zone_cql
        self.serializer = feature_serializers.FeatureSerializer()

    # --- SQL ---

    def _point_geom(self):
        return self.point['info']['geom']

    def _zone_geom(self):
        return self.zone['info']['geom']

    def _points_sub(self, con, filter_obj):
        geom = self._point_geom()
        where = _build_where(self.serializer, con, self.point['schema'], self.point['table'], [geom['column']],
                             None, False, None, filter_obj, self.point_cql)
        return sqlbuilder.SQL("(SELECT * FROM {schema}.{table}{where})").format(
            schema=sqlbuilder.Identifier(self.point['schema']),
            table=sqlbuilder.Identifier(self.point['table']),
            where=where if where is not None else sqlbuilder.SQL(''))

    def _zones_sub(self):
        where = _build_permission_where(self.serializer, self.zone_cql)
        return sqlbuilder.SQL("(SELECT * FROM {schema}.{table}{where})").format(
            schema=sqlbuilder.Identifier(self.zone['schema']),
            table=sqlbuilder.Identifier(self.zone['table']),
            where=where if where is not None else sqlbuilder.SQL(''))

    def _agg(self):
        value_field = self.config.get('value_field')
        template = AGG_SQL[self.config['operation']]
        if value_field:
            return sqlbuilder.SQL(template.replace('{v}', '{v}')).format(v=sqlbuilder.Identifier(value_field))
        return sqlbuilder.SQL(template)

    def _values_sql(self, con, filter_obj):
        '''(clave de zona, valor, nº de puntos) por zona con puntos.'''
        points = self._points_sub(con, filter_obj)
        agg = self._agg()
        if self.level.get('point_key'):
            # Unión por campo: basta con agrupar los puntos por su clave
            return sqlbuilder.SQL(
                "SELECT p.{pk}::text AS k, {agg} AS v, COUNT(*) AS n FROM {points} AS p "
                "WHERE p.{pk} IS NOT NULL GROUP BY 1"
            ).format(pk=sqlbuilder.Identifier(self.level['point_key']), agg=agg, points=points)
        pgeom = sqlbuilder.SQL('p.{g}').format(g=sqlbuilder.Identifier(self._point_geom()['column']))
        zgeom = sqlbuilder.SQL('z.{g}').format(g=sqlbuilder.Identifier(self._zone_geom()['column']))
        psrid, zsrid = self._point_geom()['srid'], self._zone_geom()['srid']
        if psrid and zsrid and psrid != zsrid:
            pgeom = sqlbuilder.SQL('ST_Transform({g}, {s})').format(g=pgeom, s=sqlbuilder.Literal(zsrid))
        if self.level.get('spatial_relation') == 'within':
            cond = sqlbuilder.SQL('ST_Within({p}, {z})').format(p=pgeom, z=zgeom)
        else:
            cond = sqlbuilder.SQL('ST_Intersects({z}, {p})').format(p=pgeom, z=zgeom)
        return sqlbuilder.SQL(
            "SELECT z.{zk}::text AS k, {agg} AS v, COUNT(*) AS n FROM {zones} AS z "
            "JOIN {points} AS p ON {cond} WHERE z.{zk} IS NOT NULL GROUP BY 1"
        ).format(zk=sqlbuilder.Identifier(self.level['zone_key']), agg=agg, zones=self._zones_sub(),
                 points=points, cond=cond)

    def _total_sql(self, con, filter_obj):
        return sqlbuilder.SQL("SELECT {agg}, COUNT(*) FROM {points} AS p").format(
            agg=self._agg(), points=self._points_sub(con, filter_obj))

    def _geometries_sql(self, srid, bucket, geographic):
        zgeom = sqlbuilder.SQL('z.{g}').format(g=sqlbuilder.Identifier(self._zone_geom()['column']))
        geom = sqlbuilder.SQL('ST_Transform({g}, {s})').format(g=zgeom, s=sqlbuilder.Literal(srid))
        if bucket:
            geom = sqlbuilder.SQL('ST_SimplifyPreserveTopology({g}, {t})').format(
                g=geom, t=sqlbuilder.Literal(bucket * 0.5))
        label = self.level.get('label_field') or self.level['zone_key']
        return sqlbuilder.SQL(
            "SELECT z.{zk}::text, z.{lbl}::text, ST_AsGeoJSON({geom}, {digits}) FROM {zones} AS z "
            "WHERE z.{zk} IS NOT NULL AND z.{g} IS NOT NULL"
        ).format(zk=sqlbuilder.Identifier(self.level['zone_key']), lbl=sqlbuilder.Identifier(label),
                 geom=geom, digits=sqlbuilder.Literal(7 if geographic else 2), zones=self._zones_sub(),
                 g=sqlbuilder.Identifier(self._zone_geom()['column']))

    # --- Ejecución ---

    def _level_key(self):
        return [self.layer.id, self.config['operation'], self.config.get('value_field'),
                {k: self.level.get(k) for k in ('zone_layer_id', 'zone_key', 'point_key', 'spatial_relation',
                                                'label_field')},
                self.point_cql, self.zone_cql]

    def _values(self, con, filter_obj):
        key = 'gvsigol:area_aggregation:values:' + _hash(self._level_key(), filter_obj)
        cached = cache.get(key)
        if cached is not None:
            return cached
        con.cursor.execute(self._values_sql(con, filter_obj))
        values = {row[0]: (_number(row[1]), int(row[2])) for row in con.cursor.fetchall()}
        cache.set(key, values, VALUES_CACHE_SECONDS)
        return values

    def _geometries(self, con, srid, bucket):
        key = 'gvsigol:area_aggregation:geom:' + _hash(
            self.level.get('zone_layer_id'), self.level['zone_key'], self.level.get('label_field'), self.zone_cql,
            srid, bucket)
        cached = cache.get(key)
        if cached is not None:
            return cached
        con.cursor.execute("SELECT proj4text FROM spatial_ref_sys WHERE srid = %s", [srid])
        row = con.cursor.fetchone()
        if not row:
            raise HttpException(400, "Unknown srs")
        geographic = 'longlat' in (row[0] or '')
        con.cursor.execute(self._geometries_sql(srid, bucket, geographic))
        zones = [(r[0], r[1], r[2]) for r in con.cursor.fetchall()]
        cache.set(key, zones, GEOM_CACHE_SECONDS)
        return zones

    def _zone_value(self, values, key):
        value, count = values.get(key, (None, 0))
        if value is None and self.config['operation'] in ('count', 'sum'):
            value = 0
        return value, count

    def run(self, level_index, filter_obj, srid, resolution):
        bucket = _resolution_bucket(resolution)
        con, _params = self.layer.datastore.get_db_connection()
        try:
            con.cursor.execute("SET statement_timeout = %s", [STATEMENT_TIMEOUT_MS])
            zones = self._geometries(con, srid, bucket)
            values = self._values(con, filter_obj)
            cls = self.config['classification']
            if cls['breaks_mode'] == 'fixed' and filter_obj is not None:
                base = self._values(con, None)
            else:
                base = values
            keys = {z[0] for z in zones}
            base_values = [self._zone_value(base, k)[0] for k in keys]
            breaks = ag.compute_breaks(base_values, cls['method'], cls['classes'])
            con.cursor.execute(self._total_sql(con, filter_obj))
            total_row = con.cursor.fetchone()
        finally:
            try:
                con.close()
            except Exception:
                pass
        features = []
        for key, label, geojson in zones:
            value, count = self._zone_value(values, key)
            features.append({
                'type': 'Feature',
                'id': key,
                'geometry': json.loads(geojson) if geojson else None,
                'properties': {'key': key, 'label': label if label is not None else key, 'value': value,
                               'count': count},
            })
        return {
            'level': level_index,
            'operation': self.config['operation'],
            'breaks': breaks,
            'breaks_mode': self.config['classification']['breaks_mode'],
            'total': _number(total_row[0]) if total_row else None,
            'count': int(total_row[1]) if total_row else 0,
            'filtered': filter_obj is not None,
            'features': {'type': 'FeatureCollection', 'features': features},
        }
