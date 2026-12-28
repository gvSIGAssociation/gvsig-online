# -*- coding: utf-8 -*-
"""
API for one-shot calculated attributes on PostGIS layers.
"""
from __future__ import unicode_literals

import ast
import datetime
import decimal
import functools
import json
import logging
import math
import re

from django.db import transaction
from django.http import HttpResponseForbidden, JsonResponse
from django.utils import translation
from django.utils.translation import gettext as _
from psycopg2 import sql as sqlbuilder
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated

from gvsigol import settings
from gvsigol_core.public_api.throttling import ClientAnonRateThrottle, client_key
from gvsigol_core.format_conversion.service import setting as conversion_setting
from gvsigol_core.models import ProjectLayerGroup
from gvsigol_services import geographic_servers, utils
from gvsigol_services.backend_geoserver import _valid_sql_name_regex
from gvsigol_services.formula_utils import (
    FormulaError, compile_formula, preview_units, validate_identifier)
from gvsigol_services.models import Layer
from gvsigol_services.unit_catalog import (
    dimension_label, find_unit_code, suggest_result_unit)

logger = logging.getLogger(__name__)

_NUMERIC_TYPES = {
    'smallint', 'integer', 'bigint', 'decimal', 'numeric',
    'real', 'double precision', 'float4', 'float8', 'int2', 'int4', 'int8',
}


def _ui_language(view):
    """
    Answer in the language chosen in the viewer. The SPA sends it as the
    first Accept-Language entry; it must win over the django_language cookie
    (set from the admin panel), which LocaleMiddleware would otherwise prefer.
    """
    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        header = request.META.get('HTTP_ACCEPT_LANGUAGE', '')
        lang = header.split(',')[0].split(';')[0].strip()
        try:
            lang = translation.get_supported_language_variant(lang) if lang else None
        except LookupError:
            lang = None
        if not lang:
            return view(request, *args, **kwargs)
        with translation.override(lang):
            return view(request, *args, **kwargs)
    return wrapper


def _json_error(message, status=400, extra=None):
    payload = {'status': 'error', 'message': message}
    if extra:
        payload.update(extra)
    return JsonResponse(payload, status=status)


def _one_to_many_hint(join_sources):
    """Aliases the frontend should aggregate, surfaced together with errors."""
    if not join_sources:
        return None
    aliases = [
        alias for alias, meta in join_sources.items() if meta.get('is_many')
    ]
    return {'one_to_many_aliases': aliases} if aliases else None


def _parse_json_body(request):
    # DRF already parsed the payload according to the content type
    parsed = getattr(request, 'data', None)
    if isinstance(parsed, dict):
        data = dict(parsed)
    elif request.content_type and 'application/json' in request.content_type:
        try:
            return json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            raise FormulaError(_('Invalid JSON body'))
    else:
        # form-encoded fallback
        data = {}
        for key in request.POST:
            data[key] = request.POST.get(key)
    if 'field_units' in data and isinstance(data['field_units'], str):
        try:
            data['field_units'] = json.loads(data['field_units'])
        except ValueError:
            data['field_units'] = {}
    if 'sources' in data and isinstance(data['sources'], str):
        try:
            data['sources'] = json.loads(data['sources'])
        except ValueError:
            data['sources'] = []
    return data


def _layer_params(layer):
    return json.loads(layer.datastore.connection_params)


def _same_connection(layer_a, layer_b):
    pa = _layer_params(layer_a)
    pb = _layer_params(layer_b)
    return (
        pa.get('host') == pb.get('host')
        and str(pa.get('port')) == str(pb.get('port'))
        and pa.get('database') == pb.get('database')
    )


def _project_layer_ids(project_id):
    """Return the layers that actually belong to the requested project TOC."""
    try:
        project_id = int(project_id)
    except (TypeError, ValueError):
        raise FormulaError(_('Invalid or missing project'))
    group_ids = ProjectLayerGroup.objects.filter(
        project_id=project_id
    ).values_list('layer_group_id', flat=True)
    return set(Layer.objects.filter(
        layer_group_id__in=group_ids
    ).values_list('id', flat=True))


def _ensure_layers_in_project(project_layer_ids, *layers):
    if any(layer.id not in project_layer_ids for layer in layers):
        raise FormulaError(_('All participating layers must belong to the current project'))


def _request_user(request):
    """
    The authenticated principal of this request. Permissions must never be
    resolved from the request itself: the role claims are read from the Django
    session, which may belong to a different login when the frontend
    authenticates with a bearer token.
    """
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        raise PermissionError(_('Not authorized'))
    return user


def _can_read(request, layer):
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        # Sin sesión (cálculo temporal) solo cuentan las capas públicas
        return bool(layer.public)
    return utils.can_read_layer(user, layer)


def _is_temporary(data):
    """La petición es del cálculo temporal (solo lectura, también sin sesión)."""
    value = data.get('temporary') if data is not None else None
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in ('1', 'true', 'yes')


def _ensure_readable_postgis(request, layer):
    """
    Comprobaciones del cálculo temporal: no se escribe nada en la capa, así que
    basta con poder leerla (sin sesión, que sea pública). El interruptor de
    atributos calculados de la capa tiene que estar activo igualmente.
    """
    if layer.external or not layer.datastore or layer.datastore.type != 'v_PostGIS':
        raise FormulaError(_('Only PostGIS layers support calculated attributes'))
    if not layer.allow_calculated_fields:
        raise FormulaError(_('Calculated attributes are not enabled for this layer'))
    if not _can_read(request, layer):
        raise PermissionError(_('Not authorized'))
    _iconn, source_name, schema = layer.get_db_connection()
    return source_name, schema


def _control_field_names():
    names = {f.get('name') for f in getattr(settings, 'CONTROL_FIELDS', []) if f.get('name')}
    for attr in ('VERSION_FIELD', 'DATE_FIELD'):
        if getattr(settings, attr, None):
            names.add(getattr(settings, attr))
    return names


def _visible_columns(layer, columns):
    """
    Columnas que el cálculo temporal puede leer y devolver: las visibles en la
    configuración de campos de la capa y nunca las de control (modified_by…).
    Así una capa pública no expone campos ocultos a usuarios sin sesión.
    """
    control = _control_field_names()
    conf_fields = _read_conf(layer).get('fields')
    visible = None
    if isinstance(conf_fields, list) and conf_fields:
        visible = {f.get('name') for f in conf_fields
                   if isinstance(f, dict) and f.get('visible', True)}
    return [c for c in columns
            if c not in control and (visible is None or c in visible)]


def _preview_fields(layer, requested, columns, temporary, limit=20):
    """
    Campos de la capa base que el usuario quiere ver (y exportar) junto al
    resultado. Sin escritura (cálculo temporal) solo se admiten los visibles.
    """
    if not requested:
        return []
    if not isinstance(requested, (list, tuple)):
        raise FormulaError(_('Invalid list of fields'))
    allowed = set(_visible_columns(layer, columns) if temporary else columns)
    result = []
    for name in requested[:limit]:
        name = validate_identifier(str(name))
        if name not in allowed:
            raise FormulaError(_('Unknown field: {0}').format(name))
        if name not in result:
            result.append(name)
    return result


def _temporary_downloadable(layer):
    """
    Una capa temporal solo se puede descargar si su capa de origen permite la
    descarga (allow_download).
    """
    return bool(getattr(layer, 'allow_download', False))


def _ensure_base_layer(request, layer, temporary):
    if temporary:
        return _ensure_readable_postgis(request, layer)
    return _ensure_manageable_postgis(request, layer, require_flag=True)


def _can_write_calculated(request, layer):
    return utils.can_write_calculated_fields(request, layer)


def _can_receive_calculated(request, layer):
    """
    A layer can be offered as destination only when the feature is enabled on
    it and the user has the very same write permissions required on the layer
    the calculator was opened from.
    """
    return utils.can_use_calculated_fields(request, layer)


def _ensure_manageable_postgis(request, layer, require_flag=True):
    if layer.external or not layer.datastore or layer.datastore.type != 'v_PostGIS':
        raise FormulaError(_('Only PostGIS layers support calculated attributes'))
    if require_flag and not layer.allow_calculated_fields:
        raise FormulaError(_('Calculated attributes are not enabled for this layer'))
    if not _can_write_calculated(request, layer):
        raise PermissionError(_('Not authorized'))
    iconn, source_name, schema = layer.get_db_connection()
    with iconn as con:
        if con.is_view(schema, source_name):
            raise FormulaError(_('Calculated attributes cannot target SQL views'))
    return source_name, schema


