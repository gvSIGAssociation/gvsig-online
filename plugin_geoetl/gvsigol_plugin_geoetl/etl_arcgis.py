# -*- coding: utf-8 -*-
"""
Entrada «ArcGIS» de geoETL: capas y tablas de un servicio ArcGIS REST (FeatureServer o MapServer).

Se diferencia de pegar una consulta en la entrada JSON en que:
  - lee la capa entera aunque supere el máximo por consulta del servicio: pide la lista de
    identificadores y luego los elementos por tramos de identificador (sirve también en servidores
    antiguos sin paginación). Si al final falta algún elemento, falla: nunca deja una copia incompleta;
  - usa los tipos que declara el servicio (las fechas, que ArcGIS da en milisegundos, quedan como fecha);
  - deja nombres de columna utilizables: sin el prefijo de la tabla de origen ni símbolos, y sin las
    medidas internas de la geometría (Shape.STArea()…);
  - guarda polígonos y líneas siempre como múltiples, con su SRID, para que la capa se pueda publicar.

Parámetros del nodo: url, layer (número), fields (lista; vacía = todos), where, epsg (vacío = el de la
capa) y geometry. Las descargas pasan por etl_security (no se puede apuntar a la red interna).
"""
import io
import json
import re
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import unquote, urlencode, urlparse

import pandas as pd
import requests

from . import etl_json
from .etl_security import HostNotFound, UnsafeUrl, fetch_public_url
from .settings import GEOETL_DB

PAGE_SIZE = 2000
# Tramos que se piden a la vez: pocos, para no cargar servidores ajenos
WORKERS = 3
TIMEOUT = (10, 120)
# Segundos de espera antes de cada reintento cuando se corta la red o el servicio está saturado
RETRY_WAITS = (2, 5, 10, 20, 40)
GEOMETRY_COLUMN = 'wkb_geometry'

_SERVICE_RE = re.compile(r'^(?P<service>.*/(?:FeatureServer|MapServer))(?:/(?P<layer>\d+))?(?:/.*)?$', re.IGNORECASE)
_INTEGER_TYPES = ('esriFieldTypeOID', 'esriFieldTypeInteger', 'esriFieldTypeSmallInteger', 'esriFieldTypeBigInteger')
_FLOAT_TYPES = ('esriFieldTypeDouble', 'esriFieldTypeSingle')
_SKIPPED_TYPES = ('esriFieldTypeGeometry', 'esriFieldTypeBlob', 'esriFieldTypeRaster')
# geometryType de ArcGIS: (tipo PostGIS, ¿pasar a múltiple?)
_GEOMETRY_TYPES = {
    'esriGeometryPoint': ('Point', False),
    'esriGeometryMultipoint': ('MultiPoint', True),
    'esriGeometryPolyline': ('MultiLineString', True),
    'esriGeometryPolygon': ('MultiPolygon', True),
}


class ArcgisError(Exception):
    """No se puede leer el servicio; el mensaje es para el usuario."""


class ArcgisUnavailable(ArcgisError):
    """No se llega al servicio (DNS, conexión, saturación): pedir menos elementos no lo arregla, esperar sí."""


# ------------------------------------------------------------------ peticiones
def _get(url, **params):
    params['f'] = 'json'
    try:
        text = fetch_public_url('%s?%s' % (url, urlencode(params)), timeout=TIMEOUT)
    except HostNotFound as exc:
        raise ArcgisUnavailable('No se ha podido conectar con el servicio ArcGIS: %s' % exc) from exc
    except UnsafeUrl:
        raise
    except Exception as exc:
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
        if status:
            kind = ArcgisUnavailable if status in (429, 503) else ArcgisError
            raise kind('El servicio ArcGIS ha respondido con un error (HTTP %s).' % status) from exc
        # Si conecta pero tarda demasiado en responder, sí puede ayudar pedir menos elementos
        slow = isinstance(exc, requests.ReadTimeout) or 'Read timed out' in str(exc)
        kind = ArcgisUnavailable if isinstance(exc, requests.ConnectionError) and not slow else ArcgisError
        raise kind('No se ha podido conectar con el servicio ArcGIS: %s' % exc) from exc
    try:
        data = json.loads(text)
    except ValueError:
        raise ArcgisError('La dirección no responde como un servicio ArcGIS REST.')
    if not isinstance(data, dict):
        raise ArcgisError('La dirección no responde como un servicio ArcGIS REST.')
    error = data.get('error')
    if isinstance(error, dict):          # ArcGIS devuelve los errores con HTTP 200
        if error.get('code') in (401, 403, 498, 499):
            raise ArcgisError('El servicio ArcGIS no es público: pide iniciar sesión.')
        parts = [error.get('message')] + list(error.get('details') or [])
        parts = [str(p) for i, p in enumerate(parts) if p and p not in parts[:i]]
        raise ArcgisError('Error del servicio ArcGIS (%s): %s' % (error.get('code', '?'), ' '.join(parts)[:300]))
    return data


