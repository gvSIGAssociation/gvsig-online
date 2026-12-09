# -*- coding: utf-8 -*-
"""
Lectura de la entrada JSON de geoetl (fichero o API REST) como tabla.

Además del JSON tabular que ya leía pandas (lista de registros u objeto de columnas), reconoce:

  - GeoJSON (FeatureCollection o Feature): una fila por elemento con sus «properties».
  - JSON de consulta de ArcGIS REST (MapServer/FeatureServer .../query?f=json): una fila por
    elemento con sus «attributes», en el orden de «fields».

En los dos últimos casos se leen los atributos; la geometría solo si se pide (opción «Leer también la
geometría», parámetro geometry): entonces va como WKT en la columna GEOMETRY_WKT y su SRID en
df.attrs['srid'], y input_Json la convierte en wkb_geometry. Sin la opción, como siempre. Los valores anidados
(objetos o listas) se guardan como texto JSON para que se puedan escribir en PostgreSQL, y las columnas
numéricas enteras con nulos se mantienen enteras (Int64) en lugar de pasar a decimales.
"""
import io
import json
import re

import pandas as pd
import requests

TIMEOUT = 120


def _load_text(source, is_url):
    if is_url:
        response = requests.get(source, timeout=TIMEOUT)
        response.raise_for_status()
        # JSON va en UTF-8 (RFC 8259). response.text usaría ISO-8859-1 con text/plain o text/javascript
        # sin charset y estropearía los acentos; como antes con pd.read_json(url), se decodifica en UTF-8
        try:
            return response.content.decode('utf-8-sig')
        except UnicodeDecodeError:
            return response.text
    with open(source, encoding='utf-8-sig') as f:
        return f.read()


def _is_geojson(obj):
    return isinstance(obj, dict) and obj.get('type') in ('FeatureCollection', 'Feature')


def _is_arcgis(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get('features'), list) or 'type' in obj:
        return False
    return 'fields' in obj or all(isinstance(f, dict) and 'attributes' in f for f in obj['features'])


def _flatten_value(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _integral_to_int64(df):
    for column in df.columns:
        serie = df[column]
        if pd.api.types.is_float_dtype(serie) and serie.isna().any():
            valores = serie.dropna()
            if len(valores) and (valores == valores.round()).all():
                df[column] = serie.astype('Int64')
    return df


# Columna temporal con la geometría en WKT (input_Json la convierte en wkb_geometry y la quita)
GEOMETRY_WKT = '__geometry_wkt'
# Identificadores de ArcGIS para Web Mercator
_WEB_MERCATOR = {102100, 102113, 900913, 3857}


def _true(value):
    return value is True or str(value).lower() == 'true'


def _wkt(geojson_geometry):
    """WKT de una geometría GeoJSON, o None si no hay o no es válida."""
    if not isinstance(geojson_geometry, dict):
        return None
    try:
        from shapely.geometry import shape
        geometry = shape(geojson_geometry)
    except Exception:
        return None
    return None if geometry.is_empty else geometry.wkt


def geojson_srid(obj):
    """SRID de un GeoJSON: su «crs» antiguo si lo trae (EPSG:xxxx); si no, 4326 (RFC 7946)."""
    name = (((obj.get('crs') or {}).get('properties') or {}).get('name') or '') if isinstance(obj, dict) else ''
    match = re.search(r'EPSG:+(\d+)', name)
    return int(match.group(1)) if match else 4326


def arcgis_srid(obj):
    """SRID de una respuesta de ArcGIS (spatialReference), o None si no lo indica."""
    sr = obj.get('spatialReference') or {}
    wkid = sr.get('latestWkid') or sr.get('wkid')
    if not wkid:
        return None
    return 3857 if int(wkid) in _WEB_MERCATOR else int(wkid)


def _ring_area(ring):
    return sum(x1 * y2 - x2 * y1 for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:] + ring[:1])) / 2.0


def _esri_polygon(rings):
    """Anillos de ArcGIS a GeoJSON: los exteriores van en sentido horario y los huecos al revés."""
    from shapely.geometry import Point, Polygon
    shells, holes = [], []
    for ring in rings or []:
        if len(ring) < 4:
            continue
        (shells if _ring_area(ring) < 0 else holes).append(ring)
    polygons = [[shell] for shell in shells]
    for hole in holes:
        owner = next((p for p in polygons if Polygon(p[0]).contains(Point(hole[0][0], hole[0][1]))), None)
        if owner is None:
            polygons.append([hole])          # un anillo suelto mal orientado: se toma como exterior
        else:
            owner.append(hole)
    if not polygons:
        return None
    if len(polygons) == 1:
        return {'type': 'Polygon', 'coordinates': polygons[0]}
    return {'type': 'MultiPolygon', 'coordinates': polygons}


