# -*- coding: utf-8 -*-
"""
Plantillas de procesos de geoETL: un proceso ya montado para un caso habitual, que se rellena con unos
pocos datos («Nuevo › Desde plantilla…» en el listado de procesos).

Plantilla «Datos en tiempo real» (realtime): lee una fuente cada pocos minutos y deja dos tablas:
  - actual: una fila por elemento con su última lectura (salida «Actualizar o insertar» por el
    identificador);
  - histórico: todas las lecturas con su fecha (salida «Añadir» con «Numerar las filas en destino» y
    «Conservar solo los últimos N días»).

    Entrada JSON (con geometría) → Mantener campos → Fecha de lectura ─┬→ Actualizar o insertar (actual)
                                                                      └→ Añadir (histórico)

Tipo de fuente (params['source']): 'json' (por defecto: GeoJSON o consulta de ArcGIS) o una plataforma
de sensores ('fiware', 'sensorthings', 'sentilo'). Con sensores la entrada es el nodo correspondiente
(input_Fiware…) y params['source_params'] lleva sus parámetros con las mismas claves que su diálogo
del editor (api, entity-type…). Los permisos de la conexión «api» los comprueba la vista.

Crear el proceso (create_realtime_process):
  1. Vuelve a leer la fuente (con los controles de etl_security, no se fía de lo que mande el navegador).
  2. Crea las dos tablas vacías con los mismos nombres y tipos de columna que escribirá la entrada JSON,
     más fecha_lectura, la geometría y sus índices.
  3. Escribe esa lectura como primera lectura: así las capas nacen con datos y con su extensión bien
     calculada (una tabla vacía se publica con la extensión 0,0,-1,-1; comprobado en la F2.0).
  4. Publica las dos capas si se pide: la actual con «Ver en tiempo real» y el histórico con la
     dimensión temporal por fecha_lectura.
  5. Guarda el proceso como un proceso normal (lo mismo que «Subir»). No lo ejecuta ni lo programa.
Si algo falla, deshace lo creado (capas, tablas y proceso) y avisa.
"""
import json
import logging
import re
import uuid

import pandas as pd
import psycopg2
from psycopg2 import sql

from . import etl_json, etl_sensor_nodes, etl_sensors
from .etl_security import UnsafeUrl, fetch_public_url

LOG = logging.getLogger('gvsigol')

DATE_FIELD = 'fecha_lectura'
GEOMETRY_FIELD = 'wkb_geometry'
RESERVED_FIELDS = {'ogc_fid', GEOMETRY_FIELD, DATE_FIELD}
IDENTIFIER = re.compile(r'^[a-z_][a-z0-9_]{0,62}$')
DEFAULT_RETENTION_DAYS = 30
DEFAULT_REFRESH_MS = 60000
MIN_INTERVAL, MAX_INTERVAL = 1, 1440     # minutos entre lecturas (los mismos límites que gvsigol_plugin_realtime)
SAMPLE_ROWS = 3

# Tipos de fuente de sensores: nodo del editor y parámetros que admite (las claves de su diálogo; «url» va aparte)
SENSOR_SOURCES = {
    'fiware': ('input_Fiware', ('api', 'entity-type', 'ngsi-version', 'fiware-service', 'fiware-servicepath',
                                'query', 'geometry-attr', 'date-attr', 'ld-context', 'group-by')),
    'sensorthings': ('input_SensorThings', ('api', 'sta-filter')),
    'sentilo': ('input_Sentilo', ('api', 'provider', 'sensor-type', 'per')),
}
SOURCE_LABELS = {'fiware': 'FIWARE (NGSI)', 'sensorthings': 'SensorThings', 'sentilo': 'Sentilo'}

TEMPLATES = {
    'realtime': {
        'title': 'Datos en tiempo real',
        'description': 'Lee una fuente cada pocos minutos: la última lectura en una tabla y todas las '
                       'lecturas, con su fecha, en otra.',
    },
}