def _public_get(url, **params):
    """Como _get, con los errores de dirección no permitida también como ArcgisError."""
    try:
        return _get(url, **params)
    except UnsafeUrl as exc:
        raise ArcgisError(str(exc)) from exc


def split_url(url):
    """(URL del servicio, número de capa o None) de una URL de servicio, de capa o de consulta."""
    text = str(url or '').strip()
    if not text:
        raise ArcgisError('Falta la URL del servicio ArcGIS.')
    parsed = urlparse(text)
    match = _SERVICE_RE.match(unquote(parsed.path))
    if parsed.scheme not in ('http', 'https') or not match:
        if '/apps/' in parsed.path or '/home/' in parsed.path or 'id=' in parsed.query:
            raise ArcgisError('Ese enlace es de un visor o una ficha de ArcGIS, no de un servicio. La URL del '
                              'servicio acaba en /FeatureServer o /MapServer.')
        raise ArcgisError('La URL debe ser la de un servicio ArcGIS: acaba en /FeatureServer o /MapServer.')
    # Se corta sobre la ruta original para conservar sus caracteres codificados
    raw = re.match(r'^.*/(?:FeatureServer|MapServer)(?=/|$)', parsed.path, re.IGNORECASE)
    if not raw:
        raise ArcgisError('La URL debe ser la de un servicio ArcGIS: acaba en /FeatureServer o /MapServer.')
    layer = match.group('layer')
    return '%s://%s%s' % (parsed.scheme, parsed.netloc, raw.group(0)), int(layer) if layer is not None else None


def list_layers(url):
    """Capas y tablas que se pueden leer: [{'id', 'name'}], y la capa que indica la propia URL."""
    service, layer = split_url(url)
    info = _public_get(service)
    items = []
    for item in (info.get('layers') or []) + (info.get('tables') or []):
        if item.get('subLayerIds') or item.get('type') in ('Group Layer', 'Raster Layer', 'Annotation Layer'):
            continue
        items.append({'id': item.get('id'), 'name': str(item.get('name') or item.get('id'))})
    if not items:
        raise ArcgisError('El servicio no tiene capas de entidades ni tablas.')
    return {'layers': items, 'layer': layer}


# ------------------------------------------------------------------ definición de la lectura
def _text(dicc, key):
    value = dicc.get(key)
    return '' if value is None else str(value).strip()


def _field_list(value):
    if isinstance(value, str):
        value = value.split(',')
    return [str(v).strip() for v in value or [] if str(v).strip() and str(v).strip() != '*']


def _column_name(name, used):
    """Nombre de columna sin prefijo de tabla ni símbolos, y único (sin distinguir mayúsculas)."""
    base = re.sub(r'\W+', '_', name.rsplit('.', 1)[-1]).strip('_')[:55] or 'campo'
    column, n = base, 1
    while column.lower() in used:
        n += 1
        column = '%s_%d' % (base, n)
    used.add(column.lower())
    return column


