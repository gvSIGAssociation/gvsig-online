# -*- coding: utf-8 -*-
import ast
import datetime
import json
import logging
import os
import re
import shutil
import tempfile
from collections import Counter
import zipfile
from io import StringIO

from django.conf import settings
from django.db.models import Q
from django.utils.crypto import get_random_string
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.translation import gettext as _

from gvsigol.basetypes import CloneConf
from gvsigol_auth import auth_backend
from gvsigol_auth.models import Role as AuthRole
from gvsigol_core import utils as core_utils
from gvsigol_core.models import Project, ProjectLayerGroup, ProjectRole, SharedView
from gvsigol_services import geographic_servers
from gvsigol_services import utils as services_utils
from gvsigol_services import detailed_info as detailed_info_utils
from gvsigol_services.models import (
    Category,
    Connection,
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
    Workspace,
)
from gvsigol_symbology.models import Library
from gvsigol_symbology.services import sld_import

from gvsigol_core.project_package.connection_utils import _params_fingerprint


def _apply_style_fields(lyr, style_name, style_entry):
    """Escalas y orden de la fila Style (no van en el SLD)."""
    if not isinstance(style_entry, dict):
        return
    from gvsigol_symbology.models import Style

    fields = {}
    for key in ('minscale', 'maxscale'):
        val = style_entry.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            fields[key] = float(val)
    order = style_entry.get('order')
    if isinstance(order, int) and not isinstance(order, bool):
        fields['order'] = order
    if fields:
        Style.objects.filter(name=style_name, stylelayer__layer=lyr).update(**fields)


# Estilos «Agrupación por áreas» (AG) y «Coropletas multiescala» (MS) pendientes: apuntan a otras
# capas del paquete (zonas, niveles) que pueden importarse después; se crean al final (ver
# _flush_aggregation_styles), con los ids de esas capas ya traducidos.


def _layer_id_by_ref(layer_ref):
    """Id de la capa «workspace:nombre» en esta instalación, o None."""
    if not layer_ref or ':' not in layer_ref:
        return None
    ws_name, name = layer_ref.split(':', 1)
    lyr = Layer.objects.filter(name=name, datastore__workspace__name=ws_name).order_by('id').first()
    return lyr.id if lyr else None


def _import_aggregation_style(args, resolve, report):
    """
    Importa un estilo AG/MS como «Importar SLD»: traduce los ids de las capas a las que apunta
    y deja que sld_import recree el estilo. Si alguna capa no está, el estilo se importa igual
    (sld_import deja visibles los puntos o las clases de la propia capa) y se anota en el informe.
    """
    from gvsigol_symbology import area_aggregation
    from gvsigol_symbology.models import Style
    config = area_aggregation.config_from_sld(args['sld_text'])
    config, missing = area_aggregation.remap_layer_ids(config, resolve)
    sld_text = area_aggregation.embed_in_sld(args['sld_text'], config)
    lyr = args['lyr']
    ok = _sld_import_with_report(
        args['server'], lyr, args['style_name'], args['is_def'], sld_text, None,
        args['title'], args['legend_bytes'], report, args['style_entry'],
    )
    if ok:
        restored = Style.objects.filter(
            name=args['style_name'], stylelayer__layer=lyr, type__in=('AG', 'MS'),
        ).exists()
        if not restored or missing:
            report.append({
                'style_aggregation_not_restored': {
                    'layer': lyr.name,
                    'style': args['style_name'],
                    'missing_layers': missing,
                },
            })
        if getattr(lyr, 'cached', False):
            try:
                from gvsigol_services.tasks import update_internal_wmts_layer_options
                update_internal_wmts_layer_options(lyr)
            except Exception as exc:
                LOG.warning('Could not update WMTS options for cached layer %s: %s', lyr.name, exc)
    return ok


def _flush_aggregation_styles(snapshot, id_map, report):
    """Crea los estilos AG/MS aplazados, con las capas del paquete ya importadas."""
    pending = _DEFERRED_AGGREGATION_STYLES.get()
    if not pending:
        return
    source_index = _build_source_layer_id_index(snapshot)

    def resolve(old_id, layer_ref):
        # Capa del paquete: la recién importada. Si no viene en el paquete: la del mismo nombre.
        new_id = id_map.get(source_index.get(old_id)) if old_id is not None else None
        return new_id or _layer_id_by_ref(layer_ref)

    while pending:
        args = pending.pop(0)
        try:
            _import_aggregation_style(args, resolve, report)
        except Exception as exc:
            LOG.warning('Aggregation style %s could not be imported: %s', args['style_name'], exc, exc_info=True)
            report.append({
                'style_import_failed': {
                    'layer': args['lyr'].name, 'style': args['style_name'], 'error': str(exc),
                },
            })


def _import_layer_style(server, lyr, style_name, is_def, sld_text, style_type, title,
                        legend_bytes, report, style_entry=None):
    """Import one style via sld_import and record failures in *report*."""
    if style_type in ('AG', 'MS'):
        from gvsigol_symbology import area_aggregation
        if area_aggregation.config_from_sld(sld_text) is not None:
            args = {
                'server': server, 'lyr': lyr, 'style_name': style_name, 'is_def': is_def,
                'sld_text': sld_text, 'title': title, 'legend_bytes': legend_bytes,
                'style_entry': style_entry,
            }
            pending = _DEFERRED_AGGREGATION_STYLES.get()
            if pending is not None:
                pending.append(args)
                return True
            return _import_aggregation_style(args, lambda old_id, ref: _layer_id_by_ref(ref), report)
        # Paquetes antiguos, sin la configuración en el SLD: solo la parte de la propia capa
        style_type = 'US' if style_type == 'AG' else 'EX'
    return _sld_import_with_report(
        server, lyr, style_name, is_def, sld_text, style_type, title, legend_bytes, report, style_entry,
    )


def _sld_import_with_report(server, lyr, style_name, is_def, sld_text, style_type, title,
                            legend_bytes, report, style_entry=None):
    """sld_import recording failures in *report*.

    A False return or exception used to be silent: the layer kept GeoServer's
    default grey symbol while the package report still looked successful.
    """
    try:
        ok = sld_import(
            style_name, is_def, lyr.id, StringIO(sld_text), server,
            style_type=style_type, title=title, legend_bytes=legend_bytes,
        )
    except Exception as exc:
        LOG.warning(
            'sld_import raised for layer %s style %s: %s',
            lyr.name, style_name, exc, exc_info=True,
        )
        report.append({
            'style_import_failed': {
                'layer': lyr.name,
                'style': style_name,
                'error': str(exc),
            },
        })
        return False
    if not ok:
        gs_err = getattr(server, 'last_style_error', None)
        LOG.warning(
            'sld_import returned False for layer %s style %s (geoserver=%s)',
            lyr.name, style_name, gs_err,
        )
        report.append({
            'style_import_failed': {
                'layer': lyr.name,
                'style': style_name,
                'error': gs_err or 'sld_import returned False',
            },
        })
        return False
    try:
        _apply_style_fields(lyr, style_name, style_entry)
    except Exception as exc:
        LOG.warning('Could not restore scale/order of style %s: %s', style_name, exc)
    return True
from gvsigol_core.project_package.gdal_io import (
    gpkg_layer_info,
    gpkg_layer_summary,  # noqa: F401
    import_gpkg_to_postgis,
    is_gdal_available,
    list_gpkg_layers,
    pg_connection_from_datastore,
)
from gvsigol_core.project_package.manifest import (
    is_compatible_version,
    read_manifest_from_extracted,
    read_manifest_from_zip,
    verify_manifest_against_dir,
)
from gvsigol_core.models import ProjectPackageImportJob
from gvsigol_core.project_package.raster_sidecars import copy_sidecar_tree  # noqa: F401 (kept for external callers)
from gvsigol_core.project_package.raster_sidecars import renamed_sidecar
from gvsigol_core.project_package.constants import PROJECT_JSON
from gvsigol_core.project_package.identity import (
    ROLE_DISCARD,
    apply_role_map,
    choose_library_name,
    collect_snapshot_roles,
    enumeration_items_signature,
    rewrite_library_refs,
)
from gvsigol_core.project_package._compat import ContextVar
from gvsigol_core.project_package import hooks as plugin_hooks
from gvsigol_core.project_package.ledger import ImportCancelled, ImportLedger, record
from gvsigol_core.project_package.safety import (
    PackageSecurityError,
    package_path,
    safe_extract_zip,
    safe_name_component,
    sanitize_detailed_info_html,
    strip_masked_credentials,
    validate_snapshot_paths,
    validate_view_sql,
)
from gvsigol_core.project_package.connection_utils import is_foreign_postgis_datastore

LOG = logging.getLogger('gvsigol')


def _raster_import_root():
    return getattr(
        settings,
        'GVSIGOL_PROJECT_PACKAGE_RASTER_ROOT',
        os.path.join(settings.MEDIA_ROOT, 'data', 'RASTER'),
    )


def extract_zip_to(zip_path, dest_dir):
    """Extrae el paquete validando nombres, número de entradas, tamaño y disco."""
    safe_extract_zip(zip_path, dest_dir)


def _pg_token(s, fallback='x'):
    """PostgreSQL schema / safe identifier fragment from arbitrary text."""
    if not s:
        s = fallback
    out = re.sub(r'[^a-zA-Z0-9_]', '_', str(s))
    if not out:
        out = fallback
    if out[0].isdigit():
        out = 'p_' + out
    return out[:62]


def _default_workspace_from_project(snapshot):
    pdata = snapshot.get('project') or {}
    return _pg_token(pdata.get('name') or 'project', 'ws')


def _normalized_ws_ds_for_vector_layer(ld, default_ws):
    """Workspace/datastore from exported layer metadata (not the project name)."""
    wk = (ld.get('workspace_name') or '').strip()
    dk = (ld.get('datastore_name') or '').strip()
    schema = (ld.get('schema_name') or '').strip()
    if not dk and schema:
        dk = schema
    if not dk:
        dk = _pg_token(ld.get('source_name') or ld.get('name') or 'layer', 'ds')
    if not wk:
        wk = dk if not ld.get('datastore_is_foreign') else (default_ws or dk)
    return wk, dk


def _is_view_sql_layer_entry(ly):
    """True when this manifest entry contains a SQL view definition."""
    return bool(ly.get('view_sql_definition') and ly.get('vector_data_mode') == 'view_sql_definition')


def _is_model_public_layer_entry(layer_entry):
    """
    Local PostGIS layer whose real schema is public (platform / plugin tables).
    These must keep their exact table name on import (never renamed with _1).
    """
    ld = layer_entry.get('layer') or {}
    if layer_entry.get('layer_type') != 'v_PostGIS' or ld.get('external'):
        return False
    if ld.get('datastore_is_foreign'):
        return False
    ck = ld.get('datastore_connection_key') or 'local_cartodb'
    if ck != 'local_cartodb' and ld.get('datastore_is_foreign'):
        return False
    if ld.get('is_model_public_layer'):
        return True
    schema = (ld.get('schema_name') or '').strip() or 'public'
    return schema == 'public' and not ld.get('datastore_is_foreign')


def _truncate_postgis_table(target_datastore, schema, table_name):
    """TRUNCATE schema.table_name. Raises on failure.

    Sin CASCADE: si otras tablas tienen claves foráneas hacia esta, PostgreSQL
    rechaza el TRUNCATE y la capa se omite con el motivo en el informe, en lugar
    de vaciar también esas tablas.
    """
    intro = None
    try:
        intro, _db_params = target_datastore.get_db_connection()
        # Identifiers already sanitized by callers for model layers.
        intro.cursor.execute(
            'TRUNCATE TABLE "%s"."%s" RESTART IDENTITY'
            % (schema.replace('"', ''), table_name.replace('"', ''))
        )
        intro.cursor.connection.commit()
    finally:
        if intro:
            try:
                intro.close()
            except Exception:
                pass


def _collect_foreign_definition_layers(snapshot):
    """Per-layer rows for import wizard (foreign PostGIS definition-only)."""
    rows = []
    for group in snapshot.get('layer_groups', []):
        lg = group.get('layer_group') or {}
        lg_label = lg.get('title') or lg.get('name') or ''
        for ly in group.get('layers', []):
            if not _is_definition_only_layer_entry(ly):
                continue
            ld = ly.get('layer') or {}
            rows.append({
                'export_id': ly.get('export_id'),
                'title': ld.get('title') or ld.get('name') or '',
                'name': ld.get('name') or '',
                'layer_group': lg_label,
                'connection_key': ld.get('datastore_connection_key') or 'local_cartodb',
                'connection_label': ld.get('datastore_connection_label') or '',
            })
    return rows


def _parse_skip_definition_export_ids(wizard, snapshot=None):
    skipped = set(wizard.get('skip_definition_layer_export_ids') or [])
    skip_conn = set(wizard.get('skip_foreign_connection_keys') or [])
    if snapshot and skip_conn:
        for fl in _collect_foreign_definition_layers(snapshot):
            if fl.get('connection_key') in skip_conn and fl.get('export_id'):
                skipped.add(fl['export_id'])
    return skipped


def _parse_skip_view_export_ids(wizard):
    """Export IDs of view-sql layers the user chose to skip in the wizard."""
    return set(wizard.get('skip_view_layer_export_ids') or [])


def _active_definition_layers(snapshot, skipped_export_ids):
    """Definition-only layers that are not explicitly skipped in the wizard."""
    skipped = set(skipped_export_ids or [])
    for group in snapshot.get('layer_groups', []):
        for ly in group.get('layers', []):
            if not _is_definition_only_layer_entry(ly):
                continue
            eid = ly.get('export_id')
            if eid and eid in skipped:
                continue
            yield ly


def _foreign_view_sql_layers(snapshot, skipped_view_ids=None):
    """Yield foreign-origin view_sql_definition layers not skipped in the wizard."""
    skipped = set(skipped_view_ids or [])
    for group in snapshot.get('layer_groups', []):
        for ly in group.get('layers', []):
            if not _is_view_sql_layer_entry(ly):
                continue
            eid = ly.get('export_id')
            if eid and eid in skipped:
                continue
            ld = ly.get('layer') or {}
            ck = ld.get('datastore_connection_key') or 'local_cartodb'
            if ck != 'local_cartodb' or ld.get('datastore_is_foreign'):
                yield ly


def _foreign_connection_keys_required(snapshot, skipped_export_ids, skipped_view_ids=None):
    keys = set()
    for ly in _active_definition_layers(snapshot, skipped_export_ids):
        ld = ly.get('layer') or {}
        ck = ld.get('datastore_connection_key') or 'local_cartodb'
        if ck != 'local_cartodb' or ld.get('datastore_is_foreign'):
            keys.add(ck)
    for ly in _foreign_view_sql_layers(snapshot, skipped_view_ids):
        ld = ly.get('layer') or {}
        ck = ld.get('datastore_connection_key') or 'local_cartodb'
        keys.add(ck)
    return keys


def extract_snapshot_layout(snapshot):
    """Layout for import wizard: GPKG targets per source connection, plus foreign DB for definition-only layers."""
    default_ws = _default_workspace_from_project(snapshot)
    foreign_map = {}
    gpkg_groups = {}
    gpkg_layers = []
    n_def = 0
    n_embedded = 0
    foreign_definition_layers = []
    raster_layers = []
    external_layers = []
    seen_external_params = set()

    for group in snapshot.get('layer_groups', []):
        lg_src = group.get('layer_group') or {}
        is_default_baselayer = (lg_src.get('name') or '').strip() == '__default_baselayergroup__'
        for ly in group.get('layers', []):
            lt = ly.get('layer_type')
            ld = ly.get('layer') or {}

            # Raster layers
            if lt and lt.startswith('c_') and ly.get('raster_bundle'):
                bundle = ly.get('raster_bundle') or {}
                primary = bundle.get('primary') or ''
                raster_layers.append({
                    'export_id': ly.get('export_id') or '',
                    'name': ld.get('name') or '',
                    'title': ld.get('title') or ld.get('name') or '',
                    'type': lt,
                    'primary_file': primary,
                    'file_count': len(bundle.get('files') or []),
                })
                continue

            # External layers (WMS, WMTS, etc.) — skip __default_baselayergroup__ ones
            # since they will be silently reused
            if ld.get('external') and not is_default_baselayer:
                ep = ld.get('external_params') or ''
                if ep not in seen_external_params:
                    seen_external_params.add(ep)
                    external_layers.append({
                        'export_id': ly.get('export_id') or '',
                        'name': ld.get('name') or '',
                        'title': ld.get('title') or ld.get('name') or '',
                        'type': lt or ld.get('type') or '',
                    })
                continue

            if lt != 'v_PostGIS':
                continue
            if ld.get('external'):
                continue
            vmode = ly.get('vector_data_mode')
            if ly.get('vector_gpkg'):
                n_embedded += 1
                ck = ld.get('datastore_connection_key') or 'local_cartodb'
                exp_wk, exp_ds = _normalized_ws_ds_for_vector_layer(ld, default_ws)
                is_foreign = bool(ld.get('datastore_is_foreign'))
                if ck not in gpkg_groups:
                    gpkg_groups[ck] = {
                        'connection_key': ck,
                        'connection_label': ld.get('datastore_connection_label') or ck,
                        'is_foreign_source': is_foreign,
                        'exported_workspace': exp_wk,
                        'exported_datastore': exp_ds,
                        'layer_count': 0,
                        'sample_layers': [],
                    }
                gpkg_groups[ck]['layer_count'] += 1
                if len(gpkg_groups[ck]['sample_layers']) < 5:
                    gpkg_groups[ck]['sample_layers'].append(ld.get('title') or ld.get('name'))
                schema_name = (ld.get('schema_name') or '').strip() or 'public'
                is_model_public = (
                    not is_foreign
                    and (
                        bool(ld.get('is_model_public_layer'))
                        or schema_name == 'public'
                    )
                )
                # Individual entry for per-layer Skip in the wizard
                gpkg_layers.append({
                    'export_id': ly.get('export_id') or '',
                    'name': ld.get('name') or '',
                    'title': ld.get('title') or ld.get('name') or '',
                    'connection_key': ck,
                    'connection_label': ld.get('datastore_connection_label') or ck,
                    'is_foreign_source': is_foreign,
                    'is_model_public_layer': is_model_public,
                    'exported_workspace': exp_wk,
                    'exported_datastore': exp_ds,
                })
            elif vmode == 'definition_only' or (
                not ly.get('vector_gpkg')
                and vmode != 'embedded'
                and ld.get('datastore_is_foreign')
            ):
                n_def += 1
                ck = ld.get('datastore_connection_key') or 'local_cartodb'
                if ck == 'local_cartodb' and not ld.get('datastore_is_foreign'):
                    continue
                if ck not in foreign_map:
                    foreign_map[ck] = {
                        'connection_key': ck,
                        'connection_label': ld.get('datastore_connection_label') or ck,
                        'layer_count': 0,
                        'sample_layers': [],
                    }
                foreign_map[ck]['layer_count'] += 1
                samples = foreign_map[ck]['sample_layers']
                layer_label = ld.get('title') or ld.get('name')
                if layer_label and layer_label not in samples and len(samples) < 8:
                    samples.append(layer_label)
    # Local SQL views only here. Foreign views go into foreign_layers (one row).
    view_sql_layers = []
    foreign_layers = []
    seen_foreign_export_ids = set()
    wms_cascading_layers = []
    for group in snapshot.get('layer_groups', []):
        for ly in group.get('layers', []):
            lt = ly.get('layer_type')
            ld = ly.get('layer') or {}

            # WMS cascading layers (e_WMS datastore, not external flag)
            if lt == 'e_WMS' and not ld.get('external'):
                wms_cascading_layers.append({
                    'export_id': ly.get('export_id') or '',
                    'name': ld.get('name') or '',
                    'title': ld.get('title') or ld.get('name') or '',
                    'exported_workspace': ld.get('workspace_name') or '',
                    'exported_datastore': ld.get('datastore_name') or '',
                })
                continue

            if not _is_view_sql_layer_entry(ly):
                continue
            view_def = ly.get('view_sql_definition') or {}
            ck = ld.get('datastore_connection_key') or 'local_cartodb'
            is_foreign = bool(ld.get('datastore_is_foreign')) or (
                ck != 'local_cartodb'
            )
            row = {
                'export_id': ly.get('export_id'),
                'name': ld.get('name') or '',
                'title': ld.get('title') or ld.get('name') or '',
                'view_name': view_def.get('view_name') or ld.get('source_name') or ld.get('name') or '',
                'schema': view_def.get('schema') or '',
                'sql': view_def.get('sql') or '',
                'gt_pk_metadata': view_def.get('gt_pk_metadata') or [],
                'exported_workspace': ld.get('workspace_name') or '',
                'exported_datastore': ld.get('datastore_name') or '',
                'is_foreign_source': is_foreign,
                'connection_key': ck,
                'connection_label': ld.get('datastore_connection_label') or ck,
                'has_view_sql': True,
            }
            if is_foreign:
                foreign_layers.append(row)
                eid = row.get('export_id')
                if eid:
                    seen_foreign_export_ids.add(eid)
                if ck not in foreign_map:
                    foreign_map[ck] = {
                        'connection_key': ck,
                        'connection_label': ld.get('datastore_connection_label') or ck,
                        'layer_count': 0,
                        'sample_layers': [],
                        'has_view_sql': True,
                    }
                foreign_map[ck]['has_view_sql'] = True
                foreign_map[ck]['layer_count'] += 1
                samples = foreign_map[ck]['sample_layers']
                layer_label = ld.get('title') or ld.get('name')
                if layer_label and layer_label not in samples and len(samples) < 8:
                    samples.append(layer_label)
            else:
                view_sql_layers.append(row)

    # Definition-only foreign layers as individual rows (same table as foreign views).
    for fl in _collect_foreign_definition_layers(snapshot):
        eid = fl.get('export_id')
        if eid and eid in seen_foreign_export_ids:
            continue
        foreign_layers.append({
            'export_id': eid,
            'name': fl.get('name') or '',
            'title': fl.get('title') or fl.get('name') or '',
            'view_name': '',
            'schema': '',
            'sql': '',
            'gt_pk_metadata': [],
            'exported_workspace': '',
            'exported_datastore': '',
            'is_foreign_source': True,
            'connection_key': fl.get('connection_key') or 'local_cartodb',
            'connection_label': fl.get('connection_label') or fl.get('connection_key') or '',
            'has_view_sql': False,
        })

    # Model layers: local PostGIS in schema public (platform / plugin tables).
    model_public_layers = []
    for group in snapshot.get('layer_groups', []):
        for ly in group.get('layers', []):
            ld = ly.get('layer') or {}
            if ly.get('layer_type') != 'v_PostGIS' or ld.get('external'):
                continue
            if ld.get('datastore_is_foreign'):
                continue
            is_model = bool(ld.get('is_model_public_layer'))
            schema = (ld.get('schema_name') or '').strip() or 'public'
            if not is_model and schema != 'public':
                continue
            if not is_model and schema == 'public':
                # Packages exported before the flag: treat local public as model.
                is_model = True
            if not is_model:
                continue
            if _is_view_sql_layer_entry(ly):
                continue
            table_name = (ld.get('source_name') or ld.get('name') or '').strip()
            model_public_layers.append({
                'export_id': ly.get('export_id') or '',
                'name': ld.get('name') or '',
                'title': ld.get('title') or ld.get('name') or '',
                'table_name': table_name,
                'schema': 'public',
                'has_gpkg': bool(ly.get('vector_gpkg')),
                'vector_data_mode': ly.get('vector_data_mode') or '',
            })

    foreign_definition_layers = _collect_foreign_definition_layers(snapshot)
    primary_workspace = default_ws
    pdata = snapshot.get('project') or {}
    all_gpkg_targets = list(gpkg_groups.values())
    gpkg_local_targets = [g for g in all_gpkg_targets if not g.get('is_foreign_source')]
    gpkg_foreign_targets = [g for g in all_gpkg_targets if g.get('is_foreign_source')]
    return {
        'package_roles': collect_snapshot_roles(snapshot),
        'primary_workspace': primary_workspace,
        'exported_project_name': pdata.get('name'),
        'exported_project_title': pdata.get('title'),
        'definition_only_layers': n_def,
        'embedded_vector_layers': n_embedded,
        'gpkg_connection_targets': all_gpkg_targets,
        'gpkg_local_targets': gpkg_local_targets,
        'gpkg_foreign_targets': gpkg_foreign_targets,
        'gpkg_layers': gpkg_layers,
        'foreign_connections': list(foreign_map.values()),
        'foreign_definition_layers': foreign_definition_layers,
        'foreign_layers': foreign_layers,
        'raster_layers': raster_layers,
        'external_layers': external_layers,
        'view_sql_layers': view_sql_layers,
        'wms_cascading_layers': wms_cascading_layers,
        'model_public_layers': model_public_layers,
    }


