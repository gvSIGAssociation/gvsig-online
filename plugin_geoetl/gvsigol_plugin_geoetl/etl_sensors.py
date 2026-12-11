# -*- coding: utf-8 -*-
"""
Lectores de plataformas de sensores para geoETL: FIWARE (NGSI v2 y NGSI-LD), OGC SensorThings y Sentilo.

Cada lector devuelve la última lectura de cada elemento como una tabla, igual que la entrada JSON con
«Leer también la geometría»:

  - una fila por elemento (entidad FIWARE, Thing de SensorThings, componente o sensor de Sentilo);
  - sus valores en columnas con nombres válidos en PostgreSQL (minúsculas y «_»);
  - FECHA_OBS con la fecha de la observación (UTC, sin zona) cuando la fuente la da;
  - la geometría en WKT en etl_json.GEOMETRY_WKT y su SRID (4326) en df.attrs['srid'].

df.attrs también lleva 'units' (unidad de cada columna, si la fuente la da) y 'truncated' (se ha llegado
al máximo de elementos). Las descargas usan etl_security.fetch_public_url: solo direcciones públicas o las de
ETL_ALLOWED_INTERNAL_HOSTS, tamaño máximo por respuesta y credenciales que no salen del servidor pedido.

Los errores para el usuario se lanzan como SensorSourceError con un mensaje en español.
"""
import json
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import quote, urljoin, urlparse

import pandas as pd

from . import etl_json
from .etl_security import UnsafeUrl, fetch_public_url

FECHA_OBS = 'fecha_observacion'
SRID = 4326
PAGE_SIZE = 1000          # máximo de NGSI v2 y NGSI-LD por página
STA_PAGE_SIZE = 200
MAX_PAGES = 200
DEFAULT_MAX_ITEMS = 10000


class SensorSourceError(Exception):
    """No se ha podido leer la fuente; el mensaje es para el usuario."""


# ------------------------------------------------------------------ utilidades comunes
def max_items_default():
    try:
        from gvsigol_plugin_geoetl import settings as settings_geoetl
        return int(getattr(settings_geoetl, 'ETL_SENSORS_MAX_ITEMS', DEFAULT_MAX_ITEMS) or DEFAULT_MAX_ITEMS)
    except Exception:
        return DEFAULT_MAX_ITEMS


def column_name(text, fallback='campo'):
    """Nombre de columna para PostgreSQL: «dateObserved» → date_observed, «Anzahl Räder» → anzahl_rader."""
    text = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', str(text or ''))
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii').lower()
    text = re.sub(r'[^a-z0-9]+', '_', text).strip('_')
    if not text:
        text = fallback
    if text[0].isdigit():
        text = 'c_' + text
    return text[:63]


def _unique(name, used):
    base, n = name, 2
    while name in used:
        suffix = '_%d' % n
        name = base[:63 - len(suffix)] + suffix
        n += 1
    used.add(name)
    return name