# Geometrías simples y su versión múltiple
_MULTI = {'POINT': 'MULTIPOINT', 'LINESTRING': 'MULTILINESTRING', 'POLYGON': 'MULTIPOLYGON'}


class TemplateError(Exception):
    """Error que se puede mostrar al usuario tal cual."""


# ------------------------------------------------------------------ lienzo del editor (draw2d)
def _uid():
    return str(uuid.uuid4())


def _port(kind, name):
    is_input = kind == 'input'
    return {
        'type': 'draw2d.InputPort' if is_input else 'draw2d.OutputPort', 'id': _uid(), 'width': 10, 'height': 10,
        'alpha': 1, 'selectable': False, 'draggable': True, 'angle': 0, 'userData': {},
        'cssClass': 'draw2d_InputPort' if is_input else 'draw2d_OutputPort',
        'bgColor': 'rgba(79,104,112,1)', 'color': 'rgba(27,27,27,1)', 'stroke': 1, 'dasharray': None,
        'maxFanOut': 9007199254740991, 'name': name, 'semanticGroup': 'global',
        'port': 'draw2d.InputPort' if is_input else 'draw2d.OutputPort',
        'locator': 'draw2d.layout.locator.InputPortLocator' if is_input else 'draw2d.layout.locator.OutputPortLocator',
        'locatorAttr': {},
    }


def node(node_type, label, x, y, parameters, schema, schema_old=None):
    """Nodo con el formato que guarda el editor (entidad «Entrada» y, en transformaciones, «Salida»)."""
    has_input = node_type.startswith(('trans_', 'output_'))
    has_output = not node_type.startswith('output_')
    entity_in = {'text': 'Entrada', 'id': _uid(), 'parameters': [parameters], 'schema': schema}
    if schema_old is not None:
        entity_in['schemaold'] = schema_old
    entities = [entity_in]
    if has_input and has_output:
        entities.append(dict(entity_in, text='Salida', id=_uid(), parameters=[dict(parameters)]))
    ports = []
    if has_input:
        ports.append(_port('input', 'input_' + entities[0]['id']))
    if has_output:
        ports.append(_port('output', 'output_' + entities[-1]['id']))
    return {
        'type': node_type, 'id': _uid(), 'x': x, 'y': y, 'width': 150, 'height': 80, 'alpha': 1,
        'selectable': True, 'draggable': True, 'angle': 0, 'userData': {}, 'cssClass': node_type, 'ports': ports,
        'bgColor': 'rgba(219,221,222,1)', 'color': 'rgba(215,215,215,1)', 'stroke': 1, 'radius': 3,
        'dasharray': None, 'gap': 0, 'name': label, 'entities': entities,
    }


def connection(source, target, schema):
    out_port = [p for p in source['ports'] if p['name'].startswith('output')][0]['name']
    in_port = [p for p in target['ports'] if p['name'].startswith('input')][0]['name']
    return {
        'type': 'draw2d.Connection', 'id': _uid(), 'alpha': 1, 'selectable': True, 'draggable': True, 'angle': 0,
        'userData': {'0': schema}, 'cssClass': 'draw2d_Connection', 'stroke': 1, 'color': 'rgba(20,21,23,1)',
        'outlineStroke': 1, 'outlineColor': 'rgba(20,21,23,1)',
        'policy': 'draw2d.policy.line.LineSelectionFeedbackPolicy', 'vertex': [],
        'router': 'draw2d.layout.connection.SplineConnectionRouter', 'radius': 3,
        'source': {'node': source['id'], 'port': out_port},
        'target': {'node': target['id'], 'port': in_port, 'decoration': 'draw2d.decoration.connection.ArrowDecorator'},
    }


