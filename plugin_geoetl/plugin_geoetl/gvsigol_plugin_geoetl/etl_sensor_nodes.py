# -*- coding: utf-8 -*-
"""
Nodos de entrada de plataformas de sensores: input_Fiware, input_SensorThings e input_Sentilo.

Leen con etl_sensors y escriben la tabla del nodo igual que la entrada JSON con geometría (wkb_geometry
en EPSG:4326). La clave de la conexión «API con clave» (parámetro «api») solo se envía al servidor de la
conexión; los permisos de uso de la conexión los comprueba el motor antes de ejecutar (etl_security).

Parámetros comunes: api (conexión, opcional en FIWARE y SensorThings), url y max-items.
"""
from . import etl_json, etl_sensors
from .settings import GEOETL_DB

SCHEMA_MAX_ITEMS = 1000


def _text(dicc, key, default=''):
    value = dicc.get(key)
    if value is None:
        return default
    return str(value).strip()


def _max_items(dicc, cap=None):
    try:
        value = int(_text(dicc, 'max-items') or 0)
    except ValueError:
        value = 0
    value = value if value > 0 else etl_sensors.max_items_default()
    value = min(value, etl_sensors.max_items_default())
    return min(value, cap) if cap else value


def reader_params(node_type, dicc, cap=None):
    """(tipo de lector, parámetros del lector) a partir de los parámetros del nodo."""
    common = {'url': _text(dicc, 'url'), 'max_items': _max_items(dicc, cap)}
    if node_type == 'input_Fiware':
        return 'fiware', dict(common,
                              entity_type=_text(dicc, 'entity-type'),
                              version=_text(dicc, 'ngsi-version', 'auto') or 'auto',
                              service=_text(dicc, 'fiware-service'),
                              service_path=_text(dicc, 'fiware-servicepath'),
                              query=_text(dicc, 'query'),
                              geometry_attr=_text(dicc, 'geometry-attr', 'location') or 'location',
                              date_attr=_text(dicc, 'date-attr', 'dateObserved'),
                              context=_text(dicc, 'ld-context'),
                              group_attr=_text(dicc, 'group-by'))
    if node_type == 'input_SensorThings':
        return 'sensorthings', dict(common, filter_text=_text(dicc, 'sta-filter'))
    if node_type == 'input_Sentilo':
        return 'sentilo', dict(common,
                               provider=_text(dicc, 'provider'),
                               sensor_type=_text(dicc, 'sensor-type'),
                               per=_text(dicc, 'per', 'component') or 'component')
    raise etl_sensors.SensorSourceError('Nodo de sensores desconocido: %s' % node_type)


def read_node(node_type, dicc, cap=None):
    """DataFrame del nodo (con la columna WKT), con la clave de su conexión si la tiene."""
    kind, params = reader_params(node_type, dicc, cap)
    if kind == 'sentilo' and not _text(dicc, 'api'):
        raise etl_sensors.SensorSourceError('Sentilo necesita una conexión «API con clave» con la identity key.')
    secret = etl_sensors.connection_secret(_text(dicc, 'api'), params['url'])
    return etl_sensors.read_sensors(kind, params, secret)


def schema_columns(node_type, dicc):
    """Columnas que dejará el nodo en su tabla (las del lector, con wkb_geometry en lugar del WKT)."""
    df = read_node(node_type, dicc, SCHEMA_MAX_ITEMS)
    columns = [c for c in df.columns if c != etl_json.GEOMETRY_WKT]
    if etl_json.GEOMETRY_WKT in df.columns and 'wkb_geometry' not in columns:
        columns.append('wkb_geometry')
    return columns


def _write(node_type, dicc):
    from sqlalchemy import create_engine
    from .etl_tasks import _json_geometry_to_wkb

    try:
        df = read_node(node_type, dicc)
    except etl_sensors.SensorSourceError as exc:
        raise Exception(str(exc))
    if df.attrs.get('truncated'):
        print('%s: se ha llegado al máximo de elementos (%s); el resto no se ha leído.'
              % (node_type, _max_items(dicc)))
    table_name = dicc['id']
    conn_string = 'postgresql://%s:%s@%s:%s/%s' % (GEOETL_DB['user'], GEOETL_DB['password'], GEOETL_DB['host'],
                                                    GEOETL_DB['port'], GEOETL_DB['database'])
    db = create_engine(conn_string)
    conn = db.connect()
    try:
        df.to_sql(table_name, con=conn, schema=GEOETL_DB['schema'], if_exists='replace', index=False)
    finally:
        conn.close()
        db.dispose()
    _json_geometry_to_wkb(table_name, etl_sensors.SRID, 'wkb_geometry' in df.columns)
    return [table_name]


def input_Fiware(dicc):
    return _write('input_Fiware', dicc)


def input_SensorThings(dicc):
    return _write('input_SensorThings', dicc)


def input_Sentilo(dicc):
    return _write('input_Sentilo', dicc)