def _ensure_join_source(request, base_layer, other_layer, project_layer_ids):
    _ensure_layers_in_project(project_layer_ids, other_layer)
    if (
        other_layer.external
        or not other_layer.datastore
        or other_layer.datastore.type != 'v_PostGIS'
    ):
        raise FormulaError(_('Only internal PostGIS layers can be used in a JOIN'))
    if not _same_connection(base_layer, other_layer):
        raise FormulaError(_('All layers must share the same database connection'))
    if not _can_read(request, other_layer):
        raise PermissionError(_('Not authorized to read related layer'))


def _validate_source_aliases(sources):
    aliases = set()
    for idx, source in enumerate(sources or []):
        alias = validate_identifier(source.get('alias') or ('t' + str(idx + 2)))
        if alias in ('t1', '__calculated_target') or alias in aliases:
            raise FormulaError(
                _('JOIN aliases must be unique and cannot use reserved names'))
        aliases.add(alias)


def _get_numeric_fields(con, schema, table):
    info = con.get_fields_info(table, schema=schema)
    numeric = []
    for f in info:
        dtype = (f.get('type') or f.get('data_type') or '').lower()
        name = f.get('name') or f.get('column_name')
        if name and dtype in _NUMERIC_TYPES:
            numeric.append(name)
    return numeric, info


def _ensure_join_fields(base_info, other_info, join_self, join_other,
                        base_layer=None, other_layer=None):
    """
    Join fields must exist. In a temporary calculation (also without a session)
    they must also be visible: joining on a hidden field would reveal its values.
    """
    base_fields = {
        field.get('name') or field.get('column_name') for field in base_info
    }
    other_fields = {
        field.get('name') or field.get('column_name') for field in other_info
    }
    if base_layer is not None:
        base_fields = set(_visible_columns(base_layer, base_fields))
    if other_layer is not None:
        other_fields = set(_visible_columns(other_layer, other_fields))
    if join_self not in base_fields or join_other not in other_fields:
        raise FormulaError(_('Unknown JOIN field'))


class _readonly_scope(object):
    """
    Read-only transaction with a time limit for the calculator queries that
    never write (preview, cardinality): no statement can modify data and a heavy
    formula cannot keep the database busy.
    """

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        timeout_ms = int(getattr(settings, 'CALCULATED_TEMPORARY_TIMEOUT_S', 60)) * 1000
        self.con.set_transaction()
        self.con.cursor.execute('SET TRANSACTION READ ONLY')
        self.con.cursor.execute(
            sqlbuilder.SQL('SET LOCAL statement_timeout = {0}').format(
                sqlbuilder.Literal(timeout_ms)))
        return self.con

    def __exit__(self, exc_type, exc, tb):
        try:
            self.con.end_transaction_rollback()
        except Exception:
            logger.exception('calculator read-only rollback')
        return False


def _filter_columns(con, layer, columns, source_name, schema, temporary):
    """
    Columns the table filter may use. In a temporary calculation only the
    visible ones (plus the primary key, used by the row selection): filtering
    on a hidden field and reading the counts would reveal its values.
    """
    columns = set(c for c in columns if c)
    if not temporary:
        return columns
    pks = set(con.get_pk_columns(source_name, schema) or [])
    return set(_visible_columns(layer, columns)) | (pks & columns)


def _sql_ident(name):
    return sqlbuilder.Identifier(name)


def _qualified_column(alias, field):
    return sqlbuilder.SQL('{alias}.{field}').format(
        alias=sqlbuilder.Identifier(alias),
        field=sqlbuilder.Identifier(field),
    )


def _filter_condition(query, columns, alias):
    """
    Single condition of the attribute table filter. Operators mirror the ones
    the feature API understands, so the calculator hits exactly the same rows
    the user is seeing.
    """
    field = str(query.get('field') or '').strip()
    if field not in columns:
        raise FormulaError(_('Unknown field in the applied filter: {0}').format(field))
    operator = str(query.get('operator') or '').strip().upper()
    value = query.get('value')
    column = _qualified_column(alias, field) if alias else sqlbuilder.Identifier(field)

    if operator in ('IS NULL', 'IS NOT NULL'):
        condition = sqlbuilder.SQL('{col} {op}').format(
            col=column, op=sqlbuilder.SQL(operator))
    elif operator == 'IN':
        values = value if isinstance(value, (list, tuple)) else \
            [v.strip() for v in str(value or '').split(',') if v.strip()]
        if not values:
            return None
        cleaned = []
        for raw in values:
            text = str(raw).strip()
            if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
                text = text[1:-1]
            cleaned.append(text)
        condition = sqlbuilder.SQL('{col} IN ({vals})').format(
            col=column,
            vals=sqlbuilder.SQL(', ').join(
                [sqlbuilder.Literal(v) for v in cleaned]),
        )
    elif operator in ('CONTAINS', 'NOT CONTAINS'):
        values = value if isinstance(value, (list, tuple)) else [value]
        like = sqlbuilder.SQL('NOT ILIKE') if operator == 'NOT CONTAINS' else sqlbuilder.SQL('ILIKE')
        joiner = sqlbuilder.SQL(' AND ') if operator == 'NOT CONTAINS' else sqlbuilder.SQL(' OR ')
        parts = [
            sqlbuilder.SQL('{col} {like} {val}').format(
                col=column, like=like,
                val=sqlbuilder.Literal('%{0}%'.format('' if v is None else v)),
            )
            for v in values
        ]
        condition = sqlbuilder.SQL('({0})').format(joiner.join(parts))
    elif operator in ('=', '<>', '<', '>', '<=', '>=', 'LIKE', 'ILIKE'):
        condition = sqlbuilder.SQL('{col} {op} {val}').format(
            col=column,
            op=sqlbuilder.SQL(operator),
            val=sqlbuilder.Literal('' if value is None else str(value)),
        )
    else:
        raise FormulaError(_('Unsupported filter operator: {0}').format(operator))

    if query.get('notop'):
        return sqlbuilder.SQL('(NOT {0})').format(condition)
    return sqlbuilder.SQL('({0})').format(condition)


def _build_filter_where(filter_data, columns, alias=None):
    """
    Translate the filter currently applied in the attribute table into a WHERE
    clause over the base layer, or None when there is no usable filter.
    """
    if isinstance(filter_data, str):
        try:
            filter_data = json.loads(filter_data)
        except ValueError:
            return None
    if not isinstance(filter_data, dict):
        return None
    if filter_data.get('match_none') is True:
        return sqlbuilder.SQL('FALSE')
    queries = filter_data.get('filterQueries') or []
    if not queries:
        return None

    operator = str(filter_data.get('filterOperator') or 'AND').strip().upper()
    joiner = sqlbuilder.SQL(' OR ') if operator == 'OR' else sqlbuilder.SQL(' AND ')

    parts = []
    for item in queries:
        if item.get('type') == 'qGroup':
            group_operator = str(item.get('op') or 'AND').strip().upper()
            group_joiner = sqlbuilder.SQL(' OR ') if group_operator == 'OR' \
                else sqlbuilder.SQL(' AND ')
            group = [_filter_condition(q, columns, alias) for q in (item.get('querys') or [])]
            group = [c for c in group if c is not None]
            if group:
                parts.append(sqlbuilder.SQL('({0})').format(group_joiner.join(group)))
        else:
            condition = _filter_condition(item, columns, alias)
            if condition is not None:
                parts.append(condition)

    if not parts:
        return None
    return sqlbuilder.SQL('({0})').format(joiner.join(parts))


def _zero_divisor_predicate(divisor_sqls):
    """WHERE fragment true when any compiled divisor equals 0."""
    if not divisor_sqls:
        return None
    parts = [
        sqlbuilder.SQL('(({expr}) = 0)').format(expr=sqlbuilder.SQL(fragment))
        for fragment in divisor_sqls
    ]
    return sqlbuilder.SQL('({0})').format(sqlbuilder.SQL(' OR ').join(parts))


def _read_conf(conf_manager):
    """
    layer.conf holds a dict once refresh_field_conf() has run, but a repr
    string when it comes straight from the database.
    """
    conf = conf_manager.conf
    if isinstance(conf, str):
        for parser in (ast.literal_eval, json.loads):
            try:
                conf = parser(conf)
                break
            except Exception:
                continue
    return conf if isinstance(conf, dict) else {}


def _is_field_locked(layer, field_name):
    """True when the layer configuration marks the field as not editable."""
    conf = _read_conf(layer.get_config_manager())
    for field in conf.get('fields') or []:
        if str(field.get('name') or '').lower() == field_name.lower():
            return field.get('editable', True) is False
    return False


def _unit_from_column(con, schema, table, column):
    """Catalogue unit stored in ``column``, only when every row holds the same one."""
    query = sqlbuilder.SQL(
        'SELECT DISTINCT {col}::text FROM {schema}.{table} WHERE {col} IS NOT NULL LIMIT 2'
    ).format(
        col=sqlbuilder.Identifier(column),
        schema=sqlbuilder.Identifier(schema),
        table=sqlbuilder.Identifier(table),
    )
    con.cursor.execute(query)
    values = [row[0] for row in con.cursor.fetchall()]
    if len(values) != 1:
        return None
    return find_unit_code(values[0])