class Layer:
    """Una capa y lo que se va a leer de ella, según los parámetros del nodo."""

    def __init__(self, dicc, retry=False):
        # retry: en la ejecución se espera a que vuelva el servicio; el diálogo responde enseguida
        self._waits = RETRY_WAITS if retry else ()
        self._closing = threading.Event()
        service, url_layer = split_url(dicc.get('url'))
        layer = _text(dicc, 'layer')
        if not layer and url_layer is not None:
            layer = str(url_layer)
        if not layer.isdigit():
            raise ArcgisError('Falta elegir la capa del servicio ArcGIS.')
        self.url = '%s/%s' % (service, layer)
        info = self._request(self.url)
        self.name = info.get('name') or layer
        self.where = _text(dicc, 'where') or '1=1'
        if 'Query' not in str(info.get('capabilities') or 'Query'):
            raise ArcgisError('La capa «%s» no permite consultar sus datos.' % self.name)

        fields = [f for f in info.get('fields') or [] if isinstance(f, dict) and f.get('name')]
        self.oid = info.get('objectIdField') or next(
            (f['name'] for f in fields if f.get('type') == 'esriFieldTypeOID'), None)
        try:
            maximum = int(info.get('maxRecordCount') or 0)
        except (TypeError, ValueError):
            maximum = 0
        self.page_size = min(maximum, PAGE_SIZE) if maximum > 0 else PAGE_SIZE

        geometry = dicc.get('geometry')
        wants_geometry = geometry is None or str(geometry).lower() not in ('false', '')
        self.geometry_type = info.get('geometryType') if wants_geometry else None
        if self.geometry_type and self.geometry_type not in _GEOMETRY_TYPES:
            raise ArcgisError('La geometría de la capa «%s» (%s) no se puede leer.' % (self.name, self.geometry_type))
        self.srid = self._srid(info, _text(dicc, 'epsg')) if self.geometry_type else None

        readable = [f for f in fields if f.get('type') not in _SKIPPED_TYPES]
        selected = _field_list(dicc.get('fields'))
        if selected:
            by_name = {f['name'].lower(): f for f in readable}
            missing = [s for s in selected if s.lower() not in by_name]
            if missing:
                raise ArcgisError('La capa «%s» ya no tiene estos campos: %s.' % (self.name, ', '.join(missing)))
            readable = [by_name[s.lower()] for s in selected]
        else:
            # Shape.STArea(), Shape.STLength(): medidas que calcula la base de datos de origen
            readable = [f for f in readable if not f['name'].endswith('()')]
        self.all_fields = not selected
        self.total = 0
        used = {GEOMETRY_COLUMN} if self.geometry_type else set()
        self.fields = [(f['name'], _column_name(f['name'], used), f.get('type')) for f in readable]

    def _request(self, url, **params):
        """_public_get con reintentos si no se llega al servicio."""
        for seconds in self._waits:
            try:
                return _public_get(url, **params)
            except ArcgisUnavailable as exc:
                print('ArcGIS: %s Se reintenta en %d s.' % (exc, seconds))
                if self._closing.wait(seconds):     # han detenido el proceso o ha fallado otro tramo
                    raise
        return _public_get(url, **params)

    @staticmethod
    def _srid(info, epsg):
        if epsg:
            code = re.sub(r'^EPSG:', '', epsg, flags=re.IGNORECASE)
            if not code.isdigit() or int(code) == 0:
                raise ArcgisError('El EPSG «%s» no es válido.' % epsg)
            return int(code)
        reference = info.get('sourceSpatialReference') or (info.get('extent') or {}).get('spatialReference') or {}
        srid = etl_json.arcgis_srid({'spatialReference': reference})
        # Los códigos propios de Esri (o un sistema sin código) no están en PostGIS: el servicio lo pasa a 4326
        return srid if srid and srid <= 32767 else 4326

    @property
    def columns(self):
        return [column for _, column, _ in self.fields] + ([GEOMETRY_COLUMN] if self.geometry_type else [])

    def count(self):
        return int(_public_get(self.url + '/query', where=self.where, returnCountOnly='true').get('count') or 0)

    # -------------------------------------------------------------- lectura
    def _query(self, where):
        params = {'where': where, 'outFields': '*' if self.all_fields else ','.join(n for n, _, _ in self.fields),
                  'returnGeometry': 'true' if self.geometry_type else 'false'}
        if self.geometry_type:
            params.update(outSR=self.srid, returnZ='false', returnM='false')
        return self._request(self.url + '/query', **params)

    def _read_ids(self, ids):
        """Elementos de un tramo de identificadores; si la respuesta no cabe, lo parte por la mitad."""
        where = '%s >= %d AND %s <= %d' % (self.oid, ids[0], self.oid, ids[-1])
        if self.where != '1=1':
            where = '(%s) AND %s' % (self.where, where)
        try:
            data = self._query(where)
            if not data.get('exceededTransferLimit'):
                yield data
                return
            error = ArcgisError('El servicio no entrega completo el elemento %d.' % ids[0])
        except ArcgisUnavailable:
            raise
        except (UnsafeUrl, ArcgisError) as exc:
            error = exc
        if len(ids) == 1:
            raise ArcgisError(str(error)) from error
        middle = len(ids) // 2
        yield from self._read_ids(ids[:middle])
        yield from self._read_ids(ids[middle:])

    def _read_ahead(self, chunks):
        """Respuestas de los tramos, en orden, con WORKERS peticiones adelantadas como mucho."""
        from . import etl_cancel
        pending, waiting = deque(), iter(chunks)
        pool = ThreadPoolExecutor(WORKERS)
        try:
            while True:
                while len(pending) < WORKERS:
                    chunk = next(waiting, None)
                    if chunk is None:
                        break
                    pending.append(pool.submit(lambda c: list(self._read_ids(c)), chunk))
                if not pending:
                    return
                # Se espera a ratos para atender el botón Detener también durante los reintentos
                while not wait([pending[0]], timeout=2).done:
                    etl_cancel.check()
                yield from pending.popleft().result()
        finally:
            self._closing.set()
            for future in pending:
                future.cancel()
            pool.shutdown(wait=True)

    def pages(self):
        """Respuestas de consulta que, juntas, tienen todos los elementos; falla si falta alguno."""
        ids = None
        if self.oid:
            ids = self._request(self.url + '/query', where=self.where, returnIdsOnly='true').get('objectIds')
            ids = sorted(set(ids or []))
            expected, read = len(ids), 0
            self.total = expected
            for data in self._read_ahead([ids[i:i + self.page_size] for i in range(0, expected, self.page_size)]):
                read += len(data.get('features') or [])
                yield data
            # Más de los esperados es normal (altas durante la lectura); menos, una copia incompleta
            if read < expected:
                raise ArcgisError('Lectura incompleta de «%s»: %d de %d elementos.' % (self.name, read, expected))
            return
        # Tablas o vistas sin identificador: una sola consulta, que debe bastar
        try:
            data = self._query(self.where)
        except UnsafeUrl as exc:
            raise ArcgisError(str(exc)) from exc
        if data.get('exceededTransferLimit'):
            raise ArcgisError('«%s» no tiene identificador y supera el máximo por consulta del servicio: no se '
                              'puede leer entera. Usa un filtro.' % self.name)
        yield data

    def frame(self, data):
        """DataFrame de una respuesta con las columnas y los tipos de la capa (y la geometría en WKT)."""
        features = [f for f in data.get('features') or [] if isinstance(f, dict)]
        records = [f.get('attributes') or {} for f in features]
        out = {}
        for name, column, kind in self.fields:
            out[column] = _typed([r.get(name) for r in records], kind)
        df = pd.DataFrame(out, index=range(len(records)))
        if self.geometry_type:
            df[etl_json.GEOMETRY_WKT] = pd.Series(
                [etl_json._wkt(etl_json.esri_geometry(f.get('geometry'))) for f in features],
                index=df.index, dtype='object')
        return df

    def column_types(self):
        """[(columna, tipo de PostgreSQL)] de la tabla del nodo."""
        out = []
        for _, column, kind in self.fields:
            if kind in _INTEGER_TYPES:
                out.append((column, 'bigint'))
            elif kind in _FLOAT_TYPES:
                out.append((column, 'double precision'))
            elif kind == 'esriFieldTypeDate':
                out.append((column, 'timestamp'))
            else:
                out.append((column, 'text'))
        if self.geometry_type:
            out.append((GEOMETRY_COLUMN, 'geometry(%s,%d)' % (_GEOMETRY_TYPES[self.geometry_type][0], self.srid)))
        return out

    def copy_rows(self, df):
        """El DataFrame de frame() como CSV para COPY: vacío sin comillas es nulo y "" es texto vacío."""
        columns = []
        for _, column, kind in self.fields:
            values = df[column].astype(object).where(df[column].notna(), None).tolist()
            if kind == 'esriFieldTypeDate':
                values = [None if v is None else v.isoformat() for v in values]
            columns.append(values)
        if self.geometry_type:
            multi = _GEOMETRY_TYPES[self.geometry_type][1]
            columns.append([_ewkt(v, self.srid, multi) for v in df[etl_json.GEOMETRY_WKT]])
        buffer = io.StringIO()
        for row in zip(*columns):
            buffer.write(','.join('' if v is None else '"%s"' % str(v).replace('"', '""') for v in row) + '\n')
        buffer.seek(0)
        return buffer