def esri_geometry(geometry):
    """Geometría JSON de ArcGIS (x/y, points, paths, rings) como GeoJSON, o None."""
    if not isinstance(geometry, dict):
        return None
    if 'x' in geometry and 'y' in geometry:
        if geometry['x'] is None or geometry['y'] is None:
            return None
        return {'type': 'Point', 'coordinates': [geometry['x'], geometry['y']]}
    if geometry.get('points'):
        return {'type': 'MultiPoint', 'coordinates': geometry['points']}
    if geometry.get('paths'):
        paths = geometry['paths']
        if len(paths) == 1:
            return {'type': 'LineString', 'coordinates': paths[0]}
        return {'type': 'MultiLineString', 'coordinates': paths}
    if geometry.get('rings'):
        return _esri_polygon(geometry['rings'])
    return None


def _records_frame(records, columns=None):
    rows = [{k: _flatten_value(v) for k, v in (r or {}).items()} for r in records]
    df = pd.DataFrame(rows, columns=columns) if columns else pd.DataFrame(rows)
    return _integral_to_int64(df)


def _with_geometry(df, wkts, srid):
    df[GEOMETRY_WKT] = pd.Series(wkts, index=df.index, dtype='object')
    df.attrs['srid'] = srid
    return df


def geojson_frame(obj, with_geometry=False):
    features = obj.get('features') or [] if obj.get('type') == 'FeatureCollection' else [obj]
    features = [f for f in features if isinstance(f, dict)]
    df = _records_frame([f.get('properties') for f in features])
    if with_geometry:
        df = _with_geometry(df, [_wkt(f.get('geometry')) for f in features], geojson_srid(obj))
    return df


def arcgis_frame(obj, with_geometry=False):
    columns = [f.get('name') for f in obj.get('fields') or [] if isinstance(f, dict) and f.get('name')]
    features = [f for f in obj['features'] if isinstance(f, dict)]
    records = [f.get('attributes') for f in features]
    if columns:
        extra = []
        for r in records:
            extra += [k for k in (r or {}) if k not in columns and k not in extra]
        columns += extra
    df = _records_frame(records, columns or None)
    if with_geometry:
        df = _with_geometry(df, [_wkt(esri_geometry(f.get('geometry'))) for f in features], arcgis_srid(obj))
    return df


def read_json_frame(source, is_url=False, with_geometry=False):
    """DataFrame con el contenido de un JSON (ruta de fichero o URL).

    with_geometry: en GeoJSON y ArcGIS añade la geometría (columna GEOMETRY_WKT, SRID en df.attrs).
    """
    return frame_from_text(_load_text(source, is_url), with_geometry)


def json_format(obj):
    """'geojson', 'arcgis' o 'json' (tabular) para un JSON ya decodificado."""
    if _is_geojson(obj):
        return 'geojson'
    if _is_arcgis(obj):
        return 'arcgis'
    return 'json'


def frame_from_text(text, with_geometry=False):
    """Como read_json_frame, pero con el texto ya descargado (la plantilla lo descarga con controles)."""
    try:
        obj = json.loads(text)
    except ValueError:
        obj = None
    if isinstance(obj, dict) and isinstance(obj.get('error'), dict):
        # ArcGIS devuelve los errores con HTTP 200
        err = obj['error']
        raise Exception('Error del servicio JSON: %s %s' % (err.get('code', ''), err.get('message', '')))
    if _is_geojson(obj):
        return geojson_frame(obj, with_geometry)
    if _is_arcgis(obj):
        return arcgis_frame(obj, with_geometry)
    return pd.read_json(io.StringIO(text))


def lstrip_text_columns(df):
    """Quita los espacios iniciales de los valores de texto; el resto (números, booleanos, nulos) no se toca."""
    for column in df.select_dtypes(['object']).columns:
        df[column] = df[column].map(lambda v: v.lstrip(' ') if isinstance(v, str) else v)
    return df


def read_json_input(dicc):
    """DataFrame para los parámetros del nodo de entrada JSON («api-rest», «url», «json-file», «geometry»)."""
    with_geometry = _true(dicc.get('geometry'))
    if dicc.get('api-rest') == 'true':
        return read_json_frame(dicc['url'], is_url=True, with_geometry=with_geometry)
    return read_json_frame(dicc['json-file'], with_geometry=with_geometry)