def _configured_field_units(con, layer, schema, table, info):
    """
    Units set in the layer configuration for its numeric fields: either a
    catalogue unit or a column of the table holding it (``unit_field``).
    """
    columns = {f.get('name') or f.get('column_name') for f in info}
    units = {}
    for field in _read_conf(layer.get_config_manager()).get('fields') or []:
        name = field.get('name')
        if name not in columns:
            continue
        code = None
        unit_field = field.get('unit_field')
        if unit_field and unit_field in columns:
            try:
                code = _unit_from_column(con, schema, table, unit_field)
            except Exception:
                logger.exception('unit from column failed')
        if code is None:
            code = find_unit_code(field.get('unit'))
        if code:
            units[name] = code
    return units


def _enforce_configured_units(field_units, con, layers):
    """
    Units configured on the layers always win over the ones sent by the form:
    once a field has a unit in the layer configuration it is mandatory and
    cannot be removed or changed from the calculator.

    layers: list of (prefix, layer, schema, table, info); prefix is '' when the
    formula has no JOIN, or the alias ('t1', 't2'...) used in the formula.
    """
    merged = dict(field_units or {})
    for prefix, layer, schema, table, info in layers:
        try:
            configured = _configured_field_units(con, layer, schema, table, info)
        except Exception:
            logger.exception('configured units')
            continue
        for name, code in configured.items():
            merged['{0}.{1}'.format(prefix, name) if prefix else name] = {'unit': code}
    return merged


def _store_field_meta(layer, field_name, formula, unit=None, dimension=None,
                      extra=None, conf_manager=None):
    conf_manager = conf_manager or layer.get_config_manager()
    conf = _read_conf(conf_manager)
    fields = conf.get('fields', [])
    found = False
    for field in fields:
        if field.get('name') == field_name:
            field['gvsigol_type'] = 'double'
            field['calculated_formula'] = formula
            if unit is not None:
                field['unit'] = unit
            if dimension is not None:
                field['dimension'] = dimension
            if extra:
                field.update(extra)
            found = True
            break
    if not found:
        entry = {
            'name': field_name,
            'visible': True,
            'editable': True,
            'infovisible': True,
            'gvsigol_type': 'double',
            'calculated_formula': formula,
        }
        if unit is not None:
            entry['unit'] = unit
        if dimension is not None:
            entry['dimension'] = dimension
        if extra:
            entry.update(extra)
        # titles for active languages when available
        for lang_code, _lang_name in getattr(settings, 'LANGUAGES', (('es', 'Spanish'),)):
            entry['title-' + lang_code] = field_name
        fields.append(entry)
    conf['fields'] = fields
    _sync_form_groups(conf)
    conf_manager.conf = conf
    layer.save()


def _sync_form_groups(conf):
    """
    Fields missing from every form group are dropped by the project API, so the
    new column would never reach the viewer nor the attribute table.
    """
    fields = conf.get('fields') or []
    if not fields:
        return
    # Imported lazily: views.py pulls in the whole services stack
    from gvsigol_services.views import _parse_form_groups
    conf['form_groups'] = _parse_form_groups(conf.get('form_groups') or [], fields)


def _refresh_layer_publication(layer):
    gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
    expose_pks = gs.datastore_check_exposed_pks(layer.datastore)
    gs.reload_featuretype(layer, nativeBoundingBox=False, latLonBoundingBox=False)
    gs.reload_nodes()
    conf_manager = layer.get_config_manager()
    conf_manager.refresh_field_conf(include_pks=expose_pks)
    # Returned so the caller keeps writing on the already refreshed conf
    return conf_manager


class _PostgisTransaction(object):
    """
    Explicit transaction on an Introspect connection, which runs in autocommit
    mode. Whatever is not committed is rolled back when the block is left.
    """

    def __init__(self, con, history_label=None):
        self.con = con
        self.open = False
        self.history_label = history_label

    def __enter__(self):
        self.con.set_transaction()
        self.open = True
        if self.history_label:
            # Etiqueta las filas que el histórico de la capa guarde en esta transacción
            from gvsigol_services.layer_history import set_operation_label
            set_operation_label(self.con.cursor, self.history_label)
        return self

    def commit(self):
        self.con.end_transaction_commit()
        self.open = False

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.open:
            self.open = False
            try:
                self.con.end_transaction_rollback()
            except Exception:
                logger.exception('rollback calculated field failed')
        return False


def _drop_created_column(layer, created_column):
    """Undo a committed ADD COLUMN when publishing the new attribute failed."""
    if not created_column or layer is None:
        return
    try:
        iconn, _source, _schema = layer.get_db_connection()
        with iconn as con, _PostgisTransaction(con) as tx:
            con.delete_column(created_column[0], created_column[1], created_column[2])
            tx.commit()
        _refresh_layer_publication(layer)
    except Exception:
        logger.exception('cleanup column failed')


def _control_field_assignments(columns, username, exclude=None, target=None):
    """
    SET fragments that keep the edition control fields (author, modification
    dates and feature version) up to date on every row the calculator writes.
    Only the control fields present in the table are touched.
    """
    version_field = getattr(settings, 'VERSION_FIELD', 'feat_version_gvol')
    date_field = getattr(settings, 'DATE_FIELD', 'feat_date_gvol')
    columns = set(columns) - {exclude}
    assignments = []
    if 'modified_by' in columns:
        assignments.append(sqlbuilder.SQL('{0} = {1}').format(
            sqlbuilder.Identifier('modified_by'), sqlbuilder.Literal(username)))
    for name in ('last_modification', date_field):
        if name in columns:
            assignments.append(sqlbuilder.SQL('{0} = now()').format(
                sqlbuilder.Identifier(name)))
    if version_field in columns:
        # Qualified on UPDATE ... FROM, where joined tables may share the name
        current = sqlbuilder.Identifier(target, version_field) if target \
            else sqlbuilder.Identifier(version_field)
        assignments.append(sqlbuilder.SQL('{0} = COALESCE({1}, 0) + 1').format(
            sqlbuilder.Identifier(version_field), current))
    return assignments


def _set_clause(field_name, expr_sql, control_assignments):
    value = sqlbuilder.SQL('{0} = {1}').format(
        sqlbuilder.Identifier(field_name), sqlbuilder.SQL(expr_sql))
    return sqlbuilder.SQL(', ').join([value] + list(control_assignments))


def _calculated_sources_meta(sources):
    """
    Join metadata stored on the field conf so the viewer can show which layers
    were used when the user later updates the attribute.
    """
    meta = []
    for src in sources or []:
        resolved = src.get('_resolved') or {}
        other = resolved.get('layer')
        if other is None and src.get('layer_id'):
            try:
                other = Layer.objects.select_related(
                    'datastore', 'datastore__workspace'
                ).get(id=int(src['layer_id']))
            except (Layer.DoesNotExist, TypeError, ValueError):
                other = None
        alias = resolved.get('alias') or src.get('alias')
        join_self = (
            resolved.get('join_self')
            or src.get('join_field_self')
            or src.get('join_field_current')
        )
        join_other = resolved.get('join_other') or src.get('join_field_other')
        if not alias or not join_self or not join_other:
            continue
        workspace = None
        if other is not None and other.datastore and other.datastore.workspace:
            workspace = other.datastore.workspace.name
        meta.append({
            'alias': alias,
            'layer_id': other.id if other is not None else (
                int(src['layer_id']) if src.get('layer_id') else None
            ),
            'name': other.name if other is not None else None,
            'title': (other.title or other.name) if other is not None else None,
            'workspace': workspace,
            'join_field_self': join_self,
            'join_field_other': join_other,
        })
    return meta


def _calculated_base_meta(layer):
    """Base (t1) layer metadata stored next to calculated_sources."""
    workspace = None
    if layer.datastore and layer.datastore.workspace:
        workspace = layer.datastore.workspace.name
    return {
        'alias': 't1',
        'layer_id': layer.id,
        'name': layer.name,
        'title': layer.title or layer.name,
        'workspace': workspace,
    }


def _join_key_is_unique(con, schema, table, join_field):
    """True when every non-null join key appears at most once in the table."""
    query = sqlbuilder.SQL(
        "SELECT {field} FROM {schema}.{table} "
        "WHERE {field} IS NOT NULL "
        "GROUP BY {field} HAVING COUNT(*) > 1 LIMIT 1"
    ).format(
        field=sqlbuilder.Identifier(join_field),
        schema=sqlbuilder.Identifier(schema),
        table=sqlbuilder.Identifier(table),
    )
    con.cursor.execute(query)
    return con.cursor.fetchone() is None