def _ewkt(wkt, srid, multi):
    """EWKT para PostGIS; con multi, una geometría simple pasa a múltiple de una parte."""
    if not isinstance(wkt, str):
        return None
    if multi and not wkt.startswith('MULTI'):
        kind, _, coordinates = wkt.partition(' ')
        wkt = 'MULTI%s (%s)' % (kind, coordinates)
    return 'SRID=%d;%s' % (srid, wkt)


def _typed(values, kind):
    if kind in _INTEGER_TYPES:
        return pd.Series([None if v is None else int(v) for v in values], dtype='Int64')
    if kind in _FLOAT_TYPES:
        return pd.to_numeric(pd.Series(values, dtype='object'), errors='coerce').astype('float64')
    if kind == 'esriFieldTypeDate':
        # Milisegundos desde 1970 en UTC
        return pd.to_datetime(pd.Series(values, dtype='object'), unit='ms', errors='coerce')
    return pd.Series([None if v is None else str(v).replace('\x00', '').strip(' ') for v in values], dtype='object')


# ------------------------------------------------------------------ nodo
def layer_info(dicc):
    """Lo que enseña el diálogo al elegir una capa: campos, elementos y sistema de referencia."""
    layer = Layer(dict(dicc, fields=[], where='', epsg='', geometry='true'))
    return {'fields': [name for name, _, _ in layer.fields], 'count': layer.count(), 'srid': layer.srid,
            'geometry': bool(layer.geometry_type)}