def _package_has_permissions(snapshot):
    if snapshot.get('project_roles'):
        return True
    for group in snapshot.get('layer_groups', []):
        for ly in group.get('layers', []):
            perms = ly.get('permissions') or {}
            if perms.get('read_roles') or perms.get('write_roles') or perms.get('manage_roles'):
                return True
    return False


def _get_or_create_workspace(server_id, ws_name, username):
    if not ws_name or not re.match(r'^[a-zA-Z0-9_\-]+$', ws_name):
        raise ValueError(_('Invalid workspace name in package: "%s"') % ws_name)
    server = Server.objects.get(id=int(server_id))
    existing = Workspace.objects.filter(name=ws_name).first()
    if existing:
        if existing.server_id != int(server_id):
            raise ValueError(
                _(
                    'Workspace "%(n)s" already exists on another GeoServer instance. '
                    'Use a different server or remove/rename that workspace.'
                )
                % {'n': ws_name}
            )
        return existing, False
    if server.frontend_url.endswith('/'):
        uri = server.frontend_url + ws_name
    else:
        uri = server.frontend_url + '/' + ws_name
    values = {
        'name': ws_name,
        'server': server,
        'description': ws_name + ' ws',
        'uri': uri,
        'wms_endpoint': server.getWmsEndpoint(ws_name),
        'wfs_endpoint': server.getWfsEndpoint(ws_name),
        'wcs_endpoint': server.getWcsEndpoint(ws_name),
        'wmts_endpoint': server.getWmtsEndpoint(ws_name),
        'cache_endpoint': server.getCacheEndpoint(ws_name),
    }
    ws = services_utils.create_workspace(server.id, ws_name, uri, values, username)
    if not ws:
        raise RuntimeError(_('Could not create GeoServer workspace "%s"') % ws_name)
    record('workspace', id=ws.id)
    return ws, True


def _connection_params_json(connection, schema):
    conn_params = dict(connection.get_connection_params())
    conn_params['schema'] = schema
    conn_params.update(connection.get_extra_params())
    return json.dumps(conn_params)


def _datastore_uses_connection(datastore, connection):
    """True when the datastore points at the same PostGIS as the wizard-selected Connection."""
    if not datastore or not connection:
        return False
    if datastore.is_using_connection() and datastore.connection_id:
        return int(datastore.connection_id) == int(connection.id)
    fp_ds = _params_fingerprint(datastore.get_connection_params_dict())
    fp_cn = _params_fingerprint(connection.get_connection_params())
    return bool(fp_ds and fp_cn and fp_ds == fp_cn)


def _get_or_create_connection_datastore(username, ws_obj, ds_name, connection, schema, report):
    existing = Datastore.objects.filter(
        workspace=ws_obj,
        name=ds_name,
        connection=connection,
    ).select_related('connection').first()
    if existing and _datastore_uses_connection(existing, connection):
        _check_can_use_existing_datastore(username, existing)
        report.append({
            'datastore_reused': {
                'workspace': ws_obj.name,
                'datastore': ds_name,
                'connection': connection.name,
            },
        })
        return existing, False

    other = Datastore.objects.filter(workspace=ws_obj, name=ds_name).select_related('connection').first()
    if other and not _datastore_uses_connection(other, connection):
        raise RuntimeError(
            _(
                'Datastore "%(ds)s" in workspace "%(ws)s" is already registered with '
                'another database connection ("%(other)s"). Select that connection in '
                'the wizard, or skip this layer.'
            )
            % {
                'ds': ds_name,
                'ws': ws_obj.name,
                'other': getattr(other.connection, 'name', other.name),
            }
        )
    try:
        connection.create_schema_if_not_exists(schema)
    except Exception as ex:
        LOG.warning('create_schema_if_not_exists failed: %s', ex, exc_info=True)
    params_json = _connection_params_json(connection, schema)
    ds = services_utils.add_datastore(
        ws_obj,
        'v_PostGIS',
        ds_name,
        _('Imported from package (%(schema)s)') % {'schema': schema},
        params_json,
        username,
        connection=connection,
        schema=schema,
    )
    if ds:
        record('datastore', id=ds.id)
        if not ds.connection_id:
            ds.connection = connection
            ds.schema = schema
            ds.legacy_mode = False
            ds.save()
        report.append({
            'datastore_created': {
                'workspace': ws_obj.name,
                'datastore': ds_name,
                'connection': connection.name,
                'schema': schema,
            },
        })
        return ds, True

    gs = geographic_servers.get_instance().get_server_by_id(ws_obj.server_id)
    if gs.datastore_exists(ws_obj.name, ds_name):
        raise RuntimeError(
            _(
                'GeoServer store "%(ws)s:%(ds)s" already exists but is tied to another '
                'database connection. Select the matching connection or skip this layer.'
            )
            % {'ws': ws_obj.name, 'ds': ds_name}
        )

    raise RuntimeError(
        _('Could not create datastore "%(ds)s" for connection "%(conn)s"')
        % {'ds': ds_name, 'conn': connection.name}
    )


def _parse_gpkg_connection_targets(wizard, layout, server_id, skipped_layer_ids=None):
    """Resolve GPKG load targets: local = exported ws/ds; foreign = existing datastore.

    Connections whose layers are all skipped in the wizard are ignored — no
    datastore selection is required for them.
    """
    skipped_layer_ids = set(skipped_layer_ids or [])
    skipped_cks = set(wizard.get('skip_gpkg_connection_keys') or [])
    foreign_ds = dict(wizard.get('gpkg_foreign_datastores') or {})
    for key, val in wizard.items():
        if not val or not key.startswith('gpkg_datastore_'):
            continue
        ck = key[len('gpkg_datastore_'):]
        try:
            foreign_ds[ck] = int(val)
        except (TypeError, ValueError):
            pass

    def _connection_fully_skipped(ck):
        if ck in skipped_cks:
            return True
        if not skipped_layer_ids:
            return False
        layers_for_ck = [
            ly for ly in (layout.get('gpkg_layers') or [])
            if ly.get('connection_key') == ck
        ]
        if not layers_for_ck:
            return False
        return all((ly.get('export_id') or '') in skipped_layer_ids for ly in layers_for_ck)

    out = {}
    for row in layout.get('gpkg_connection_targets') or []:
        ck = row.get('connection_key')
        if not ck:
            continue
        if _connection_fully_skipped(ck):
            continue
        if row.get('is_foreign_source'):
            ds_id = foreign_ds.get(ck)
            if not ds_id:
                raise ValueError(
                    _('Select a datastore for GPKG import (%(label)s)')
                    % {'label': row.get('connection_label') or ck}
                )
            ds = Datastore.objects.select_related('workspace', 'connection').get(pk=int(ds_id))
            if ds.workspace.server_id != int(server_id):
                raise ValueError(
                    _('Datastore "%(ds)s" is not on the selected server')
                    % {'ds': ds.name}
                )
            if is_foreign_postgis_datastore(ds):
                raise ValueError(
                    _('Datastore "%(ds)s" uses a foreign database. '
                      'Choose a local CartoDB datastore for GPKG import.')
                    % {'ds': ds.name}
                )
            out[ck] = {
                'workspace': ds.workspace.name,
                'datastore': ds.name,
                'datastore_id': ds.id,
            }
        else:
            ws = (row.get('exported_workspace') or '').strip()
            ds = (row.get('exported_datastore') or '').strip()
            if not ws or not ds:
                raise ValueError(
                    _('Missing workspace or datastore for local GPKG import (%(label)s)')
                    % {'label': row.get('connection_label') or ck}
                )
            if not re.match(r'^[a-zA-Z0-9_\-]+$', ws) or not re.match(r'^[a-zA-Z0-9_\-]+$', ds):
                raise ValueError(
                    _('Invalid workspace or datastore name for connection "%(label)s"')
                    % {'label': row.get('connection_label') or ck}
                )
            out[ck] = {'workspace': ws, 'datastore': ds}
    return out


def _build_datastore_map_from_gpkg_targets(server_id, username, gpkg_targets, report):
    """Create/reuse local CartoDB datastores from wizard GPKG target choices."""
    ws_objs = {}
    datastore_map = {}
    workspaces_created = []
    for ck, tgt in sorted(gpkg_targets.items()):
        if tgt.get('datastore_id'):
            ds = Datastore.objects.select_related('workspace').get(pk=int(tgt['datastore_id']))
            key = (ds.workspace.name, ds.name)
            if key not in datastore_map:
                datastore_map[key] = ds
                ws_objs[ds.workspace.name] = ds.workspace
                report.append({
                    'datastore_reused': {
                        'workspace': ds.workspace.name,
                        'datastore': ds.name,
                        'connection_key': ck,
                    },
                })
            continue
        wsn = tgt['workspace']
        dsn = tgt['datastore']
        if wsn not in ws_objs:
            ws, created = _get_or_create_workspace(server_id, wsn, username)
            ws_objs[wsn] = ws
            if created:
                report.append({'workspace_created': wsn})
                workspaces_created.append(ws)
        wk = ws_objs[wsn]
        key = (wsn, dsn)
        if key not in datastore_map:
            ds, _ds_created = _get_or_create_datastore(username, wk, dsn, report)
            datastore_map[key] = ds
    return datastore_map, ws_objs, workspaces_created


def _datastore_by_id(ds_id):
    """Return a Datastore instance by primary key, or None."""
    try:
        return Datastore.objects.select_related('workspace').get(pk=int(ds_id))
    except Exception:
        return None


def _embedded_target_datastore(ld, default_ws, gpkg_targets, datastore_map):
    """Resolve the target Datastore for an embedded (GPKG) vector layer.

    Foreign-source layers share one wizard choice per connection_key (gpkg_targets).
    Local layers must use *this layer's* exported workspace/datastore: several local
    layers can share connection_key ``local_cartodb`` while targeting different
    workspaces (e.g. ws_emergencias vs ws_admin_guat). Looking up only by
    connection_key would send every local layer to the first group's target.
    """
    ck = ld.get('datastore_connection_key') or 'local_cartodb'
    is_foreign = ck != 'local_cartodb' or bool(ld.get('datastore_is_foreign'))
    if is_foreign:
        tgt = gpkg_targets.get(ck)
        if not tgt:
            wk, dk = _normalized_ws_ds_for_vector_layer(ld, default_ws)
            tgt = {'workspace': wk, 'datastore': dk}
    else:
        wk, dk = _normalized_ws_ds_for_vector_layer(ld, default_ws)
        tgt = {'workspace': wk, 'datastore': dk}
    ds = datastore_map.get((tgt['workspace'], tgt['datastore']))
    if not ds:
        raise RuntimeError(
            _('Missing datastore for GPKG target workspace "%(w)s" / datastore "%(d)s"')
            % {'w': tgt['workspace'], 'd': tgt['datastore']}
        )
    return ds


def _ensure_local_gpkg_layer_datastores(
    server_id, username, layout, datastore_map, ws_objs, report, skipped_export_ids=None,
):
    """Create/reuse every distinct local GPKG layer workspace/datastore.

    ``gpkg_connection_targets`` keeps a single (ws, ds) per connection_key, so
    additional local targets that only appear on individual ``gpkg_layers`` rows
    would otherwise be missing from ``datastore_map``.
    """
    skipped = set(skipped_export_ids or [])
    workspaces_created = []
    for ly in layout.get('gpkg_layers') or []:
        if ly.get('is_foreign_source'):
            continue
        eid = ly.get('export_id') or ''
        if eid and eid in skipped:
            continue
        wsn = (ly.get('exported_workspace') or '').strip()
        dsn = (ly.get('exported_datastore') or '').strip()
        if not wsn or not dsn:
            continue
        if not re.match(r'^[a-zA-Z0-9_\-]+$', wsn) or not re.match(r'^[a-zA-Z0-9_\-]+$', dsn):
            raise ValueError(
                _('Invalid workspace or datastore name for layer "%(layer)s"')
                % {'layer': ly.get('title') or ly.get('name') or eid or wsn}
            )
        if wsn not in ws_objs:
            ws, created = _get_or_create_workspace(server_id, wsn, username)
            ws_objs[wsn] = ws
            if created:
                report.append({'workspace_created': wsn})
                workspaces_created.append(ws)
        key = (wsn, dsn)
        if key not in datastore_map:
            ds, _ds_created = _get_or_create_datastore(username, ws_objs[wsn], dsn, report)
            datastore_map[key] = ds
    return workspaces_created


def _check_can_use_existing_datastore(username, datastore):
    """Un almacén que ya existe solo se reutiliza si quien importa puede usarlo."""
    if not services_utils.can_use_datastore(username, datastore):
        raise PermissionError(
            _(
                'You are not allowed to use the existing datastore "%(ws)s / %(ds)s". '
                'Choose another target datastore in the wizard.'
            )
            % {'ws': datastore.workspace.name, 'ds': datastore.name}
        )


def _get_or_create_datastore(username, ws_obj, ds_name, report):
    existing = Datastore.objects.filter(workspace=ws_obj, name=ds_name).first()
    if existing:
        _check_can_use_existing_datastore(username, existing)
        report.append({'datastore_reused': {'workspace': ws_obj.name, 'datastore': ds_name}})
        return existing, False
    ds = services_utils.create_datastore(username, ds_name, ws_obj)
    if not ds:
        raise RuntimeError(_('Could not create datastore "%s" in workspace "%s"') % (ds_name, ws_obj.name))
    record('datastore', id=ds.id)
    report.append({'datastore_created': {'workspace': ws_obj.name, 'datastore': ds_name}})
    return ds, True


def _unique_project_name(base):
    base = (base or 'project').strip() or 'project'
    base = base[:100]
    if not Project.objects.filter(name=base).exists():
        return base
    n = 2
    while n < 100000:
        suffix = '_%d' % n
        head = base[: 100 - len(suffix)] if len(base) + len(suffix) > 100 else base
        candidate = head + suffix
        if not Project.objects.filter(name=candidate).exists():
            return candidate
        n += 1
    raise RuntimeError(_('Could not allocate a unique project name from "%s"') % base)


def _sanitize_snapshot_html(snapshot):
    """Quita scripts y manejadores on* del HTML de información detallada de las capas.

    Devuelve los nombres de las capas cuyo HTML se ha modificado.
    """
    changed = []
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            ld = entry.get('layer') or {}
            html = ld.get('detailed_info_html')
            if not html:
                continue
            clean, was_changed = sanitize_detailed_info_html(html)
            if was_changed:
                ld['detailed_info_html'] = clean
                changed.append(ld.get('name') or entry.get('export_id'))
    return changed


def _normalize_snapshot_detailed_info(snapshot):
    """Valida la ficha guiada de información detallada de cada capa (descarta lo desconocido)."""
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            ld = entry.get('layer') or {}
            if 'detailed_info' in ld:
                data = detailed_info_utils.normalize(ld.get('detailed_info'))
                ld['detailed_info'] = detailed_info_utils.to_json(data) if data else None


def preflight_job(job: ProjectPackageImportJob):
    report = []
    if not job.zip_path or not os.path.isfile(job.zip_path):
        return {'ok': False, 'errors': ['zip_missing'], 'report': report}
    try:
        manifest = read_manifest_from_zip(job.zip_path)
    except Exception as ex:
        return {'ok': False, 'errors': ['invalid_zip:%s' % ex], 'report': report}
    ver = manifest.get('package_format_version')
    if not is_compatible_version(ver):
        return {'ok': False, 'errors': ['unsupported_version:%s' % ver], 'report': report}
    extract_dir = job.extract_dir
    if not extract_dir:
        # Carpeta privada compartida (MEDIA_ROOT/restricted): en k8s la tarea de
        # Celery puede correr en otro pod, donde /tmp no es el mismo.
        from gvsigol_core.project_package.safety import private_storage_dir

        extract_dir = private_storage_dir('work', str(job.id))
        try:
            extract_zip_to(job.zip_path, extract_dir)
        except PackageSecurityError as ex:
            shutil.rmtree(extract_dir, ignore_errors=True)
            return {'ok': False, 'errors': ['unsafe_package:%s' % ex], 'report': report}
        except Exception as ex:
            shutil.rmtree(extract_dir, ignore_errors=True)
            return {'ok': False, 'errors': ['invalid_zip:%s' % ex], 'report': report}
        job.extract_dir = extract_dir
    try:
        man2 = read_manifest_from_extracted(extract_dir)
    except Exception as ex:
        return {'ok': False, 'errors': ['manifest_read:%s' % ex], 'report': report}
    errs = verify_manifest_against_dir(man2, extract_dir)
    if errs:
        return {'ok': False, 'errors': errs, 'report': report}
    pj_path = os.path.join(extract_dir, PROJECT_JSON.replace('/', os.sep))
    try:
        with open(pj_path, 'r', encoding='utf-8') as f:
            snapshot = json.load(f)
    except Exception as ex:
        return {'ok': False, 'errors': ['project_json_read:%s' % ex], 'report': report}
    path_errs = validate_snapshot_paths(snapshot)
    if path_errs:
        return {'ok': False, 'errors': ['unsafe_package:%s' % e for e in path_errs], 'report': report}
    n_vec = sum(
        1
        for g in snapshot.get('layer_groups', [])
        for ly in g.get('layers', [])
        if ly.get('layer_type') == 'v_PostGIS' and ly.get('vector_gpkg')
    )
    n_ras = sum(
        1
        for g in snapshot.get('layer_groups', [])
        for ly in g.get('layers', [])
        if (ly.get('layer_type') or '').startswith('c_') and ly.get('raster_bundle')
    )
    report.append({'vectors_to_load': n_vec, 'raster_bundles': n_ras})
    layout = extract_snapshot_layout(snapshot)
    report.append({'package_layout': layout})
    if not is_gdal_available():
        report.append({
            'warning': _(
                'GDAL (pygdaltools) is not available on this server; '
                'vector GeoPackage import/export will fail.'
            ),
        })
    _missing = plugin_hooks.missing_plugins(man2)
    if _missing:
        report.append({
            'warning': _(
                'The package has data of plugins that are not installed on this server; '
                'it will not be imported and their own layers will be skipped: %(plugins)s'
            ) % {'plugins': ', '.join(label for _key, label in _missing)},
        })
    job.manifest_json = man2
    job.status = ProjectPackageImportJob.ST_PREFLIGHT_OK
    job.report_json = report
    job.save()
    return {'ok': True, 'errors': [], 'report': report, 'snapshot_summary': {'vectors': n_vec, 'rasters': n_ras}, 'package_layout': layout}


def _find_existing_layer_group(server_id, lg_src):
    """Reuse an already published layer group on this GeoServer (same-server copy)."""
    # Solo por nombre exacto: el título no identifica un grupo (otro proyecto
    # puede tener un grupo con el mismo título y otras capas).
    name = (lg_src.get('name') or '').strip()
    if name:
        return LayerGroup.objects.filter(server_id=server_id, name=name).first()
    return None
    return None


def _layer_belongs_to_group(lyr, layer_group):
    if layer_group is None or lyr is None:
        return True
    return lyr.layer_group_id == layer_group.id


def _delete_unused_empty_layer_group(layer_group_obj):
    """
    Safe delete placeholder LayerGroup created for import when no Layers and no PLGs remain.
    """
    if layer_group_obj is None:
        return False
    if Layer.objects.filter(layer_group_id=layer_group_obj.id).exists():
        return False
    if ProjectLayerGroup.objects.filter(layer_group_id=layer_group_obj.id).exists():
        return False
    gid = layer_group_obj.id
    layer_group_obj.delete()
    LOG.info(
        'Removed empty unused layer group %s left over after attaching shared definitions',
        gid,
    )
    return True


def _imported_group_selectable(plg_cfg, project_selectable_groups, baselayer_group):
    """Paquetes antiguos solo traen el flag del proyecto: se aplica a cada grupo que no es base."""
    if baselayer_group:
        return False
    if isinstance(plg_cfg, dict) and 'selectable' in plg_cfg:
        return bool(plg_cfg.get('selectable'))
    return bool(project_selectable_groups)


def _finalize_definition_foreign_layer_groups(
    project,
    plg_obj,
    placeholder_lg,
    plg_cfg,
    group_reuse_state,
    report,
):
    """
    When reusable PostGIS definitions already live on another LayerGroup, never move those
    Layers. Link this project to that group (reuse PLG or add PLG rows) instead.
    If the linked group exposes more Layers than matched from the package subset, emit a warning.
    """
    if not group_reuse_state:
        return
    foreign_map = group_reuse_state.get('foreign_definition_layers') or {}
    if not foreign_map:
        return
    reuse_pairs = sorted(foreign_map.items(), key=lambda kv: kv[0])
    placeholder_layer_cnt = Layer.objects.filter(layer_group_id=placeholder_lg.id).count()
    placeholder_empty = placeholder_layer_cnt == 0

    for idx, (shared_lg_id, pkg_layer_ids) in enumerate(reuse_pairs):
        try:
            shared_lg = LayerGroup.objects.get(pk=shared_lg_id)
        except LayerGroup.DoesNotExist:
            continue

        pkg_ids = set(pkg_layer_ids or [])
        extra_qs = Layer.objects.filter(layer_group=shared_lg).exclude(pk__in=list(pkg_ids))
        if extra_qs.exists():
            n_extra = extra_qs.count()
            labels = []
            for lyr in extra_qs.only('title', 'name')[:40]:
                label = (lyr.title or '').strip()
                nm = lyr.name or ''
                labels.append('%s [%s]' % (label, nm) if label else nm)
            txt = ', '.join(labels)
            if n_extra > 40:
                txt += _(' (+%d more)') % (n_extra - 40,)
            report.append({
                'warning': _(
                    'The reused layer group "%(lg)s" was linked to this project. '
                    'It also contains %(n)d layer(s) that were not part of this '
                    'package TOC block\'s reused definitions — they remain visible '
                    'because they share the server layer group: %(layers)s.'
                ) % {'lg': shared_lg.name, 'n': n_extra, 'layers': txt},
            })

        has_other_plg = ProjectLayerGroup.objects.filter(
            project_id=project.id,
            layer_group_id=shared_lg.id,
        ).exclude(pk=plg_obj.pk).exists()

        if idx == 0 and placeholder_empty:
            if has_other_plg:
                plg_obj.delete()
                _delete_unused_empty_layer_group(placeholder_lg)
                report.append({
                    'warning': _(
                        'This project already uses layer group "%(lg)s"; an extra empty TOC row '
                        'from this package block was removed.'
                    ) % {'lg': shared_lg.name},
                })
            else:
                plg_obj.layer_group = shared_lg
                plg_obj.save(update_fields=['layer_group'])
                _delete_unused_empty_layer_group(placeholder_lg)
            continue

        linked_now = ProjectLayerGroup.objects.filter(
            project_id=project.id,
            layer_group_id=shared_lg.id,
        ).exists()
        if linked_now:
            continue
        ProjectLayerGroup.objects.create(
            project=project,
            layer_group=shared_lg,
            multiselect=plg_cfg.get('multiselect', True),
            baselayer_group=False,
            selectable=_imported_group_selectable(plg_cfg, project.selectable_groups, False),
            default_baselayer=None,
        )
        if idx == 0:
            note = _(
                'Linked existing group "%(lg)s": reused definition layers already live there, '
                'while other layers in this package block stay in the newly created group.'
            ) % {'lg': shared_lg.name}
        else:
            note = _('Additional reused LayerGroup from this package block.')
        report.append({
            'definition_shared_layer_group_added': {
                'layer_group': shared_lg.name,
                'note': note,
            },
        })


