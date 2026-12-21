# -*- coding: utf-8 -*-
"""
Formatos de entrada y salida del conversor (drivers OGR).

Cada formato de salida:
  driver      nombre del driver OGR
  ext         extensión del fichero
  multi_layer True si un único fichero admite varias capas
  whole_file  True si las varias capas solo van en un fichero cuando se convierten
              todas las del original en una pasada (KML y GML no admiten -update):
              con una parte de las capas, o con geometría desde columnas, cada capa
              va en su fichero y se descarga un ZIP
  single_geom True si cada capa solo admite un tipo de geometría (Shapefile)
  always_zip  True si el resultado son varios ficheros (Shapefile)
  wkt         True si el driver descarta la geometría: se añade como texto WKT
  legacy_xls  True para Excel 97-2003: GDAL no lo escribe; se genera un XLSX
              con gdaltools y se pasa a XLS (xlwt). Sin geometría: una celda
              XLS no admite más de 32.767 caracteres y un WKT los supera
  lco         opciones de creación de capa fijas
"""

OUTPUT_FORMATS = {
    'geojson': {
        'label': 'GeoJSON', 'driver': 'GeoJSON', 'ext': 'geojson',
        'mime': 'application/geo+json', 'multi_layer': False,
    },
    'shp': {
        'label': 'Shapefile (ZIP)', 'driver': 'ESRI Shapefile', 'ext': 'shp',
        'mime': 'application/zip', 'multi_layer': False, 'single_geom': True,
        'always_zip': True, 'lco': {'ENCODING': 'UTF-8'},
    },
    'gpkg': {
        'label': 'GeoPackage', 'driver': 'GPKG', 'ext': 'gpkg',
        'mime': 'application/geopackage+sqlite3', 'multi_layer': True,
    },
    'csv': {
        'label': 'CSV', 'driver': 'CSV', 'ext': 'csv',
        'mime': 'text/csv', 'multi_layer': False,
        'lco': {'WRITE_BOM': 'YES', 'STRING_QUOTING': 'IF_NEEDED'}, 'geometry_lco': {'GEOMETRY': 'AS_WKT'},
        'options': ['separator'],
    },
    'xlsx': {
        'label': 'Excel (XLSX)', 'driver': 'XLSX', 'ext': 'xlsx',
        'mime': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        'multi_layer': True, 'wkt': True,
    },
    'xls': {
        'label': 'Excel 97-2003 (XLS)', 'driver': 'XLSX', 'ext': 'xls',
        'mime': 'application/vnd.ms-excel',
        'multi_layer': True, 'wkt': True, 'legacy_xls': True,
    },
    'ods': {
        'label': 'OpenDocument (ODS)', 'driver': 'ODS', 'ext': 'ods',
        'mime': 'application/vnd.oasis.opendocument.spreadsheet',
        'multi_layer': True, 'wkt': True,
    },
    'kml': {
        'label': 'KML', 'driver': 'KML', 'ext': 'kml',
        'mime': 'application/vnd.google-earth.kml+xml', 'multi_layer': True,
        'whole_file': True, 'fixed_srs': 'EPSG:4326',
    },
    'gml': {
        'label': 'GML', 'driver': 'GML', 'ext': 'gml',
        'mime': 'application/gml+xml', 'multi_layer': True, 'whole_file': True,
    },
    'fgb': {
        'label': 'FlatGeobuf', 'driver': 'FlatGeobuf', 'ext': 'fgb',
        'mime': 'application/octet-stream', 'multi_layer': False,
    },
    'dxf': {
        'label': 'DXF (AutoCAD)', 'driver': 'DXF', 'ext': 'dxf',
        'mime': 'application/dxf', 'multi_layer': False,
    },
}

# Extensiones admitidas al subir. ZIP: un Shapefile (o varios) u otro fichero admitido.
INPUT_EXTENSIONS = {
    '.geojson', '.json', '.zip', '.gpkg', '.csv', '.kml', '.kmz', '.gml',
    '.xlsx', '.xls', '.ods', '.fgb', '.dxf', '.gpx',
}

# Extensiones que se buscan dentro de un ZIP (además de .shp).
ZIP_INNER_EXTENSIONS = INPUT_EXTENSIONS - {'.zip'}

CSV_SEPARATORS = {'comma': 'COMMA', 'semicolon': 'SEMICOLON', 'tab': 'TAB'}

# Familias de geometría para separar capas mixtas en Shapefile.
GEOMETRY_FAMILIES = (
    ('points', ('POINT', 'MULTIPOINT')),
    ('lines', ('LINESTRING', 'MULTILINESTRING')),
    ('polygons', ('POLYGON', 'MULTIPOLYGON')),
)


def public_formats(max_upload_mb):
    return {
        'output': [
            {
                'key': key,
                'label': spec['label'],
                'ext': spec['ext'],
                'multi_layer': spec['multi_layer'],
                'options': spec.get('options', []),
                'fixed_srs': spec.get('fixed_srs'),
                'multi_layer_whole_file': bool(spec.get('whole_file')),
                # XLS: sin geometría (ver legacy_xls); el resto de hojas de cálculo, como WKT
                'geometry_as_wkt': bool(spec.get('wkt')) and not spec.get('legacy_xls'),
                'drops_geometry': bool(spec.get('legacy_xls')),
            }
            for key, spec in OUTPUT_FORMATS.items()
        ],
        'input_extensions': sorted(INPUT_EXTENSIONS),
        'csv_separators': list(CSV_SEPARATORS.keys()),
        'max_upload_mb': max_upload_mb,
    }