def _lat_lon_text(text):
    """Punto a partir de «lat lon» o «lat, lon» (Sentilo, geo:point de FIWARE). Si hay varios, el primero."""
    parts = re.split(r'[\s,;]+', str(text).strip())
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except (IndexError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {'type': 'Point', 'coordinates': [lon, lat]}


LON_KEYS = ('lng', 'lon', 'long', 'longitude')


def _lat_lon_object(value):
    """Punto a partir de un objeto {lat, lng} (o lon, long, longitude; p. ej. Connecta de la DIVAL)."""
    lat = value.get('lat', value.get('latitude'))
    lon = next((value[k] for k in LON_KEYS if k in value), None)
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {'type': 'Point', 'coordinates': [lon, lat]}


def geometry_wkt(value):
    """WKT de una ubicación en cualquiera de las formas habituales, o None.

    GeoJSON (geometría o Feature), un atributo normalizado {'value': …} de FIWARE, un objeto {lat, lng} o
    texto «lat lon».
    """
    if isinstance(value, str):
        text = value.strip()
        if text.startswith('{'):
            try:
                return geometry_wkt(json.loads(text))
            except ValueError:
                return None
        return etl_json._wkt(_lat_lon_text(text))
    if not isinstance(value, dict):
        return None
    if value.get('type') == 'Feature':
        return etl_json._wkt(value.get('geometry'))
    if value.get('type') == 'FeatureCollection':
        features = value.get('features') or []
        return geometry_wkt(features[0]) if features else None
    if 'coordinates' in value:
        return etl_json._wkt(value)
    if ('lat' in value or 'latitude' in value) and any(k in value for k in LON_KEYS):
        return etl_json._wkt(_lat_lon_object(value))
    if 'value' in value:
        return geometry_wkt(value['value'])
    return None


def parse_time(value):
    """Fecha UTC sin zona (para «timestamp» de PostgreSQL) a partir de ISO 8601, un intervalo ISO
    («inicio/fin»: se toma el fin), el formato de Sentilo (dd/MM/yyyyTHH:mm:ss) o milisegundos."""
    if value is None or value == '':
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).replace(tzinfo=None)
    text = str(value).strip()
    if '/' in text and 'T' in text and re.match(r'^\d{2}/\d{2}/\d{4}T', text):
        try:
            return datetime.strptime(text[:19], '%d/%m/%YT%H:%M:%S')
        except ValueError:
            return None
    if '/' in text:
        text = text.split('/')[-1]
    try:
        stamp = pd.Timestamp(text)
    except (ValueError, TypeError):
        return None
    if pd.isna(stamp):
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert('UTC').tz_localize(None)
    return stamp.to_pydatetime()


def _number(value):
    """Convierte a número el texto numérico (Sentilo manda «28.6»); lo demás se queda como está."""
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return value
        return int(number) if number.is_integer() and '.' not in value and 'e' not in value.lower() else number
    return value


def _frame(rows, geometries, units=None, truncated=False):
    df = etl_json._records_frame(rows)
    if FECHA_OBS in df.columns:
        df[FECHA_OBS] = pd.to_datetime(df[FECHA_OBS], errors='coerce')
    df = etl_json._with_geometry(df, geometries, SRID)
    df.attrs['units'] = {k: v for k, v in (units or {}).items() if v}
    df.attrs['truncated'] = bool(truncated)
    return df


def _base(url):
    url = str(url or '').strip()
    if not url:
        raise SensorSourceError('Falta la URL de la fuente.')
    return url.rstrip('/')


def _query(params):
    """Cadena de consulta que respeta la sintaxis de SensorThings ($expand=…(…;…)) y de NGSI (q=a==1)."""
    return '&'.join('%s=%s' % (k, quote(str(v), safe="$(),;=/:@'*!")) for k, v in params.items()
                    if v not in (None, ''))


def _get_json(url, headers=None, secret_headers=None, what='la fuente'):
    try:
        text = fetch_public_url(url, headers=headers, secret_headers=secret_headers)
    except UnsafeUrl as exc:
        raise SensorSourceError(str(exc))
    except Exception as exc:
        raise SensorSourceError(_http_message(exc, what))
    try:
        return json.loads(text)
    except ValueError:
        raise SensorSourceError('La respuesta de %s no es JSON.' % what)


def _http_message(exc, what):
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None)
    detail = ''
    if response is not None:
        try:
            body = response.json()
            if isinstance(body, dict):
                detail = body.get('description') or body.get('message') or body.get('detail') or ''
                if not detail and isinstance(body.get('error'), str):
                    detail = body['error']
        except Exception:
            detail = ''
    detail = (' (%s)' % str(detail)[:200]) if detail else ''
    if status in (401, 403):
        return 'La fuente rechaza las credenciales (HTTP %s)%s. Revisa la conexión elegida.' % (status, detail)
    if status == 404:
        return 'No se encuentra %s (HTTP 404)%s. Revisa la URL y los filtros.' % (what, detail)
    if status == 429:
        return 'La fuente limita el número de peticiones (HTTP 429). Lee con menos frecuencia.'
    if status:
        return 'La fuente ha respondido con un error (HTTP %s)%s.' % (status, detail)
    return 'No se ha podido leer %s: %s' % (what, exc)


# ------------------------------------------------------------------ FIWARE (NGSI v2 y NGSI-LD)
def _fiware_value(value):
    """Valor de un atributo en forma clave-valor o normalizada ({'type', 'value'})."""
    if isinstance(value, dict) and 'value' in value and ('type' in value or 'metadata' in value):
        return value['value']
    if isinstance(value, dict) and value.get('type') == 'Relationship' and 'object' in value:
        return value['object']
    return value


