# -*- coding: utf-8 -*-
"""Huella comparable de un proyecto, para verificar una exportación/importación.

La huella describe lo que el usuario ve y usa del proyecto, sin ids ni nombres
internos que cambian al importar (sufijos _1, prefijos de workspace...):

- proyecto: título, vista inicial, TOC, herramientas, visibilidad;
- grupos y capas en orden: banderas, tiempo, campos de conf, número de entidades;
- estilos: tipo, reglas, simbolizadores y la huella (sha256) de cada icono;
- enumeraciones, adjuntos (y si el fichero existe), permisos por rol;
- vistas compartidas, marcadores y bibliotecas de símbolos usadas.

Se genera en el servidor de origen y en el de destino y se comparan con
compare_fingerprints(), que devuelve la lista de diferencias.
"""
import hashlib
import json
import logging
import os
from urllib.parse import unquote

from django.conf import settings
from django.forms.models import model_to_dict

from gvsigol_services import detailed_info as detailed_info_utils

LOG = logging.getLogger('gvsigol')

FINGERPRINT_VERSION = 1

_SYMBOLIZER_KINDS = (
    'marksymbolizer', 'externalgraphicsymbolizer', 'linesymbolizer',
    'polygonsymbolizer', 'textsymbolizer', 'rastersymbolizer',
)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _media_file_from_url(url):
    """Ruta en disco de un recurso /media/... (o None si no es local)."""
    if not url:
        return None
    url = url.split('?', 1)[0]
    for marker in ('symbol_libraries/', 'custom_legends/'):
        idx = url.find(marker)
        if idx != -1:
            return os.path.join(settings.MEDIA_ROOT, unquote(url[idx:]))
    return None


def _icon_fingerprint(url):
    path = _media_file_from_url(url)
    if path is None:
        return {'external_url': url}
    rel = os.path.relpath(path, settings.MEDIA_ROOT).replace(os.sep, '/')
    if not os.path.isfile(path):
        return {'file': rel, 'sha256': 'MISSING'}
    return {'file': rel, 'sha256': _sha256_file(path)}


def _clean_dict(d, drop=()):
    out = {}
    for k, v in d.items():
        if k in ('id', 'rule', 'symbolizer_ptr', 'style', 'layer') or k in drop:
            continue
        out[k] = v
    return out


def _symbolizer_fingerprint(sym):
    for kind in _SYMBOLIZER_KINDS:
        sub = getattr(sym, kind, None) if hasattr(sym, kind) else None
        if sub is None:
            continue
        data = _clean_dict(model_to_dict(sub))
        data['kind'] = kind
        if kind == 'externalgraphicsymbolizer':
            data['online_resource'] = _icon_fingerprint(sub.online_resource)
        if kind == 'rastersymbolizer':
            data.pop('color_map', None)
        return data
    return {'kind': 'unknown', 'order': sym.order}


def _style_fingerprint(style):
    from gvsigol_symbology.models import Rule, Symbolizer

    rules = []
    for rule in Rule.objects.filter(style=style).order_by('order', 'id'):
        syms = [
            _symbolizer_fingerprint(s)
            for s in Symbolizer.objects.filter(rule=rule).order_by('order', 'id')
        ]
        rules.append({
            'title': rule.title or rule.name,
            'filter': rule.filter or '',
            'minscale': rule.minscale,
            'maxscale': rule.maxscale,
            'symbolizers': syms,
        })
    legend = None
    if style.has_custom_legend and style.custom_legend_url:
        path = _media_file_from_url(style.custom_legend_url)
        legend = 'MISSING' if (path and not os.path.isfile(path)) else (
            _sha256_file(path) if path else style.custom_legend_url
        )
    return {
        'title': style.title,
        'is_default': style.is_default,
        'type': style.type,
        'minscale': style.minscale,
        'maxscale': style.maxscale,
        'order': style.order,
        'has_sld_text': bool(style.sld),
        'custom_legend': legend,
        'rules': rules,
    }


