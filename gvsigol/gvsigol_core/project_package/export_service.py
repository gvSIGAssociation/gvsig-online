# -*- coding: utf-8 -*-
import hashlib
import json
import logging
import os
import shutil
import tempfile
import uuid
import zipfile
from io import BytesIO

from django.conf import settings

from gvsigol_core.models import Project, SharedView
from gvsigol_services import detailed_info as detailed_info_utils
from gvsigol_services.models import (
    Category,
    Datastore,
    DatastoreRole,
    Enumeration,
    EnumerationItem,
    Layer,
    LayerFieldEnumeration,
    LayerGroupRole,
    LayerManageRole,
    LayerReadRole,
    LayerResource,
    LayerWriteRole,
    LayerGroup,
    Marker,
    Server,
)
from gvsigol_symbology.models import ExternalGraphicSymbolizer, Library, LibraryRule, Rule, StyleLayer
from gvsigol_symbology import sld_builder

from gvsigol_core.project_package.constants import MANIFEST_PATH, PROJECT_JSON, REPORTS_EXPORT_LOG
from gvsigol_core.project_package.extras import serialize_layer_extras, serialize_project_extras
from gvsigol_core.project_package import hooks as plugin_hooks
from gvsigol_core.project_package.manifest import build_base_manifest, compute_inventory
from gvsigol_core.project_package.raster_sidecars import (
    build_sidecar_manifest,  # noqa: F401 (compatibilidad)
    sha256_file,
    collect_sidecar_paths,
    extract_primary_raster_path_from_connection_params,
)
from gvsigol_core.project_package.connection_utils import (
    datastore_connection_key,
    datastore_connection_label,
    is_foreign_postgis_datastore,
)
from gvsigol_core.project_package.gdal_io import export_postgis_to_gpkg, pg_connection_from_params
from gvsigol_core.project_package.scrub import scrub_json_tree
from gvsigol_core.project_package.safety import scrub_layer_secrets

LOG = logging.getLogger('gvsigol')


def _single_geometry_column(ds, schema, table):
    """Name of the only registered geometry column of schema.table, else None."""
    intro = None
    try:
        intro, _db_params = ds.get_db_connection()
        intro.cursor.execute(
            'SELECT f_geometry_column FROM geometry_columns '
            'WHERE f_table_schema = %s AND f_table_name = %s',
            [schema, table],
        )
        columns = [row[0] for row in intro.cursor.fetchall()]
    except Exception as ex:
        LOG.warning('Could not read geometry columns of %s.%s: %s', schema, table, ex)
        return None
    finally:
        if intro:
            try:
                intro.close()
            except Exception:
                pass
    return columns[0] if len(columns) == 1 else None


def _schema_and_table(layer):
    table = layer.source_name if layer.source_name else layer.name
    schema = layer.datastore.get_schema_name() if layer.datastore else ''
    return schema, table


def _layer_group_to_dict(lg: LayerGroup, export_permissions=False):
    d = {
        'name': lg.name,
        'title': lg.title,
        'visible': lg.visible,
        'cached': lg.cached,
        'created_by': lg.created_by,
        'server_name': Server.objects.filter(id=lg.server_id).values_list('name', flat=True).first(),
    }
    if export_permissions:
        d['group_roles'] = list(
            LayerGroupRole.objects.filter(layergroup=lg).values('role', 'permission')
        )
    return d


def _serialize_datastore_roles(datastore):
    """Serialize DatastoreRole rows for a datastore (for permission export)."""
    return list(DatastoreRole.objects.filter(datastore=datastore).values('role', 'can_use', 'can_manage'))


def _serialize_permissions(layer):
    return {
        'read_roles': list(LayerReadRole.objects.filter(layer=layer).values('role', 'filtered', 'external')),
        'write_roles': list(LayerWriteRole.objects.filter(layer=layer).values('role', 'filtered', 'external')),
        'manage_roles': list(LayerManageRole.objects.filter(layer=layer).values('role')),
    }


def _vector_mode_for_layer(layer, export_options):
    """
    export_options['layer_vector_modes']: {str(layer_id): 'embedded'|'definition_only'|'view_sql_definition'}
    Local layers: embedded by default; foreign layers: definition_only by default.
    """
    modes = export_options.get('layer_vector_modes') or {}
    mode = modes.get(str(layer.id)) or modes.get(layer.id)
    if mode in ('embedded', 'definition_only', 'view_sql_definition'):
        return mode
    ds = layer.datastore
    if is_foreign_postgis_datastore(ds):
        return 'definition_only'
    return 'embedded'


