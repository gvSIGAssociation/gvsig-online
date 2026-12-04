# -*- coding: utf-8 -*-
"""
Lectura de la entrada JSON de geoetl (fichero o API REST) como tabla.

Además del JSON tabular que ya leía pandas (lista de registros u objeto de columnas), reconoce:

  - GeoJSON (FeatureCollection o Feature): una fila por elemento con sus «properties».
  - JSON de consulta de ArcGIS REST (MapServer/FeatureServer .../query?f=json): una fila por
    elemento con sus «attributes», en el orden de «fields».

En los dos últimos casos solo se leen los atributos (la geometría se ignora). Los valores anidados
(objetos o listas) se guardan como texto JSON para que se puedan escribir en PostgreSQL, y las columnas
numéricas enteras con nulos se mantienen enteras (Int64) en lugar de pasar a decimales.
"""
import io
import json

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


def _records_frame(records, columns=None):
    rows = [{k: _flatten_value(v) for k, v in (r or {}).items()} for r in records]
    df = pd.DataFrame(rows, columns=columns) if columns else pd.DataFrame(rows)
    return _integral_to_int64(df)


def geojson_frame(obj):
    features = obj.get('features') or [] if obj.get('type') == 'FeatureCollection' else [obj]
    return _records_frame([f.get('properties') for f in features if isinstance(f, dict)])


def arcgis_frame(obj):
    columns = [f.get('name') for f in obj.get('fields') or [] if isinstance(f, dict) and f.get('name')]
    records = [f.get('attributes') for f in obj['features'] if isinstance(f, dict)]
    if columns:
        extra = []
        for r in records:
            extra += [k for k in (r or {}) if k not in columns and k not in extra]
        columns += extra
    return _records_frame(records, columns or None)


def read_json_frame(source, is_url=False):
    """DataFrame con el contenido de un JSON (ruta de fichero o URL)."""
    text = _load_text(source, is_url)
    try:
        obj = json.loads(text)
    except ValueError:
        obj = None
    if isinstance(obj, dict) and isinstance(obj.get('error'), dict):
        # ArcGIS devuelve los errores con HTTP 200
        err = obj['error']
        raise Exception('Error del servicio JSON: %s %s' % (err.get('code', ''), err.get('message', '')))
    if _is_geojson(obj):
        return geojson_frame(obj)
    if _is_arcgis(obj):
        return arcgis_frame(obj)
    return pd.read_json(io.StringIO(text))


def lstrip_text_columns(df):
    """Quita los espacios iniciales de los valores de texto; el resto (números, booleanos, nulos) no se toca."""
    for column in df.select_dtypes(['object']).columns:
        df[column] = df[column].map(lambda v: v.lstrip(' ') if isinstance(v, str) else v)
    return df


def read_json_input(dicc):
    """DataFrame para los parámetros del nodo de entrada JSON («api-rest», «url», «json-file»)."""
    if dicc.get('api-rest') == 'true':
        return read_json_frame(dicc['url'], is_url=True)
    return read_json_frame(dicc['json-file'])