def source_spec(params):
    """(tipo, parámetros del nodo) de la fuente pedida: ('json', None) o un tipo de SENSOR_SOURCES."""
    kind = str(params.get('source') or 'json').strip().lower()
    if kind == 'json':
        return kind, None
    if kind not in SENSOR_SOURCES:
        raise TemplateError('Tipo de fuente desconocido: %s' % kind)
    raw = params.get('source_params') or {}
    if not isinstance(raw, dict):
        raise TemplateError('Parámetros de la fuente no válidos.')
    keys = SENSOR_SOURCES[kind][1]
    dicc = {k: str(raw.get(k) if raw.get(k) is not None else '').strip()[:500] for k in keys}
    dicc['url'] = (params.get('url') or '').strip()
    dicc['max-items'] = ''          # el máximo del servidor (ETL_SENSORS_MAX_ITEMS)
    return kind, dicc


def _source_node(url, source, source_params, fields):
    if source == 'json':
        return node('input_Json', 'Fuente', 40, 160,
                    {'api-rest': 'true', 'url': url, 'json-file': '', 'geometry': True}, fields)
    node_type = SENSOR_SOURCES[source][0]
    parameters = dict(source_params, url=url)
    return node(node_type, SOURCE_LABELS[source], 40, 160, parameters, fields)


def realtime_canvas(url, connection_name, schema, fields, id_field, table_current, table_history,
                    retention_days=DEFAULT_RETENTION_DAYS, source='json', source_params=None):
    """Lienzo de la plantilla «Datos en tiempo real» (lista de nodos y conexiones del editor)."""
    source_fields = list(fields)
    with_date = source_fields + [DATE_FIELD]
    # Las listas get_* son las opciones del desplegable que el editor guarda junto al valor elegido
    output = {'db-option': connection_name, 'schema-name-option': schema, 'get_schema-name-option': [schema],
              'order': '0', 'preserve-fid': False, 'create-gvsigol-fields': False}
    n_in = _source_node(url, source, source_params, source_fields)
    n_keep = node('trans_KeepAttr', 'Mantener campos', 260, 160, {'attr': source_fields}, source_fields, source_fields)
    n_date = node('trans_CurrentDate', 'Fecha de lectura', 480, 160, {'attr': DATE_FIELD, 'checkbox': 'true'},
                  with_date, source_fields)
    n_current = node('output_Postgis', 'Actual: ' + table_current, 720, 60,
                     dict(output, tablename=table_current, get_tablename=[table_current], match=id_field,
                          operation='UPSERT'),
                     with_date, with_date)
    n_history = node('output_Postgis', 'Histórico: ' + table_history, 720, 260,
                     dict(output, tablename=table_history, get_tablename=[table_history], match='', operation='APPEND',
                          renumber=True,
                          **{'retention-days': str(retention_days or ''), 'retention-field': DATE_FIELD}),
                     with_date, with_date)
    return [n_in, n_keep, n_date, n_current, n_history,
            connection(n_in, n_keep, source_fields), connection(n_keep, n_date, source_fields),
            connection(n_date, n_current, with_date), connection(n_date, n_history, with_date)]


# ------------------------------------------------------------------ probar la fuente
def _column_type(dtype):
    """Tipo de PostgreSQL para una columna de pandas, como lo crearía la entrada JSON (to_sql)."""
    name = str(dtype)
    if name in ('Int8', 'Int16', 'Int32', 'Int64', 'int8', 'int16', 'int32', 'int64'):
        return 'bigint'
    if name.startswith('float') or name.startswith('Float'):
        return 'double precision'
    if name in ('bool', 'boolean'):
        return 'boolean'
    if name.startswith('datetime64'):
        return 'timestamp'
    return 'text'


def _geometry_kind(wkts):
    """Tipo de geometría común (POINT, MULTILINESTRING…) o None si no hay; error si se mezclan."""
    kinds = {w.split('(', 1)[0].strip().split(' ')[0].upper() for w in wkts if w}
    if not kinds:
        return None
    if len(kinds) == 1:
        return kinds.pop()
    raise TemplateError('La fuente mezcla tipos de geometría (%s); de momento la plantilla necesita '
                        'uno solo.' % ', '.join(sorted(kinds)))