def _export_view_sql_definition(layer, ds, schema, report):
    """
    Fetch the SQL definition and GT_pk_metadata for a view layer.
    Returns a dict to store as 'view_sql_definition' in the manifest entry,
    or None on failure (error appended to report).
    """
    import json as _json
    intro = None
    try:
        intro, _ = ds.get_db_connection()
        source = (layer.source_name or layer.name or '').strip()

        # Try the datastore's configured schema first.
        sql = intro.get_view_definition(schema, source)
        actual_schema = schema

        if not sql:
            # The view may live in a different schema; search across all.
            found_schema, found_sql = intro.find_view_in_any_schema(source)
            if found_sql:
                sql = found_sql
                actual_schema = found_schema
                LOG.warning(
                    'View "%s" not found in schema "%s"; found in "%s" — '
                    'exporting from there.',
                    source, schema, found_schema,
                )

        if not sql:
            report.append(_json.dumps({
                'layer': layer.name,
                'export_error': (
                    'view_sql_definition requested but view "%s" was not found '
                    'in schema "%s" or any other schema.'
                    % (source, schema)
                ),
            }))
            return None

        gt_pk_rows = intro.get_gt_pk_metadata_full_rows(actual_schema, source)
        return {
            'sql': sql,
            'schema': actual_schema,
            'view_name': source,
            'gt_pk_metadata': gt_pk_rows,
        }
    except Exception as ex:
        report.append(_json.dumps({
            'layer': layer.name,
            'export_error': 'Failed to export view SQL definition: %s' % ex,
        }))
        return None
    finally:
        if intro:
            try:
                intro.close()
            except Exception:
                pass


def _describe_source_table(ds, schema, table, layer_name, log_lines):
    from gvsigol_core.project_package.table_ddl import describe_table

    intro = None
    try:
        intro, _ = ds.get_db_connection()
        return describe_table(intro.cursor, schema, table)
    except Exception as ex:
        LOG.warning('Could not describe %s.%s for export: %s', schema, table, ex)
        log_lines.append(json.dumps({'layer': layer_name, 'table_schema_error': str(ex)}))
        return None
    finally:
        if intro:
            try:
                intro.close()
            except Exception:
                pass


def _serialize_layer(layer: Layer, datastore):
    if datastore is not None:
        ws = datastore.workspace
        datastore_name = datastore.name
        workspace_name = ws.name if ws else ''
        srv = ws.server if ws else None
        server_name = srv.name if srv else ''
    else:
        datastore_name = ''
        workspace_name = ''
        server_name = ''
    d = {
        'external': layer.external,
        'external_params': layer.external_params,
        'name': layer.name,
        'title': layer.title,
        'abstract': layer.abstract,
        'type': layer.type,
        'public': layer.public,
        'visible': layer.visible,
        'queryable': layer.queryable,
        'cached': layer.cached,
        'single_image': layer.single_image,
        'vector_tile': layer.vector_tile,
        'allow_download': layer.allow_download,
        'allow_calculated_fields': layer.allow_calculated_fields,
        'time_enabled': layer.time_enabled,
        'time_enabled_field': layer.time_enabled_field,
        'time_enabled_endfield': layer.time_enabled_endfield,
        'time_presentation': layer.time_presentation,
        'time_resolution_year': layer.time_resolution_year,
        'time_resolution_month': layer.time_resolution_month,
        'time_resolution_week': layer.time_resolution_week,
        'time_resolution_day': layer.time_resolution_day,
        'time_resolution_hour': layer.time_resolution_hour,
        'time_resolution_minute': layer.time_resolution_minute,
        'time_resolution_second': layer.time_resolution_second,
        'time_default_value_mode': layer.time_default_value_mode,
        'time_default_value': layer.time_default_value,
        'time_resolution': layer.time_resolution,
        'order': layer.order,
        'created_by': layer.created_by,
        'conf': layer.conf,
        'detailed_info_enabled': layer.detailed_info_enabled,
        'detailed_info_button_title': layer.detailed_info_button_title,
        'detailed_info_html': layer.detailed_info_html,
        # Ficha guiada (JSON) o None; los importadores anteriores la ignoran
        'detailed_info': detailed_info_utils.get_data(layer),
        'timeout': layer.timeout,
        'native_srs': layer.native_srs,
        'native_extent': layer.native_extent,
        'latlong_extent': layer.latlong_extent,
        'source_name': layer.source_name,
        'real_time': layer.real_time,
        'update_interval': layer.update_interval,
        'featureapi_endpoint': layer.featureapi_endpoint,
        'datastore_name': datastore_name,
        'workspace_name': workspace_name,
        'server_name': server_name,
        'schema_name': datastore.get_schema_name() if datastore else '',
        'datastore_connection_key': datastore_connection_key(datastore) if datastore else '',
        'datastore_connection_label': datastore_connection_label(datastore) if datastore else '',
        'datastore_is_foreign': is_foreign_postgis_datastore(datastore) if datastore else False,
        'datastore_type': datastore.type if datastore else '',
        # Solo los almacenes WMS en cascada necesitan sus parámetros para recrearse
        # (URL del servicio). Los de bases de datos llevaban host, usuario y
        # contraseña, y en el destino no se usan.
        'datastore_connection_params': (
            datastore.connection_params if datastore and datastore.type == 'e_WMS' else ''
        ),
        'is_model_public_layer': bool(
            datastore
            and not is_foreign_postgis_datastore(datastore)
            and (datastore.get_schema_name() or 'public').strip() == 'public'
        ),
    }
    return scrub_json_tree(d)


