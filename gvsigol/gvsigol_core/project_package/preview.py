# -*- coding: utf-8 -*-
"""Vista previa de una importación: qué se creará, qué se reutilizará y qué se omitirá.

Es un ensayo de solo lectura: no crea nada en la BD, en PostGIS, en GeoServer
ni en disco (salvo extraer la biblioteca completa en la carpeta de trabajo del
propio trabajo, igual que hará la importación). Usa las mismas funciones de
decisión que import_service para que lo que se muestra coincida con lo que
pasará; lo que solo se sabe al cargar (nombres de tabla libres, vistas que
leen tablas ajenas) se indica como nota.

También detecta si el mismo paquete ya se importó antes (find_previous_imports):
el manifiesto guardado de cada trabajo lleva el inventario con la suma SHA-256
de cada fichero, así que dos trabajos con el mismo inventario son el mismo
fichero exportado.
"""
import copy
import json
import logging
import os

from django.utils.translation import gettext as _

LOG = logging.getLogger('gvsigol')

CREATE = 'create'
REUSE = 'reuse'
SKIP = 'skip'


def find_previous_imports(job, limit=5):
    """Importaciones terminadas del mismo paquete (las más recientes primero)."""
    from gvsigol_core.models import Project, ProjectPackageImportJob

    inventory = (job.manifest_json or {}).get('inventory')
    if not inventory:
        return []
    qs = (
        ProjectPackageImportJob.objects
        .filter(status=ProjectPackageImportJob.ST_COMMITTED, manifest_json__inventory=inventory)
        .exclude(pk=job.pk)
        .order_by('-created_at')[:limit]
    )
    out = []
    for prev in qs:
        project = Project.objects.filter(pk=prev.result_project_id).first() if prev.result_project_id else None
        out.append({
            'job_id': str(prev.id),
            'created_at': prev.created_at,
            'created_by': prev.created_by,
            'project_id': project.id if project else None,
            'project_title': (project.title or project.name) if project else '',
            'project_deleted': project is None,
        })
    return out


def load_snapshot(job):
    from gvsigol_core.project_package.constants import PROJECT_JSON

    if not job.extract_dir:
        raise ValueError('extract_dir')
    with open(os.path.join(job.extract_dir, PROJECT_JSON.replace('/', os.sep)), 'r', encoding='utf-8') as f:
        return json.load(f)


def _label(entry):
    ld = entry.get('layer') or {}
    return ld.get('title') or ld.get('name') or entry.get('export_id') or ''


def _kind(entry):
    from gvsigol_core.project_package import import_service as svc

    lt = entry.get('layer_type') or ''
    ld = entry.get('layer') or {}
    if lt in ('3DTILES', 'TERRAIN'):
        return _('3D')
    if svc._is_view_sql_layer_entry(entry):
        return _('SQL view')
    if lt == 'v_PostGIS' and entry.get('vector_gpkg'):
        return _('Vector (with data)')
    if lt == 'v_PostGIS':
        return _('Vector (existing table)')
    if ld.get('external'):
        return _('External layer')
    if lt.startswith('c_'):
        return _('Raster')
    if lt == 'e_WMS':
        return _('WMS cascading')
    return lt


class _Skips:
    def __init__(self, wiz, snapshot):
        from gvsigol_core.project_package import import_service as svc

        self.definition = svc._parse_skip_definition_export_ids(wiz, snapshot)
        self.view = svc._parse_skip_view_export_ids(wiz)
        self.raster = set(wiz.get('skip_raster_export_ids') or [])
        self.external = set(wiz.get('skip_external_export_ids') or [])
        self.wms = set(wiz.get('skip_wms_cascading_export_ids') or [])
        self.gpkg_ck = set(wiz.get('skip_gpkg_connection_keys') or [])
        self.gpkg = set(wiz.get('skip_gpkg_layer_export_ids') or [])
        self.model_public = set(wiz.get('skip_model_public_export_ids') or [])
        self.truncate = set(wiz.get('truncate_model_layer_export_ids') or [])