def _conf_fields(layer):
    """Campos de conf (nombre + atributos visibles), tolerante con JSON o literal Python."""
    import ast

    conf = layer.conf
    if not conf:
        return []
    if isinstance(conf, str):
        parsed = None
        for loader in (json.loads, ast.literal_eval):
            try:
                parsed = loader(conf)
                break
            except Exception:
                continue
        conf = parsed
    if not isinstance(conf, dict):
        return []
    fields = []
    for f in conf.get('fields') or []:
        if not isinstance(f, dict):
            continue
        fields.append({k: v for k, v in sorted(f.items()) if k not in ('id',)})
    return sorted(fields, key=lambda x: str(x.get('name', '')))


def _feature_count(layer):
    """Número de filas de la tabla o vista PostGIS de la capa (o None)."""
    ds = layer.datastore
    if layer.type != 'v_PostGIS' or ds is None or layer.external:
        return None
    intro = None
    try:
        from psycopg2 import sql as pgsql

        intro, _params = ds.get_db_connection()
        schema = ds.get_schema_name() or 'public'
        table = layer.source_name or layer.name
        intro.cursor.execute(
            pgsql.SQL('SELECT count(*) FROM {}.{}').format(
                pgsql.Identifier(schema), pgsql.Identifier(table)
            )
        )
        return intro.cursor.fetchone()[0]
    except Exception as ex:
        LOG.warning('fingerprint: could not count features of %s: %s', layer.name, ex)
        return 'ERROR'
    finally:
        if intro:
            try:
                intro.close()
            except Exception:
                pass


def _layer_fingerprint(layer, with_counts=True):
    from gvsigol_services.models import (
        EnumerationItem, LayerFieldEnumeration, LayerManageRole, LayerReadRole,
        LayerResource, LayerWriteRole,
    )
    from gvsigol_symbology.models import StyleLayer

    styles = [
        _style_fingerprint(sl.style)
        for sl in StyleLayer.objects.filter(layer=layer).exclude(style__name__endswith='__tmp')
        .select_related('style')
        .order_by('-style__is_default', 'style__title', 'style__id')
    ]
    enums = {}
    for lfe in LayerFieldEnumeration.objects.filter(layer=layer).select_related('enumeration'):
        items = list(
            EnumerationItem.objects.filter(enumeration=lfe.enumeration)
            .order_by('order', 'name').values_list('name', flat=True)
        )
        enums[lfe.field] = {'multiple': lfe.multiple, 'items': items}
    resources = {'total': 0, 'missing_files': 0}
    for res in LayerResource.objects.filter(layer=layer):
        resources['total'] += 1
        path = res.path or ''
        if path and not path.startswith(('http://', 'https://')):
            if not os.path.isfile(os.path.join(settings.MEDIA_ROOT, path)):
                resources['missing_files'] += 1
    fp = {
        'title': layer.title,
        'type': layer.type,
        'external': layer.external,
        'public': layer.public,
        'visible': layer.visible,
        'queryable': layer.queryable,
        'cached': layer.cached,
        'single_image': layer.single_image,
        'vector_tile': layer.vector_tile,
        'allow_download': layer.allow_download,
        'time_enabled': layer.time_enabled,
        'time_enabled_field': layer.time_enabled_field,
        'time_enabled_endfield': layer.time_enabled_endfield,
        'detailed_info_enabled': layer.detailed_info_enabled,
        'native_srs': layer.native_srs,
        'order': layer.order,
        'fields': _conf_fields(layer),
        'styles': styles,
        'enumerations': enums,
        'resources': resources,
        'permissions': {
            'read': sorted(LayerReadRole.objects.filter(layer=layer).values_list('role', flat=True)),
            'write': sorted(LayerWriteRole.objects.filter(layer=layer).values_list('role', flat=True)),
            'manage': sorted(LayerManageRole.objects.filter(layer=layer).values_list('role', flat=True)),
        },
    }
    # Ficha guiada de la información detallada: solo si la hay, para que la huella de las
    # capas sin ficha no cambie respecto a paquetes anteriores
    sheet = detailed_info_utils.normalize(detailed_info_utils.get_data(layer))
    if sheet:
        fp['detailed_info'] = sheet
    if with_counts:
        fp['feature_count'] = _feature_count(layer)
    return fp