def _wizard_connection_for_datastore(target_datastore):
    """Connection object for the wizard-selected PostGIS target."""
    if not target_datastore:
        return None
    if target_datastore.is_using_connection() and target_datastore.connection_id:
        if target_datastore.connection:
            return target_datastore.connection
        return Connection.objects.filter(pk=target_datastore.connection_id).first()
    return None


def _external_layer_signature(layer_entry):
    """Stable tuple for comparing external (WMS, etc.) layer definitions."""
    ld = layer_entry.get('layer') or {}
    return (
        ld.get('type') or 'e_WMS',
        (ld.get('external_params') or '') or '',
    )


def _basemap_external_only_signature(layers_flat):
    """
    If every layer is external, return a tuple signature of the whole group (order-normalized).
    Used to collapse duplicate identical basemap stacks to one LayerGroup during import.
    """
    sigs = []
    for layer_entry in layers_flat or []:
        ld = layer_entry.get('layer') or {}
        if not ld.get('external'):
            return None
        sigs.append(_external_layer_signature(layer_entry))
    if not sigs:
        return None
    return tuple(sorted(sigs, key=lambda t: (t[0], t[1])))


def _find_matching_external_in_layer_group(layer_group, layer_entry):
    """Find an external layer already published in this LayerGroup with the same endpoint params."""
    ld = layer_entry.get('layer') or {}
    return Layer.objects.filter(
        layer_group_id=layer_group.id,
        external=True,
        type=ld.get('type') or 'e_WMS',
        external_params=ld.get('external_params'),
    ).first()


def _find_reusable_definition_layer(layer_entry, target_datastore, layer_group):
    """
    Reuse a published layer only when it is on the target datastore (wizard connection).
    Never reuse by name/source_layer_id from another connection or datastore.
    The caller (_import_postgis_definition_layer) attaches the row to ``layer_group`` if needed.
    """
    del layer_group  # FK fix-up happens after lookup
    ld = layer_entry.get('layer') or {}
    table_name = (ld.get('source_name') or ld.get('name') or '').strip()
    layer_name = (ld.get('name') or table_name).strip()
    if not layer_name or not target_datastore:
        return None

    wizard_conn = _wizard_connection_for_datastore(target_datastore)

    def _layer_on_target_datastore(lyr):
        if not lyr or lyr.datastore_id != target_datastore.id:
            return False
        if wizard_conn:
            return _datastore_uses_connection(lyr.datastore, wizard_conn)
        return True

    lyr = (
        Layer.objects.filter(
            datastore_id=target_datastore.id,
            type='v_PostGIS',
            external=False,
        )
        .filter(Q(name=layer_name) | Q(source_name=table_name))
        .select_related('datastore__connection', 'layer_group')
        .first()
    )
    if lyr and _layer_on_target_datastore(lyr):
        return lyr
    # No se busca por source_layer_id: es un id del servidor de origen y en el
    # destino puede ser cualquier otra capa del mismo almacén.
    return None


def _is_definition_only_layer_entry(layer_entry):
    if layer_entry.get('vector_gpkg'):
        return False
    if _is_view_sql_layer_entry(layer_entry):
        return False
    vmode = layer_entry.get('vector_data_mode')
    if vmode == 'definition_only':
        return True
    if vmode == 'embedded':
        return False
    ld = layer_entry.get('layer') or {}
    if layer_entry.get('layer_type') != 'v_PostGIS' or ld.get('external'):
        return False
    return bool(ld.get('datastore_is_foreign'))


def _existing_group_matches_package(layer_group, layers_flat):
    """True si el grupo del destino tiene exactamente las mismas capas externas del paquete."""
    existing = list(Layer.objects.filter(layer_group_id=layer_group.id))
    if any(not lyr.external for lyr in existing):
        return False
    existing_sig = sorted(
        (lyr.type or 'e_WMS', lyr.external_params or '') for lyr in existing
    )
    package_sig = sorted(_external_layer_signature(le) for le in layers_flat or [])
    return existing_sig == package_sig


def _group_allows_layer_group_reuse(group):
    """
    Do not reuse LayerGroups that contain vector layers to import: avoids attaching
    layers published on another database connection to the new project.
    """
    for layer_entry in group.get('layers', []):
        ld = layer_entry.get('layer') or {}
        if ld.get('external'):
            continue
        lt = layer_entry.get('layer_type')
        if lt == 'v_PostGIS' or layer_entry.get('vector_gpkg'):
            return False
        if lt and lt.startswith('c_'):
            return False
    return bool((group.get('layer_group') or {}).get('name'))


def _autofill_foreign_connection_map(snapshot, foreign_connection_map, same_server=False):
    """Map foreign connection keys from source layers when copying on the same server.

    Solo si el paquete viene de este mismo servidor (same_server) y la capa con
    source_layer_id conserva el nombre y la clave de conexión exportados. Entre
    servidores distintos los ids no significan nada: la conexión se elige en el
    asistente.
    """
    from gvsigol_core.project_package.connection_utils import datastore_connection_key

    foreign_connection_map = dict(foreign_connection_map or {})
    if not same_server:
        return foreign_connection_map
    for group in snapshot.get('layer_groups', []):
        for layer_entry in group.get('layers', []):
            ld = layer_entry.get('layer') or {}
            ck = ld.get('datastore_connection_key') or 'local_cartodb'
            if ck == 'local_cartodb' or ck in foreign_connection_map:
                continue
            src_id = layer_entry.get('source_layer_id')
            if src_id is None:
                continue
            try:
                src_id = int(src_id)
            except (TypeError, ValueError):
                continue
            lyr = Layer.objects.filter(id=src_id).select_related('datastore__connection').first()
            if not lyr or not lyr.datastore or lyr.name != ld.get('name'):
                continue
            if datastore_connection_key(lyr.datastore) != ck:
                continue
            if lyr.datastore.is_using_connection() and lyr.datastore.connection_id:
                foreign_connection_map[ck] = lyr.datastore.connection_id
    return foreign_connection_map


def _unique_layer_group_name(server_id, workspace_name, desired_base):
    new_name = workspace_name + '_' + desired_base
    i = 1
    salt = ''
    while LayerGroup.objects.filter(name=new_name, server_id=server_id).exists():
        new_name = new_name + '_' + str(i) + salt
        i += 1
        if (i % 1000) == 0:
            salt = '_' + get_random_string(3)
    return new_name


def _unique_layer_name(datastore, base):
    name = base
    i = 1
    salt = ''
    while Layer.objects.filter(name=name, datastore=datastore).exists():
        name = base + '_' + str(i) + salt
        i += 1
        if (i % 1000) == 0:
            salt = '_' + get_random_string(3)
    return name


def _sanitize_pg_table_base(base):
    name = re.sub(r'[^a-zA-Z0-9_]', '_', str(base or 'layer'))
    if not name:
        name = 'layer'
    if name[0].isdigit():
        name = 'p_' + name
    return name[:62]


def _postgis_table_taken(intro, schema, name):
    if intro.object_exists(schema, name):
        return True
    low = name.lower()
    if low != name and intro.object_exists(schema, low):
        return True
    return False


def _unique_gpkg_table_name(target_datastore, schema, base, report):
    """Return a table name that is free both in PostgreSQL and in the gvSIG Layer
    registry for the given datastore.  Appends _1, _2, … until a free slot is
    found.  Never overwrites existing data.
    """
    intro, _db_params = target_datastore.get_db_connection()
    try:
        name = _sanitize_pg_table_base(base)
        candidate = name
        i = 1
        salt = ''
        while True:
            taken_pg = _postgis_table_taken(intro, schema, candidate)
            taken_layer = Layer.objects.filter(name=candidate, datastore=target_datastore).exists()
            low = candidate.lower()
            if low != candidate:
                taken_layer = taken_layer or Layer.objects.filter(
                    name=low, datastore=target_datastore
                ).exists()
            if not taken_pg and not taken_layer:
                break
            candidate = name + '_' + str(i) + salt
            i += 1
            if i % 1000 == 0:
                salt = '_' + get_random_string(3)
        if candidate != name:
            report.append({
                'warning': _(
                    'Layer "%(wanted)s" already exists in datastore "%(ds)s"; '
                    'loading as "%(actual)s".'
                ) % {
                    'wanted': name,
                    'ds': target_datastore.name,
                    'actual': candidate,
                },
            })
        return candidate
    finally:
        intro.close()


def _packaged_postgis_schema(ld):
    """Schema from package metadata; ignore when it equals the datastore label (common export mistake)."""
    packaged = (ld.get('schema_name') or '').strip()
    ds_name = (ld.get('datastore_name') or '').strip()
    if packaged and ds_name and packaged.lower() == ds_name.lower():
        return ''
    return packaged


def _connection_default_schema(connection):
    params = connection.get_connection_params() if connection else {}
    return (params.get('schema') or 'public').strip() or 'public'


def _datastore_postgis_schema(target_datastore, ld=None):
    """Real PostGIS schema for a datastore (never the GeoServer datastore display name)."""
    ld = ld or {}
    packaged = _packaged_postgis_schema(ld)
    if packaged:
        return packaged
    if target_datastore.is_using_connection() and target_datastore.schema:
        return target_datastore.schema.strip()
    params = target_datastore.get_connection_params_dict()
    sch = (params.get('schema') or '').strip()
    if sch:
        return sch
    gs = (target_datastore.get_schema_name() or '').strip()
    ds_name = (target_datastore.name or '').strip()
    if gs and (not ds_name or gs.lower() != ds_name.lower()):
        return gs
    return gs or 'public'


def _gpkg_load_schema(target_datastore, ld=None, use_ds_schema=False):
    """PostGIS schema for ogr2ogr GPKG load: always the target datastore's schema.

    Antes se usaba el esquema del origen (schema_name del paquete) aunque el
    almacén del destino apuntara a otro: la tabla acababa en un esquema que
    GeoServer no ve desde ese almacén, o en el de otra persona. Solo si no se
    puede saber el esquema del almacén se recurre al del paquete.
    (use_ds_schema se conserva por compatibilidad: ya es siempre así.)
    """
    if target_datastore.is_using_connection() and target_datastore.schema:
        schema = target_datastore.schema.strip()
    else:
        schema = (target_datastore.get_schema_name() or '').strip()
        if not schema or schema == 'public':
            schema = (target_datastore.name or '').strip()
    if not schema and ld:
        schema = (ld.get('schema_name') or '').strip()
    if not schema or not re.match(r'^[a-zA-Z0-9_]+$', schema):
        raise RuntimeError(
            _('Invalid or missing schema for datastore "%(ds)s"')
            % {'ds': target_datastore.name}
        )
    return schema


def _postgis_table_exists(target_datastore, schema, table_name):
    intro = None
    try:
        intro, _db_params = target_datastore.get_db_connection()
        return bool(intro and intro.object_exists(schema, table_name))
    except Exception as ex:
        LOG.warning(
            'Could not verify table %s.%s on datastore %s: %s',
            schema,
            table_name,
            target_datastore.name,
            ex,
            exc_info=True,
        )
        return False
    finally:
        if intro:
            intro.close()


def _ensure_cartodb_schema_exists(schema):
    """Create schema in GVSIGOL_USERS_CARTODB if missing (required before ogr2ogr -nln)."""
    if not services_utils.create_schema(schema):
        raise RuntimeError(_('Could not create PostGIS schema "%s"') % schema)


def _gpkg_source_layer_name(gpkg_path, layer_entry=None):
    """Layer name inside the GeoPackage (gdaltools source layer)."""
    layers = list_gpkg_layers(gpkg_path)
    if not layers:
        raise RuntimeError(
            _('Could not read layers inside GeoPackage "%(path)s".')
            % {'path': os.path.basename(gpkg_path)}
        )

    ld = (layer_entry or {}).get('layer') or {}
    hints = []
    for value in (
        (layer_entry or {}).get('gpkg_layer_name'),
        ld.get('gpkg_layer_name'),
        ld.get('source_name'),
        ld.get('name'),
    ):
        value = (value or '').strip()
        if value and value not in hints:
            hints.append(value)

    lower_map = {name.lower(): name for name in layers}
    for hint in hints:
        match = lower_map.get(hint.lower())
        if match:
            return match

    if len(layers) == 1:
        LOG.info(
            'GPKG "%s": using sole layer "%s" (manifest hints: %s)',
            os.path.basename(gpkg_path),
            layers[0],
            hints or ['—'],
        )
        return layers[0]

    raise RuntimeError(
        _('GeoPackage "%(path)s" contains layers %(layers)s; none match %(hints)s.')
        % {
            'path': os.path.basename(gpkg_path),
            'layers': ', '.join(layers),
            'hints': ', '.join(hints) or '—',
        }
    )


def _verify_gpkg_table_loaded(target_datastore, schema, table_name):
    """Confirm ogr2ogr created the table before publishing on GeoServer."""
    intro, _db_params = target_datastore.get_db_connection()
    try:
        if intro.object_exists(schema, table_name):
            return table_name
        lowered = table_name.lower()
        if lowered != table_name and intro.object_exists(schema, lowered):
            return lowered
        if intro.object_exists('public', table_name):
            raise RuntimeError(
                _('ogr2ogr created table "%(table)s" in schema "public" instead of "%(schema)s". '
                  'Check datastore connection parameters.')
                % {'schema': schema, 'table': table_name}
            )
        existing = intro.get_tables(schema) or []
        hint = ''
        if existing:
            hint = ' Tables in schema: %s.' % ', '.join(existing[:15])
        raise RuntimeError(
            _('ogr2ogr did not create table "%(schema)s"."%(table)s".%(hint)s '
              'Check server logs for ogr2ogr output.')
            % {'schema': schema, 'table': table_name, 'hint': hint}
        )
    finally:
        intro.close()


def _ensure_role_exists(role_name):
    """Create the Django Role object if it does not exist yet.

    Roles are plain text labels; creating the Django object makes it visible
    and assignable in the admin UI. GeoServer learns about roles implicitly
    through ACL rules, so no GeoServer call is needed here.
    System roles (admin, PUBLIC) are never created by import.
    """
    if not role_name:
        return
    system_roles = {auth_backend.get_admin_role(), 'ROLE_AUTHENTICATED', 'ROLE_ANONYMOUS', 'ROLE_NO_AUTH'}
    if role_name in system_roles:
        return
    _role, created = AuthRole.objects.get_or_create(name=role_name)
    if created:
        record('role', name=role_name)


def _apply_datastore_roles(datastore, layer_entry, import_permissions):
    """Import DatastoreRole rows for a datastore from the package entry."""
    if not import_permissions or datastore is None:
        return
    for dr in layer_entry.get('datastore_roles', []):
        role = dr.get('role')
        if role:
            _ensure_role_exists(role)
            # Paquetes antiguos solo traen el rol: valores por defecto del modelo.
            # Una fila existente no se cambia.
            defaults = {}
            for flag in ('can_use', 'can_manage'):
                if isinstance(dr.get(flag), bool):
                    defaults[flag] = dr[flag]
            DatastoreRole.objects.get_or_create(datastore=datastore, role=role, defaults=defaults)


def _publish_vector_layer_on_geoserver(
    server,
    target_datastore,
    gs_layer_name,
    table_name,
    title,
    is_queryable,
    extra_params,
    native_srs=None,
    schema=None,
):
    """
    Publish an existing PostGIS table on GeoServer with explicit attributes read from the DB.
    gs_layer_name must match Layer.name (WMS LAYERS=); table_name is the physical PostGIS table.
    """
    workspace = target_datastore.workspace
    if not schema:
        schema = _datastore_postgis_schema(target_datastore)
    include_pks = server.datastore_check_exposed_pks(target_datastore)
    conn = None
    try:
        conn, _db_params = target_datastore.get_db_connection()
        fields = server._featuretype_attributes(conn, schema, table_name, include_pk=include_pks)
    finally:
        if conn:
            conn.close()
    if not fields:
        raise RuntimeError(
            _('Could not read columns for table "%(schema)s"."%(table)s". '
              'Check that ogr2ogr loaded data into the datastore schema.')
            % {'schema': schema, 'table': table_name}
        )
    srs = native_srs or extra_params.get('srs')
    gs_extra = dict(extra_params)
    if table_name and table_name != gs_layer_name:
        gs_extra['nativeName'] = table_name
    if srs:
        gs_extra['srs'] = srs
        gs_extra['nativeBoundingBox'] = {
            'minx': 0,
            'maxx': 1,
            'miny': 0,
            'maxy': 1,
            'crs': srs,
        }
    if server.resource_exists(workspace.name, gs_layer_name):
        LOG.warning(
            'GeoServer layer "%s" already exists in workspace "%s"; skipping create_feature_type',
            gs_layer_name,
            workspace.name,
        )
    else:
        record('gs_resource', workspace=workspace.name, store=target_datastore.name, name=gs_layer_name)
        server.rest_catalog.create_feature_type(
            gs_layer_name,
            title or gs_layer_name,
            target_datastore.name,
            workspace.name,
            srs=srs,
            fields=fields,
            user=server.user,
            password=server.password,
            extraParams=gs_extra,
        )
    if target_datastore.type not in ('e_WMS', 'c_ImageMosaic'):
        server.setQueryable(
            workspace.name,
            target_datastore.name,
            target_datastore.type,
            gs_layer_name,
            is_queryable,
        )


def _reload_geoserver_vector_layer(server, layer):
    """Recalculate native/latlon bbox and refresh attributes after import."""
    try:
        server.reload_featuretype(
            layer,
            attributes=True,
            nativeBoundingBox=True,
            latLonBoundingBox=True,
        )
    except Exception as ex:
        LOG.warning(
            'Could not reload GeoServer feature type for layer %s: %s',
            layer.name,
            ex,
            exc_info=True,
        )


def _unpack_library_package(extract_dir, lib_name, report):
    """Valida y extrae symbology/library_packages/<lib>.zip.

    Devuelve (ruta_zip, {fichero_recurso: ruta_extraída}) o (None, {}) si el
    paquete no la trae o no es válida (se avisa y se sigue con los iconos sueltos).
    """
    zip_path = package_path(extract_dir, 'symbology/library_packages', lib_name + '.zip')
    if not os.path.isfile(zip_path):
        return None, {}
    from gvsigol_symbology.services_library import remove_accents

    try:
        unpack_dir = package_path(extract_dir, 'symbology/library_packages', '_unpacked', lib_name)
        safe_extract_zip(zip_path, unpack_dir)
    except Exception as exc:
        report.append({
            'symbol_library_package_invalid': {'library': lib_name, 'error': str(exc)[:300]},
            'warning': _(
                'The full symbol library "%(lib)s" in the package is not valid; '
                'only the icons used by the styles were imported.'
            ) % {'lib': lib_name},
        })
        return None, {}
    resources = {}
    res_dir = os.path.join(unpack_dir, 'resources')
    if os.path.isdir(res_dir):
        for fname in os.listdir(res_dir):
            full = os.path.join(res_dir, fname)
            if os.path.isfile(full):
                # upload_library guarda los recursos con remove_accents().
                resources[remove_accents(fname)] = full
    return zip_path, resources


def _create_full_library(lib_name, description, zip_path, dest_dir, report):
    """Crea la biblioteca con todos sus símbolos mediante upload_library.

    Lo creado queda en el registro de la importación. Si falla a medias se
    deshace en el momento y devuelve None (el llamador sigue con los iconos sueltos).
    """
    from gvsigol_core.project_package.ledger import delete_library_records
    from gvsigol_symbology.services_library import upload_library

    dir_existed = os.path.isdir(dest_dir)
    before = set(os.listdir(dest_dir)) if dir_existed else set()

    def _new_files():
        if not os.path.isdir(dest_dir):
            return []
        return [os.path.join(dest_dir, f) for f in sorted(set(os.listdir(dest_dir)) - before)]

    try:
        upload_library(lib_name, description, zip_path)
        lib_obj = Library.objects.filter(name=lib_name).order_by('-id').first()
        if lib_obj is None:
            raise RuntimeError('library not created')
    except Exception as exc:
        LOG.warning('Could not create full symbol library %s: %s', lib_name, exc, exc_info=True)
        # Antes de llamar no existía ninguna con este nombre: lo que haya es de este intento.
        for partial in Library.objects.filter(name=lib_name):
            try:
                delete_library_records(partial.id)
            except Exception:
                LOG.warning('Could not remove partial library %s', lib_name, exc_info=True)
        for path in _new_files():
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
        if not dir_existed and os.path.isdir(dest_dir) and not os.listdir(dest_dir):
            os.rmdir(dest_dir)
        report.append({
            'symbol_library_full_failed': {'library': lib_name, 'error': str(exc)[:300]},
            'warning': _(
                'The full symbol library "%(lib)s" could not be created; '
                'only the icons used by the styles were imported.'
            ) % {'lib': lib_name},
        })
        return None
    if not dir_existed:
        record('dir', path=dest_dir)
    record('library', id=lib_obj.id)
    for path in _new_files():
        record('file', path=path)
    return lib_obj