def _collect_symbol_library_assets(layer):
    """Return a dict {lib_name: {'description': ..., 'files': [abs_path, ...]}}
    for all symbol library images referenced by any ExternalGraphicSymbolizer
    used in the layer's styles.  Only files that actually exist on disk are
    included.
    """
    from urllib.parse import unquote

    libs = {}
    # Las vistas previas (<nombre>__tmp) no son estilos de la capa: no se exportan
    style_ids = (StyleLayer.objects.filter(layer=layer).exclude(style__name__endswith='__tmp')
                 .values_list('style_id', flat=True))
    rule_ids = Rule.objects.filter(style_id__in=style_ids).values_list('id', flat=True)
    marker = 'symbol_libraries/'
    for eg in ExternalGraphicSymbolizer.objects.filter(rule_id__in=rule_ids):
        url = eg.online_resource or ''
        idx = url.find(marker)
        if idx == -1:
            continue
        rel = unquote(url[idx + len(marker):])  # e.g. "my_lib/icon.svg"
        parts = rel.split('/', 1)
        if len(parts) != 2:
            continue
        lib_name, file_name = parts
        abs_path = os.path.join(settings.MEDIA_ROOT, 'symbol_libraries', lib_name, file_name)
        if not os.path.isfile(abs_path):
            LOG.warning(
                'Symbol library asset missing on disk for layer %s: %s',
                layer.id, abs_path,
            )
            continue
        if lib_name not in libs:
            lib_obj = Library.objects.filter(name=lib_name).first()
            libs[lib_name] = {
                'description': (lib_obj.description or '') if lib_obj else '',
                'files': [],
            }
        if abs_path not in libs[lib_name]['files']:
            libs[lib_name]['files'].append(abs_path)
    return libs


def _write_library_package(lib_name, dest_dir):
    """Escribe <dest_dir>/<lib_name>.zip con la biblioteca completa.

    Devuelve True si se escribió. Si la biblioteca no existe en BD (iconos
    sueltos en disco) o falla la exportación, el paquete sigue llevando solo
    los iconos usados, como antes.
    """
    from gvsigol_symbology.services_library import export_library

    lib = Library.objects.filter(name=lib_name).order_by('id').first()
    if lib is None:
        return False
    rules = LibraryRule.objects.filter(library=lib).select_related('rule').order_by('id')
    if not rules.exists():
        return False
    try:
        content = export_library(lib, rules).content
        dest_dir = os.path.normpath(dest_dir)
        os.makedirs(dest_dir, exist_ok=True)
        with open(os.path.join(dest_dir, lib_name + '.zip'), 'wb') as f:
            f.write(content)
        return True
    except Exception as exc:
        LOG.warning('Could not export full symbol library %s: %s', lib_name, exc)
        return False


def _styles_payload(layer, skip_db_sld=False):
    """Returns (styles_list, sld_errors_list).

    If skip_db_sld is True the SLD body is exported as empty string without
    attempting any database connection (appropriate for definition-only or
    foreign-datastore layers whose DB may be unreachable).
    sld_errors_list entries have {style, error} for reporting.

    SLD_STORED_TYPES (MC heatmap, CS custom) store the full SLD verbatim in
    style.sld rather than in Rule/Symbolizer rows, so we export style.sld
    directly for those types instead of calling build_sld (which would
    return an empty document for them).
    """
    from gvsigol_symbology.services import SLD_STORED_TYPES, SLD_BUILD_FULL_TYPES
    out = []
    sld_errors = []
    # Las vistas previas (<nombre>__tmp) no son estilos de la capa: no se exportan
    for sl in (StyleLayer.objects.filter(layer=layer).exclude(style__name__endswith='__tmp')
               .select_related('style').order_by('-style__is_default')):
        st = sl.style
        sld = ''
        if not skip_db_sld:
            try:
                if st.type in SLD_STORED_TYPES:
                    # Heatmap (MC) and custom (CS): SLD is stored verbatim.
                    sld = st.sld or ''
                elif st.type in SLD_BUILD_FULL_TYPES and st.sld:
                    # Clustered points (CP): SLD is built with PointStacker and stored
                    # verbatim in style.sld so all compound ogc:Filter expressions and
                    # PointStacker parameters (e.g. preserveLocation) are preserved.
                    sld = st.sld
                else:
                    body = sld_builder.build_sld(layer, st)
                    if isinstance(body, bytes):
                        sld = body.decode('utf-8', errors='replace')
                    else:
                        sld = str(body)
                if sld and st.type in ('AG', 'MS'):
                    # Agrupación por áreas / coropletas multiescala: la configuración va dentro del
                    # SLD (como en «Descargar SLD») con referencias portátiles a las capas de zonas;
                    # la importación recrea el estilo con «Importar SLD».
                    from gvsigol_symbology import area_aggregation
                    sld = area_aggregation.embed_in_sld(
                        sld, area_aggregation.with_layer_refs(area_aggregation.load(st))
                    )
                # Keep ExternalGraphic hrefs portable (relative MEDIA_URL), not
                # absolute source-host URLs that break after import (CORS).
                if sld:
                    from gvsigol_symbology.utils import localize_media_urls_in_sld
                    sld = localize_media_urls_in_sld(sld)
            except Exception as _sld_exc:
                LOG.warning(
                    'Could not serialize SLD for layer %s style %s (will export empty SLD): %s',
                    layer.id, st.id, _sld_exc,
                )
                sld_errors.append({'style': st.name, 'error': str(_sld_exc)})
        legend_abs = None
        if st.has_custom_legend and st.custom_legend_url:
            # Prefer the file named after the style (heatmap / color-table convention).
            candidate = os.path.join(settings.MEDIA_ROOT, 'custom_legends', st.name + '.png')
            if os.path.isfile(candidate):
                legend_abs = candidate
            else:
                # Fall back to basename from custom_legend_url (/media/custom_legends/foo.png).
                base = os.path.basename(st.custom_legend_url.split('?', 1)[0])
                if base:
                    alt = os.path.join(settings.MEDIA_ROOT, 'custom_legends', base)
                    if os.path.isfile(alt):
                        legend_abs = alt
        out.append({
            'name': st.name,
            'title': st.title,
            'is_default': st.is_default,
            'type': st.type,
            'sld': sld,
            'has_custom_legend': bool(st.has_custom_legend and legend_abs),
            'custom_legend_file': os.path.basename(legend_abs) if legend_abs else None,
            '_custom_legend_abs': legend_abs,
            # No van en el SLD: se restauran en la fila Style al importar.
            'minscale': st.minscale,
            'maxscale': st.maxscale,
            'order': st.order,
        })
    return out, sld_errors


