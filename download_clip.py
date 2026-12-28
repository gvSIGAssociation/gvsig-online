# -*- coding: utf-8 -*-
"""Helpers for preferred download clip layers (polygonal only)."""
import json

from gvsigol_services.models import DownloadClipLayer, Layer


def is_polygon_geom_type(geom_type):
    if not geom_type:
        return False
    value = str(geom_type).upper().replace(' ', '')
    # Accept Polygon / MultiPolygon (and Z/M variants). Reject anything else,
    # including GeometryCollection / generic Geometry.
    if value in ('POLYGON', 'MULTIPOLYGON', 'POLYGONZ', 'MULTIPOLYGONZ',
                 'POLYGONM', 'MULTIPOLYGONM', 'POLYGONZM', 'MULTIPOLYGONZM'):
        return True
    return value.startswith('POLYGON') or value.startswith('MULTIPOLYGON')


def _table_keys(layer):
    """Candidate table names for matching geometry_columns."""
    keys = []
    for candidate in (layer.source_name, layer.name):
        if not candidate:
            continue
        if candidate not in keys:
            keys.append(candidate)
    return keys


def _lookup_geom_types(geom_by_table, geom_by_table_ci, layer):
    for key in _table_keys(layer):
        types = geom_by_table.get(key)
        if types:
            return types
        types = geom_by_table_ci.get(key.lower())
        if types:
            return types
    return []


def _build_geom_index(geom_rows):
    geom_by_table = {}
    geom_by_table_ci = {}
    for row in geom_rows:
        table_name = row[1]
        geom_type = row[5] if len(row) > 5 else None
        geom_col = row[2] if len(row) > 2 else None
        entry = (geom_type, geom_col)
        if table_name is None:
            continue
        geom_by_table.setdefault(table_name, []).append(entry)
        geom_by_table_ci.setdefault(table_name.lower(), []).append(entry)
    return geom_by_table, geom_by_table_ci


def _resolve_types(introspect, schema, table, entries):
    """Resolve generic GEOMETRY catalog types to concrete subtypes when possible."""
    resolved = []
    for geom_type, geom_col in entries:
        concrete = geom_type
        if (not geom_type or str(geom_type).strip().upper() == 'GEOMETRY') and geom_col:
            try:
                concrete = introspect.resolve_concrete_geometry_type(schema, table, geom_col) or geom_type
            except Exception:
                concrete = geom_type
        if concrete:
            resolved.append(concrete)
    return resolved


def layer_has_polygon_geometry(layer):
    """True if the layer's PostGIS geometry column is Polygon/MultiPolygon."""
    if not layer or layer.type not in ('v_PostGIS', 'v_PostGIS_View') or not layer.datastore_id:
        return False
    return table_has_polygon_geometry(layer.datastore, layer.source_name or layer.name, layer)


def _open_introspect(datastore):
    from gvsigol_services.backend_postgis import Introspect

    params = json.loads(datastore.connection_params)
    introspect = Introspect(
        database=params['database'],
        host=params['host'],
        port=params['port'],
        user=params['user'],
        password=params['passwd'],
    )
    return introspect, params.get('schema', 'public')


def table_attribute_fields(datastore, table):
    """Alphanumeric columns of a datastore table, offered as clip quick filters."""
    if not datastore or not datastore.type.startswith('v_PostGIS') or not table:
        return []
    try:
        i, schema = _open_introspect(datastore)
        try:
            geom_cols = set(i.get_geometry_columns(table, schema) or [])
            fields = i.get_fields_info(table, schema) or []
        finally:
            i.close()
    except Exception:
        return []
    return [
        {'name': f['name'], 'type': f.get('type')}
        for f in fields
        if f.get('name') and f['name'] not in geom_cols
    ]


def table_has_polygon_geometry(datastore, table, layer=None):
    """True if the PostGIS geometry column of datastore.table is Polygon/MultiPolygon."""
    if not datastore or not datastore.type.startswith('v_PostGIS') or not table:
        return False
    layer = layer or Layer(name=table, source_name=table)
    try:
        i, schema = _open_introspect(datastore)
        try:
            geom_rows = i.get_geometry_columns_info(table=table, schema=schema) or []
            if not geom_rows:
                # Case-insensitive fallback: scan schema once.
                all_rows = i.get_geometry_columns_info(schema=schema) or []
                geom_by_table, geom_by_table_ci = _build_geom_index(all_rows)
                entries = _lookup_geom_types(geom_by_table, geom_by_table_ci, layer)
                types = _resolve_types(i, schema, table, entries)
            else:
                entries = [(row[5] if len(row) > 5 else None, row[2] if len(row) > 2 else None) for row in geom_rows]
                types = _resolve_types(i, schema, table, entries)
        finally:
            i.close()
        return any(is_polygon_geom_type(gt) for gt in types)
    except Exception:
        return False