def _import_symbol_libraries(snapshot, extract_dir, report):
    """Restore symbol libraries from the package.

    Paquetes nuevos: la biblioteca completa va en
    symbology/library_packages/{lib}.zip (formato de «Exportar biblioteca») y,
    si no existe en el destino, se crea con todos sus símbolos (upload_library).
    Siempre van además los iconos usados por los estilos, en
    symbology/libraries/{lib}/{file}; son lo único que se usa con paquetes
    antiguos, si la biblioteca ya existe o si la completa falla.

    Nunca se sobrescribe nada: si la biblioteca existe con algún icono distinto
    entra con otro nombre (choose_library_name) y se reescriben los estilos.

    Permissions must match a normal library upload (FILE/FOLDER_DEFAULT_PERMISSIONS).
    On shared NFS, GeoServer runs as another user and reads ExternalGraphic icons
    via file://MEDIA_ROOT/...; without world/group-readable modes it falls back
    to the default grey square even though the Django library looks fine.
    """
    from gvsigol_symbology.external_graphics import sanitize_svg_file
    from gvsigol_symbology.models import Style

    libs = snapshot.get('symbol_libraries') or []
    if not libs:
        return
    folder_mode = getattr(settings, 'FOLDER_DEFAULT_PERMISSIONS', 0o750)
    # Ensure the parent symbol_libraries dir is traversable by GeoServer/Apache.
    parent_dir = os.path.join(settings.MEDIA_ROOT, 'symbol_libraries')
    try:
        os.makedirs(parent_dir, exist_ok=True)
        os.chmod(parent_dir, folder_mode)
    except Exception as _parent_exc:
        LOG.warning('Could not prepare symbol_libraries dir %s: %s', parent_dir, _parent_exc)
    for lib_data in libs:
        lib_name = (lib_data.get('name') or '').strip()
        if not lib_name:
            continue
        # El nombre acaba en una ruta: nunca puede contener '/', '\\' ni '..'.
        lib_name = safe_name_component(lib_name)
        src_lib_name = lib_name
        package_files = {}
        for fname in lib_data.get('files') or []:
            fname = safe_name_component(fname)
            package_files[fname] = package_path(extract_dir, 'symbology/libraries', src_lib_name, fname)
        full_zip, full_resources = (None, {})
        if lib_data.get('library_zip'):
            full_zip, full_resources = _unpack_library_package(extract_dir, src_lib_name, report)
        # Nunca se sobrescriben iconos de otra biblioteca: si alguno existe con
        # otro contenido (también entre los de la biblioteca completa), entra
        # con otro nombre y se reescriben las referencias de los estilos del paquete.
        check_files = dict(full_resources)
        check_files.update(package_files)
        lib_name, conflicts = choose_library_name(
            src_lib_name, parent_dir, check_files,
            lambda n: Library.objects.filter(name=n).exists(),
        )
        if lib_name != src_lib_name:
            n_styles = rewrite_library_refs(snapshot, src_lib_name, lib_name)
            report.append({
                'symbol_library_renamed': {
                    'from': src_lib_name,
                    'to': lib_name,
                    'conflicting_files': conflicts[:20],
                    'styles_updated': n_styles,
                },
                'warning': _(
                    'Symbol library "%(src)s" already exists on this server with different icons; '
                    'it was imported as "%(dst)s".'
                ) % {'src': src_lib_name, 'dst': lib_name},
            })
        dest_dir = os.path.join(parent_dir, lib_name)
        description = lib_data.get('description') or ''

        lib_obj = Library.objects.filter(name=lib_name).order_by('id').first()
        action = 'reused' if lib_obj is not None else None
        n_symbols = 0
        if (
            lib_obj is None and full_zip
            # upload_library nombra los estilos <lib>_lib_<símbolo>: si ya hay
            # alguno, GeoServer no los crearía (o mezclaría símbolos ajenos).
            and not Style.objects.filter(name__startswith=lib_name + '_lib_').exists()
        ):
            lib_obj = _create_full_library(lib_name, description, full_zip, dest_dir, report)
            if lib_obj is not None:
                action = 'created_full'
                n_symbols = lib_obj.libraryrule_set.count()

        if not os.path.isdir(dest_dir):
            record('dir', path=dest_dir)
        try:
            os.makedirs(dest_dir, exist_ok=True)
            os.chmod(dest_dir, folder_mode)
        except Exception as _mk_exc:
            LOG.warning('Could not create symbol library dir %s: %s', dest_dir, _mk_exc)
            continue
        copied = 0
        for fname, src in package_files.items():
            if not os.path.isfile(src):
                LOG.warning('Symbol library file missing in package: %s', src)
                continue
            try:
                dest_file = os.path.join(dest_dir, fname)
                if os.path.isfile(dest_file):
                    # Mismo contenido (choose_library_name lo garantiza): no se toca.
                    continue
                record('file', path=dest_file)
                shutil.copy2(src, dest_file)
                # Los SVG se limpian igual que al subir una biblioteca: los que
                # no se pueden limpiar no se instalan.
                if fname.lower().endswith('.svg') and not sanitize_svg_file(dest_file):
                    os.remove(dest_file)
                    LOG.warning('Symbol library SVG discarded on import: %s', fname)
                    continue
                # copy2 preserves zip/umask modes; force the env default so
                # GeoServer can open file:///…/symbol_libraries/… icons.
                services_utils.set_default_permissions(dest_file)
                copied += 1
            except Exception as _cp_exc:
                LOG.warning('Could not restore symbol library file %s: %s', fname, _cp_exc)
        if lib_obj is None:
            # Sin biblioteca completa: solo el registro (con los iconos usados).
            try:
                lib_obj = Library.objects.create(name=lib_name, description=description)
                record('library', id=lib_obj.id)
                action = 'created'
            except Exception as _lib_exc:
                LOG.warning('Could not create Library record "%s": %s', lib_name, _lib_exc)
                continue
        entry = {'name': lib_name, 'files_copied': copied, 'action': action}
        if action == 'created_full':
            entry['symbols'] = n_symbols
        report.append({'symbol_library_imported': entry})


def _import_layer_enumerations(layer_entry, lyr, username):
    """Create missing Enumeration/EnumerationItem records and bind them to *lyr*.

    Nunca por enumeration_id (es un id del origen). Se reutiliza una enumeración
    del destino solo si tiene el mismo nombre y exactamente los mismos elementos;
    si el nombre existe con otros elementos se crea otra con sufijo (_2, _3...).
    """
    for en in layer_entry.get('enumerations', []):
        enum = None
        base_name = (en.get('enumeration_name') or '').strip()
        new_name = base_name
        if base_name and en.get('enumeration_items') is not None:
            wanted = enumeration_items_signature(en.get('enumeration_items'))
            n = 1
            candidate = base_name
            while True:
                existing = Enumeration.objects.filter(name=candidate).first()
                if existing is None:
                    new_name = candidate
                    break
                current = enumeration_items_signature(
                    EnumerationItem.objects.filter(enumeration=existing).values('name', 'order', 'selected')
                )
                if current == wanted:
                    enum = existing
                    break
                n += 1
                candidate = '%s_%d' % (base_name, n)
        elif base_name:
            enum = Enumeration.objects.filter(name=base_name).first()
        if enum is None and new_name and en.get('enumeration_items') is not None:
            try:
                enum = Enumeration.objects.create(
                    name=new_name,
                    title=en.get('enumeration_title') or base_name,
                    created_by=username,
                    order_type=en.get('enumeration_order_type') or 'alphabetical',
                    show_first_value=bool(en.get('enumeration_show_first_value')),
                )
                record('enumeration', id=enum.id)
                for item in en.get('enumeration_items') or []:
                    EnumerationItem.objects.create(
                        enumeration=enum,
                        name=item['name'],
                        selected=bool(item.get('selected')),
                        order=int(item.get('order') or 0),
                    )
                LOG.info('Created enumeration "%s" from package', enum.name)
            except Exception as _enum_exc:
                LOG.warning(
                    'Could not create enumeration "%s": %s',
                    en.get('enumeration_name'), _enum_exc,
                )
                enum = None
        if enum:
            LayerFieldEnumeration.objects.get_or_create(
                layer=lyr,
                field=en['field'],
                defaults={
                    'enumeration': enum,
                    'multiple': bool(en.get('multiple')),
                },
            )


def _import_layer_resources(layer_entry, lyr, extract_dir):
    """Restore LayerResource (feature attachments) for *lyr* from the package.

    Files packaged under ``layer_resources/{eid}/`` are copied to the correct
    ``MEDIA_ROOT/resources/{lyr.id}/{type_dir}/`` directory so that serving
    code can find them.  URL/Alfresco resources (path starts with http/https)
    are kept as-is without file copying.
    """
    for res in layer_entry.get('layer_resources', []):
        feat = res.get('feature')
        if feat is None:
            continue
        try:
            rtype = int(res.get('type', LayerResource.EXTERNAL_FILE))
        except (TypeError, ValueError):
            rtype = LayerResource.EXTERNAL_FILE

        new_path = res.get('path') or ''
        zip_path = res.get('zip_path')
        if zip_path:
            src = package_path(extract_dir, zip_path)
            if os.path.isfile(src):
                try:
                    dest_dir = services_utils.get_resources_dir(lyr.id, rtype)
                    fname = os.path.basename(src)
                    dest_file = os.path.join(dest_dir, fname)
                    if not os.path.exists(dest_file):
                        record('file', path=dest_file)
                        shutil.copy2(src, dest_file)
                    new_path = os.path.relpath(dest_file, settings.MEDIA_ROOT)
                except Exception as _lrcp_exc:
                    LOG.warning(
                        'Could not restore layer resource %s for layer %s: %s',
                        zip_path, lyr.name, _lrcp_exc,
                    )
            else:
                LOG.warning(
                    'Layer resource file missing in package: %s (layer %s)',
                    zip_path, lyr.name,
                )

        LayerResource(
            layer=lyr,
            feature=int(feat),
            title=res.get('title') or '',
            path=new_path,
            type=rtype,
        ).save()


def _restore_loaded_table(target_datastore, schema, table_name, layer_entry, geometry_name,
                          append_mode, report, layer_label):
    """Tras cargar el GPKG: tipos, valores por defecto, índices y secuencia del origen."""
    from gvsigol_core.project_package.table_ddl import reset_pk_sequence, restore_table_details

    desc = layer_entry.get('table_schema')
    intro = None
    try:
        intro, _params = target_datastore.get_db_connection()
        cursor = intro.cursor
        if desc and not append_mode:
            result = restore_table_details(cursor, schema, table_name, desc, geometry_column=geometry_name)
            if result['applied']:
                report.append({'table_details_restored': {
                    'schema': schema, 'table': table_name, 'applied': result['applied'],
                }})
            if result['warnings']:
                report.append({
                    'warning': _(
                        'Layer "%(layer)s": some column types, defaults or indexes of the '
                        'source table could not be restored: %(details)s'
                    ) % {'layer': layer_label, 'details': '; '.join(result['warnings'][:10])},
                })
        # Con los FID del origen la secuencia debe quedar por encima del mayor.
        reset_pk_sequence(cursor, schema, table_name)
        cursor.connection.commit()
    except Exception as ex:
        LOG.warning('Could not restore table details for %s.%s: %s', schema, table_name, ex, exc_info=True)
        if intro:
            try:
                intro.cursor.connection.rollback()
            except Exception:
                pass
        report.append({
            'warning': _(
                'Layer "%(layer)s": the data was loaded, but the source column types, defaults '
                'and indexes could not be restored: %(error)s'
            ) % {'layer': layer_label, 'error': str(ex)},
        })
    finally:
        if intro:
            try:
                intro.close()
            except Exception:
                pass


def _import_vector_layer(
    extract_dir,
    layer_entry,
    target_datastore,
    layer_group,
    server,
    username,
    import_permissions,
    id_map,
    report,
    use_ds_schema=False,
    exact_table_name=False,
    truncate_before_load=False,
    reuse_existing_only=False,
):
    """
    Import a vector layer from GPKG into PostGIS and publish it.

    exact_table_name: never append _1/_2; use the packaged source name as-is
      (required for model/public platform tables).
    truncate_before_load: if the table already exists, TRUNCATE then APPEND
      from GPKG (only with exact_table_name).
    reuse_existing_only: if the table exists, skip GPKG load and just publish /
      reuse the Layer pointing at it (model layers without truncate).
    """
    ld = layer_entry['layer']
    gpkg_rel = layer_entry.get('vector_gpkg')
    layer_label = ld.get('title') or ld.get('name') or layer_entry.get('export_id')
    schema = _gpkg_load_schema(target_datastore, ld, use_ds_schema=use_ds_schema)
    if exact_table_name:
        schema = 'public'
    _ensure_cartodb_schema_exists(schema)
    table_base = ld.get('source_name') or ld.get('name')
    table_base = _sanitize_pg_table_base(table_base)

    table_exists = False
    intro_check = None
    try:
        intro_check, _db_params = target_datastore.get_db_connection()
        table_exists = _postgis_table_taken(intro_check, schema, table_base)
    except Exception:
        table_exists = False
    finally:
        if intro_check:
            try:
                intro_check.close()
            except Exception:
                pass

    if exact_table_name:
        table_name = table_base
        if table_exists and reuse_existing_only and not truncate_before_load:
            # Link / publish existing public table without touching data.
            report.append({
                'model_public_reused': {
                    'schema': schema,
                    'table': table_name,
                    'layer': layer_label,
                },
            })
            return _import_postgis_definition_layer(
                layer_entry,
                target_datastore,
                layer_group,
                server,
                username,
                import_permissions,
                id_map,
                report,
                skip_layer_reuse=False,
                extract_dir=extract_dir,
            )
        if table_exists and truncate_before_load:
            try:
                _truncate_postgis_table(target_datastore, schema, table_name)
                report.append({
                    'model_public_truncated': {
                        'schema': schema,
                        'table': table_name,
                        'layer': layer_label,
                    },
                })
            except Exception as trunc_ex:
                report.append({
                    'gpkg_layer_skipped': {
                        'export_id': layer_entry.get('export_id'),
                        'layer': layer_label,
                        'reason': 'truncate_failed',
                        'message': _(
                            'Model layer "%(layer)s": could not TRUNCATE '
                            '%(schema)s.%(table)s: %(error)s'
                        ) % {
                            'layer': layer_label,
                            'schema': schema,
                            'table': table_name,
                            'error': str(trunc_ex),
                        },
                    },
                })
                return None
        elif table_exists and not truncate_before_load:
            # exact name + exists + not reuse_only path: still reuse (safety).
            report.append({
                'model_public_reused': {
                    'schema': schema,
                    'table': table_name,
                    'layer': layer_label,
                    'note': 'table_exists_no_truncate',
                },
            })
            return _import_postgis_definition_layer(
                layer_entry,
                target_datastore,
                layer_group,
                server,
                username,
                import_permissions,
                id_map,
                report,
                skip_layer_reuse=False,
                extract_dir=extract_dir,
            )
    else:
        table_name = _unique_gpkg_table_name(target_datastore, schema, table_base, report)

    if not gpkg_rel:
        report.append({'error': 'missing_gpkg', 'export_id': layer_entry.get('export_id')})
        return None
    gpkg_path = package_path(extract_dir, gpkg_rel)
    if not os.path.isfile(gpkg_path):
        report.append({'error': 'missing_gpkg', 'export_id': layer_entry.get('export_id')})
        return None

    pg_conn = pg_connection_from_datastore(target_datastore, schema=schema)
    gpkg_layer = _gpkg_source_layer_name(gpkg_path, layer_entry)
    append_mode = bool(exact_table_name and table_exists and truncate_before_load)
    gpkg_info = gpkg_layer_info(gpkg_path, gpkg_layer)
    geometry_name, srs_defined = gpkg_info['geometry_column'], gpkg_info['srs_defined']
    assign_srs = None
    if geometry_name and not srs_defined:
        assign_srs = ld.get('native_srs') or 'EPSG:4326'
        report.append({
            'warning': _(
                'Layer "%(layer)s" was packaged without a coordinate system; '
                'assigning %(srs)s.'
            ) % {'layer': layer_label, 'srs': assign_srs},
        })
    if not append_mode:
        # Se anota antes de cargar: si ogr2ogr falla a medias, la tabla también se borra.
        record('table', datastore_id=target_datastore.id, schema=schema, table=table_name)
    try:
        import_gpkg_to_postgis(
            gpkg_path, gpkg_layer, pg_conn, table_name, schema, append=append_mode,
            geometry_name=geometry_name, assign_srs=assign_srs,
            # Mismo tipo de geometría y mismos FID que en el origen: los adjuntos
            # (LayerResource.feature) y los enlaces por id apuntan a esos FID.
            geometry_type=gpkg_info['geometry_type'],
            fid_column=gpkg_info['fid_column'],
            preserve_fid=True,
        )
    except Exception as gpkg_ex:
        LOG.warning(
            'GPKG import failed for layer %s (%s.%s): %s',
            layer_label, schema, table_name, gpkg_ex,
        )
        report.append({
            'gpkg_layer_skipped': {
                'export_id': layer_entry.get('export_id'),
                'layer': layer_label,
                'connection_key': ld.get('datastore_connection_key') or 'local_cartodb',
                'reason': 'gpkg_import_failed',
                'message': _(
                    'Layer "%(layer)s" could not be loaded into PostGIS '
                    '(%(schema)s.%(table)s): %(error)s'
                ) % {
                    'layer': layer_label,
                    'schema': schema,
                    'table': table_name,
                    'error': str(gpkg_ex),
                },
            },
        })
        return None
    table_name = _verify_gpkg_table_loaded(target_datastore, schema, table_name)
    report.append({'gpkg_loaded': {'schema': schema, 'table': table_name}})
    _note_relation(ld.get('schema_name'), ld.get('source_name') or ld.get('name'), schema, table_name)
    _restore_loaded_table(
        target_datastore, schema, table_name, layer_entry, geometry_name, append_mode, report, layer_label,
    )

    layer_conf = {}
    try:
        layer_conf = ast.literal_eval(ld.get('conf') or '{}')
    except Exception:
        layer_conf = {}

    if target_datastore.type in ('PostGIS', 'PostgreSQL', 'v_PostGIS'):
        intro = None
        try:
            intro, _db_params = target_datastore.get_db_connection()
            if intro:
                intro.promote_untyped_geometry_columns(schema, table_name)
                # For empty tables promote_untyped_geometry_columns cannot detect
                # the geometry type from data.  Fall back to the exported conf.
                _hint = (
                    layer_conf.get('featuretype', {}).get('geomtype') or ''
                ).strip().upper()
                if _hint and _hint not in ('', 'GEOMETRY', 'UNKNOWN'):
                    from gvsigol_services.backend_postgis import _GEOMETRY_SUBTYPES_GEOSERVER
                    if _hint in _GEOMETRY_SUBTYPES_GEOSERVER:
                        intro.promote_untyped_geometry_columns_hint(
                            schema, table_name, _hint
                        )
        except Exception as ex:
            LOG.warning(
                'Could not narrow generic geometry column after GPKG import %s.%s: %s',
                schema,
                table_name,
                ex,
                exc_info=True,
            )
        finally:
            if intro:
                intro.close()

    # La clave en conf es 'max_features' (antes se leía la clave vacía y siempre daba 0).
    extra_params = {'max_features': (layer_conf.get('featuretype') or {}).get('max_features', 0) or 0}

    gs_layer_name = table_name

    _publish_vector_layer_on_geoserver(
        server,
        target_datastore,
        gs_layer_name,
        table_name,
        ld.get('title') or table_name,
        ld.get('queryable', True),
        extra_params,
        native_srs=ld.get('native_srs'),
        schema=schema,
    )

    lyr = Layer(
        external=False,
        external_params=ld.get('external_params'),
        datastore=target_datastore,
        layer_group=layer_group,
        name=gs_layer_name,
        title=ld.get('title'),
        abstract=ld.get('abstract'),
        type='v_PostGIS',
        public=ld.get('public', False),
        visible=ld.get('visible', False),
        queryable=ld.get('queryable', True),
        cached=ld.get('cached', False),
        single_image=ld.get('single_image', False),
        vector_tile=ld.get('vector_tile', False),
        allow_download=ld.get('allow_download', False),
        allow_calculated_fields=ld.get('allow_calculated_fields', False),
        time_enabled=ld.get('time_enabled', False),
        time_enabled_field=ld.get('time_enabled_field'),
        time_enabled_endfield=ld.get('time_enabled_endfield'),
        time_presentation=ld.get('time_presentation'),
        time_resolution_year=ld.get('time_resolution_year') or 0,
        time_resolution_month=ld.get('time_resolution_month') or 0,
        time_resolution_week=ld.get('time_resolution_week') or 0,
        time_resolution_day=ld.get('time_resolution_day') or 0,
        time_resolution_hour=ld.get('time_resolution_hour') or 0,
        time_resolution_minute=ld.get('time_resolution_minute') or 0,
        time_resolution_second=ld.get('time_resolution_second') or 0,
        time_default_value_mode=ld.get('time_default_value_mode'),
        time_default_value=ld.get('time_default_value'),
        time_resolution=ld.get('time_resolution'),
        order=ld.get('order') or 100,
        created_by=username,
        conf=ld.get('conf'),
        detailed_info_enabled=ld.get('detailed_info_enabled', True),
        detailed_info_button_title=ld.get('detailed_info_button_title'),
        detailed_info_html=ld.get('detailed_info_html'),
        timeout=ld.get('timeout') or 30000,
        native_srs=ld.get('native_srs') or 'EPSG:4326',
        native_extent=ld.get('native_extent') or '-180,-90,180,90',
        latlong_extent=ld.get('latlong_extent') or '-180,-90,180,90',
        source_name=table_name,
        real_time=ld.get('real_time', False),
        update_interval=ld.get('update_interval') or 60000,
        featureapi_endpoint=ld.get('featureapi_endpoint') or '/api/v1',
    )
    lyr.save()
    detailed_info_utils.save_data(lyr, ld.get('detailed_info'))
    record('layer', id=lyr.id)

    admin_role = auth_backend.get_admin_role()
    read_roles = [admin_role]
    write_roles = [admin_role]
    if import_permissions:
        for row in layer_entry.get('permissions', {}).get('read_roles', []):
            _ensure_role_exists(row['role'])
            lr = LayerReadRole(layer=lyr, role=row['role'], filtered=row.get('filtered', False), external=row.get('external', False))
            lr.save()
            read_roles.append(row['role'])
        for row in layer_entry.get('permissions', {}).get('write_roles', []):
            _ensure_role_exists(row['role'])
            lw = LayerWriteRole(layer=lyr, role=row['role'], filtered=row.get('filtered', False), external=row.get('external', False))
            lw.save()
            write_roles.append(row['role'])
        for row in layer_entry.get('permissions', {}).get('manage_roles', []):
            _ensure_role_exists(row['role'])
            LayerManageRole(layer=lyr, role=row['role']).save()
    # Always set GeoServer ACL rules so the layer's public flag is respected:
    # public layers get "*" access, private layers get admin-only.
    server.setLayerDataRules(lyr, read_roles, write_roles)
    _apply_datastore_roles(lyr.datastore, layer_entry, import_permissions)

    try:
        services_utils.set_time_enabled(server, lyr)
    except Exception as _ste_exc:
        LOG.warning(
            'set_time_enabled failed for layer %r (time_enabled=%s, field=%r): %s',
            lyr.name,
            lyr.time_enabled,
            lyr.time_enabled_field,
            _ste_exc,
        )

    _import_layer_enumerations(layer_entry, lyr, username)
    _import_layer_resources(layer_entry, lyr, extract_dir)

    default_done = False
    for i, st in enumerate(layer_entry.get('styles', [])):
        if str(st.get('name') or '').endswith('__tmp'):
            continue  # vista previa exportada por versiones anteriores: no es un estilo de la capa
        raw = st.get('sld')
        if isinstance(raw, bytes):
            sld_text = raw.decode('utf-8', errors='replace')
        else:
            sld_text = raw or ''
        sld_text = sld_text.strip()
        if not sld_text:
            continue
        style_name = _unique_style_name(server, lyr.datastore.workspace.name, st.get('name') or ('imported_%d' % i))
        is_def = bool(st.get('is_default')) and not default_done
        if is_def:
            default_done = True
        _import_layer_style(
            server, lyr, style_name, is_def, sld_text,
            st.get('type'), st.get('title'),
            _style_legend_bytes(extract_dir, layer_entry, i, st),
            report, style_entry=st,
        )

    _reload_geoserver_vector_layer(server, lyr)
    server.updateThumbnail(lyr, 'create')
    core_utils.toc_add_layer(lyr)
    server.createOrUpdateGeoserverLayerGroup(lyr.layer_group)
    if lyr.vector_tile:
        server.update_vector_tile_format(lyr.datastore.workspace, lyr.name, True)
    if lyr.cached:
        server.reload_master()
        try:
            from gvsigol_services.tasks import update_internal_wmts_layer_options
            update_internal_wmts_layer_options(lyr)
        except Exception as _wmts_exc:
            LOG.warning('Could not update WMTS options for cached layer %s: %s', lyr.name, _wmts_exc)
    id_map[layer_entry['export_id']] = lyr.id
    report.append({'imported': 'vector', 'layer': lyr.name, 'table': table_name})
    return lyr


def _connection_for_import_key(connection_key, foreign_connection_map):
    if connection_key in (None, '', 'local_cartodb'):
        return None
    # Sin respaldo por id: 'conn_N' es el id de la conexión en el servidor de
    # origen; en el destino N puede ser otra base de datos.
    conn_id = foreign_connection_map.get(connection_key)
    if not conn_id:
        raise ValueError(
            _('No database connection selected for "%(key)s"')
            % {'key': connection_key}
        )
    return Connection.objects.get(id=int(conn_id))


def _resolve_workspace_for_import(server_id, ws_name, ws_objs, username, report):
    """Return workspace object, creating or reusing it on the target server."""
    ws_obj = ws_objs.get(ws_name)
    if ws_obj:
        return ws_obj
    ws_obj, created = _get_or_create_workspace(server_id, ws_name, username)
    ws_objs[ws_name] = ws_obj
    if created:
        report.append({'workspace_created': ws_name})
    else:
        report.append({'workspace_reused': ws_name})
    return ws_obj