def _check_unique_join_keys(con, schema, table, join_field):
    """Require a 1:1 / N:1 lookup key (used when writing into a joined layer)."""
    if not _join_key_is_unique(con, schema, table, join_field):
        raise FormulaError(
            _('Join field "{0}" on "{1}" is not unique; ambiguous joins are not allowed').format(
                join_field, table))


def _build_join_sources(con, resolved_sources):
    """
    Build the join_sources map expected by compile_formula.

    ``is_many`` is True when several related rows can match one base row
    (classic 1:N), so those fields must be wrapped in aggregates.
    """
    join_sources = {}
    for resolved in resolved_sources:
        alias = resolved['alias']
        join_sources[alias] = {
            'schema': resolved['schema'],
            'table': resolved['table'],
            'join_self': resolved['join_self'],
            'join_other': resolved['join_other'],
            'is_many': not _join_key_is_unique(
                con, resolved['schema'], resolved['table'], resolved['join_other']),
        }
    return join_sources


def _build_same_layer_resolver(alias_or_none=None):
    def resolver(name):
        # bare field
        if '.' not in name:
            if alias_or_none:
                return '{0}.{1}'.format(
                    sqlbuilder.Identifier(alias_or_none).as_string(None) if False else alias_or_none,
                    name
                )
            # Use quoted identifiers via as_string requires connection; return simple quoted form
            return '"{0}"'.format(name.replace('"', ''))
        alias, field = name.split('.', 1)
        return '"{0}"."{1}"'.format(alias.replace('"', ''), field.replace('"', ''))
    return resolver


def _safe_quote_ident(name):
    validate_identifier(name)
    return '"{0}"'.format(name)


class _CalculatorHelperThrottle(ClientAnonRateThrottle):
    """
    Limita sin sesión los endpoints de ayuda de la calculadora (vista previa,
    cardinalidad, capas unibles, unidades). Con sesión no se limita.
    """
    scope = 'calculated_helper'

    def get_rate(self):
        return conversion_setting('CALCULATED_HELPER_RATE')


class _TemporaryCalculationThrottle(ClientAnonRateThrottle):
    """Limita el cálculo temporal sin sesión (con sesión no se limita)."""
    scope = 'calculated_temporary'

    def get_rate(self):
        return conversion_setting('CALCULATED_TEMPORARY_RATE')


@api_view(['GET'])
@permission_classes([AllowAny])
@throttle_classes([_CalculatorHelperThrottle])
@_ui_language
def calculated_field_joinable_layers(request):
    """List PostGIS layers on the same DB connection that the user can read/manage."""
    try:
        params = getattr(request, 'query_params', request.GET)
        layer_id = int(params.get('layer_id'))
        project_layer_ids = _project_layer_ids(params.get('project_id'))
        layer = Layer.objects.select_related('datastore', 'datastore__workspace').get(id=layer_id)
        _ensure_layers_in_project(project_layer_ids, layer)
    except (TypeError, ValueError, Layer.DoesNotExist, FormulaError) as exc:
        if isinstance(exc, FormulaError):
            return _json_error(str(exc))
        return _json_error(_('Layer not found'), 404)
    try:
        _ensure_base_layer(request, layer, _is_temporary(params))
        params = _layer_params(layer)
        host, port, database = params.get('host'), str(params.get('port')), params.get('database')
        candidates = Layer.objects.filter(
            id__in=project_layer_ids,
            datastore__type='v_PostGIS',
            external=False,
        ).select_related('datastore', 'datastore__workspace')
        result = []
        for candidate in candidates:
            if not _can_read(request, candidate):
                continue
            cp = _layer_params(candidate)
            if cp.get('host') != host or str(cp.get('port')) != port or cp.get('database') != database:
                continue
            iconn, source_name, schema = candidate.get_db_connection()
            with iconn as con:
                is_view = con.is_view(schema, source_name)
                numeric, info = _get_numeric_fields(con, schema, source_name)
                all_fields = [f.get('name') or f.get('column_name') for f in info]
                field_units = _configured_field_units(con, candidate, schema, source_name, info)
            result.append({
                'id': candidate.id,
                'name': candidate.name,
                'title': candidate.title,
                'workspace': candidate.datastore.workspace.name,
                'source_name': source_name,
                'schema': schema,
                'is_view': is_view,
                'allow_calculated_fields': candidate.allow_calculated_fields,
                # Only layers flagged as destination-capable are offered to
                # write the result into
                'can_receive_calculated': (
                    not is_view and _can_receive_calculated(request, candidate)
                ),
                'numeric_fields': numeric,
                'field_units': {k: v for k, v in field_units.items() if k in numeric},
                'fields': [f for f in all_fields if f],
                'is_current': candidate.id == layer.id,
            })
        return JsonResponse({'status': 'ok', 'layers': result})
    except PermissionError as exc:
        return HttpResponseForbidden(json.dumps({'status': 'error', 'message': str(exc)}),
                                     content_type='application/json')
    except Exception as exc:
        logger.exception('joinable layers')
        return _json_error(str(exc))


_FORMULA_REF_RE = re.compile(r'\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\b')


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([_CalculatorHelperThrottle])
@_ui_language
def calculated_field_suggest_unit(request):
    """
    Result unit implied by the units of the fields in the formula. Only unit
    algebra runs here (no SQL), so it is cheap enough to call while typing.
    """
    try:
        data = _parse_json_body(request)
        formula = data.get('formula') or ''
        field_units = data.get('field_units') or {}
        refs = set(_FORMULA_REF_RE.findall(formula))
        compiled = preview_units(formula, refs, field_units)
    except Exception:
        # Incomplete or invalid formulas are reported by validate, not here
        return JsonResponse({'status': 'ok', 'dimension': None, 'unit': None})
    input_units = [
        (meta.get('unit') if isinstance(meta, dict) else meta)
        for name, meta in field_units.items() if name in compiled['referenced_fields']
    ]
    dimension = compiled['result_dimension']
    return JsonResponse({
        'status': 'ok',
        'dimension': dimension,
        'dimension_label': dimension_label(dimension),
        'unit': suggest_result_unit(dimension, input_units),
    })


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([_CalculatorHelperThrottle])
@_ui_language
def calculated_field_join_cardinality(request):
    """
    Tell whether a join is 1:1 or 1:N as soon as the layer and both join fields
    are known, so the UI can offer aggregations only when they are needed.
    """
    try:
        data = _parse_json_body(request)
        layer = Layer.objects.get(id=int(data.get('layer_id')))
        project_layer_ids = _project_layer_ids(data.get('project_id'))
        _ensure_layers_in_project(project_layer_ids, layer)
        _ensure_base_layer(request, layer, _is_temporary(data))
        _validate_source_aliases(data.get('sources') or [])

        results = {}
        temporary = _is_temporary(data) or not request.user.is_authenticated
        iconn, source_name, schema = layer.get_db_connection()
        with iconn as con, _readonly_scope(con):
            _numeric, base_info = _get_numeric_fields(con, schema, source_name)
            for idx, src in enumerate(data.get('sources') or []):
                if not src or not src.get('layer_id'):
                    continue
                join_self = src.get('join_field_self') or src.get('join_field_current')
                join_other = src.get('join_field_other')
                if not join_self or not join_other:
                    continue
                alias = validate_identifier(src.get('alias') or ('t' + str(idx + 2)))
                validate_identifier(join_self)
                validate_identifier(join_other)
                other = Layer.objects.get(id=int(src['layer_id']))
                _ensure_join_source(request, layer, other, project_layer_ids)
                o_source = other.source_name or other.name
                o_schema = _layer_params(other).get('schema', 'public')
                _onum, other_info = _get_numeric_fields(con, o_schema, o_source)
                _ensure_join_fields(
                    base_info, other_info, join_self, join_other,
                    base_layer=layer if temporary else None,
                    other_layer=other if temporary else None)
                results[alias] = not _join_key_is_unique(con, o_schema, o_source, join_other)

        return JsonResponse({
            'status': 'ok',
            'cardinality': {alias: ('many' if is_many else 'one')
                            for alias, is_many in results.items()},
            'one_to_many_aliases': [a for a, is_many in results.items() if is_many],
        })
    except PermissionError as exc:
        return HttpResponseForbidden(json.dumps({'status': 'error', 'message': str(exc)}),
                                     content_type='application/json')
    except (FormulaError, Layer.DoesNotExist, TypeError, ValueError) as exc:
        return _json_error(str(exc) or _('Layer not found'))
    except Exception as exc:
        logger.exception('join cardinality')
        return _json_error(str(exc))