def _layer_in_new_group(entry, skips, hook_ctx):
    """(acción, nota) de una capa en un grupo que se crea (mismo orden que _commit_job_body)."""
    from gvsigol_core.project_package import hooks as plugin_hooks
    from gvsigol_core.project_package import import_service as svc

    eid = entry.get('export_id')
    lt = entry.get('layer_type') or ''
    ld = entry.get('layer') or {}
    blocked = plugin_hooks.layer_blocker(entry, hook_ctx)
    if blocked:
        return SKIP, blocked
    chosen = _('Skipped in this wizard.')
    if svc._is_view_sql_layer_entry(entry):
        if eid in skips.view:
            return SKIP, chosen
        return CREATE, _('Created at the end, reading the tables of this import.')
    if lt == 'v_PostGIS' and (entry.get('vector_gpkg') or svc._is_model_public_layer_entry(entry)):
        ck = ld.get('datastore_connection_key') or 'local_cartodb'
        if svc._is_model_public_layer_entry(entry):
            if eid in skips.model_public:
                return SKIP, chosen
            if eid in skips.truncate:
                return CREATE, _('The existing model table is emptied and loaded with the package data.')
            return REUSE, _('Uses the existing model table.')
        if eid in skips.gpkg or ck in skips.gpkg_ck:
            return SKIP, chosen
        return CREATE, _('New table; if the name is taken it is loaded with a suffix (_1, _2…).')
    if svc._is_definition_only_layer_entry(entry):
        if eid in skips.definition:
            return SKIP, chosen
        return CREATE, _('Publishes a table that must already exist in the selected connection.')
    if ld.get('external'):
        if eid in skips.external:
            return SKIP, chosen
        return CREATE, ''
    if lt.startswith('c_') and entry.get('raster_bundle'):
        if eid in skips.raster:
            return SKIP, chosen
        return CREATE, ''
    if lt == 'e_WMS':
        if eid in skips.wms:
            return SKIP, chosen
        return CREATE, ''
    return SKIP, _('This layer type cannot be imported.')


def _groups(snapshot, wiz, server_id, skips, hook_ctx):
    from gvsigol_core.project_package import import_service as svc

    reuse_existing = wiz.get('reuse_existing_layer_groups', True)
    seen_basemaps = set()
    groups = []
    for group in snapshot.get('layer_groups') or []:
        lg_src = group.get('layer_group') or {}
        plg = group.get('project_layer_group') or {}
        layers = group.get('layers') or []
        title = lg_src.get('title') or lg_src.get('name') or ''
        sig = svc._basemap_external_only_signature(layers) if plg.get('baselayer_group') else None
        existing = None
        if sig is not None and sig in seen_basemaps:
            action, note = REUSE, _('Same base layers as another group of the package: they are shared.')
        elif (lg_src.get('name') or '').strip() == '__default_baselayergroup__':
            existing = svc._find_existing_layer_group(server_id, lg_src)
            action = REUSE if existing else CREATE
            note = _('Shared base layer group of the server.') if existing else ''
        elif reuse_existing and sig is None and svc._group_allows_layer_group_reuse(group):
            existing = svc._find_existing_layer_group(server_id, lg_src)
            if existing and not svc._existing_group_matches_package(existing, layers):
                existing = None
            action = REUSE if existing else CREATE
            note = _('A group with the same name and layers already exists.') if existing else ''
        else:
            action, note = CREATE, ''
        if sig is not None:
            seen_basemaps.add(sig)
        rows = []
        for entry in layers:
            if action == REUSE and existing is not None:
                if not (entry.get('layer') or {}).get('external'):
                    rows.append((entry, SKIP, _('Only external layers are added to an existing group.')))
                elif entry.get('export_id') in skips.external:
                    rows.append((entry, SKIP, _('Skipped in this wizard.')))
                elif svc._find_matching_external_in_layer_group(existing, entry):
                    rows.append((entry, REUSE, ''))
                else:
                    rows.append((entry, CREATE, ''))
            elif action == REUSE:
                rows.append((entry, REUSE, ''))
            else:
                act, lnote = _layer_in_new_group(entry, skips, hook_ctx)
                rows.append((entry, act, lnote))
        groups.append({
            'has_skips': any(a == SKIP for _e, a, _n in rows),
            'title': title,
            'action': action,
            'note': note,
            'baselayer': bool(plg.get('baselayer_group')),
            'layers': [
                {'title': _label(e), 'kind': _kind(e), 'action': a, 'note': n} for e, a, n in rows
            ],
        })
    return groups