def _resolve_definition_datastore(
    ld,
    default_ws,
    server_id,
    ws_objs,
    datastore_map,
    connection_ds_cache,
    foreign_connection_map,
    username,
    report,
):
    wk, dk = _normalized_ws_ds_for_vector_layer(ld, default_ws)
    schema = _packaged_postgis_schema(ld)
    ck = ld.get('datastore_connection_key') or 'local_cartodb'

    if ck == 'local_cartodb':
        ds = datastore_map.get((wk, dk))
        if not ds:
            ws_obj = _resolve_workspace_for_import(server_id, wk, ws_objs, username, report)
            ds, _ds_created = _get_or_create_datastore(username, ws_obj, dk, report)
            datastore_map[(wk, dk)] = ds
        return ds

    try:
        connection = _connection_for_import_key(ck, foreign_connection_map)
    except (ValueError, Exception):
        # Connection key not mapped or doesn't exist on this server.
        # The source datastore may be a local PostGIS that happens to use a
        # Connection object (conn_N), but the view is local data — fall back
        # to creating a plain local datastore with the same name.
        LOG.warning(
            '_resolve_definition_datastore: connection key %r not found, '
            'falling back to local datastore for %s/%s', ck, wk, dk
        )
        ds = datastore_map.get((wk, dk))
        if not ds:
            ws_obj = _resolve_workspace_for_import(server_id, wk, ws_objs, username, report)
            ds, _ds_created = _get_or_create_datastore(username, ws_obj, dk, report)
            datastore_map[(wk, dk)] = ds
        return ds

    if not schema:
        schema = _connection_default_schema(connection)
    cache_key = (wk, dk, connection.id, schema)
    if cache_key in connection_ds_cache:
        return connection_ds_cache[cache_key]
    ws_obj = _resolve_workspace_for_import(server_id, wk, ws_objs, username, report)
    ds, _ds_created = _get_or_create_connection_datastore(username, ws_obj, dk, connection, schema, report)
    if ds.connection_id != connection.id:
        ds.connection = connection
        ds.schema = schema
        ds.legacy_mode = False
        ds.save(update_fields=['connection', 'schema', 'legacy_mode'])
    connection_ds_cache[cache_key] = ds
    datastore_map[(wk, dk, connection.id)] = ds
    return ds


def _import_postgis_definition_layer(
    layer_entry,
    target_datastore,
    layer_group,
    server,
    username,
    import_permissions,
    id_map,
    report,
    server_id=None,
    group_reuse_state=None,
    skip_layer_reuse=False,
    extract_dir=None,
):
    ld = layer_entry['layer']
    table_name = (ld.get('source_name') or ld.get('name') or 'layer').strip()
    if not table_name:
        raise ValueError(_('Definition-only layer has no table name in package metadata'))

    schema = _datastore_postgis_schema(target_datastore, ld)
    layer_name = _unique_layer_name(target_datastore, ld.get('name') or table_name)
    workspace = target_datastore.workspace
    conn_label = (
        target_datastore.connection.name
        if target_datastore.is_using_connection() and target_datastore.connection
        else target_datastore.name
    )

    if not _postgis_table_exists(target_datastore, schema, table_name):
        report.append({
            'definition_layer_skipped': {
                'export_id': layer_entry.get('export_id'),
                'layer': layer_name,
                'table': '%s.%s' % (schema, table_name),
                'datastore': target_datastore.name,
                'connection': conn_label,
                'reason': 'table_not_found',
                'message': _(
                    'Definition-only layer "%(layer)s": table "%(schema)s"."%(table)s" '
                    'was not found in connection "%(connection)s". The layer was not imported.'
                ) % {
                    'layer': layer_name,
                    'schema': schema,
                    'table': table_name,
                    'connection': conn_label,
                },
            },
        })
        LOG.warning(
            'Skipping definition-only layer %s: missing table %s.%s (datastore %s)',
            layer_name,
            schema,
            table_name,
            target_datastore.name,
        )
        return None

    existing = None if skip_layer_reuse else _find_reusable_definition_layer(layer_entry, target_datastore, layer_group)
    if existing:
        reuse_payload = {
            'export_id': layer_entry.get('export_id'),
            'layer': existing.name,
            'layer_id': existing.id,
            'layer_group': existing.layer_group.name,
            'connection': conn_label,
        }
        if existing.layer_group_id != layer_group.id and group_reuse_state is not None:
            fld = group_reuse_state.setdefault('foreign_definition_layers', {})
            fld.setdefault(existing.layer_group_id, set()).add(existing.id)
            reuse_payload['shared_layer_group_id'] = existing.layer_group_id
            reuse_payload['note'] = _(
                'Uses an existing LayerGroup on the server — the project will be linked '
                'to that group rather than stealing the Layer from another group.'
            )
        elif existing.layer_group_id == layer_group.id:
            reuse_payload['same_import_layer_group'] = True
        id_map[layer_entry['export_id']] = existing.id
        report.append({'definition_layer_reused': reuse_payload})
        return existing

    layer_conf = {}
    try:
        layer_conf = ast.literal_eval(ld.get('conf') or '{}')
    except Exception:
        layer_conf = {}
    # La clave en conf es 'max_features' (antes se leía la clave vacía y siempre daba 0).
    extra_params = {'max_features': (layer_conf.get('featuretype') or {}).get('max_features', 0) or 0}

    if server.resource_exists(workspace.name, layer_name):
        report.append({
            'definition_layer_geoserver_exists': {
                'workspace': workspace.name,
                'layer': layer_name,
            },
        })
        LOG.info(
            'GeoServer layer %s:%s already published; skipping create_feature_type',
            workspace.name,
            layer_name,
        )
    else:
        try:
            _publish_vector_layer_on_geoserver(
                server,
                target_datastore,
                layer_name,
                table_name,
                ld.get('title') or layer_name,
                ld.get('queryable', True),
                extra_params,
                native_srs=ld.get('native_srs'),
                schema=schema,
            )
        except Exception as ex:
            report.append({
                'definition_layer_skipped': {
                    'export_id': layer_entry.get('export_id'),
                    'layer': layer_name,
                    'table': '%s.%s' % (schema, table_name),
                    'datastore': target_datastore.name,
                    'reason': 'geoserver_publish_failed',
                    'error': str(ex),
                    'message': _(
                        'Definition-only layer "%(layer)s": could not publish on GeoServer. '
                        'The layer was not imported.'
                    ) % {'layer': layer_name},
                },
            })
            LOG.warning(
                'Skipping definition-only layer %s after GeoServer publish failed: %s',
                layer_name,
                ex,
                exc_info=True,
            )
            return None

    lyr = Layer(
        external=False,
        external_params=ld.get('external_params'),
        datastore=target_datastore,
        layer_group=layer_group,
        name=layer_name,
        title=ld.get('title'),
        abstract=ld.get('abstract'),
        type='v_PostGIS',
        public=ld.get('public', False),
        visible=ld.get('visible', False),
        queryable=ld.get('queryable', True),
        cached=ld.get('cached', False),
        single_image=ld.get('single_image', False),
        vector_tile=ld.get('vector_tile', False),
        allow_download=ld.get('allow_download', False),
        allow_calculated_fields=ld.get('allow_calculated_fields', False),
        time_enabled=ld.get('time_enabled', False),
        time_enabled_field=ld.get('time_enabled_field'),
        time_enabled_endfield=ld.get('time_enabled_endfield'),
        time_presentation=ld.get('time_presentation'),
        time_resolution_year=ld.get('time_resolution_year') or 0,
        time_resolution_month=ld.get('time_resolution_month') or 0,
        time_resolution_week=ld.get('time_resolution_week') or 0,
        time_resolution_day=ld.get('time_resolution_day') or 0,
        time_resolution_hour=ld.get('time_resolution_hour') or 0,
        time_resolution_minute=ld.get('time_resolution_minute') or 0,
        time_resolution_second=ld.get('time_resolution_second') or 0,
        time_default_value_mode=ld.get('time_default_value_mode'),
        time_default_value=ld.get('time_default_value'),
        time_resolution=ld.get('time_resolution'),
        order=ld.get('order') or 100,
        created_by=username,
        conf=ld.get('conf'),
        detailed_info_enabled=ld.get('detailed_info_enabled', True),
        detailed_info_button_title=ld.get('detailed_info_button_title'),
        detailed_info_html=ld.get('detailed_info_html'),
        timeout=ld.get('timeout') or 30000,
        native_srs=ld.get('native_srs') or 'EPSG:4326',
        native_extent=ld.get('native_extent') or '-180,-90,180,90',
        latlong_extent=ld.get('latlong_extent') or '-180,-90,180,90',
        source_name=table_name,
        real_time=ld.get('real_time', False),
        update_interval=ld.get('update_interval') or 60000,
        featureapi_endpoint=ld.get('featureapi_endpoint') or '/api/v1',
    )
    lyr.save()
    detailed_info_utils.save_data(lyr, ld.get('detailed_info'))
    record('layer', id=lyr.id)

    admin_role = auth_backend.get_admin_role()
    read_roles = [admin_role]
    write_roles = [admin_role]
    if import_permissions:
        for row in layer_entry.get('permissions', {}).get('read_roles', []):
            _ensure_role_exists(row['role'])
            lr = LayerReadRole(
                layer=lyr,
                role=row['role'],
                filtered=row.get('filtered', False),
                external=row.get('external', False),
            )
            lr.save()
            read_roles.append(row['role'])
        for row in layer_entry.get('permissions', {}).get('write_roles', []):
            _ensure_role_exists(row['role'])
            lw = LayerWriteRole(
                layer=lyr,
                role=row['role'],
                filtered=row.get('filtered', False),
                external=row.get('external', False),
            )
            lw.save()
            write_roles.append(row['role'])
        for row in layer_entry.get('permissions', {}).get('manage_roles', []):
            _ensure_role_exists(row['role'])
            LayerManageRole(layer=lyr, role=row['role']).save()
    # Always set GeoServer ACL rules so the layer's public flag is respected:
    # public layers get "*" access, private layers get admin-only.
    server.setLayerDataRules(lyr, read_roles, write_roles)
    _apply_datastore_roles(lyr.datastore, layer_entry, import_permissions)

    try:
        services_utils.set_time_enabled(server, lyr)
    except Exception as _ste_exc:
        LOG.warning(
            'set_time_enabled failed for layer %r (time_enabled=%s, field=%r): %s',
            lyr.name,
            lyr.time_enabled,
            lyr.time_enabled_field,
            _ste_exc,
        )

    _import_layer_enumerations(layer_entry, lyr, username)
    _import_layer_resources(layer_entry, lyr, extract_dir)

    default_done = False
    for i, st in enumerate(layer_entry.get('styles', [])):
        if str(st.get('name') or '').endswith('__tmp'):
            continue  # vista previa exportada por versiones anteriores: no es un estilo de la capa
        raw = st.get('sld')
        if isinstance(raw, bytes):
            sld_text = raw.decode('utf-8', errors='replace')
        else:
            sld_text = raw or ''
        sld_text = sld_text.strip()
        if not sld_text:
            continue
        style_name = _unique_style_name(
            server,
            lyr.datastore.workspace.name,
            st.get('name') or ('imported_%d' % i),
        )
        is_def = bool(st.get('is_default')) and not default_done
        if is_def:
            default_done = True
        _import_layer_style(
            server, lyr, style_name, is_def, sld_text,
            st.get('type'), st.get('title'),
            _style_legend_bytes(extract_dir, layer_entry, i, st),
            report, style_entry=st,
        )

    _reload_geoserver_vector_layer(server, lyr)
    server.updateThumbnail(lyr, 'create')
    core_utils.toc_add_layer(lyr)
    server.createOrUpdateGeoserverLayerGroup(lyr.layer_group)
    if lyr.vector_tile:
        server.update_vector_tile_format(lyr.datastore.workspace, lyr.name, True)
    if lyr.cached:
        server.reload_master()
        try:
            from gvsigol_services.tasks import update_internal_wmts_layer_options
            update_internal_wmts_layer_options(lyr)
        except Exception as _wmts_exc:
            LOG.warning('Could not update WMTS options for cached layer %s: %s', lyr.name, _wmts_exc)
    id_map[layer_entry['export_id']] = lyr.id
    report.append({'imported': 'vector_definition', 'layer': lyr.name, 'table': table_name})
    return lyr


def _import_view_sql_definition_layer(
    layer_entry,
    target_datastore,
    layer_group,
    server,
    username,
    import_permissions,
    id_map,
    report,
    server_id=None,
    sql_override=None,
    group_reuse_state=None,
    use_ds_schema=False,
    extract_dir=None,
):
    """
    Create a PostgreSQL view from a SQL definition and publish it in GeoServer.

    Flow:
    1. CREATE OR REPLACE VIEW in the target datastore (using the SQL from the
       manifest, optionally overridden by the wizard editor).
    2. Insert GT_pk_metadata rows so GeoServer can detect the primary key.
    3. Delegate the rest (GeoServer feature type + Django Layer) to
       _import_postgis_definition_layer, which will find the view via
       object_exists() and proceed normally.
    """
    ld = layer_entry.get('layer') or {}
    view_def = layer_entry.get('view_sql_definition') or {}
    layer_label = ld.get('title') or ld.get('name') or layer_entry.get('export_id')

    sql = (sql_override or view_def.get('sql') or '').strip()
    if not sql:
        report.append({
            'view_layer_skipped': {
                'export_id': layer_entry.get('export_id'),
                'layer': layer_label,
                'reason': 'no_sql',
                'message': _(
                    'View layer "%(layer)s" was not imported: no SQL definition available.'
                ) % {'layer': layer_label},
            },
        })
        return None
    # El SQL viene del paquete o del editor del asistente: solo se acepta una
    # única consulta (sin sentencias encadenadas, DML/DDL ni funciones peligrosas).
    try:
        sql = validate_view_sql(sql)
    except PackageSecurityError as sql_ex:
        report.append({
            'view_layer_skipped': {
                'export_id': layer_entry.get('export_id'),
                'layer': layer_label,
                'reason': 'unsafe_sql',
                'error': str(sql_ex),
                'message': _(
                    'View layer "%(layer)s" was not imported: the SQL definition is not a '
                    'single read-only query (%(error)s).'
                ) % {'layer': layer_label, 'error': str(sql_ex)},
            },
        })
        return None

    # Always prefer the schema recorded in the view_sql_definition (captured at
    # export time directly from pg_get_viewdef / information_schema).  Only fall
    # back to the target-datastore schema when the export didn't record one.
    # When the user picked a different target datastore (use_ds_schema=True), use
    # that datastore's schema instead of the exported view's original schema.
    # Las tablas del paquete pueden haberse cargado con otro nombre o esquema:
    # la vista se reescribe para leer esas (o no se crea). El SQL editado por un
    # superusuario en el asistente se respeta tal cual.
    if not sql_override:
        sql = _rewrite_view_sources(sql, layer_label, report, layer_entry.get('export_id'))
        if sql is None:
            return None
        try:
            sql = validate_view_sql(sql)
        except PackageSecurityError as sql_ex:
            report.append({'view_layer_skipped': {
                'export_id': layer_entry.get('export_id'), 'layer': layer_label,
                'reason': 'unsafe_sql', 'error': str(sql_ex),
            }})
            return None

    # Siempre en el esquema del almacén de destino (como las tablas): GeoServer
    # solo ve ese esquema desde el almacén.
    schema = _gpkg_load_schema(target_datastore, {'schema_name': view_def.get('schema') or ld.get('schema_name')})
    base_view_name = (view_def.get('view_name') or ld.get('source_name') or ld.get('name') or 'view').strip()
    gt_pk_rows = view_def.get('gt_pk_metadata') or []

    # Ensure the schema exists (CartoDB setup may need it created). Solo en la
    # BD local: para una vista de otra conexión se creaba el esquema en la BD
    # equivocada y, si fallaba, abortaba toda la importación.
    if not is_foreign_postgis_datastore(target_datastore):
        _ensure_cartodb_schema_exists(schema)

    intro = None
    view_name = base_view_name  # fallback so the except block can reference it safely
    try:
        intro, _conn_meta = target_datastore.get_db_connection()

        # Create a brand-new, uniquely-named view every time (force_unique=True).
        # This guarantees that each import produces an independent view instead of
        # overwriting an existing one with CREATE OR REPLACE VIEW.
        # create_view_from_sql returns the actual name used (base_view_name or _1, _2, …).
        view_name = intro.create_view_from_sql(schema, base_view_name, sql, force_unique=True)
        record('view', datastore_id=target_datastore.id, schema=schema, view=view_name)
        _note_relation(view_def.get('schema') or ld.get('schema_name'), base_view_name, schema, view_name)
        LOG.info('Created new view %s.%s in datastore %s', schema, view_name, target_datastore.name)
        # GT_pk_metadata: insert/update all exported rows with the target view_name.
        for row in gt_pk_rows:
            row_copy = dict(row)
            row_copy['table_schema'] = schema
            row_copy['table_name'] = view_name
            intro.insert_gt_pk_metadata_full_row(schema, view_name, row_copy)
        intro.cursor.connection.commit()
        report.append({
            'view_created': {
                'schema': schema,
                'view': view_name,
                'pk_metadata_rows': len(gt_pk_rows),
            },
        })
    except Exception as ex:
        if intro:
            try:
                intro.cursor.connection.rollback()
            except Exception:
                pass
        report.append({
            'view_layer_skipped': {
                'export_id': layer_entry.get('export_id'),
                'layer': layer_label,
                'reason': 'create_view_failed',
                'message': _(
                    'View layer "%(layer)s" was not imported: could not create view '
                    '"%(schema)s"."%(view)s": %(error)s'
                ) % {
                    'layer': layer_label,
                    'schema': schema,
                    'view': view_name,
                    'error': str(ex),
                },
            },
        })
        LOG.warning(
            'Skipping view layer %s: could not create view %s.%s: %s',
            layer_label, schema, view_name, ex, exc_info=True,
        )
        return None
    finally:
        if intro:
            try:
                intro.close()
            except Exception:
                pass

    # Update source_name and name in the layer metadata so _import_postgis_definition_layer
    # uses the actual created view name (may include a numeric suffix from create_view_from_sql).
    ld_copy = dict(ld)
    ld_copy['source_name'] = view_name
    ld_copy['name'] = view_name
    # Override schema_name so _datastore_postgis_schema() in the publishing step
    # looks in the same schema where we just created the view.
    ld_copy['schema_name'] = schema
    entry_copy = dict(layer_entry)
    entry_copy['layer'] = ld_copy

    # Now the view exists in PostGIS — delegate GeoServer publishing + Django Layer creation.
    # Pass skip_layer_reuse=True: SQL view layers must always be published as a NEW
    # GeoServer/Django layer.  Never reuse an existing Layer object (even if one with the
    # same name exists from a previous import), because the view was just (re-)created and
    # needs its own fresh metadata record, style, and TOC entry.
    return _import_postgis_definition_layer(
        entry_copy,
        target_datastore,
        layer_group,
        server,
        username,
        import_permissions,
        id_map,
        report,
        server_id=server_id,
        group_reuse_state=group_reuse_state,
        skip_layer_reuse=True,
        extract_dir=extract_dir,
    )


def _import_definition_layer_entry(
    layer_entry,
    default_ws,
    server_id,
    layer_group,
    gs,
    username,
    import_permissions,
    id_map,
    report,
    ws_objs,
    datastore_map,
    connection_ds_cache,
    foreign_connection_map,
    group_reuse_state=None,
    extract_dir=None,
):
    """Import one definition-only layer; never abort the whole job on failure."""
    ld = layer_entry.get('layer') or {}
    layer_label = ld.get('title') or ld.get('name') or layer_entry.get('export_id')
    try:
        target_ds = _resolve_definition_datastore(
            ld,
            default_ws,
            server_id,
            ws_objs,
            datastore_map,
            connection_ds_cache,
            foreign_connection_map,
            username,
            report,
        )
        return _import_postgis_definition_layer(
            layer_entry,
            target_ds,
            layer_group,
            gs,
            username,
            import_permissions,
            id_map,
            report,
            server_id=server_id,
            group_reuse_state=group_reuse_state,
            extract_dir=extract_dir,
        )
    except Exception as ex:
        report.append({
            'definition_layer_skipped': {
                'export_id': layer_entry.get('export_id'),
                'layer': layer_label,
                'reason': 'import_failed',
                'error': str(ex),
                'message': _(
                    'Definition-only layer "%(layer)s" was not imported. '
                    'You can add it manually later.'
                ) % {'layer': layer_label},
            },
        })
        LOG.warning(
            'Skipping definition-only layer %s: %s',
            layer_label,
            ex,
            exc_info=True,
        )
        return None


def _style_legend_bytes(extract_dir, layer_entry, style_index, st):
    """Load packaged custom legend PNG for a style, if present in the ZIP."""
    if not extract_dir:
        return None
    candidates = []
    rel = st.get('custom_legend_file')
    eid = layer_entry.get('export_id')
    if rel and eid:
        candidates.append(package_path(extract_dir, 'symbology/layers', str(eid), rel))
    if eid:
        candidates.append(
            package_path(extract_dir, 'symbology/layers', str(eid), 'style_%d_legend.png' % style_index)
        )
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                with open(path, 'rb') as fh:
                    return fh.read()
            except OSError as exc:
                LOG.warning('Could not read packaged legend %s: %s', path, exc)
    return None


def _unique_style_name(server, ws_name, base):
    # Strip the workspace prefix from base before (re)adding it, so we never
    # end up with ws_foo_ws_foo_... in either the first attempt or the conflict loop.
    base_clean = (base or 'style')
    prefix = ws_name + '_'
    if base_clean.startswith(prefix):
        base_clean = base_clean[len(prefix):]
    name = (prefix + base_clean)[:210]
    i = 0
    salt = ''
    while server.getStyle(name) is not None:
        suffix = '_%d%s' % (i, salt)
        name = (prefix + base_clean)[: (210 - len(suffix))] + suffix
        i += 1
        if i % 1000 == 0:
            salt = '_' + get_random_string(3)
    return name