def _project_scalar(project: Project, include_tools=True):
    return scrub_json_tree({
        'name': project.name,
        'title': project.title,
        'description': project.description,
        'logo_file': os.path.basename(project.logo.name) if project.logo else None,
        'image_file': os.path.basename(project.image.name) if project.image else None,
        'logo_link': project.logo_link,
        'center_lat': project.center_lat,
        'center_lon': project.center_lon,
        'zoom': project.zoom,
        'extent': project.extent,
        'extent4326_minx': project.extent4326_minx,
        'extent4326_miny': project.extent4326_miny,
        'extent4326_maxx': project.extent4326_maxx,
        'extent4326_maxy': project.extent4326_maxy,
        'toc_mode': project.toc_mode,
        'toc_order': project.toc_order,
        'created_by': project.created_by,
        'is_public': project.is_public,
        'listed': project.listed,
        'show_project_icon': project.show_project_icon,
        'selectable_groups': project.selectable_groups,
        'restricted_extent': project.restricted_extent,
        'tools': project.tools if include_tools else None,
        'baselayer_version': project.baselayer_version,
        'labels': project.labels,
        'expiration_date': project.expiration_date.isoformat() if project.expiration_date else None,
        'custom_overview': project.custom_overview,
        'layer_overview': project.layer_overview,
        'overview_options': project.overview_options,
        'hidden_drawer_tabs': project.hidden_drawer_tabs,
        'viewer_default_crs': project.viewer_default_crs,
        'viewer_preferred_ui': project.viewer_preferred_ui,
    })


# Ya comprimidos: deflate no reduce su tamaño y solo gasta CPU.
_STORED_EXTENSIONS = ('.zip', '.gz', '.jpg', '.jpeg', '.png', '.webp', '.ecw', '.jp2', '.sid', '.laz')


def _write_tree_to_zip(zf, root):
    for dirpath, _, filenames in os.walk(root):
        for fn in sorted(filenames):
            abs_path = os.path.join(dirpath, fn)
            rel = os.path.relpath(abs_path, root).replace(os.sep, '/')
            compress = zipfile.ZIP_STORED if fn.lower().endswith(_STORED_EXTENSIONS) else zipfile.ZIP_DEFLATED
            zf.write(abs_path, rel, compress_type=compress)