def _extent(wkts):
    from shapely import wkt as shapely_wkt
    bounds = None
    for text in wkts:
        if not text:
            continue
        b = shapely_wkt.loads(text).bounds
        bounds = b if bounds is None else (min(bounds[0], b[0]), min(bounds[1], b[1]),
                                           max(bounds[2], b[2]), max(bounds[3], b[3]))
    return list(bounds) if bounds else None


def _read_sensors(source, source_params):
    node_type = SENSOR_SOURCES[source][0]
    try:
        df = etl_sensor_nodes.read_node(node_type, source_params)
    except (etl_sensors.SensorSourceError, UnsafeUrl) as exc:
        raise TemplateError(str(exc))
    except Exception as exc:
        raise TemplateError('No se ha podido leer la fuente: %s' % exc)
    if etl_json.GEOMETRY_WKT not in df.columns or not df[etl_json.GEOMETRY_WKT].any():
        raise TemplateError('La fuente no devuelve ningún elemento con ubicación.')
    return df, source


def read_source(url, source='json', source_params=None):
    """(DataFrame con geometría, formato) de la fuente, descargada con los controles de seguridad."""
    if source != 'json':
        return _read_sensors(source, dict(source_params or {}, url=url))
    try:
        text = fetch_public_url(url)
    except UnsafeUrl as exc:
        raise TemplateError(str(exc))
    except Exception as exc:
        raise TemplateError('No se ha podido leer la fuente: %s' % exc)
    try:
        obj = json.loads(text)
    except ValueError:
        raise TemplateError('La fuente no devuelve JSON.')
    fmt = etl_json.json_format(obj)
    if fmt == 'json':
        raise TemplateError('La fuente no es GeoJSON ni una consulta de ArcGIS: no trae geometría.')
    try:
        df = etl_json.lstrip_text_columns(etl_json.frame_from_text(text, with_geometry=True))
    except Exception as exc:
        raise TemplateError(str(exc))
    return df, fmt


def probe_source(url, source='json', source_params=None):
    """Lo que ve el usuario al pulsar «Probar»: formato, elementos, campos, geometría y ejemplos."""
    df, fmt = read_source(url, source, source_params)
    wkts = df[etl_json.GEOMETRY_WKT].tolist() if etl_json.GEOMETRY_WKT in df.columns else []
    attrs = df.drop(columns=[etl_json.GEOMETRY_WKT], errors='ignore')
    fields = []
    for column in attrs.columns:
        values = attrs[column]
        # dropna quita None, NaN y pd.NA (columnas enteras con vacíos); «v == v» falla con pd.NA
        sample = next(iter(values.dropna().tolist()), None)
        fields.append({
            'name': str(column), 'type': _column_type(values.dtype),
            'unique': bool(values.notna().all() and values.is_unique),
            'sample': None if sample is None else str(sample)[:80],
            'reserved': str(column).lower() in RESERVED_FIELDS,
        })
    rows = json.loads(attrs.head(SAMPLE_ROWS).to_json(orient='records', date_format='iso'))
    return {
        'format': fmt, 'count': int(len(df)), 'fields': fields, 'rows': rows,
        'geometry': _geometry_kind(wkts), 'srid': df.attrs.get('srid'),
        'without_geometry': sum(1 for w in wkts if not w), 'extent': _extent(wkts),
        'id_candidates': [f['name'] for f in fields if f['unique'] and not f['reserved']],
        'version': df.attrs.get('version'), 'truncated': bool(df.attrs.get('truncated')),
    }


# ------------------------------------------------------------------ crear el proceso
def _check_identifier(value, what):
    value = (value or '').strip()
    if not IDENTIFIER.match(value):
        raise TemplateError('%s: solo minúsculas, números y «_», empezando por una letra (máx. 63).' % what)
    return value


def _target_connection(datastore):
    params = json.loads(datastore.connection_params)
    return psycopg2.connect(host=params['host'], port=params['port'], dbname=params['database'],
                            user=params['user'], password=params['passwd'])