def _import_wms_cascading_layer(
    layer_entry, layer_group, gs, username, ws_objs, default_ws, id_map, report, server_id
):
    """
    Import a WMS cascading layer (type='e_WMS', external=False).

    Flow:
    1. Resolve workspace (same as exported, create if needed).
    2. Find or create the WMS datastore in GeoServer + Django model.
    3. Create the Django Layer record.
    4. Call GeoServer to publish the WMS layer from the datastore.
    """
    from gvsigol_services import utils as services_utils

    ld = layer_entry.get('layer') or {}
    layer_label = ld.get('title') or ld.get('name') or layer_entry.get('export_id')
    datastore = None
    lyr = None
    try:
        ws_name = ld.get('workspace_name') or default_ws
        workspace = _resolve_workspace_for_import(server_id, ws_name, ws_objs, username, report)
        if workspace is None:
            raise ValueError(_('Could not resolve workspace "%(ws)s" for WMS cascading layer "%(layer)s"') % {
                'ws': ws_name, 'layer': layer_label,
            })

        ds_base = ld.get('datastore_name') or ('wms_' + (ld.get('name') or 'layer'))
        # Ensure unique datastore name in BOTH the Django model AND GeoServer.
        # A previous failed import may have left an orphaned GeoServer store, so
        # checking only the Django model is not enough.
        ds_name = ds_base
        ds_counter = 1
        ds_salt = ''
        while (
            Datastore.objects.filter(workspace=workspace, name=ds_name).exists()
            or gs.datastore_exists(workspace.name, ds_name)
        ):
            ds_name = '%s_%d%s' % (ds_base, ds_counter, ds_salt)
            ds_counter += 1
            if ds_counter % 1000 == 0:
                ds_salt = '_' + get_random_string(3)

        conn_params = ld.get('datastore_connection_params') or '{}'
        conn_params, creds_removed = strip_masked_credentials(conn_params)
        if creds_removed:
            report.append({
                'warning': _(
                    'WMS cascading layer "%(layer)s": the package does not include the '
                    'service credentials. The store was created without them; enter them '
                    'again in the datastore settings if the service requires them.'
                ) % {'layer': layer_label},
            })

        # Create the WMS store (GeoServer + Django model)
        datastore = services_utils.add_datastore(
            workspace, 'e_WMS', ds_name, ld.get('abstract') or '', conn_params, username
        )
        if datastore is not None:
            record('datastore', id=datastore.id)
        if datastore is None:
            raise RuntimeError(
                _('Could not create WMS datastore "%(ds)s" for layer "%(layer)s". '
                  'Check that the WMS URL is accessible from this server.')
                % {'ds': ds_name, 'layer': layer_label}
            )

        source_name = ld.get('source_name') or ld.get('name') or ''
        # For e_WMS layers, Layer.name == GeoServer resource name, so we need a
        # name that is unique in BOTH the Django layer_group AND the GeoServer
        # workspace.  source_name is kept as the WMS nativeName (the actual
        # layer name in the remote WMS service) and must not change.
        base_name = ld.get('name') or source_name
        layer_name = base_name
        counter = 1
        salt = ''
        while (
            Layer.objects.filter(name=layer_name, layer_group=layer_group).exists()
            or gs.resource_exists(workspace.name, layer_name)
        ):
            layer_name = '%s_%d%s' % (base_name, counter, salt)
            counter += 1
            if counter % 1000 == 0:
                salt = '_' + get_random_string(3)
        if layer_name != base_name:
            report.append({'warning': _(
                'WMS cascading layer "%(orig)s" already exists in workspace "%(ws)s"; '
                'importing as "%(new)s".'
            ) % {'orig': base_name, 'ws': workspace.name, 'new': layer_name}})

        # Publish on GeoServer BEFORE saving the Django Layer so that if this
        # fails we do not leave a dangling Layer record in the database that
        # would make the layer appear in the project despite the import error.
        # native_name=source_name keeps the link to the actual remote WMS layer.
        gs.createResource(workspace, datastore, layer_name, ld.get('title') or layer_name, native_name=source_name)

        lyr = Layer(
            datastore=datastore,
            layer_group=layer_group,
            name=layer_name,
            title=ld.get('title') or layer_name,
            abstract=ld.get('abstract'),
            type='e_WMS',
            external=False,
            public=ld.get('public', False),
            visible=ld.get('visible', False),
            queryable=ld.get('queryable', True),
            cached=ld.get('cached', False),
            single_image=ld.get('single_image', False),
            vector_tile=False,
            allow_download=ld.get('allow_download', False),
        allow_calculated_fields=ld.get('allow_calculated_fields', False),
            time_enabled=ld.get('time_enabled', False),
            time_enabled_field=ld.get('time_enabled_field'),
            time_enabled_endfield=ld.get('time_enabled_endfield'),
            time_presentation=ld.get('time_presentation'),
            time_resolution_year=ld.get('time_resolution_year') or 0,
            time_resolution_month=ld.get('time_resolution_month') or 0,
            time_resolution_week=ld.get('time_resolution_week') or 0,
            time_resolution_day=ld.get('time_resolution_day') or 0,
            time_resolution_hour=ld.get('time_resolution_hour') or 0,
            time_resolution_minute=ld.get('time_resolution_minute') or 0,
            time_resolution_second=ld.get('time_resolution_second') or 0,
            time_default_value_mode=ld.get('time_default_value_mode'),
            time_default_value=ld.get('time_default_value'),
            time_resolution=ld.get('time_resolution'),
            order=ld.get('order') or 100,
            created_by=username,
            conf=ld.get('conf'),
            detailed_info_enabled=ld.get('detailed_info_enabled', True),
            detailed_info_button_title=ld.get('detailed_info_button_title'),
            detailed_info_html=ld.get('detailed_info_html'),
            timeout=ld.get('timeout') or 30000,
            native_srs=ld.get('native_srs') or 'EPSG:4326',
            native_extent=ld.get('native_extent') or '-180,-90,180,90',
            latlong_extent=ld.get('latlong_extent') or '-180,-90,180,90',
            source_name=source_name,
            real_time=ld.get('real_time', False),
            update_interval=ld.get('update_interval') or 60000,
            featureapi_endpoint=ld.get('featureapi_endpoint') or '/api/v1',
        )
        lyr.save()
        detailed_info_utils.save_data(lyr, ld.get('detailed_info'))
        record('layer', id=lyr.id)

        try:
            gs.updateThumbnail(lyr, 'create')
        except Exception as _thumb_exc:
            LOG.warning(
                '_import_wms_cascading_layer: could not create thumbnail for %s: %s',
                lyr.name, _thumb_exc,
            )

        core_utils.toc_add_layer(lyr)
        gs.createOrUpdateGeoserverLayerGroup(lyr.layer_group)

        # Same as vector/raster import: cached layers need fresh wmts_options for
        # the new workspace:layer name. Without this the viewer falls back to a
        # synthetic tile grid and GWC returns 400 for GetTile requests.
        if lyr.cached:
            gs.reload_master()
            try:
                from gvsigol_services.tasks import update_internal_wmts_layer_options
                update_internal_wmts_layer_options(lyr)
            except Exception as _wmts_exc:
                LOG.warning(
                    'Could not update WMTS options for cached WMS cascading layer %s: %s',
                    lyr.name, _wmts_exc,
                )

        id_map[layer_entry['export_id']] = lyr.id
        report.append({'wms_cascading_imported': {'layer': lyr.name, 'datastore': datastore.name}})
        return lyr
    except Exception as ex:
        LOG.warning('WMS cascading layer import failed for "%s": %s', layer_label, ex, exc_info=True)
        # Roll back any partially-created Django objects so the layer does not
        # appear in the project when the import actually failed.
        if lyr is not None and lyr.pk:
            try:
                lyr.delete()
            except Exception:
                pass
        if datastore is not None and datastore.pk:
            # Also delete the GeoServer store to avoid leaving an orphaned store
            # that would block a future re-import with the same name.
            try:
                gs.deleteDatastore(datastore.workspace, datastore, False)
            except Exception:
                pass
            try:
                datastore.delete()
            except Exception:
                pass
        report.append({
            'wms_cascading_error': {
                'export_id': layer_entry.get('export_id'),
                'layer': layer_label,
                'error': str(ex),
            },
        })
        return None


def _import_external_layer(layer_entry, layer_group, username, id_map, report):
    ld = layer_entry['layer']
    lyr = Layer(
        external=True,
        external_params=ld.get('external_params'),
        datastore=None,
        layer_group=layer_group,
        name=_unique_layer_name_external(layer_group, ld.get('name')),
        title=ld.get('title'),
        abstract=ld.get('abstract'),
        type=ld.get('type') or 'e_WMS',
        public=ld.get('public', False),
        visible=ld.get('visible', False),
        queryable=ld.get('queryable', True),
        cached=ld.get('cached', False),
        single_image=ld.get('single_image', False),
        vector_tile=ld.get('vector_tile', False),
        allow_download=ld.get('allow_download', False),
        allow_calculated_fields=ld.get('allow_calculated_fields', False),
        time_enabled=ld.get('time_enabled', False),
        time_enabled_field=ld.get('time_enabled_field'),
        time_enabled_endfield=ld.get('time_enabled_endfield'),
        time_presentation=ld.get('time_presentation'),
        time_resolution_year=ld.get('time_resolution_year') or 0,
        time_resolution_month=ld.get('time_resolution_month') or 0,
        time_resolution_week=ld.get('time_resolution_week') or 0,
        time_resolution_day=ld.get('time_resolution_day') or 0,
        time_resolution_hour=ld.get('time_resolution_hour') or 0,
        time_resolution_minute=ld.get('time_resolution_minute') or 0,
        time_resolution_second=ld.get('time_resolution_second') or 0,
        time_default_value_mode=ld.get('time_default_value_mode'),
        time_default_value=ld.get('time_default_value'),
        time_resolution=ld.get('time_resolution'),
        order=ld.get('order') or 100,
        created_by=username,
        conf=ld.get('conf'),
        detailed_info_enabled=ld.get('detailed_info_enabled', True),
        detailed_info_button_title=ld.get('detailed_info_button_title'),
        detailed_info_html=ld.get('detailed_info_html'),
        timeout=ld.get('timeout') or 30000,
        native_srs=ld.get('native_srs') or 'EPSG:4326',
        native_extent=ld.get('native_extent') or '-180,-90,180,90',
        latlong_extent=ld.get('latlong_extent') or '-180,-90,180,90',
        source_name=ld.get('source_name'),
        real_time=ld.get('real_time', False),
        update_interval=ld.get('update_interval') or 60000,
        featureapi_endpoint=ld.get('featureapi_endpoint') or '/api/v1',
    )
    lyr.save()
    detailed_info_utils.save_data(lyr, ld.get('detailed_info'))
    record('layer', id=lyr.id)
    id_map[layer_entry['export_id']] = lyr.id
    report.append({'imported': 'external', 'layer': lyr.name})
    return lyr


def _build_source_layer_id_index(snapshot):
    """Map source Layer.pk -> package export_id for default/overview resolution."""
    index = {}
    for group in snapshot.get('layer_groups', []):
        for layer_entry in group.get('layers', []):
            src_id = layer_entry.get('source_layer_id')
            eid = layer_entry.get('export_id')
            if src_id is not None and eid:
                index[src_id] = eid
    return index


def _resolve_default_baselayer_export_id(plg, group_layers, source_id_index):
    """Resolve default base layer export_id (current + legacy package formats)."""
    eid = plg.get('default_baselayer_export_id')
    if eid:
        return eid

    for layer_entry in group_layers:
        if layer_entry.get('is_default_baselayer'):
            return layer_entry['export_id']

    legacy_pk = plg.get('default_baselayer')
    if legacy_pk is None:
        return None
    try:
        legacy_pk = int(legacy_pk)
    except (TypeError, ValueError):
        return None

    eid = source_id_index.get(legacy_pk)
    if eid:
        return eid

    if plg.get('baselayer_group') and group_layers:
        LOG.warning(
            'Legacy package: could not map default_baselayer pk %s; using first layer in base group',
            legacy_pk,
        )
        return group_layers[0]['export_id']
    return None


def _resolve_layer_overview_export_id(pdata, source_id_index):
    eid = pdata.get('layer_overview_export_id')
    if eid:
        return eid
    raw = pdata.get('layer_overview')
    if raw in (None, ''):
        return None
    try:
        legacy_pk = int(raw)
    except (TypeError, ValueError):
        return None
    return source_id_index.get(legacy_pk)


def _unique_layer_name_external(layer_group, base):
    name = base or 'layer'
    i = 1
    salt = ''
    while Layer.objects.filter(name=name, layer_group=layer_group).exists():
        name = (base or 'layer') + '_' + str(i) + salt
        i += 1
        if i % 1000 == 0:
            salt = '_' + get_random_string(3)
    return name


def _import_raster_layer(
    layer_entry, layer_group, extract_dir, server_id, ws_objs, default_ws,
    gs, username, id_map, report, job_id, import_permissions=False,
):
    """
    Copy raster bundle from the extracted package directly into the raster import root
    (no subdirectory), resolving name conflicts by appending _1, _2, ... to the stem.
    Then create a GeoTIFF datastore+coverage in GeoServer, register a Layer in DB,
    and record the new id in id_map.
    """
    ld = layer_entry['layer']
    bundle = layer_entry.get('raster_bundle') or {}
    lt = layer_entry.get('layer_type') or ld.get('type') or 'c_GeoTIFF'
    eid = layer_entry.get('export_id')

    raster_root = _raster_import_root()
    os.makedirs(raster_root, exist_ok=True)

    # Determine primary file name from bundle, fall back to first file
    primary_name = bundle.get('primary') or ''
    if not primary_name:
        for fi in bundle.get('files', []):
            candidate = os.path.basename(fi.get('path_in_zip', ''))
            if candidate.lower().endswith(('.tif', '.tiff', '.img', '.nc', '.jpg', '.png')):
                primary_name = candidate
                break
        if not primary_name and bundle.get('files'):
            primary_name = os.path.basename(bundle['files'][0]['path_in_zip'])

    if not primary_name:
        report.append({'raster_import_error': 'no_primary_file', 'export_id': eid, 'layer': ld.get('name')})
        LOG.error('_import_raster_layer: no primary file found for layer %s (export_id=%s)', ld.get('name'), eid)
        return None

    p_stem, p_ext = os.path.splitext(primary_name)
    bundle_names = [
        os.path.basename(fi.get('path_in_zip', '')) for fi in bundle.get('files', [])
    ]

    # Nombre libre para el principal Y todos sus auxiliares: antes solo se
    # comprobaba el principal y un x.tif.aux.xml del paquete podía sobrescribir
    # el de otro ráster del destino.
    def _targets(stem):
        new_primary = stem + p_ext
        return {
            n: renamed_sidecar(n, primary_name, new_primary) for n in bundle_names if n
        }

    new_stem = p_stem
    counter = 1
    while any(os.path.exists(os.path.join(raster_root, t)) for t in _targets(new_stem).values()):
        new_stem = '%s_%d' % (p_stem, counter)
        counter += 1
    target_names = _targets(new_stem)
    if new_stem != p_stem:
        report.append({
            'raster_renamed': {
                'layer': ld.get('name'),
                'from': primary_name,
                'to': new_stem + p_ext,
            },
        })

    copied = []
    for fi in bundle.get('files', []):
        src = package_path(extract_dir, fi['path_in_zip'])
        if not os.path.isfile(src):
            LOG.warning('_import_raster_layer: bundle file not found: %s', src)
            continue
        orig_basename = os.path.basename(fi['path_in_zip'])
        new_basename = target_names.get(orig_basename, orig_basename)
        dst = os.path.join(raster_root, new_basename)
        if os.path.exists(dst):
            # Fichero del paquete que no es auxiliar del principal y ya existe:
            # nunca se sobrescribe un fichero del destino.
            report.append({
                'warning': _(
                    'Raster layer "%(layer)s": file "%(file)s" already exists on this '
                    'server and was not overwritten.'
                ) % {'layer': ld.get('name'), 'file': new_basename},
            })
            continue
        record('file', path=dst)
        shutil.copy2(src, dst)
        copied.append(dst)

    if not copied:
        report.append({'raster_import_error': 'no_files_copied', 'export_id': eid, 'layer': ld.get('name')})
        LOG.error('_import_raster_layer: no files copied for layer %s (export_id=%s)', ld.get('name'), eid)
        return None

    primary_path = os.path.join(raster_root, new_stem + p_ext)
    if not os.path.isfile(primary_path):
        primary_path = copied[0]

    LOG.info(
        '_import_raster_layer: copied %d file(s) for layer %s -> %s',
        len(copied), ld.get('name'), primary_path,
    )

    ws_name = ld.get('workspace_name') or default_ws
    try:
        ws_obj = _resolve_workspace_for_import(server_id, ws_name, ws_objs, username, report)
    except Exception as exc:
        report.append({'raster_import_error': str(exc), 'layer': ld.get('name'), 'step': 'workspace'})
        LOG.error('_import_raster_layer: workspace error for %s: %s', ld.get('name'), exc, exc_info=True)
        return None

    base_ds_name = ld.get('datastore_name') or ld.get('name') or 'raster'
    ds_name = base_ds_name
    counter = 1
    while Datastore.objects.filter(workspace=ws_obj, name=ds_name).exists():
        ds_name = '%s_%d' % (base_ds_name, counter)
        counter += 1

    # GeoServer URL: file:///absolute/path/to/primary.tif
    tif_url = 'file://' + primary_path.replace(os.sep, '/')
    conn_params = json.dumps({'url': tif_url})
    LOG.info('_import_raster_layer: creating datastore %s with url=%s', ds_name, tif_url)
    try:
        ds_obj = services_utils.add_datastore(
            ws_obj, lt, ds_name, ld.get('abstract') or ds_name, conn_params, username
        )
        if not ds_obj:
            raise RuntimeError('add_datastore returned None')
        record('datastore', id=ds_obj.id)
    except Exception as exc:
        LOG.error('_import_raster_layer: create_datastore failed for %s: %s', ld.get('name'), exc, exc_info=True)
        report.append({'raster_import_error': str(exc), 'layer': ld.get('name'), 'step': 'create_datastore'})
        return None

    base_layer_name = ld.get('name') or ds_name
    layer_name = base_layer_name
    counter = 1
    try:
        while gs.resource_exists(ws_obj.name, layer_name):
            layer_name = '%s_%d' % (base_layer_name, counter)
            counter += 1
        record('gs_resource', workspace=ws_obj.name, store=ds_obj.name, name=layer_name)
        gs.createCoverage(ws_obj, ds_obj, layer_name, ld.get('title') or layer_name)
    except Exception as exc:
        LOG.error('_import_raster_layer: createCoverage failed for %s: %s', ld.get('name'), exc, exc_info=True)
        report.append({'raster_import_error': str(exc), 'layer': ld.get('name'), 'step': 'create_coverage'})
        return None

    lyr = Layer(
        external=False,
        datastore=ds_obj,
        layer_group=layer_group,
        name=layer_name,
        title=ld.get('title'),
        abstract=ld.get('abstract'),
        type=lt,
        public=ld.get('public', False),
        visible=ld.get('visible', False),
        queryable=ld.get('queryable', False),
        cached=ld.get('cached', False),
        single_image=ld.get('single_image', False),
        vector_tile=ld.get('vector_tile', False),
        allow_download=ld.get('allow_download', False),
        allow_calculated_fields=ld.get('allow_calculated_fields', False),
        time_enabled=ld.get('time_enabled', False),
        time_enabled_field=ld.get('time_enabled_field') or '',
        time_enabled_endfield=ld.get('time_enabled_endfield') or '',
        time_presentation=ld.get('time_presentation') or '',
        time_resolution_year=ld.get('time_resolution_year'),
        time_resolution_month=ld.get('time_resolution_month'),
        time_resolution_week=ld.get('time_resolution_week'),
        time_resolution_day=ld.get('time_resolution_day'),
        time_resolution_hour=ld.get('time_resolution_hour'),
        time_resolution_minute=ld.get('time_resolution_minute'),
        time_resolution_second=ld.get('time_resolution_second'),
        time_default_value_mode=ld.get('time_default_value_mode') or '',
        time_default_value=ld.get('time_default_value') or '',
        time_resolution=ld.get('time_resolution') or '',
        conf=ld.get('conf') or '',
        detailed_info_enabled=ld.get('detailed_info_enabled', False),
        detailed_info_button_title=ld.get('detailed_info_button_title') or '',
        detailed_info_html=ld.get('detailed_info_html') or '',
        timeout=ld.get('timeout'),
        real_time=ld.get('real_time', False),
        update_interval=ld.get('update_interval'),
        featureapi_endpoint=ld.get('featureapi_endpoint') or '',
        created_by=username,
        order=ld.get('order') or 1,
        native_srs=ld.get('native_srs'),
        native_extent=ld.get('native_extent'),
        latlong_extent=ld.get('latlong_extent'),
    )
    lyr.save()
    detailed_info_utils.save_data(lyr, ld.get('detailed_info'))
    record('layer', id=lyr.id)

    # Always set GeoServer ACL rules so the layer's public flag is respected.
    try:
        _admin_role = auth_backend.get_admin_role()
        _read_roles = [_admin_role]
        _write_roles = [_admin_role]
        if import_permissions:
            for row in layer_entry.get('permissions', {}).get('read_roles', []):
                _ensure_role_exists(row['role'])
                LayerReadRole(layer=lyr, role=row['role'], filtered=row.get('filtered', False), external=row.get('external', False)).save()
                _read_roles.append(row['role'])
            for row in layer_entry.get('permissions', {}).get('write_roles', []):
                _ensure_role_exists(row['role'])
                LayerWriteRole(layer=lyr, role=row['role'], filtered=row.get('filtered', False), external=row.get('external', False)).save()
                _write_roles.append(row['role'])
            for row in layer_entry.get('permissions', {}).get('manage_roles', []):
                _ensure_role_exists(row['role'])
                LayerManageRole(layer=lyr, role=row['role']).save()
        gs.setLayerDataRules(lyr, _read_roles, _write_roles)
        _apply_datastore_roles(lyr.datastore, layer_entry, import_permissions)
    except Exception as _acl_exc:
        LOG.warning('Could not set ACL rules for raster layer %s: %s', lyr.name, _acl_exc)

    if eid:
        id_map[eid] = lyr.id
    LOG.info(
        '_import_raster_layer: published layer=%s datastore=%s path=%s',
        lyr.name, ds_name, primary_path,
    )
    report.append({'raster_layer_published': {
        'layer': lyr.name,
        'datastore': ds_name,
        'primary_path': primary_path,
        'files_copied': len(copied),
    }})

    # Apply exported styles (SLD) to the raster layer
    server_obj = gs  # gs is already the server object
    default_done = False
    for i, st in enumerate(layer_entry.get('styles', [])):
        if str(st.get('name') or '').endswith('__tmp'):
            continue  # vista previa exportada por versiones anteriores: no es un estilo de la capa
        raw = st.get('sld')
        if isinstance(raw, bytes):
            sld_text = raw.decode('utf-8', errors='replace')
        else:
            sld_text = raw or ''
        sld_text = sld_text.strip()
        if not sld_text:
            continue
        style_name = _unique_style_name(
            server_obj, ws_obj.name, st.get('name') or ('raster_imported_%d' % i)
        )
        is_def = bool(st.get('is_default')) and not default_done
        if _import_layer_style(
            server_obj, lyr, style_name, is_def, sld_text,
            st.get('type'), st.get('title'),
            _style_legend_bytes(extract_dir, layer_entry, i, st),
            report, style_entry=st,
        ):
            default_done = default_done or is_def

    try:
        gs.updateThumbnail(lyr, 'create')
    except Exception as _thumb_exc:
        LOG.warning('_import_raster_layer: could not create thumbnail for %s: %s', lyr.name, _thumb_exc)

    core_utils.toc_add_layer(lyr)
    gs.createOrUpdateGeoserverLayerGroup(lyr.layer_group)

    # Same as vector import: cached layers need fresh wmts_options for the new
    # workspace:layer name. Without this the viewer falls back to a synthetic
    # tile grid and GWC returns 400 for GetTile requests.
    if lyr.cached:
        gs.reload_master()
        try:
            from gvsigol_services.tasks import update_internal_wmts_layer_options
            update_internal_wmts_layer_options(lyr)
        except Exception as _wmts_exc:
            LOG.warning(
                'Could not update WMTS options for cached raster layer %s: %s',
                lyr.name, _wmts_exc,
            )

    return lyr


def _tools_to_json(tools):
    """Serialize tool definitions; AppConfig.verbose_name may be gettext_lazy."""
    from django.core.serializers.json import DjangoJSONEncoder
    return json.dumps(tools, cls=DjangoJSONEncoder)


def _resolve_import_tools(raw_tools_json, report):
    """Merge exported tool states with the tools available on this server.

    * If ``raw_tools_json`` is None/empty the package was exported without tool
      configuration (checkbox unchecked) → return the standard default tool set:
      all core tools enabled, all plugin tools disabled — exactly what a brand-new
      project gets.
    * For each tool in the package (checkbox checked):
        - If it exists on this server: apply the exported ``checked`` state.
        - If it does NOT exist: add a warning to *report* and skip it.
    * Tools present on this server but absent from the package keep their
      default state (core tools enabled, plugin tools disabled).

    Hidden plugins (settings.HIDDEN_PROJECT_TOOLS) are always enabled.

    Returns a JSON string suitable for ``Project.tools``.
    """
    from gvsigol_core.utils import get_available_tools, normalize_project_tools

    if not raw_tools_json:
        # No tool configuration exported → use the same defaults as a new project:
        # core tools all enabled, plugin tools all disabled.
        return _tools_to_json(normalize_project_tools(get_available_tools(core_enabled=True, plugin_enabled=False)))

    try:
        exported = json.loads(raw_tools_json) if isinstance(raw_tools_json, str) else raw_tools_json
    except Exception:
        return _tools_to_json(normalize_project_tools(get_available_tools(core_enabled=True, plugin_enabled=False)))
    if not isinstance(exported, list):
        return _tools_to_json(normalize_project_tools(get_available_tools(core_enabled=True, plugin_enabled=False)))

    # Build two views: one with plugin tools disabled (used for "not in export" fallback)
    # and one with all tools enabled (used as metadata source for display properties).
    available_full = normalize_project_tools(get_available_tools(core_enabled=True, plugin_enabled=True))
    available_defaults = normalize_project_tools(get_available_tools(core_enabled=True, plugin_enabled=False))
    available_map = {t['name']: t for t in available_full}
    defaults_map = {t['name']: t for t in available_defaults}
    exported_map = {t['name']: t for t in exported if isinstance(t, dict) and t.get('name')}

    merged = []
    for name, avail_tool in available_map.items():
        if name in exported_map:
            # Tool was exported: honour the exported checked state.
            entry = dict(avail_tool)
            entry['checked'] = bool(exported_map[name].get('checked', avail_tool.get('checked', False)))
            merged.append(entry)
        else:
            # Tool is installed on this server but was NOT in the export package
            # (e.g. plugin not installed on the source server).
            # Apply default: core tools enabled, plugin tools disabled — same as a new project.
            default_tool = defaults_map.get(name)
            merged.append(default_tool if default_tool is not None else avail_tool)

    for name in exported_map:
        if name not in available_map:
            LOG.warning('Tool "%s" from package is not installed on this server; skipping.', name)
            report.append({'tool_not_installed': name})

    # Plugins ocultos (APIs, autenticación...): siempre activos aunque el paquete diga lo contrario.
    return _tools_to_json(normalize_project_tools(merged))