def _fiware_rows(entities, geometry_attr, date_attr, max_items):
    rows, geometries, used = [], [], set()
    names = {}
    for entity in entities[:max_items]:
        if not isinstance(entity, dict):
            continue
        row = {}
        for key, raw in entity.items():
            if key in ('@context',):
                continue
            if key == geometry_attr:
                continue
            if key not in names:
                names[key] = _unique(column_name(key), used) if key not in ('id', 'type') else key
                used.add(names[key])
            value = _fiware_value(raw)
            if key == date_attr:
                row[FECHA_OBS] = parse_time(value)
            row[names[key]] = value
        geometries.append(geometry_wkt(entity.get(geometry_attr)))
        rows.append(row)
    return rows, geometries


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fiware_group(entities, group_attr, geometry_attr, date_attr):
    """Une en una las entidades con el mismo valor de group_attr (p. ej. los sensores de una estación en
    Connecta, uno por magnitud, con «component» en común). La entidad unida lleva ese valor como id; la
    fecha y la ubicación son las de la lectura más reciente. Un atributo con el mismo valor en todo el
    grupo se conserva; si difiere, los números toman el de la lectura más reciente y el resto (descripción,
    unidad…) se quita porque no describe al grupo. Sin ese atributo, la entidad queda sola.
    """
    groups, order = {}, []
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        key = _fiware_value(entity.get(group_attr))
        if key is None or key == '' or isinstance(key, (dict, list)):
            key = entity.get('id')
        key = str(key)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(entity)
    merged = []
    for key in order:
        # La más reciente primero (las que no tienen fecha, al final y en su orden)
        members = sorted(groups[key], key=lambda e: parse_time(_fiware_value(e.get(date_attr))) or datetime.min,
                         reverse=True)
        values = {}
        for member in members:
            for name, raw in member.items():
                if name not in ('id', '@context'):
                    values.setdefault(name, []).append(raw)
        entity = {'id': key}
        for name, raws in values.items():
            plain = [_fiware_value(r) for r in raws]
            if name == geometry_attr:
                entity[name] = next((r for r in raws if geometry_wkt(r)), raws[0])
            elif name == date_attr or all(v == plain[0] for v in plain[1:]) or _is_number(plain[0]):
                entity[name] = raws[0]
        merged.append(entity)
    return merged


def _fiware_headers(version, service, service_path, context):
    headers = {'Accept': 'application/json'}
    if version == 'v2':
        if service:
            headers['Fiware-Service'] = service
        if service_path:
            headers['Fiware-ServicePath'] = service_path
    else:
        if service:
            headers['NGSILD-Tenant'] = service
        if context:
            headers['Link'] = '<%s>; rel="http://www.w3.org/ns/json-ld#context"; type="application/ld+json"' % context
    return headers


def _fiware_paths(base):
    """(raíz del broker, versión forzada por la URL o None, True si la URL ya es la consulta de entidades).

    Las rutas estándar (/v2, /ngsi-ld/v1, con o sin /entities) se quitan para añadir después la de la versión.
    Otra ruta que termine en /entities (una pasarela como …/apidata/ngsi/v4/entities) se usa tal cual.
    """
    path = urlparse(base).path.rstrip('/')
    for suffix, version in (('/ngsi-ld/v1/entities', 'ld'), ('/ngsi-ld/v1', 'ld'),
                            ('/v2/entities', 'v2'), ('/v2', 'v2')):
        if path.endswith(suffix):
            return base[:len(base) - len(suffix)], version, False
    if path.endswith('/entities'):
        return base.rstrip('/'), None, True
    return base, None, False