def _table_exists(cur, schema, table):
    cur.execute('SELECT to_regclass(%s)', ['"%s"."%s"' % (schema, table)])
    return cur.fetchone()[0] is not None


def _create_table(cur, schema, table, columns, id_field, geometry_kind, srid, history):
    t = sql.SQL('{}.{}').format(sql.Identifier(schema), sql.Identifier(table))
    cols = [sql.SQL('ogc_fid serial PRIMARY KEY')]
    cols += [sql.SQL('{} {}').format(sql.Identifier(name), sql.SQL(kind)) for name, kind in columns]
    cols.append(sql.SQL('{} timestamp').format(sql.Identifier(DATE_FIELD)))
    cols.append(sql.SQL('{} geometry({}, {})').format(sql.Identifier(GEOMETRY_FIELD), sql.SQL(geometry_kind),
                                                       sql.Literal(int(srid))))
    cur.execute(sql.SQL('CREATE TABLE {} ({})').format(t, sql.SQL(', ').join(cols)))
    cur.execute(sql.SQL('CREATE INDEX {} ON {} ({})').format(
        sql.Identifier(table + '_' + id_field[:20] + '_idx'), t, sql.Identifier(id_field)))
    cur.execute(sql.SQL('CREATE INDEX {} ON {} USING gist ({})').format(
        sql.Identifier(table + '_geom_idx'), t, sql.Identifier(GEOMETRY_FIELD)))
    if history:
        cur.execute(sql.SQL('CREATE INDEX {} ON {} ({})').format(
            sql.Identifier(table + '_fecha_idx'), t, sql.Identifier(DATE_FIELD)))


def _plain(value):
    """Valor de pandas/numpy como tipo de Python que entiende psycopg2 (nulos incluidos)."""
    try:
        if value is None or bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    if hasattr(value, 'item'):
        return value.item()
    return value


def _insert_reading(cur, schema, table, df, names, srid):
    t = sql.SQL('{}.{}').format(sql.Identifier(schema), sql.Identifier(table))
    insert = sql.SQL('INSERT INTO {} ({}, {}, {}) VALUES ({}, now(), ST_GeomFromText(%s, %s))').format(
        t, sql.SQL(', ').join(sql.Identifier(n) for n in names), sql.Identifier(DATE_FIELD),
        sql.Identifier(GEOMETRY_FIELD), sql.SQL(', ').join(sql.Placeholder() for _ in names))
    # Los elementos sin geometría se guardan con ella vacía, igual que hace el proceso al ejecutarse
    # (input_Json con «Leer también la geometría»): así la primera lectura y las siguientes coinciden.
    count = 0
    for record in df.to_dict(orient='records'):
        wkt = record.get(etl_json.GEOMETRY_WKT) or None
        cur.execute(insert, [_plain(record.get(n)) for n in names] + [wkt, int(srid)])
        count += 1
    return count


def _publish(user, datastore, layer_group, table, title, srid, history, refresh_ms):
    from gvsigol_services import geographic_servers, utils as services_utils
    from gvsigol_services.layer_publish import publish_postgis_resource
    from gvsigol_services.models import Layer

    publish_postgis_resource(user=user, datastore=datastore, layer_group=layer_group, name=table, title=title,
                             has_geometry=True, properties={'native_srs': 'EPSG:%d' % int(srid), 'visible': False})
    layer = Layer.objects.get(datastore=datastore, name=table)
    if history:
        layer.time_enabled = True
        layer.time_enabled_field = DATE_FIELD
        layer.time_enabled_endfield = ''
        layer.time_presentation = 'CONTINUOUS_INTERVAL'
        layer.time_resolution = 'minute'
        layer.time_resolution_minute = 1
        layer.time_default_value_mode = 'MAXIMUM'
        layer.time_default_value = ''
        layer.save()
        server = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
        services_utils.set_time_enabled(server, layer)
    else:
        layer.real_time = True
        layer.update_interval = int(refresh_ms)
        layer.save()
    return layer