def build_imported_toc(old_toc, groups):
    """Construye el toc_order del proyecto importado.

    old_toc: toc_order del paquete (claves = nombres del origen).
    groups: [{'old_name', 'name', 'title', 'layers': [{'old_name', 'name', 'title'}],
              'extra_layers': [{'name', 'title'}]}] en el orden del paquete.

    Se conserva el orden del origen (valores 'order' del toc antiguo) con los
    nombres nuevos. Las capas que no venían en el paquete (grupos reutilizados)
    van detrás. Antes se renombraban claves sobre el toc ya tocado por
    toc_add_layer, y una capa renombrada (x → x_1) podía quedarse con el orden
    de otra o al final.
    """
    old_toc = old_toc if isinstance(old_toc, dict) else {}
    new_toc = {}
    for gi, g in enumerate(groups):
        old_g = old_toc.get(g.get('old_name')) or {}
        try:
            g_order = int(old_g.get('order'))
        except (TypeError, ValueError):
            g_order = (gi + 1) * 1000
        old_layers = old_g.get('layers') or {}
        entry = new_toc.get(g['name'])
        if entry is None:
            entry = {k: v for k, v in old_g.items() if k not in ('layers',)}
            entry.update({'name': g['name'], 'title': g.get('title'), 'order': g_order, 'layers': {}})
            new_toc[g['name']] = entry
        layers = entry['layers']
        for li, lyr in enumerate(g.get('layers') or []):
            old_l = old_layers.get(lyr.get('old_name')) or {}
            try:
                order = int(old_l.get('order'))
            except (TypeError, ValueError):
                order = g_order + li + 1
            new_l = dict(old_l)
            new_l.update({'name': lyr['name'], 'title': lyr.get('title'), 'order': order})
            layers[lyr['name']] = new_l
        next_order = max([v.get('order') or 0 for v in layers.values()] + [entry['order']])
        for lyr in g.get('extra_layers') or []:
            if lyr['name'] in layers:
                continue
            next_order += 1
            layers[lyr['name']] = {'name': lyr['name'], 'title': lyr.get('title'), 'order': next_order}
    return new_toc


def _remap_toc_order(project, snapshot, id_map, group_plgs=None):
    """Rehace toc_order con los grupos y capas creados (ver build_imported_toc).

    group_plgs: [(grupo del paquete, pk de su ProjectLayerGroup)] en orden.
    """
    try:
        old_toc = json.loads(project.toc_order) if project.toc_order else {}
    except Exception:
        old_toc = {}
    if group_plgs is None:
        plgs = list(project.projectlayergroup_set.order_by('id'))
        group_plgs = list(zip(snapshot.get('layer_groups', []), [p.pk for p in plgs]))
    groups = []
    seen_lg = set()
    for group, plg_pk in group_plgs:
        plg = ProjectLayerGroup.objects.filter(pk=plg_pk).select_related('layer_group').first()
        if plg is None:
            continue  # eliminado al enlazar un grupo compartido: lo cubre otra fila
        lg = plg.layer_group
        seen_lg.add(lg.id)
        layers = []
        used = set()
        for entry in group.get('layers', []):
            new_id = id_map.get(entry.get('export_id'))
            if not new_id:
                continue
            lyr = Layer.objects.filter(id=new_id, layer_group_id=lg.id).only('id', 'name', 'title').first()
            if lyr is None:
                continue
            used.add(lyr.id)
            layers.append({
                'old_name': (entry.get('layer') or {}).get('name'),
                'name': lyr.name,
                'title': lyr.title,
            })
        extra = [
            {'name': l.name, 'title': l.title}
            for l in Layer.objects.filter(layer_group_id=lg.id).exclude(id__in=used).order_by('order', 'id')
        ]
        groups.append({
            'old_name': (group.get('layer_group') or {}).get('name'),
            'name': lg.name,
            'title': lg.title,
            'layers': layers,
            'extra_layers': extra,
        })
    # Grupos compartidos enlazados al reutilizar definiciones (sin grupo propio en el paquete).
    for plg in project.projectlayergroup_set.select_related('layer_group').order_by('id'):
        if plg.layer_group_id in seen_lg:
            continue
        seen_lg.add(plg.layer_group_id)
        groups.append({
            'old_name': plg.layer_group.name,
            'name': plg.layer_group.name,
            'title': plg.layer_group.title,
            'layers': [],
            'extra_layers': [
                {'name': l.name, 'title': l.title}
                for l in Layer.objects.filter(layer_group_id=plg.layer_group_id).order_by('order', 'id')
            ],
        })
    project.toc_order = json.dumps(build_imported_toc(old_toc, groups))
    project.save(update_fields=['toc_order'])


def _package_from_this_server(job):
    """True si el paquete se exportó desde este mismo servidor (misma BASE_URL)."""
    manifest = job.manifest_json or {}
    src = (manifest.get('source_base_url') or '').strip().rstrip('/')
    here = (getattr(settings, 'BASE_URL', '') or '').strip().rstrip('/')
    return bool(src) and src == here


# Restos de una capa que se omite sin llegar a crear su fila Layer: se borran
# para no dejar tablas, vistas, recursos de GeoServer ni ficheros huérfanos.
_LEFTOVER_KINDS = frozenset({'table', 'view', 'gs_resource', 'file'})
# Al deshacer una sola capa se conservan: otras capas los tienen en caché.
_SHARED_KINDS = frozenset({'workspace', 'datastore'})


def _ledger_mark():
    from gvsigol_core.project_package.ledger import current

    ledger = current()
    return ledger.mark() if ledger else 0


def _check_import_cancelled(job):
    """Lanza ImportCancelled si el usuario ha pedido cancelar este trabajo."""
    wiz = ProjectPackageImportJob.objects.filter(pk=job.pk).values_list('wizard_json', flat=True).first()
    if isinstance(wiz, dict) and wiz.get('cancel_requested'):
        raise ImportCancelled(_('Import cancelled by the user.'))


def _rollback_failed_layer(layer_entry, mark, exc, report):
    from gvsigol_core.project_package.ledger import current

    ld = layer_entry.get('layer') or {}
    label = ld.get('title') or ld.get('name') or layer_entry.get('export_id')
    LOG.warning('Package import: layer %s failed, rolling it back: %s', label, exc, exc_info=True)
    ledger = current()
    errors = ledger.rollback(mark, keep_kinds=_SHARED_KINDS) if ledger else []
    report.append({
        'layer_failed': {
            'export_id': layer_entry.get('export_id'),
            'layer': label,
            'error': str(exc),
            'rollback_errors': errors[:10],
        },
        'warning': _('Layer "%(layer)s" could not be imported and was left out: %(error)s')
        % {'layer': label, 'error': str(exc)},
    })


def _cleanup_skipped_layer_leftovers(layer_entry, mark, id_map, report):
    from gvsigol_core.project_package.ledger import current

    ledger = current()
    if not ledger or layer_entry.get('export_id') in id_map:
        return
    kinds = ledger.kinds_since(mark)
    if 'layer' in kinds or not (kinds & _LEFTOVER_KINDS):
        return
    errors = ledger.rollback(mark, only_kinds=_LEFTOVER_KINDS)
    report.append({
        'skipped_layer_cleaned': {
            'export_id': layer_entry.get('export_id'),
            'rollback_errors': errors[:10],
        },
    })


def commit_job(job: ProjectPackageImportJob, username, progress_cb=None):
    """Importa el paquete registrando todo lo que crea para poder deshacerlo."""
    server_id = (job.wizard_json or {}).get('target_server_id')
    token = _RELATIONS.set({'packaged': set(), 'loaded': {}})
    agg_token = _DEFERRED_AGGREGATION_STYLES.set([])
    try:
        with ImportLedger(server_id=server_id):
            return _commit_job_body(job, username, progress_cb=progress_cb)
    finally:
        _DEFERRED_AGGREGATION_STYLES.reset(agg_token)
        _RELATIONS.reset(token)


# ── Tablas y vistas del paquete → nombre con el que se han creado ──────────
# Las vistas se reescriben con estos nombres (una tabla puede cargarse como x_1
# o en otro esquema). 'packaged' son las relaciones que trae el paquete con sus
# datos; si una vista lee una de ellas que no se ha cargado, no se crea.
_RELATIONS = ContextVar('project_package_relations', default=None)
# Estilos AG/MS pendientes hasta que estén todas las capas (_flush_aggregation_styles)
_DEFERRED_AGGREGATION_STYLES = ContextVar('project_package_aggregation_styles', default=None)


def _loaded_relation(schema, name):
    """(esquema, tabla) con que se cargó una tabla del paquete, o None."""
    state = _RELATIONS.get()
    if state is None:
        return None
    return state['loaded'].get(_relation_key(schema, name))


def _apply_imported_extras(snapshot, project, id_map, username, report, shared_view_ids):
    """Pasada final: extras de capas y proyecto (extras.py) e ids de las vistas compartidas.

    Los extras de capa solo se aplican a capas que ha creado esta importación
    (las del registro); las reutilizadas del destino no se tocan.
    """
    from django.contrib.auth.models import User

    from gvsigol_core.project_package.extras import (
        apply_layer_extras,
        apply_project_extras,
        remap_shared_view_state,
    )
    from gvsigol_core.project_package.ledger import current as _current_ledger

    ledger = _current_ledger()
    created_layers = {
        data.get('id') for kind, data in (ledger.entries if ledger else []) if kind == 'layer'
    }
    user = User.objects.filter(username=username).first() if username else None
    source_to_target = {}
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            lid = id_map.get(entry.get('export_id'))
            src_id = entry.get('source_layer_id')
            if lid and isinstance(src_id, int):
                source_to_target[src_id] = lid
            if not lid or lid not in created_layers or not entry.get('extras'):
                continue
            lyr = Layer.objects.filter(id=lid).first()
            if lyr is not None:
                apply_layer_extras(entry, lyr, user, report, relation_resolver=_loaded_relation)
    apply_project_extras(snapshot.get('project_extras'), project, id_map, username, report)
    for sv in SharedView.objects.filter(id__in=shared_view_ids):
        new_state = remap_shared_view_state(sv.state, source_to_target)
        if new_state != sv.state:
            sv.state = new_state
            sv.save(update_fields=['state'])


def _apply_plugin_data(snapshot, project, ctx):
    """Datos de plugins (hooks.py): solo capas creadas por esta importación y el proyecto."""
    from gvsigol_core.project_package.ledger import current as _current_ledger

    ledger = _current_ledger()
    ctx.created_layer_ids = {
        data.get('id') for kind, data in (ledger.entries if ledger else []) if kind == 'layer'
    }
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            lid = ctx.layer_ids.get(entry.get('export_id'))
            src_id = entry.get('source_layer_id')
            if lid and isinstance(src_id, int):
                ctx.source_layer_ids[src_id] = lid
    plugin_hooks.import_all(snapshot, project, ctx)


def _relation_key(schema, name):
    return ((schema or 'public').strip(), (name or '').strip())


def _note_packaged_relations(snapshot):
    state = _RELATIONS.get()
    if state is None:
        return
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            ld = entry.get('layer') or {}
            if _is_view_sql_layer_entry(entry):
                vd = entry.get('view_sql_definition') or {}
                state['packaged'].add(_relation_key(
                    vd.get('schema') or ld.get('schema_name'),
                    vd.get('view_name') or ld.get('source_name') or ld.get('name'),
                ))
            elif entry.get('vector_gpkg') and not _is_model_public_layer_entry(entry):
                # Las tablas modelo de public existen en el destino aunque no se carguen.
                state['packaged'].add(_relation_key(
                    ld.get('schema_name'), ld.get('source_name') or ld.get('name'),
                ))


def _note_relation(src_schema, src_name, dst_schema, dst_name):
    state = _RELATIONS.get()
    if state is not None and src_name:
        state['loaded'][_relation_key(src_schema, src_name)] = (dst_schema, dst_name)


def _rewrite_view_sources(sql, layer_label, report, export_id):
    """Reescribe las tablas del paquete que lee la vista. None si no se puede crear."""
    from gvsigol_core.project_package.view_sql import referenced_relations, rewrite_relations

    state = _RELATIONS.get()
    if state is None:
        return sql
    missing = sorted({
        '%s.%s' % _relation_key(sch, name)
        for sch, name in referenced_relations(sql)
        if _relation_key(sch, name) in state['packaged'] and _relation_key(sch, name) not in state['loaded']
    })
    if missing:
        report.append({
            'view_layer_skipped': {
                'export_id': export_id,
                'layer': layer_label,
                'reason': 'source_table_not_imported',
                'tables': missing,
                'message': _(
                    'View layer "%(layer)s" was not imported: it reads tables of the package '
                    'that were not imported (%(tables)s). Creating it would read other data '
                    'on this server.'
                ) % {'layer': layer_label, 'tables': ', '.join(missing)},
            },
        })
        return None
    new_sql, changes = rewrite_relations(
        sql, lambda sch, name: state['loaded'].get(_relation_key(sch, name)),
    )
    if changes:
        report.append({
            'view_sql_rewritten': {
                'layer': layer_label,
                'changes': ['%s → %s' % c for c in changes],
            },
        })
    return new_sql


def _order_deferred_views(deferred):
    """Ordena las vistas pendientes para que una vista se cree después de las que lee.

    Orden estable (el del paquete) salvo por esas dependencias; los ciclos o
    dependencias imposibles se dejan al final en su orden original.
    """
    from gvsigol_core.project_package.view_sql import referenced_relations

    def _key(entry):
        vd = entry.get('view_sql_definition') or {}
        ld = entry.get('layer') or {}
        return _relation_key(
            vd.get('schema') or ld.get('schema_name'),
            vd.get('view_name') or ld.get('source_name') or ld.get('name'),
        )

    keys = [_key(item[0]) for item in deferred]
    own = set(keys)
    deps = []
    for item, key in zip(deferred, keys):
        sql = ((item[0].get('view_sql_definition') or {}).get('sql') or '')
        refs = {_relation_key(sch, name) for sch, name in referenced_relations(sql)}
        deps.append((refs & own) - {key})
    done = set()
    ordered = []
    remaining = list(range(len(deferred)))
    progress = True
    while remaining and progress:
        progress = False
        for idx in remaining:
            if deps[idx] <= done:
                # Se coloca y se vuelve a empezar: así se respeta el orden del
                # paquete todo lo posible.
                ordered.append(deferred[idx])
                done.add(keys[idx])
                remaining.remove(idx)
                progress = True
                break
    ordered.extend(deferred[idx] for idx in remaining)
    return ordered


