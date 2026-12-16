# -*- coding: utf-8 -*-
'''
    gvSIG Online.
    Copyright (C) 2010-2026 SCOLAB.

    Coropletas multiescala (estilo 'MS' de gvsigol_symbology, ver multiscale.py): polígonos de
    la capa de un nivel con el valor de su campo y los cortes de clase del nivel, en GeoJSON
    simplificado para la resolución del mapa. Mismo formato de respuesta que area-aggregation/,
    así que el visor pinta los dos con la misma capa compañera.

    No aplica el filtro del visor: es de la capa del estilo y los niveles son otras capas. Sí
    los permisos de lectura (con sus restricciones CQL) de la capa del estilo y de la del nivel.
'''

import json
import logging

from django.core.cache import cache
from django.http.response import JsonResponse
from psycopg2 import sql as sqlbuilder
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from gvsigol_plugin_baseapi.validation import Validation, HttpException
from gvsigol_plugin_featureapi import serializers as feature_serializers
from gvsigol_plugin_featureapi.api_area_aggregation import (SRS_RE, GEOM_CACHE_SECONDS, STATEMENT_TIMEOUT_MS,
                                                             _hash, _number, _resolution_bucket,
                                                             check_config_allowed)
from gvsigol_plugin_featureapi.api_stats import _build_permission_where
from gvsigol_services.models import Layer
from gvsigol_symbology import area_aggregation as ag
from gvsigol_symbology import multiscale

LOGGER = logging.getLogger(__name__)


def _parse_body(request):
    data = request.data
    if not isinstance(data, dict):
        raise HttpException(400, "Invalid body")
    try:
        config = multiscale.normalize(data.get('aggregation'))
    except ag.AggregationError as e:
        raise HttpException(400, str(e))
    try:
        level = int(data.get('level', 0))
    except (TypeError, ValueError):
        raise HttpException(400, "Bad parameter level")
    if level < 0 or level >= len(config['levels']) or config['levels'][level]['type'] != multiscale.LEVEL_LAYER:
        # El nivel de la propia capa lo pinta GeoServer
        raise HttpException(400, "Bad parameter level")
    match = SRS_RE.match(str(data.get('srs') or 'EPSG:3857'))
    if not match:
        raise HttpException(400, "Bad parameter srs")
    resolution = data.get('resolution')
    try:
        resolution = float(resolution) if resolution not in (None, '') else None
    except (TypeError, ValueError):
        raise HttpException(400, "Bad parameter resolution")
    return config, level, int(match.group(1)), resolution


class MultiscaleView(APIView):
    '''POST {aggregation (configuración MS), level, srs, resolution} -> polígonos del nivel y cortes.'''
    permission_classes = [AllowAny]

    def post(self, request, lyr_id):
        validation = Validation(request)
        try:
            config, level_index, srid, resolution = _parse_body(request)
            validation.check_read_restrictions(lyr_id)
            layer = Layer.objects.select_related('datastore').get(id=int(lyr_id))
            check_config_allowed(request, layer, config, level_index, normalize_fn=multiscale.normalize)
            level = config['levels'][level_index]
            restrictions = validation.check_read_restrictions(level['layer_id'])
            try:
                resolved = multiscale.resolve(request, layer, config, levels=[level_index])[level_index]
            except ag.AggregationForbidden as e:
                raise HttpException(403, str(e))
            except ag.AggregationError as e:
                raise HttpException(400, str(e))
            return JsonResponse(_run(config, level_index, resolved, restrictions.get('cql_filter_read'),
                                     srid, resolution))
        except Layer.DoesNotExist:
            return JsonResponse({'error': "Layer NOT found"}, status=404)
        except HttpException as e:
            return JsonResponse({'error': e.msg}, status=e.code)
        except Exception:
            LOGGER.exception("Multiscale choropleth error")
            return JsonResponse({'error': "Features cannot be read"}, status=400)


def _features(resolved, level, cql, srid, bucket):
    '''[(valor, etiqueta, GeoJSON)] del nivel (en caché: los datos de estas capas cambian poco).'''
    key = 'gvsigol:multiscale:' + _hash(resolved['layer'].id, level['value_field'], level.get('label_field'), cql,
                                        srid, bucket)
    cached = cache.get(key)
    if cached is not None:
        return cached
    layer, info = resolved['layer'], resolved['info']
    serializer = feature_serializers.FeatureSerializer()
    where = _build_permission_where(serializer, cql)
    con, _params = layer.datastore.get_db_connection()
    try:
        con.cursor.execute("SET statement_timeout = %s", [STATEMENT_TIMEOUT_MS])
        con.cursor.execute("SELECT proj4text FROM spatial_ref_sys WHERE srid = %s", [srid])
        row = con.cursor.fetchone()
        if not row:
            raise HttpException(400, "Unknown srs")
        geographic = 'longlat' in (row[0] or '')
        g = sqlbuilder.Identifier(info['geom']['column'])
        geom = sqlbuilder.SQL('ST_Transform(z.{g}, {s})').format(g=g, s=sqlbuilder.Literal(srid))
        if bucket:
            geom = sqlbuilder.SQL('ST_SimplifyPreserveTopology({g}, {t})').format(g=geom, t=sqlbuilder.Literal(bucket * 0.5))
        label = level.get('label_field')
        con.cursor.execute(sqlbuilder.SQL(
            "SELECT z.{v}, {lbl}, ST_AsGeoJSON({geom}, {digits}) FROM (SELECT * FROM {t}{where}) AS z "
            "WHERE z.{g} IS NOT NULL"
        ).format(v=sqlbuilder.Identifier(level['value_field']),
                 lbl=sqlbuilder.SQL('z.{l}::text').format(l=sqlbuilder.Identifier(label)) if label else sqlbuilder.SQL('NULL'),
                 geom=geom, digits=sqlbuilder.Literal(7 if geographic else 2),
                 t=sqlbuilder.Identifier(resolved['schema'], resolved['table']),
                 where=where if where is not None else sqlbuilder.SQL(''), g=g))
        rows = [(_number(r[0]), r[1], r[2]) for r in con.cursor.fetchall()]
    finally:
        try:
            con.close()
        except Exception:
            pass
    cache.set(key, rows, GEOM_CACHE_SECONDS)
    return rows


def _run(config, level_index, resolved, cql, srid, resolution):
    level = config['levels'][level_index]
    rows = _features(resolved, level, cql, srid, _resolution_bucket(resolution))
    cls = config['classification']
    breaks = ag.compute_breaks([r[0] for r in rows], cls['method'], cls['classes'])
    features = []
    for i, (value, label, geojson) in enumerate(rows):
        features.append({
            'type': 'Feature', 'id': i,
            'geometry': json.loads(geojson) if geojson else None,
            'properties': {'key': str(i), 'label': label, 'value': value},
        })
    return {
        'level': level_index,
        'kind': multiscale.KIND,
        'value_field': level['value_field'],
        'breaks': breaks,
        'breaks_mode': 'fixed',
        'features': {'type': 'FeatureCollection', 'features': features},
    }
