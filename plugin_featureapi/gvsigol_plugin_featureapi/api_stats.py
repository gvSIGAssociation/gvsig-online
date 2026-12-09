# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2026 SCOLAB.

    Feature attribute statistics / aggregation API for charts.
'''

from __future__ import unicode_literals

import json
import logging
import re

from django.http.response import JsonResponse
from drf_yasg.utils import swagger_auto_schema
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView
from psycopg2 import sql as sqlbuilder

from gvsigol_plugin_baseapi.validation import Validation, HttpException
from gvsigol_plugin_featureapi import serializers as feature_serializers
from gvsigol_plugin_featureapi import util
from gvsigol_plugin_featureapi import settings as feature_settings
from gvsigol_services.models import Layer
from gvsigol_services import utils as services_utils

LOGGER = logging.getLogger(__name__)

VALID_MODES = ('total', 'group', 'series', 'join_attr', 'join_spatial')
VALID_OPERATIONS = ('sum', 'avg', 'median', 'min', 'max', 'count')
VALID_ORDER_BY = ('value_desc', 'value_asc', 'label_asc')
VALID_SPATIAL_RELATIONS = ('within', 'intersects')

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

NUMERIC_TYPES = {
    'smallint', 'integer', 'bigint', 'decimal', 'numeric',
    'real', 'double precision', 'float', 'float4', 'float8',
    'money', 'smallserial', 'serial', 'bigserial',
}

SAFE_IDENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def _parse_bool_param(request, name, default=False):
    if name not in request.GET:
        return default
    raw = (request.GET.get(name) or '').strip().lower()
    if raw in ('true', '1', 'yes'):
        return True
    if raw in ('false', '0', 'no'):
        return False
    raise HttpException(400, "Bad parameter {0}. The value must be true or false".format(name))


def _parse_int_param(request, name, default, minimum=1, maximum=None):
    if name not in request.GET:
        return default
    try:
        value = int(request.GET.get(name))
    except (TypeError, ValueError):
        raise HttpException(400, "Bad parameter {0}. The value must be an integer".format(name))
    if value < minimum:
        raise HttpException(400, "Bad parameter {0}. Minimum is {1}".format(name, minimum))
    if maximum is not None and value > maximum:
        raise HttpException(400, "Bad parameter {0}. Maximum is {1}".format(name, maximum))
    return value


def _require_param(request, name, allowed=None):
    value = (request.GET.get(name) or '').strip()
    if not value:
        raise HttpException(400, "Missing required parameter {0}".format(name))
    if allowed is not None and value not in allowed:
        raise HttpException(400, "Bad parameter {0}. Allowed: {1}".format(name, ", ".join(allowed)))
    return value


def _optional_param(request, name, allowed=None, default=None):
    if name not in request.GET or request.GET.get(name) in (None, ''):
        return default
    value = request.GET.get(name).strip()
    if allowed is not None and value not in allowed:
        raise HttpException(400, "Bad parameter {0}. Allowed: {1}".format(name, ", ".join(allowed)))
    return value


def _validate_ident(field_name, label='field'):
    if not field_name or not SAFE_IDENT.match(field_name):
        raise HttpException(400, "Invalid {0} name".format(label))
    return field_name


def _field_type_map(con, schema, table):
    """
    Returns {column_name: data_type.lower()} for the table.
    Compatible with Introspect.get_fields_info (list of dicts) and tuple rows.
    """
    info = con.get_fields_info(table, schema=schema)
    result = {}
    for row in info or []:
        name = None
        dtype = ''
        if isinstance(row, dict):
            name = row.get('name')
            dtype = (row.get('type') or '').lower()
        else:
            try:
                name = row[1]
                dtype = (row[2] or '').lower()
            except Exception:
                continue
        if name:
            result[name] = dtype
    if not result:
        for name in con.get_fields(table, schema=schema) or []:
            result[name] = ''
    return result


def _assert_column(field_map, field_name, label='field'):
    _validate_ident(field_name, label)
    if field_name not in field_map:
        raise HttpException(400, "Unknown {0}: {1}".format(label, field_name))
    return field_name


def _assert_numeric(field_map, field_name, label='value_field'):
    _assert_column(field_map, field_name, label)
    dtype = (field_map.get(field_name) or '').lower()
    if dtype and dtype not in NUMERIC_TYPES and 'int' not in dtype and 'numeric' not in dtype and 'double' not in dtype and 'real' not in dtype and 'decimal' not in dtype and 'float' not in dtype:
        raise HttpException(400, "Field {0} is not numeric (type={1})".format(field_name, dtype))
    return field_name


def _agg_sql(operation, value_field):
    col = sqlbuilder.Identifier(value_field) if value_field else None
    if operation == 'count':
        return sqlbuilder.SQL('COUNT(*)')
    if operation == 'sum':
        return sqlbuilder.SQL('SUM({col})').format(col=col)
    if operation == 'avg':
        return sqlbuilder.SQL('AVG({col})').format(col=col)
    if operation == 'min':
        return sqlbuilder.SQL('MIN({col})').format(col=col)
    if operation == 'max':
        return sqlbuilder.SQL('MAX({col})').format(col=col)
    if operation == 'median':
        return sqlbuilder.SQL('percentile_cont(0.5) WITHIN GROUP (ORDER BY {col})').format(col=col)
    raise HttpException(400, "Unsupported operation")


def _order_sql(order_by, label_expr, value_expr):
    if order_by == 'value_asc':
        return sqlbuilder.SQL('ORDER BY {value} ASC NULLS LAST').format(value=value_expr)
    if order_by == 'label_asc':
        return sqlbuilder.SQL('ORDER BY {label} ASC NULLS LAST').format(label=label_expr)
    return sqlbuilder.SQL('ORDER BY {value} DESC NULLS LAST').format(value=value_expr)


def _append_where(where, condition):
    """Append AND condition to an existing WHERE clause (or create WHERE). where may be None."""
    if where is None:
        return sqlbuilder.SQL(" WHERE {condition}").format(condition=condition)
    return sqlbuilder.SQL("{where} AND {condition}").format(where=where, condition=condition)


def _build_where(serializer, con, schema, table, geom_cols, date, strict_search, text, filter_obj, cql_filter_read):
    parts = []
    if cql_filter_read:
        parts.append(serializer._get_cql_permissions_filter(cql_filter_read))
    if date is not None:
        date_val = str(date) + "+00"
        parts.append(sqlbuilder.SQL("({date_field} >= {date_val})").format(
            date_field=sqlbuilder.Identifier(feature_settings.DATE_FIELD),
            date_val=sqlbuilder.Literal(date_val),
        ))
    if filter_obj is not None:
        parts.append(serializer._get_filter_where(filter_obj))
    if text is not None:
        excluded = (geom_cols[:1] if geom_cols else []) + [
            'modified_by', 'feat_date_gvol', 'feat_version_gvol', 'last_modification'
        ]
        if strict_search:
            parts.append(serializer._get_strict_search_where(con, schema, table, text, exclude_cols=excluded))
        else:
            if serializer._exists_trigram_extension(con):
                parts.append(serializer._get_search_where_trigram(con, False, schema, table, text, exclude_cols=excluded))
                serializer._set_limit_trigram(con)
            else:
                parts.append(serializer._get_search_where_tsvector(con, schema, table, text, exclude_cols=excluded))
    if parts:
        return sqlbuilder.SQL(" WHERE {conditions}").format(conditions=sqlbuilder.SQL(" AND ").join(parts))
    return None


def _build_permission_where(serializer, cql_filter_read):
    """WHERE clause with only CQL read restrictions (for join subqueries)."""
    if not cql_filter_read:
        return None
    return sqlbuilder.SQL(" WHERE {condition}").format(
        condition=serializer._get_cql_permissions_filter(cql_filter_read)
    )


def _subquery_table(schema, table, where):
    where_sql = where if where is not None else sqlbuilder.SQL('')
    return sqlbuilder.SQL("(SELECT * FROM {schema}.{table}{where})").format(
        schema=sqlbuilder.Identifier(schema),
        table=sqlbuilder.Identifier(table),
        where=where_sql,
    )


def _to_number(value):
    if value is None:
        return None
    try:
        if isinstance(value, float):
            return value
        if isinstance(value, int):
            return value
        as_float = float(value)
        if as_float.is_integer():
            return int(as_float)
        return as_float
    except Exception:
        return value


def _label_str(value):
    if value is None:
        return None
    return str(value)


class FeatureStatsView(APIView):
    """
    Aggregate attribute statistics for a PostGIS layer.
    Enforces the same read restrictions (including CQL) as the feature list.
    """
    permission_classes = [AllowAny]

    @swagger_auto_schema(
        operation_id='get_feature_stats',
        operation_summary='Aggregate feature attribute statistics for charts',
        responses={
            400: "Bad parameters / wrong layer type / invalid fields",
            403: "The layer is not allowed to this user",
            404: "Layer NOT found / User NOT found",
        },
    )
    @action(detail=True, methods=['GET'])
    def get(self, request, lyr_id):
        validation = Validation(request)
        try:
            mode = _require_param(request, 'mode', VALID_MODES)
            operation = _optional_param(request, 'operation', VALID_OPERATIONS, default='count')
            value_field = _optional_param(request, 'value_field', default=None)
            group_by = _optional_param(request, 'group_by', default=None)
            label_field = _optional_param(request, 'label_field', default=None)
            order_by = _optional_param(request, 'order_by', VALID_ORDER_BY, default='value_desc')
            limit = _parse_int_param(request, 'limit', DEFAULT_LIMIT, minimum=1, maximum=MAX_LIMIT)
            related_layer_id = _optional_param(request, 'related_layer_id', default=None)
            principal_key = _optional_param(request, 'principal_key', default=None)
            related_key = _optional_param(request, 'related_key', default=None)
            spatial_relation = _optional_param(
                request, 'spatial_relation', VALID_SPATIAL_RELATIONS, default='within'
            )

            if operation != 'count' and not value_field:
                raise HttpException(400, "Parameter value_field is required for operation {0}".format(operation))
            if mode == 'group' and not group_by:
                raise HttpException(400, "Parameter group_by is required for mode=group")
            if mode == 'series':
                if not label_field:
                    raise HttpException(400, "Parameter label_field is required for mode=series")
                if operation == 'count':
                    raise HttpException(400, "mode=series does not support operation=count; use a numeric value_field")
                if not value_field:
                    raise HttpException(400, "Parameter value_field is required for mode=series")
            if mode == 'join_attr':
                if not related_layer_id:
                    raise HttpException(400, "Parameter related_layer_id is required for mode=join_attr")
                if not principal_key:
                    raise HttpException(400, "Parameter principal_key is required for mode=join_attr")
                if not related_key:
                    raise HttpException(400, "Parameter related_key is required for mode=join_attr")
                if not group_by:
                    raise HttpException(400, "Parameter group_by is required for mode=join_attr")
            if mode == 'join_spatial':
                if not related_layer_id:
                    raise HttpException(400, "Parameter related_layer_id is required for mode=join_spatial")
                if not group_by:
                    raise HttpException(400, "Parameter group_by is required for mode=join_spatial")

            date = util.get_param_date(request)
            strict_search = _parse_bool_param(request, 'strictsearch', False)
            text = request.GET.get('text') if 'text' in request.GET else None
            filter_obj = None
            if 'filter' in request.GET:
                try:
                    filter_obj = json.loads(request.GET['filter'])
                except Exception:
                    raise HttpException(400, "Bad parameter filter. The value must be a JSON string")

            # Permissions first: deny before revealing schema details.
            restrictions = validation.check_read_restrictions(lyr_id)
            cql_filter_read = restrictions.get('cql_filter_read')

            layer = Layer.objects.get(id=int(lyr_id))
            if layer.type != 'v_PostGIS':
                raise HttpException(400, "La capa no es del tipo correcto. Debería ser una capa PostGIS")

            if mode in ('join_attr', 'join_spatial'):
                related_restrictions = validation.check_read_restrictions(int(related_layer_id))
                related_cql = related_restrictions.get('cql_filter_read')
                related_layer = Layer.objects.get(id=int(related_layer_id))
                if related_layer.type != 'v_PostGIS':
                    raise HttpException(400, "La capa relacionada no es PostGIS")
                if getattr(layer, 'datastore_id', None) != getattr(related_layer, 'datastore_id', None):
                    raise HttpException(400, "Join layers must belong to the same datastore")

                serializer = feature_serializers.FeatureSerializer()
                i, table, schema = services_utils.get_db_connect_from_layer(layer)
                i_rel, rel_table, rel_schema = services_utils.get_db_connect_from_layer(related_layer)
                # Same datastore → reuse principal connection; close unused related handle.
                try:
                    if hasattr(i_rel, 'close'):
                        i_rel.close()
                except Exception:
                    pass

                with i as con:
                    geom_cols = con.get_geometry_columns(table, schema=schema) or []
                    field_map = _field_type_map(con, schema, table)
                    for geom in geom_cols:
                        field_map.pop(geom, None)

                    rel_geom_cols = con.get_geometry_columns(rel_table, schema=rel_schema) or []
                    rel_field_map = _field_type_map(con, rel_schema, rel_table)
                    for geom in rel_geom_cols:
                        rel_field_map.pop(geom, None)

                    _assert_column(field_map, group_by, 'group_by')
                    if mode == 'join_attr':
                        _assert_column(field_map, principal_key, 'principal_key')
                        _assert_column(rel_field_map, related_key, 'related_key')
                    if value_field:
                        _assert_numeric(rel_field_map, value_field, 'value_field')

                    # Principal-side filters (date/text/filter + CQL) apply to principal only
                    p_where_full = _build_where(
                        serializer, con, schema, table, geom_cols,
                        date, strict_search, text, filter_obj, cql_filter_read
                    )
                    r_where = _build_permission_where(serializer, related_cql)

                    if mode == 'join_attr':
                        payload = self._stats_join_attr(
                            con, schema, table, rel_schema, rel_table,
                            p_where_full, r_where, operation, value_field,
                            group_by, principal_key, related_key, order_by, limit
                        )
                        payload['join'] = {
                            'type': 'attr',
                            'principal_key': principal_key,
                            'related_key': related_key,
                        }
                    else:
                        if not geom_cols:
                            raise HttpException(400, "Principal layer has no geometry column")
                        if not rel_geom_cols:
                            raise HttpException(400, "Related layer has no geometry column")
                        payload = self._stats_join_spatial(
                            con, schema, table, rel_schema, rel_table,
                            p_where_full, r_where, operation, value_field,
                            group_by, geom_cols[0], rel_geom_cols[0],
                            spatial_relation, order_by, limit
                        )
                        payload['join'] = {
                            'type': 'spatial',
                            'relation': spatial_relation,
                        }

                    payload.update({
                        'mode': mode,
                        'operation': operation,
                        'value_field': value_field,
                        'group_by': group_by,
                        'label_field': None,
                        'unit': None,
                        'related_layer_id': int(related_layer_id),
                    })
                    result = {
                        'content': payload,
                        'links': [{'rel': 'self', 'href': request.get_full_path()}],
                    }
                    return JsonResponse(result, safe=False)

            serializer = feature_serializers.FeatureSerializer()
            i, table, schema = services_utils.get_db_connect_from_layer(layer)
            with i as con:
                geom_cols = con.get_geometry_columns(table, schema=schema) or []
                field_map = _field_type_map(con, schema, table)
                for geom in geom_cols:
                    field_map.pop(geom, None)

                if value_field:
                    _assert_numeric(field_map, value_field, 'value_field')
                if group_by:
                    _assert_column(field_map, group_by, 'group_by')
                if label_field:
                    _assert_column(field_map, label_field, 'label_field')

                where = _build_where(
                    serializer, con, schema, table, geom_cols,
                    date, strict_search, text, filter_obj, cql_filter_read
                )

                if mode == 'total':
                    payload = self._stats_total(con, schema, table, where, operation, value_field)
                elif mode == 'group':
                    payload = self._stats_group(
                        con, schema, table, where, operation, value_field,
                        group_by, order_by, limit
                    )
                else:
                    payload = self._stats_series(
                        con, schema, table, where, value_field,
                        label_field, order_by, limit
                    )

                payload.update({
                    'mode': mode,
                    'operation': operation,
                    'value_field': value_field,
                    'group_by': group_by if mode == 'group' else None,
                    'label_field': label_field if mode == 'series' else None,
                    'unit': None,
                })
                result = {
                    'content': payload,
                    'links': [{'rel': 'self', 'href': request.get_full_path()}],
                }
                return JsonResponse(result, safe=False)
        except Layer.DoesNotExist:
            return HttpException(404, "Layer NOT found").get_exception()
        except HttpException as e:
            return e.get_exception()
        except Exception as e:
            LOGGER.exception("Feature stats error")
            return HttpException(400, "Features cannot be aggregated. Unexpected error: {0}".format(e)).get_exception()

    def _stats_total(self, con, schema, table, where, operation, value_field):
        agg = _agg_sql(operation, value_field)
        # Exclude nulls for numeric aggregations (count keeps all rows)
        if operation != 'count' and value_field:
            where = _append_where(where, sqlbuilder.SQL("{col} IS NOT NULL").format(
                col=sqlbuilder.Identifier(value_field)
            ))

        where_sql = where if where is not None else sqlbuilder.SQL('')
        count_sql = sqlbuilder.SQL("SELECT COUNT(*) FROM {schema}.{table}{where}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            where=where_sql,
        )
        con.cursor.execute(count_sql)
        count_rows = con.cursor.fetchone()
        row_count = count_rows[0] if count_rows else 0

        query = sqlbuilder.SQL("SELECT {agg} FROM {schema}.{table}{where}").format(
            agg=agg,
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            where=where_sql,
        )
        con.cursor.execute(query)
        row = con.cursor.fetchone()
        value = _to_number(row[0]) if row else None
        return {
            'summary': {'value': value, 'count': row_count},
            'series': [],
            'truncated': False,
            'total_categories': 0,
        }

    def _stats_group(self, con, schema, table, where, operation, value_field, group_by, order_by, limit):
        agg = _agg_sql(operation, value_field)
        label_expr = sqlbuilder.SQL('{col}').format(col=sqlbuilder.Identifier(group_by))
        value_alias = sqlbuilder.SQL('agg_value')

        if operation != 'count' and value_field:
            where = _append_where(where, sqlbuilder.SQL("{col} IS NOT NULL").format(
                col=sqlbuilder.Identifier(value_field)
            ))

        where_sql = where if where is not None else sqlbuilder.SQL('')
        grouped = sqlbuilder.SQL(
            "SELECT {label} AS label, {agg} AS agg_value "
            "FROM {schema}.{table}{where} "
            "GROUP BY {label}"
        ).format(
            label=label_expr,
            agg=agg,
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            where=where_sql,
        )

        order = _order_sql(order_by, sqlbuilder.SQL('label'), value_alias)
        query = sqlbuilder.SQL(
            "WITH grouped AS ({grouped}), "
            "counted AS (SELECT label, agg_value, COUNT(*) OVER() AS total_categories FROM grouped) "
            "SELECT label, agg_value, total_categories FROM counted {order} LIMIT {limit}"
        ).format(
            grouped=grouped,
            order=order,
            limit=sqlbuilder.Literal(limit),
        )
        con.cursor.execute(query)
        rows = con.cursor.fetchall() or []
        total_categories = int(rows[0][2]) if rows else 0
        series = [{'label': _label_str(r[0]), 'value': _to_number(r[1])} for r in rows]
        truncated = total_categories > len(series)

        summary_value = None
        if operation == 'count':
            summary_value = sum((item['value'] or 0) for item in series)
            if truncated:
                # Prefer exact total rows under filter
                count_sql = sqlbuilder.SQL("SELECT COUNT(*) FROM {schema}.{table}{where}").format(
                    schema=sqlbuilder.Identifier(schema),
                    table=sqlbuilder.Identifier(table),
                    where=where_sql,
                )
                con.cursor.execute(count_sql)
                summary_value = con.cursor.fetchone()[0]
        elif series:
            summary_value = sum((item['value'] or 0) for item in series if item['value'] is not None)

        return {
            'summary': {'value': _to_number(summary_value), 'count': total_categories},
            'series': series,
            'truncated': truncated,
            'total_categories': total_categories,
        }

    def _stats_series(self, con, schema, table, where, value_field, label_field, order_by, limit):
        label_expr = sqlbuilder.SQL('{col}').format(col=sqlbuilder.Identifier(label_field))
        value_expr = sqlbuilder.SQL('{col}').format(col=sqlbuilder.Identifier(value_field))
        where = _append_where(where, sqlbuilder.SQL("{col} IS NOT NULL").format(
            col=sqlbuilder.Identifier(value_field)
        ))

        where_sql = where if where is not None else sqlbuilder.SQL('')
        count_sql = sqlbuilder.SQL("SELECT COUNT(*) FROM {schema}.{table}{where}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            where=where_sql,
        )
        con.cursor.execute(count_sql)
        total_categories = con.cursor.fetchone()[0] or 0

        order = _order_sql(order_by, sqlbuilder.SQL('label'), sqlbuilder.SQL('agg_value'))
        query = sqlbuilder.SQL(
            "SELECT {label} AS label, {value} AS agg_value "
            "FROM {schema}.{table}{where} {order} LIMIT {limit}"
        ).format(
            label=label_expr,
            value=value_expr,
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            where=where_sql,
            order=order,
            limit=sqlbuilder.Literal(limit),
        )
        con.cursor.execute(query)
        rows = con.cursor.fetchall() or []
        series = [{'label': _label_str(r[0]), 'value': _to_number(r[1])} for r in rows]
        return {
            'summary': {
                'value': _to_number(sum((item['value'] or 0) for item in series)),
                'count': total_categories,
            },
            'series': series,
            'truncated': total_categories > len(series),
            'total_categories': total_categories,
        }

    def _stats_join_attr(
        self, con, schema, table, rel_schema, rel_table,
        p_where, r_where, operation, value_field,
        group_by, principal_key, related_key, order_by, limit
    ):
        """
        Attribute join: principal.principal_key = related.related_key,
        group by principal.group_by, aggregate related.value_field.
        Keys are cast to text to tolerate code/type mismatches.
        """
        p_sub = _subquery_table(schema, table, p_where)
        r_sub = _subquery_table(rel_schema, rel_table, r_where)
        label_expr = sqlbuilder.SQL('p.{col}').format(col=sqlbuilder.Identifier(group_by))
        join_cond = sqlbuilder.SQL(
            "CAST(p.{p_key} AS text) = CAST(r.{r_key} AS text)"
        ).format(
            p_key=sqlbuilder.Identifier(principal_key),
            r_key=sqlbuilder.Identifier(related_key),
        )
        extra_where = sqlbuilder.SQL('')
        if operation != 'count' and value_field:
            extra_where = sqlbuilder.SQL(" WHERE r.{col} IS NOT NULL").format(
                col=sqlbuilder.Identifier(value_field)
            )

        agg_q = _agg_sql_qualified(operation, value_field, 'r')
        grouped = sqlbuilder.SQL(
            "SELECT {label} AS label, {agg} AS agg_value "
            "FROM {p_sub} AS p "
            "INNER JOIN {r_sub} AS r ON {join_cond}"
            "{extra_where} "
            "GROUP BY {label}"
        ).format(
            label=label_expr,
            agg=agg_q,
            p_sub=p_sub,
            r_sub=r_sub,
            join_cond=join_cond,
            extra_where=extra_where,
        )

        value_alias = sqlbuilder.SQL('agg_value')
        order = _order_sql(order_by, sqlbuilder.SQL('label'), value_alias)
        query = sqlbuilder.SQL(
            "WITH grouped AS ({grouped}), "
            "counted AS (SELECT label, agg_value, COUNT(*) OVER() AS total_categories FROM grouped) "
            "SELECT label, agg_value, total_categories FROM counted {order} LIMIT {limit}"
        ).format(
            grouped=grouped,
            order=order,
            limit=sqlbuilder.Literal(limit),
        )
        con.cursor.execute(query)
        rows = con.cursor.fetchall() or []
        total_categories = int(rows[0][2]) if rows else 0
        series = [{'label': _label_str(r[0]), 'value': _to_number(r[1])} for r in rows]
        truncated = total_categories > len(series)

        summary_value = None
        if operation == 'count':
            # Exact matched related rows
            count_sql = sqlbuilder.SQL(
                "SELECT COUNT(*) FROM {p_sub} AS p "
                "INNER JOIN {r_sub} AS r ON {join_cond}"
            ).format(p_sub=p_sub, r_sub=r_sub, join_cond=join_cond)
            con.cursor.execute(count_sql)
            summary_value = con.cursor.fetchone()[0]
        elif series:
            summary_value = sum((item['value'] or 0) for item in series if item['value'] is not None)

        return {
            'summary': {'value': _to_number(summary_value), 'count': total_categories},
            'series': series,
            'truncated': truncated,
            'total_categories': total_categories,
        }

    def _stats_join_spatial(
        self, con, schema, table, rel_schema, rel_table,
        p_where, r_where, operation, value_field,
        group_by, p_geom, r_geom, spatial_relation, order_by, limit
    ):
        """
        Spatial join:
          within     → ST_Within(related.geom, principal.geom)
          intersects → ST_Intersects(related.geom, principal.geom)
        Group by principal.group_by; aggregate related.value_field.
        """
        p_sub = _subquery_table(schema, table, p_where)
        r_sub = _subquery_table(rel_schema, rel_table, r_where)
        label_expr = sqlbuilder.SQL('p.{col}').format(col=sqlbuilder.Identifier(group_by))
        if spatial_relation == 'intersects':
            join_cond = sqlbuilder.SQL(
                "ST_Intersects(r.{r_geom}, p.{p_geom})"
            ).format(
                r_geom=sqlbuilder.Identifier(r_geom),
                p_geom=sqlbuilder.Identifier(p_geom),
            )
        else:
            join_cond = sqlbuilder.SQL(
                "ST_Within(r.{r_geom}, p.{p_geom})"
            ).format(
                r_geom=sqlbuilder.Identifier(r_geom),
                p_geom=sqlbuilder.Identifier(p_geom),
            )

        extra_where = sqlbuilder.SQL('')
        if operation != 'count' and value_field:
            extra_where = sqlbuilder.SQL(" WHERE r.{col} IS NOT NULL").format(
                col=sqlbuilder.Identifier(value_field)
            )

        agg_q = _agg_sql_qualified(operation, value_field, 'r')
        grouped = sqlbuilder.SQL(
            "SELECT {label} AS label, {agg} AS agg_value "
            "FROM {p_sub} AS p "
            "INNER JOIN {r_sub} AS r ON {join_cond}"
            "{extra_where} "
            "GROUP BY {label}"
        ).format(
            label=label_expr,
            agg=agg_q,
            p_sub=p_sub,
            r_sub=r_sub,
            join_cond=join_cond,
            extra_where=extra_where,
        )

        value_alias = sqlbuilder.SQL('agg_value')
        order = _order_sql(order_by, sqlbuilder.SQL('label'), value_alias)
        query = sqlbuilder.SQL(
            "WITH grouped AS ({grouped}), "
            "counted AS (SELECT label, agg_value, COUNT(*) OVER() AS total_categories FROM grouped) "
            "SELECT label, agg_value, total_categories FROM counted {order} LIMIT {limit}"
        ).format(
            grouped=grouped,
            order=order,
            limit=sqlbuilder.Literal(limit),
        )
        con.cursor.execute(query)
        rows = con.cursor.fetchall() or []
        total_categories = int(rows[0][2]) if rows else 0
        series = [{'label': _label_str(r[0]), 'value': _to_number(r[1])} for r in rows]
        truncated = total_categories > len(series)

        summary_value = None
        if operation == 'count':
            count_sql = sqlbuilder.SQL(
                "SELECT COUNT(*) FROM {p_sub} AS p "
                "INNER JOIN {r_sub} AS r ON {join_cond}"
            ).format(p_sub=p_sub, r_sub=r_sub, join_cond=join_cond)
            con.cursor.execute(count_sql)
            summary_value = con.cursor.fetchone()[0]
        elif series:
            summary_value = sum((item['value'] or 0) for item in series if item['value'] is not None)

        return {
            'summary': {'value': _to_number(summary_value), 'count': total_categories},
            'series': series,
            'truncated': truncated,
            'total_categories': total_categories,
        }


def _agg_sql_qualified(operation, value_field, alias):
    """Aggregate expression with table/subquery alias (e.g. r.\"habitantes\")."""
    if operation == 'count':
        return sqlbuilder.SQL('COUNT(*)')
    col = sqlbuilder.SQL('{alias}.{col}').format(
        alias=sqlbuilder.SQL(alias),
        col=sqlbuilder.Identifier(value_field),
    )
    if operation == 'sum':
        return sqlbuilder.SQL('SUM({col})').format(col=col)
    if operation == 'avg':
        return sqlbuilder.SQL('AVG({col})').format(col=col)
    if operation == 'min':
        return sqlbuilder.SQL('MIN({col})').format(col=col)
    if operation == 'max':
        return sqlbuilder.SQL('MAX({col})').format(col=col)
    if operation == 'median':
        return sqlbuilder.SQL('percentile_cont(0.5) WITHIN GROUP (ORDER BY {col})').format(col=col)
    raise HttpException(400, "Unsupported operation")