def schema(dicc):
    """Columnas que dejará el nodo; cuenta los elementos para comprobar también el filtro."""
    layer = Layer(dicc)
    return {'schema': layer.columns, 'count': layer.count()}


def input_Arcgis(dicc):
    import psycopg2
    from psycopg2 import sql
    from . import etl_cancel

    layer = Layer(dicc, retry=True)
    table_name = dicc['id']
    table = sql.Identifier(GEOETL_DB['schema'], table_name)
    total = 0
    con = psycopg2.connect(user=GEOETL_DB['user'], password=GEOETL_DB['password'], host=GEOETL_DB['host'],
                           port=GEOETL_DB['port'], database=GEOETL_DB['database'])
    try:
        cur = con.cursor()
        types = layer.column_types()
        cur.execute(sql.SQL('DROP TABLE IF EXISTS {}').format(table))
        cur.execute(sql.SQL('CREATE TABLE {} ({})').format(table, sql.SQL(', ').join(
            sql.SQL('{} {}').format(sql.Identifier(column), sql.SQL(kind)) for column, kind in types)))
        con.commit()
        copy = sql.SQL('COPY {} ({}) FROM STDIN WITH (FORMAT csv)').format(
            table, sql.SQL(', ').join(sql.Identifier(column) for column, _ in types)).as_string(con)
        for data in layer.pages():
            df = layer.frame(data)
            cur.copy_expert(copy, layer.copy_rows(df))
            # Por tramos, para que se vea crecer. Si la lectura falla a medias, el nodo falla y la salida no se escribe
            con.commit()
            total += len(df)
            etl_cancel.report(total, layer.total)
    finally:
        con.close()
    print('ArcGIS: %d elementos leídos de «%s».' % (total, layer.name))
    return [table_name]