def _commit_job_body(job: ProjectPackageImportJob, username, progress_cb=None):
    from gvsigol_core.project_package.ledger import current as _current_ledger

    wiz = job.wizard_json or {}
    report = list(job.report_json or [])
    id_map = {}
    continue_on_layer_error = wiz.get('on_layer_error') == 'continue'

    server = Server.objects.get(id=int(wiz['target_server_id']))

    extract_dir = job.extract_dir
    if not extract_dir:
        raise ValueError(_('Job not extracted; run preflight first'))

    pj_path = os.path.join(extract_dir, PROJECT_JSON.replace('/', os.sep))
    with open(pj_path, 'r', encoding='utf-8') as f:
        snapshot = json.load(f)

    # El paquete puede haberse modificado en disco tras la comprobación previa:
    # se vuelve a validar antes de crear nada.
    path_errs = validate_snapshot_paths(snapshot)
    if path_errs:
        raise PackageSecurityError(', '.join(path_errs))
    _note_packaged_relations(snapshot)
    sanitized_html_layers = _sanitize_snapshot_html(snapshot)
    _normalize_snapshot_detailed_info(snapshot)
    if sanitized_html_layers:
        report.append({
            'warning': _(
                'Scripts and event handlers were removed from the detailed information '
                'HTML of these layers: %(layers)s'
            ) % {'layers': ', '.join(str(x) for x in sanitized_html_layers)},
        })

    # Permisos: decisión del asistente (importar o no, y a qué rol del destino
    # corresponde cada rol del paquete). Los trabajos anteriores a este cambio
    # no llevan estas claves y se importan como antes (mismos nombres).
    wants_permissions = bool(wiz.get('import_permissions', True))
    role_stats = apply_role_map(snapshot, wants_permissions, wiz.get('role_map') or {})
    if role_stats['mapped'] or role_stats['discarded']:
        report.append({'roles_applied': dict(role_stats, import_permissions=wants_permissions)})
    same_server = _package_from_this_server(job)

    pdata = snapshot['project']
    default_ws = _default_workspace_from_project(snapshot)
    layout = extract_snapshot_layout(snapshot)
    primary_ws_name = layout['primary_workspace']

    override_name = (wiz.get('override_project_name') or '').strip()
    base_project_name = override_name or pdata.get('name') or 'imported_project'
    project_name = _unique_project_name(base_project_name)

    override_title = (wiz.get('override_project_title') or '').strip()
    project_title = override_title or pdata.get('title') or project_name

    workspaces_created = []
    datastore_map = {}
    project = None
    gs = None
    clone_conf = None
    try:
        # Restore symbol library files and records before processing layers so
        # that ExternalGraphicSymbolizers in the imported SLDs resolve correctly.
        _import_symbol_libraries(snapshot, extract_dir, report)

        ws_objs = {}
        connection_ds_cache = {}
        foreign_connection_map = _autofill_foreign_connection_map(
            snapshot,
            wiz.get('foreign_connection_map') or {},
            same_server=same_server,
        )
        reuse_existing_groups = wiz.get('reuse_existing_layer_groups', True)
        skipped_definition_ids = _parse_skip_definition_export_ids(wiz, snapshot)
        skipped_view_ids = _parse_skip_view_export_ids(wiz)
        skipped_raster_ids = set(wiz.get('skip_raster_export_ids') or [])
        skipped_external_ids = set(wiz.get('skip_external_export_ids') or [])
        skipped_wms_cascading_ids = set(wiz.get('skip_wms_cascading_export_ids') or [])
        skipped_gpkg_ck = set(wiz.get('skip_gpkg_connection_keys') or [])
        skipped_gpkg_layer_ids = set(wiz.get('skip_gpkg_layer_export_ids') or [])
        skipped_model_public_ids = set(wiz.get('skip_model_public_export_ids') or [])
        truncate_model_public_ids = set(wiz.get('truncate_model_layer_export_ids') or [])
        view_sql_overrides = wiz.get('view_sql_overrides') or {}
        local_datastore_overrides = wiz.get('local_datastore_overrides') or {}
        required_foreign_keys = _foreign_connection_keys_required(
            snapshot, skipped_definition_ids, skipped_view_ids=skipped_view_ids,
        )
        for ck in required_foreign_keys:
            if ck == 'local_cartodb':
                continue
            if ck not in foreign_connection_map:
                raise ValueError(
                    _('Select a database connection for "%(key)s"')
                    % {'key': ck}
                )

        gpkg_targets = {}
        datastore_map = {}
        ws_objs = {}
        if layout.get('gpkg_connection_targets'):
            gpkg_targets = _parse_gpkg_connection_targets(
                wiz, layout, server.id, skipped_layer_ids=skipped_gpkg_layer_ids
            )
            datastore_map, ws_objs, ws_created_extra = _build_datastore_map_from_gpkg_targets(
                server.id, username, gpkg_targets, report
            )
            workspaces_created.extend(ws_created_extra)
        # Local GPKG layers can share connection_key local_cartodb while pointing at
        # different exported workspace/datastore pairs — ensure all of them exist.
        if layout.get('gpkg_layers'):
            workspaces_created.extend(
                _ensure_local_gpkg_layer_datastores(
                    server.id,
                    username,
                    layout,
                    datastore_map,
                    ws_objs,
                    report,
                    skipped_export_ids=skipped_gpkg_layer_ids,
                )
            )

        import_permissions = _package_has_permissions(snapshot)
        clone_conf = CloneConf(
            permissions=CloneConf.PERMISSION_CLONE if import_permissions else CloneConf.PERMISSION_SKIP,
            copy_data=True,
            clean_on_failure=True,
        )

        exp_date = pdata.get('expiration_date')
        exp_dt = parse_datetime(exp_date) if exp_date else None
        # Se respeta la visibilidad del origen. Antes, un proyecto privado
        # exportado sin permisos se importaba como público.
        project_is_public = bool(pdata.get('is_public', False))
        if not project_is_public and not snapshot.get('project_roles'):
            report.append({
                'warning': _(
                    'The project is private and no project permissions were imported: '
                    'only administrators and its owner can open it until you assign roles.'
                ),
            })
        project = Project(
            name=project_name,
            title=project_title,
            description=pdata.get('description'),
            logo_link=pdata.get('logo_link'),
            center_lat=pdata.get('center_lat'),
            center_lon=pdata.get('center_lon'),
            zoom=pdata.get('zoom') or 10,
            extent=pdata.get('extent'),
            extent4326_minx=pdata.get('extent4326_minx'),
            extent4326_miny=pdata.get('extent4326_miny'),
            extent4326_maxx=pdata.get('extent4326_maxx'),
            extent4326_maxy=pdata.get('extent4326_maxy'),
            toc_mode=pdata.get('toc_mode') or 'toc_hidden',
            toc_order=pdata.get('toc_order'),
            created_by=username,
            is_public=project_is_public,
            # Paquetes antiguos sin el campo = se muestra en las páginas públicas
            listed=bool(pdata.get('listed', True)),
            show_project_icon=pdata.get('show_project_icon', True),
            selectable_groups=pdata.get('selectable_groups', False),
            restricted_extent=pdata.get('restricted_extent', False),
            tools=_resolve_import_tools(pdata.get('tools'), report),
            baselayer_version=pdata.get('baselayer_version'),
            labels=pdata.get('labels'),
            expiration_date=exp_dt,
            custom_overview=False,
            layer_overview=None,
            # Sin referencias a capas: se copia tal cual (normalizado); paquetes antiguos = None
            overview_options=(
                json.dumps(Project.normalize_overview_options(pdata.get('overview_options')))
                if pdata.get('overview_options') else None
            ),
            viewer_default_crs=pdata.get('viewer_default_crs') or 'EPSG:3857',
            viewer_preferred_ui=pdata.get('viewer_preferred_ui') or '',
            # Paquetes antiguos sin el campo = todas las pestañas visibles
            hidden_drawer_tabs=core_utils.normalize_hidden_drawer_tabs_json(pdata.get('hidden_drawer_tabs')),
        )
        project.save()
        record('project', id=project.id)
        from django.contrib.auth.models import User as _User

        _hook_ctx = plugin_hooks.ImportContext(
            project,
            _User.objects.filter(username=username).first() if username else None,
            username,
            report,
            layer_ids=id_map,
            role_map=wiz.get('role_map') or {},
            import_permissions=wants_permissions,
            manifest=job.manifest_json,
        )

        # Restore project logo and image from the package
        for field_name, file_key in (('logo', 'logo_file'), ('image', 'image_file')):
            fname = pdata.get(file_key)
            if not fname:
                continue
            fname = safe_name_component(fname)
            src = package_path(extract_dir, 'project_images', fname)
            if not os.path.isfile(src):
                LOG.warning('Project image missing in package: %s', src)
                continue
            try:
                from django.core.files import File as DjangoFile
                field = getattr(project, field_name)
                with open(src, 'rb') as fh:
                    field.save(fname, DjangoFile(fh), save=True)
            except Exception as _img_exc:
                LOG.warning('Could not restore project %s (%s): %s', field_name, fname, _img_exc)

        # Restore shared views (bookmarks / marcadores) for the project
        _sv_imported = 0
        _sv_created_ids = []
        for sv_data in snapshot.get('shared_views', []):
            try:
                new_name = datetime.date.today().strftime('%Y%m%d') + get_random_string(length=32)
                new_url = settings.BASE_URL + '/gvsigonline/core/load_shared_view/' + new_name
                sv_exp = None
                raw_exp = sv_data.get('expiration_date')
                if raw_exp:
                    # parse_date/parse_datetime: date.fromisoformat no existe en Python 3.6.
                    try:
                        sv_exp = parse_datetime(raw_exp) or parse_date(raw_exp)
                    except Exception:
                        sv_exp = None
                if sv_exp is None:
                    sv_exp = datetime.date.max
                _sv_obj = SharedView(
                    name=new_name,
                    project_id=project.id,
                    description=sv_data.get('description') or '',
                    url=new_url,
                    state=sv_data.get('state') or '',
                    expiration_date=sv_exp,
                    created_by=sv_data.get('created_by') or username,
                    internal=bool(sv_data.get('internal', False)),
                )
                _sv_obj.save()
                _sv_created_ids.append(_sv_obj.id)
                _sv_imported += 1
            except Exception as _sv_exc:
                LOG.warning('Could not restore shared view: %s', _sv_exc)
        if _sv_imported:
            LOG.info('commit_job: restored %d shared view(s) for project %s', _sv_imported, project.name)

        # Restore marker categories and markers (Marcadores panel in viewer)
        _cat_map = {}  # old title -> new Category
        for cat_data in snapshot.get('marker_categories', []):
            cat_title = cat_data.get('title') or ''
            if not cat_title:
                continue
            try:
                cat_obj, _created = Category.objects.get_or_create(
                    title=cat_title,
                    project=project,
                )
                _cat_map[cat_title] = cat_obj
            except Exception as _cat_exc:
                LOG.warning('Could not restore marker category "%s": %s', cat_title, _cat_exc)

        _mk_imported = 0
        for mk_data in snapshot.get('markers', []):
            try:
                cat_title = mk_data.get('category_title')
                cat_obj = _cat_map.get(cat_title) if cat_title else None
                Marker(
                    idProj=project.id,
                    title=mk_data.get('title') or '',
                    position_lat=mk_data.get('position_lat') or 0.0,
                    position_lng=mk_data.get('position_lng') or 0.0,
                    zoom=mk_data.get('zoom') or 0.0,
                    thumbnail=mk_data.get('thumbnail') or '',
                    description=mk_data.get('description') or '',
                    category=cat_obj,
                ).save()
                _mk_imported += 1
            except Exception as _mk_exc:
                LOG.warning('Could not restore marker "%s": %s', mk_data.get('title'), _mk_exc)
        if _mk_imported:
            LOG.info('commit_job: restored %d marker(s) for project %s', _mk_imported, project.name)

        gs = geographic_servers.get_instance().get_server_by_id(server.id)
        pending_default_baselayers = []
        source_layer_id_index = _build_source_layer_id_index(snapshot)
        pending_layer_overview_eid = _resolve_layer_overview_export_id(
            pdata, source_layer_id_index
        )

        canonical_baselayer_lg_by_sig = {}

        # Pre-count total layers for progress reporting
        _total_layers = sum(
            len(g.get('layers', []))
            for g in snapshot.get('layer_groups', [])
        ) or 1
        _done_layers = 0

        def _import_view_entry(layer_entry, lg, group_reuse_state):
            """Importa una capa de vista SQL (se llama al final, ver deferred_views)."""
            eid = layer_entry.get('export_id')
            ld = layer_entry.get('layer') or {}
            if eid and eid in skipped_view_ids:
                report.append({
                    'view_layer_skipped': {
                        'export_id': eid,
                        'layer': ld.get('title') or ld.get('name'),
                        'reason': 'wizard_skip',
                        'message': _(
                            'View layer "%(layer)s" was skipped by choice in the import wizard.'
                        ) % {'layer': ld.get('title') or ld.get('name')},
                    },
                })
                return
            ck = ld.get('datastore_connection_key') or 'local_cartodb'
            is_foreign_view = bool(ld.get('datastore_is_foreign')) or (
                ck != 'local_cartodb'
            )
            # Foreign SQL views: wizard must pick both Connection and Datastore.
            # Do not auto-create a datastore by package name (avoids collisions).
            view_ds_override = bool(eid and eid in local_datastore_overrides)
            if is_foreign_view:
                if not view_ds_override:
                    raise ValueError(
                        _(
                            'Select a target datastore for external SQL view '
                            '"%(layer)s".'
                        )
                        % {'layer': ld.get('title') or ld.get('name') or eid}
                    )
                target_ds = _datastore_by_id(local_datastore_overrides[eid])
                if not target_ds:
                    raise ValueError(
                        _(
                            'Selected datastore for external SQL view '
                            '"%(layer)s" was not found.'
                        )
                        % {'layer': ld.get('title') or ld.get('name') or eid}
                    )
                selected_conn = _connection_for_import_key(
                    ck, foreign_connection_map
                )
                if (
                    target_ds.connection_id
                    and int(target_ds.connection_id) != int(selected_conn.id)
                ):
                    raise ValueError(
                        _(
                            'Datastore "%(ws)s/%(ds)s" belongs to connection '
                            '"%(ds_conn)s", but you selected "%(sel_conn)s". '
                            'Pick a datastore of that connection.'
                        )
                        % {
                            'ws': target_ds.workspace.name,
                            'ds': target_ds.name,
                            'ds_conn': getattr(
                                target_ds.connection, 'name', target_ds.connection_id
                            ),
                            'sel_conn': selected_conn.name,
                        }
                    )
            elif view_ds_override:
                target_ds = _datastore_by_id(local_datastore_overrides[eid]) or \
                    _resolve_definition_datastore(
                        ld, default_ws, server.id, ws_objs, datastore_map,
                        connection_ds_cache, foreign_connection_map, username, report,
                    )
            else:
                # Local views: resolve/create by exported workspace+datastore.
                target_ds = _resolve_definition_datastore(
                    ld,
                    default_ws,
                    server.id,
                    ws_objs,
                    datastore_map,
                    connection_ds_cache,
                    foreign_connection_map,
                    username,
                    report,
                )
            _import_view_sql_definition_layer(
                layer_entry,
                target_ds,
                lg,
                gs,
                username,
                import_permissions,
                id_map,
                report,
                server_id=server.id,
                use_ds_schema=view_ds_override or is_foreign_view,
                sql_override=view_sql_overrides.get(eid) if eid else None,
                group_reuse_state=group_reuse_state,
                extract_dir=extract_dir,
            )

        deferred_views = []
        deferred_group_finish = []
        imported_group_plgs = []

        for group in snapshot.get('layer_groups', []):
            lg_src = group['layer_group']
            plg_cfg = group['project_layer_group']
            layers_flat = group.get('layers', [])

            basemap_sig = None
            if plg_cfg.get('baselayer_group'):
                basemap_sig = _basemap_external_only_signature(layers_flat)

            lg = None
            basemap_canonical_hit = False
            group_is_preexisting = False
            if basemap_sig is not None and basemap_sig in canonical_baselayer_lg_by_sig:
                lg = canonical_baselayer_lg_by_sig[basemap_sig]
                basemap_canonical_hit = True
                report.append({
                    'basemap_stack_canonical_layer_group': {
                        'layer_group': lg.name,
                        'external_layers': len(basemap_sig),
                    },
                })

            if lg is None and not basemap_canonical_hit:
                # __default_baselayergroup__ is always reused unconditionally: its layers
                # are shared across all projects and must never be duplicated on import.
                if (lg_src.get('name') or '').strip() == '__default_baselayergroup__':
                    lg = _find_existing_layer_group(server.id, lg_src)
                    if lg:
                        group_is_preexisting = True
                        report.append({
                            'layer_group_reused': {
                                'name': lg.name,
                                'title': lg.title,
                                'note': 'default_baselayergroup_unconditional_reuse',
                            },
                        })
                # Custom basemap groups (basemap_sig is not None) must NEVER be reused via
                # reuse_existing_groups: the user may want to skip specific external layers
                # via the wizard, and reusing an existing group would bypass those skips
                # (the existing group already has all its layers attached).
                # They are always freshly created so wizard selections are honoured.
                elif reuse_existing_groups and basemap_sig is None and _group_allows_layer_group_reuse(group):
                    lg = _find_existing_layer_group(server.id, lg_src)
                    if lg and not _existing_group_matches_package(lg, layers_flat):
                        # Mismo nombre pero otras capas: es otro grupo. Reutilizarlo
                        # expondría sus capas en el proyecto importado.
                        report.append({
                            'layer_group_not_reused': {
                                'name': lg.name,
                                'reason': 'different_layers',
                            },
                        })
                        lg = None
                    if lg:
                        group_is_preexisting = True
                        report.append({
                            'layer_group_reused': {
                                'name': lg.name,
                                'title': lg.title,
                            },
                        })
            if lg is None:
                lg_name = _unique_layer_group_name(server.id, primary_ws_name, lg_src['name'])
                lg = LayerGroup(
                    server_id=server.id,
                    name=lg_name,
                    title=lg_src.get('title'),
                    visible=lg_src.get('visible', False),
                    cached=lg_src.get('cached', False),
                    created_by=username,
                )
                lg.save()
                record('layergroup', id=lg.id)
                if import_permissions:
                    for gr in lg_src.get('group_roles', []):
                        if gr.get('role') and gr.get('permission'):
                            _ensure_role_exists(gr['role'])
                            LayerGroupRole.objects.get_or_create(
                                layergroup=lg,
                                role=gr['role'],
                                permission=gr['permission'],
                            )
                report.append({'layer_group_created': lg.name})
            if basemap_sig is not None and not basemap_canonical_hit:
                canonical_baselayer_lg_by_sig[basemap_sig] = lg
            plg_baselayer = plg_cfg.get('baselayer_group', False)
            plg_obj = ProjectLayerGroup.objects.create(
                project=project,
                layer_group=lg,
                multiselect=plg_cfg.get('multiselect', True),
                baselayer_group=plg_baselayer,
                selectable=_imported_group_selectable(
                    plg_cfg, project.selectable_groups, plg_baselayer
                ),
                default_baselayer=None,
            )
            imported_group_plgs.append((group, plg_obj.pk))
            default_eid = _resolve_default_baselayer_export_id(
                plg_cfg,
                layers_flat,
                source_layer_id_index,
            )

            group_reuse_state = {}

            for layer_entry in layers_flat:
                _check_import_cancelled(job)
                _layer_mark = _ledger_mark()
                try:
                    lt = layer_entry.get('layer_type')

                    if basemap_canonical_hit or group_is_preexisting:
                        ld0 = layer_entry['layer']
                        if ld0.get('external'):
                            eid0 = layer_entry.get('export_id')
                            if eid0 and eid0 in skipped_external_ids:
                                report.append({
                                    'external_layer_skipped': {
                                        'export_id': eid0,
                                        'layer': ld0.get('title') or ld0.get('name'),
                                        'reason': 'wizard_skip',
                                    },
                                })
                                continue
                            lyr = _find_matching_external_in_layer_group(lg, layer_entry)
                            if lyr:
                                id_map[layer_entry['export_id']] = lyr.id
                                report.append({
                                    'external_layer_reused': {
                                        'layer': lyr.name,
                                        'kind': 'external',
                                        'note': _(
                                            'Layer already exists in this group '
                                            '(reused, not duplicated).'
                                        ),
                                    },
                                })
                                continue
                            _import_external_layer(layer_entry, lg, username, id_map, report)
                            continue
                        LOG.warning(
                            'Basemap canonical reuse: expected only external layers, got %s',
                            ld0.get('name'),
                        )
                        continue

                    _blocked = plugin_hooks.layer_blocker(layer_entry, _hook_ctx)
                    if _blocked:
                        _ldb = layer_entry.get('layer') or {}
                        report.append({'plugin_layer_skipped': {
                            'export_id': layer_entry.get('export_id'),
                            'layer': _ldb.get('title') or _ldb.get('name'),
                            'layer_type': lt,
                            'message': _blocked,
                        }})
                        continue
                    if _is_view_sql_layer_entry(layer_entry):
                        # Las vistas se crean al final, con todas las tablas del paquete
                        # ya cargadas: así se reescriben con sus nombres en el destino.
                        deferred_views.append((layer_entry, lg, group_reuse_state))
                    elif lt == 'v_PostGIS' and (
                        layer_entry.get('vector_gpkg') or _is_model_public_layer_entry(layer_entry)
                    ):
                        ld = layer_entry['layer']
                        ck = ld.get('datastore_connection_key') or 'local_cartodb'
                        eid = layer_entry.get('export_id')
                        is_model_public = _is_model_public_layer_entry(layer_entry)
                        if is_model_public and eid and eid in skipped_model_public_ids:
                            report.append({
                                'model_public_skipped': {
                                    'export_id': eid,
                                    'layer': ld.get('title') or ld.get('name'),
                                    'reason': 'wizard_skip',
                                },
                            })
                            continue
                        if (not is_model_public) and (
                            (eid and eid in skipped_gpkg_layer_ids) or ck in skipped_gpkg_ck
                        ):
                            report.append({
                                'gpkg_layer_skipped': {
                                    'export_id': eid,
                                    'layer': ld.get('title') or ld.get('name'),
                                    'connection_key': ck,
                                    'reason': 'wizard_skip',
                                },
                            })
                            continue
                        # Foreign-source layers always go into the user-selected target
                        # datastore's schema (their packaged schema belongs to an entirely
                        # different database).  Local layers only force the target schema
                        # when the user explicitly changed the datastore in the wizard.
                        is_foreign_source = (
                            ck != 'local_cartodb' or bool(ld.get('datastore_is_foreign'))
                        )
                        if eid and eid in local_datastore_overrides:
                            target_ds = _datastore_by_id(local_datastore_overrides[eid]) or \
                                _embedded_target_datastore(ld, default_ws, gpkg_targets, datastore_map)
                            use_ds_schema = True
                        else:
                            target_ds = _embedded_target_datastore(ld, default_ws, gpkg_targets, datastore_map)
                            use_ds_schema = is_foreign_source
                        if is_model_public:
                            do_truncate = bool(eid and eid in truncate_model_public_ids)
                            if not layer_entry.get('vector_gpkg'):
                                # Definition-only model layer: always reuse existing public table.
                                _import_postgis_definition_layer(
                                    layer_entry,
                                    target_ds,
                                    lg,
                                    gs,
                                    username,
                                    import_permissions,
                                    id_map,
                                    report,
                                    server_id=server.id,
                                    group_reuse_state=group_reuse_state,
                                    extract_dir=extract_dir,
                                )
                            else:
                                _import_vector_layer(
                                    extract_dir,
                                    layer_entry,
                                    target_ds,
                                    lg,
                                    gs,
                                    username,
                                    import_permissions,
                                    id_map,
                                    report,
                                    use_ds_schema=True,
                                    exact_table_name=True,
                                    truncate_before_load=do_truncate,
                                    reuse_existing_only=not do_truncate,
                                )
                        else:
                            _import_vector_layer(
                                extract_dir,
                                layer_entry,
                                target_ds,
                                lg,
                                gs,
                                username,
                                import_permissions,
                                id_map,
                                report,
                                use_ds_schema=use_ds_schema,
                            )
                    elif _is_definition_only_layer_entry(layer_entry):
                        eid = layer_entry.get('export_id')
                        if eid and eid in skipped_definition_ids:
                            ld = layer_entry.get('layer') or {}
                            report.append({
                                'definition_layer_skipped': {
                                    'export_id': eid,
                                    'layer': ld.get('title') or ld.get('name'),
                                    'reason': 'wizard_skip',
                                    'message': _(
                                        'Definition-only layer "%(layer)s" was skipped by choice in the import wizard.'
                                    ) % {'layer': ld.get('title') or ld.get('name')},
                                },
                            })
                            continue
                        _import_definition_layer_entry(
                            layer_entry,
                            default_ws,
                            server.id,
                            lg,
                            gs,
                            username,
                            import_permissions,
                            id_map,
                            report,
                            ws_objs,
                            datastore_map,
                            connection_ds_cache,
                            foreign_connection_map,
                            group_reuse_state=group_reuse_state,
                            extract_dir=extract_dir,
                        )
                    elif layer_entry['layer'].get('external'):
                        eid = layer_entry.get('export_id')
                        if eid and eid in skipped_external_ids:
                            ld2 = layer_entry.get('layer') or {}
                            report.append({
                                'external_layer_skipped': {
                                    'export_id': eid,
                                    'layer': ld2.get('title') or ld2.get('name'),
                                    'reason': 'wizard_skip',
                                },
                            })
                            continue
                        _import_external_layer(layer_entry, lg, username, id_map, report)
                    elif lt and lt.startswith('c_') and layer_entry.get('raster_bundle'):
                        eid = layer_entry.get('export_id')
                        if eid and eid in skipped_raster_ids:
                            ld2 = layer_entry.get('layer') or {}
                            report.append({
                                'raster_layer_skipped': {
                                    'export_id': eid,
                                    'layer': ld2.get('title') or ld2.get('name'),
                                    'reason': 'wizard_skip',
                                },
                            })
                            continue
                        _import_raster_layer(
                            layer_entry, lg, extract_dir, server.id, ws_objs,
                            default_ws, gs, username, id_map, report, job.id,
                            import_permissions=import_permissions,
                        )
                    elif lt == 'e_WMS' and not (layer_entry.get('layer') or {}).get('external'):
                        eid = layer_entry.get('export_id')
                        if eid and eid in skipped_wms_cascading_ids:
                            ld2 = layer_entry.get('layer') or {}
                            report.append({
                                'external_layer_skipped': {
                                    'export_id': eid,
                                    'layer': ld2.get('title') or ld2.get('name'),
                                    'reason': 'wizard_skip',
                                },
                            })
                        else:
                            _import_wms_cascading_layer(
                                layer_entry, lg, gs, username, ws_objs, default_ws, id_map, report, server.id
                            )
                    else:
                        report.append({'skipped': lt, 'export_id': layer_entry.get('export_id')})
                except ImportCancelled:
                    raise
                except Exception as _layer_exc:
                    # Modo «continuar»: se deshace solo esta capa y se sigue con
                    # las demás. Modo por defecto: se propaga y se deshace todo.
                    if not continue_on_layer_error:
                        raise
                    _rollback_failed_layer(layer_entry, _layer_mark, _layer_exc, report)
                else:
                    _cleanup_skipped_layer_leftovers(layer_entry, _layer_mark, id_map, report)
                finally:
                    _done_layers += 1
                    if progress_cb:
                        # Scale layer progress from 20% to 80%
                        pct = 20 + int(60 * _done_layers / _total_layers)
                        progress_cb(pct, 'importing_layers')

            def _finish_group(plg_obj=plg_obj, lg=lg, plg_cfg=plg_cfg,
                              group_reuse_state=group_reuse_state, default_eid=default_eid):
                _finalize_definition_foreign_layer_groups(
                    project,
                    plg_obj,
                    lg,
                    plg_cfg,
                    group_reuse_state,
                    report,
                )
                if default_eid:
                    plg_fresh = ProjectLayerGroup.objects.filter(pk=plg_obj.pk).first()
                    if plg_fresh:
                        pending_default_baselayers.append((plg_fresh, default_eid))

            # Con vistas pendientes, el grupo se cierra después de crearlas (si no,
            # podría tomarse por vacío y eliminarse).
            if any(dv[1] is lg for dv in deferred_views):
                deferred_group_finish.append(_finish_group)
            else:
                _finish_group()

        # Segunda pasada: vistas SQL, cuando ya están todas las tablas cargadas.
        # Si una vista lee otra vista del paquete, se crea después de ella.
        for layer_entry, view_lg, view_group_state in _order_deferred_views(deferred_views):
            _check_import_cancelled(job)
            _layer_mark = _ledger_mark()
            try:
                _import_view_entry(layer_entry, view_lg, view_group_state)
            except ImportCancelled:
                raise
            except Exception as _layer_exc:
                if not continue_on_layer_error:
                    raise
                _rollback_failed_layer(layer_entry, _layer_mark, _layer_exc, report)
            else:
                _cleanup_skipped_layer_leftovers(layer_entry, _layer_mark, id_map, report)
        for _finish in deferred_group_finish:
            _finish()

        project.selectable_groups = ProjectLayerGroup.objects.filter(
            project=project, selectable=True,
        ).exists()
        project.save(update_fields=['selectable_groups'])

        for plg_obj, default_eid in pending_default_baselayers:
            new_layer_id = id_map.get(default_eid)
            if new_layer_id:
                plg_obj.default_baselayer = new_layer_id
                plg_obj.save(update_fields=['default_baselayer'])
                report.append({
                    'default_baselayer_set': {
                        'project_layer_group': plg_obj.id,
                        'layer_id': new_layer_id,
                    },
                })
            else:
                report.append({
                    'default_baselayer_missing': {
                        'project_layer_group': plg_obj.id,
                        'export_id': default_eid,
                    },
                })

        if pending_layer_overview_eid:
            new_overview_id = id_map.get(pending_layer_overview_eid)
            if new_overview_id:
                project.layer_overview = str(new_overview_id)
                project.custom_overview = bool(pdata.get('custom_overview', True))
                project.save(update_fields=['layer_overview', 'custom_overview'])
                report.append({'layer_overview_set': new_overview_id})
            else:
                report.append({
                    'layer_overview_missing': pending_layer_overview_eid,
                })

        # Agrupación por áreas / coropletas multiescala: ya están todas las capas de zonas
        _flush_aggregation_styles(snapshot, id_map, report)
        _apply_imported_extras(snapshot, project, id_map, username, report, _sv_created_ids)
        _apply_plugin_data(snapshot, project, _hook_ctx)

        if import_permissions:
            for pr in snapshot.get('project_roles', []):
                _ensure_role_exists(pr['role'])
                ProjectRole.objects.get_or_create(
                    project=project,
                    role=pr['role'],
                    permission=pr.get('permission', ProjectRole.PERM_READ),
                )

        # Patch toc_order so renamed layers/groups still appear in the right order
        try:
            _remap_toc_order(project, snapshot, id_map, group_plgs=imported_group_plgs)
        except Exception:
            LOG.exception('Could not remap toc_order after import')

        gs.reload_nodes()
        job.id_map_json = id_map
        job.report_json = report
        job.status = ProjectPackageImportJob.ST_COMMITTED
        job.save()
        try:
            from gvsigol_core.project_package.activity_log import record_import_activity

            record_import_activity(job, project)
        except Exception:
            LOG.exception('record_import_activity failed')
        return project
    except BaseException as ex:
        # BaseException: también SoftTimeLimitExceeded de Celery y cancelaciones.
        LOG.exception('Package import failed')
        ledger = _current_ledger()
        created = ledger.summary() if ledger else {}
        rollback_errors = []
        if ledger:
            # Se deshace todo lo creado por esta importación (en orden inverso).
            # Nada de lo que ya existía en el destino se toca.
            rollback_errors = ledger.rollback()
        cancelled = isinstance(ex, ImportCancelled)
        job.status = ProjectPackageImportJob.ST_FAILED
        job.report_json = report + [{
            'fatal': True,
            'cancelled': cancelled,
            'error': str(ex) or ex.__class__.__name__,
            'rolled_back': created,
            'rollback_errors': rollback_errors[:50],
        }]
        job.save()
        raise