def build_project_zip(project: Project, export_options=None, progress_cb=None, dest_path=None):
    """
    Build ZIP bytes for the given project (manage permission must be checked by caller).

    Returns:
        Tuple ``(zip_buffer_or_path, download_filename: str, report_lines: list[str])``.
        With *dest_path* the ZIP is written straight to that file (and its path is
        returned) instead of being built in memory: projects with large vector or
        raster data no longer need the whole package in RAM.
        ``report_lines`` equals the lines written to ``reports/export_log.jsonl`` in the ZIP.

    export_options:
      - export_permissions (bool): include layer/project role rules in the package
      - layer_vector_modes (dict): layer_id -> 'embedded' | 'definition_only' for foreign PostGIS layers
    """
    if export_options is None:
        export_options = {}
    export_permissions = bool(export_options.get('export_permissions'))
    include_raster_sidecars = bool(export_options.get('include_raster_sidecars', True))
    include_tools = bool(export_options.get('include_tools', True))

    # Carpeta de trabajo en el almacenamiento privado (no en /tmp, que en los
    # contenedores suele ser pequeño): GPKG y rásteres pueden ocupar mucho.
    from gvsigol_core.project_package.safety import private_storage_dir

    root = private_storage_dir('work', 'export_%s' % uuid.uuid4().hex)
    try:
        data_dir = os.path.join(root, 'data', 'vector')
        raster_dir = os.path.join(root, 'data', 'raster')
        sym_dir = os.path.join(root, 'symbology', 'layers')
        os.makedirs(data_dir, exist_ok=True)
        os.makedirs(raster_dir, exist_ok=True)
        os.makedirs(sym_dir, exist_ok=True)
        log_lines = []

        prj_snapshot = {
            'project': _project_scalar(project, include_tools=include_tools),
            'project_roles': (
                list(project.projectrole_set.all().values('role', 'permission'))
                if export_permissions
                else []
            ),
            'layer_groups': [],
            'symbol_libraries': [],   # populated below
            'shared_views': [
                {
                    'description': sv.description or '',
                    'state': sv.state or '',
                    'expiration_date': sv.expiration_date.isoformat() if sv.expiration_date else None,
                    'created_by': sv.created_by or '',
                    'internal': sv.internal,
                }
                for sv in SharedView.objects.filter(project_id=project.id, internal=False)
            ],
            'marker_categories': [
                {'title': cat.title}
                for cat in Category.objects.filter(project=project)
            ],
            'markers': [
                {
                    'title': m.title,
                    'position_lat': m.position_lat,
                    'position_lng': m.position_lng,
                    'zoom': m.zoom,
                    'thumbnail': m.thumbnail or '',
                    'description': m.description or '',
                    'category_title': m.category.title if m.category else None,
                }
                for m in Marker.objects.filter(idProj=project.id).select_related('category')
            ],
        }
        # Accumulated symbol library assets across all layers: {lib_name: {...}}
        _all_lib_assets = {}
        all_layer_export_id_by_pk = {}
        # Datos de plugins (hooks.py): los ids de capa se rellenan en el bucle.
        _plugin_ctx = plugin_hooks.ExportContext(project, all_layer_export_id_by_pk, export_permissions)

        # Pre-count total layers for progress reporting
        _total_layers = sum(
            Layer.objects.filter(layer_group=prj_lg.layer_group).count()
            for prj_lg in project.projectlayergroup_set.all()
        ) or 1
        _done_layers = 0

        for prj_lg in project.projectlayergroup_set.all().order_by('id'):
            lg = prj_lg.layer_group
            group_layers = []
            layer_export_id_by_pk = {}
            for layer in Layer.objects.filter(layer_group=lg).order_by('order', 'id'):
                eid = str(uuid.uuid4())
                layer_export_id_by_pk[layer.id] = eid
                all_layer_export_id_by_pk[layer.id] = eid
                ds = layer.datastore
                is_default_base = bool(
                    prj_lg.baselayer_group
                    and prj_lg.default_baselayer
                    and prj_lg.default_baselayer == layer.id
                )
                _styles, _sld_errs = _styles_payload(layer)
                if _sld_errs:
                    log_lines.append(json.dumps({
                        'layer': layer.name,
                        'sld_errors': _sld_errs,
                        'export_error': 'SLD serialization failed for %d style(s): %s' % (
                            len(_sld_errs),
                            '; '.join(e['error'] for e in _sld_errs),
                        ),
                    }))
                _layer_dict = _serialize_layer(layer, ds)
                # Contraseñas y tokens dentro de URLs (capas externas, WMS en
                # cascada, endpoints): no deben viajar a otro entorno o cliente.
                _scrubbed = scrub_layer_secrets(_layer_dict)
                if _scrubbed:
                    log_lines.append(json.dumps({
                        'layer': layer.name,
                        'credentials_removed': _scrubbed,
                        'note': 'URL credentials replaced by ****; re-enter them on the target server',
                    }))
                layer_entry = {
                    'export_id': eid,
                    'source_layer_id': layer.id,
                    'is_default_baselayer': is_default_base,
                    'layer': _layer_dict,
                    'layer_type': layer.type,
                    'vector_gpkg': None,
                    'styles': _styles,
                    'enumerations': [],
                    'permissions': (
                        _serialize_permissions(layer) if export_permissions else {}
                    ),
                    'datastore_roles': (
                        _serialize_datastore_roles(ds) if (export_permissions and ds) else []
                    ),
                    'vector_data_mode': None,
                    'layer_resources': [],  # populated below
                    'raster_bundle': None,
                }
                try:
                    _extras = serialize_layer_extras(layer)
                    if _extras:
                        layer_entry['extras'] = _extras
                except Exception as _extras_exc:
                    LOG.warning('Could not export extras of layer %s: %s', layer.id, _extras_exc)
                _plugin_layer = plugin_hooks.export_layer(layer, _plugin_ctx)
                if _plugin_layer:
                    layer_entry['plugins'] = _plugin_layer

                # Populate layer_resources and copy attachment files into the ZIP
                _lr_zip_dir = os.path.join(root, 'layer_resources', eid)
                for _r in LayerResource.objects.filter(layer=layer).values('feature', 'type', 'path', 'title'):
                    _res_path = _r['path'] or ''
                    _res_entry = {
                        'feature': _r['feature'],
                        'type': _r['type'],
                        'path': _res_path,
                        'title': _r['title'] or '',
                    }
                    if _res_path and not _res_path.startswith(('http://', 'https://')):
                        _abs_src = os.path.join(settings.MEDIA_ROOT, _res_path)
                        if os.path.isfile(_abs_src):
                            try:
                                os.makedirs(_lr_zip_dir, exist_ok=True)
                                _lr_fname = os.path.basename(_abs_src)
                                shutil.copy2(_abs_src, os.path.join(_lr_zip_dir, _lr_fname))
                                _res_entry['zip_path'] = 'layer_resources/%s/%s' % (eid, _lr_fname)
                            except Exception as _lrcp_exc:
                                LOG.warning(
                                    'Could not copy layer resource %s for layer %s: %s',
                                    _abs_src, layer.name, _lrcp_exc,
                                )
                    layer_entry['layer_resources'].append(_res_entry)

                for lfe in LayerFieldEnumeration.objects.filter(layer=layer).select_related('enumeration'):
                    enum = lfe.enumeration
                    items = list(
                        EnumerationItem.objects.filter(enumeration=enum)
                        .order_by('order', 'name')
                        .values('name', 'selected', 'order')
                    )
                    layer_entry['enumerations'].append({
                        'field': lfe.field,
                        'multiple': lfe.multiple,
                        'enumeration_id': lfe.enumeration_id,
                        'enumeration_name': enum.name if enum else '',
                        'enumeration_title': (enum.title or '') if enum else '',
                        'enumeration_order_type': (enum.order_type or 'alphabetical') if enum else 'alphabetical',
                        'enumeration_show_first_value': bool(enum.show_first_value) if enum else False,
                        'enumeration_items': items,
                    })

                # Collect symbol library files used by this layer's styles
                try:
                    layer_libs = _collect_symbol_library_assets(layer)
                    for lib_name, lib_data in layer_libs.items():
                        if lib_name not in _all_lib_assets:
                            _all_lib_assets[lib_name] = lib_data
                        else:
                            existing = _all_lib_assets[lib_name]['files']
                            for f in lib_data['files']:
                                if f not in existing:
                                    existing.append(f)
                except Exception as _lib_exc:
                    LOG.warning('Could not collect symbol library assets for layer %s: %s', layer.id, _lib_exc)

                try:
                    if layer.type == 'v_PostGIS' and ds and not layer.external:
                        schema, table = _schema_and_table(layer)
                        vmode = _vector_mode_for_layer(layer, export_options)
                        layer_entry['vector_data_mode'] = vmode
                        if vmode == 'view_sql_definition':
                            view_def = _export_view_sql_definition(
                                layer, ds, schema, log_lines
                            )
                            if view_def:
                                layer_entry['view_sql_definition'] = view_def
                                log_lines.append(json.dumps({
                                    'layer': layer.name,
                                    'vector': 'view_sql_definition',
                                    'schema': schema,
                                    'view': table,
                                }))
                            else:
                                # SQL retrieval failed (error already in log_lines).
                                # Foreign: never fall back to GPKG (large/remote DBs).
                                # Local: keep previous behaviour (embed as GPKG).
                                is_foreign = is_foreign_postgis_datastore(ds)
                                if is_foreign:
                                    LOG.warning(
                                        'view_sql_definition requested for foreign layer "%s" '
                                        'but SQL could not be retrieved; falling back to '
                                        'definition_only.',
                                        layer.name,
                                    )
                                    vmode = 'definition_only'
                                else:
                                    LOG.warning(
                                        'view_sql_definition requested for layer "%s" but SQL '
                                        'could not be retrieved; falling back to GPKG export.',
                                        layer.name,
                                    )
                                    vmode = 'embedded'
                                layer_entry['vector_data_mode'] = vmode
                        if vmode == 'embedded':
                            gpkg_rel = 'data/vector/%s.gpkg' % eid
                            gpkg_abs = os.path.join(root, gpkg_rel.replace('/', os.sep))
                            pg_conn = pg_connection_from_params(
                                ds.get_connection_params_dict(),
                                schema=schema,
                            )
                            gpkg_layer = export_postgis_to_gpkg(
                                schema, table, gpkg_abs, pg_conn=pg_conn,
                                geometry_column=_single_geometry_column(ds, schema, table),
                            )
                            layer_entry['vector_gpkg'] = gpkg_rel
                            layer_entry['gpkg_layer_name'] = gpkg_layer
                            # Tipos, valores por defecto e índices que el GPKG pierde.
                            _desc = _describe_source_table(ds, schema, table, layer.name, log_lines)
                            if _desc:
                                layer_entry['table_schema'] = _desc
                            log_lines.append(json.dumps({'layer': layer.name, 'vector': gpkg_rel}))
                        elif vmode == 'definition_only':
                            log_lines.append(json.dumps({
                                'layer': layer.name,
                                'vector': 'definition_only',
                                'schema': schema,
                                'table': table,
                            }))
                    elif layer.type and layer.type.startswith('c_') and ds:
                        if not include_raster_sidecars:
                            log_lines.append(json.dumps({'layer': layer.name, 'raster': 'skipped_option_disabled'}))
                        else:
                            try:
                                params = (
                                    json.loads(ds.connection_params)
                                    if isinstance(ds.connection_params, str)
                                    else ds.connection_params
                                )
                            except Exception:
                                params = {}
                            primary = extract_primary_raster_path_from_connection_params(params or {})
                            if primary and os.path.isfile(primary):
                                paths = collect_sidecar_paths(primary)
                                bundle_files = []
                                dest_sub = os.path.join(raster_dir, eid)
                                os.makedirs(dest_sub, exist_ok=True)
                                sidecar_manifest = []
                                for p in paths:
                                    bn = os.path.basename(p)
                                    rel = 'data/raster/%s/%s' % (eid, bn)
                                    _abs = os.path.join(root, rel.replace('/', os.sep))
                                    shutil.copy2(p, _abs)
                                    # Suma por bloques: antes se leía el fichero entero en memoria.
                                    _dig = sha256_file(_abs)
                                    bundle_files.append({'path_in_zip': rel, 'sha256': _dig})
                                    sidecar_manifest.append({
                                        'name': bn, 'size': os.path.getsize(_abs), 'sha256': _dig,
                                    })
                                layer_entry['raster_bundle'] = {
                                    'primary': os.path.basename(primary),
                                    'files': bundle_files,
                                    # Sin rutas absolutas del servidor de origen.
                                    'sidecar_manifest': sidecar_manifest,
                                }
                                log_lines.append(json.dumps({'layer': layer.name, 'raster': layer_entry['raster_bundle']['files']}))
                            else:
                                log_lines.append(json.dumps({'layer': layer.name, 'raster': 'skipped_no_file_path'}))
                    elif layer.type == 'v_PostGIS' and not layer.external:
                        vmode = _vector_mode_for_layer(layer, export_options)
                        layer_entry['vector_data_mode'] = vmode
                        schema, table = _schema_and_table(layer) if ds else ('', '')
                        log_lines.append(json.dumps({
                            'layer': layer.name,
                            'vector': vmode,
                            'schema': schema,
                            'table': table,
                            'note': 'metadata_only',
                        }))
                    elif layer.type == 'e_WMS' and ds and not layer.external:
                        log_lines.append(json.dumps({
                            'layer': layer.name,
                            'type': 'e_WMS',
                            'datastore': ds.name,
                            'note': 'wms_cascading',
                        }))
                    else:
                        log_lines.append(json.dumps({'layer': layer.name, 'type': layer.type, 'note': 'metadata_only'}))
                except Exception as _layer_exc:
                    import traceback as _tb
                    log_lines.append(json.dumps({
                        'layer': layer.name,
                        'type': layer.type,
                        'export_error': str(_layer_exc),
                        'traceback': _tb.format_exc(),
                    }))

                sld_dir = os.path.join(sym_dir, eid)
                os.makedirs(sld_dir, exist_ok=True)
                for i, st in enumerate(layer_entry['styles']):
                    with open(os.path.join(sld_dir, 'style_%d.sld' % i), 'w', encoding='utf-8') as fh:
                        fh.write(st.get('sld') or '')
                    legend_abs = st.pop('_custom_legend_abs', None)
                    if legend_abs and os.path.isfile(legend_abs):
                        legend_name = 'style_%d_legend.png' % i
                        try:
                            shutil.copy2(legend_abs, os.path.join(sld_dir, legend_name))
                            st['custom_legend_file'] = legend_name
                            st['has_custom_legend'] = True
                        except OSError as _leg_exc:
                            LOG.warning(
                                'Could not pack custom legend for layer %s style %s: %s',
                                layer.name, st.get('name'), _leg_exc,
                            )
                            st['custom_legend_file'] = None
                            st['has_custom_legend'] = False
                    else:
                        st.pop('_custom_legend_abs', None)

                group_layers.append(layer_entry)
                _done_layers += 1
                if progress_cb:
                    # Scale layer progress from 20% to 80%
                    pct = 20 + int(60 * _done_layers / _total_layers)
                    progress_cb(pct, 'exporting_layers')

            default_baselayer_eid = None
            if prj_lg.default_baselayer:
                default_baselayer_eid = layer_export_id_by_pk.get(prj_lg.default_baselayer)
            group_entry = {
                'layer_group': _layer_group_to_dict(lg, export_permissions=export_permissions),
                'project_layer_group': {
                    'multiselect': prj_lg.multiselect,
                    'baselayer_group': prj_lg.baselayer_group,
                    'selectable': bool(prj_lg.selectable) and not prj_lg.baselayer_group,
                    'default_baselayer_export_id': default_baselayer_eid,
                },
                'layers': group_layers,
            }
            prj_snapshot['layer_groups'].append(group_entry)

        if project.layer_overview not in (None, ''):
            try:
                overview_pk = int(project.layer_overview)
            except (TypeError, ValueError):
                overview_pk = None
            if overview_pk is not None:
                overview_eid = all_layer_export_id_by_pk.get(overview_pk)
                if overview_eid:
                    prj_snapshot['project']['layer_overview_export_id'] = overview_eid

        # Copy project logo and image into the ZIP under project_images/
        proj_img_dir = os.path.join(root, 'project_images')
        os.makedirs(proj_img_dir, exist_ok=True)
        for img_field in (project.logo, project.image):
            if img_field:
                try:
                    src = img_field.path
                    if os.path.isfile(src):
                        shutil.copy2(src, os.path.join(proj_img_dir, os.path.basename(src)))
                except Exception as _img_exc:
                    LOG.warning('Could not copy project image %s: %s', img_field.name, _img_exc)

        try:
            _pextras = serialize_project_extras(project, all_layer_export_id_by_pk)
            if _pextras:
                prj_snapshot['project_extras'] = _pextras
        except Exception as _pextras_exc:
            LOG.warning('Could not export project extras of %s: %s', project.id, _pextras_exc)
        _plugin_project = plugin_hooks.export_project(project, _plugin_ctx)
        if _plugin_project:
            prj_snapshot['plugins'] = _plugin_project

        # Write symbol library files into the ZIP and populate the metadata section.
        lib_root = os.path.join(sym_dir, '..', 'libraries')
        lib_root = os.path.normpath(lib_root)
        for lib_name, lib_data in _all_lib_assets.items():
            lib_dir = os.path.join(lib_root, lib_name)
            os.makedirs(lib_dir, exist_ok=True)
            file_names = []
            for abs_path in lib_data['files']:
                fname = os.path.basename(abs_path)
                try:
                    shutil.copy2(abs_path, os.path.join(lib_dir, fname))
                    file_names.append(fname)
                except Exception as _cp_exc:
                    LOG.warning('Could not copy library file %s: %s', abs_path, _cp_exc)
            lib_entry = {
                'name': lib_name,
                'description': lib_data.get('description') or '',
                'files': file_names,
            }
            # Biblioteca completa (todos sus símbolos), en el mismo formato que
            # «Exportar biblioteca»: en el destino se crea con upload_library.
            if _write_library_package(lib_name, os.path.join(lib_root, '..', 'library_packages')):
                lib_entry['library_zip'] = True
            prj_snapshot['symbol_libraries'].append(lib_entry)

        pj = os.path.join(root, PROJECT_JSON.replace('/', os.sep))
        os.makedirs(os.path.dirname(pj), exist_ok=True)
        with open(pj, 'w', encoding='utf-8') as f:
            json.dump(prj_snapshot, f, ensure_ascii=False, indent=2)

        rep = os.path.join(root, REPORTS_EXPORT_LOG.replace('/', os.sep))
        os.makedirs(os.path.dirname(rep), exist_ok=True)
        with open(rep, 'w', encoding='utf-8') as f:
            for line in log_lines:
                f.write(line + '\n')

        manifest = build_base_manifest(
            project.name,
            {
                'include_vectors': True,
                'include_raster_sidecars': include_raster_sidecars,
                'export_permissions': export_permissions,
                'include_tools': include_tools,
                'layer_vector_modes': export_options.get('layer_vector_modes') or {},
            },
            [],
            {'gdaltools': True, 'plugins': _plugin_ctx.capabilities()},
        )
        inv = compute_inventory(root)
        manifest['inventory'] = inv

        manifest_path = os.path.join(root, MANIFEST_PATH.replace('/', os.sep))
        os.makedirs(os.path.dirname(manifest_path), exist_ok=True)
        with open(manifest_path, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        download_name = '%s_project_package.zip' % project.name.replace(' ', '_')
        if dest_path:
            part = dest_path + '.part'
            try:
                with zipfile.ZipFile(part, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                    _write_tree_to_zip(zf, root)
                os.replace(part, dest_path)
            finally:
                if os.path.exists(part):
                    os.remove(part)
            return dest_path, download_name, list(log_lines)
        buf = BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            _write_tree_to_zip(zf, root)
        buf.seek(0)
        return buf, download_name, list(log_lines)
    finally:
        shutil.rmtree(root, ignore_errors=True)