def _compile_request(con, request, layer, data, project_layer_ids, schema, source_name, state,
                     temporary=False):
    """
    Compila la fórmula de la petición sobre la capa base (alias t1) y sus JOIN.
    Lo comparten la validación y el cálculo temporal. state['join_sources']
    queda con los JOIN resueltos para las pistas 1:N de los errores.
    """
    formula = data.get('formula') or ''
    field_units = data.get('field_units') or {}
    sources = data.get('sources') or []
    numeric, info = _get_numeric_fields(con, schema, source_name)
    if temporary:
        # Sin escritura: las fórmulas solo pueden usar campos visibles
        numeric = _visible_columns(layer, numeric)
    allowed = set()
    resolved = []
    join_sources = None
    unit_layers = [('t1' if sources else '', layer, schema, source_name, info)]

    if sources:
        base_alias = 't1'
        for f in numeric:
            allowed.add('{0}.{1}'.format(base_alias, f))
        for idx, src in enumerate(sources):
            other = Layer.objects.get(id=int(src['layer_id']))
            _ensure_join_source(request, layer, other, project_layer_ids)
            o_source = other.source_name or other.name
            o_schema = _layer_params(other).get('schema', 'public')
            alias = validate_identifier(src.get('alias') or ('t' + str(idx + 2)))
            onum, oinfo = _get_numeric_fields(con, o_schema, o_source)
            if temporary:
                onum = _visible_columns(other, onum)
            for f in onum:
                allowed.add('{0}.{1}'.format(alias, f))
            join_self = validate_identifier(
                src.get('join_field_self') or src.get('join_field_current'))
            join_other = validate_identifier(src.get('join_field_other'))
            _ensure_join_fields(
                info, oinfo, join_self, join_other,
                base_layer=layer if temporary else None,
                other_layer=other if temporary else None)
            unit_layers.append((alias, other, o_schema, o_source, oinfo))
            resolved.append({
                'alias': alias,
                'schema': o_schema,
                'table': o_source,
                'join_self': join_self,
                'join_other': join_other,
            })
        join_sources = _build_join_sources(con, resolved)
        state['join_sources'] = join_sources
    else:
        for f in numeric:
            allowed.add(f)

    def resolver(name):
        if '.' not in name:
            return _safe_quote_ident(name)
        alias, field = name.split('.', 1)
        return '"{0}"."{1}"'.format(alias, field)

    field_units = _enforce_configured_units(field_units, con, unit_layers)
    compiled = compile_formula(
        formula, allowed, resolver,
        field_units=field_units, result_unit=data.get('unit'),
        join_sources=join_sources, base_alias='t1')
    return compiled, info, join_sources


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([_CalculatorHelperThrottle])
@_ui_language
def calculated_field_validate(request):
    """Validate formula and optionally units; return compiled info / preview sample."""
    join_sources = None
    try:
        data = _parse_json_body(request)
        layer = Layer.objects.get(id=int(data.get('layer_id')))
        project_layer_ids = _project_layer_ids(data.get('project_id'))
        _ensure_layers_in_project(project_layer_ids, layer)
        _ensure_base_layer(request, layer, _is_temporary(data))
        sources = data.get('sources') or []
        _validate_source_aliases(sources)

        temporary = _is_temporary(data) or not request.user.is_authenticated
        iconn, source_name, schema = layer.get_db_connection()
        with iconn as con, _readonly_scope(con):
            state = {}
            try:
                compiled, info, join_sources = _compile_request(
                    con, request, layer, data, project_layer_ids, schema, source_name, state,
                    temporary=temporary)
            finally:
                join_sources = state.get('join_sources')

            # The preview must show the same rows the attribute table is showing
            all_columns = _filter_columns(
                con, layer, {f.get('name') or f.get('column_name') for f in info},
                source_name, schema, temporary)
            where = _build_filter_where(
                data.get('filter'), all_columns, alias='t1' if sources else None)

            # sample preview values (works with correlated join subqueries).
            # Always runs, also for a constant formula (e.g. "100"), and shows the
            # fields chosen by the user next to the result (e.g. cod_ibge)
            preview_rows = []
            try:
                preview_fields = _preview_fields(
                    layer, data.get('preview_fields'), all_columns, temporary)
                cols = list(preview_fields)
                if not sources:
                    cols += [f for f in compiled['referenced_fields']
                             if '.' not in f and f not in cols]
                select = [
                    sqlbuilder.SQL('{0}.{1}').format(
                        sqlbuilder.Identifier('t1'), sqlbuilder.Identifier(c))
                    for c in cols
                ]
                select.append(sqlbuilder.SQL('({0})::double precision AS __result').format(
                    sqlbuilder.SQL(compiled['sql'])))
                q = sqlbuilder.SQL(
                    'SELECT {cols} FROM {schema}.{table} AS t1 {where} LIMIT 5'
                ).format(
                    cols=sqlbuilder.SQL(', ').join(select),
                    schema=sqlbuilder.Identifier(schema),
                    table=sqlbuilder.Identifier(source_name),
                    where=sqlbuilder.SQL('WHERE {0}').format(where) if where
                    else sqlbuilder.SQL(''),
                )
                con.cursor.execute(q)
                colnames = [d[0] for d in con.cursor.description]
                for row in con.cursor.fetchall():
                    preview_rows.append(dict(zip(colnames, row)))
            except FormulaError:
                raise
            except Exception:
                logger.exception('preview failed')

            row_count = None
            try:
                bare_where = _build_filter_where(data.get('filter'), all_columns)
                count_q = sqlbuilder.SQL('SELECT count(*) FROM {schema}.{table} {where}').format(
                    schema=sqlbuilder.Identifier(schema),
                    table=sqlbuilder.Identifier(source_name),
                    where=sqlbuilder.SQL('WHERE {0}').format(bare_where) if bare_where
                    else sqlbuilder.SQL(''),
                )
                con.cursor.execute(count_q)
                row_count = con.cursor.fetchone()[0]
            except Exception:
                logger.exception('row count failed')

            division_by_zero_count = 0
            zero_pred = _zero_divisor_predicate(compiled.get('divisor_sqls'))
            if zero_pred is not None:
                try:
                    if where is not None:
                        zero_where = sqlbuilder.SQL('WHERE {0} AND {1}').format(where, zero_pred)
                    else:
                        zero_where = sqlbuilder.SQL('WHERE {0}').format(zero_pred)
                    if sources:
                        zero_q = sqlbuilder.SQL(
                            'SELECT count(*) FROM {schema}.{table} AS t1 {where}'
                        ).format(
                            schema=sqlbuilder.Identifier(schema),
                            table=sqlbuilder.Identifier(source_name),
                            where=zero_where,
                        )
                    else:
                        zero_q = sqlbuilder.SQL(
                            'SELECT count(*) FROM {schema}.{table} {where}'
                        ).format(
                            schema=sqlbuilder.Identifier(schema),
                            table=sqlbuilder.Identifier(source_name),
                            where=zero_where,
                        )
                    con.cursor.execute(zero_q)
                    division_by_zero_count = con.cursor.fetchone()[0]
                except Exception:
                    logger.exception('division by zero count failed')

        many_aliases = [
            alias for alias, meta in (join_sources or {}).items() if meta.get('is_many')
        ]
        return JsonResponse({
            'status': 'ok',
            'referenced_fields': compiled['referenced_fields'],
            'result_dimension': compiled['result_dimension'],
            'result_dimension_label': dimension_label(compiled['result_dimension']),
            'preview': preview_rows,
            'filtered': where is not None,
            'row_count': row_count,
            'division_by_zero_count': division_by_zero_count,
            'used_aggregates': compiled.get('used_aggregates', False),
            'one_to_many_aliases': many_aliases,
        })
    except PermissionError as exc:
        return HttpResponseForbidden(json.dumps({'status': 'error', 'message': str(exc)}),
                                     content_type='application/json')
    except (FormulaError, Layer.DoesNotExist, TypeError, ValueError) as exc:
        return _json_error(str(exc), extra=_one_to_many_hint(join_sources))
    except Exception as exc:
        logger.exception('validate calculated field')
        return _json_error(str(exc), extra=_one_to_many_hint(join_sources))