def _libraries(snapshot, extract_dir):
    from django.conf import settings

    from gvsigol_core.project_package import import_service as svc
    from gvsigol_core.project_package.identity import choose_library_name
    from gvsigol_core.project_package.safety import package_path, safe_name_component
    from gvsigol_symbology.models import Library, Style

    parent_dir = os.path.join(settings.MEDIA_ROOT, 'symbol_libraries')
    out = []
    for lib in snapshot.get('symbol_libraries') or []:
        name = (lib.get('name') or '').strip()
        if not name:
            continue
        try:
            name = safe_name_component(name)
            files = {}
            for fname in lib.get('files') or []:
                fname = safe_name_component(fname)
                files[fname] = package_path(extract_dir, 'symbology/libraries', name, fname)
            full_zip, resources = (None, {})
            if lib.get('library_zip'):
                full_zip, resources = svc._unpack_library_package(extract_dir, name, [])
            check = dict(resources)
            check.update(files)
            final, _conflicts = choose_library_name(
                name, parent_dir, check, lambda n: Library.objects.filter(name=n).exists())
        except Exception as ex:
            LOG.warning('Import preview: library %s: %s', name, ex)
            out.append({'name': name, 'final_name': name, 'action': SKIP,
                        'note': _('The library in the package is not valid.')})
            continue
        exists = Library.objects.filter(name=final).exists()
        if exists:
            action, note = REUSE, _('Already on this server with the same icons.')
        elif full_zip and not Style.objects.filter(name__startswith=final + '_lib_').exists():
            action, note = CREATE, _('Complete library (%(n)d symbols).') % {'n': _count_symbols(full_zip)}
        else:
            action, note = CREATE, _('Only the icons used by the styles.')
        if final != name:
            note = _('A library "%(name)s" with other icons exists: it is imported as "%(final)s".') % {
                'name': name, 'final': final} + ' ' + note
        out.append({'name': name, 'final_name': final, 'action': action, 'note': note})
    return out


def _count_symbols(zip_path):
    import zipfile

    try:
        with zipfile.ZipFile(zip_path) as zf:
            return sum(1 for n in zf.namelist() if n.lower().endswith('.sld'))
    except Exception:
        return 0


def _permissions(snapshot, wiz):
    from gvsigol_auth import auth_backend
    from gvsigol_auth.models import Role
    from gvsigol_core.project_package.identity import apply_role_map, collect_snapshot_roles

    had = bool(collect_snapshot_roles(snapshot))
    wants = bool(wiz.get('import_permissions', True))
    stats = apply_role_map(snapshot, wants, wiz.get('role_map') or {})
    roles = collect_snapshot_roles(snapshot)
    system = {auth_backend.get_admin_role(), 'ROLE_AUTHENTICATED', 'ROLE_ANONYMOUS', 'ROLE_NO_AUTH'}
    existing = set(Role.objects.filter(name__in=roles).values_list('name', flat=True))
    return {
        'had': had,
        'import': wants and had,
        'roles': roles,
        'new_roles': [r for r in roles if r not in existing and r not in system],
        'mapped': stats['mapped'],
        'discarded': stats['discarded'],
    }


def _credential_layers(snapshot):
    names = []
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            ld = entry.get('layer') or {}
            blob = json.dumps([ld.get('external_params'), ld.get('datastore_connection_params')], default=str)
            if '****' in blob:
                names.append(_label(entry))
    return names


def _extras_notes(snapshot):
    notes = []
    calc = trig = 0
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            extras = entry.get('extras') or {}
            calc += len(extras.get('calculated_fields') or [])
            trig += len(extras.get('connection_triggers') or [])
    if calc or trig:
        notes.append(_('Calculated fields and triggers (%(n)d) are only linked if the same procedures and '
                       'triggers exist on this server.') % {'n': calc + trig})
    attributions = (snapshot.get('project_extras') or {}).get('attributions') or {}
    if attributions.get('project_specific') or attributions.get('generic_memberships'):
        notes.append(_('The attributions logo and attachments point to files of the file manager; copy them '
                       'to this server if they do not exist.'))
    return notes


def _old_package_note(manifest):
    """Aviso para paquetes de una versión anterior: qué contenido no traen."""
    from gvsigol_core.project_package.manifest import missing_features

    labels = {
        'library_zip': _('complete symbol libraries'),
        'style_scales': _('style scales'),
        'preserved_fids': _('the original feature ids and table indexes'),
        'layer_extras': _('topology, download clipping, calculated fields or triggers'),
        'project_extras': _('shared filters or attributions'),
        'plugin_data': _('plugin data (3D viewer, GeoAgents, GeoInsights…)'),
    }
    missing = [labels[f] for f in missing_features(manifest) if f in labels]
    if not missing:
        return ''
    return _('The package was created with an earlier version (format %(version)s); it does not carry: '
             '%(what)s. Export it again from an updated server to bring them.') % {
        'version': (manifest or {}).get('package_format_version') or '1.0.0',
        'what': '; '.join(missing),
    }


