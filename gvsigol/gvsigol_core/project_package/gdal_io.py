# -*- coding: utf-8 -*-
"""PostGIS ↔ GPKG transfers via pygdaltools (gdaltools), same as the rest of gvSIG Online."""
import logging
import os
import re
import shutil

from django.conf import settings

LOG = logging.getLogger('gvsigol')

_GPKG_LAYER_LINE = re.compile(r'^\s*\d+:\s+(.+?)\s*$')
_GEOMETRY_COLUMN_LINE = re.compile(r'^\s*Geometry Column\s*=\s*(\S+)\s*$', re.MULTILINE)
_UNDEFINED_SRS = re.compile(r'Layer SRS WKT:\s*\n\s*(?:\(unknown\)|\w+\["Undefined )')
_SQL_IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def is_gdal_available():
    """True when pygdaltools/GDAL is configured and reachable."""
    try:
        import gdaltools

        gdaltools.ogr2ogr().get_version_tuple()
        return True
    except Exception:
        return False


def pg_connection_from_params(params, schema=None):
    import gdaltools

    if not params:
        raise ValueError('Missing PostGIS connection parameters')
    host = params.get('host', 'localhost')
    port = str(params.get('port', '5432'))
    dbname = params.get('database', '')
    user = params.get('user', '')
    password = params.get('passwd', params.get('password', ''))
    if schema is None:
        schema = params.get('schema') or 'public'
    return gdaltools.PgConnectionString(
        host=host,
        port=port,
        dbname=dbname,
        schema=schema,
        user=user,
        password=password,
    )


def pg_connection_from_cartodb(schema=None):
    c = settings.GVSIGOL_USERS_CARTODB
    return pg_connection_from_params(
        {
            'host': c.get('dbhost', 'localhost'),
            'port': c.get('dbport', '5432'),
            'database': c.get('dbname', ''),
            'user': c.get('dbuser', ''),
            'passwd': c.get('dbpassword', ''),
            'schema': schema or 'public',
        },
        schema=schema,
    )


def pg_connection_from_datastore(datastore, schema=None):
    params = dict(datastore.get_connection_params_dict())
    if schema:
        params['schema'] = schema
    elif not params.get('schema'):
        getter = getattr(datastore, 'get_schema_name', None)
        if getter:
            params['schema'] = getter() or 'public'
    return pg_connection_from_params(params, schema=params.get('schema'))


def _execute_ogr(ogr, operation_label):
    import gdaltools

    safe_args = getattr(ogr, 'safe_args', None) or []
    preview = ' '.join(str(a) for a in safe_args[:10])
    if len(safe_args) > 10:
        preview += ' ...'
    LOG.info('%s: %s', operation_label, preview)
    try:
        ogr.execute()
    except gdaltools.GdalToolsError as ex:
        detail = str(ex).strip() or 'gdaltools ogr2ogr failed'
        stderr = (getattr(ogr, 'stderr', None) or '').strip()
        if stderr:
            detail = '%s — %s' % (detail, stderr[:2000])
        LOG.error('%s failed: %s', operation_label, detail)
        raise RuntimeError(detail) from ex
    stderr = (getattr(ogr, 'stderr', None) or '').strip()
    if stderr:
        LOG.warning('%s stderr: %s', operation_label, stderr[:2000])


def _decode_ogrinfo_output(info_str):
    if info_str is None:
        return ''
    if isinstance(info_str, bytes):
        try:
            import sys

            enc = getattr(sys.stdout, 'encoding', None) or 'utf-8'
        except Exception:
            enc = 'utf-8'
        return info_str.decode(enc, errors='replace')
    return str(info_str)


def list_gpkg_layers(gpkg_path):
    """Return layer names inside a GeoPackage using gdaltools.ogrinfo."""
    import gdaltools

    gpkg_path = os.path.abspath(gpkg_path)
    layers = []
    seen = set()

    def _add(name):
        name = (name or '').strip()
        if name and name not in seen:
            seen.add(name)
            layers.append(name)

    try:
        info_str = _decode_ogrinfo_output(
            gdaltools.ogrinfo(gpkg_path, alltables=True, readonly=True)
        )
        for line in info_str.splitlines():
            stripped = line.strip()
            if stripped.lower().startswith('layer name:'):
                _add(stripped.split(':', 1)[1])
            else:
                match = _GPKG_LAYER_LINE.match(line)
                if match:
                    _add(match.group(1))
    except Exception as ex:
        LOG.warning('Could not list GPKG layers via gdaltools: %s', ex, exc_info=True)
    return layers