def read_fiware(url, entity_type, version='auto', service='', service_path='', query='',
                geometry_attr='location', date_attr='dateObserved', context='', secret_headers=None,
                max_items=None, group_attr=''):
    """Entidades de un Context Broker (Orion u Orion-LD) con su última lectura.

    version: 'v2', 'ld' o 'auto' (por la URL; si no lo dice, prueba NGSI v2 y luego NGSI-LD).
    query: filtro «q» del broker (p. ej. NO2>100). La ubicación sale de geometry_attr y la fecha de date_attr.
    group_attr: si se indica, una fila por cada valor de ese atributo (_fiware_group).
    """
    root, forced, direct = _fiware_paths(_base(url))
    entity_type = str(entity_type or '').strip()
    if not entity_type:
        raise SensorSourceError('Indica el tipo de entidad (p. ej. AirQualityObserved).')
    max_items = int(max_items or max_items_default())
    version = forced or (version if version in ('v2', 'ld') else 'auto')
    if version == 'auto':
        options = dict(entity_type=entity_type, service=service, service_path=service_path, query=query,
                       geometry_attr=geometry_attr, date_attr=date_attr, context=context,
                       secret_headers=secret_headers, max_items=max_items, group_attr=group_attr)
        try:
            return read_fiware(root, version='v2', **options)
        except SensorSourceError as exc:
            if 'HTTP 404' not in str(exc) and 'HTTP 400' not in str(exc):
                raise
        return read_fiware(root, version='ld', **options)

    headers = _fiware_headers(version, service, service_path, context)
    if direct:
        endpoint = root
    else:
        endpoint = root + ('/v2/entities' if version == 'v2' else '/ngsi-ld/v1/entities')
    entities, offset, truncated = [], 0, False
    for _ in range(MAX_PAGES):
        params = {'type': entity_type, 'limit': PAGE_SIZE, 'offset': offset, 'q': query or None}
        if version == 'v2':
            params['options'] = 'keyValues'
        else:
            params['format'] = 'simplified'
        page = _get_json(endpoint + '?' + _query(params), headers, secret_headers, 'el Context Broker')
        if not isinstance(page, list):
            raise SensorSourceError('El Context Broker no devuelve una lista de entidades.')
        entities.extend(page)
        if len(entities) >= max_items:
            truncated = len(entities) > max_items or len(page) == PAGE_SIZE
            break
        if len(page) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    geometry_attr = geometry_attr or 'location'
    group_attr = str(group_attr or '').strip()
    if group_attr:
        entities = _fiware_group(entities[:max_items], group_attr, geometry_attr, date_attr)
    rows, geometries = _fiware_rows(entities, geometry_attr, date_attr, max_items)
    df = _frame(rows, geometries, truncated=truncated)
    df.attrs['version'] = version
    return df


# ------------------------------------------------------------------ OGC SensorThings
STA_EXPAND = ('Locations($select=location;$top=1),'
              'Datastreams($select=@iot.id,name,unitOfMeasurement;'
              '$expand=ObservedProperty($select=name),'
              'Observations($select=result,phenomenonTime;$orderby=phenomenonTime desc;$top=1))')


def sta_url(base, filter_text=''):
    """Primera página: cada Thing con su ubicación y la última observación de cada Datastream."""
    params = {'$select': '@iot.id,name', '$expand': STA_EXPAND, '$top': STA_PAGE_SIZE,
              '$filter': filter_text or None}
    return base + '/Things?' + _query(params)


def _sta_root(url):
    base = _base(url)
    path = urlparse(base).path.rstrip('/')
    if path.endswith('/Things'):
        base = base[:-len('/Things')]
    if not re.search(r'/v1\.[01]$', base):
        raise SensorSourceError('La URL de SensorThings debe acabar en la versión, p. ej. …/FROST-Server/v1.1')
    return base