def create_realtime_process(user, params):
    """
    Crea las tablas, la primera lectura, las capas (si se pide) y el proceso de la plantilla.

    params: name, description, url, id_field, fields (lista; vacía = todos),
            datastore («workspace/nombre», como el nodo Publicar capa, o id),
            table_current, table_history, retention_days, publish (bool), layer_group (nombre o id),
            title_current, title_history, refresh_ms, expected_interval (minutos entre lecturas, para el
            flujo de gvsigol_plugin_realtime; vacío = refresco de la capa),
            source y source_params (tipo de fuente; ver source_spec).
    Devuelve {'workspace_id', 'layers': [...], 'rows'}; TemplateError con un mensaje para el usuario.
    """
    from gvsigol_services.models import Datastore, LayerGroup
    from .etl_layer_publish import _rollback, check_datastore_allowed, find_datastore
    from .etl_raster_publish import _resolve
    from .models import ETLworkspaces
    from .views import name_user_exists

    name = (params.get('name') or '').strip()
    if not name:
        raise TemplateError('Indica un nombre para el proceso.')
    if name_user_exists(None, name, user.username):
        raise TemplateError('Ya tienes un proceso llamado «%s».' % name)
    table_current = _check_identifier(params.get('table_current'), 'Tabla actual')
    table_history = _check_identifier(params.get('table_history'), 'Tabla histórico')
    if table_current == table_history:
        raise TemplateError('La tabla actual y la del histórico deben ser distintas.')
    try:
        retention_days = int(params.get('retention_days') or 0)
    except (TypeError, ValueError):
        raise TemplateError('Los días que se conservan deben ser un número entero.')
    if retention_days < 0:
        raise TemplateError('Los días que se conservan no pueden ser negativos.')
    expected_interval = None
    if str(params.get('expected_interval') or '').strip():
        try:
            expected_interval = int(params.get('expected_interval'))
        except (TypeError, ValueError):
            expected_interval = 0
        if not MIN_INTERVAL <= expected_interval <= MAX_INTERVAL:
            raise TemplateError('Los minutos entre lecturas deben ser un entero entre %d y %d.'
                                % (MIN_INTERVAL, MAX_INTERVAL))

    value = str(params.get('datastore') or '').strip()
    datastore = Datastore.objects.filter(id=int(value)).first() if value.isdigit() else None
    if datastore is None and value:
        try:
            datastore = find_datastore(value)
        except ValueError as exc:
            raise TemplateError(str(exc))
    if datastore is None or 'postgis' not in (datastore.type or '').lower():
        raise TemplateError('Elige un almacén PostGIS.')
    try:
        check_datastore_allowed(user, datastore)
    except PermissionError as exc:
        raise TemplateError(str(exc))
    publish = params.get('publish') in (True, 'true', '1', 1)
    layer_group = None
    if publish:
        if not params.get('layer_group'):
            raise TemplateError('Elige el grupo de capas donde publicarlas.')
        try:
            layer_group = _resolve(LayerGroup, params.get('layer_group'), 'el grupo de capas')
        except ValueError as exc:
            raise TemplateError(str(exc))

    url = (params.get('url') or '').strip()
    source, source_params = source_spec(params)
    df, _fmt = read_source(url, source, source_params)
    wkts = df[etl_json.GEOMETRY_WKT].tolist() if etl_json.GEOMETRY_WKT in df.columns else []
    geometry_kind = _geometry_kind(wkts)
    if not geometry_kind:
        raise TemplateError('La fuente no trae geometría.')
    srid = df.attrs.get('srid')
    if not srid:
        raise TemplateError('La fuente no indica su sistema de referencia.')

    available = [str(c) for c in df.columns if c != etl_json.GEOMETRY_WKT]
    fields = [f for f in (params.get('fields') or available) if f in available]
    id_field = (params.get('id_field') or '').strip()
    if id_field not in available:
        raise TemplateError('Elige el campo que identifica cada elemento.')
    if id_field not in fields:
        fields.insert(0, id_field)
    clash = [f for f in fields if f.lower() in RESERVED_FIELDS]
    if clash:
        raise TemplateError('Quita estos campos, que la plantilla usa para lo suyo: %s.' % ', '.join(clash))
    columns = [(f, _column_type(df[f].dtype)) for f in fields]

    schema = datastore.get_schema_name()
    con = _target_connection(datastore)
    created_tables, published, workspace, layers = [], [], None, []
    try:
        with con:
            with con.cursor() as cur:
                for table in (table_current, table_history):
                    if _table_exists(cur, schema, table):
                        raise TemplateError('Ya existe la tabla «%s» en el almacén. Usa otro nombre.' % table)
                for table, history in ((table_current, False), (table_history, True)):
                    _create_table(cur, schema, table, columns, id_field, geometry_kind, srid, history)
                    created_tables.append(table)
                rows = _insert_reading(cur, schema, table_current, df, fields, srid)
                _insert_reading(cur, schema, table_history, df, fields, srid)
        if publish:
            refresh_ms = int(params.get('refresh_ms') or DEFAULT_REFRESH_MS)
            for table, title, history in (
                    (table_current, params.get('title_current') or table_current, False),
                    (table_history, params.get('title_history') or table_history, True)):
                published.append(table)
                layers.append(_publish(user, datastore, layer_group, table, title, srid, history, refresh_ms))
        canvas = realtime_canvas(url, datastore.connection.name, schema, fields, id_field, table_current,
                                 table_history, retention_days, source, source_params)
        workspace = ETLworkspaces(name=name, description=(params.get('description') or '').strip(),
                                  workspace=json.dumps(canvas), username=user.username)
        workspace.save()
    except Exception as exc:
        LOG.exception('Plantilla de geoETL: no se ha podido crear «%s»; se deshace lo creado', name)
        for table in published:
            _rollback(datastore, table)          # capa, estilo, recurso de GeoServer y tabla
        con2 = _target_connection(datastore)
        try:
            with con2, con2.cursor() as cur:
                for table in created_tables:
                    cur.execute(sql.SQL('DROP TABLE IF EXISTS {}.{}').format(sql.Identifier(schema), sql.Identifier(table)))
        finally:
            con2.close()
        if workspace is not None and workspace.pk:
            workspace.delete()
        if isinstance(exc, TemplateError):
            raise
        raise TemplateError('No se ha podido crear el proceso: %s' % exc)
    finally:
        con.close()
    stream_id = None
    if len(layers) == 2:
        if expected_interval is None:    # sin el campo: el refresco de la capa, en minutos
            refresh_ms = int(params.get('refresh_ms') or DEFAULT_REFRESH_MS)
            expected_interval = max(MIN_INTERVAL, int(round(refresh_ms / 60000.0)))
        stream_id = register_realtime_stream(user, layers[0], layers[1], id_field, name, workspace.id,
                                             expected_interval)
    return {'workspace_id': workspace.id, 'layers': published, 'rows': rows, 'stream_id': stream_id}


def register_realtime_stream(user, layer, history_layer, id_field, name, workspace_id, expected_interval):
    """
    Da de alta el flujo en gvsigol_plugin_realtime si está instalado (si no, no hace nada). No es
    imprescindible: un fallo se registra y el proceso queda creado igual (el flujo se puede dar de alta
    a mano en «Flujos en tiempo real»). `expected_interval`: minutos entre lecturas.
    Devuelve el id del flujo o None.
    """
    from django.apps import apps
    if not apps.is_installed('gvsigol_plugin_realtime'):
        return None
    try:
        from gvsigol_plugin_realtime.services import register_stream
        stream = register_stream(layer, history_layer, id_field, DATE_FIELD, expected_interval, name=name,
                                 etl_workspace_id=workspace_id, user=None)
        if not stream.created_by:
            stream.created_by = user.username
            stream.save(update_fields=['created_by'])
        return stream.pk
    except Exception:
        LOG.exception('Plantilla de geoETL: no se ha podido dar de alta el flujo en tiempo real de «%s»', name)
        return None