def export_postgis_to_gpkg(schema, table, dest_gpkg, pg_conn=None, geometry_column=None):
    """
    Export a PostGIS table to GeoPackage. Returns the layer name stored in the GPKG.
    pg_conn: gdaltools.PgConnectionString (or None for default CartoDB).
    geometry_column: registered geometry column to read. The PostgreSQL driver
    otherwise treats any column named "wkb_geometry" as the geometry, even a text
    one (CSV uploads keep the WKT column under that name), and drops the real one.

    We reference the table directly (not via a SQL query) so that the PostgreSQL
    OGR driver reads the geometry type from PostGIS metadata (geometry_columns).
    This preserves the exact subtype (e.g. MultiPoint) even for empty tables,
    whereas a SQL query would fall back to generic 'Geometry' when there is no data.
    """
    import gdaltools

    for ident in (schema, table):
        if not ident or not all(c.isalnum() or c in '_-' for c in ident):
            raise ValueError('Invalid schema or table name for export')
    if geometry_column and not _SQL_IDENTIFIER.match(geometry_column):
        raise ValueError('Invalid geometry column name for export')
    if pg_conn is None:
        pg_conn = pg_connection_from_cartodb(schema=schema)

    gpkg_layer = table
    # GeoPackage reserva el prefijo "gpkg" (GDAL rechaza crear esas capas). El nombre
    # interno solo vive en el paquete: el import lo lee de gpkg_layer_name del manifest
    # y la tabla destino se nombra aparte, así que conserva su nombre original.
    if gpkg_layer.lower().startswith('gpkg'):
        gpkg_layer = 'l_' + gpkg_layer
    dest_gpkg = os.path.abspath(dest_gpkg)
    os.makedirs(os.path.dirname(dest_gpkg), exist_ok=True)

    ogr = gdaltools.ogr2ogr()
    # Use table_name directly so the PostgreSQL driver reads geometry type from
    # geometry_columns metadata — crucial for empty tables.
    source = '%s(%s)' % (table, geometry_column) if geometry_column else table
    ogr.set_input(pg_conn, table_name=source)
    # pygdaltools defaults unknown extensions to ESRI Shapefile (10-char field names,
    # directory output). Must force GPKG explicitly.
    ogr.set_output(dest_gpkg, file_type='GPKG', table_name=gpkg_layer)
    ogr.set_output_mode(
        layer_mode=ogr.MODE_LAYER_CREATE,
        data_source_mode=ogr.MODE_DS_CREATE,
    )
    ogr.layer_creation_options = {'IDENTIFIER': gpkg_layer}
    _execute_ogr(ogr, 'export_postgis_to_gpkg')
    if not os.path.isfile(dest_gpkg):
        raise RuntimeError(
            'GeoPackage export did not create file "%s". Check GDAL logs.'
            % dest_gpkg
        )
    return gpkg_layer


_GEOMETRY_TYPE_LINE = re.compile(r'^\s*Geometry:\s*(.+?)\s*$', re.MULTILINE)
_FID_COLUMN_LINE = re.compile(r'^\s*FID Column\s*=\s*(\S+)\s*$', re.MULTILINE)
_NLT_BASE = {
    'POINT', 'LINESTRING', 'POLYGON', 'MULTIPOINT', 'MULTILINESTRING', 'MULTIPOLYGON',
    'GEOMETRYCOLLECTION', 'CIRCULARSTRING', 'COMPOUNDCURVE', 'CURVEPOLYGON', 'MULTICURVE',
    'MULTISURFACE', 'TRIANGLE', 'POLYHEDRALSURFACE', 'TIN',
}


def ogr_geometry_type_to_nlt(name):
    """Nombre de geometría de ogrinfo («3D Multi Polygon») → valor de -nlt («MULTIPOLYGONZ»).

    None si no se reconoce (se deja el comportamiento por defecto).
    """
    if not name:
        return None
    text = name.strip()
    if text.lower().startswith('unknown'):
        return 'GEOMETRY'
    if text.lower() == 'none':
        return 'NONE'
    z = m = False
    if text.startswith('3D '):
        z, text = True, text[3:]
    if text.startswith('Measured '):
        m, text = True, text[9:]
    base = text.replace(' ', '').upper()
    if base not in _NLT_BASE:
        return None
    return base + ('Z' if z else '') + ('M' if m else '')