def project_fingerprint(project, with_counts=True):
    """Diccionario JSON-serializable que describe el proyecto."""
    from gvsigol_core.models import ProjectRole, SharedView
    from gvsigol_services.models import Category, Layer, Marker

    groups = []
    for plg in project.projectlayergroup_set.all().select_related('layer_group').order_by('id'):
        lg = plg.layer_group
        layers = [
            _layer_fingerprint(layer, with_counts=with_counts)
            for layer in Layer.objects.filter(layer_group=lg).order_by('order', 'id')
        ]
        default_base = None
        if plg.default_baselayer:
            base = Layer.objects.filter(id=plg.default_baselayer).first()
            default_base = base.title if base else 'MISSING'
        groups.append({
            'title': lg.title,
            'visible': lg.visible,
            'cached': lg.cached,
            'baselayer_group': plg.baselayer_group,
            'multiselect': plg.multiselect,
            'default_baselayer': default_base,
            'layers': layers,
        })
    tools = project.tools
    if isinstance(tools, str):
        try:
            tools = json.loads(tools)
        except Exception:
            pass
    overview = None
    if project.layer_overview not in (None, ''):
        try:
            ov = Layer.objects.filter(id=int(project.layer_overview)).first()
            overview = ov.title if ov else 'MISSING'
        except (TypeError, ValueError):
            overview = str(project.layer_overview)
    return {
        'fingerprint_version': FINGERPRINT_VERSION,
        'project': {
            'title': project.title,
            'description': project.description,
            'center_lat': project.center_lat,
            'center_lon': project.center_lon,
            'zoom': project.zoom,
            'extent': project.extent,
            'toc_mode': project.toc_mode,
            'is_public': project.is_public,
            'listed': project.listed,
            'show_project_icon': project.show_project_icon,
            'selectable_groups': project.selectable_groups,
            'restricted_extent': project.restricted_extent,
            'viewer_default_crs': project.viewer_default_crs,
            'viewer_preferred_ui': project.viewer_preferred_ui,
            'tools': tools,
            'has_logo': bool(project.logo),
            'has_image': bool(project.image),
            'layer_overview': overview,
        },
        'project_roles': sorted(
            '%s:%s' % (r['role'], r['permission'])
            for r in ProjectRole.objects.filter(project=project).values('role', 'permission')
        ),
        'groups': groups,
        'shared_views': SharedView.objects.filter(project_id=project.id, internal=False).count(),
        'marker_categories': sorted(Category.objects.filter(project=project).values_list('title', flat=True)),
        'markers': Marker.objects.filter(idProj=project.id).count(),
    }


def compare_fingerprints(source, target, path=''):
    """Lista de diferencias legibles entre dos huellas ("ruta: origen != destino")."""
    diffs = []
    if isinstance(source, dict) and isinstance(target, dict):
        for key in sorted(set(source) | set(target)):
            sub = '%s.%s' % (path, key) if path else str(key)
            if key not in target:
                diffs.append('%s: falta en destino' % sub)
            elif key not in source:
                diffs.append('%s: solo en destino' % sub)
            else:
                diffs.extend(compare_fingerprints(source[key], target[key], sub))
        return diffs
    if isinstance(source, list) and isinstance(target, list):
        if len(source) != len(target):
            diffs.append('%s: %d elementos en origen, %d en destino' % (path, len(source), len(target)))
        for i, (a, b) in enumerate(zip(source, target)):
            label = a.get('title') if isinstance(a, dict) and a.get('title') else i
            diffs.extend(compare_fingerprints(a, b, '%s[%s]' % (path, label)))
        return diffs
    if source != target:
        diffs.append('%s: %r != %r' % (path, source, target))
    return diffs