def read_sensorthings(url, filter_text='', secret_headers=None, max_items=None):
    """Things de un servicio OGC SensorThings con la última observación de cada Datastream.

    Una columna por magnitud (nombre del ObservedProperty, o del Datastream si no lo trae).
    """
    base = _sta_root(url)
    max_items = int(max_items or max_items_default())
    origin = urlparse(base).netloc
    next_url, things, truncated = sta_url(base, filter_text), [], False
    for _ in range(MAX_PAGES):
        page = _get_json(next_url, {'Accept': 'application/json'}, secret_headers, 'el servicio SensorThings')
        if not isinstance(page, dict) or not isinstance(page.get('value'), list):
            raise SensorSourceError('El servicio no responde como SensorThings (falta «value»).')
        things.extend(page['value'])
        link = page.get('@iot.nextLink')
        if len(things) >= max_items:
            truncated = len(things) > max_items or bool(link)
            break
        if not link:
            break
        next_url = urljoin(next_url, link)
        if urlparse(next_url).netloc != origin:
            raise SensorSourceError('El servicio pagina hacia otro servidor; no se sigue.')

    rows, geometries, units, used = [], [], {}, {'thing_id', 'nombre', FECHA_OBS}
    names = {}
    for thing in things[:max_items]:
        if not isinstance(thing, dict):
            continue
        row = {'thing_id': thing.get('@iot.id'), 'nombre': thing.get('name')}
        latest = None
        seen = {}
        for ds in thing.get('Datastreams') or []:
            # La columna es la magnitud (ObservedProperty), común a todas las Things; si una Thing tiene dos
            # Datastreams de la misma magnitud, el segundo va a «magnitud_2»
            prop = (ds.get('ObservedProperty') or {}).get('name') or ds.get('name') or 'valor'
            seen[prop] = seen.get(prop, 0) + 1
            key = (prop, seen[prop])
            if key not in names:
                candidate = column_name(prop, 'valor')
                if seen[prop] > 1:
                    candidate = '%s_%d' % (candidate[:60], seen[prop])
                names[key] = _unique(candidate, used)
                units[names[key]] = (ds.get('unitOfMeasurement') or {}).get('symbol')
            observations = ds.get('Observations') or []
            if observations:
                obs = observations[0]
                row[names[key]] = obs.get('result')
                when = parse_time(obs.get('phenomenonTime'))
                if when and (latest is None or when > latest):
                    latest = when
            else:
                row.setdefault(names[key], None)
        row[FECHA_OBS] = latest
        locations = thing.get('Locations') or []
        geometries.append(geometry_wkt(locations[0].get('location')) if locations else None)
        rows.append(row)
    return _frame(rows, geometries, units, truncated)


# ------------------------------------------------------------------ Sentilo
def read_sentilo(url, provider, sensor_type='', per='component', secret_headers=None, max_items=None):
    """Sensores de un proveedor de Sentilo (catálogo + últimas observaciones).

    per='component': una fila por componente (p. ej. una estación) con una columna por tipo de sensor.
    per='sensor': una fila por sensor, con su valor, tipo y unidad.
    La ubicación sale de la última observación (componentes móviles) o, si no la trae, del catálogo.
    """
    base = _base(url)
    provider = str(provider or '').strip()
    if not provider:
        raise SensorSourceError('Indica el proveedor de Sentilo.')
    max_items = int(max_items or max_items_default())
    headers = {'Accept': 'application/json'}
    catalog_url = base + '/catalog' + ('?' + _query({'type': sensor_type}) if sensor_type else '')
    catalog = _get_json(catalog_url, headers, secret_headers, 'el catálogo de Sentilo')
    sensors = []
    for entry in (catalog or {}).get('providers') or []:
        if isinstance(entry, dict) and entry.get('provider') == provider:
            sensors = [s for s in entry.get('sensors') or [] if isinstance(s, dict) and s.get('sensor')]
    if not sensors:
        raise SensorSourceError('El catálogo no tiene sensores del proveedor «%s»%s que esta conexión pueda leer.'
                                % (provider, (' de tipo «%s»' % sensor_type) if sensor_type else ''))
    data = _get_json(base + '/data/' + quote(provider, safe=''), headers, secret_headers, 'los datos de Sentilo')
    latest = {}
    for item in (data or {}).get('sensors') or []:
        observations = item.get('observations') or [] if isinstance(item, dict) else []
        if observations:
            latest[item.get('sensor')] = observations[0]

    if per == 'sensor':
        rows, geometries = [], []
        for s in sensors[:max_items]:
            obs = latest.get(s['sensor']) or {}
            rows.append({'sensor': s['sensor'], 'componente': s.get('component'), 'tipo': s.get('type'),
                         'valor': _number(obs.get('value')) if s.get('dataType', 'NUMBER') == 'NUMBER'
                         else obs.get('value'),
                         'unidad': s.get('unit'),
                         FECHA_OBS: parse_time(obs.get('time') or obs.get('timestamp'))})
            geometries.append(geometry_wkt(obs.get('location') or s.get('location')))
        return _frame(rows, geometries, truncated=len(sensors) > max_items)

    components, order = {}, []
    used_by = {}
    units = {}
    for s in sensors:
        name = s.get('component') or s['sensor']
        if name not in components:
            if len(order) >= max_items:
                continue
            components[name] = {'row': {'componente': name, 'tipo_componente': s.get('componentType'),
                                        FECHA_OBS: None},
                                'geometry': None, 'used': {'componente', 'tipo_componente', FECHA_OBS}}
            order.append(name)
        comp = components[name]
        column = _unique(column_name(s.get('type') or s['sensor'], 'valor'), comp['used'])
        used_by.setdefault(column, set()).add(s.get('unit'))
        units[column] = s.get('unit')
        obs = latest.get(s['sensor']) or {}
        value = obs.get('value')
        comp['row'][column] = _number(value) if s.get('dataType', 'NUMBER') == 'NUMBER' else value
        when = parse_time(obs.get('time') or obs.get('timestamp'))
        current = comp['row'][FECHA_OBS]
        if when and (current is None or when > current):
            comp['row'][FECHA_OBS] = when
            if obs.get('location'):
                comp['geometry'] = geometry_wkt(obs.get('location')) or comp['geometry']
        if comp['geometry'] is None:
            comp['geometry'] = geometry_wkt(obs.get('location') or s.get('location'))
    # Una unidad solo es fiable si todos los sensores de esa columna la comparten
    units = {k: v for k, v in units.items() if len(used_by.get(k, ())) == 1}
    rows = [components[n]['row'] for n in order]
    geometries = [components[n]['geometry'] for n in order]
    truncated = len({s.get('component') or s['sensor'] for s in sensors}) > max_items
    return _frame(rows, geometries, units, truncated)