def polygon_layers_info():
    """
    Return {layer_id: geom_type} for layers whose PostGIS geometry is
    Polygon/MultiPolygon. Queries geometry_columns once per datastore schema.
    """
    from gvsigol_services.backend_postgis import Introspect

    layers = (
        Layer.objects.filter(type__in=['v_PostGIS', 'v_PostGIS_View'])
        .select_related('datastore')
        .order_by('id')
    )
    by_ds = {}
    for layer in layers:
        if not layer.datastore_id:
            continue
        by_ds.setdefault(layer.datastore_id, []).append(layer)

    info = {}
    for _datastore_id, ds_layers in by_ds.items():
        datastore = ds_layers[0].datastore
        try:
            params = json.loads(datastore.connection_params)
            schema = params.get('schema', 'public')
            i = Introspect(
                database=params['database'],
                host=params['host'],
                port=params['port'],
                user=params['user'],
                password=params['passwd'],
            )
            try:
                geom_rows = i.get_geometry_columns_info(schema=schema) or []
                geom_by_table, geom_by_table_ci = _build_geom_index(geom_rows)
                for layer in ds_layers:
                    table = layer.source_name or layer.name
                    entries = _lookup_geom_types(geom_by_table, geom_by_table_ci, layer)
                    if not entries:
                        continue
                    types = _resolve_types(i, schema, table, entries)
                    poly = next((gt for gt in types if is_polygon_geom_type(gt)), None)
                    if poly:
                        info[layer.id] = str(poly)
            finally:
                i.close()
        except Exception:
            continue
    return info


def polygon_layer_ids():
    """Return layer PKs whose PostGIS geometry is Polygon/MultiPolygon."""
    return set(polygon_layers_info().keys())


POLYGON_IDS_CACHE_KEY = 'download_clip_polygon_layer_ids'
POLYGON_IDS_CACHE_SECONDS = 600


def cached_polygon_layer_ids():
    """polygon_layer_ids() for the catalog, which is requested often: it opens
    a connection per datastore, so the result is kept for a few minutes."""
    from django.core.cache import cache
    ids = cache.get(POLYGON_IDS_CACHE_KEY)
    if ids is None:
        ids = polygon_layer_ids()
        cache.set(POLYGON_IDS_CACHE_KEY, ids, POLYGON_IDS_CACHE_SECONDS)
    return ids


def resolve_clip_label(label, layer):
    label = (label or '').strip()
    if label:
        return label
    return (layer.title or layer.name or '').strip() or None


def posted_clip_filter_fields(post):
    names = []
    for name in post.getlist('download_clip_filter_fields'):
        name = (name or '').strip()
        if name and name not in names:
            names.append(name)
    return names


def save_layer_clip_config(layer, post, allow_download, is_public):
    """
    Save the "Clip" tab of the layer form. A clip layer is only offered by the
    Download app when the layer is public, allows downloads and is polygonal;
    otherwise the entry is kept inactive so its settings are not lost.
    Returns False when the layer was marked as clip layer but is not polygonal.
    """
    entry = DownloadClipLayer.objects.filter(layer=layer).first()
    if 'download_clip_enabled' not in post and 'download_clip_keep' in post:
        # The form locks the clip settings while the requirements are not met.
        if entry is not None:
            entry.active = False
            entry.save(update_fields=['active'])
        return True
    if 'download_clip_enabled' not in post:
        if entry is not None:
            entry.delete()
        return True
    if not layer_has_polygon_geometry(layer):
        return False
    try:
        order = int(post.get('download_clip_order') or 100)
    except (TypeError, ValueError):
        order = 100
    values = {
        'label': resolve_clip_label(post.get('download_clip_label'), layer),
        'order': order,
        'filter_fields': posted_clip_filter_fields(post),
        'active': bool(allow_download and is_public),
    }
    if entry is None:
        DownloadClipLayer.objects.create(layer=layer, **values)
    else:
        for key, value in values.items():
            setattr(entry, key, value)
        entry.save()
    return True