def gpkg_layer_info(gpkg_path, gpkg_layer):
    """Columna de geometría, SRS definido, tipo de geometría (-nlt) y columna FID de una capa GPKG."""
    import gdaltools

    info_out = {'geometry_column': None, 'srs_defined': True, 'geometry_type': None, 'fid_column': None}
    try:
        info = _decode_ogrinfo_output(
            gdaltools.ogrinfo(os.path.abspath(gpkg_path), gpkg_layer, readonly=True, summary=True)
        )
    except Exception as ex:
        LOG.warning('Could not read GPKG layer summary %s/%s: %s', gpkg_path, gpkg_layer, ex)
        return info_out
    match = _GEOMETRY_COLUMN_LINE.search(info)
    geometry_column = match.group(1) if match else None
    if geometry_column and not _SQL_IDENTIFIER.match(geometry_column):
        geometry_column = None
    info_out['geometry_column'] = geometry_column
    info_out['srs_defined'] = not _UNDEFINED_SRS.search(info)
    match = _GEOMETRY_TYPE_LINE.search(info)
    info_out['geometry_type'] = ogr_geometry_type_to_nlt(match.group(1)) if match else None
    match = _FID_COLUMN_LINE.search(info)
    fid = match.group(1) if match else None
    info_out['fid_column'] = fid if fid and _SQL_IDENTIFIER.match(fid) else None
    return info_out


def gpkg_layer_summary(gpkg_path, gpkg_layer):
    """Return (geometry_column, srs_defined) for one GPKG layer.

    geometry_column is None when the layer has no geometry or it cannot be read.
    srs_defined is False when the layer CRS is GDAL's "Undefined ... SRS"
    (PostGIS SRID 0 on export); ogr2ogr then tries to INSERT a custom row into
    spatial_ref_sys, which datastore users are not allowed to do.
    """
    import gdaltools

    try:
        info = _decode_ogrinfo_output(
            gdaltools.ogrinfo(os.path.abspath(gpkg_path), gpkg_layer, readonly=True, summary=True)
        )
    except Exception as ex:
        LOG.warning('Could not read GPKG layer summary %s/%s: %s', gpkg_path, gpkg_layer, ex)
        return None, True
    match = _GEOMETRY_COLUMN_LINE.search(info)
    geometry_column = match.group(1) if match else None
    if geometry_column and not _SQL_IDENTIFIER.match(geometry_column):
        geometry_column = None
    return geometry_column, not _UNDEFINED_SRS.search(info)


def import_gpkg_to_postgis(gpkg_path, gpkg_layer, pg_conn, table_name, schema, append=False,
                           geometry_name=None, assign_srs=None, geometry_type=None,
                           fid_column=None, preserve_fid=False):
    """Load one GPKG layer into PostGIS.

    When append=False (default): create a new table (MODE_LAYER_CREATE).
    When append=True: append rows into an existing table (MODE_LAYER_APPEND),
    used after TRUNCATE for model/public layers that must keep their name.
    geometry_name: geometry column to create; styles and filters exported with
    the layer reference the source name, so callers pass the packaged one.
    assign_srs: CRS (e.g. "EPSG:25830") for layers packaged without a CRS.
    geometry_type: valor de -nlt (p. ej. «POINT»). pygdaltools usa PROMOTE_TO_MULTI
      si no se indica, y una capa de puntos volvía como multipunto.
    fid_column: nombre de la clave primaria a crear (el de la capa de origen).
    preserve_fid: conservar los FID del GPKG (-preserve_fid), al crear y al añadir.
    """
    import gdaltools

    gpkg_path = os.path.abspath(gpkg_path)
    ogr = gdaltools.ogr2ogr()
    ogr.set_input(gpkg_path, table_name=gpkg_layer, srs=assign_srs or None)
    ogr.set_output(pg_conn, table_name=table_name)
    layer_mode = ogr.MODE_LAYER_APPEND if append else ogr.MODE_LAYER_CREATE
    ogr.set_output_mode(
        layer_mode=layer_mode,
        data_source_mode=ogr.MODE_DS_UPDATE,
    )
    lco = {
        'SCHEMA': schema,
        'GEOMETRY_NAME': geometry_name or 'wkb_geometry',
        'LAUNDER': 'NO',
    }
    if fid_column and _SQL_IDENTIFIER.match(fid_column):
        lco['FID'] = fid_column
    ogr.layer_creation_options = lco
    if geometry_type:
        ogr.geom_type = geometry_type
    if preserve_fid:
        # Explícito también al crear: con -lco FID=... ogr2ogr deja de conservarlos
        # por defecto (comprobado con GDAL 3.6).
        ogr.set_preserve_fid(True)
    _execute_ogr(ogr, 'import_gpkg_to_postgis')