# ------------------------------------------------------------------ credenciales («API con clave»)
APIKEY_TYPE = 'api-key'


def _origin(url):
    parsed = urlparse(str(url or '').strip())
    scheme = (parsed.scheme or '').lower()
    return scheme, (parsed.hostname or '').lower(), parsed.port or (443 if scheme == 'https' else 80)


def connection_secret(connection_name, url):
    """Cabecera secreta {nombre: clave} de una conexión «API con clave» para pedir url.

    La clave solo se entrega si url es del mismo servidor (esquema, nombre y puerto) que la URL de la
    conexión: quien puede usar la conexión no puede enviarla a otro servidor. Sin conexión: {}.
    Los permisos de uso de la conexión los comprueba el motor antes de ejecutar (etl_security).
    """
    if not connection_name:
        return {}
    from gvsigol_services.models import Connection
    try:
        conn = Connection.objects.get(name=connection_name)
    except Connection.DoesNotExist:
        raise SensorSourceError('No existe la conexión «%s».' % connection_name)
    if conn.type != APIKEY_TYPE:
        raise SensorSourceError('La conexión «%s» no es de tipo «API con clave».' % connection_name)
    try:
        params = json.loads(conn.connection_params or '{}')
    except ValueError:
        params = {}
    header, key = (params.get('header') or '').strip(), params.get('key') or ''
    if not header or not key:
        raise SensorSourceError('A la conexión «%s» le falta la cabecera o la clave.' % connection_name)
    if _origin(url) != _origin(params.get('url')):
        raise SensorSourceError('La conexión «%s» es para %s; no se usa con otro servidor.'
                                % (connection_name, params.get('url') or '(sin URL)'))
    return {header: key}


# ------------------------------------------------------------------ punto de entrada común
READERS = {'fiware': 'read_fiware', 'sensorthings': 'read_sensorthings', 'sentilo': 'read_sentilo'}


def read_sensors(kind, params, secret_headers=None):
    """Lector por tipo ('fiware', 'sensorthings', 'sentilo') con sus parámetros por nombre."""
    reader = globals().get(READERS.get(kind, ''))
    if not reader:
        raise SensorSourceError('Tipo de fuente desconocido: %s' % kind)
    params = dict(params or {})
    params['secret_headers'] = secret_headers
    try:
        return reader(**params)
    except TypeError as exc:
        raise SensorSourceError('Parámetros no válidos para %s: %s' % (kind, exc))