def build_import_preview(job, wiz, user):
    """Resumen de lo que hará la importación con las opciones del asistente."""
    from gvsigol_core.project_package import hooks as plugin_hooks
    from gvsigol_core.project_package import import_service as svc
    from gvsigol_core.project_package.scrub import plaintext_secret_layers

    snapshot = load_snapshot(job)
    snapshot = copy.deepcopy(snapshot)
    server_id = int(wiz['target_server_id'])
    pdata = snapshot.get('project') or {}

    base_name = (wiz.get('override_project_name') or '').strip() or pdata.get('name') or 'imported_project'
    final_name = svc._unique_project_name(base_name)
    perms = _permissions(snapshot, wiz)

    hook_ctx = plugin_hooks.ImportContext(None, user, getattr(user, 'username', ''), [],
                                          manifest=job.manifest_json)
    skips = _Skips(wiz, snapshot)
    groups = _groups(snapshot, wiz, server_id, skips, hook_ctx)
    libraries = _libraries(snapshot, job.extract_dir)

    counts = {CREATE: 0, REUSE: 0, SKIP: 0}
    for g in groups:
        for ly in g['layers']:
            counts[ly['action']] += 1

    attention = []
    secrets = plaintext_secret_layers(snapshot)
    if secrets:
        attention.append(_('This package carries passwords in plain text (%(layers)s). If the ZIP was shared, '
                           'change those passwords on the source server.') % {
            'layers': ', '.join(secrets[:10]) + ('…' if len(secrets) > 10 else '')})
    old = _old_package_note(job.manifest_json)
    if old:
        attention.append(old)
    cred = _credential_layers(snapshot)
    if cred:
        attention.append(_('The package does not carry passwords: enter them again on this server for: '
                           '%(layers)s.') % {'layers': ', '.join(cred[:10]) + ('…' if len(cred) > 10 else '')})
    if not pdata.get('is_public') and not snapshot.get('project_roles'):
        attention.append(_('The project is private and no project permissions are imported: only '
                           'administrators and its owner will open it until you assign roles.'))
    if perms['had'] and not perms['import']:
        attention.append(_('Permissions are not imported: layers and groups keep only the default access.'))
    missing = plugin_hooks.missing_plugins(job.manifest_json)
    if missing:
        attention.append(_('Data of plugins that are not installed here is not imported: %(plugins)s.') % {
            'plugins': ', '.join(label for _k, label in missing)})
    package_plugins = plugin_hooks.package_plugins(job.manifest_json)
    if not getattr(user, 'is_superuser', False) and ({'geoagents', 'mcp'} & set(package_plugins)):
        attention.append(_('Data policies of GeoAgents or MCP that give more access than the default of this '
                           'server are only imported by a superuser; you will keep the default.'))
    attention.extend(_extras_notes(snapshot))

    installed = plugin_hooks.get_hooks()
    plugins = [
        {'label': (info or {}).get('label') or key, 'installed': key in installed}
        for key, info in sorted(package_plugins.items())
    ]
    extras = {
        'shared_views': len(snapshot.get('shared_views') or []),
        'markers': len(snapshot.get('markers') or []),
        'favorite_filters': len((snapshot.get('project_extras') or {}).get('favorite_filters') or []),
    }
    return {
        'package': {
            'version': (job.manifest_json or {}).get('package_format_version') or '',
            'source': (job.manifest_json or {}).get('source_base_url') or '',
        },
        'project': {
            'name': final_name,
            'renamed': final_name != base_name,
            'wanted_name': base_name,
            'title': (wiz.get('override_project_title') or '').strip() or pdata.get('title') or final_name,
            'public': bool(pdata.get('is_public')),
            'listed': bool(pdata.get('listed', True)),
        },
        'groups': groups,
        'counts': counts,
        'libraries': libraries,
        'permissions': perms,
        'plugins': plugins,
        'extras': extras,
        'attention': attention,
        'on_layer_error': wiz.get('on_layer_error') or 'rollback',
        'previous_imports': find_previous_imports(job),
    }