def _json_value(value):
    """Valor de una columna listo para las propiedades de un GeoJSON."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (bytes, memoryview)):
        return None
    if isinstance(value, (list, dict)):
        return value
    return str(value)


def _temporary_previous(value, field_name):
    """
    Cálculos anteriores de una capa temporal (la receta que guarda el visor).
    Se validan como uno nuevo; con un tope de columnas para que nadie encadene
    cientos de expresiones en una sola consulta.
    """
    if not value:
        return []
    if not isinstance(value, list):
        raise FormulaError(_('Invalid previous calculations'))
    max_columns = int(getattr(settings, 'CALCULATED_TEMPORARY_MAX_COLUMNS', 10))
    if len(value) + 1 > max_columns:
        raise FormulaError(_(
            'A temporary layer can have at most {0} calculated fields').format(max_columns))
    names = {field_name}
    result = []
    for item in value:
        if not isinstance(item, dict):
            raise FormulaError(_('Invalid previous calculations'))
        name = validate_identifier((item.get('field_name') or '').lower())
        if _valid_sql_name_regex.search(name) is None:
            raise FormulaError(_('Invalid field name: {0}').format(name))
        if name in names:
            raise FormulaError(
                _('The temporary layer already has a field called "{0}"').format(name))
        names.add(name)
        sources = item.get('sources') or []
        if not isinstance(sources, list) or not all(isinstance(x, dict) for x in sources):
            raise FormulaError(_('Invalid previous calculations'))
        _validate_source_aliases(sources)
        result.append({
            'field_name': name,
            'formula': str(item.get('formula') or ''),
            'sources': sources,
            'field_units': item.get('field_units') if isinstance(item.get('field_units'), dict) else {},
            'unit': item.get('unit') or None,
        })
    return result


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([_TemporaryCalculationThrottle])
@_ui_language
def calculated_field_temporary(request):
    """
    Cálculo temporal: evalúa la fórmula (las mismas fórmulas y JOIN que la
    calculadora) en una transacción de solo lectura y devuelve los elementos con
    el resultado como GeoJSON (EPSG:4326), para crear una capa temporal en el
    visor. No escribe nada en la base de datos, así que se permite sin sesión
    sobre capas públicas; con sesión, sobre las capas que el usuario puede leer.

    El GeoJSON también se guarda en la conversión de formatos del núcleo
    (conversion_id): es lo único que se puede convertir sin sesión.

    export=true: exportar el resultado de la vista previa sin geometría, solo
    con los campos elegidos (preview_fields) y el resultado. No devuelve el
    GeoJSON, solo el conversion_id; exige que la capa permita la descarga.

    previous=[{field_name, formula, sources, field_units, unit}, ...]: añadir una
    columna a una capa temporal ya creada. El servidor no guarda nada: recibe la
    receta de la capa (los cálculos anteriores y su filtro), la valida y la
    recalcula entera en la misma consulta. Devuelve solo los valores de la
    columna nueva por clave primaria (values) y el conversion_id del resultado
    completo, con todas las columnas, para la descarga.
    """
    state = {}
    try:
        data = _parse_json_body(request)
        layer = Layer.objects.select_related(
            'datastore', 'datastore__workspace').get(id=int(data.get('layer_id')))
        project_layer_ids = _project_layer_ids(data.get('project_id'))
        _ensure_layers_in_project(project_layer_ids, layer)
        source_name, schema = _ensure_readable_postgis(request, layer)
        field_name = validate_identifier((data.get('field_name') or '').lower())
        if _valid_sql_name_regex.search(field_name) is None:
            raise FormulaError(_('Invalid field name: {0}').format(field_name))
        _validate_source_aliases(data.get('sources') or [])
        export = bool(data.get('export'))
        if export and not _temporary_downloadable(layer):
            raise PermissionError(_('The layer does not allow downloads'))
        previous = [] if export else _temporary_previous(data.get('previous'), field_name)
        appending = bool(previous)
        max_features = int(getattr(settings, 'CALCULATED_TEMPORARY_MAX_FEATURES', 50000))
        timeout_ms = int(getattr(settings, 'CALCULATED_TEMPORARY_TIMEOUT_S', 60)) * 1000

        iconn, _source, _schema = layer.get_db_connection()
        with iconn as con:
            compiled, info, _join = _compile_request(
                con, request, layer, data, project_layer_ids, schema, source_name, state,
                temporary=True)
            columns = [f.get('name') or f.get('column_name') for f in info]
            columns = [c for c in columns if c]
            for name in [field_name] + [p['field_name'] for p in previous]:
                if name in columns and not export:
                    raise FormulaError(
                        _('The layer already has a field called "{0}"').format(name))
            # Cálculos anteriores de la capa temporal: cada uno es una expresión
            # independiente (los JOIN son subconsultas), se compilan igual
            previous_sql = []
            for item in previous:
                compiled_prev, _info, _j = _compile_request(
                    con, request, layer, item, project_layer_ids, schema, source_name,
                    {}, temporary=True)
                previous_sql.append(compiled_prev['sql'])
            pk_columns = con.get_pk_columns(source_name, schema) or []
            pk_column = pk_columns[0] if len(pk_columns) == 1 else None
            if appending and not pk_column:
                raise FormulaError(_(
                    'The layer has no single primary key: a calculation cannot be added '
                    'to its temporary layer'))
            geom_columns = con.get_geometry_columns(source_name, schema=schema)
            # La exportación de la vista previa va sin geometría
            geom_column = geom_columns[0] if geom_columns and not export else None
            where = _build_filter_where(
                data.get('filter'),
                _filter_columns(con, layer, columns, source_name, schema, True),
                alias='t1')

            # Solo los campos visibles de la capa, sin los de control; al exportar,
            # solo los elegidos por el usuario
            if export:
                out_columns = _preview_fields(
                    layer, data.get('preview_fields'), columns, True)
            else:
                out_columns = _visible_columns(layer, columns)
            select_parts = [
                sqlbuilder.SQL('{0}.{1}').format(
                    sqlbuilder.Identifier('t1'), sqlbuilder.Identifier(c))
                for c in out_columns if c not in geom_columns
            ]
            if geom_column:
                geom = sqlbuilder.SQL('{0}.{1}').format(
                    sqlbuilder.Identifier('t1'), sqlbuilder.Identifier(geom_column))
                select_parts.append(sqlbuilder.SQL(
                    'CASE WHEN ST_SRID({g}) = 0 THEN ST_AsGeoJSON({g}, 8) '
                    'ELSE ST_AsGeoJSON(ST_Transform({g}, 4326), 8) END AS __geojson'
                ).format(g=geom))
            for index, expr in enumerate(previous_sql):
                select_parts.append(sqlbuilder.SQL(
                    '({expr})::double precision AS {alias}').format(
                        expr=sqlbuilder.SQL(expr),
                        alias=sqlbuilder.Identifier('__prev_%d' % index)))
            select_parts.append(sqlbuilder.SQL(
                '({expr})::double precision AS __result').format(
                    expr=sqlbuilder.SQL(compiled['sql'])))
            if pk_column:
                # Identificador de cada elemento: para añadir columnas después
                select_parts.append(sqlbuilder.SQL('{0}.{1} AS __pk').format(
                    sqlbuilder.Identifier('t1'), sqlbuilder.Identifier(pk_column)))
            query = sqlbuilder.SQL(
                'SELECT {cols} FROM {schema}.{table} AS t1 {where} {order} LIMIT {limit}'
            ).format(
                cols=sqlbuilder.SQL(', ').join(select_parts),
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(source_name),
                where=sqlbuilder.SQL('WHERE {0}').format(where) if where
                else sqlbuilder.SQL(''),
                order=sqlbuilder.SQL('ORDER BY {0}.{1}').format(
                    sqlbuilder.Identifier('t1'), sqlbuilder.Identifier(pk_column))
                if pk_column else sqlbuilder.SQL(''),
                limit=sqlbuilder.Literal(max_features + 1),
            )

            # Solo lectura y con tiempo máximo: la consulta nunca modifica la capa
            con.set_transaction()
            try:
                con.cursor.execute('SET TRANSACTION READ ONLY')
                con.cursor.execute(
                    sqlbuilder.SQL('SET LOCAL statement_timeout = {0}').format(
                        sqlbuilder.Literal(timeout_ms)))
                con.cursor.execute(query)
                names = [d[0] for d in con.cursor.description]
                rows = con.cursor.fetchall()
            finally:
                con.end_transaction_rollback()

        if len(rows) > max_features:
            raise FormulaError(_(
                'The result has more than {0} features. Filter the layer before '
                'calculating a temporary layer').format(max_features))

        features = []
        new_values = []
        for row in rows:
            values = dict(zip(names, row))
            geometry = values.pop('__geojson', None)
            result = values.pop('__result', None)
            pk_value = _json_value(values.pop('__pk', None))
            prev_values = [values.pop('__prev_%d' % i, None) for i in range(len(previous))]
            properties = {k: _json_value(v) for k, v in values.items()}
            for item, value in zip(previous, prev_values):
                properties[item['field_name']] = _json_value(value)
            properties[field_name] = _json_value(result)
            feature = {
                'type': 'Feature',
                'geometry': json.loads(geometry) if geometry else None,
                'properties': properties,
            }
            if pk_value is not None:
                feature['id'] = pk_value
            features.append(feature)
            if appending:
                new_values.append([pk_value, properties[field_name]])
        collection = {'type': 'FeatureCollection', 'features': features}

        from gvsigol_core.format_conversion import service as conversion
        downloadable = _temporary_downloadable(layer)
        conversion_id = None
        try:
            # Solo se guarda (y se puede convertir sin sesión) si se puede descargar
            if downloadable:
                conversion_id = conversion.store_generated(
                    json.dumps(collection).encode('utf-8'),
                    data.get('title') or '{0}_{1}'.format(layer.name, field_name),
                    conversion.ORIGIN_CALCULATED_TEMPORARY,
                    client=client_key(request))
        except conversion.ConversionError as exc:
            if exc.code == 'result_too_large':
                raise FormulaError(_(
                    'The result is too large. Filter the layer before calculating '
                    'a temporary layer'))
            if exc.code == 'server_busy':
                return _json_error(
                    _('The server is busy. Try again in a few minutes'), status=503)
            if exc.code == 'quota_exceeded':
                return _json_error(
                    _('You have reached the space allowed for temporary results. '
                      'Try again in a few minutes'), status=429)
            raise

        return JsonResponse({
            'status': 'ok',
            'field_name': field_name,
            'feature_count': len(features),
            'has_geometry': bool(geom_column),
            'conversion_id': conversion_id,
            'downloadable': downloadable,
            # Al añadir una columna solo viajan sus valores, no la capa otra vez
            'geojson': None if export or appending else collection,
            'values': new_values if appending else None,
            'one_to_many_aliases': [
                alias for alias, meta in (state.get('join_sources') or {}).items()
                if meta.get('is_many')
            ],
        })
    except PermissionError as exc:
        return HttpResponseForbidden(json.dumps({'status': 'error', 'message': str(exc)}),
                                     content_type='application/json')
    except (FormulaError, Layer.DoesNotExist, TypeError, ValueError) as exc:
        return _json_error(str(exc), extra=_one_to_many_hint(state.get('join_sources')))
    except Exception as exc:
        logger.exception('temporary calculated field')
        if 'statement timeout' in str(exc):
            return _json_error(_('The calculation took too long. Filter the layer and try again'))
        return _json_error(str(exc), extra=_one_to_many_hint(state.get('join_sources')))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@_ui_language
def calculated_field_create(request):
    """
    Create or update a double column and fill it once.

    Modes:
      - create: ADD COLUMN + UPDATE (default)
      - update: UPDATE an existing numeric column (no ADD COLUMN)
      - same layer / JOIN into current or explicitly joined layer
    """
    created_column = None
    target_layer = None
    join_sources = None
    try:
        data = _parse_json_body(request)
        layer_id = int(data.get('layer_id'))
        mode = (data.get('mode') or 'create').strip().lower()
        if mode not in ('create', 'update'):
            raise FormulaError(_('Invalid calculator mode'))
        project_layer_ids = _project_layer_ids(data.get('project_id'))
        layer = Layer.objects.select_related(
            'datastore', 'datastore__workspace', 'datastore__workspace__server', 'layer_group'
        ).get(id=layer_id)
        _ensure_layers_in_project(project_layer_ids, layer)
        source_name, schema = _ensure_manageable_postgis(request, layer, require_flag=True)

        field_name = validate_identifier((data.get('field_name') or '').lower())
        for ctrl in getattr(settings, 'CONTROL_FIELDS', []):
            if field_name == ctrl.get('name'):
                raise FormulaError(_('The field name "{0}" is a reserved name').format(field_name))
        if _valid_sql_name_regex.search(field_name) is None:
            raise FormulaError(_('Invalid field name: {0}').format(field_name))

        formula = data.get('formula') or ''
        field_units = data.get('field_units') or {}
        unit = data.get('unit')
        # On update an empty title must keep the titles the field already has
        title = (data.get('title') or '').strip()
        if not title and mode == 'create':
            title = field_name
        sources = data.get('sources') or []  # [{layer_id, alias, join_field_self, join_field_other}]
        _validate_source_aliases(sources)
        destination_mode = data.get('destination_mode') or 'current_layer'
        if mode == 'update' and destination_mode != 'current_layer':
            # Updating an existing column is only offered on the layer the
            # calculator was opened from
            raise FormulaError(
                _('Existing attributes can only be updated on the current layer'))
        if destination_mode not in ('current_layer', 'existing_layer'):
            raise FormulaError(_('The result can only be stored in a participating layer'))
        target_layer_id = data.get('target_layer_id')

        target_layer = layer
        if destination_mode == 'existing_layer':
            if not target_layer_id:
                raise FormulaError(_('A destination layer is required'))
            source_layer_ids = {
                int(source['layer_id']) for source in sources if source.get('layer_id')
            }
            if int(target_layer_id) not in source_layer_ids:
                raise FormulaError(
                    _('The destination layer must be one of the explicitly joined layers'))
            target_layer = Layer.objects.select_related(
                'datastore', 'datastore__workspace', 'datastore__workspace__server', 'layer_group'
            ).get(id=int(target_layer_id))
            _ensure_layers_in_project(project_layer_ids, target_layer)
            _ensure_manageable_postgis(request, target_layer, require_flag=True)
            if not _same_connection(layer, target_layer):
                raise FormulaError(_('Target layer must share the same database connection'))

        username = _request_user(request).username
        iconn, t_source, t_schema = target_layer.get_db_connection()

        # ADD COLUMN, UPDATE and control fields form a single PostGIS
        # transaction: any error rolls the table back to its previous state
        history_label = 'Calculadora: campo {0}'.format(field_name)
        with iconn as con, _PostgisTransaction(con, history_label) as tx:
            # Build allowed fields and aliases
            numeric, info = _get_numeric_fields(con, schema, source_name)
            allowed = set()
            field_map = {}  # qualified or bare -> (schema, table, field, alias)
            unit_layers = [('t1' if sources else '', layer, schema, source_name, info)]

            if not sources:
                for f in numeric:
                    allowed.add(f)
                    field_map[f] = (schema, source_name, f, None)
            else:
                # t1 = current/base layer for formula references
                base_alias = 't1'
                for f in numeric:
                    q = '{0}.{1}'.format(base_alias, f)
                    allowed.add(q)
                    field_map[q] = (schema, source_name, f, base_alias)
                for idx, src in enumerate(sources):
                    other = Layer.objects.get(id=int(src['layer_id']))
                    _ensure_join_source(request, layer, other, project_layer_ids)
                    # same connection object already open; use schema/table from other
                    o_params = _layer_params(other)
                    o_schema = o_params.get('schema', 'public')
                    o_source = other.source_name or other.name
                    alias = validate_identifier(src.get('alias') or ('t' + str(idx + 2)))
                    onum, oinfo = _get_numeric_fields(con, o_schema, o_source)
                    for f in onum:
                        q = '{0}.{1}'.format(alias, f)
                        allowed.add(q)
                        field_map[q] = (o_schema, o_source, f, alias)
                    join_self = validate_identifier(
                        src.get('join_field_self') or src.get('join_field_current'))
                    join_other = validate_identifier(src.get('join_field_other'))
                    _ensure_join_fields(info, oinfo, join_self, join_other)
                    unit_layers.append((alias, other, o_schema, o_source, oinfo))
                    src['_resolved'] = {
                        'alias': alias,
                        'schema': o_schema,
                        'table': o_source,
                        'join_self': join_self,
                        'join_other': join_other,
                        'layer': other,
                    }

                # Writing back to the base layer supports 1:N via aggregates
                # (correlated subqueries). Writing into a joined layer still
                # requires a deterministic 1:1 / N:1 lookup.
                if target_layer.id == layer.id:
                    join_sources = _build_join_sources(
                        con, [src['_resolved'] for src in sources])
                else:
                    for src in sources:
                        r = src['_resolved']
                        # Destination side can be N in an N:1 write-back; only
                        # extra lookup joins must stay unique.
                        if r['layer'].id == target_layer.id:
                            continue
                        _check_unique_join_keys(
                            con, r['schema'], r['table'], r['join_other'])

            def resolver(name):
                meta = field_map.get(name)
                if not meta:
                    raise FormulaError(_('Unknown field: {0}').format(name))
                _s, _t, field, alias = meta
                if alias:
                    return '"{0}"."{1}"'.format(alias, field)
                return '"{0}"'.format(field)

            field_units = _enforce_configured_units(field_units, con, unit_layers)
            data['field_units'] = field_units
            if mode == 'update':
                # Overwriting a field with a configured unit: the result keeps it
                t_info = info if target_layer.id == layer.id else _get_numeric_fields(con, t_schema, t_source)[1]
                target_unit = _enforce_configured_units(
                    {}, con, [('', target_layer, t_schema, t_source, t_info)]).get(field_name)
                if target_unit:
                    unit = target_unit['unit']
                    data['unit'] = unit
            compiled = compile_formula(
                formula, allowed, resolver,
                field_units=field_units, result_unit=data.get('unit'),
                join_sources=join_sources, base_alias='t1')
            if target_layer.id != layer.id and compiled.get('used_aggregates'):
                raise FormulaError(
                    _('Aggregations can only be used when the result is stored '
                      'on the current layer'))
            result_sql = '({0})::double precision'.format(compiled['sql'])

            existing_info = con.get_fields_info(t_source, schema=t_schema)
            existing = [f.get('name') or f.get('column_name') for f in existing_info]
            existing_types = {
                (f.get('name') or f.get('column_name')):
                    (f.get('type') or f.get('data_type') or '').lower()
                for f in existing_info
            }

            if mode == 'create':
                if field_name in existing:
                    raise FormulaError(_('Field already exists: {0}').format(field_name))
                con.add_column(t_schema, t_source, field_name, 'double precision')
            else:
                if field_name not in existing:
                    raise FormulaError(_('Field does not exist: {0}').format(field_name))
                if _is_field_locked(target_layer, field_name):
                    raise FormulaError(
                        _('The field "{0}" is locked: it is not editable in the layer configuration')
                        .format(field_name))
                pks = set(con.get_pk_columns(t_source, t_schema) or [])
                geoms = set(con.get_geometry_columns(t_source, t_schema) or [])
                if field_name in pks:
                    raise FormulaError(_('Cannot update the primary key'))
                if field_name in geoms:
                    raise FormulaError(_('Cannot update a geometry column'))
                dtype = existing_types.get(field_name, '')
                if dtype not in _NUMERIC_TYPES:
                    raise FormulaError(
                        _('Only numeric fields can be updated: {0}').format(field_name))

            # Only the rows the user has filtered in the attribute table get a
            # value; the rest stay untouched (NULL on create, previous value on update)
            base_columns = {f.get('name') or f.get('column_name') for f in info}
            table_filter = data.get('filter')

            if not sources:
                row_filter = _build_filter_where(table_filter, base_columns)
                update_q = sqlbuilder.SQL(
                    'UPDATE {schema}.{table} SET {assignments} {where}'
                ).format(
                    schema=sqlbuilder.Identifier(t_schema),
                    table=sqlbuilder.Identifier(t_source),
                    assignments=_set_clause(
                        field_name, result_sql,
                        _control_field_assignments(existing, username, exclude=field_name)),
                    where=sqlbuilder.SQL('WHERE {0}').format(row_filter) if row_filter
                    else sqlbuilder.SQL(''),
                )
                con.cursor.execute(update_q)
            elif target_layer.id == layer.id:
                # Base-layer destination: expression already embeds correlated
                # subqueries for joins / aggregates, so no FROM join is needed.
                target_alias = '__calculated_target'
                rewritten = compiled['sql'].replace(
                    '"t1".', '"{0}".'.format(target_alias))
                row_filter = _build_filter_where(
                    table_filter, base_columns, alias=target_alias)
                result_sql2 = '({0})::double precision'.format(rewritten)
                update_q = sqlbuilder.SQL(
                    'UPDATE {schema}.{table} AS {target} '
                    'SET {assignments} {where}'
                ).format(
                    schema=sqlbuilder.Identifier(t_schema),
                    table=sqlbuilder.Identifier(t_source),
                    target=sqlbuilder.Identifier(target_alias),
                    assignments=_set_clause(
                        field_name, result_sql2,
                        _control_field_assignments(
                            existing, username, exclude=field_name, target=target_alias)),
                    where=sqlbuilder.SQL('WHERE {0}').format(row_filter) if row_filter
                    else sqlbuilder.SQL(''),
                )
                con.cursor.execute(update_q)
            else:
                # Writing into a joined layer: classic UPDATE ... FROM join.
                # Requires unique keys on the lookup side (checked above).
                target_alias = '__calculated_target'
                target_sources = [
                    src for src in sources
                    if src['_resolved']['layer'].id == target_layer.id
                ]
                if len(target_sources) != 1:
                    raise FormulaError(
                        _('The destination layer must occur exactly once in the JOIN'))

                from_clauses = []
                where_parts = []
                target_r = target_sources[0]['_resolved']
                # Updating the joined side is only deterministic for a
                # one-to-one relation in this direction.
                _check_unique_join_keys(
                    con, schema, source_name, target_r['join_self'])
                rewritten = compiled['sql'].replace(
                    '"{0}".'.format(target_r['alias']),
                    '"{0}".'.format(target_alias))
                from_clauses.append(sqlbuilder.SQL(
                    '{schema}.{table} AS t1'
                ).format(
                    schema=sqlbuilder.Identifier(schema),
                    table=sqlbuilder.Identifier(source_name),
                ))
                where_parts.append(sqlbuilder.SQL(
                    't1.{js} = {target}.{jo}'
                ).format(
                    js=sqlbuilder.Identifier(target_r['join_self']),
                    target=sqlbuilder.Identifier(target_alias),
                    jo=sqlbuilder.Identifier(target_r['join_other']),
                ))

                for src in sources:
                    r = src['_resolved']
                    if r['layer'].id == target_layer.id:
                        continue
                    from_clauses.append(sqlbuilder.SQL(
                        '{schema}.{table} AS {alias}'
                    ).format(
                        schema=sqlbuilder.Identifier(r['schema']),
                        table=sqlbuilder.Identifier(r['table']),
                        alias=sqlbuilder.Identifier(r['alias']),
                    ))
                    where_parts.append(sqlbuilder.SQL(
                        't1.{js} = {alias}.{jo}'
                    ).format(
                        js=sqlbuilder.Identifier(r['join_self']),
                        alias=sqlbuilder.Identifier(r['alias']),
                        jo=sqlbuilder.Identifier(r['join_other']),
                    ))

                row_filter = _build_filter_where(
                    table_filter, base_columns, alias='t1')
                if row_filter is not None:
                    where_parts.append(row_filter)

                result_sql2 = '({0})::double precision'.format(rewritten)
                update_q = sqlbuilder.SQL(
                    'UPDATE {schema}.{table} AS {target} '
                    'SET {assignments} FROM {joins} WHERE {where}'
                ).format(
                    schema=sqlbuilder.Identifier(t_schema),
                    table=sqlbuilder.Identifier(t_source),
                    target=sqlbuilder.Identifier(target_alias),
                    assignments=_set_clause(
                        field_name, result_sql2,
                        _control_field_assignments(
                            existing, username, exclude=field_name, target=target_alias)),
                    joins=sqlbuilder.SQL(', ').join(from_clauses),
                    where=sqlbuilder.SQL(' AND ').join(where_parts),
                )
                con.cursor.execute(update_q)

            if mode == 'create':
                # GeoServer only sees the new column once it is committed; if
                # publishing fails afterwards the column is dropped again
                tx.commit()
                created_column = (t_schema, t_source, field_name)

            with transaction.atomic():
                conf_manager = _refresh_layer_publication(target_layer)
                extra = {
                    'calculated_sources': _calculated_sources_meta(sources),
                    'calculated_base': _calculated_base_meta(layer),
                }
                if title:
                    for lang_code, _lang_name in getattr(settings, 'LANGUAGES', (('es', 'Spanish'),)):
                        extra['title-' + lang_code] = title
                _store_field_meta(
                    target_layer, field_name, formula, unit=unit,
                    dimension=compiled.get('result_dimension'),
                    extra=extra,
                    conf_manager=conf_manager,
                )
                if tx.open:
                    # Updates do not change the schema, so the PostGIS
                    # transaction stays open until the layer metadata is
                    # stored and both are undone together on failure
                    tx.commit()

        return JsonResponse({
            'status': 'ok',
            'mode': mode,
            'field_name': field_name,
            'layer_id': target_layer.id,
            'layer_name': target_layer.name,
            'destination_mode': destination_mode,
            'result_dimension': compiled.get('result_dimension'),
            'result_dimension_label': dimension_label(compiled.get('result_dimension')),
            'one_to_many_aliases': [
                alias for alias, meta in (join_sources or {}).items()
                if meta.get('is_many')
            ],
        })

    except PermissionError as exc:
        return HttpResponseForbidden(json.dumps({'status': 'error', 'message': str(exc)}),
                                     content_type='application/json')
    except (FormulaError, Layer.DoesNotExist, TypeError, ValueError) as exc:
        _drop_created_column(target_layer, created_column)
        return _json_error(str(exc), extra=_one_to_many_hint(join_sources))
    except Exception as exc:
        logger.exception('create calculated field')
        _drop_created_column(target_layer, created_column)
        return _json_error(str(exc), extra=_one_to_many_hint(join_sources))

